"""Share images (og:image): sizes read from the file header, and whether each one loads and is big enough."""

from __future__ import annotations

import asyncio
import struct

import httpx

from scc import audit_report, checks, sites
from scc.crawler import Crawler, image_size
from scc.store import save_crawl

BASE = "https://cafe.example"


def png(w: int, h: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 50


def jpeg(w: int, h: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc2" + struct.pack(">HBHH", 17, 8, h, w) + b"\x03" + b"\x00" * 9
    return b"\xff\xd8" + app0 + sof + b"\xff\xda" + b"\x00" * 20


def test_image_sizes_from_headers():
    assert image_size(png(1200, 630)) == (1200, 630)
    assert image_size(jpeg(1600, 900)) == (1600, 900)  # progressive JPEG after an APP0 block
    assert image_size(b"GIF89a" + struct.pack("<HH", 300, 200) + b"\x00" * 10) == (300, 200)
    riff = lambda kind, body: b"RIFF" + struct.pack("<I", 100) + b"WEBP" + kind + struct.pack("<I", 90) + body  # noqa: E731
    lossy = riff(b"VP8 ", b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", 1200, 630) + b"\x00" * 10)
    assert image_size(lossy) == (1200, 630)
    bits = (1200 - 1) | ((630 - 1) << 14)
    lossless = riff(b"VP8L", b"\x2f" + struct.pack("<I", bits) + b"\x00" * 10)
    assert image_size(lossless) == (1200, 630)
    extended = riff(b"VP8X", b"\x00" * 4 + (1199).to_bytes(3, "little") + (629).to_bytes(3, "little") + b"\x00" * 10)
    assert image_size(extended) == (1200, 630)
    assert image_size(b"<html>not an image</html>") is None and image_size(b"") is None


def page(title: str, image: str, declared: tuple[int, int] | None = None) -> str:
    size = (f'<meta property="og:image:width" content="{declared[0]}">'
            f'<meta property="og:image:height" content="{declared[1]}">') if declared else ""
    return (f'<html lang="en"><head><title>{title} | Cafe Example in Leeds</title>'
            f'<meta property="og:image" content="{image}">{size}</head>'
            f'<body><h1>{title}</h1><a href="/menu">Menu</a> <a href="/about">About</a> <a href="/events">Events</a></body></html>')


def test_share_images_that_fail_or_are_too_small(conn):
    pages = {"/": page("Home", "/img/logo.png", (1200, 630)), "/menu": page("Menu", "https://cafe.example/img/menu.jpg"),
             "/about": page("About", "https://cafe.example/img/missing.jpg"), "/events": page("Events", "/img/events.png")}
    files = {"/img/logo.png": (png(500, 500), "image/png"), "/img/menu.jpg": (jpeg(1200, 630), "image/jpeg"),
             "/img/events.png": (png(1200, 630), "text/html")}
    fetched = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path in pages:
            return httpx.Response(200, html=pages[req.url.path])
        if req.url.path in files:
            fetched.append(req.url.path)
            body, kind = files[req.url.path]
            return httpx.Response(200, content=body, headers={"content-type": kind})
        return httpx.Response(404, text="not found")

    sid = sites.add_site(conn, "cafe", BASE + "/", "custom")
    result = asyncio.run(Crawler(BASE + "/", delay=0, transport=httpx.MockTransport(handler)).run())
    images = {x["url"].rsplit("/", 1)[-1]: x for x in result.site_facts["og_images"]}
    assert images["logo.png"]["size"] == [500, 500] and images["menu.jpg"]["size"] == [1200, 630]
    assert images["missing.jpg"]["status"] == 404
    assert fetched.count("/img/logo.png") == 1  # each image is fetched once, however many pages use it
    save_crawl(conn, sid, result, started_at="2026-11-14T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    found = {(i["code"], i["url"].removeprefix(BASE)) for i in checks.open_issues(conn, sid) if i["code"].startswith("og_image_")}
    assert ("og_image_small", "/") in found and ("og_image_logo", "/") in found
    assert ("og_image_broken", "/about") in found  # 404
    assert ("og_image_broken", "/events") in found  # served as a web page, not an image
    assert not {c for c, u in found if u == "/menu"}  # 1200×630 JPEG: fine
    assert audit_report._detail_text("og_image_small", {"size": [500, 500], "declared": [1200, 630]}) == \
        "the share image is 500×500 px (square), though the page says 1200×630"
