"""Speed tests before launch: the preview is tested (not the future domain), and a page Chrome cannot open is
explained in plain words instead of Lighthouse's CHROME_INTERSTITIAL_ERROR."""

from __future__ import annotations

from scc import launch, sites, speed
from scc.speed import SpeedResult


def launch_site(conn):
    sites.add_site(conn, "icy", "https://icy.example/", "custom")
    sites.update_config(conn, "icy", launch={"preview_url": "http://localhost:4321/", "started_at": "2026-11-15T00:00:00Z",
                                             "launched_at": None})
    return sites.get_site(conn, "icy")


def test_preview_address():
    assert speed._on_preview("https://icy.example/blog/?p=2", "https://icy.example/", "http://localhost:4321/") == \
        "http://localhost:4321/blog/?p=2"
    assert speed._on_preview("https://other.example/", "https://icy.example/", "http://localhost:4321/") == \
        "https://other.example/"


def test_launch_site_tests_its_preview(conn, monkeypatch):
    site = launch_site(conn)
    monkeypatch.setattr(launch, "check_preview", lambda url: {"ok": True, "error": None})
    seen = []

    def runner(url, device):
        seen.append(url)
        return SpeedResult(url, device, "lighthouse", scores={"performance": 90}, lab={"lcp_ms": 1200})
    out = speed.test_site(conn, site, urls=["https://icy.example/", "https://icy.example/about/"], runner=runner)
    assert seen == ["http://localhost:4321/", "http://localhost:4321/about/"]
    assert [r.url for r in out] == ["https://icy.example/", "https://icy.example/about/"]   # stored under the real address
    assert all(r.source == "lighthouse (preview)" for r in out)


def test_stopped_preview_says_so_and_runs_nothing(conn, monkeypatch):
    site = launch_site(conn)
    monkeypatch.setattr(launch, "check_preview", lambda url: {"ok": False, "error": "Nothing answers at http://localhost:4321/"})
    out = speed.test_site(conn, site, urls=["https://icy.example/"],
                          runner=lambda u, d: (_ for _ in ()).throw(AssertionError("must not run")))
    assert "preview is not running" in out[0].error and "Nothing answers" in out[0].error


def test_unreachable_page_is_explained(monkeypatch):
    monkeypatch.setattr(speed, "page_timing", lambda url, timeout=60: {"error": "ConnectError"})
    msg = speed._unreachable_message("https://icy.example/")
    assert "icy.example can't be reached" in msg and "Launch Mode" in msg
    monkeypatch.setattr(speed, "page_timing", lambda url, timeout=60: {"status": 200, "first_byte_s": 0.2, "total_s": 0.3})
    assert "certificate" in speed._unreachable_message("https://icy.example/")
