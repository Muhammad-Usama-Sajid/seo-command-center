"""How SEO Command Center scores a website: the rules in one place, so every score can be explained.

Calibrated against real client audits read by hand (a local-business site (site A): a bare text page with template
leftovers and a fake 555 number, which the old formula scored 62 overall and 76 for UI/UX; a manufacturer site (site B): a dated but
working B2B site). A score must read the way an experienced auditor would grade the site.

1. Area scores (SEO, Conversion, UI and UX, Accessibility; Performance comes from Lighthouse)
   - Start at 100. Each finding takes its weight in percent off what is left:
     critical 30, high 15, medium 6, low 2 (small appendix items 0.5).
   - Spread: a finding about the whole site (site-wide, template-wide, or a design judgement such as "the homepage
     has no headline") counts in full. A finding on some pages counts 50-100% by how many pages it is on.
   - Ceilings: a serious problem cannot be averaged away.
     any critical finding: at most 45 (Poor); two or more high: at most 65; one high: at most 75.
2. UI and UX also needs a designer's score sheet (Claude or the local model grades 8 points, 0-10 each, with what it
   saw): first impression, layout and hierarchy, text and typography, images, trust, calls to action, phone screen,
   polish. The UI/UX score is never above the sheet's average x 10, and the sheet is held down by what was measured:
   template text or placeholder numbers: polish at most 2; no button on the homepage's first screen (header
   included) nor in its content: calls to action at most 3; no reviews, address or phone: trust at most 4.
   The small local model grades generously (a manufacturer site (site B): about 8 of 10 where the auditor gave 4), so its points
   count two lower; Claude's count as given. The auditor can set the design score themselves: it then replaces the
   sheet, is not adjusted, and later reviews do not overwrite it.
3. Overall: a weighted average (SEO 25%, Conversion 25%, UI and UX 25%, Performance 15%, Accessibility 10%) of the
   areas that were measured, at most 25 points above the weakest area, and at most 59 when any critical finding
   remains. A strong area (accessibility at 98) cannot hide a broken one.
4. Bands: 90-100 good, 50-89 needs work, 0-49 poor.
"""

from __future__ import annotations

SEV_WEIGHT = {"critical": 30, "high": 15, "medium": 6, "low": 2}
MINOR_WEIGHT = 0.5
TEMPLATE_SHARE = 0.5          # on more than half of the pages = the whole site
CEILING_CRITICAL = 45
CEILING_TWO_HIGH = 65
CEILING_ONE_HIGH = 75

RUBRIC = [  # key, label, what the reviewer judges
    ("first_impression", "First impression", "In 5 seconds: what is offered, for whom, where; a real headline"),
    ("hierarchy", "Layout and hierarchy", "One clear focal point per screen; sections that guide the eye; no walls of text"),
    ("typography", "Text and typography", "Readable sizes and line lengths; one consistent type system"),
    ("imagery", "Images", "Real, relevant, sharp photos of the business and its work; no stock or placeholder images"),
    ("trust", "Trust", "Reviews, ratings, address, phone, real team or shop photos, consistent details"),
    ("cta", "Calls to action", "One obvious next step on each key screen, looking like a button"),
    ("mobile", "Phone screen", "Works and reads well at 390 px: nothing cramped, cut off or covered"),
    ("polish", "Polish", "No template leftovers, broken parts, mismatched styles or dated look"),
]
RUBRIC_KEYS = [k for k, _, _ in RUBRIC]
OVERALL_WEIGHTS = {"seo": 25, "conversion": 25, "ux": 25, "performance": 15, "accessibility": 10}
OVERALL_ABOVE_WEAKEST = 25
OVERALL_CEILING_CRITICAL = 59


def area_score(fs: list[dict]) -> int:
    """Rule 1: weights by severity and spread, then the ceilings for critical and high findings."""
    score = 100.0
    crit = high = 0
    for f in fs:
        minor = bool(f.get("minor"))
        if not minor:
            crit += f["severity"] == "critical"
            high += f["severity"] == "high"
        share = f.get("share")
        site_wide = share is None or f.get("template") or f.get("source") in ("expert", "visual")
        spread = 1.0 if site_wide else 0.5 + 0.5 * min(1.0, share / TEMPLATE_SHARE)
        w = (MINOR_WEIGHT if minor else SEV_WEIGHT.get(f["severity"], 2)) * spread
        score *= 1 - w / 100
    if crit:
        score = min(score, CEILING_CRITICAL)
    elif high >= 2:
        score = min(score, CEILING_TWO_HIGH)
    elif high == 1:
        score = min(score, CEILING_ONE_HIGH)
    return max(0, round(score))


LOCAL_MODEL_OFFSET = 2.0  # the local model's points count this much lower (calibration, rule 2)


def rubric_score(rubric: dict | None, caps: dict[str, int] | None = None) -> tuple[int | None, dict]:
    """Rule 2: the design sheet's average x 10, each point held down by what was measured. Returns (score, the
    points actually used, with the caps applied) or (None, {}) when there is no sheet."""
    if not rubric:
        return None, {}
    if rubric.get("by") == "owner" and rubric.get("owner_score") is not None:
        s = int(rubric["owner_score"])  # the auditor's own judgement: final, not held down or adjusted
        return s, {k: s / 10 for k in RUBRIC_KEYS}
    offset = LOCAL_MODEL_OFFSET if str(rubric.get("by") or "").startswith("ollama") else 0.0
    used = {}
    for k in RUBRIC_KEYS:
        v = (rubric.get("scores") or rubric).get(k) if isinstance(rubric, dict) else None
        if isinstance(v, dict):
            v = v.get("score")
        if isinstance(v, (int, float)):
            v = max(0.0, min(10.0, float(v)) - offset)
            if caps and k in caps:
                v = min(v, caps[k])
            used[k] = v
    if len(used) < 5:  # a sheet with most points missing is not a judgement
        return None, {}
    return round(sum(used.values()) / len(used) * 10), used


def overall_score(areas: list[dict], has_critical: bool) -> int | None:
    """Rule 3: weighted average of the measured areas, held near the weakest one."""
    scored = [(a["key"], a["score"]) for a in areas if a.get("score") is not None]
    if not scored:
        return None
    total_w = sum(OVERALL_WEIGHTS.get(k, 10) for k, _ in scored)
    avg = sum(OVERALL_WEIGHTS.get(k, 10) * s for k, s in scored) / total_w
    avg = min(avg, min(s for _, s in scored) + OVERALL_ABOVE_WEAKEST)
    if has_critical:
        avg = min(avg, OVERALL_CEILING_CRITICAL)
    return round(avg)


def method_text() -> list[str]:
    """The rules in plain words, for the report's Scope and method page."""
    return [
        "Area score: start at 100; each finding takes off critical 30%, high 15%, medium 6%, low 2% of what is left "
        "(a finding on only some pages counts 50-100% by how many). A critical finding caps the area at 45, two high "
        "at 65, one high at 75.",
        "UI and UX: also capped by a designer's score sheet (first impression, layout, text, images, trust, calls to "
        "action, phone screen, polish; 0-10 each), held down by what was measured (template text, no button, no "
        "reviews or contact details). Points from the local model count two lower (it grades generously). When the "
        "auditor sets the design score themselves, that score is used.",
        "Overall: SEO 25%, Conversion 25%, UI and UX 25%, Performance 15%, Accessibility 10%, at most 25 points above "
        "the weakest area and at most 59 while a critical finding remains.",
    ]
