"""Submit every URL in the docs site's sitemap to IndexNow (Bing, Yandex and others).

Run after the site is deployed: the engines fetch SITE_URL/<INDEXNOW_KEY>.txt to check
that the submission comes from the site owner. Standard library only.
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_docs_site import INDEXNOW_KEY, SITE_URL  # noqa: E402

ENDPOINT = "https://api.indexnow.org/indexnow"


def sitemap_urls(xml: str) -> list[str]:
    """URLs listed in the sitemap that belong to this site."""
    return [u for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml) if u.startswith(SITE_URL)]


def payload(urls: list[str]) -> dict:
    return {"host": urlsplit(SITE_URL).netloc, "key": INDEXNOW_KEY,
            "keyLocation": f"{SITE_URL}{INDEXNOW_KEY}.txt", "urlList": urls}


def _get(url: str) -> str:
    for attempt in range(5):  # Pages may take a moment to serve the new deployment
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return r.read().decode()
        except urllib.error.URLError:
            if attempt == 4:
                raise
            time.sleep(10)
    raise AssertionError("unreachable")


def main() -> int:
    key = _get(f"{SITE_URL}{INDEXNOW_KEY}.txt").strip()
    if key != INDEXNOW_KEY:
        print("::warning::key file on the site does not match INDEXNOW_KEY; skipped")
        return 0
    urls = sitemap_urls(_get(f"{SITE_URL}sitemap.xml"))
    if not urls:
        print("::warning::sitemap lists no URLs; skipped")
        return 0
    req = urllib.request.Request(ENDPOINT, data=json.dumps(payload(urls)).encode(), method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            print(f"IndexNow accepted {len(urls)} URLs (HTTP {r.status})")
    except urllib.error.HTTPError as e:
        print(f"::warning::IndexNow returned HTTP {e.code} for {len(urls)} URLs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
