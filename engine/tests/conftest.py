from __future__ import annotations

import os

import httpx
import pytest

from scc import db

os.environ["SCC_NO_NOTIFY"] = "1"  # tests never pop real desktop notifications
os.environ["SCC_NO_VISUAL"] = "1"  # tests never start a background browser after a crawl
os.environ["SCC_NO_CLAUDE"] = "1"  # tests never start the real Claude Code (fixer tests pass a fake runner)


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    """Tests never reach the internet: a real lookup would make them slow and flaky. Local addresses still work
    (the demo and Launch Mode tests run real servers on this PC)."""
    import socket

    real = socket.getaddrinfo

    def guarded(host, *args, **kwargs):
        h = host.decode() if isinstance(host, bytes) else str(host or "")
        if h in ("localhost", "") or h.startswith("127.") or h == "::1" or h.endswith(".localhost"):
            return real(host, *args, **kwargs)
        raise socket.gaierror(f"tests may not reach the internet ({h})")

    monkeypatch.setattr(socket, "getaddrinfo", guarded)

BASE = "https://example.test"

ROBOTS = f"""User-agent: *
Disallow: /private/

User-agent: GPTBot
User-agent: PerplexityBot
Disallow: /
Sitemap: {BASE}/sitemap.xml
"""

SITEMAP = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
  <url><loc>{BASE}/</loc><image:image><image:loc>{BASE}/hero.jpg</image:loc></image:image></url>
  <url><loc>{BASE}/about</loc></url>
  <url><loc>{BASE}/orphan</loc></url>
</urlset>"""


def page(title: str, body: str, head: str = "") -> str:
    return (f"<html><head><title>{title}</title>{head}</head>"
            f"<body>{body}</body></html>")


PAGES = {
    "/": page("Home", """
        <h1>Welcome</h1>
        <a href="/about">About us</a>
        <a href="/old?utm_source=x">Old page</a>
        <a href="/private/secret">Secret</a>
        <a href="/missing">Missing</a>
        <a href="https://other.test/">Partner</a>
        <a href="mailto:hi@example.test">Mail</a>
        <a href="#top">Top</a>
        <a href="/logo.png">Logo</a>
    """, '<meta name="description" content="Home page">'
         '<script type="application/ld+json">{"@context": "https://schema.org", '
         '"@graph": [{"@type": "Organization", "name": "Ex"}, {"@type": "WebSite"}]}</script>'),
    "/about": page("About", '<h1>About</h1><h1>Team</h1><a href="/deep/1">More</a>',
                   '<link rel="canonical" href="/about">'
                   '<script type="application/ld+json">{"@type": "AboutPage",</script>'),
    "/new": page("New", "<h1>New</h1><p>" + "word " * 300 + "</p>",
                 '<meta name="description" content="New page">'),
    "/deep/1": page("Deep", '<h1>D1</h1><a href="/deep/2">next</a>'),
    "/deep/2": page("Deep", '<h1>D2</h1><a href="/deep/3">next</a>'),
    "/deep/3": page("Deep 3", '<h1>D3</h1><a href="/deep/4">next</a>'),
    "/deep/4": page("Deep 4", "<h1>D4</h1>", '<meta name="robots" content="noindex">'),
    "/orphan": page("Orphan", "<h1>Lonely</h1>"),
}


def handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    # Like a real HTTPS site: http:// and www. redirect to the one canonical host.
    if request.url.scheme == "http" or request.url.host.startswith("www."):
        return httpx.Response(301, headers={"location": f"{BASE}{path}"})
    if path == "/robots.txt":
        return httpx.Response(200, text=ROBOTS)
    if path == "/sitemap.xml":
        return httpx.Response(200, text=SITEMAP, headers={"content-type": "application/xml"})
    if path == "/old":
        return httpx.Response(301, headers={"location": f"{BASE}/new"})
    if path in PAGES:
        return httpx.Response(200, text=PAGES[path], headers={"content-type": "text/html; charset=utf-8"})
    return httpx.Response(404, text="not found", headers={"content-type": "text/html"})


@pytest.fixture
def transport() -> httpx.MockTransport:
    return httpx.MockTransport(handler)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    yield c
    c.close()
