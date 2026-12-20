"""Issues grouped by page type: "180 of the 185 /posts/… pages, so one change fixes them together"."""

from __future__ import annotations

from scc import audit_report as ar

B = "https://example.test"


def site_urls() -> list[str]:
    return ([f"{B}/", f"{B}/pricing", f"{B}/posts"] + [f"{B}/posts/p{i}" for i in range(20)]
            + [f"{B}/ideas/{i}" for i in range(10)] + [f"{B}/en/ideas/{i}" for i in range(3)]
            + [f"{B}/auth/signin?next=/x{i}" for i in range(4)])


def test_page_type_of_an_address():
    assert ar.page_type(f"{B}/posts/how-to") == "/posts/…"
    assert ar.page_type(f"{B}/en/ideas/12") == "/en/…/…"
    assert ar.page_type(f"{B}/pricing") is None and ar.page_type(f"{B}/") is None


def test_page_type_sizes_ignore_small_groups():
    sizes = ar.page_type_sizes(site_urls())
    assert sizes == {"/posts/…": 20, "/ideas/…": 10}  # /en/…/… (3) and /auth/… (4) are too small


def test_template_spread_and_wording():
    sizes = ar.page_type_sizes(site_urls())
    urls = [f"{B}/posts/p{i}" for i in range(19)] + [f"{B}/ideas/{i}" for i in range(3)] + [f"{B}/pricing"]
    spread = ar.template_spread(urls, sizes)
    assert spread == [{"type": "/posts/…", "pages": 19, "of": 20}]  # 3 of 10 ideas pages is not the template
    assert ar._template_sentence(spread, len(urls)) == (
        " 19 of them are /posts/… pages (19 of 20), so one change to how that page type is built fixes them together.")
    # page types explain only a few of the issue's pages: say nothing
    assert ar._template_sentence(spread, 100) == ""
    both = ar.template_spread([f"{B}/posts/p{i}" for i in range(20)] + [f"{B}/ideas/{i}" for i in range(9)], sizes)
    assert [x["type"] for x in both] == ["/posts/…", "/ideas/…"]
    assert "those page types are built" in ar._template_sentence(both, 29)
