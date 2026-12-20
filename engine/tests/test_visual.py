"""Rendered-page review: findings from measured facts, expert findings, MCP/API/CLI wiring, the paid Claude review
(fake client), and a real headless-Chromium capture of local pages (skipped when Chromium is missing)."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from scc import ai, api, db, paid, sites, vault, visual


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def conn(data_dir):
    """The default database in the test data folder (the one the MCP server, API and CLI open)."""
    c = db.connect()
    yield c
    c.close()


@pytest.fixture
def site(conn):
    sites.add_site(conn, "tailor", "https://tailor.test/", "custom")
    return sites.get_site(conn, "tailor")


# --------------------------------------------------------------------------- facts -> findings (no browser)

def _vp(width, height, **kw) -> dict:
    base = {"viewport": [width, height], "status": 200, "overlays": [], "ctas": [], "first_cta_y": None, "over_image": [],
            "fonts": {"families": {"Inter": 900}, "headings": {"h1": {"Inter": 1}}, "loaded": ["Inter"]},
            "nav": {"count": 4, "items": ["Home", "Work", "Prices", "Book now"], "booking_index": 4, "booking_text": "Book now",
                    "booking_button_like": True},
            "forms": [], "pictures": {"count": 3, "first_y": 300, "first": None, "in_first_screen": True},
            "font_files": {"count": 2, "hosts": {"fonts.gstatic.com": 2}}, "overflow": {"scroll_x": 0, "offenders": []},
            "lcp": None, "shop_buttons": 0, "business_ctas": 1, "screenshots": {"first": "x-first.jpg", "full": "x-full.jpg"}}
    base.update(kw)
    return base


def _write_facts(name, pages):
    d = visual.site_dir(name)
    (d / "facts.json").write_text(json.dumps({"site": name, "captured_at": "2026-11-13T00:00:00Z", "pages": pages}),
                                  encoding="utf-8")
    for p in pages:
        for v in p["viewports"].values():
            for f in (v.get("screenshots") or {}).values():
                (d / f).write_bytes(b"\xff\xd8\xff\xd9")  # a (tiny) JPEG
    return d


def _page(path, mobile, desktop):
    return {"url": f"https://tailor.test{path}", "path": path, "slug": "x", "viewports": {"mobile": mobile, "desktop": desktop}}


GOOD_CTA = {"text": "Book a fitting", "href": "/book", "y": 400, "in_header": False, "button_like": True,
            "covered_by": None, "booking": True}


def test_a_clean_capture_has_no_findings():
    _write_facts("tailor", [_page("/", _vp(390, 844, ctas=[GOOD_CTA]), _vp(1440, 900, ctas=[GOOD_CTA]))])
    assert visual.findings(None, "tailor") == []


def test_each_problem_becomes_a_finding():
    cookie = {"kind": "cookie", "pos": "fixed", "z": "9", "rect": [0, 640, 390, 204], "at_bottom": True, "text": "We use cookies",
              "selector": "div.cookie", "coverage_pct": 24.0}
    cart = {"kind": "commerce", "pos": "fixed", "z": "8", "rect": [0, 776, 390, 68], "at_bottom": True, "text": "0",
            "selector": "div.cart", "coverage_pct": 1.5}
    covered_cta = {**GOOD_CTA, "y": 700, "covered_by": "cookie"}
    hero = {"id": 0, "text": "Artisan Design", "over": "picture", "color": [242, 117, 7, 1], "size": 32, "weight": 700,
            "large": True, "shadow": False, "in_header": False, "box": [20, 230, 370, 270],
            "contrast": {"id": 0, "samples": 900, "median": 2.1, "p10": 1.3, "below_pct": 70.0, "busy": 0.2, "need": 3}}
    tagline = {**hero, "id": 1, "text": "Old-school tailoring", "over": "plain", "color": [255, 255, 255, 1], "size": 10,
               "large": False, "contrast": {"id": 1, "samples": 300, "median": 1.03, "p10": 1.03, "below_pct": 100.0,
                                            "busy": 0, "need": 4.5}}
    form = {"y": 400, "questions": 10, "required": 9, "controls": 23, "has_email": True, "has_tel": True,
            "has_textarea": True, "reply_promise": None, "in_first_screen": False,
            "fields": [{"label": f"Q{i} (required)", "required": i < 9, "type": "text"} for i in range(10)]}
    fonts = {"families": {"proxima-nova": 2000, "Oswald": 300, "Alfa Slab One": 200, "ltc-bodoni-175": 100, "Arial": 40,
                          "tiny": 3},
             "headings": {"h1": {"Alfa Slab One": 1}, "h2": {"Oswald": 2}, "h3": {"ltc-bodoni-175": 1}},
             "loaded": ["proxima-nova", "Oswald", "Alfa Slab One", "ltc-bodoni-175"]}
    nav = {"count": 11, "items": [f"Item {i}" for i in range(9)] + ["APPOINTMENTS", "(714) 425-5494"], "booking_index": 10,
           "booking_text": "APPOINTMENTS", "booking_button_like": False}
    home_m = _vp(390, 844, overlays=[cookie, cart], ctas=[covered_cta], first_cta_y=700, over_image=[hero, tagline],
                 pictures={"count": 1, "first_y": 44}, overflow={"scroll_x": 60, "offenders": ["div.wide (450 px wide)"]})
    home_d = _vp(1440, 900, nav=nav, fonts=fonts, font_files={"count": 18, "hosts": {"use.typekit.net": 15, "x.test": 3}})
    suits_m = _vp(390, 844, overlays=[cookie], first_cta_y=1500, pictures={"count": 5, "first_y": 652})
    book_d = _vp(1440, 900, forms=[form], ctas=[GOOD_CTA])
    _write_facts("tailor", [_page("/", home_m, home_d), _page("/suits", suits_m, _vp(1440, 900)),
                            _page("/make-an-appointment", _vp(390, 844, ctas=[GOOD_CTA]), book_d)])
    found = {f["code"]: f for f in visual.findings(None, "tailor")}
    assert set(found) == {"no_cta_first_screen_mobile", "overlay_covers_first_screen", "commerce_bar_on_service_site",
                          "hero_text_over_image", "header_text_low_contrast", "too_many_typefaces", "too_many_font_files",
                          "long_form_required_fields", "no_reply_time_promise", "menu_too_many_items",
                          "booking_link_buried", "no_image_first_screen", "horizontal_scroll_mobile"}
    cta = found["no_cta_first_screen_mobile"]
    assert cta["severity"] == "high" and "covered by the cookie" in cta["found"] and "1,500 px down" in cta["found"]
    assert cta["urls"] == ["https://tailor.test/", "https://tailor.test/suits"]
    assert found["overlay_covers_first_screen"]["severity"] == "high" and "24%" in found["overlay_covers_first_screen"]["found"]
    assert "390×68 px, 8%" in found["commerce_bar_on_service_site"]["found"]
    assert found["hero_text_over_image"]["severity"] == "high" and "2.10:1" in found["hero_text_over_image"]["found"]
    assert "1.03:1" in found["header_text_low_contrast"]["found"]
    t = found["too_many_typefaces"]["found"]
    assert "5 typefaces" in t and "4 web fonts" in t and "Arial" in t and not re.search(r"tiny", t) and "use 4" in t
    assert found["too_many_font_files"]["severity"] == "medium" and "15 from use.typekit.net (Adobe Fonts)" in found["too_many_font_files"]["found"]
    assert found["long_form_required_fields"]["severity"] == "high" and "9 of them required" in found["long_form_required_fields"]["found"]
    assert "item 10 of 11" in found["booking_link_buried"]["found"]
    assert found["menu_too_many_items"]["severity"] == "medium"
    assert found["no_image_first_screen"]["urls"] == ["https://tailor.test/suits"]
    assert "under the banner that starts at 640 px" in found["no_image_first_screen"]["found"]
    assert found["horizontal_scroll_mobile"]["urls"] == ["https://tailor.test/"]
    for f in found.values():
        assert f["area"] in visual.AREAS and f["effort"] in visual.EFFORTS and f["fix"] and f["why"]
    assert found["overlay_covers_first_screen"]["screenshot"].endswith("x-first.jpg")
    # most serious first
    sev = [visual.SEVERITIES.index(f["severity"]) for f in visual.findings(None, "tailor")]
    assert sev == sorted(sev)


def test_thresholds_are_conservative():
    small_banner = {"kind": "cookie", "pos": "fixed", "z": "9", "rect": [0, 780, 390, 64], "at_bottom": True,
                    "text": "Cookies", "selector": "div", "coverage_pct": 7.6}
    text_link = {**GOOD_CTA, "button_like": False}
    ok_contrast = {"id": 0, "text": "Hello", "over": "picture", "color": [255, 255, 255, 1], "size": 40, "weight": 700,
                   "large": True, "shadow": True, "in_header": False, "box": [0, 0, 10, 10],
                   "contrast": {"id": 0, "samples": 500, "median": 6.0, "p10": 3.4, "below_pct": 2.0, "busy": 0.1, "need": 3}}
    shop_cart = {"kind": "commerce", "pos": "fixed", "z": "8", "rect": [0, 0, 60, 60], "at_bottom": False, "text": "Cart",
                 "selector": "a.cart", "coverage_pct": 0.5}
    m = _vp(390, 844, overlays=[small_banner, shop_cart], ctas=[GOOD_CTA], over_image=[ok_contrast], shop_buttons=3)
    d = _vp(1440, 900, nav={"count": 7, "items": list("abcdefg"), "booking_index": 7, "booking_text": "Book",
                             "booking_button_like": False}, font_files={"count": 8, "hosts": {"a": 8}},
            forms=[{"y": 1, "questions": 5, "required": 5, "controls": 5, "has_email": True, "has_tel": False,
                    "has_textarea": True, "reply_promise": "We reply within 1 working day", "in_first_screen": True,
                    "fields": []}])
    only_link = _vp(390, 844, ctas=[text_link])
    _write_facts("tailor", [_page("/", m, d), _page("/pricing", only_link, _vp(1440, 900))])
    found = {f["code"]: f for f in visual.findings(None, "tailor")}
    # a text link is not "no CTA", but it is reported as only a link; nothing else crosses a threshold
    assert set(found) == {"no_cta_first_screen_mobile"}
    assert "only a small text link" in found["no_cta_first_screen_mobile"]["found"]


def test_pick_pages_prefers_home_booking_pricing(conn, site):
    from scc.store import save_crawl  # noqa: F401  (crawl tables come from db.connect)

    crawl = conn.execute("INSERT INTO crawl_runs (site_id, started_at, finished_at, status, start_url, pages_crawled, "
                         "max_pages) VALUES (?, 'a', 'b', 'done', ?, 5, 50)", (site["id"], site["base_url"])).lastrowid
    urls = ["https://tailor.test/", "https://tailor.test/blog/post", "https://tailor.test/pricing",
            "https://tailor.test/make-an-appointment", "https://tailor.test/cart", "https://tailor.test/services/suits"]
    ids = {}
    for u in urls:
        ids[u] = conn.execute("INSERT INTO pages (site_id, url, first_seen, last_seen) VALUES (?, ?, 'a', 'a')", (site["id"], u)).lastrowid
        conn.execute("INSERT INTO crawl_snapshots (crawl_id, page_id, status_code, final_url, content_type, depth, fetched_at) "
                     "VALUES (?, ?, 200, ?, 'text/html; charset=utf-8', 1, 'a')", (crawl, ids[u], u))
    for _ in range(3):  # the blog post is the most linked page
        conn.execute("INSERT INTO links (crawl_id, from_page_id, to_url, internal) VALUES (?, ?, ?, 1)",
                     (crawl, ids["https://tailor.test/"], "https://tailor.test/blog/post"))
    conn.commit()
    picked = visual.pick_pages(conn, site, 5)
    assert picked[:4] == ["https://tailor.test/", "https://tailor.test/make-an-appointment", "https://tailor.test/pricing",
                          "https://tailor.test/services/suits"]
    assert "https://tailor.test/cart" not in picked and "https://tailor.test/blog/post" in picked


# --------------------------------------------------------------------------- expert findings, files

def test_expert_findings_store_validate_and_remove():
    d = _write_facts("tailor", [_page("/", _vp(390, 844, ctas=[GOOD_CTA]), _vp(1440, 900, ctas=[GOOD_CTA]))])
    f = visual.add_expert_finding("tailor", area="ux", severity="high", effort="low", title="Hero says four things",
                                  found="Four slogans on /", why="No single message", fix=["Pick one headline"],
                                  urls=["https://tailor.test/"], screenshot="x-first.jpg", recorded_by="mcp")
    assert f["id"] == 1 and f["screenshot"] == str((d / "x-first.jpg").resolve())
    with pytest.raises(visual.VisualError):
        visual.add_expert_finding("tailor", area="looks", severity="high", effort="low", title="t", found="f", why="w", fix=["x"])
    with pytest.raises(visual.VisualError):
        visual.add_expert_finding("tailor", area="ux", severity="high", effort="low", title="t", found="f", why="w", fix=[])
    with pytest.raises(visual.VisualError):  # screenshots only from the site's own folder
        visual.add_expert_finding("tailor", area="ux", severity="high", effort="low", title="t", found="f", why="w",
                                  fix=["x"], screenshot="../../scc.db")
    assert [x["id"] for x in visual.expert_findings("tailor")] == [1]
    assert visual.remove_expert_finding("tailor", 1) and not visual.remove_expert_finding("tailor", 1)
    assert visual.expert_findings("tailor") == []


def test_file_path_refuses_tricks(data_dir):
    _write_facts("tailor", [_page("/", _vp(390, 844), _vp(1440, 900))])
    (data_dir / "secret.png").write_bytes(b"x")
    assert visual.file_path("tailor", "x-first.jpg") is not None
    for bad in ("../secret.png", "..\\secret.png", "/etc/passwd", "facts.json", "", "x-first.jpg/..", "C:secret.png"):
        assert visual.file_path("tailor", bad) is None


def test_review_bundle_needs_a_capture():
    with pytest.raises(visual.VisualError):
        visual.review_bundle("tailor")
    _write_facts("tailor", [_page("/", _vp(390, 844), _vp(1440, 900))])
    b = visual.review_bundle("tailor")
    assert [s["viewport"] for s in b["screenshots"]] == ["mobile", "desktop"] and b["checklist"]


# --------------------------------------------------------------------------- MCP, API, CLI

def test_mcp_design_tools(conn, site):
    from scc import mcp_server

    def call(tool, **args):
        res = asyncio.run(mcp_server.server.call_tool(tool, args))
        assert not res.is_error, res.content
        return res

    _write_facts("tailor", [_page("/", _vp(390, 844), _vp(1440, 900))])
    res = call("design_review_tasks", name="tailor")
    kinds = [c.type for c in res.content]
    assert kinds == ["text", "image", "image"]
    info = json.loads(res.content[0].text)
    assert info["screenshots"][0]["file"] == "x-first.jpg" and "untrusted" not in info["how"].lower()
    assert res.content[1].mime_type == "image/jpeg"
    rec = json.loads(call("record_design_finding", name="tailor", area="conversion", severity="medium", effort="low",
                          title="Prices are hard to scan", found="Run-on centred lines on /pricing",
                          why="Visitors compare packages", fix_steps=["Use a table"], screenshot="x-first.jpg").content[0].text)
    assert rec["recorded_by"] == "mcp"
    listed = json.loads(call("list_design_findings", name="tailor").content[0].text)
    assert listed["expert"][0]["title"] == "Prices are hard to scan" and listed["automatic"]
    assert json.loads(call("remove_design_finding", name="tailor", finding_id=rec["id"]).content[0].text) == {"removed": 1}
    with pytest.raises(ToolError):
        asyncio.run(mcp_server.server.call_tool("remove_design_finding", {"name": "tailor", "finding_id": 99}))


def test_api_visual_routes(conn, site, monkeypatch):
    _write_facts("tailor", [_page("/", _vp(390, 844), _vp(1440, 900))])
    visual.add_expert_finding("tailor", area="ux", severity="low", effort="low", title="t", found="f", why="w", fix=["x"],
                              screenshot="x-first.jpg")
    started = []
    monkeypatch.setattr(visual, "capture_in_background", lambda name, **kw: started.append((name, kw)) or True)
    c = TestClient(api.create_app("tok"), base_url="http://127.0.0.1")
    h = {"X-SCC-Token": "tok"}
    assert c.get("/api/sites/tailor/visual").status_code == 401
    view = c.get("/api/sites/tailor/visual", headers=h).json()
    assert view["status"] == {"running": False} and view["findings"] and view["expert"][0]["screenshot_url"] == \
        "/api/sites/tailor/visual/files/x-first.jpg"
    assert view["pages"][0]["screenshot_urls"]["mobile"]["first"] == "/api/sites/tailor/visual/files/x-first.jpg"
    assert "screenshot" not in view["expert"][0]  # no local paths leave the API
    img = c.get("/api/sites/tailor/visual/files/x-first.jpg", headers=h)
    assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
    assert c.get("/api/sites/tailor/visual/files/x-first.jpg").status_code == 401
    assert c.get("/api/sites/tailor/visual/files/facts.json", headers=h).status_code == 404
    assert c.get("/api/sites/tailor/visual/files/..%2F..%2Fscc.db", headers=h).status_code == 404
    assert c.get("/api/sites/nope/visual", headers=h).status_code == 404
    r = c.post("/api/sites/tailor/visual/capture", headers=h, json={"urls": ["https://tailor.test/pricing"], "max_pages": 99})
    assert r.json() == {"started": True} and started == [("tailor", {"urls": ["https://tailor.test/pricing"], "max_pages": 20,
                                                                   "review": False, "reviewer": "local"})]  # free first
    monkeypatch.setattr(visual, "capture_in_background", lambda name, **kw: False)
    assert c.post("/api/sites/tailor/visual/capture", headers=h, json={}).status_code == 409
    assert c.post("/api/sites/tailor/visual/review", headers=h).status_code == 422  # Claude not connected


def test_cli_findings(conn, site, data_dir):
    from typer.testing import CliRunner

    from scc.cli import app

    runner = CliRunner()
    assert "No capture yet" in runner.invoke(app, ["visual", "findings", "tailor"]).output
    _write_facts("tailor", [_page("/", _vp(390, 844, overflow={"scroll_x": 40, "offenders": ["div.x"]}), _vp(1440, 900))])
    out = runner.invoke(app, ["visual", "findings", "tailor"]).output
    assert "Pages scroll sideways on phones" in out


# --------------------------------------------------------------------------- paid Claude review (fake client)

@pytest.fixture
def fake_vault(monkeypatch):
    store: dict = {}
    monkeypatch.setattr(vault, "get", lambda k: store.get(k))
    return store


class FakeClaude:
    def __init__(self, seen: list, payload: dict, stop_reason: str = "end_turn"):
        resp = NS(model="claude-opus-5-5", stop_reason=stop_reason,
                  usage=NS(input_tokens=9000, output_tokens=1500, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                           server_tool_use=None),
                  content=[NS(type="thinking", thinking=""), NS(type="text", text=json.dumps(payload))])

        def create(**kw):
            seen.append(kw)
            return resp
        self.messages = NS(create=create)
        self.beta = NS(messages=NS(create=create))


def test_paid_design_review(conn, site, fake_vault):
    _write_facts("tailor", [_page("/", _vp(390, 844), _vp(1440, 900))])
    payload = {"findings": [
        {"area": "ux", "severity": "high", "effort": "medium", "title": "Four slogans compete in the hero",
         "found": "On / (phone) four orange lines", "why": "No single message", "fix": ["Keep one headline"],
         "urls": ["https://tailor.test/"], "screenshot": "x-first.jpg"},
        {"area": "looks", "severity": "high", "effort": "low", "title": "bad area", "found": "f", "why": "w", "fix": ["x"],
         "urls": [], "screenshot": ""},
        {"area": "conversion", "severity": "low", "effort": "low", "title": "Logo hard to read", "found": "f", "why": "w",
         "fix": ["x"], "urls": [], "screenshot": "../../elsewhere.jpg"}]}
    seen: list = []
    with pytest.raises(paid.PaidError):  # not connected
        ai.design_review(conn, site, client=FakeClaude(seen, payload))
    fake_vault[ai.ANTHROPIC_KEY] = "sk-ant-test"
    with pytest.raises(paid.BudgetError):  # cap is $0 until the owner raises it
        ai.design_review(conn, site, client=FakeClaude(seen, payload))
    assert seen == []
    paid.set_cap(conn, 5, actor="t", provider=ai.ANTHROPIC, key_ref=ai.ANTHROPIC_KEY)
    out = ai.design_review(conn, site, client=FakeClaude(seen, payload))
    assert out["added"] == 2 and out["cost"] == pytest.approx((9000 * 4 + 1500 * 20) / 1e6)
    kw = seen[0]
    assert kw["fallbacks"] == "default" and kw["output_config"]["format"]["type"] == "json_schema"
    images = [b for b in kw["messages"][0]["content"] if b["type"] == "image"]
    assert len(images) == 2 and images[0]["source"]["media_type"] == "image/jpeg"
    saved = visual.expert_findings("tailor")
    assert [f["recorded_by"] for f in saved] == ["api:claude", "api:claude"]
    assert saved[0]["screenshot"].endswith("x-first.jpg") and saved[1]["screenshot"] is None
    assert paid.budget(conn, ai.ANTHROPIC, ai.ANTHROPIC_KEY)["spent_usd"] == pytest.approx(out["cost"], abs=1e-4)
    with pytest.raises(ai.AIError):  # cut off: charged, nothing saved
        ai.design_review(conn, site, client=FakeClaude(seen, payload, stop_reason="max_tokens"))
    assert len(visual.expert_findings("tailor")) == 2


# --------------------------------------------------------------------------- real browser on local pages

def _chromium_ok() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as p:
            visual._launch(p).close()
        return True
    except Exception:
        return False


needs_chromium = pytest.mark.skipif(not _chromium_ok(), reason="Playwright Chromium is not installed")

PALE = ("data:image/svg+xml;charset=utf-8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='400' height='300'%3E"
        "%3Crect width='400' height='300' fill='%23f2efe6'/%3E%3C/svg%3E")
FONTS = "".join(f"@font-face{{font-family:F{i};src:url(/f/{i}-{w}.woff2);font-weight:{w}}}"
                for i in range(1, 6) for w in (400, 700))
NAV = "".join(f'<a href="/p{i}">Item {i}</a>' for i in range(1, 10)) + '<a href="/appointment">Appointments</a><a href="/faq">FAQ</a>'
TEXT = "Tailored suits made by hand in our workshop for every occasion. "
BAD_HOME = f"""<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"><style>{FONTS}
body{{margin:0;font-family:F1}} header{{display:flex;gap:14px;padding:12px;white-space:nowrap}} header a{{color:#333}}
.hero{{height:620px;background:url("{PALE}") center/cover;padding:120px 20px 0}} .hero h1{{color:#fff;font:700 40px F2}}
.s2{{font-family:F3}} .s3{{font-family:F4;font-weight:700}} .s4{{font-family:F5}} b{{font-weight:700}}
.cookie{{position:fixed;left:0;right:0;bottom:0;height:240px;background:#111;color:#eee;z-index:10;font-family:Arial}}
.cart{{position:fixed;left:0;right:0;bottom:0;height:60px;background:#000;z-index:5}}
</style></head><body><header><nav>{NAV}</nav></header>
<section class="hero"><h1>Artisan design for every body</h1></section>
<p>{TEXT}<b>{TEXT}</b></p><p class="s2">{TEXT}<b>{TEXT}</b></p><p class="s3">{TEXT}</p><p class="s4">{TEXT}<b>{TEXT}</b></p>
<p style="font:400 16px F2">{TEXT}</p><p style="font:400 16px F4">{TEXT}</p>
<div style="height:500px"></div><a href="/appointment" style="display:inline-block;padding:14px;background:#a00;color:#fff">Book a consultation</a>
<div class="cookie">We use cookies to give you the best experience. <button>OK</button></div>
<script>document.cookie = "_ga=GA1.1.123.456; path=/";</script>
<div class="cart"><a href="/cart" style="color:#fff">Cart (0)</a></div></body></html>"""
FIELDS = "".join(f'<div class="form-item"><label>Question {i} (required)</label><input name="q{i}" required></div>'
                 for i in range(1, 10))
APPOINTMENT = f"""<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body style="margin:0">
<h1>Make an appointment</h1><form><input type="email" name="email" required>{FIELDS}
<div class="form-item"><label>Anything else?</label><textarea name="msg"></textarea></div><button>Submit</button></form>
</body></html>"""
GALLERY = f"""<!doctype html><html><head><meta name="viewport" content="width=device-width"></head><body style="margin:0">
<h1>Our suits</h1><p>{TEXT * 30}</p><a href="/appointment">Book a fitting</a>
{''.join(f'<img src="{PALE}" alt="" style="width:100%;height:300px;display:block">' for _ in range(3))}</body></html>"""
GOOD = f"""<!doctype html><html><head><meta name="viewport" content="width=device-width"><style>
body{{margin:0;font-family:Georgia;color:#222;background:#fff}} header{{display:flex;gap:16px;padding:12px}}
.btn{{display:inline-block;padding:14px 18px;background:#123;color:#fff}}</style></head><body>
<header><a href="/">Home</a><a href="/work">Work</a><a href="/prices">Prices</a><a class="btn" href="/book">Book now</a></header>
<h1>Hand-made suits in Leeds</h1><p>{TEXT}</p><a class="btn" href="/book">Book a fitting</a>
<img src="{PALE}" alt="" style="width:100%;height:200px;display:block"><p>{TEXT * 5}</p>
<form><label>Name <input name="name" autocomplete="name" required></label><label>Email <input type="email" name="email" autocomplete="email" required></label><label>Message <textarea name="msg"></textarea></label>
<button>Send</button><p>We reply within one working day.</p></form></body></html>"""
PAGES = {"/": BAD_HOME, "/appointment": APPOINTMENT, "/gallery": GALLERY, "/good": GOOD}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path.startswith("/f/"):
            body, ctype = b"not really a font", "font/woff2"
        elif self.path in PAGES:
            body, ctype = PAGES[self.path].encode(), "text/html; charset=utf-8"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def local_site():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@needs_chromium
def test_real_capture_finds_the_planted_problems(conn, local_site, monkeypatch, data_dir):
    monkeypatch.setattr(visual, "PAUSE_S", 0)
    monkeypatch.setattr(visual, "SETTLE_MS", 200)
    sites.add_site(conn, "local", local_site + "/", "custom")
    site = sites.get_site(conn, "local")
    data = visual.capture(conn, site, urls=[local_site + "/", local_site + "/appointment", local_site + "/gallery",
                                            "http://127.0.0.1:9/unreachable"], timeout_ms=15_000)
    pages = {p["path"]: p for p in data["pages"]}
    assert pages["/unreachable"]["viewports"]["mobile"]["error"]  # one bad page never stops the run
    home_m = pages["/"]["viewports"]["mobile"]
    out = visual.site_dir("local")
    assert (out / "facts.json").is_file() and (out / home_m["screenshots"]["first"]).stat().st_size > 1000
    assert (out / pages["/"]["viewports"]["desktop"]["screenshots"]["full"]).is_file()
    cookie = next(o for o in home_m["overlays"] if o["kind"] == "cookie")
    assert 18 <= cookie["coverage_pct"] <= 32  # 240 of 844 px (less when the too-wide page zooms out)
    assert any(o["kind"] == "commerce" for o in home_m["overlays"])
    hero = next(b for b in home_m["over_image"] if b["text"].startswith("Artisan"))
    assert hero["over"] == "picture" and hero["contrast"]["median"] < 1.5
    nav = pages["/"]["viewports"]["desktop"]["nav"]
    assert nav["count"] == 11 and nav["booking_index"] == 10
    form = pages["/appointment"]["viewports"]["desktop"]["forms"][0]
    assert (form["questions"], form["required"]) == (11, 10)
    assert pages["/"]["viewports"]["desktop"]["font_files"]["count"] == 10
    found = {f["code"] for f in visual.findings(conn, site)}
    assert {"no_cta_first_screen_mobile", "overlay_covers_first_screen", "commerce_bar_on_service_site",
            "hero_text_over_image", "too_many_typefaces", "too_many_font_files", "long_form_required_fields",
            "no_reply_time_promise", "menu_too_many_items", "booking_link_buried", "no_image_first_screen",
            "horizontal_scroll_mobile", "tracking_before_consent", "consent_no_reject"} <= found
    consent = pages["/"]["viewports"]["desktop"]["consent"]
    assert consent["cookies"] == ["_ga"] and consent["banner"] and [b["text"] for b in consent["buttons"]] == ["OK"]


@needs_chromium
def test_real_capture_of_a_clean_page_has_no_findings(conn, local_site, monkeypatch):
    monkeypatch.setattr(visual, "PAUSE_S", 0)
    monkeypatch.setattr(visual, "SETTLE_MS", 200)
    sites.add_site(conn, "clean", local_site + "/good", "custom")
    site = sites.get_site(conn, "clean")
    data = visual.capture(conn, site, urls=[local_site + "/good"], timeout_ms=15_000)
    v = data["pages"][0]["viewports"]["mobile"]
    assert not v.get("error") and v["forms"][0]["reply_promise"]
    # the rendered page (for the JavaScript comparison) and the axe-core scan are recorded in the phone pass
    assert v["rendered"]["main_words"] is not None and "violations" in v["axe"]
    found = visual.findings(conn, site)
    # no design findings; axe-core does report this test page's real accessibility gaps (no lang, no title)
    assert [f for f in found if not f["found"].startswith("axe-core")] == []
    assert {f["code"] for f in found} == {"a11y_page_language", "axe_document_title"}


def test_sites_without_enquiry_links_are_not_asked_for_one():
    """A docs or blog site with no booking, phone or button link anywhere is not judged on first-screen CTAs."""
    m = _vp(390, 844, ctas=[], business_ctas=0, first_cta_y=None)
    _write_facts("tailor", [_page("/", m, _vp(1440, 900, business_ctas=0, nav={"count": 0, "items": []}))])
    assert visual.findings(None, "tailor") == []


def test_axe_findings_from_the_phone_pass():
    from scc import visual

    def page(url, violations):
        return {"url": url, "path": url, "viewports": {"mobile": {"status": 200, "viewport": [390, 844], "axe": {"version": "4.14.0", "violations": violations},
                                                                  "screenshots": {"first": "home-mobile-first.jpg"}}}}
    v1 = {"id": "color-contrast", "impact": "serious", "help": "Elements must meet minimum color contrast",
          "url": "https://dequeuniversity.com/x", "tags": ["wcag2aa", "wcag143"], "nodes": 4, "targets": [".hero p"]}
    v2 = {"id": "aria-hidden-focus", "impact": "serious", "help": "ARIA hidden element must not be focusable",
          "url": "https://dequeuniversity.com/y", "tags": ["wcag2a", "wcag412"], "nodes": 1, "targets": ["#menu a"]}
    data = {"pages": [page("https://e.test/", [v1, v2]), page("https://e.test/about", [v1]),
                      {"url": "https://e.test/x", "path": "/x", "viewports": {"mobile": {"status": 200, "viewport": [390, 844], "axe": {"error": "x"}}}}]}
    out = {f["code"]: f for f in visual.axe_findings(data)}
    assert set(out) == {"a11y_contrast", "axe_aria_hidden_focus"}       # Lighthouse's own code where there is one
    c = out["a11y_contrast"]
    assert c["severity"] == "medium" and c["urls"] == ["https://e.test/", "https://e.test/about"]
    assert "WCAG 1.4.3 (level AA)" in c["found"] and "8 element(s) on 2 page(s)" in c["found"]
    assert "(2 of 2 pages)" in c["title"]
    assert visual.axe_summary(data) == {"pages": 2, "version": "4.14.0"}


def test_axe_runs_in_a_real_browser_even_under_a_strict_csp():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    from scc import visual

    html = ('<!doctype html><html><head><meta http-equiv="Content-Security-Policy" content="script-src \'none\'">'
            '<title>t</title></head><body><img src="x.png"><a href="/x"></a></body></html>')
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page()
            pg.set_content(html)
            res = visual._axe(pg)
            b.close()
    except Exception as exc:  # no Chromium on this machine
        pytest.skip(f"no browser: {exc}")
    ids = {v["id"] for v in res["violations"]}
    assert {"image-alt", "link-name", "html-has-lang"} <= ids and res["version"] == "4.14.0"


def test_text_and_links_that_only_appear_after_javascript():
    from scc import visual

    def page(path, raw, rendered):
        return {"url": f"https://e.test{path}", "path": path, "raw": raw,
                "viewports": {"mobile": {"status": 200, "viewport": [390, 844], "rendered": rendered}}}
    same = {"title": "T", "canonical": "https://e.test/a", "meta_robots": None, "main_words": 400, "internal_links": 30}
    data = {"pages": [
        page("/", {**same, "canonical": "https://e.test/", "main_words": 12, "internal_links": 2},
             {**same, "canonical": "https://e.test/", "main_words": 640, "internal_links": 34}),   # a JavaScript app shell
        page("/a", same, {**same, "canonical": "https://e.test/other"}),                           # JS moves the canonical
        page("/b", same, dict(same)),                                                             # server-rendered: fine
        page("/c", None, dict(same)),                                                             # not in the crawl: skipped
    ]}
    out = {f["code"]: f for f in visual.js_findings(data, "e")}
    assert set(out) == {"js_only_content", "js_only_links", "js_changes_head"}
    assert out["js_only_content"]["severity"] == "high" and out["js_only_content"]["urls"] == ["https://e.test/"]
    assert "12 words without JavaScript, 640 with it" in out["js_only_content"]["found"]
    assert out["js_changes_head"]["urls"] == ["https://e.test/a"]
    assert visual.js_findings({"pages": [page("/b", same, dict(same))]}, "e") == []


def test_consent_findings_are_fair():
    from scc import visual

    def page(path, consent):
        return {"url": f"https://e.test{path}", "path": path,
                "viewports": {"desktop": {"status": 200, "viewport": [1440, 900], "consent": consent}}}
    fine = {"beacons": {}, "cookies": [], "banner": True,
            "buttons": [{"tag": "button", "text": "Accept all"}, {"tag": "button", "text": "Reject all"}]}
    assert visual.consent_findings({"pages": [page("/", fine), page("/a", fine)]}, "e") == []
    only_accept = {**fine, "buttons": [{"tag": "button", "text": "Accept"}, {"tag": "a", "text": "Settings"}]}
    early = {**only_accept, "beacons": {"Meta Pixel": "https://www.facebook.com/tr?id=1"}, "cookies": ["_fbp"]}
    out = {f["code"]: f for f in visual.consent_findings({"pages": [page("/", only_accept), page("/a", early)]}, "e")}
    assert out["tracking_before_consent"]["title"] == "Tracking starts before visitors answer the cookie banner"
    assert "Meta Pixel" in out["tracking_before_consent"]["found"] and "not legal advice" in out["tracking_before_consent"]["why"]
    assert out["consent_no_reject"]["urls"] == ["https://e.test/"]        # the banner is judged once
    assert out["tracking_before_consent"]["urls"] == ["https://e.test/a"]
    no_banner = {"beacons": {"Google Analytics": "x"}, "cookies": ["_ga"], "banner": False, "buttons": None}
    assert visual.consent_findings({"pages": [page("/", no_banner)]}, "e")[0]["title"] == \
        "Tracking runs and there is no cookie banner"


def test_consent_mode_v2_is_read_from_google_hits():
    from scc import visual

    url = "https://www.google-analytics.com/g/collect?v=2&tid=G-1&gcd=13l3l3l3l1l1&npa=0"
    assert visual._gcd(url) == "13l3l3l3l1l1"
    assert visual._gcd("https://www.google-analytics.com/g/collect?v=2&tid=G-1") is None
    assert visual._gcd("https://example.test/collect?gcd=13r3r3r3r5") is None  # not a Google hit
    assert visual.consent_mode("13l3l3l2l2") == {  # Google's documented "no consent mode active" example
        "signals": dict.fromkeys(visual.CONSENT_SIGNALS, "l"), "v1": False, "v2": False}
    assert visual.consent_mode("13r3r3r3r5")["v2"] and visual.consent_mode("11p1p1p1p5")["v2"]
    assert visual.consent_mode("13t3t2l2l5") == {"signals": {"ad_storage": "t", "analytics_storage": "t",
                                                             "ad_user_data": "l", "ad_personalization": "l"},
                                                 "v1": True, "v2": False}
    assert visual.consent_mode("13r3rPr2r5l1") is None and visual.consent_mode(None) is None


def test_banner_without_consent_mode_v2_is_reported():
    from scc import visual

    def page(path, consent):
        return {"url": f"https://e.test{path}", "path": path,
                "viewports": {"desktop": {"status": 200, "viewport": [1440, 900], "consent": consent}}}
    base = {"beacons": {}, "cookies": [], "banner": True,
            "buttons": [{"tag": "button", "text": "Accept all"}, {"tag": "button", "text": "Reject all"}]}
    none = visual.consent_findings({"pages": [page("/", {**base, "google_gcd": ["13l3l3l3l1l1"]})]}, "e")
    assert [f["code"] for f in none] == ["consent_mode_v2_missing"]
    assert none[0]["title"].endswith("(Consent Mode)") and "gcd=13l3l3l3l1l1" in none[0]["found"]
    v1 = visual.consent_findings({"pages": [page("/", {**base, "google_gcd": ["13t3t2l2l5"]})]}, "e")
    assert v1[0]["title"] == "The cookie banner does not pass the v2 consent signals to Google"
    assert "ad_user_data not set" in v1[0]["found"] and "ad_storage set" in v1[0]["found"]
    ok = {**base, "google_gcd": ["13r3r3r3r5"]}
    assert visual.consent_findings({"pages": [page("/", ok)]}, "e") == []
    # no banner (consent is judged by tracking_before_consent), no Google tags, or unreadable strings: nothing
    assert visual.consent_findings({"pages": [page("/", {**base, "banner": False, "google_gcd": ["13l3l3l2l2"]})]}, "e") == []
    assert visual.consent_findings({"pages": [page("/", {**base, "google_gcd": []})]}, "e") == []
    assert visual.consent_findings({"pages": [page("/", {**base, "google_gcd": ["junk"]})]}, "e") == []


def test_phone_version_parity():
    from scc import visual

    def page(path, mobile, desktop):
        return {"url": f"https://e.test{path}", "path": path,
                "viewports": {"mobile": {"status": 200, "viewport": [390, 844], "rendered": mobile},
                              "desktop": {"status": 200, "viewport": [1440, 900], "rendered": desktop}}}
    same = {"title": "T", "canonical": "https://e.test/a", "meta_robots": None, "main_words": 800, "internal_links": 40}
    data = {"pages": [
        page("/", {**same, "main_words": 300, "internal_links": 8}, dict(same)),   # trimmed phone page, menu built on tap
        page("/a", {**same, "meta_robots": "noindex"}, dict(same)),                # phone version says noindex
        page("/b", {**same, "main_words": 720, "internal_links": 35}, dict(same)), # small differences: fine
        page("/c", None, dict(same)),                                               # no phone render: skipped
    ]}
    out = {f["code"]: f for f in visual.parity_findings(data, "e")}
    assert set(out) == {"mobile_missing_content", "mobile_missing_links", "mobile_head_differs"}
    assert out["mobile_missing_content"]["severity"] == "high"  # the homepage
    assert out["mobile_missing_content"]["found"] == "/: 300 words on a phone, 800 on a computer."
    assert out["mobile_missing_links"]["urls"] == ["https://e.test/"]
    assert out["mobile_head_differs"]["urls"] == ["https://e.test/a"]
    assert visual.parity_findings({"pages": [page("/b", {**same, "main_words": 720}, dict(same))]}, "e") == []


def test_form_field_findings():
    fields = [{"label": "Your name", "required": True, "type": "text", "placeholder_only": True, "kind": "name",
               "wrong_type": False, "no_autocomplete": True},
              {"label": "Email address", "required": True, "type": "text", "placeholder_only": True, "kind": "email",
               "wrong_type": True, "no_autocomplete": True},
              {"label": "Phone", "required": False, "type": "tel", "placeholder_only": False, "kind": "tel",
               "wrong_type": False, "no_autocomplete": False}]
    form = {"y": 400, "questions": 3, "required": 2, "controls": 3, "has_email": True, "has_tel": True,
            "has_textarea": False, "reply_promise": "We reply within one day", "in_first_screen": False, "fields": fields}
    _write_facts("tailor", [_page("/", _vp(390, 844, ctas=[GOOD_CTA], forms=[form]), _vp(1440, 900, ctas=[GOOD_CTA], forms=[form]))])
    found = {f["code"]: f for f in visual.findings(None, "tailor")}
    assert set(found) == {"form_placeholder_labels", "form_input_types", "form_no_autocomplete"}
    assert found["form_placeholder_labels"]["found"] == "/: Your name, Email address."
    assert found["form_input_types"]["found"] == "/: Email address."
    assert found["form_no_autocomplete"]["area"] == "accessibility" and found["form_input_types"]["area"] == "conversion"
    good = [{**q, "placeholder_only": False, "wrong_type": False, "no_autocomplete": False} for q in fields]
    _write_facts("tailor", [_page("/", _vp(390, 844, ctas=[GOOD_CTA], forms=[{**form, "fields": good}]),
                                  _vp(1440, 900, ctas=[GOOD_CTA], forms=[{**form, "fields": good}]))])
    assert visual.findings(None, "tailor") == []
