"""Checks added after comparing with an agency audit of a Squarespace tailoring site: business details (NAP),
empty schema values, site name and title endings, short titles, short duplicate pages, thin template pages
dominating the sitemap, alt text that is a file name, duplicate Google tags, big menus, buy buttons on an
appointment-only site, unproven claims, typos and swearing, Lighthouse accessibility findings, icon links."""

import asyncio
import json

import httpx

from scc import checks, sites, speed
from scc.config import utcnow
from scc.content import writing_problems
from scc.crawler import Crawler, _round_robin, _sections, parse_html
from scc.store import save_crawl

BASE = "https://tailor.example"
GOOD = "https://goodshop.example"

FOOTER = ("<footer><p>732 North Santiago Street, Santa Ana, CA 92701</p>"
          "<p>Discover why The Cutting Room Bespoke is known for creating the finest suits in Southern California.</p>"
          "<a href='https://instagram.com/x'><svg><use href='#ig'></use></svg></a>"
          "<a href='https://facebook.com/x'><svg><use href='#fb'></use></svg></a>"
          "<p>*All services are by appointment only</p></footer>")
NAV = ("<header><nav><ul>" + "".join(f"<li><a href='/m{i}'>Item {i}</a></li>" for i in range(10))
       + "<li><a href='tel:7144255494'>(714)-425-5494</a></li></ul></nav></header>")
GTAGS = ("<script async src='https://www.googletagmanager.com/gtag/js?id=G-AAAA1111'></script>"
         "<script async src='https://www.googletagmanager.com/gtag/js?id=AW-22222222'></script>"
         "<script async src='https://www.googletagmanager.com/gtag/js?id=UA-1234-1'></script>")
JSONLD = [
    {"@context": "http://schema.org", "@type": "WebSite", "url": BASE, "name": "Bespoke Custom Made Suits in Los Angeles",
     "description": ""},
    {"@context": "http://schema.org", "@type": "Organization", "legalName": "The Cutting Room Bespoke",
     "address": "732 North Santiago Street\nSanta Ana, CA, 92701\nUnited States", "email": "", "telephone": "714-425-5494"},
    {"@context": "http://schema.org", "@type": "LocalBusiness", "name": "The Cutting Room Bespoke",
     "address": "732 North Santiago Street\nSanta Ana, CA, 92701", "openingHours": ", , , , , , "},
    {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "The Cutting Room Bespoke",
     "telephone": "+1-714-425-5494", "address": {"@type": "PostalAddress", "streetAddress": "738 N Santiago St",
                                                 "addressLocality": "Santa Ana"}},
]
WORDS = " ".join(f"word{i}" for i in range(260))


def doc(title, body, head=""):
    ld = "".join(f"<script type='application/ld+json'>{json.dumps(b)}</script>" for b in JSONLD)
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            f"<meta name='description' content='{title} description that is long enough to pass the length check.'>"
            f"<meta property='og:site_name' content='Bespoke Custom Made Suits in Los Angeles'>{GTAGS}{ld}{head}</head>"
            f"<body>{NAV}<main>{body}</main>{FOOTER}</body></html>")


BOOKING = ("<h1>Make an Appointment for Our Design Studio</h1><p>Tell us about the suit you want and pick a time.</p>"
           "<form><input name='email'><button>Send</button></form>")
SWATCHES = [f"/tier-{t}-fabrics/swatch-{i}" for t in ("a", "b") for i in range(30)]
PAGES = {
    "/": doc("Home - Custom Made Bespoke",
             "<h1>Bespoke suits</h1><p>We are the only custom suit maker in Los Angeles offering the full design journey.</p>"
             "<p>Make an Apppointment today. We said f*#k the pretense.</p>"
             "<img src='/a.jpg' alt='DSC_0118.jpg'><img src='/b.jpg' alt='edited 1.jpg'>"
             "<img src='/c.jpg' alt='1L9K7925ret-3.jpg'><img src='/d.jpg' alt='A navy three-piece suit'>"
             "<p>Visit us at 738 N. Santiago St., Santa Ana.</p>"
             + "".join(f"<a href='{u}'>swatch</a>" for u in SWATCHES[::10])
             + "<a href='/pricing'>Pricing</a><a href='/make-an-appointment'>Book</a><a href='/7144255494'>Call</a>"
             + f"<p>{WORDS}</p>"),
    "/pricing": doc("Pricing - Custom Made Bespoke", f"<h1>Prices</h1><p>{WORDS}</p>"),
    "/make-an-appointment": doc("Custom Suit Appointments - Custom Made Bespoke", BOOKING),
    "/7144255494": doc("(714)-425-5494 - Custom Made Bespoke", BOOKING),
    **{u: doc(f"Swatch {i}", f"<h1>Swatch {i}</h1><p>4 Season Weight. 100% Wool. $2,450.</p>"
                             "<div class='sqs-add-to-cart-button' role='button'><div>Add To Cart</div></div>")
       for i, u in enumerate(SWATCHES)},
}
SITEMAP = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           + "".join(f"<url><loc>{BASE}{p}</loc></url>" for p in PAGES) + "</urlset>")


