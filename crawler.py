
import os
import re
import json
import time
import hashlib
import ipaddress
import socket
from collections import deque
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

USER_AGENT = "MobileProjectStudioBot/1.0"
OUTPUT = "offline_archive"
MAX_PAGES = int(os.getenv("MAX_PAGES", "5000"))
DELAY = float(os.getenv("CRAWL_DELAY", "1.0"))
TIMEOUT = 20

session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT})

def safe_url(url):
    try:
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False
        if not p.hostname:
            return False
        if p.username or p.password:
            return False

        addresses = socket.getaddrinfo(
            p.hostname, p.port or (443 if p.scheme == "https" else 80)
        )
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global:
                return False
        return True
    except Exception:
        return False

def clean_url(url):
    return urldefrag(url)[0]

def get_robots(base):
    parser = RobotFileParser()
    parser.set_url(urljoin(base, "/robots.txt"))
    try:
        parser.read()
    except Exception:
        pass
    return parser

def page_text(soup):
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True))

def crawl(start_url):
    start_url = clean_url(start_url)
    parsed = urlparse(start_url)
    origin = (parsed.scheme, parsed.netloc)

    if not safe_url(start_url):
        raise ValueError("Güvenli ve herkese açık bir HTTP(S) adresi gir.")

    os.makedirs(OUTPUT, exist_ok=True)
    os.makedirs(os.path.join(OUTPUT, "pages"), exist_ok=True)

    robots = get_robots(start_url)
    queue = deque([start_url])
    visited = set()
    index = []
    forms = []
    errors = []

    while queue and len(visited) < MAX_PAGES:
        url = clean_url(queue.popleft())

        if url in visited:
            continue

        p = urlparse(url)
        if (p.scheme, p.netloc) != origin:
            continue

        if not safe_url(url):
            continue

        if not robots.can_fetch(USER_AGENT, url):
            continue

        visited.add(url)

        try:
            response = session.get(
                url, timeout=TIMEOUT, allow_redirects=True
            )
            response.raise_for_status()

            final_url = clean_url(response.url)
            final = urlparse(final_url)

            if (final.scheme, final.netloc) != origin:
                continue

            content_type = response.headers.get("Content-Type", "").lower()
            if "text/html" not in content_type:
                continue

            soup = BeautifulSoup(response.text, "html.parser")
            title = soup.title.get_text(strip=True) if soup.title else ""

            text = page_text(soup)
            filename = hashlib.sha256(
                final_url.encode("utf-8")
            ).hexdigest() + ".html"

            path = os.path.join(OUTPUT, "pages", filename)
            with open(path, "w", encoding="utf-8") as file:
                file.write(response.text)

            index.append({
                "url": final_url,
                "title": title,
                "text": text,
                "file": "pages/" + filename
            })

            for form in soup.find_all("form"):
                forms.append({
                    "page": final_url,
                    "method": form.get("method", "get").lower(),
                    "action": urljoin(
                        final_url, form.get("action") or final_url
                    ),
                    "inputs": [
                        {
                            "name": item.get("name"),
                            "type": item.get("type", "text")
                        }
                        for item in form.find_all(["input", "select"])
                        if item.get("name")
                    ]
                })

            for link in soup.find_all("a", href=True):
                target = clean_url(urljoin(final_url, link["href"]))
                tp = urlparse(target)

                if (tp.scheme, tp.netloc) == origin and target not in visited:
                    queue.append(target)

            print(f"Arşivlendi: {final_url}")

            time.sleep(DELAY)

        except Exception as error:
            errors.append({"url": url, "error": str(error)})
            print(f"Atlandı: {url}")

    with open(os.path.join(OUTPUT, "search_index.json"),
              "w", encoding="utf-8") as file:
        json.dump(index, file, ensure_ascii=False, indent=2)

    with open(os.path.join(OUTPUT, "search_forms.json"),
              "w", encoding="utf-8") as file:
        json.dump(forms, file, ensure_ascii=False, indent=2)

    with open(os.path.join(OUTPUT, "errors.json"),
              "w", encoding="utf-8") as file:
        json.dump(errors, file, ensure_ascii=False, indent=2)

    print(f"\nTamamlandı. Arşivlenen HTML sayfası: {len(index)}")
    print(f"Bulunan arama/form alanı: {len(forms)}")

if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Kullanım: python crawler.py https://example.com")
        raise SystemExit(1)

    crawl(sys.argv[1])
