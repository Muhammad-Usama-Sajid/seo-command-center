"""Rule fixes (no AI): every edit is proven before it is kept, and the end-to-end test proves the fixes on the
"live" site: crawl -> audit -> rules fix -> approve -> publish -> crawl again -> the problems are gone and nothing
new broke -> the Proof Trail confirms it on the live pages."""

from __future__ import annotations

import asyncio
import json
import subprocess
from datetime import date
from pathlib import Path

import httpx
import pytest

from scc import audit_report, checks, fixer, proposals as P, rulefix, sites, verify
from scc.crawler import Crawler
from scc.store import save_crawl

from .conftest import BASE

YEAR = date.today().year
TEXT = ("<p>We fix leaks, boilers and bathrooms for homes in the city. Call us at any hour and a plumber is on the "
        "way to you within the hour, with clear prices and no surprises on the bill.</p>")

HOME = f"""<html>
<head>
  <meta charset="utf-8">
  <title>Example Co: friendly plumbing for your home</title>
  <meta name="description" content="We are the plumbers you can call at any hour for leaks, boilers and new bathrooms in the city.">
  <meta name="keywords" content="plumber, boiler">
  <meta property="og:title" content="Example Co">
  <script type="application/ld+json">
  {{
    "@type": "Organization",
    "name": "Example Co",
    "url": "{BASE}/",
    "telephone": ""
  }}
  </script>
</head>
<body>
  <h1>Plumbing help for your home</h1>
  {TEXT}
  <nav>
    <a href="/about">About us</a>
    <a href="http://example.test/contact/">Contact</a>
    <a href="/services/" rel="nofollow">Our services</a>
    <a href="/Services/">All services</a>
  </nav>
  <footer>© 2019 Example Co</footer>
</body>
</html>
"""

ABOUT = ("<html>\r\n<head>\r\n<meta charset=\"utf-8\">\r\n<title>About Example Co and our team of plumbers</title>\r\n"
         "<meta name=\"description\" content=\"Who we are, how we work and why our customers in the city come back "
         "to us for every job.\">\r\n</head>\r\n<body>\r\n<h1>About the team</h1>\r\n" + TEXT + "\r\n"
         "<a href=\"/\">Home</a> <a href=\"/services/\">Services</a> <a href=\"/contact/\">Contact</a>\r\n"
         "<footer>&copy; 2019 Example Co</footer>\r\n</body>\r\n</html>\r\n")


def simple(title: str, h1: str) -> str:
    return (f"<html>\n<head>\n  <meta charset=\"utf-8\">\n  <title>{title}</title>\n  <meta name=\"description\" "
            f"content=\"{title}: what we do for you and how to reach us when you need a plumber in the city.\">\n"
            f"</head>\n<body>\n  <h1>{h1}</h1>\n  {TEXT}\n  <a href=\"/\">Home</a> <a href=\"/about/\">About</a>\n"
            f"  <footer>© 2019 Example Co</footer>\n</body>\n</html>\n")


FILES = {
    "index.html": HOME,
    "about/index.html": ABOUT,
    "contact/index.html": simple("Contact Example Co for a plumber today", "Contact us"),
    "services/index.html": simple("Plumbing services and prices from Example Co", "Our services"),
    "robots.txt": "User-agent: *\nDisallow: /private/\n",
    "sitemap.xml": "<?xml version=\"1.0\"?><urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">"
                   + "".join(f"<url><loc>{BASE}{p}</loc></url>" for p in ("/", "/about/", "/contact/", "/services/"))
                   + "</urlset>",
    "netlify.toml": "[build]\npublish = \".\"\n",
    # code the rules must not touch: template expressions decide these values
    "partials/head.php": "<html <?php language_attributes(); ?>>\n<head>\n<?php wp_head(); ?>\n</head>\n",
    "src/Layout.jsx": "export default ({lang}) => (<html lang={lang}><Head><title>x</title></Head><body/></html>);\n",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                          capture_output=True, text=True, check=True).stdout.strip()


