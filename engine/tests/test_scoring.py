"""Scores must read the way an auditor would grade the site (calibrated on a local-business site (site A): a bare text
page with template leftovers that the old formula scored 62 overall and 76 for UI/UX)."""

from __future__ import annotations

from scc import scoring
from scc.crawler import parse_html


def f(sev, *, share=None, template=False, source="crawl", minor=False):
    return {"severity": sev, "share": share, "template": template, "source": source, "minor": minor}


def test_serious_problems_cap_the_area():
    assert scoring.area_score([]) == 100
    assert scoring.area_score([f("critical")]) == 45                    # one critical: Poor, however clean the rest
    assert scoring.area_score([f("high"), f("high")]) <= 65
    assert scoring.area_score([f("high")]) == 75
    many_small = [f("low", share=0.05) for _ in range(5)]
    assert scoring.area_score(many_small) > 90                          # small things stay small


def test_a_design_judgement_counts_in_full():
    one_page = f("high", share=0.02, source="expert")                   # "the homepage has no headline"
    page_level = f("medium", share=0.02)
    assert scoring.area_score([one_page]) == 75 and scoring.area_score([page_level]) > 96


def test_score_sheet_is_held_down_by_what_was_measured():
    generous = {"scores": {k: {"score": 7} for k in scoring.RUBRIC_KEYS}}
    assert scoring.rubric_score(generous)[0] == 70
    held, used = scoring.rubric_score(generous, {"polish": 2, "cta": 3, "first_impression": 4, "trust": 4})
    assert held == round((7 * 4 + 2 + 3 + 4 + 4) / 8 * 10) and used["polish"] == 2
    assert scoring.rubric_score({"scores": {"polish": {"score": 5}}}) == (None, {})   # most points missing: no sheet


def test_overall_follows_the_weakest_area_and_critical_findings():
    areas = [{"key": "seo", "score": 63}, {"key": "performance", "score": 30}, {"key": "ux", "score": 34},
             {"key": "conversion", "score": 45}, {"key": "accessibility", "score": 98}]
    site_a = scoring.overall_score(areas, has_critical=True)
    assert site_a <= 55                                                 # was 62 with a plain average
    good = [{"key": k, "score": 92} for k in scoring.OVERALL_WEIGHTS]
    assert scoring.overall_score(good, has_critical=False) == 92
    assert scoring.overall_score([], has_critical=False) is None


def test_template_leftovers_are_found():
    html = ("<html><body><main><h1>Contact Us</h1><p>Let people know what to reach out about and what to expect after "
            "contacting you. Don’t forget to choose a storage option for submissions</p><p>(555) 555-5555</p>"
            "</main></body></html>")
    found = parse_html(html, "https://carts.example/contact", "carts.example")["facts"]["template_text"]
    assert len(found) == 3 and any("555" in s for s in found)
    clean = parse_html("<html><body><p>Call 346-742-9977 for service.</p></body></html>", "https://carts.example/",
                       "carts.example")["facts"]
    assert "template_text" not in clean


def test_the_auditors_design_score_is_final(tmp_path, monkeypatch):
    from scc import visual

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    visual.save_rubric("seat", {k: {"score": 8} for k in scoring.RUBRIC_KEYS}, by="ollama:qwen3.5:4b")
    assert scoring.rubric_score(visual.rubric("seat"))[0] == 60          # the local model's 8s count two lower
    visual.set_owner_design_score("seat", 40, "Dated theme, small text")
    assert scoring.rubric_score(visual.rubric("seat"), {"polish": 2})[0] == 40   # yours: not held down or adjusted
    visual.save_rubric("seat", {k: {"score": 9} for k in scoring.RUBRIC_KEYS}, by="mcp")
    assert visual.rubric("seat")["by"] == "owner"                         # a later review does not replace it
    visual.set_owner_design_score("seat", None)
    assert visual.rubric("seat") is None


def test_an_area_set_by_the_auditor_is_used_as_given(conn, transport, tmp_path, monkeypatch):
    import asyncio

    from scc import audit_report, checks, sites
    from scc.crawler import Crawler
    from scc.store import save_crawl

    from .conftest import BASE

    monkeypatch.setenv("SCC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SCC_NO_VISUAL", "1")
    sid = sites.add_site(conn, "demo", BASE, "custom")
    res = asyncio.run(Crawler(BASE, delay=0, transport=transport).run())
    save_crawl(conn, sid, res, started_at="2026-11-20T00:00:00Z", max_pages=50)
    checks.run_audit(conn, sid)
    sites.update_config(conn, "demo", auditor_scores={"conversion": {"score": 57, "note": "Checked by hand."}})
    d = audit_report.build(conn, sites.get_site(conn, "demo"), pages_limit=3)
    conv = next(a for a in d["areas"] if a["key"] == "conversion")
    assert conv["score"] == 57 and conv["basis"] == "auditor"
    assert "set by the auditor" in audit_report.render_html(d)