def crawl(conn, base, pages, sitemap, max_pages=200):
    def handler(req):
        if req.url.path == "/sitemap.xml":
            return httpx.Response(200, text=sitemap, headers={"content-type": "application/xml"})
        body = pages.get(req.url.path)
        if body is None:
            return httpx.Response(404, text="no", headers={"content-type": "text/html"})
        return httpx.Response(200, text=body, headers={"content-type": "text/html"})

    sid = sites.add_site(conn, base.split("//")[1].split(".")[0], base, "custom")
    result = asyncio.run(Crawler(base, delay=0, max_pages=max_pages, probe=False,
                                 transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at=utcnow(), max_pages=max_pages)
    checks.run_audit(conn, sid)
    return sid


def issues(conn, sid):
    out: dict[str, list[dict]] = {}
    for r in conn.execute("""SELECT i.*, p.url FROM issues i LEFT JOIN pages p ON p.id = i.page_id
                             WHERE i.site_id = ? AND i.resolved_at IS NULL""", (sid,)):
        d = dict(r)
        d["detail"] = json.loads(d["detail"]) if d["detail"] else {}
        out.setdefault(r["code"], []).append(d)
    return out


def test_new_checks_fire_on_a_squarespace_like_site(conn):
    sid = crawl(conn, BASE, PAGES, SITEMAP)
    got = issues(conn, sid)

    nap = got["nap_mismatch"]
    assert len(nap) == 1 and nap[0]["url"] is None and nap[0]["severity"] == "high"
    values = {a["value"] for a in nap[0]["detail"]["addresses"]}
    assert {"732 North Santiago Street", "738 N Santiago St", "738 N. Santiago St."} <= values
    assert "phones" not in nap[0]["detail"]  # 714-425-5494 everywhere, written differently

    empty = {e["property"] for e in got["schema_empty_values"][0]["detail"]["empty"]}
    assert empty == {"WebSite.description", "Organization.email", "LocalBusiness.openingHours"}
    assert len(got["schema_empty_values"]) == 1  # template-wide: reported once

    name = got["site_name_not_brand"][0]["detail"]
    assert name["business_name"] == "The Cutting Room Bespoke" and "website_name" in name

    assert len(got["title_under_30"]) == len(SWATCHES) + 2  # "Swatch n", "Home - Custom Made Bespoke" (26), Pricing (29)
    suffix = got["title_suffix_not_brand"]
    assert [s["subject"] for s in suffix] == ["Custom Made Bespoke"] and suffix[0]["detail"]["titles"] == 4

    dup = {d["url"]: d["detail"] for d in got["duplicate_content"]}
    assert dup[BASE + "/7144255494"]["same_as"] == [BASE + "/make-an-appointment"]
    assert "identical main text" in dup[BASE + "/7144255494"]["how"]

    thin = got["thin_template_pages_dominate"]
    assert len(thin) == 1 and thin[0]["severity"] == "high"
    assert thin[0]["detail"]["thin_template_urls"] == 60 and thin[0]["detail"]["sitemap_urls"] == 64
    assert thin[0]["detail"]["pattern"] == "/{section}/{page}"

    alt = {a["url"]: a["detail"] for a in got["alt_is_filename"]}
    assert alt[BASE + "/"]["count"] == 3 and alt[BASE + "/"]["images"] == 4

    tags = got["duplicate_google_tags"][0]
    assert tags["url"] == BASE + "/" and tags["detail"]["retired"] == ["UA-1234-1"] and len(tags["detail"]["tags"]) == 3

    menu = got["menu_too_many_items"][0]["detail"]
    assert menu["items"] == 11 and menu["labels"][-1] == "(714)-425-5494"

    cart = got["add_to_cart_on_appointment_site"][0]
    assert cart["detail"]["pages_with_buy_buttons"] == 60 and "appointment only" in cart["detail"]["says"]

    claims = {c["url"]: c["detail"] for c in got["unsupported_claims"]}
    assert set(claims) == {BASE + "/"}  # the footer sentence is reported once, with the homepage's own claim
    assert any("the only custom suit maker in Los Angeles" in c for c in claims[BASE + "/"]["claims"])
    assert any("known for creating the finest" in c for c in claims[BASE + "/"]["claims"])

    assert got["spelling_errors"][0]["detail"]["words"] == ["Apppointment"]
    assert got["profanity"][0]["detail"]["words"] == ["f*#k"]

    links = got["empty_links"]
    assert links and all(e["severity"] == "low" and e["detail"]["icon_links"] == 2 for e in links)
    assert got["a11y_skip_link"][0]["url"] == BASE + "/"


GOOD_LD = [{"@context": "https://schema.org", "@type": "WebSite", "name": "Goodshop", "url": GOOD},
           {"@context": "https://schema.org", "@type": "LocalBusiness", "name": "Goodshop Ltd", "telephone": "+44 20 7946 0000",
            "address": {"@type": "PostalAddress", "streetAddress": "12 Oak Street", "addressLocality": "London"},
            "openingHours": "Mo-Fr 09:00-17:00"}]


def good_doc(title, body):
    ld = "".join(f"<script type='application/ld+json'>{json.dumps(b)}</script>" for b in GOOD_LD)
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{title}</title>"
            "<script async src='https://www.googletagmanager.com/gtag/js?id=G-ONE1'></script>"
            f"<meta property='og:site_name' content='Goodshop'>{ld}</head><body>"
            "<a class='skip-link' href='#main'>Skip to content</a>"
            "<header><nav aria-label='Main'><ul><li><a href='/'>Home</a></li><li><a href='/shop'>Shop</a>"
            "<ul><li><a href='/shop/a'>A</a></li><li><a href='/shop/b'>B</a></li><li><a href='/shop/c'>C</a></li></ul></li>"
            "<li><a href='/about'>About</a></li><li><a href='/blog'>Blog</a></li><li><a href='/contact'>Contact</a></li>"
            "</ul></nav></header>"
            f"<main id='main'>{body}</main><footer><p>Goodshop, 12 Oak St., London</p>"
            "<a href='tel:+442079460000'>020 7946 0000</a>"
            "<a href='https://instagram.com/g' aria-label='Instagram'><svg><use href='#ig'></use></svg></a>"
            "<a href='https://x.com/g'><svg><title>X</title><use href='#x'></use></svg></a>"
            "<a href='https://facebook.com/g'><img src='/fb.png' alt='Facebook'></a></footer></body></html>")


