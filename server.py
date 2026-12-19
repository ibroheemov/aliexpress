"""
Serves the store and a live search API:  GET /api/search?q=usb+cable

Each search opens aliexpress.ru in headless Chromium (Playwright), reads the
product cards and returns them in the store's product format. Results are cached
for 10 minutes and saved to search-cache.json, so older
results are reused (also after a restart) when a new search comes back empty; searches are rate-limited per client and run at most 2 at a time.

Run locally:  py server.py        (uses your installed Chrome)
In Docker:    see Dockerfile      (uses Playwright's bundled Chromium)
"""
import json
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright

from ae_parse import parse_item

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", 8000))
CHANNEL = os.environ.get("CHROME_CHANNEL")  # e.g. "chrome" locally; unset in Docker
# Uzbekistan / UZS / Tashkent (Chilanzar): what aliexpress.ru shows a visitor from there.
REGION_COOKIE = os.environ.get("REGION_COOKIE",
    "b_locale=ru_RU&c_tp=UZS&region=UZ&site=rus&province=934200140000000000&city=934200140009000000")
CACHE_TTL = 600
CACHE_FILE = os.path.join(ROOT, "search-cache.json")
MAX_PER_MIN = 6
SERVED_EXT = {".html", ".js", ".css", ".png", ".jpg", ".svg", ".ico", ".webp"}

slots = threading.Semaphore(2)


def load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


cache, hits = load_cache(), {}
lock = threading.Lock()

JS_CARDS = """() => [...document.querySelectorAll("a[href*='/item/']")].map(a => {
  const img = a.querySelector('img');
  return {href: a.href, text: a.innerText.split('\\n').map(s => s.trim()).filter(Boolean).join(' | '),
          image: img ? (img.currentSrc || img.getAttribute('src') || img.getAttribute('data-src') || '') : ''};
})"""


def scrape(query):
    url = "https://aliexpress.ru/wholesale?SearchText=" + query.replace(" ", "+")
    found = {}
    with sync_playwright() as p:
        kw = {"headless": True, "args": []}
        if CHANNEL:
            kw["channel"] = CHANNEL
        else:
            kw["args"].append("--no-sandbox")
        browser = p.chromium.launch(**kw)
        try:
            ctx = browser.new_context(locale="ru-RU", timezone_id="Asia/Tashkent",
                                      viewport={"width": 1512, "height": 900})
            ctx.add_cookies([{"name": "aep_usuc_f", "value": REGION_COOKIE,
                              "domain": ".aliexpress.ru", "path": "/"}])
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if "/punish" in page.url:  # verification page instead of results: give up at once
                print(f"search {query!r}: aliexpress.ru served its verification page", flush=True)
                return []
            try:
                page.wait_for_selector("a[href*='/item/']", timeout=8000)
            except PlaywrightTimeout:
                print(f"search {query!r}: no product cards within 8s", flush=True)
                return []
            stale = 0
            for _ in range(10):
                before = len(found)
                for c in page.evaluate(JS_CARDS):
                    href = c["href"].split("?")[0]
                    if c["text"] and len(c["text"]) >= len(found.get(href, {}).get("text", "")):
                        found[href] = c
                stale = stale + 1 if len(found) == before else 0
                if len(found) >= 36 or (found and stale >= 2):
                    break
                page.mouse.wheel(0, 1500)
                time.sleep(0.7)
        finally:
            browser.close()
    out = [parse_item(h, c["text"], c["image"]) for h, c in found.items()]
    return [x for x in out if x]


def search(query):
    key = query.lower()
    with lock:
        hit = cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
    try:
        with slots:
            products = scrape(query)
    except Exception:
        if not hit:
            raise
        products = []
    if not products and hit:  # blocked or failed now: older results beat none
        return hit[1]
    if products:  # never cache a blocked/empty result
        with lock:
            cache[key] = (time.time(), products)
            with open(CACHE_FILE + ".tmp", "w", encoding="utf-8") as f:
                json.dump(cache, f, ensure_ascii=False)
            os.replace(CACHE_FILE + ".tmp", CACHE_FILE)
    return products


def too_many(ip):
    now = time.time()
    with lock:
        recent = [t for t in hits.get(ip, []) if now - t < 60]
        recent.append(now)
        hits[ip] = recent
        return len(recent) > MAX_PER_MIN


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args), flush=True)

    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/api/search":
            return self.api_search(parse_qs(u.query))
        name = "index.html" if u.path in ("", "/") else u.path.lstrip("/")
        full = os.path.realpath(os.path.join(ROOT, name))
        ext = os.path.splitext(full)[1].lower()
        if (os.path.dirname(full) != ROOT or ext not in SERVED_EXT or name.startswith(".")
                or not os.path.isfile(full)):
            return self.send(404, "Not found", "text/plain")
        with open(full, "rb") as f:
            self.send(200, f.read(), (mimetypes.guess_type(full)[0] or "application/octet-stream"),
                      {"Cache-Control": "no-cache"})

    def api_search(self, qs):
        q = " ".join((qs.get("q") or [""])[0].split())[:80]
        if len(q) < 2:
            return self.send(400, {"error": "query too short"})
        ip = (self.headers.get("X-Forwarded-For") or self.client_address[0]).split(",")[0].strip()
        if too_many(ip):
            return self.send(429, {"error": "too many searches, wait a minute"})
        try:
            products = search(q)
        except Exception as e:  # blocked, timeout, browser crash
            print("search failed:", repr(e), flush=True)
            return self.send(502, {"error": "search failed"})
        self.send(200, {"query": q, "products": products})


if __name__ == "__main__":
    print(f"Store + live search on http://0.0.0.0:{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
