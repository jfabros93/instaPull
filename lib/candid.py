"""Read the Made Goods Candid stream and shape it for the review page.

catalog() -> {"syncedAt", "streamId", "images": [...]}, every approved image with its tags,
products, full caption, photographer credit and links.
"""
import email.utils, json, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor

from photographer import credit

STREAM_ID = "7e4da7e1-7e92-4c00-af90-c93d9d1e34a4"
API = "https://api.getcandid.com"
PAGE_SIZE = 100
# Pages fetched at once. Candid started answering 429 Too Many Requests when the app asked for
# 8 pages at a time (and retried each one 3 times), so keep this small.
PARALLEL = 2
PAUSE = 0.3          # seconds between batches of pages
FETCH_BUDGET = 45    # seconds; stop before Vercel's 60 second function limit


class RateLimited(Exception):
    """Candid answered 429. retry_after is its Retry-After in seconds, or None."""

    def __init__(self, retry_after=None):
        super().__init__("Candid answered 429 Too Many Requests"
                         + (f" (retry after {retry_after}s)" if retry_after else ""))
        self.retry_after = retry_after


def retry_after_seconds(value):
    """Retry-After is either a number of seconds or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        return max(0, int(email.utils.parsedate_to_datetime(value).timestamp() - time.time()))
    except (TypeError, ValueError):
        return None


def get(url):
    """One request. A 429 stops at once; other failures get a single retry."""
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                return r.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise RateLimited(retry_after_seconds(exc.headers.get("Retry-After"))) from None
            if attempt == 2 or exc.code < 500:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2)


def page(n):
    url = (f"{API}/stream/page/?id={STREAM_ID}&sort=date&approvalFilter=Approved"
           f"&pageSize={PAGE_SIZE}&page={n}")
    return json.loads(get(url))["Views"]


def fetch_views(budget=FETCH_BUDGET):
    """Fetch pages a small batch at a time until one comes back short."""
    views, start, deadline = [], 0, time.monotonic() + budget
    with ThreadPoolExecutor(PARALLEL) as pool:
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError(f"Reading the feed took longer than {budget}s ({len(views)} images so far)")
            batch = list(pool.map(page, range(start, start + PARALLEL)))
            for b in batch:
                views += b
                if len(b) < PAGE_SIZE:
                    return views
            start += PARALLEL
            time.sleep(PAUSE)


def _https(url):
    return "https:" + url if url.startswith("//") else url


def record(v):
    m, e = v["Media"], v["StreamEntry"]
    items = e["Tags"]["Items"]
    user = m.get("User") or {}
    found = credit(m.get("Caption") or "")
    return {
        "id": e.get("MediaId") or m["Id"],
        "tags": sorted({t["TagId"] for t in items if t["TagType"] != "Product"}),
        "products": [t["TagId"] for t in items if t["TagType"] == "Product"],
        "user": user.get("UserName") or user.get("Id", "").split("@")[0] or m.get("Source", "upload"),
        "caption": m.get("Caption") or "",
        "photographer": found["handle"] if found else "",
        "creditHow": found["how"] if found else "",
        "link": m.get("OriginalLink") or "",
        "image": _https(m["Images"]["StandardResolution"]["Url"]),
        "type": m.get("Type", "image"),
        "date": v.get("CreatedTime", 0),
    }


def catalog():
    images = [record(v) for v in fetch_views()]
    return {"syncedAt": int(time.time() * 1000), "streamId": STREAM_ID, "images": images}


if __name__ == "__main__":
    c = catalog()
    print(f"{len(c['images'])} approved images, "
          f"{sum(1 for i in c['images'] if i['photographer'])} with a photographer")