def host(repo: Path):
    """A Netlify-like host serving the repository's working copy: pretty URLs, _headers and _redirects."""
    def headers_for() -> dict:
        f = repo / "_headers"
        out = {}
        if f.exists():
            block = False
            for line in f.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                if not line[:1].isspace():
                    block = line.strip() == "/*"
                elif block and ":" in line:
                    k, v = line.strip().split(":", 1)
                    out[k.strip()] = v.strip()
        return out

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.scheme == "http":
            return httpx.Response(301, headers={"location": f"{BASE}{path}"})
        hdr = headers_for()
        rd = repo / "_redirects"
        if rd.exists():
            for line in rd.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0] == path:
                    return httpx.Response(301, headers={"location": parts[1], **hdr})
        if path != path.lower():  # a real host is case-sensitive (Windows file names are not)
            return httpx.Response(404, text="<html><body>missing</body></html>", headers={"content-type": "text/html"})
        if path.endswith(".txt") or path.endswith(".xml"):
            f = repo / path.lstrip("/")
            if f.is_file():
                return httpx.Response(200, text=f.read_text(encoding="utf-8"), headers=hdr)
            return httpx.Response(404, text="nope", headers=hdr)
        if not path.endswith("/") and (repo / path.lstrip("/") / "index.html").is_file():
            return httpx.Response(301, headers={"location": f"{BASE}{path}/", **hdr})
        f = repo / path.lstrip("/") / "index.html"
        if f.is_file():
            return httpx.Response(200, content=f.read_bytes(),
                                  headers={"content-type": "text/html; charset=utf-8", **hdr})
        return httpx.Response(404, text="<html><body>missing</body></html>", headers={"content-type": "text/html"})
    return httpx.MockTransport(handle)


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "site"
    for rel, text in FILES.items():
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
    git(r, "init", "-q", "-b", "main")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "init")
    return r


def crawl(conn, site, repo) -> None:
    result = asyncio.run(Crawler(BASE, delay=0, transport=host(repo)).run())
    save_crawl(conn, site["id"], result, started_at="2026-11-14T00:00:00Z", max_pages=50)
    checks.run_audit(conn, site["id"])


def open_codes(conn, site) -> dict[str, set]:
    out: dict[str, set] = {}
    for i in checks.open_issues(conn, site["id"]):
        out.setdefault(i["code"], set()).add(i["url"])
    return out


@pytest.fixture
def site(conn, repo):
    sites.add_site(conn, "demo", BASE, "custom")
    sites.set_config(conn, "demo", {"adapter": "git", "repo_path": str(repo), "branch": "main", "routes": [],
                                    "live_from_repo": True})
    s = sites.get_site(conn, "demo")
    crawl(conn, s, repo)
    return s


TARGETED = {"missing_lang", "missing_viewport", "meta_keywords", "link_to_redirect", "http_internal_links",
            "internal_nofollow", "broken_internal_link", "outdated_copyright", "schema_no_context",
            "schema_empty_values", "robots_no_sitemap", "nosniff_missing", "clickjack_protection_missing",
            "hsts_missing", "missing_doctype", "canonical_missing", "twitter_card_missing"}


def test_rules_fix_proven_end_to_end_without_ai(conn, site, repo):
    before = open_codes(conn, site)
    assert TARGETED <= set(before), sorted(TARGETED - set(before))

    d = audit_report.build(conn, site)
    refs = [f["ref"] for f in d["findings"] + d["minor"] if f.get("code") in rulefix.fixable_codes()]
    out = fixer.run(conn, site, refs, use_claude=False)
    assert out["changed"] and not out["claude_ran"]
    fixed_refs = {f["ref"] for f in out["rule_fixed"]}
    assert fixed_refs == set(refs), out["needs_owner"]
    assert out["rejected_edits"] == []
    assert all(f["proof"] for f in out["rule_fixed"])

    # nothing on the site's own branch changed yet; template code was left alone
    assert (repo / "index.html").read_text(encoding="utf-8") == HOME
    p = P._get(conn, out["proposals"][0])
    assert p["kind"] == "code_change" and p["created_by"] == "rules" and p["ai_model"] is None
    value = json.loads(p["after_value"])
    assert "partials/head.php" not in value["files"] and "src/Layout.jsx" not in value["files"]
    assert value["live_checks"] and value["proof"]["files_checked"] > 0

    # approve and publish, like the owner would
    P.approve(conn, p["id"], decided_by="owner", typed_confirmation=P.confirmation_phrase(p))
    P.publish(conn, p["id"], actor="owner")
    assert (repo / "partials/head.php").read_text(encoding="utf-8") == FILES["partials/head.php"]
    about = (repo / "about/index.html").read_bytes()
    assert about.count(b"\r\n") == about.count(b"\n")          # Windows line endings kept
    home = (repo / "index.html").read_text(encoding="utf-8")
    assert '<html lang="en">' in home and f"© 2019–{YEAR}" in home
    assert 'href="/about/"' in home and 'href="https://example.test/contact/"' in home
    assert 'href="/services/">All services' in home and "nofollow" not in home
    assert "keywords" not in home and '"@context": "https://schema.org"' in home and "telephone" not in home

    # the real proof: crawl and audit the "live" site again
    crawl(conn, site, repo)
    after = open_codes(conn, site)
    assert not (TARGETED & set(after)), {c: after[c] for c in TARGETED & set(after)}
    new = {c for c in after if c not in before}
    assert not new, f"the fixes caused new problems: {new}"

    # and the Proof Trail confirms it on the live pages
    res = verify.run(conn, proposal_id=p["id"], transport=host(repo))
    assert res[0]["state"] == "confirmed", json.loads(P._get(conn, p["id"])["evidence"])["verify"]["found"]
    ev = json.loads(P._get(conn, p["id"])["evidence"])
    assert ev["verify"]["found"].startswith(f"{len(value['live_checks'])} of {len(value['live_checks'])}")


