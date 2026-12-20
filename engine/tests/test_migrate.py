"""Redesign redirect map: old pages gone in the new build get their best new page, never the homepage."""

import asyncio
from datetime import date, timedelta

import httpx

from scc import migrate, proposals as P, sites
from scc.config import utcnow
from scc.crawler import Crawler
from scc.store import save_crawl

BASE = "https://studio.example"


def page(title, h1, links=""):
    return (f"<html><head><title>{title}</title></head><body><h1>{h1}</h1>{links}<p>text</p></body></html>")


OLD = {
    "/": page("Studio", "Studio", "".join(f'<a href="{p}">x</a>' for p in
              ("/about-us", "/services/web-design", "/blog/how-to-choose-a-domain-name", "/category/news",
               "/spring-promo-2019", "/services/logo-design-packages"))),
    "/about-us": page("About Studio", "About us"),
    "/services/web-design": page("Web design services", "Web design"),
    "/blog/how-to-choose-a-domain-name": page("How to choose a domain name", "Choosing a domain name"),
    "/category/news": page("News", "News"),
    "/spring-promo-2019": page("Spring promo 2019", "Spring promo"),
    "/services/logo-design-packages": page("Logo packages", "Logos"),
}
NEW = {
    "/": page("Studio", "Studio", "".join(f'<a href="{p}">x</a>' for p in
              ("/about", "/services", "/services/website-design", "/blog/choosing-a-domain-name", "/topics/news"))),
    "/about": page("About Studio", "About us"),
    "/services": page("Services", "Services"),
    "/services/website-design": page("Website design services", "Web design"),
    "/blog/choosing-a-domain-name": page("Choosing a domain name: a guide", "Choosing a domain name"),
    "/topics/news": page("News", "News"),
}


def crawl(conn, sid, pages, preview=None):
    def h(req):
        body = pages.get(req.url.path)
        if body:
            return httpx.Response(200, text=body, headers={"content-type": "text/html"})
        return httpx.Response(404, text="no", headers={"content-type": "text/html"})
    kw = {"preview_url": preview} if preview else {}
    r = asyncio.run(Crawler(BASE, delay=0, transport=httpx.MockTransport(h), probe=False, **kw).run())
    return save_crawl(conn, sid, r, started_at=utcnow(), max_pages=50)


def test_redesign_map(conn):
    sid = sites.add_site(conn, "studio", BASE, "custom")
    site = sites.get_site(conn, "studio")
    old_id = crawl(conn, sid, OLD)
    new_id = crawl(conn, sid, NEW, preview="http://localhost:4321")
    end = date.today() - timedelta(days=3)
    conn.executemany("INSERT INTO gsc_metrics VALUES (?, ?, ?, '', ?, 100, 0.1, 5.0)",
                     [(sid, (end - timedelta(days=k)).isoformat(), f"{BASE}/services/web-design", 4) for k in range(30)])
    conn.commit()
    plan = migrate.plan(conn, site)
    assert (plan["old_crawl"], plan["new_crawl"]) == (old_id, new_id)  # live = old, preview = new
    by = {i["old"].replace(BASE, ""): i for i in plan["items"]}
    assert set(by) == {"/about-us", "/services/web-design", "/blog/how-to-choose-a-domain-name", "/category/news",
                       "/spring-promo-2019", "/services/logo-design-packages"}
    assert by["/about-us"]["target"] == f"{BASE}/about" and by["/about-us"]["bucket"] == "apply"
    assert by["/services/web-design"]["target"] == f"{BASE}/services/website-design"
    assert by["/blog/how-to-choose-a-domain-name"]["target"] == f"{BASE}/blog/choosing-a-domain-name"
    assert by["/category/news"]["target"] == f"{BASE}/topics/news" and by["/category/news"]["kind"] == "category"
    assert by["/services/logo-design-packages"]["bucket"] == "review"  # parent section /services, flagged for a look
    assert by["/services/logo-design-packages"]["target"] == f"{BASE}/services"
    assert by["/spring-promo-2019"]["bucket"] == "skip" and by["/spring-promo-2019"]["target"] is None  # never the homepage
    assert plan["items"][0]["old"] == f"{BASE}/services/web-design"  # most clicks first

    ids = migrate.propose(conn, site, [i for i in plan["items"] if i["bucket"] == "apply"], created_by="t")
    assert len(ids) == plan["counts"]["apply"]
    p = P._get(conn, ids[0])
    assert p["kind"] == "redirect" and p["risk"] == "high" and p["status"] == "pending"