GOOD_PAGES = {
    "/": good_doc("Goodshop | Handmade leather bags from London",
                  "<h1>Handmade leather bags</h1><h2>The Best Summer Bags in London</h2>"
                  "<blockquote><p>The best bag shop in London, we love it!</p></blockquote>"
                  "<p>Our AAA leather comes from www.tannery.example and lasts. Hmmm, Zzz. Shiitake and Scunthorpe.</p>"
                  "<p>Opening hours are posted below; we are open most days.</p>"
                  "<img src='/a.jpg' alt='A brown leather tote on a table'>" + f"<p>{WORDS}</p>"),
    "/contact": good_doc("Contact us and opening hours | Goodshop", f"<h1>Contact</h1><p>Find us at 12 Oak Street, London.</p><p>{WORDS}</p>"),
    "/gallery-1": good_doc("Gallery one: the workshop | Goodshop", "<h1>Gallery</h1><img src='/1.jpg' alt=''>"),
    "/gallery-2": good_doc("Gallery two: the showroom | Goodshop", "<h1>Gallery</h1><img src='/2.jpg' alt=''>"),
    **{f"/shop/bag-{i}": good_doc(f"Leather bag model {i} | Goodshop",
                                 f"<h1>Bag {i}</h1><p>{WORDS} bag{i}</p><button>Add to cart</button>") for i in range(55)},
}
GOOD_SITEMAP = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                + "".join(f"<url><loc>{GOOD}{p}</loc></url>" for p in GOOD_PAGES) + "</urlset>")
NEW_CODES = {"nap_mismatch", "schema_empty_values", "site_name_not_brand", "title_under_30", "title_suffix_not_brand",
             "duplicate_content", "thin_template_pages_dominate", "alt_is_filename", "duplicate_google_tags",
             "menu_too_many_items", "add_to_cart_on_appointment_site", "unsupported_claims", "spelling_errors",
             "profanity", "empty_links", "a11y_skip_link"}