def test_live_check_reports_what_is_still_broken(conn, site, repo):
    checks_ = [{"code": "missing_lang", "url": f"{BASE}/", "data": {}},
               {"code": "nosniff_missing", "url": f"{BASE}/", "data": {"header": "x-content-type-options"}}]
    res = rulefix.live_check(checks_, lambda u, follow: httpx.Client(transport=host(repo), follow_redirects=follow).get(u))
    assert res["state"] == "missing" and res["passed"] == 0
    assert res["results"][0]["found"] == "lang=None"


# --------------------------------------------------------------------------- the safety net on its own

def ctx(**kw) -> rulefix.Ctx:
    return rulefix.Ctx(origin=BASE, key="example.test", https=True, **kw)


def f(rel="index.html", url=None) -> rulefix.SrcFile:
    return rulefix.SrcFile(rel, Path(rel).suffix, url)


def test_guard_undoes_an_edit_that_changes_anything_else():
    rule = next(r for r in rulefix.FILE_RULES if r.key == "lang")
    before = "<html><head><title>Old</title></head><body><h1>Hi</h1></body></html>"
    sneaky = before.replace("<html>", '<html lang="en">').replace("Old", "New")
    assert "title" in rulefix.guard(rule, before, sneaky, ctx(lang="en"), f())
    honest = before.replace("<html>", '<html lang="en">')
    assert rulefix.guard(rule, before, honest, ctx(lang="en"), f()) is None


def test_template_values_are_never_touched():
    c = ctx(lang="en")
    for text in ('<html lang={lang}><head></head></html>', "<html <?php language_attributes(); ?>><head></head></html>",
                 "<html {{ attrs }}><head></head></html>"):
        assert rulefix._e_lang(text, c, f("x.php")) is None, text
    jsx = "<html><Head><title>x</title></Head></html>"
    assert rulefix._e_viewport_add(jsx, c, f("a.jsx")) is None  # <Head> is a component, not <head>


def test_language_is_not_guessed():
    assert rulefix.detect_language("Hello world")[0] is None
    en = "We are the team you can call for the jobs at your home and we fix it with care for you and your family " * 2
    assert rulefix.detect_language(en)[0] == "en"
    rule = next(r for r in rulefix.FILE_RULES if r.key == "lang")
    assert rule.needs(ctx(lang=None, lang_note="too short")).startswith("the page language is not certain")


def test_rules_are_stable_and_keep_formatting():
    c = ctx(lang="en", old_year=2019, redirects={f"{BASE}/a": f"{BASE}/a/"})
    text = ("<html>\r\n  <head>\r\n    <meta charset=\"utf-8\">\r\n    <title>T</title>\r\n"
            "    <meta name=\"viewport\" content=\"width=980, user-scalable=no, viewport-fit=cover\">\r\n"
            "  </head>\r\n  <body><a href=\"/a#x\">A</a> © 2019 Co</body>\r\n</html>\r\n")
    for r in rulefix.FILE_RULES:
        new = r.edit(text, c, f())
        if new:
            assert r.edit(new, c, f()) in (None, new), r.key        # a second run changes nothing
            assert new.count("\r\n") == new.count("\n"), r.key      # line endings kept
    vp = rulefix._e_viewport_fix(text, c, f())
    assert 'content="width=device-width, initial-scale=1, viewport-fit=cover"' in vp
    assert 'href="/a/#x"' in rulefix._e_links_redirect(text, c, f())
    missing = text.replace("    <meta name=\"viewport\" content=\"width=980, user-scalable=no, viewport-fit=cover\">\r\n", "")
    added = rulefix._e_viewport_add(missing, c, f())
    assert '    <meta charset="utf-8">\r\n    <meta name="viewport"' in added


