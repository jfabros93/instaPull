"""A shared copy of the Candid catalog, so the app reads Candid at most once every 15 minutes.

The copy lives in the same Upstash Redis as the review marks, so every serverless function,
region and visitor shares it. It is gzipped and split into chunks so no single Redis value or
request gets large. Without Redis (local development) it is kept in memory.

How a request is answered (get()):
  1. The copy is under FRESH_FOR old -> serve it. Candid isn't called.
  2. Older, or none yet -> one function refreshes it from Candid. A lock stops two from
     refreshing at once; the others serve the old copy meanwhile.
  3. Candid says 429 or fails -> serve the old copy and don't call Candid again until the
     cool-down ends (Candid's Retry-After, or a back-off that doubles with each failure).

A manual refresh (get(force=True)) skips step 1, at most once every MANUAL_GAP seconds, and
still waits out any cool-down.
"""
import base64, gzip, json, time
from concurrent.futures import ThreadPoolExecutor

import candid
import store

FRESH_FOR = 15 * 60          # serve the copy without asking Candid for this long
MANUAL_GAP = 5 * 60          # at most one manual refresh this often
LOCK_FOR = 90                # longer than a refresh can run (FETCH_BUDGET + saving)
KEEP_FOR = 30 * 24 * 3600    # chunks of an old copy are dropped after this
CHUNK = 400_000              # characters per Redis value
BACKOFF_429 = 120            # first cool-down after a 429 without Retry-After, then doubles
BACKOFF_ERROR = 60           # first cool-down after any other failure, then doubles
BACKOFF_MAX = 3600

K = "candid:feed:"
META, LOCK, COOLDOWN, FAILS, MANUAL = (K + n for n in ("meta", "lock", "cooldown", "fails", "manual"))


# ---------- storage: Redis when configured, memory otherwise ----------
class _Memory:
    def __init__(self):
        self.data, self.expires = {}, {}

    def _live(self, key):
        if key in self.expires and self.expires[key] <= time.time():
            self.data.pop(key, None)
            self.expires.pop(key, None)
        return key in self.data

    def get(self, key):
        return self.data[key] if self._live(key) else None

    def set(self, key, value, ex=None, nx=False):
        if nx and self._live(key):
            return False
        self.data[key] = value
        if ex:
            self.expires[key] = time.time() + ex
        else:
            self.expires.pop(key, None)
        return True

    def ttl(self, key):
        if not self._live(key):
            return -2
        return int(self.expires[key] - time.time()) if key in self.expires else -1

    def delete(self, *keys):
        for k in keys:
            self.data.pop(k, None)
            self.expires.pop(k, None)

    def incr(self, key, ex):
        n = int(self.get(key) or 0) + 1
        self.set(key, str(n), ex=ex)
        return n


class _Redis:
    @staticmethod
    def _one(*cmd):
        return store._redis([list(cmd)])[0]

    def get(self, key):
        return self._one("GET", key)

    def set(self, key, value, ex=None, nx=False):
        cmd = ["SET", key, value] + (["EX", str(int(ex))] if ex else []) + (["NX"] if nx else [])
        return self._one(*cmd) is not None

    def ttl(self, key):
        return int(self._one("TTL", key))

    def delete(self, *keys):
        self._one("DEL", *keys)

    def incr(self, key, ex):
        n, _ = store._redis([["INCR", key], ["EXPIRE", key, str(int(ex))]])
        return int(n)


_memory = _Memory()


class _Fallback:
    """Redis, but any call that fails uses this instance's memory instead, so a Redis outage
    never turns into one Candid read per request."""

    def __init__(self):
        self.redis = _Redis()

    def __getattr__(self, name):
        def call(*a, **kw):
            try:
                return getattr(self.redis, name)(*a, **kw)
            except Exception:
                return getattr(_memory, name)(*a, **kw)
        return call


def _backend():
    return _Fallback() if store.configured() else _memory


# ---------- the copy ----------
def _read(db):
    """-> (catalog, meta) or (None, None)."""
    raw = db.get(META)
    if not raw:
        return None, None
    meta = json.loads(raw)
    keys = [f"{K}{meta['v']}:{i}" for i in range(meta["n"])]
    with ThreadPoolExecutor(min(8, len(keys))) as pool:
        parts = list(pool.map(db.get, keys))
    if any(p is None for p in parts):
        return None, None
    return json.loads(gzip.decompress(base64.b64decode("".join(parts)))), meta


def _write(db, cat):
    packed = base64.b64encode(gzip.compress(json.dumps(cat, separators=(",", ":")).encode(), 6)).decode()
    parts = [packed[i:i + CHUNK] for i in range(0, len(packed), CHUNK)] or [""]
    version = str(cat["syncedAt"])
    with ThreadPoolExecutor(min(8, len(parts))) as pool:
        list(pool.map(lambda ip: db.set(f"{K}{version}:{ip[0]}", ip[1], ex=KEEP_FOR), enumerate(parts)))
    # Point to the new chunks only once they are all saved.
    meta = {"v": version, "n": len(parts), "syncedAt": cat["syncedAt"], "count": len(cat["images"])}
    db.set(META, json.dumps(meta))
    return meta


def _cool_down(db, exc):
    fails = db.incr(FAILS, ex=6 * 3600)
    base = BACKOFF_429 if isinstance(exc, candid.RateLimited) else BACKOFF_ERROR
    wait = min(base * 2 ** (fails - 1), BACKOFF_MAX)
    if isinstance(exc, candid.RateLimited) and exc.retry_after:
        wait = max(wait, min(exc.retry_after, 6 * 3600))
    db.set(COOLDOWN, str(exc)[:300], ex=wait)
    return wait


def get(force=False):
    """-> (catalog or None, info).

    info: {"source": "cache"|"candid", "stale": bool, "ageSeconds", "retryAfter", "note"}.
    catalog is None only when there is no copy yet and Candid couldn't be read.
    """
    db = _backend()
    try:
        cat, _ = _read(db)
    except Exception:
        cat = None

    def answer(source, stale, retry_after=None, note=None):
        age = int(time.time() - cat["syncedAt"] / 1000) if cat else None
        return cat, {"source": source, "stale": stale, "ageSeconds": age, "retryAfter": retry_after, "note": note}

    fresh = bool(cat) and time.time() * 1000 - cat["syncedAt"] < FRESH_FOR * 1000
    if force and not db.set(MANUAL, "1", ex=MANUAL_GAP, nx=True):
        force = False   # someone refreshed by hand a moment ago
        if fresh:
            return answer("cache", False, note=f"Refreshed from Candid in the last {MANUAL_GAP // 60} minutes.")
    if fresh and not force:
        return answer("cache", False)

    wait = db.ttl(COOLDOWN)
    if wait > 0:
        return answer("cache", True, wait, "Candid asked us to slow down, so this is the last copy we read."
                      if cat else "Candid asked us to slow down. Trying again shortly.")
    if not db.set(LOCK, "1", ex=LOCK_FOR, nx=True):
        return answer("cache", bool(cat), 15, "Reading Candid right now.")
    try:
        try:
            new = candid.catalog()
        except Exception as exc:
            wait = _cool_down(db, exc)
            return answer("cache", True, wait, f"Couldn't read Candid: {exc}")
        cat = new
        _write(db, cat)
        db.delete(FAILS, COOLDOWN)
        return answer("candid", False)
    finally:
        db.delete(LOCK)