def test_new_checks_stay_quiet_on_a_well_built_site(conn):
    sid = crawl(conn, GOOD, GOOD_PAGES, GOOD_SITEMAP)
    got = issues(conn, sid)
    assert not NEW_CODES & set(got), {c: got[c][:2] for c in NEW_CODES & set(got)}


def test_facts_and_helpers():
    assert checks.street_key("732 North Santiago Street") == ("732", "santiago")
    assert checks.street_key("738 N.Santiago St.") == ("738", "santiago")
    assert checks.street_key("Hauptstraße 5") is None
    assert checks.is_brand("The Cutting Room Bespoke | Tailors", ["The Cutting Room Bespoke"])
    assert checks.is_brand("Cutting Room Bespoke", ["The Cutting Room Bespoke"])
    assert not checks.is_brand("Custom Made Bespoke", ["The Cutting Room Bespoke"])

    w = writing_problems("Book an Apppointment. We recieve guests. Tier AAA cloth, www.zzz.example, Hmmm, grrr. "
                         "Grumpy F_ckers Blog and some sh*t and f**k. Shiitake, Scunthorpe, Dickens.")
    assert [t["word"] for t in w["typos"]] == ["Apppointment", "recieve"]
    assert [p["word"] for p in w["profanity"]] == ["F_ckers", "sh*t", "f**k"]
    assert "Book an Apppointment" in w["typos"][0]["context"]

    f = parse_html("<html><body><header><nav><a href='/'>Home</a><span>Shop <a href='/a'>A</a></span>"
                   "<a href='/b'>B</a></nav></header>"
                   "<a href='/x'></a><a href='/y'><i class='icon-cart'></i></a><a href='/z' title='Cart'><i></i></a>"
                   "<a href='/w'><img src='/sponsor.png'></a>"
                   "<h2>We are the only tailor in Paris</h2><p>Simply the best fabrics in the world, we think.</p>"
                   "<blockquote><p>We found the finest tailor in Paris!</p></blockquote>"
                   "<p>Our products are #1 in sales.</p></body></html>", "https://x.example/", "x.example")["facts"]
    assert f["menu_items"] == 3 and f["menu_labels"] == ["Home", "Shop", "B"]
    assert f["empty_links"] == 3 and f["empty_icon_links"] == 1  # a linked photo without alt is not an icon link
    assert f["claims"] == ["Simply the best fabrics in the world, we think.", "Our products are #1 in sales."]
    assert not f["skip_link"]


def test_sitemap_sampling_takes_turns_between_sections():
    urls = [f"https://s.example/a/{i}" for i in range(5)] + [f"https://s.example/b/{i}" for i in range(3)] + [
        "https://s.example/about"]
    order = list(_round_robin(_sections(urls)))
    assert order[:3] == ["https://s.example/a/0", "https://s.example/about", "https://s.example/b/0"]
    assert sorted(order) == sorted(urls)