def test_broken_links_only_get_an_obvious_replacement():
    live = [f"{BASE}/services/", f"{BASE}/blog/winter-boiler-care/", f"{BASE}/about/", f"{BASE}/team/about/"]
    assert rulefix.closest_live(f"{BASE}/Services", live)[0] == f"{BASE}/services/"
    assert rulefix.closest_live(f"{BASE}/winter-boiler-care", live)[0] == f"{BASE}/blog/winter-boiler-care/"
    assert rulefix.closest_live(f"{BASE}/old/about", live) is None   # two pages called "about": a person decides
    assert rulefix.closest_live(f"{BASE}/prices", live) is None


def test_headers_are_not_guessed_when_the_host_is_unknown(conn, tmp_path):
    r = tmp_path / "s"
    r.mkdir()
    (r / "index.html").write_text("<html><head><title>x</title></head><body></body></html>", encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "i")
    sites.add_site(conn, "s", BASE, "custom")
    s = sites.get_site(conn, "s")
    item = {"ref": "SEO-01", "code": "nosniff_missing", "urls": []}
    out = rulefix.apply_code(conn, s, [item], r)
    assert not out.applied and "X-Content-Type-Options: nosniff" in out.declined[0]["why"]


def test_without_claude_the_rest_is_handed_to_the_owner_with_the_reason(conn, tmp_path, monkeypatch):
    r = tmp_path / "s"
    r.mkdir()
    (r / "index.html").write_text("<html><head><title>A very long title</title></head><body></body></html>\n",
                                  encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "i")
    sites.add_site(conn, "s", BASE, "custom")
    sites.set_config(conn, "s", {"adapter": "git", "repo_path": str(r), "branch": "main"})
    items = [{"ref": "SEO-01", "code": "title_too_long", "source": "crawl", "urls": [{"url": f"{BASE}/"}]}]
    monkeypatch.setattr(fixer, "tasks", lambda conn, site, refs=None: items)
    out = fixer.run(conn, sites.get_site(conn, "s"), use_claude=False)
    assert not out["changed"] and not out["claude_ran"]
    assert "words have to be written" in out["needs_owner"][0]["why"]


def test_sites_without_code_get_rule_made_redirect_proposals(conn, transport):
    sites.add_site(conn, "wp", BASE, "wordpress")
    s = sites.get_site(conn, "wp")
    result = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, s["id"], result, started_at="2026-11-14T00:00:00Z", max_pages=50)
    c = rulefix.context(conn, s)
    broken = [u for u, why in c.broken.items()]
    item = {"ref": "SEO-09", "code": "broken_page", "urls": [{"url": u} for u in broken] + [{"url": f"{BASE}/zzz"}]}
    out = rulefix.propose(conn, s, [item])
    if broken:
        pid = out.applied[0]["proposals"][0]
        assert P._get(conn, pid)["created_by"] == "rules"
    else:
        assert "a person must choose" in out.declined[0]["why"]


def test_built_sites_get_the_layout_fixed_not_build_output(conn, tmp_path, monkeypatch):
    r = tmp_path / "astro"
    layout = ("---\nconst { title } = Astro.props;\n---\n<html>\n  <head>\n    <meta charset=\"utf-8\" />\n"
              "    <title>{title}</title>\n  </head>\n  <body><slot /></body>\n</html>\n")
    for rel, text in {"package.json": "{}", "src/layouts/Base.astro": layout,
                      "dist/index.html": "<html><head></head></html>"}.items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(text, encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "i")
    sites.add_site(conn, "a", BASE, "custom")
    monkeypatch.setattr(rulefix, "context", lambda conn, site: ctx(lang="en", lang_note="used by 3 other page(s)"))
    items = [{"ref": "A11Y-01", "code": "missing_lang", "urls": [{"url": f"{BASE}/"}]},
             {"ref": "UX-01", "code": "missing_viewport", "urls": [{"url": f"{BASE}/"}]}]
    out = rulefix.apply_code(conn, sites.get_site(conn, "a"), items, r)
    assert {a["ref"] for a in out.applied} == {"A11Y-01", "UX-01"}, out.declined
    new = (r / "src/layouts/Base.astro").read_text(encoding="utf-8")
    assert '<html lang="en">' in new
    assert '    <meta charset="utf-8" />\n    <meta name="viewport" content="width=device-width, initial-scale=1" />' in new
    assert (r / "dist/index.html").read_text(encoding="utf-8") == "<html><head></head></html>"  # build output
