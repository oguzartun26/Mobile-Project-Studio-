import os, re, json, time, hashlib, socket, ipaddress, asyncio
from collections import deque
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser
from playwright.async_api import async_playwright

START_URL = os.environ["WEBSITE"].strip()
MAX_PAGES = min(max(int(os.getenv("MAX_PAGES", "25")), 1), 100)
DELAY = max(float(os.getenv("CRAWL_DELAY", "1.5")), 1.5)
OUT = "offline_archive"
ASSET_LIMIT = 5 * 1024 * 1024
UA = "MobileProjectStudioArchive/4.1 (public rendered-page archive)"
ASSET_TYPES = {"stylesheet", "script", "image", "font"}

def valid_public_host(host):
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        ips = {ipaddress.ip_address(x[4][0]) for x in infos}
        return bool(ips) and all(ip.is_global for ip in ips)
    except Exception:
        return False

def normalized(url):
    url, _ = urldefrag(url)
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or not valid_public_host(p.hostname):
        return None
    # Ignore query strings: this archive is for public page structure, not query/result harvesting.
    return p._replace(query="", fragment="").geturl()

def robots_allows(base, url):
    rp = RobotFileParser()
    rp.set_url(urljoin(base, "/robots.txt"))
    try:
        import requests
        r = requests.get(rp.url, headers={"User-Agent": UA}, timeout=12)
        if r.status_code >= 400:
            return False
        rp.parse(r.text.splitlines())
        return rp.can_fetch(UA, url)
    except Exception:
        return False

def safe_asset_name(url, content_type):
    ext = os.path.splitext(urlparse(url).path)[1][:10]
    if not ext or not re.match(r"^\.[a-zA-Z0-9]{1,8}$", ext):
        ext = {
            "text/css": ".css", "application/javascript": ".js",
            "image/png": ".png", "image/jpeg": ".jpg",
            "image/webp": ".webp", "image/svg+xml": ".svg",
            "font/woff2": ".woff2", "font/woff": ".woff"
        }.get(content_type.split(";")[0].strip(), ".bin")
    return hashlib.sha256(url.encode()).hexdigest() + ext

async def main():
    os.makedirs(os.path.join(OUT, "pages"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "assets"), exist_ok=True)
    start = normalized(START_URL)
    if not start:
        raise SystemExit("URL güvenli HTTPS adresi olarak doğrulanamadı.")
    base = f"{urlparse(start).scheme}://{urlparse(start).netloc}"
    if not robots_allows(base, start):
        raise SystemExit("robots.txt erişime izin vermiyor veya okunamıyor; arşiv durduruldu.")

    queue, seen, index, assets, errors = deque([start]), set(), [], {}, []
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(user_agent=UA, ignore_https_errors=False)
        page = await context.new_page()
        page.set_default_navigation_timeout(30000)

        async def capture_response(response):
            try:
                req = response.request
                if req.resource_type not in ASSET_TYPES or response.status != 200:
                    return
                url = normalized(response.url)
                if not url or urlparse(url).netloc != urlparse(start).netloc or url in assets:
                    return
                headers = await response.all_headers()
                ctype = headers.get("content-type", "")
                body = await response.body()
                if len(body) > ASSET_LIMIT:
                    return
                name = safe_asset_name(url, ctype)
                rel = "assets/" + name
                with open(os.path.join(OUT, rel), "wb") as f:
                    f.write(body)
                assets[url] = rel
            except Exception:
                pass

        page.on("response", lambda response: asyncio.create_task(capture_response(response)))

        while queue and len(seen) < MAX_PAGES:
            url = queue.popleft()
            if url in seen:
                continue
            if not robots_allows(base, url):
                continue
            seen.add(url)
            try:
                response = await page.goto(url, wait_until="networkidle", timeout=30000)
                if not response or response.status != 200:
                    errors.append({"url": url, "error": "Sayfa yüklenemedi veya HTTP 200 değil"})
                    continue
                final = normalized(page.url)
                if not final or urlparse(final).netloc != urlparse(start).netloc:
                    continue

                # Allow common client-side rendering to settle; do not click or submit anything.
                await page.wait_for_timeout(1200)
                title = await page.title()
                rendered_html = await page.content()
                rendered_text = await page.locator("body").inner_text(timeout=8000)
                links = await page.locator("a[href]").evaluate_all(
                    "(els) => els.map(a => a.href).filter(Boolean)"
                )

                # Strip interactive controls and inline scripts from the saved copy.
                safe_html = await page.evaluate("""() => { const clone = document.documentElement.cloneNode(true); clone.querySelectorAll('form,input,textarea,select,button,iframe,object,embed,script').forEach(e => e.remove()); clone.querySelectorAll('[contenteditable=true]').forEach(e => e.removeAttribute('contenteditable')); return '<!doctype html>\\n' + clone.outerHTML; }""")

                page_id = hashlib.sha256(url.encode()).hexdigest()[:20]
                html_path = f"pages/{page_id}.html"
                with open(os.path.join(OUT, html_path), "w", encoding="utf-8") as f:
                    f.write(safe_html)
                index.append({
                    "title": title or url, "url": url, "file": html_path,
                    "text": rendered_text[:20000]
                })

                for href in links:
                    nxt = normalized(href)
                    if nxt and urlparse(nxt).netloc == urlparse(start).netloc and nxt not in seen:
                        queue.append(nxt)

                print(f"[{len(seen)}/{MAX_PAGES}] JS render tamam: {title or url}")
                await asyncio.sleep(DELAY)
            except Exception as e:
                errors.append({"url": url, "error": str(e)[:300]})

        await browser.close()

    with open(os.path.join(OUT, "search_index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False)
    with open(os.path.join(OUT, "assets.json"), "w", encoding="utf-8") as f:
        json.dump(assets, f, ensure_ascii=False, indent=2)
    with open(os.path.join(OUT, "errors.json"), "w", encoding="utf-8") as f:
        json.dump(errors, f, ensure_ascii=False, indent=2)
    with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as f:
        json.dump({"pages": len(index), "assets": len(assets), "errors": len(errors)}, f, indent=2)
    print(f"Tamamlandı: {len(index)} JS-render HTML, {len(assets)} statik varlık, {len(errors)} hata.")

if __name__ == "__main__":
    asyncio.run(main()) 
    