def lhr():
    def node(label, expl=""):
        return {"node": {"type": "node", "nodeLabel": label, "snippet": f"<a>{label}</a>", "selector": "a",
                         "explanation": expl}}
    contrast = ("Fix any of the following:\n  Element has insufficient color contrast of 3.43 (foreground color: #c17415, "
                "background color: #fdf7f7, font size: 12.0pt (16px), font weight: bold). Expected contrast ratio of 4.5:1")
    return {
        "categories": {"performance": {"score": 0.3}, "accessibility": {"score": 0.8, "auditRefs": [
            {"id": "color-contrast"}, {"id": "target-size"}, {"id": "bypass"}, {"id": "aria-roles"}, {"id": "image-alt"},
            {"id": "label"}]}},
        "audits": {
            "color-contrast": {"title": "Low contrast", "score": 0, "scoreDisplayMode": "binary",
                               "details": {"items": [node("Explore", contrast), node("Tuxedos", contrast)]}},
            "target-size": {"title": "Small targets", "score": 0, "scoreDisplayMode": "binary",
                            "details": {"items": [node("GLOSSARY", "Target has insufficient size (80px by 12px, should be")]}},
            "bypass": {"title": "No skip link", "score": 0, "scoreDisplayMode": "binary", "details": {"items": []}},
            "aria-roles": {"title": "Bad ARIA role", "score": 0.5, "scoreDisplayMode": "numeric", "details": {"items": []}},
            "image-alt": {"title": "Images have alt", "score": 1, "scoreDisplayMode": "binary"},
            "label": {"title": "Labels", "score": None, "scoreDisplayMode": "notApplicable"},
            "largest-contentful-paint": {"numericValue": 5200},
            "lcp-breakdown-insight": {"details": {"type": "list", "items": [
                {"type": "table", "items": [{"subpart": "ttfb", "duration": 600}]},
                {"type": "node", "nodeLabel": "hero.jpg", "selector": "figure > img", "snippet": "<img>"}]}},
            "unused-javascript": {"details": {"type": "opportunity", "overallSavingsBytes": 842765}},
            "third-parties-insight": {"details": {"items": [{"entity": "Google Tag Manager", "transferSize": 654510,
                                                             "mainThreadTime": 965.2}]}},
        },
    }


def test_lighthouse_accessibility_becomes_issues(conn):
    r = speed.parse_lighthouse(lhr(), BASE + "/", "mobile", "lighthouse")
    a11y = {x["id"]: x for x in r.audits["accessibility"]}
    assert set(a11y) == {"color-contrast", "target-size", "bypass", "aria-roles"}
    assert a11y["color-contrast"]["count"] == 2
    assert a11y["color-contrast"]["examples"][0]["contrast"] == {"ratio": 3.43, "foreground": "#c17415",
                                                                   "background": "#fdf7f7", "needed": "4.5:1"}
    assert a11y["target-size"]["examples"][0]["size_px"] == "80x12"
    assert r.audits["lcp_element"]["nodeLabel"] == "hero.jpg" and r.audits["unused_js_bytes"] == 842765
    assert r.audits["third_parties"][0] == {"entity": "Google Tag Manager", "bytes": 654510, "main_thread_ms": 965}

    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/html"},
                              text="<html lang='en'><head><title>Tailor home page title here</title></head>"
                                   "<body><h1>Hi</h1></body></html>")

    sid = sites.add_site(conn, "lh", BASE, "custom")
    result = asyncio.run(Crawler(BASE, delay=0, probe=False, transport=httpx.MockTransport(handler)).run())
    save_crawl(conn, sid, result, started_at=utcnow(), max_pages=5)
    speed.save(conn, sid, r)
    assert speed.latest(conn, sid)[0]["audits"]["unused_js_bytes"] == 842765
    checks.run_audit(conn, sid)
    got = issues(conn, sid)
    assert got["a11y_contrast"][0]["detail"]["elements"] == 2 and got["a11y_contrast"][0]["discipline"] == "accessibility"
    assert got["a11y_tap_targets"][0]["url"] == BASE + "/"
    assert got["a11y_skip_link"][0]["detail"]["lighthouse_audit"] == "bypass"
    assert got["a11y_other"][0]["subject"] == "aria-roles"
    assert got["cwv_lcp_poor"][0]["detail"]["lcp_element"]["selector"] == "figure > img"
    assert got["speed_score_low"][0]["detail"]["unused_js_bytes"] == 842765
    assert "a11y_image_alt" not in got and "a11y_form_labels" not in got


def test_supplier_praise_is_not_a_claim():
    import re

    from scc.crawler import CLAIM_RE, SELF_RE, SUPPLIER_RE

    def flagged(t):
        return bool(CLAIM_RE.search(t) and SELF_RE.search(t)
                    and not (SUPPLIER_RE.search(t) and not re.search(r"(?i)\bthe only\b", t)))

    assert not flagged("Our fabrics are sourced from the finest textile mills in Italy.")
    assert not flagged("We use the finest wool from England.")
    assert flagged("We are known for creating the finest custom suits in Southern California.")
    assert flagged("We are the only custom suit maker in Los Angeles using the finest mills.")
