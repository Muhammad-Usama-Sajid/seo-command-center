from __future__ import annotations

from scc.crawler import Crawler, normalize_url, parse_html, site_key

from .conftest import BASE


def run(transport, **kw):
    import asyncio
    return asyncio.run(Crawler(BASE, delay=0, transport=transport, **kw).run())


def test_normalize_url():
    assert normalize_url("HTTPS://Example.COM") == "https://example.com/"
    assert normalize_url("https://example.com:443/a#frag") == "https://example.com/a"
    assert normalize_url("http://example.com:8080/a") == "http://example.com:8080/a"
    assert normalize_url("/a?utm_source=x&id=2&gclid=y", "https://example.com/b") == "https://example.com/a?id=2"
    assert normalize_url("mailto:x@example.com") is None
    assert normalize_url("javascript:void(0)") is None
    assert normalize_url("http://[bad") is None


def test_site_key_ignores_www():
    assert site_key("https://www.Example.com/x") == site_key("http://example.com") == "example.com"


def test_parse_html_fields():
    html = """<html><head><base href="https://example.com/dir/"><title> T </title>
      <meta name="Description" content=" d ">
      <link rel="Canonical" href="page"></head>
      <body><h1>A</h1><a href="x" rel="nofollow ugc">X</a><a href="https://elsewhere.com/"><img alt="logo"></a>
      <script>var words = "not counted";</script>one two</body></html>"""
    out = parse_html(html, "https://example.com/dir/page", "example.com")
    assert out["title"] == "T"
    assert out["meta_description"] == "d"
    assert out["canonical"] == "https://example.com/dir/page"
    links = {l.url: l for l in out["links"]}
    assert links["https://example.com/dir/x"].nofollow and links["https://example.com/dir/x"].internal
    assert links["https://elsewhere.com/"].anchor == "logo"
    assert not links["https://elsewhere.com/"].internal
    assert "counted" not in str(out["word_count"]) and out["word_count"] == 4  # A X one two


def test_crawl_site(transport):
    r = run(transport)
    assert r.robots_status == "ok"
    assert r.sitemaps_loaded == [f"{BASE}/sitemap.xml"]
    # image:loc entries are not page URLs
    assert r.sitemap_urls == {f"{BASE}/", f"{BASE}/about", f"{BASE}/orphan"}

    p = r.pages
    # robots.txt respected, other hosts and static files never fetched
    assert f"{BASE}/private/secret" not in p
    assert f"{BASE}/private/secret" in r.robots_blocked
    assert not any("other.test" in u or u.endswith(".png") for u in p)

    # tracking params stripped; redirect recorded, destination crawled
    old = p[f"{BASE}/old"]
    assert old.status == 200 and old.final_url == f"{BASE}/new"
    assert old.redirect_chain == [(f"{BASE}/old", 301)]
    assert p[f"{BASE}/new"].word_count >= 300

    assert p[f"{BASE}/missing"].status == 404
    assert p[f"{BASE}/about"].h1s == ["About", "Team"]

    # click depth: redirects are free, orphans (sitemap-only) have no depth
    assert p[f"{BASE}/"].depth == 0
    assert p[f"{BASE}/new"].depth == 1
    assert p[f"{BASE}/deep/4"].depth == 5
    assert p[f"{BASE}/orphan"].depth is None
    assert not r.truncated


def test_max_pages_truncates(transport):
    r = run(transport, max_pages=3)
    assert len(r.pages) == 3
    assert r.truncated


def test_robots_can_be_ignored(transport):
    r = run(transport, respect_robots=False)
    assert f"{BASE}/private/secret" in r.pages
    assert r.robots_blocked == []


def test_progress_callback(transport):
    calls = []
    run(transport, on_page=lambda done, queued: calls.append((done, queued)))
    assert calls and calls[-1][0] == 10
    assert all(done <= queued for done, queued in calls)
