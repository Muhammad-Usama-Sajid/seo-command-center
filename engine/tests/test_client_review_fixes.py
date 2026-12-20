"""False alarms found by hand in the fattirehousela.com client audit (a Squarespace shop), each pinned down here
with a small copy of the real page code."""

from __future__ import annotations

import asyncio

import httpx

from scc import audit_report, checks, visual
from scc.crawler import Crawler, parse_html

HOME = "https://shop.example/"
PRODUCT = """<html><head><title>Joletire 26x4 Fat Tire | Fat Tire House</title></head><body><main>
<h1>Joletire 26x4 Fat Tire</h1><p>Off-road tire.</p>
<div class="product-add-to-cart"><div class="sqs-add-to-cart-button" role="button" tabindex="0">Add To Cart</div></div>
<div class="product-reviews"><img class="reviewImg" data-testid="review-img"/></div>
<img data-src="https://images.example/a.jpg" alt="Tire">
</main><footer>Contact Details Location: 14151 Ramona Blvd #2B, Baldwin Park, CA 91706</footer></body></html>"""


def test_squarespace_product_page_is_read_right():
    f = parse_html(PRODUCT, HOME + "shopnow/store/p/joletire", "shop.example")["facts"]
    assert f["images_empty_src"] == 0          # a script-filled <img> and data-src lazy loading are normal
    assert f["ctas"] >= 1                      # "Add To Cart" built from a div with role=button
    assert f["review_widget"] is True          # reviews load by script; the widget is in the code
    assert f["address"] is True                # the visible footer address counts as contact details


def test_a_truly_empty_src_is_still_reported():
    f = parse_html('<html><body><main><img src="" alt="x"><img src="  " alt="y"></main></body></html>',
                   HOME, "shop.example")["facts"]
    assert f["images_empty_src"] == 2


def test_brand_is_the_name_the_site_uses_not_leftover_structured_data():
    hf = {"brand_names": ["Puff And Pass"], "website_name": "Fat Tire House", "og_site_name": "Fat Tire House"}
    assert checks.brand_name(hf, "https://fattirehousela.com/") == "Fat Tire House"
    assert checks.schema_name_wrong(hf, "https://fattirehousela.com/") == {"schema_name": "Puff And Pass",
                                                                          "site_name": "Fat Tire House"}
    # a keyword site name is not taken for the brand: the business name still wins (no domain match either way)
    tailor = {"brand_names": ["The Cutting Room Bespoke"], "website_name": "Bespoke Custom Made Suits in Los Angeles"}
    assert checks.brand_name(tailor, "https://tailor.example/") == "The Cutting Room Bespoke"
    assert checks.schema_name_wrong(tailor, "https://tailor.example/") is None


def test_one_off_server_error_is_asked_again():
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/flaky":
            calls["n"] += 1
            return httpx.Response(503) if calls["n"] == 1 else httpx.Response(200, html="<html><title>Flaky</title></html>")
        if req.url.path == "/":
            return httpx.Response(200, html='<html><title>Home</title><body><a href="/flaky">x</a></body></html>')
        return httpx.Response(404)
    res = asyncio.run(Crawler(HOME, delay=0, transport=httpx.MockTransport(handler)).run())
    assert res.pages[HOME + "flaky"].status == 200 and calls["n"] == 2


def _vp(width, height, boxes):
    return {"status": 200, "viewport": [width, height], "screenshots": {}, "over_image": boxes, "ctas": [],
            "overlays": [], "forms": []}


def test_contrast_misread_on_one_screen_is_not_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    notice = {"id": 0, "text": "All transactions conducted within California are subject to sales tax", "over": "plain",
              "color": [255, 255, 255, 1], "size": 13, "large": False, "shadow": False, "in_header": True, "box": [0, 0, 1, 1]}
    phone = dict(notice, contrast={"samples": 4000, "median": 1.25, "p10": 1.25, "below_pct": 100, "busy": 0, "need": 4.5})
    desk = dict(notice, contrast={"samples": 9000, "median": 21.0, "p10": 21.0, "below_pct": 0, "busy": 0, "need": 4.5})
    real = {"id": 1, "text": "SHOP NOW", "over": "plain", "color": [0, 0, 0, 1], "size": 19, "large": False,
            "shadow": False, "in_header": True, "box": [0, 0, 1, 1],
            "contrast": {"samples": 169, "median": 1.64, "p10": 1.64, "below_pct": 100, "busy": 0, "need": 4.5}}
    visual._write(visual.site_dir("fth") / "facts.json", {"site": "fth", "captured_at": "2026-11-16T00:00:00Z", "pages": [
        {"url": HOME, "path": "/", "viewports": {"mobile": _vp(390, 844, [phone, real]), "desktop": _vp(1440, 900, [desk])}}]})
    found = [f for f in visual.findings(None, "fth") if f["code"] == "header_text_low_contrast"]
    assert len(found) == 1 and "SHOP NOW" in found[0]["found"] and "California" not in found[0]["found"]
    # the page's own colours pass (white on black): a misread screenshot is not reported either
    css_ok = dict(phone, css_bg=[0, 0, 0, 1])
    visual._write(visual.site_dir("fth") / "facts.json", {"site": "fth", "captured_at": "2026-11-16T00:00:00Z", "pages": [
        {"url": HOME, "path": "/", "viewports": {"mobile": _vp(390, 844, [css_ok])}}]})
    assert not [f for f in visual.findings(None, "fth") if f["code"] == "header_text_low_contrast"]


def test_page_cards_catch_wrong_titles_and_popup_headings():
    def card(url, title, h1):
        row = {"facts": "{}", "title": title, "meta_description": "A description long enough to pass the length check "
               "for a search snippet, written for people.", "h1": h1, "h1_count": 1, "word_count": 400, "depth": 1}
        return audit_report._page_data(url, row, {}, {}, {}, 3, None, None)
    home = card(HOME, "Best E-Bike Fat Tire Supplier In USA | Fat Tire House", "PROMOS")
    assert home["h1"]["status"] != audit_report.GOOD and "pop-up" in " ".join(home["h1"]["reasons"])
    ret = card(HOME + "return-policy", "Privacy Policy 1", "Return Policy")
    assert ret["title"]["status"] != audit_report.GOOD and "copied page" in " ".join(ret["title"]["reasons"])
    ok = card(HOME + "about", "About Fat Tire House | E-bike specialists", "About Fat Tire House")
    assert ok["title"]["status"] == audit_report.GOOD and ok["h1"]["status"] == audit_report.GOOD


def test_shop_buttons_on_a_homepage_are_calls_to_action():
    html = ("<html><body><main><h1>Fat tire specialists</h1><a class='sqs-button' href='/store/fattires'>SHOP FAT TIRES</a>"
            "<a href='/store/tubes'>SHOP TUBES</a></main></body></html>")
    assert parse_html(html, HOME, "shop.example")["facts"]["ctas"] >= 2


def test_shop_action_links_are_never_crawled():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(str(req.url))
        return httpx.Response(200, html='<html><title>Shop</title><body><a href="/?add-to-cart=627">Add</a>'
                                        '<a href="/product/tea/">Tea</a></body></html>')
    res = asyncio.run(Crawler(HOME, delay=0, transport=httpx.MockTransport(handler)).run())
    assert not [u for u in seen if "add-to-cart" in u] and HOME + "product/tea/" in res.pages
