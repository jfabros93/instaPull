"""GET /api/catalog — every approved Candid image, from the shared copy in lib/feedcache.py.

GET /api/catalog?refresh=1 reads Candid now instead of waiting for the copy to turn 15 minutes
old (at most once every 5 minutes, and never while Candid has asked us to slow down).

The copy is shared by every function, so Candid is read at most once every 15 minutes however
many people load the page. Vercel's edge also keeps each answer for a few minutes on top.
"""
import json, os, sys
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))
import feedcache  # noqa: E402

# Edge cache on top of the shared copy. A fresh answer is kept 5 minutes and then refreshed in
# the background while the old one is still served; a stale one (Candid busy) only 1 minute.
FRESH = "public, max-age=0, s-maxage=300, stale-while-revalidate=86400"
STALE = "public, max-age=0, s-maxage=60, stale-while-revalidate=600"


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        force = parse_qs(urlparse(self.path).query).get("refresh", [""])[0] in ("1", "true")
        try:
            cat, info = feedcache.get(force=force)
        except Exception as exc:
            cat, info = None, {"note": f"Couldn't read the Candid feed: {exc}", "retryAfter": 60}
        if cat is None:
            wait = info.get("retryAfter") or 60
            body = {"error": info.get("note") or "The Candid feed isn't available yet.", "retryAfter": wait}
            return self._send(503, body, "no-store", {"Retry-After": str(wait)})
        cache = "no-store" if force else (STALE if info["stale"] else FRESH)
        self._send(200, {**cat, "cache": info}, cache)

    def _send(self, code, data, cache, extra=None):
        body = json.dumps(data, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", cache)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
