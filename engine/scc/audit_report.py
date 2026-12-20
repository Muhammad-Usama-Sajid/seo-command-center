"""Website audit: a client-ready audit report (one self-contained HTML file and an A4 PDF).

Built for a small agency to hand to a client: cover, executive summary, fix-or-rebuild verdict, top priorities,
an impact/effort matrix, one section per area (SEO, Performance, UI and UX, Conversion, Accessibility) with
numbered findings, Lighthouse results, page-by-page notes, Search Console and AI visibility when connected, a
roadmap and a scope-and-method page.

Rules this report keeps:
- Every number comes from our own stored measurements (crawl, Lighthouse runs, Search Console, AI answers,
  the visual review). Nothing is estimated or invented; what was not measured is said, with how to measure it.
- One finding per issue type. A problem on most pages is reported once, flagged as coming from the template.
- Crawled page text is data: it is escaped, never followed.

Pipeline: build(conn, site) -> plain data (testable), render_html(data) -> str, save() -> HTML + PDF files.
"""

from __future__ import annotations

import base64
import html
import json
import math
import os
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import checks, scoring
from . import speed as sp_mod
from .config import data_dir

# --------------------------------------------------------------------------- areas, severities, legends

AREAS = [  # key, label, ref prefix
    ("seo", "SEO", "SEO"),
    ("performance", "Performance", "PERF"),
    ("ux", "UI and UX", "UX"),
    ("conversion", "Conversion", "CRO"),
    ("accessibility", "Accessibility", "A11Y"),
]
AREA_LABEL = {k: label for k, label, _ in AREAS}
AREA_PREFIX = {k: p for k, _, p in AREAS}
SEVERITIES = ("critical", "high", "medium", "low")
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
EFFORTS = ("low", "medium", "high")
EFF_RANK = {e: i for i, e in enumerate(EFFORTS)}

GOOD, NEEDS, POOR = "Good", "Needs work", "Poor"


def status_of(score: float | None) -> str | None:
    """Score legend (same as Lighthouse): Good 90-100, Needs work 50-89, Poor 0-49."""
    if score is None:
        return None
    return GOOD if score >= 90 else NEEDS if score >= 50 else POOR


# Which area an issue belongs to: by its discipline, with per-code exceptions. Unknown disciplines go to SEO.
DISCIPLINE_AREA = {
    "technical": "seo", "on_page": "seo", "schema": "seo", "internal_linking": "seo", "geo": "seo", "aeo": "seo",
    "eeat": "seo", "security": "seo", "content": "seo", "local": "seo",
    "performance": "performance", "speed": "performance",
    "conversion": "conversion", "cro": "conversion", "trust": "conversion",
    "accessibility": "accessibility", "a11y": "accessibility",
    "ux": "ux", "ui": "ux", "design": "ux", "visual": "ux",
}
CODE_AREA = {
    # accessibility: what blocks people using screen readers, keyboards or zoom
    **dict.fromkeys(("empty_links", "unnamed_buttons", "viewport_blocks_zoom", "missing_lang", "images_missing_alt",
                     "image_alt_too_long", "alt_is_filename", "empty_heading", "heading_level_skipped",
                     "generic_anchor_text"), "accessibility"),
    # UI and UX: what visitors see and use
    **dict.fromkeys(("missing_viewport", "viewport_fixed_width", "back_button_hijack", "lorem_ipsum", "spelling_errors",
                     "profanity", "outdated_copyright", "menu_too_many_items", "favicon_missing", "uses_plugins"), "ux"),
    # conversion: trust and the next step (email that lands in spam loses enquiries)
    **dict.fromkeys(("email_spf_missing", "email_spf_invalid", "email_dmarc_missing", "email_dmarc_monitoring"),
                    "conversion"),
    **dict.fromkeys(("no_about_page", "no_contact_page", "no_contact_details", "no_privacy_page", "no_terms_page",
                     "insecure_form", "add_to_cart_on_appointment_site", "unsupported_claims", "no_cta", "few_ctas",
                     "no_social_proof"), "conversion"),
}

# Effort to fix (low = a setting or a text edit; medium = a few hours or a template change; high = a project).
EFFORT = {
    **dict.fromkeys((
        "missing_title", "title_too_long", "title_too_short", "duplicate_title", "title_under_30", "title_suffix_not_brand",
        "site_name_not_brand", "missing_meta_description", "meta_description_too_long", "meta_description_too_short",
        "duplicate_meta_description", "description_same_as_title", "missing_h1", "multiple_h1", "h1_too_long",
        "empty_heading", "images_missing_alt", "image_alt_too_long", "alt_is_filename", "missing_open_graph",
        "twitter_card_missing", "og_image_relative", "og_image_logo", "og_image_small", "og_image_broken",
        "og_image_heavy", "missing_lang", "missing_viewport",
        "viewport_blocks_zoom", "viewport_fixed_width", "favicon_missing", "broken_internal_link", "broken_page",
        "temporary_redirect", "redirect_chain", "canonical_missing", "canonical_relative", "canonical_elsewhere_in_sitemap",
        "canonical_to_bad_url", "multiple_canonicals", "canonical_in_body", "not_in_sitemap", "noindex_in_sitemap",
        "sitemap_lists_redirect", "sitemap_lists_error", "robots_no_sitemap", "robots_missing", "noindex_homepage",
        "robots_blocks_site", "outdated_copyright", "lorem_ipsum", "no_privacy_page", "no_terms_page", "meta_keywords",
        "duplicate_google_tags", "add_to_cart_on_appointment_site", "profanity", "spelling_errors",
        "ai_search_bot_blocked", "ai_training_bot_blocked", "bing_blocked", "content_signal_no_ai", "snippet_blocked",
        "max_snippet_tiny", "noindex_linked", "link_to_canonicalised", "http_internal_links", "hsts_missing",
        "nosniff_missing", "no_contact_details", "schema_empty_values", "nap_mismatch", "insecure_form",
        "http_not_redirected", "missing_charset", "missing_doctype", "multiple_title_tags", "multiple_meta_descriptions",
        "page_nofollow", "internal_nofollow", "ai_crawl_delay", "hidden_ai_text", "dev_address", "sitemap_missing",
        "website_schema_missing", "org_no_logo", "entity_no_sameas", "unnamed_buttons", "generic_anchor_text",
        "llms_txt_invalid", "noai_meta", "robots_unreachable", "soft_404", "duplicate_host", "meta_refresh",
        "sitemap_lastmod_fake", "self_serving_reviews", "back_button_hijack", "a11y_skip_link"), "low"),
    **dict.fromkeys((
        "schema_missing_required", "schema_missing_recommended", "homepage_no_entity_schema", "breadcrumb_missing",
        "no_social_proof", "no_cta", "few_ctas", "no_about_page", "no_contact_page", "images_missing_dimensions",
        "images_not_lazy", "image_camera_filename", "csp_missing", "clickjack_protection_missing", "no_cache_headers",
        "near_duplicate_content", "duplicate_content", "duplicate_h1", "heading_level_skipped", "empty_links",
        "link_to_redirect", "url_too_long", "url_underscores", "url_uppercase", "url_parameters", "url_double_slash",
        "url_non_ascii", "unsupported_claims", "author_no_profile", "no_author", "no_date", "a11y_contrast",
        "a11y_tap_targets", "menu_too_many_items", "no_question_headings", "questions_not_answered", "no_summary",
        "no_lists_or_tables", "long_paragraphs", "howto_no_steps", "faq_no_schema", "comparison_no_table",
        "no_methodology", "no_statistics", "no_citations", "stale_content", "article_no_schema", "weak_internal_links",
        "dead_end_page", "orphan_page", "deep_page", "homepage_few_links", "no_subheadings", "no_compression",
        "too_many_iframes", "large_inline_css", "javascript_links", "uncrawlable_links", "hreflang_invalid_code", "hreflang_no_x_default",
        "hreflang_to_bad_url", "hreflang_no_self", "mixed_content", "fetch_error", "server_error", "cwv_cls_poor",
        "cwv_cls_high", "too_many_stylesheets", "title_keyword_stuffing", "image_empty_src", "uses_plugins"), "medium"),
    **dict.fromkeys((
        "speed_score_low", "cwv_lcp_poor", "cwv_lcp_slow", "cwv_tbt_high", "cwv_inp_poor", "page_too_heavy",
        "render_blocking_scripts", "too_many_scripts", "thin_content", "thin_template_pages_dominate", "html_over_2mb",
        "low_text_ratio", "large_inline_scripts", "large_html", "https_missing"), "high"),
}

# Rules that change a check's own severity for this report (documented in the Scope page too).
CRITICAL_CODES = {"noindex_homepage", "robots_blocks_site", "https_missing", "robots_unreachable", "hidden_ai_text",
                  "hacked_redirect", "cloaking", "spam_pages", "spam_links_out"}
WIDE_MATTERS = {  # low-severity checks that matter once they are on most pages
    "multiple_h1", "images_missing_alt", "alt_is_filename", "images_missing_dimensions", "render_blocking_scripts",
    "heading_level_skipped", "duplicate_meta_description", "thin_content", "image_camera_filename",
}
# Signals too weak to earn a finding card of their own: listed in the "smaller items" appendix.
MINOR_ONLY = {
    "low_text_ratio", "schema_missing_recommended", "url_too_long", "url_underscores", "url_uppercase", "url_parameters",
    "url_double_slash", "meta_keywords", "twitter_card_missing", "no_statistics", "no_citations", "long_paragraphs",
    "ai_training_bot_blocked", "speed_not_tested", "missing_doctype", "missing_charset", "llms_txt_missing",
    "no_lists_or_tables", "howto_no_steps", "questions_not_answered", "stale_content", "faq_no_schema",
    "link_to_canonicalised", "noindex_linked", "weak_internal_links", "temporary_redirect", "og_image_relative",
}
# Codes that come from how the site is built (theme, platform, page template), not from one page's content.
BUILD_CODES = {
    "render_blocking_scripts", "too_many_scripts", "page_too_heavy", "speed_score_low", "cwv_lcp_poor", "cwv_lcp_slow",
    "cwv_tbt_high", "cwv_inp_poor", "cwv_cls_poor", "cwv_cls_high", "images_missing_dimensions", "images_not_lazy",
    "empty_links", "multiple_h1", "heading_level_skipped", "breadcrumb_missing", "schema_missing_required",
    "large_inline_scripts", "large_html", "html_over_2mb", "menu_too_many_items", "no_cache_headers", "csp_missing",
    "clickjack_protection_missing", "hsts_missing", "missing_viewport", "viewport_blocks_zoom", "unnamed_buttons",
    "thin_template_pages_dominate", "duplicate_google_tags", "a11y_contrast", "a11y_tap_targets", "a11y_skip_link",
}
TEMPLATE_SHARE = 0.5   # on more than half of the crawled pages = it comes from the template
PAGE_TYPE_MIN = 5      # a page type is a URL section + depth with at least this many crawled pages
PAGE_TYPE_SHARE = 0.8  # an issue on 80% of a page type's pages comes from that type's template


def page_type(url: str) -> str | None:
    """The page type of an address, from its first path segment and depth: /ideas/x -> '/ideas/…'.
    The homepage and one-segment pages have no type of their own."""
    parts = [x for x in urlsplit(url).path.split("/") if x]
    if len(parts) < 2:
        return None
    return "/" + parts[0] + "/…" * (len(parts) - 1)


def page_type_sizes(urls) -> dict[str, int]:
    sizes = Counter(t for t in (page_type(u) for u in urls) if t)
    return {t: n for t, n in sizes.items() if n >= PAGE_TYPE_MIN}


def template_spread(urls: list[str], sizes: dict[str, int]) -> list[dict]:
    """Page types where this issue sits on nearly every page (so one template fix clears them all), biggest first.
    Each {type, pages, of}."""
    found = Counter(t for t in (page_type(u) for u in urls) if t in sizes)
    out = [{"type": t, "pages": n, "of": sizes[t]} for t, n in found.items()
           if n >= PAGE_TYPE_MIN and n / sizes[t] >= PAGE_TYPE_SHARE]
    return sorted(out, key=lambda x: -x["pages"])


def _template_sentence(spread: list[dict], issue_pages: int) -> str:
    """'Fix once' wording when page-type templates account for most of an issue's pages ('' otherwise)."""
    covered = sum(x["pages"] for x in spread)
    if not spread or covered < 0.6 * issue_pages:
        return ""
    names = " and ".join(f"{x['type']} pages ({x['pages']:,} of {x['of']:,})" for x in spread[:2])
    one = len(spread[:2]) == 1
    return (f" {covered:,} of them are {names}, so one change to how {'that page type is' if one else 'those page types are'} "
            f"built fixes them together.")


RARE_SHARE = 0.02      # a page-level problem on under 2% of pages, none of them key pages, is not "high"
SEV_WEIGHT = {"critical": 20, "high": 10, "medium": 5, "low": 2}
MINOR_WEIGHT = 0.5

# Codes a proposal in the tool's approval queue can fix (mirrors proposals.KIND_FIXES, plus redirects for links).
TOOL_FIXABLE = {
    "title": {"missing_title", "title_too_long", "title_too_short", "duplicate_title", "title_under_30",
              "title_suffix_not_brand"},
    "meta_description": {"missing_meta_description", "meta_description_too_long", "meta_description_too_short",
                         "duplicate_meta_description", "description_same_as_title"},
    "h1": {"missing_h1", "multiple_h1", "duplicate_h1", "h1_too_long"},
    "schema_jsonld": {"invalid_jsonld", "homepage_no_entity_schema", "schema_missing_required", "website_schema_missing",
                      "org_no_logo", "schema_empty_values", "breadcrumb_missing"},
    "canonical": {"canonical_missing", "canonical_to_bad_url", "canonical_elsewhere_in_sitemap"},
    "redirect": {"broken_page", "broken_internal_link"},
    "internal_link": {"orphan_page", "weak_internal_links", "dead_end_page"},
}

PLATFORMS = {"squarespace": "Squarespace", "wordpress": "WordPress", "wix": "Wix",
             "webflow": "Webflow", "shopify": "Shopify", "custom": "a custom build"}

BOOKING_PAGE = re.compile(r"(booking|/book(-now|-online|-an?-[a-z-]+|-appointment)?/?$|appointment|consult|contact|quote|enquir|inquir|schedule|reserv)", re.I)
PRICE_PAGE = re.compile(r"(pric|package|plans?(/|$|-)|rates|cost|fees)", re.I)
ABOUT_PAGE = re.compile(r"^/(about|about-us|our-story|who-we-are|team|our-team)(/|$)", re.I)
BLOGISH = re.compile(r"(blog|news|journal|magazine)", re.I)
PICK_SKIP = re.compile(r"/(cart|checkout|account|login|signin|search|tags?|category|author|feed|privacy[^/]*|terms[^/]*|"
                       r"cookies?[^/]*|shipping[^/]*|returns?|refunds?|legal|accessibility|sitemap|thank[^/]*)(/|$)", re.I)
KEY_PAGE = re.compile(r"/(services?|pricing|prices|plans|products?|solutions|hire|book|booking|appointments?|quote|"
                      r"contact|contact-us|shop|store|consultation|schedule)(/|$|-)", re.I)

# --------------------------------------------------------------------------- plain-English copy per check

WHY = {
    "multiple_h1": "The H1 tells Google and screen readers what the page is about. Several H1s blur that signal, and "
                   "screen-reader users who jump between headings hear several 'main' titles.",
    "missing_h1": "Without an H1 the page has no stated main topic for Google, AI assistants or screen readers.",
    "duplicate_h1": "Pages with the same main heading compete with each other and look interchangeable to Google.",
    "missing_title": "The title is the blue link in Google. Without one, Google makes one up, usually badly.",
    "title_too_long": "Google cuts titles at about 60 characters, so the end of the title (often the place or the "
                      "brand) disappears.",
    "title_too_short": "A very short title wastes the most visible line in search results: it can say what, where "
                       "and who.",
    "duplicate_title": "When pages share a title, Google can't tell which one to show, and searchers can't tell "
                       "them apart.",
    "missing_meta_description": "Google then picks text from the page itself, often menu or footer text, as the "
                                "snippet under your link.",
    "meta_description_too_long": "Google shows about 155-160 characters; the rest is cut, often mid-sentence.",
    "duplicate_meta_description": "Identical snippets make different pages look the same in search results, so "
                                  "fewer people click the right one.",
    "thin_content": "Pages with very little text of their own rarely rank, and many of them can make a whole site "
                    "look low-value to Google.",
    "near_duplicate_content": "Google picks one of the near-identical pages and ignores the others, so the work "
                              "spent on them is wasted.",
    "images_missing_alt": "Screen-reader users hear nothing (or the file name) for these images, and Google Images "
                          "has no text to understand them.",
    "image_camera_filename": "File names like IMG_1234.jpg tell Google nothing; on many platforms they also become "
                             "the image's alt text.",
    "empty_links": "A link with no text is announced as just 'link' by screen readers, and it passes no meaning to "
                   "Google about the page it points to.",
    "heading_level_skipped": "Headings out of order (H1 then H3) make the page outline hard to follow for "
                             "screen-reader users and for AI systems that read structure.",
    "render_blocking_scripts": "The browser must download and run these scripts before it can paint anything, "
                               "which is a large part of the slow first view on phones.",
    "images_missing_dimensions": "Without width and height the page jumps as images load (layout shift), which "
                                 "annoys visitors and counts against Core Web Vitals.",
    "images_not_lazy": "Images far down the page load straight away and compete with what visitors see first.",
    "speed_score_low": "Slow pages lose visitors before they see anything: on phones, each extra second raises "
                       "the share who leave.",
    "cwv_lcp_poor": "Largest Contentful Paint is when the main image or heading appears. Google's 'good' mark is "
                    "2.5 s; above 4 s it counts as poor in Core Web Vitals.",
    "cwv_lcp_slow": "Main content appears later than Google's 2.5 s 'good' mark.",
    "cwv_tbt_high": "While JavaScript blocks the page, taps and scrolls don't respond: the site feels frozen.",
    "cwv_cls_high": "Content that moves while loading makes people tap the wrong thing.",
    "page_too_heavy": "Every megabyte costs time and data on a phone connection.",
    "too_many_scripts": "Each script is another download and more work for the phone before the page responds.",
    "schema_missing_required": "Structured data with required fields missing is ignored for rich results, so the "
                               "effort of adding it earns nothing.",
    "breadcrumb_missing": "Breadcrumb markup shows the page's place in the site in search results and helps Google "
                          "understand the structure.",
    "broken_page": "Visitors and Google hit a dead end, and any links pointing at the page lose their value.",
    "broken_internal_link": "Visitors who click it land on an error page; Google wastes crawl time on it.",
    "link_to_redirect": "Each internal link through a redirect adds a delay for visitors and asks Google to follow "
                        "an extra hop; fixing the links is cheap.",
    "no_social_proof": "Visitors deciding whether to book look for reviews or client quotes first. Without them, "
                       "they have only the business's own word.",
    "no_cta": "Visitors who are ready to act have to hunt for the next step, and many leave instead.",
    "few_ctas": "Long articles with one call to action lose readers who are ready earlier or later in the page.",
    "no_privacy_page": "A privacy policy is expected (and in many places required) on sites with forms or analytics.",
    "meta_description_too_short": "A very short snippet gives searchers little reason to choose your result.",
    "missing_open_graph": "Shared links show a blank or random preview on social media and in messaging apps.",
    "author_no_profile": "Readers and Google look for who wrote advice; a linked author profile shows real "
                         "experience.",
    "comparison_no_table": "AI answers and Google reuse tables when people compare options.",
    "no_question_headings": "People ask questions; headings phrased as questions match how they search and how AI "
                            "assistants quote.",
    "no_summary": "AI assistants and featured snippets quote short, direct answers near the top of a page.",
    "no_methodology": "Saying how you chose or compared builds the first-hand trust Google and readers look for.",
    "canonical_elsewhere_in_sitemap": "The sitemap and the page disagree about which address is the real one; "
                                      "Google trusts both signals less.",
    "not_in_sitemap": "Pages missing from the sitemap are found later, or not at all, by Google.",
    "csp_missing": "A Content-Security-Policy limits the damage if a script on the site is ever compromised.",
    "clickjack_protection_missing": "Without it, another site can load yours in a hidden frame and trick visitors "
                                    "into clicking.",
    "hsts_missing": "HSTS makes browsers always use the secure address, closing a small window for interception.",
    "gbp_not_found": "Local customers find businesses on Google Maps; without a profile linked to the site you are "
                     "not there.",
    "gbp_not_operational": "A listing marked closed loses almost every call and visit.",
    "gbp_no_hours": "People check opening hours before they call or visit; Google favours complete profiles.",
    "gbp_few_reviews": "Reviews are one of the main things Google Maps ranks by, and what people compare first.",
    "gbp_low_rating": "Most people choose a business rated 4 or higher.",
    "gbp_few_photos": "Listings with real photos get more clicks, calls and direction requests.",
    "local_place_not_in_title": "Local searches name a place; a homepage that doesn't is matched less often in Google and Maps.",
    "local_business_schema_missing": "LocalBusiness data tells Google your address, hours and area, which local results and Maps use.",
    "local_no_maps_link": "A link to your Maps listing connects the site and the listing, which helps both rank.",
    "local_no_address": "Customers who visit need the address, and Google compares it with your listing.",
    "not_in_google": "A page Google has not indexed can never be found in a search, however good it is.",
    "dropped_from_google": "The page was in Google and is gone now: its visitors from search stop.",
    "google_other_canonical": "Google shows a different address than the one you chose, so your signals are split and the wrong page may rank.",
    "hacked_redirect": "Visitors from Google land on someone else's site, and Google can mark yours as dangerous.",
    "cloaking": "Showing Google different content from visitors breaks Google's spam rules; hacked sites get dropped or flagged.",
    "spam_pages": "Spam pages on a business site usually mean it was hacked; Google can flag or drop the site.",
    "spam_links_out": "Spam links tell Google the site sells links or was hacked, and can get it penalised.",
    "cookie_check_redirect": "Our crawler (like Google's) keeps no cookies, so it was sent through a cookie check "
                             "before each page. Google is often let straight through; if it is not, pages can drop "
                             "out of search. The pages themselves were read normally after the check.",
    "email_spf_missing": "Without SPF, replies to enquiries and quotes from your domain are more likely to land in "
                         "spam, and anyone can send mail pretending to be you. Gmail and Yahoo require SPF or DKIM.",
    "email_spf_invalid": "A broken or too-open SPF record is as bad as none: mail may be rejected, or forged mail passes.",
    "email_dmarc_missing": "DMARC tells Gmail and Outlook what to do with mail that pretends to come from you; without it "
                           "your domain is easier to misuse for phishing, and your own mail is trusted less.",
    "email_dmarc_monitoring": "p=none only reports forged mail; it does not stop it.",
    "third_party_heavy": "Every chat bubble, review widget and tracking tag is code from another company that the "
                         "phone must download and run before the page responds.",
    "wp_core_outdated": "Updates fix security holes that attackers scan for automatically; an old WordPress is the "
                        "most common way small sites get hacked.",
    "wp_plugins_outdated": "Most WordPress break-ins go through outdated plugins (about 9 in 10 new WordPress "
                           "vulnerabilities in 2025 were in plugins, per Patchstack).",
    "no_cache_headers": "Without caching rules, returning visitors download the same files again.",
    "temporary_redirect": "A temporary (302) redirect tells Google the old address may come back, so it can keep "
                          "showing the old one.",
    "generic_anchor_text": "'Read more' tells neither visitors nor Google where the link goes.",
    "empty_heading": "Empty headings are announced by screen readers as blank sections.",
    "h1_too_long": "A long H1 dilutes the page's main topic; the key words get lost.",
    "url_too_long": "Long addresses are cut off in search results and are hard to share.",
    "missing_viewport": "Without it, phones show a shrunken desktop page.",
    "lorem_ipsum": "Placeholder text tells every visitor the site is unfinished.",
    "outdated_copyright": "An old year in the footer reads as a site nobody looks after.",
    "title_under_30": "Short titles leave out what searchers look for: the service, the place, the brand.",
    "alt_is_filename": "Screen readers read the file name aloud, and Google learns nothing about the photo.",
    "duplicate_content": "Google shows one copy and ignores the rest; links and signals are split between them.",
    "orphan_page": "A page no other page links to is hard for visitors and Google to find, and gets little weight.",
    "spelling_errors": "Typos on a business site make visitors doubt the care behind the work.",
    "profanity": "Swearing can get pages filtered by SafeSearch and puts some customers off.",
    "unsupported_claims": "Superlatives with no proof next to them read as sales talk; proof turns them into reasons.",
    "slow_response": "Every second the server takes is added before anything can appear.",
    "very_slow_response": "Nothing can appear until the page arrives: most visitors leave long before, and Google "
                          "crawls a slow site less often.",
    "thin_template_pages_dominate": "When most of what Google is offered is near-empty pages, it crawls and values "
                                    "the whole site less, including the pages that matter.",
    "add_to_cart_on_appointment_site": "Buy buttons on a business that works by appointment confuse visitors about "
                                       "how to get started, and pull them away from booking.",
    "nap_mismatch": "Google and AI assistants match the business across the web by its exact name, address and phone. "
                    "Different versions weaken that match for local search.",
    "menu_too_many_items": "A long menu makes every item harder to find, including the booking link.",
    "title_suffix_not_brand": "The end of each title is where people look for who you are; a keyword phrase there "
                              "wastes it and reads as spam.",
    "duplicate_google_tags": "Each extra tag is another script on every page, and retired IDs send data nowhere.",
    "site_name_not_brand": "Google shows the site name above your result; a keyword phrase there looks generic.",
    "schema_name_mismatch": "Google and AI assistants read the business name from the structured data. A different "
                            "name there can show up in search results, maps and AI answers instead of your brand.",
    "schema_empty_values": "Empty fields in structured data are ignored or flagged, and look careless to Google.",
    "a11y_skip_link": "Keyboard users must tab through the whole menu on every page before reaching the content.",
    "a11y_contrast": "Low-contrast text is hard to read for many people, especially on phones outdoors.",
    "a11y_tap_targets": "Small, crowded links cause mis-taps on phones.",
    "homepage_no_entity_schema": "Business details marked up on the homepage help Google and AI assistants connect "
                                 "the site with the business.",
}

# Platform-specific how-to, by group of checks. Menus are named as the platform shows them; generic otherwise.
GROUP_OF = {}
for _g, _codes in {
    "titles": ("missing_title", "title_too_long", "title_too_short", "duplicate_title", "title_under_30",
               "title_suffix_not_brand", "title_keyword_stuffing", "site_name_not_brand"),
    "descriptions": ("missing_meta_description", "meta_description_too_long", "meta_description_too_short",
                     "duplicate_meta_description", "description_same_as_title"),
    "headings": ("multiple_h1", "missing_h1", "duplicate_h1", "h1_too_long", "heading_level_skipped", "empty_heading"),
    "images": ("images_missing_alt", "alt_is_filename", "image_camera_filename", "image_alt_too_long"),
    "redirects": ("broken_page", "broken_internal_link", "link_to_redirect", "temporary_redirect", "redirect_chain",
                  "canonical_elsewhere_in_sitemap"),
    "speed": ("speed_score_low", "cwv_lcp_poor", "cwv_lcp_slow", "cwv_tbt_high", "page_too_heavy",
              "render_blocking_scripts", "too_many_scripts", "images_not_lazy", "images_missing_dimensions"),
    "schema": ("schema_missing_required", "schema_missing_recommended", "homepage_no_entity_schema", "breadcrumb_missing",
               "website_schema_missing", "org_no_logo", "schema_empty_values", "nap_mismatch", "schema_name_mismatch"),
    "headers": ("hsts_missing", "csp_missing", "clickjack_protection_missing", "nosniff_missing", "no_cache_headers"),
    "sitemap": ("not_in_sitemap", "sitemap_lists_redirect", "sitemap_lists_error", "noindex_in_sitemap"),
    "social": ("missing_open_graph", "og_image_logo", "og_image_broken", "og_image_small", "og_image_heavy"),
    "tags": ("duplicate_google_tags",),
    "pages": ("no_privacy_page", "no_about_page", "no_contact_page", "no_terms_page"),
}.items():
    for _c in _codes:
        GROUP_OF[_c] = _g

PLATFORM_STEPS = {
    "squarespace": {
        "titles": "In Squarespace: Pages panel, hover the page, click the gear (Page settings), then the SEO tab: "
                  "edit 'SEO title'. Products and blog posts have the same SEO tab in their own settings. "
                  "Marketing > SEO sets the title format used on every page.",
        "descriptions": "In Squarespace: Page settings (gear icon) > SEO tab > 'SEO description'. Without one, "
                        "Squarespace falls back to the page description or excerpt, which is how many pages end up "
                        "sharing the same text.",
        "headings": "In Squarespace: edit the page, select each extra heading and switch it from 'Heading 1' to "
                    "'Heading 2' in the text toolbar. Repeated sections (saved sections, product and blog layouts) "
                    "carry the same headings to every page that uses them.",
        "images": "In Squarespace: edit the image block > Content > 'Image alt text'. Gallery and product images use "
                  "the image's title or file name, so rename them to describe the photo.",
        "redirects": "In Squarespace: Settings > Developer tools > URL mappings, one line per redirect, for example "
                     "'/old-page -> /new-page 301'. Then update the links in the menu and pages that point at the old "
                     "address.",
        "speed": "In Squarespace: resize images to about 2,500 px wide and under 500 KB before uploading, remove "
                 "unused scripts from Settings > Developer tools > Code injection, and keep heavy galleries, video "
                 "backgrounds and pop-ups off the homepage. Squarespace controls its own core scripts; images and "
                 "third-party tags are what you can change.",
        "schema": "In Squarespace: fill in Settings > Business information (name, address, phone, hours): Squarespace "
                  "builds its basic structured data from it. Extra JSON-LD goes in Page settings > Advanced > Page "
                  "header code injection, on plans that allow code injection.",
        "headers": "Squarespace does not let site owners set HTTP headers (security or caching). This is a "
                   "platform limit, not a mistake on your side; note it and move on.",
        "sitemap": "Squarespace builds /sitemap.xml itself. A page is left out when it is disabled or set to 'Hide "
                   "page from search results' (Page settings > SEO).",
        "social": "In Squarespace: Page settings > Social image, and Marketing > SEO for the site-wide default.",
        "tags": "In Squarespace: check Settings > Developer tools > Code injection and Settings > External API keys / "
                "Google Analytics for a second copy of the same Google tag, and keep one.",
        "pages": "In Squarespace: add the page in the Pages panel and link it in the footer.",
    },
    "wordpress": {
        "titles": "In WordPress: edit the page and use the SEO plugin box (Yoast SEO or Rank Math) under the editor: "
                  "'SEO title'. The site-wide title pattern is in the plugin's settings for each content type.",
        "descriptions": "In WordPress: edit the page > SEO plugin box (Yoast SEO or Rank Math) > 'Meta description'.",
        "headings": "In WordPress: in the block editor, change extra 'Heading 1' blocks to H2. If the theme already "
                    "prints the page title as the H1, the content should start at H2.",
        "images": "In WordPress: Media > Library > select the image > 'Alternative Text'. Images already placed in "
                  "pages keep their old alt text, so update the image block too.",
        "redirects": "In WordPress: add 301 redirects with a redirect plugin (Redirection, or Rank Math > "
                     "Redirections), then update the links that point at the old address.",
        "speed": "In WordPress: add a caching plugin, serve images as WebP, delay non-essential JavaScript, and remove "
                 "plugins you don't use; each one can add scripts to every page.",
        "schema": "In WordPress: set the organisation or local business details in the SEO plugin (Yoast SEO or Rank "
                  "Math) and check the result in Google's Rich Results Test.",
        "headers": "In WordPress: ask the host to add the headers, or add them with a security plugin.",
        "sitemap": "In WordPress: the SEO plugin builds the sitemap; pages set to noindex in the plugin are left out.",
        "social": "In WordPress: the SEO plugin's 'Social' tab sets the share title, text and image per page.",
        "tags": "In WordPress: check the theme header, Site Kit and any tag-manager plugin for a second copy of the "
                "same Google tag, and keep one.",
        "pages": "In WordPress: Pages > Add New, then add it to the footer menu (Appearance > Menus or the site editor).",
    },
    "wix": {
        "titles": "In Wix: open the page's settings (Pages menu > ... > SEO basics) and edit the title tag.",
        "descriptions": "In Wix: Pages menu > ... > SEO basics > Meta description.",
        "images": "In Wix: click the image > Settings > 'What's in the image?' (the alt text).",
        "redirects": "In Wix: Dashboard > Marketing & SEO > SEO > URL Redirect Manager.",
        "headers": "Wix manages the server headers; there is nothing to set.",
        "sitemap": "Wix builds the sitemap itself; pages hidden from search engines are left out.",
    },
    "shopify": {
        "titles": "In Shopify: open the product, collection or page in the admin, scroll to 'Search engine listing', "
                  "click Edit and set 'Page title'. The homepage title is in Online Store > Preferences; the theme "
                  "decides the format used when a page has none.",
        "descriptions": "In Shopify: the same 'Search engine listing' box > 'Meta description'. The homepage "
                        "description is in Online Store > Preferences.",
        "headings": "In Shopify: headings come from the theme. Online Store > Themes > Customize, select the section "
                    "and change its heading, or in Edit code change the section's extra <h1> to <h2>.",
        "images": "In Shopify: open the product, click the photo under Media and add its alt text. Theme images: "
                  "Customize > the section > the image's alt text, where the theme offers it.",
        "redirects": "In Shopify: when you change a URL handle under 'Search engine listing', tick 'Create a URL "
                     "redirect'. Other redirects go on the admin's URL redirects page (type 'URL redirects' in the "
                     "admin search).",
        "speed": "In Shopify: remove apps you no longer use (their scripts often stay on every page), upload photos at "
                 "about 2,000 px wide, and keep heavy sliders, videos and pop-ups off the homepage. Shopify serves "
                 "its own core files; apps, images and the theme are what you can change.",
        "schema": "In Shopify: product, breadcrumb and organization structured data come from the theme (Online "
                  "Store > Themes > Edit code: usually the product section or a schema snippet).",
        "headers": "Shopify manages the server headers (security, caching, compression); there is nothing to set.",
        "sitemap": "Shopify builds /sitemap.xml and robots.txt itself. robots.txt can be changed with a "
                   "robots.txt.liquid template in the theme; a password-protected store is not indexed at all.",
    },
}

# What each Lighthouse metric means, and its thresholds (good, poor) as Google defines them.
METRICS = [
    ("fcp_ms", "First Contentful Paint", "When the first text or image appears.", 1800, 3000, "s"),
    ("lcp_ms", "Largest Contentful Paint", "When the main image or heading appears: the moment the page looks "
               "loaded.", 2500, 4000, "s"),
    ("tbt_ms", "Total Blocking Time", "How long scripts stop the page from responding to taps while it loads.",
               200, 600, "ms"),
    ("cls", "Cumulative Layout Shift", "How much the layout jumps while loading (0 is perfectly stable).", 0.1, 0.25, ""),
    ("si_ms", "Speed Index", "How quickly the visible part of the page fills in.", 3400, 5800, "s"),
]


# --------------------------------------------------------------------------- small helpers

def e(v) -> str:
    return html.escape("" if v is None else str(v))


def path_of(url: str | None) -> str:
    if not url:
        return ""
    p = urlsplit(url)
    if not p.scheme:
        return url
    return (p.path or "/") + (f"?{p.query}" if p.query else "")


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


def _pct(n: int, total: int) -> int:
    return round(100 * n / total) if total else 0


def _secs(ms: float | None) -> str:
    return "–" if ms is None else f"{ms / 1000:.1f} s"


def _metric_value(key: str, v) -> str:
    if v is None:
        return "–"
    if key == "cls":
        return f"{v:.2f}"
    if key == "tbt_ms":
        return f"{round(v):,} ms"
    return _secs(v)


def _metric_status(v, good, poor) -> str | None:
    if v is None:
        return None
    return GOOD if v <= good else NEEDS if v <= poor else POOR


def _noindex(r) -> bool:
    return any("noindex" in (v or "").lower() for v in (r["meta_robots"], r["x_robots_tag"]))


def _json(v, default):
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def site_config(site) -> dict:
    try:
        cfg = json.loads(site["config"] or "{}")
    except (TypeError, ValueError, IndexError, KeyError):
        cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def owner_text(site) -> dict:
    """The owner's own narrative for this site's audit (site config key "audit_report"): headline, summary
    paragraphs, recommendation ("fix" / "rebuild"), client name, conclusion. Missing keys fall back to text
    generated from the data."""
    o = site_config(site).get("audit_report") or {}
    return o if isinstance(o, dict) else {}


def agency_profile() -> dict:
    """The sender's branding: prospect.agency() plus optional colour and logo from settings.json."""
    from . import prospect

    a = dict(prospect.agency())
    try:
        raw = json.loads((data_dir() / "settings.json").read_text(encoding="utf-8")).get("agency") or {}
    except (OSError, ValueError):
        raw = {}
    color = str(raw.get("color") or raw.get("brand_color") or "")
    a["color"] = color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else "#1f6f5c"
    a["logo"] = raw.get("logo") or None
    return a


# --------------------------------------------------------------------------- platform

def detect_platform(conn: sqlite3.Connection, site, crawl) -> str:
    """The site's platform, from the site record, the owner's setting, or tell-tale signs in the stored crawl."""
    cfg = site_config(site)
    if cfg.get("platform") in PLATFORMS:
        return cfg["platform"]
    if site["kind"] == "wordpress":
        return "wordpress"
    if not crawl:
        return "custom"
    robots = (crawl["robots_txt"] or "").lower()
    if "squarespace" in robots:
        return "squarespace"
    if "shopify" in robots or (urlsplit(site["base_url"]).hostname or "").endswith(".myshopify.com"):
        return "shopify"
    if "wix.com" in robots:
        return "wix"
    hosts = Counter()
    for (u,) in conn.execute("SELECT DISTINCT to_url FROM links WHERE crawl_id = ? AND internal = 0 LIMIT 5000",
                             (crawl["id"],)):
        h = (urlsplit(u).hostname or "").lower()
        for key, sign in (("squarespace", "squarespace.com"), ("wix", "wixsite.com"),
                          ("webflow", "webflow.io"), ("shopify", "cdn.shopify.com")):
            if h.endswith(sign):
                hosts[key] += 1
    if hosts:
        return hosts.most_common(1)[0][0]
    if conn.execute("SELECT 1 FROM links WHERE crawl_id = ? AND to_url LIKE '%/wp-content/%' LIMIT 1",
                    (crawl["id"],)).fetchone():
        return "wordpress"
    return "custom"


# --------------------------------------------------------------------------- the crawl, as facts

def _crawl_facts(conn: sqlite3.Connection, site, crawl) -> dict:
    rows = conn.execute(
        """SELECT p.url, p.in_sitemap, s.* FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
           WHERE s.crawl_id = ?""", (crawl["id"],)).fetchall()
    html_rows = [r for r in rows if r["status_code"] == 200 and not r["error"]
                 and (r["content_type"] or "").startswith(("text/html", "application/xhtml"))]
    redirects = [r for r in rows if r["final_url"] and r["final_url"] != r["url"]]
    broken = [r for r in rows if r["error"] or (r["status_code"] or 0) >= 400]
    own = [r for r in html_rows if not r["final_url"] or r["final_url"] == r["url"]]
    noindex = [r for r in own if _noindex(r)]
    canon_else = [r for r in own if not _noindex(r) and r["canonical"] and r["canonical"] != r["url"]]
    indexable = [r for r in own if not _noindex(r) and (not r["canonical"] or r["canonical"] == r["url"])]
    other = len(rows) - len(indexable) - len(noindex) - len(canon_else) - len(redirects) - len(broken)
    sid = site["id"]
    known_internal = {r[0] for r in conn.execute("SELECT url FROM pages WHERE site_id = ?", (sid,))}
    known_internal |= {r[0] for r in conn.execute(
        "SELECT DISTINCT to_url FROM links WHERE crawl_id = ? AND internal = 1", (crawl["id"],))}
    external = conn.execute("SELECT COUNT(DISTINCT to_url) FROM links WHERE crawl_id = ? AND internal = 0",
                            (crawl["id"],)).fetchone()[0]
    sitemap_urls = conn.execute("SELECT COUNT(*) FROM pages WHERE site_id = ? AND in_sitemap = 1", (sid,)).fetchone()[0]
    inlinks = {r[0]: r[1] for r in conn.execute(
        """SELECT to_url, COUNT(DISTINCT from_page_id) FROM links WHERE crawl_id = ? AND internal = 1
           GROUP BY to_url""", (crawl["id"],))}
    return {
        "rows": rows, "by_url": {r["url"]: r for r in rows}, "html": html_rows, "indexable": indexable,
        "inlinks": inlinks,
        "overview": {
            "total_urls": len(known_internal) + external, "internal_urls": len(known_internal),
            "external_urls": external, "crawled": len(rows), "html_pages": len(html_rows),
            "indexable": len(indexable), "non_indexable": len(rows) - len(indexable),
            "breakdown": {"redirect": len(redirects), "noindex": len(noindex), "canonicalised": len(canon_else),
                          "broken": len(broken), "other": max(0, other)},
            "broken": len(broken), "sitemap_urls": sitemap_urls,
            "truncated": bool(crawl["truncated"]), "max_pages": crawl["max_pages"],
            "finished_at": crawl["finished_at"], "started_at": crawl["started_at"],
        },
    }


# --------------------------------------------------------------------------- findings

def _detail_text(code: str, d: dict, subject: str = "") -> str:
    """One measured fact from an issue's stored detail, in words ("" when the detail has an unexpected shape)."""
    try:
        return _detail_raw(code, d if isinstance(d, dict) else {}, subject)
    except (TypeError, ValueError, KeyError, IndexError, AttributeError):
        return ""


def _detail_raw(code: str, d: dict, subject: str) -> str:
    first = lambda key: (d.get(key) or [None])[0]  # noqa: E731
    if code == "add_to_cart_on_appointment_site":
        says = str(d.get("says") or "").strip(" *\"'“”")
        return (f"the site says “{says}” on {path_of(d.get('said_on'))}, yet "
                f"{d.get('pages_with_buy_buttons'):,} pages carry 'Add to cart' buttons")
    if code == "wp_plugins_outdated" and d.get("plugins"):
        return ("; ".join(f"{p['name']} {p['installed']} (now {p['latest']})" for p in d["plugins"][:6])
                + ". Versions read from the site's public file addresses; the WordPress dashboard shows the exact list")
    if code == "third_party_heavy" and d.get("parties"):
        return (f"{d.get('kb', 0):,} KB and {d.get('ms', 0):,} ms of processing from outside services: "
                + "; ".join(f"{p['entity']} ({round(p.get('bytes', 0) / 1024):,} KB, {p.get('main_thread_ms', 0):,} ms)"
                            for p in d["parties"][:5]))
    if code == "uncrawlable_links" and d.get("examples"):
        return "for example " + "; ".join(str(x) for x in d["examples"][:3])
    if code in ("spelling_errors", "profanity") and d.get("examples"):
        return "; ".join(f"“{x.get('word')}” in “{(x.get('context') or '').strip('… ')}”" for x in d["examples"][:2])
    if code == "alt_is_filename" and "images" in d:
        return f"{d.get('count')} of {d['images']} images have a file name as alt text, e.g. “{first('examples')}”"
    if code == "duplicate_content" and d.get("same_as"):
        return f"same content as {path_of(d['same_as'][0])} ({', '.join(d.get('how') or [])})"
    if code == "duplicate_google_tags" and d.get("tags"):
        return (f"{len(d['tags'])} separate Google tags load ({', '.join(d['tags'])})"
                + (f"; {', '.join(d['retired'])} is a retired Universal Analytics ID" if d.get("retired") else ""))
    if code == "menu_too_many_items" and d.get("labels"):
        return f"{d.get('items')} items in the main menu: {', '.join(d['labels'][:12])}"
    if code == "nap_mismatch":
        vals = d.get("addresses") or d.get("phones") or []
        distinct = list(dict.fromkeys(str(a.get("value")) for a in vals))
        return (f"{len(distinct)} different versions: " + "; ".join(f"“{v}”" for v in distinct[:4])
                + f" (in {', '.join(sorted({str(a.get('source')).split(' (')[0] for a in vals}))})")
    if code == "schema_empty_values" and d.get("empty"):
        return "empty fields: " + ", ".join(f"{x.get('property')} (on {x.get('pages'):,} pages)" for x in d["empty"][:4])
    if code == "schema_name_mismatch" and d.get("schema_name"):
        return (f"the structured data names the business \u201c{d['schema_name']}\u201d, but the site calls itself "
                f"\u201c{d.get('site_name')}\u201d (site name, social tags and titles). Google may show the wrong name.")
    if code == "site_name_not_brand":
        return f"the business is “{d.get('business_name')}”, but the site name is “{d.get('website_name')}”"
    if code == "og_image_small" and d.get("size"):
        w, h = d["size"]
        said = d.get("declared")
        return (f"the share image is {w}×{h} px" + (" (square)" if w == h else "")
                + (f", though the page says {said[0]}×{said[1]}" if said and list(said) != [w, h] else ""))
    if code == "og_image_broken" and d.get("image"):
        return (f"{d['image']} answers " + (f"with error {d['status']}" if d.get("status") and d["status"] != 200
                                             else f"with {d.get('type') or 'no file type'}, not an image"
                                             if d.get("status") == 200 else f"nothing ({d.get('error') or 'no answer'})"))
    if code == "og_image_heavy" and d.get("bytes"):
        return f"the share image is {d['bytes'] / 1e6:.1f} MB"
    if code == "old_urls_lost" and d.get("count"):
        return (f"{d['count']} of {d.get('checked'):,} old addresses checked answer 404"
                + (f" ({d['with_value']} still have links from other sites or Google clicks)" if d.get("with_value") else "")
                + ", e.g. " + ", ".join(d.get("examples") or [])
                + (f"; {d['to_check'] - d['checked']:,} more archived addresses not checked yet"
                   if (d.get("to_check") or 0) > (d.get("checked") or 0) else ""))
    if code == "cookie_check_redirect" and d.get("pages"):
        hops = [urlsplit(h).netloc + urlsplit(h).path for h in ((d.get("example") or {}).get("hops") or [])[1:4]]
        return (f"{d['pages']:,} pages first redirected a visitor without cookies"
                + (f" via {' → '.join(hops)}" if hops else "") + " and back to the same page")
    if code == "hard_to_read" and d.get("grade"):
        return (f"reading grade {d['grade']:.0f} (sentences average {d.get('words_per_sentence')} words, "
                f"over {d.get('words'):,} words of text)")
    if code in ("slow_response", "very_slow_response") and d.get("ms"):
        return f"the server took {d['ms'] / 1000:.1f} s to answer"
    if code == "thin_template_pages_dominate" and d.get("sitemap_urls"):
        return (f"{d['thin_template_urls']:,} of the {d['sitemap_urls']:,} sitemap addresses ({d.get('share_pct')}%) "
                f"are thin pages built from one template ({d.get('pattern')}): in a sample of "
                f"{d.get('pages_sampled')} the median page has {d.get('median_words')} words, "
                f"{d.get('short_titles_pct')}% have short titles and {d.get('duplicate_descriptions_pct')}% share a "
                f"description")
    if code == "title_suffix_not_brand" and d.get("ending"):
        return (f"{d.get('titles')} of {d.get('of_titles')} titles end with “{d['ending']}” instead of the business "
                f"name, e.g. “{first('examples')}”")
    if code == "unsupported_claims" and d.get("claims"):
        c = str(d["claims"][0])
        return f"“{c[:160]}{'…' if len(c) > 160 else ''}”"
    if d.get("lighthouse_audit"):
        ex = (d.get("examples") or [{}])[0] or {}
        bits = []
        if isinstance(ex.get("contrast"), dict):
            c = ex["contrast"]
            bits.append(f"contrast {c.get('ratio')}:1, needs {c.get('needed')}")
        if ex.get("size_px"):
            bits.append(f"{ex['size_px']} px")
        label = str(ex.get("nodeLabel") or "").strip()[:60]
        return (f"{d.get('elements')} element{'s' if d.get('elements') != 1 else ''} fail Lighthouse's "
                f"'{d.get('lighthouse_audit')}' check" + (f", e.g. “{label}”" if label else "")
                + (f" ({', '.join(bits)})" if bits else ""))
    if code == "a11y_skip_link":
        return "no 'Skip to content' link before the menu"
    count_label = {
        "multiple_h1": "H1 headings", "empty_links": "links without text", "render_blocking_scripts":
        "blocking scripts in the page head", "images_missing_dimensions": "images without width and height",
        "image_camera_filename": "images named like IMG_1234.jpg", "images_not_lazy": "images loaded straight away",
        "generic_anchor_text": "'read more'-style links", "empty_heading": "empty headings", "long_paragraphs":
        "paragraphs over 150 words", "images_missing_alt": "images without alt text", "too_many_iframes": "iframes",
        "alt_is_filename": "images with a file name as alt text",
    }
    if "lcp_ms" in d:
        return f"main content appears after {d['lcp_ms'] / 1000:.1f} s ({d.get('source') or 'lab test'})"
    if "tbt_ms" in d:
        return f"{round(d['tbt_ms']):,} ms of blocking JavaScript"
    if "cls" in d:
        return f"layout shift {d['cls']:.2f}"
    if "score" in d:
        return f"mobile speed score {d['score']}/100"
    if "title" in d and "length" in d:
        return f"“{d['title']}” ({d['length']} characters)"
    if "text" in d and "also_on" in d:
        n = d.get("also_on_count") or len(d["also_on"])
        txt = re.sub(r"\s+", " ", str(d["text"])).strip()
        txt = txt[:70] + ("…" if len(txt) > 70 else "")
        return f"“{txt}” is also used on {path_of(d['also_on'][0])}" + (f" and {n - 1} more" if n > 1 else "")
    if "h1" in d and "also_on" in d:
        return f"H1 “{d['h1']}” is also used on {path_of(d['also_on'][0])}"
    if isinstance(d.get("words"), int):
        extra = f" ({d['words_with_template']:,} counting menus and footer)" if d.get("words_with_template") else ""
        return f"{d['words']:,} words of its own text{extra}"
    if "length" in d:
        return f"{d['length']} characters"
    if "count" in d and code in count_label:
        return f"{d['count']} {count_label[code]}"
    if "target" in d and "status" in d:
        return f"links to {path_of(d['target'])}, which answers HTTP {d['status']}"
    if "target" in d and "final" in d:
        return f"links to {path_of(d['target'])}, which redirects to {path_of(d['final'])}"
    if "target" in d and "canonical" in d:
        return f"links to {path_of(d['target'])}, whose canonical is {path_of(d['canonical'])}"
    if "status" in d and isinstance(d["status"], int):
        return f"answers HTTP {d['status']}"
    if "type" in d and "missing" in d:
        return f"{d['type']} markup is missing {', '.join(map(str, d['missing'][:4]))}"
    if "missing" in d and isinstance(d["missing"], list):
        return "missing " + ", ".join(map(str, d["missing"][:4]))
    if "hops" in d:
        return " → ".join(f"{path_of(u)} ({s})" for u, s in d["hops"][:3])
    if "bytes" in d:
        return f"{d['bytes'] / 1_000_000:.1f} MB"
    if "ratio" in d:
        return f"{d['ratio'] * 100:.0f}% of the HTML is visible text"
    if "scripts" in d:
        return f"{d['scripts']} external scripts"
    if "links_in" in d:
        return f"{d['links_in']:,} internal links point to it"
    if "canonical" in d:
        return f"canonical points to {path_of(d['canonical'])}"
    if "ctas" in d:
        return f"{d['ctas']} call to action on a long article"
    if "similar_to" in d and d["similar_to"]:
        return f"almost the same text as {path_of(d['similar_to'][0])}"
    if "last" in d:
        return f"last updated {d['last']}"
    if "lengths" in d:
        return f"H1 of {d['lengths'][0]} characters"
    if "from" in d and isinstance(d["from"], list) and d["from"]:
        return f"only linked from {path_of(d['from'][0])}"
    if subject:
        return subject if not subject.startswith("http") else path_of(subject)
    parts = [f"{k}: {v}" for k, v in d.items() if isinstance(v, (str, int, float)) and len(str(v)) < 60][:2]
    return "; ".join(parts)


def _title_for(code: str, g: dict, total: int, speed: dict) -> str:
    """A specific, numbered title ("199 of 292 pages ..."), falling back to the check's own title."""
    c = checks.CATALOG.get(code)
    base = c.title if c else code.replace("_", " ").capitalize()
    n, rows = g["pages"], g["rows"]
    d0 = g["details"][0][1] if g["details"] and isinstance(g["details"][0][1], dict) else {}
    lazy = {
        "thin_template_pages_dominate": lambda: f"{d0['share_pct']}% of the sitemap is thin pages from one template",
        "add_to_cart_on_appointment_site": lambda: f"'Add to cart' on {d0['pages_with_buy_buttons']:,} pages of an "
                                                   "appointment-only business",
        "nap_mismatch": lambda: "The business address or phone is written in different ways across the site",
        "menu_too_many_items": lambda: f"{d0['items']} items in the main menu",
        "title_suffix_not_brand": lambda: f"Titles end with “{d0['ending']}”, not the business name",
        "duplicate_google_tags": lambda: f"{len(d0['tags'])} separate Google tags load on every page",
        "schema_empty_values": lambda: (f"Structured data has empty fields on "
                                        f"{max(x.get('pages') or 0 for x in d0['empty']):,} pages"),
        "site_name_not_brand": lambda: "The site name is a keyword phrase, not the business name",
        "wp_core_outdated": lambda: f"WordPress {d0['installed']} is running; the current version is {d0['latest']}",
        "email_spf_missing": lambda: f"Email from {d0['domain']} has no SPF record",
        "email_spf_invalid": lambda: f"The SPF record of {d0['domain']} is broken or allows anyone to send",
        "email_dmarc_missing": lambda: f"Email from {d0['domain']} has no DMARC policy",
        "email_dmarc_monitoring": lambda: f"DMARC for {d0['domain']} only monitors (p=none)",
        "wp_plugins_outdated": lambda: (f"{len(d0['plugins'])} of {d0['checked']} WordPress plugins we could identify "
                                        "have updates waiting"),
    }
    site_level = None
    if code in lazy and (not n or code in ("menu_too_many_items", "duplicate_google_tags", "schema_empty_values",
                                           "site_name_not_brand")):
        try:
            site_level = lazy[code]()
        except (KeyError, TypeError, ValueError):
            site_level = None
    if site_level:
        return site_level
    of = f"{n:,} of {total:,} pages" if total else _plural(n, "page")
    worst_lcp = speed.get("worst_lcp")
    t = {
        "multiple_h1": f"{of} have more than one H1 heading",
        "missing_h1": f"{_plural(n, 'page')} have no H1 heading" if n != 1 else "1 page has no H1 heading",
        "duplicate_h1": f"{_plural(n, 'page')} share their H1 with another page",
        "missing_title": "1 page has no title tag" if n == 1 else f"{n:,} pages have no title tag",
        "title_too_long": f"{_plural(n, 'title')} are cut off in Google (over 60 characters)" if n != 1
                          else "1 title is cut off in Google (over 60 characters)",
        "title_too_short": f"{_plural(n, 'title')} are too short to describe the page" if n != 1
                           else "1 title is too short to describe the page",
        "duplicate_title": f"{n:,} pages share a title with another page",
        "missing_meta_description": "1 page has no meta description" if n == 1 else f"{n:,} pages have no meta description",
        "meta_description_too_long": f"{_plural(n, 'meta description')} run past Google's ~160 characters",
        "duplicate_meta_description": f"{of} reuse a meta description from another page",
        "thin_content": f"{of} have under 200 words of their own text",
        "near_duplicate_content": f"{_plural(n, 'page')} are near-copies of another page",
        "images_missing_alt": f"Images without alt text on {of}",
        "image_camera_filename": f"Camera file names (IMG_1234.jpg) on {of}",
        "empty_links": f"Links with no text on {of}",
        "heading_level_skipped": f"Headings skip a level on {of}",
        "render_blocking_scripts": f"Scripts block the first paint on {of}",
        "images_missing_dimensions": f"Images without width and height on {of}",
        "images_not_lazy": f"Images further down load straight away on {_plural(n, 'page')}",
        "breadcrumb_missing": f"No breadcrumb markup on {of}",
        "schema_missing_required": f"Structured data is missing required fields on {of}",
        "link_to_redirect": f"{rows:,} internal links on {_plural(n, 'page')} go through a redirect",
        "broken_internal_link": f"{_plural(rows, 'internal link')} lead to a missing page",
        "broken_page": "1 page answers with an error" if n == 1 else f"{n:,} pages answer with an error",
        "temporary_redirect": f"{_plural(n, 'address', 'addresses')} use a temporary (302) redirect",
        "author_no_profile": f"{_plural(n, 'article')} name an author without a profile link",
        "no_social_proof": f"No reviews or testimonials on {_plural(n, 'key page')}",
        "few_ctas": f"{_plural(n, 'long article')} with at most one call to action",
        "speed_score_low": (f"Mobile speed score of {speed['min_perf']}–{speed['max_perf']}/100 on the pages tested"
                            if speed.get("min_perf") is not None and speed["min_perf"] != speed["max_perf"]
                            else f"Mobile speed score of {speed.get('min_perf')}/100" if speed.get("min_perf") is not None
                            else base),
        "cwv_lcp_poor": (f"Main content takes {worst_lcp / 1000:.1f} s to appear on a phone" if worst_lcp else base),
        "cwv_tbt_high": (f"Scripts freeze the page for {speed['worst_tbt'] / 1000:.1f} s while it loads on a phone"
                         if speed.get("worst_tbt") else base),
        "page_too_heavy": base,
        "comparison_no_table": f"{_plural(n, 'comparison page')} without a comparison table",
        "no_question_headings": f"{_plural(n, 'long page')} without question-style headings",
        "no_summary": f"{_plural(n, 'long article')} without a summary up front",
        "no_methodology": f"{_plural(n, 'comparison page')} without a 'how we chose' section",
        "h1_too_long": f"{_plural(n, 'H1 heading')} over 70 characters",
        "not_in_sitemap": f"{_plural(n, 'indexable page')} missing from the sitemap",
        "missing_open_graph": f"{_plural(n, 'page')} without social share tags",
        "generic_anchor_text": f"'Read more'-style link text on {_plural(n, 'page')}",
        "empty_heading": f"Empty heading tags on {_plural(n, 'page')}",
        "title_under_30": f"{of} have a title under 30 characters",
        "alt_is_filename": f"Image alt text is just a file name on {of}",
        "duplicate_content": f"{_plural(n, 'page')} duplicate another page's content",
        "orphan_page": f"{_plural(n, 'page')} in the sitemap that no page links to",
        "spelling_errors": f"Spelling mistakes on {_plural(n, 'page')}",
        "profanity": f"Swear words on {_plural(n, 'page')}",
        "unsupported_claims": f"Big claims without proof on {_plural(n, 'page')}",
        "slow_response": f"The server is slow to answer on {_plural(n, 'page')}",
        "very_slow_response": f"The server takes many seconds to send {_plural(n, 'page')}",
        "missing_h1": f"{_plural(n, 'page')} have no H1 heading" if n != 1 else "1 page has no H1 heading",
    }.get(code)
    if t:
        return t
    if n and total:
        return f"{base} ({n:,} of {total:,} pages)" if n > 1 else f"{base} (1 page)"
    return base


def _severity(code: str, base: str, g: dict, share: float | None, speed: dict, key_urls: set[str]) -> tuple[str, str | None]:
    """Report severity and, when it differs from the check's own, the rule that changed it."""
    if code in CRITICAL_CODES:
        return "critical", "keeps the whole site out of Google or unsafe"
    if code == "template_leftovers":  # on any page: visitors conclude the business is not real or not cared for
        return "critical", "template text tells every visitor the site is unfinished"
    if code == "cwv_lcp_poor" and (speed.get("worst_lcp") or 0) > 10_000:
        return "critical", "mobile LCP over 10 s"
    if code == "cwv_lcp_poor":
        return "high", "mobile LCP over 4 s"
    if code == "speed_score_low" and speed.get("min_perf") is not None and speed["min_perf"] < 30:
        return "high", "mobile speed score under 30"
    if code in ("not_in_google", "dropped_from_google") and set(g["urls"]) & key_urls:
        return "high", "the homepage or a key page is not in Google"
    if code in ("broken_page", "broken_internal_link", "server_error") and (set(g["urls"]) & key_urls
                                                                           or set(g["targets"]) & key_urls):
        return "high", "touches the homepage or a key page"
    if base == "high" and share is not None and share < RARE_SHARE and not (set(g["urls"]) & key_urls):
        return "medium", f"only on {_plural(g['pages'], 'page')}, none of them a key page"
    if base == "high":
        return "high", None
    if base == "medium" and share is not None and share > TEMPLATE_SHARE:
        return "high", "on most pages (template-wide)"
    if base == "low" and share is not None and share > TEMPLATE_SHARE and code in WIDE_MATTERS:
        return "medium", "on most pages (template-wide)"
    return base if base in SEV_RANK else "medium", None


def _effort(code: str, platform: str) -> str:
    eff = EFFORT.get(code, "medium")
    if code in ("render_blocking_scripts", "too_many_scripts") and platform in ("squarespace", "wix"):
        eff = "high"  # the platform owns most of those scripts
    return eff


def _fix_steps(code: str, platform: str, extra: list[str] | None = None) -> list[str]:
    c = checks.CATALOG.get(code)
    steps = []
    plat = PLATFORM_STEPS.get(platform, {}).get(GROUP_OF.get(code, ""))
    if c and c.fix:
        steps.append(c.fix)
    if plat:
        steps.append(plat)
    steps += extra or []
    if not steps:
        steps.append("Open the issue in SEO Command Center for the affected addresses and the fix.")
    return steps


def _speed_facts(conn: sqlite3.Connection, site) -> dict:
    from . import speed as sp

    mob = [r for r in sp.latest(conn, site["id"], "mobile") if not r["error"]]
    desk = [r for r in sp.latest(conn, site["id"], "desktop") if not r["error"]]
    perf = [r["performance"] for r in mob if r["performance"] is not None]
    a11y = [r["accessibility"] for r in mob if r["accessibility"] is not None]
    lcp = [r["lcp_ms"] for r in mob if r["lcp_ms"] is not None]
    tbt = [r["tbt_ms"] for r in mob if r["tbt_ms"] is not None]
    return {"mobile": mob, "desktop": desk,
            "median_perf": round(statistics.median(perf)) if perf else None,
            "min_perf": min(perf) if perf else None, "max_perf": max(perf) if perf else None,
            "median_a11y": round(statistics.median(a11y)) if a11y else None,
            "worst_lcp": max(lcp) if lcp else None, "worst_tbt": max(tbt) if tbt else None}


def _axe_info(site) -> dict:
    """Which pages axe-core checked in the latest visual capture (for the method note)."""
    try:
        from . import visual

        return visual.axe_summary(visual.facts(site["name"]))
    except Exception:  # noqa: BLE001
        return {"pages": 0, "version": None}


def _visual_items(conn: sqlite3.Connection, site) -> tuple[list[dict], bool]:
    """Findings from the visual review (visual.findings) and the expert design notes (expert.json), if any.
    Works before that module exists, and tolerates missing functions or files."""
    items: list[dict] = []
    folder = data_dir() / "visual" / site["name"]
    try:
        from . import visual  # type: ignore[attr-defined]
    except ImportError:
        visual = None
    if visual is not None and hasattr(visual, "findings"):
        try:
            items += [dict(x, source="visual") for x in (visual.findings(conn, site) or []) if isinstance(x, dict)]
        except Exception:  # noqa: BLE001  (a broken capture must not stop the report)
            pass
    expert = folder / "expert.json"
    if expert.exists():
        try:
            raw = json.loads(expert.read_text(encoding="utf-8"))
            raw = raw.get("findings", []) if isinstance(raw, dict) else raw
            items += [dict(x, source="expert") for x in raw if isinstance(x, dict)]
        except (OSError, ValueError):
            pass
    shots = folder.exists() and any(p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") for p in folder.rglob("*"))
    return items, bool(items) or shots


def _norm_visual(x: dict, folder: Path) -> dict | None:
    area = str(x.get("area") or "ux").lower()
    area = {"ui": "ux", "design": "ux", "cro": "conversion", "a11y": "accessibility", "speed": "performance"}.get(area, area)
    if area not in AREA_LABEL:
        area = "ux"
    sev = str(x.get("severity") or "medium").lower()
    sev = sev if sev in SEV_RANK else "medium"
    eff = str(x.get("effort") or "medium").lower()
    eff = eff if eff in EFF_RANK else "medium"
    title = str(x.get("title") or "").strip()
    if not title:
        return None
    fix = x.get("fix") or []
    fix = [str(s) for s in fix] if isinstance(fix, list) else [str(fix)]
    urls = x.get("urls") or ([x["url"]] if x.get("url") else [])
    shot = x.get("screenshot")
    if shot:
        p = Path(shot)
        shot = str(p if p.is_absolute() else folder / p)
    return {"code": str(x.get("code") or f"visual_{re.sub(r'[^a-z0-9]+', '_', title.lower())[:40]}"),
            "area": area, "severity": sev, "effort": eff, "title": title, "found": str(x.get("found") or ""),
            "why": str(x.get("why") or ""), "fix": fix, "where": [path_of(u) for u in urls[:4]],
            "where_more": max(0, len(urls) - 4), "pages": len(urls), "share": None, "template": False,
            "foundation": bool(x.get("foundation")), "source": x.get("source", "visual"),
            "screenshot": shot, "caption": str(x.get("caption") or ""), "minor": False, "rule": None,
            "fixable": None, "rows": len(urls)}


def _issues(conn: sqlite3.Connection, site, crawl, **kw) -> list[dict]:
    """Open issues seen by the latest crawl's audit (or not tied to a crawl). Issues still open from an earlier,
    different set of crawled pages are left out, so every count matches the pages of this crawl."""
    return [i for i in checks.open_issues(conn, site["id"], **kw) if i["crawl_id"] in (crawl["id"], None)]


def findings(conn: sqlite3.Connection, site, crawl, cf: dict, speed: dict, platform: str) -> tuple[list[dict], bool]:
    """Every open issue grouped by code (one finding each), plus visual and expert findings."""
    total = len(cf["html"])
    home = (cf["by_url"].get(crawl["start_url"]) or {})
    home_url = (home["final_url"] if home else None) or crawl["start_url"]
    key_urls = {home_url, crawl["start_url"]} | {r["url"] for r in cf["indexable"] if KEY_PAGE.search(path_of(r["url"]))}
    depth = {r["url"]: (r["depth"] if r["depth"] is not None else 99) for r in cf["rows"]}
    type_sizes = page_type_sizes(r["url"] for r in cf["html"])
    groups: dict[str, dict] = {}
    for i in _issues(conn, site, crawl):
        g = groups.setdefault(i["code"], {"code": i["code"], "severity": i["severity"], "discipline": i["discipline"],
                                          "urls": [], "rows": 0, "details": [], "targets": []})
        g["rows"] += 1
        if i["url"] and i["url"] not in g["urls"]:
            g["urls"].append(i["url"])
        d = _json(i["detail"], {})
        if isinstance(d, dict) and d.get("target"):
            g["targets"].append(d["target"])
        if len(g["details"]) < 400:
            g["details"].append((i["url"], d, i["subject"]))
    out = []
    for code, g in groups.items():
        g["pages"] = len(g["urls"])
        share = g["pages"] / total if (g["pages"] and total) else None
        sev, rule = _severity(code, g["severity"], g, share, speed, key_urls)
        area = CODE_AREA.get(code) or DISCIPLINE_AREA.get(g["discipline"], "seo")
        template = share is not None and share > TEMPLATE_SHARE
        urls = sorted(g["urls"], key=lambda u: (u not in key_urls, depth.get(u, 99), len(u)))
        templates = template_spread(g["urls"], type_sizes)
        # found: the spread, then up to two measured examples
        examples, twins = [], set()
        for u, d, subj in sorted(g["details"], key=lambda t: (t[0] not in key_urls, depth.get(t[0] or "", 99))):
            if u and u in twins:  # "A is also on B" then "B is also on A" says the same thing twice
                continue
            txt = _detail_text(code, d, subj)
            if txt and (u, txt) not in examples:
                examples.append((u, txt))
                if isinstance(d, dict):
                    for k in ("also_on", "similar_to", "same_as"):
                        twins.update(x for x in (d.get(k) or []) if isinstance(x, str))
            if len(examples) == 2:
                break
        if not urls:  # site-level issues that name example pages in their detail
            for _, d, _ in g["details"][:1]:
                if isinstance(d, dict):
                    urls = [x for x in (d.get("examples") or []) if isinstance(x, str) and x.startswith("http")]
        lh = any(isinstance(d, dict) and d.get("lighthouse_audit") for _, d, _ in g["details"][:3])
        tested = len({r["url"] for r in speed["mobile"] + speed["desktop"]})
        if lh and tested:
            spread = f"Lighthouse found this on {g['pages']} of the {_plural(tested, 'page')} it tested."
        elif g["pages"] and total:
            pct = _pct(g["pages"], total)
            spread = (f"Found on {g['pages']:,} of the {total:,} pages we crawled ({pct}%)" if pct >= 1 else
                      f"Found on {_plural(g['pages'], 'page')} of the {total:,} crawled")
            if g["rows"] > g["pages"]:
                spread += f", {g['rows']:,} instances in all"
            by_type = "" if (template and share >= 0.9) else _template_sentence(templates, g["pages"])
            spread += ("." + by_type if by_type or not template else ". It sits in the shared template, so it repeats on "
                       + ("almost every page." if share >= 0.9 else "most pages."))
        elif examples:
            spread = ""
        else:
            spread = "A site-wide check, made once."
        if code in ("schema_empty_values", "menu_too_many_items", "duplicate_google_tags", "site_name_not_brand") and examples:
            spread = ""  # measured once for the whole site; the detail says how far it reaches
        if not g["pages"] or not spread:  # site-level: the measured detail is the finding
            ex = " ".join(t[0].upper() + t[1:] + "." for _, t in examples[:1])
        else:
            ex = " ".join(f"{('On ' + path_of(u) + ': ') if u else ''}{t}." for u, t in examples)
        found = f"{spread} {ex}".strip()
        if code in ("speed_score_low", "cwv_lcp_poor", "cwv_tbt_high") and speed["mobile"]:
            tested = "; ".join(f"{path_of(r['url'])} scored {r['performance']}/100, main content after "
                               f"{_secs(r['lcp_ms'])}" + (f", {r['tbt_ms'] / 1000:.1f} s of blocked taps"
                                                           if code == "cwv_tbt_high" and r["tbt_ms"] else "")
                               for r in speed["mobile"][:4])
            found = f"Lighthouse lab test on a phone profile: {tested}."
            tops = [(r, sp_mod.biggest_lcp_phase((r.get("audits") or {}).get("lcp_phases"))) for r in speed["mobile"][:4]]
            r, top = next(((r, t) for r, t in tops if t), (None, None))
            if code == "cwv_lcp_poor" and top:
                found += f" On {path_of(r['url'])}, most of the wait ({top['share']}%) is {top['label']}."
        c = checks.CATALOG.get(code)
        why = WHY.get(code)
        if not why:
            why = {"seo": "It makes the page harder for Google and AI assistants to understand, list or trust.",
                   "performance": "Slower pages lose visitors, especially on phones.",
                   "accessibility": "It makes the site harder or impossible to use for people with disabilities.",
                   "conversion": "It costs enquiries: visitors hesitate or can't find the next step.",
                   "ux": "It makes the site harder to use or look less cared for."}[area]
        minor = code in MINOR_ONLY or (sev == "low" and share is not None and share < 0.2 and not (set(urls) & key_urls))
        if sev in ("critical", "high"):
            minor = False
        fixable = next((k for k, codes in TOOL_FIXABLE.items() if code in codes), None)
        out.append({
            "code": code, "area": area, "severity": sev, "base_severity": g["severity"], "rule": rule,
            "effort": _effort(code, platform), "title": _title_for(code, g, total, speed), "found": found, "why": why,
            "fix": _fix_steps(code, platform), "where": [path_of(u) for u in urls[:4]],
            "where_more": max(0, len(urls) - 4), "pages": g["pages"], "rows": g["rows"], "share": share,
            "template": template, "page_types": templates,
            "foundation": template or code in BUILD_CODES, "source": "crawl",
            "screenshot": None, "caption": "", "minor": minor, "fixable": fixable,
            "check_title": c.title if c else code,
        })
    # the visual review and expert notes
    vis, ux_measured = _visual_items(conn, site)
    folder = data_dir() / "visual" / site["name"]
    have = {f["code"] for f in out}
    expert_by_title: dict[str, dict] = {}
    for k, x in enumerate(vis):
        f = _norm_visual(x, folder)
        if f is None:
            continue
        if f["source"] == "expert" or f["code"] == "expert_review":
            f["code"] = f"expert_{x.get('id', k)}"
            # the same problem recorded twice by a review (same title): one finding with all its pages
            key = re.sub(r"[^a-z0-9]+", " ", f["title"].lower()).strip()[:90]
            first = expert_by_title.get(key)
            if first is not None:
                paths = list(dict.fromkeys((first.get("where") or []) + (f.get("where") or [])))
                first["where"], first["where_more"] = paths[:4], max(0, len(paths) - 4) + (first.get("where_more") or 0)
                first["pages"] = first["rows"] = len(paths)
                continue
            expert_by_title[key] = f
        if f["code"] not in have:
            have.add(f["code"])
            out.append(f)
    # derived from the stored crawl: links to the platform's built-in address (e.g. name.squarespace.com)
    plat_host = {"squarespace": "squarespace.com", "wix": "wixsite.com",
                 "webflow": "webflow.io"}.get(platform)
    if plat_host and "platform_address_links" not in have:
        hits = sorted({(r[0], r[1]) for r in conn.execute(
            """SELECT p.url, l.to_url FROM links l JOIN pages p ON p.id = l.from_page_id
               WHERE l.crawl_id = ? AND l.internal = 0 AND l.to_url LIKE ?""", (crawl["id"], f"%{plat_host}%"))
            if (urlsplit(r[1]).hostname or "").endswith("." + plat_host)})
        if hits:
            pages = sorted({h[0] for h in hits}, key=lambda u: (depth.get(u, 99), len(u)))
            share = len(pages) / total if total else None
            out.append({
                "code": "platform_address_links", "area": "seo", "severity": "medium", "base_severity": "medium",
                "rule": None, "effort": "low",
                "title": f"{_plural(len(hits), 'link')} point to the {PLATFORMS[platform]} test address instead of "
                         f"the real domain",
                "found": f"{len(hits):,} links on {_plural(len(pages), 'page')} go to "
                         f"{urlsplit(hits[0][1]).hostname}, for example {path_of(pages[0])} links to {hits[0][1]}.",
                "why": "Those links leave your domain: visitors land on a second copy of the site, and the links pass "
                       "no value to your own pages.",
                "fix": [f"Change each link to the same page on {urlsplit(site['base_url']).hostname}.",
                        "Search the site's text and buttons for the built-in address; it is often pasted from an "
                        "old preview."],
                "where": [path_of(u) for u in pages[:4]], "where_more": max(0, len(pages) - 4), "pages": len(pages),
                "rows": len(hits), "share": share, "template": False, "foundation": False, "source": "crawl",
                "screenshot": None, "caption": "", "minor": False, "fixable": None,
                "check_title": "Links to the platform's built-in address"})
    # refs: per area, by severity, then effort, then reach
    out.sort(key=lambda f: (SEV_RANK[f["severity"]], EFF_RANK[f["effort"]], -(f["pages"] or 0), f["code"]))
    n = Counter()
    for f in out:
        if f["minor"]:
            continue
        n[f["area"]] += 1
        f["ref"] = f"{AREA_PREFIX[f['area']]}-{n[f['area']]:02d}"
    m = 0
    for f in out:
        if f["minor"]:
            m += 1
            f["ref"] = f"NOTE-{m:02d}"
    # The platform how-to is the same for a whole group of checks: give it in full once, then point back to it.
    first_of: dict[str, str] = {}
    plat = PLATFORM_STEPS.get(platform, {})
    order = [a for a, _, _ in AREAS]
    for f in sorted((f for f in out if not f["minor"]), key=lambda f: (order.index(f["area"]), int(f["ref"].split("-")[1]))):
        grp = GROUP_OF.get(f["code"])
        if not grp or grp not in plat or plat[grp] not in f["fix"]:
            continue
        if grp in first_of:
            f["fix"] = [s for s in f["fix"] if s != plat[grp]] + [f"On {PLATFORMS[platform]}: the same steps as {first_of[grp]}."]
        else:
            first_of[grp] = f["ref"]
    return out, ux_measured


# --------------------------------------------------------------------------- scores

def area_score(fs: list[dict]) -> int:
    """The area rule (scc.scoring rule 1): severity weights, spread, and ceilings for critical and high findings."""
    return scoring.area_score(fs)


def _home_has_visible_cta(site_name: str | None) -> bool:
    """From the screenshots: a clear button (booking, contact, quote, call; header included, not covered) on the
    homepage's first screen, on a phone or a desktop. Unknown (no screenshots): True, so nothing is held down."""
    if not site_name:
        return True
    try:
        from . import visual

        data = visual.facts(site_name) or {}
    except Exception:  # noqa: BLE001
        return True
    home = next((pg for pg in data.get("pages") or [] if pg.get("path") in ("/", "")), None)
    if not home:
        return True
    views = [v for v in (home.get("viewports") or {}).values() if not v.get("error")]
    if not views:
        return True
    return any((c.get("button_like") or c.get("in_header")) and not c.get("covered_by")
               for v in views for c in v.get("ctas") or [])


def design_caps(fs: list[dict], home_facts: dict, site_name: str | None = None) -> dict[str, int]:
    """What was measured holds the design score sheet down (scc.scoring rule 2), whatever the reviewer said."""
    codes = {f["code"] for f in fs}
    caps: dict[str, int] = {}
    if codes & {"template_leftovers", "lorem_ipsum"}:
        caps["polish"] = 2
    if not _home_has_visible_cta(site_name) and home_facts.get("ctas") == 0:
        caps["cta"] = 3  # no button anywhere on the homepage's first screen (header included) nor in its content
    if not (home_facts.get("social_proof") or home_facts.get("review_widget")) and (
            "no_contact_details" in codes or not (home_facts.get("address") or home_facts.get("tel_or_mail"))):
        caps["trust"] = 4
    return caps


# --------------------------------------------------------------------------- page by page

STOP = set("""a about above after again against all also am an and any are as at be because been before being below
between both but by can could did do does doing down during each few for from further had has have having he her here
hers him his how i if in into is it its itself just let me more most my no nor not of off on once only or other our
ours out over own same she should so some such than that the their theirs them then there these they this those
through to too under until up very was we were what when where which while who whom why will with would you your
yours us get got one two may might must shall s t re ve ll d m - & | · – —
take see learn find read click here please""".split())


def _terms(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'’-]*[a-z0-9]|[a-z]", (text or "").lower()) if w not in STOP and len(w) > 2]


def keyword_table(main_text: str, title: str, desc: str, headings: list[str], limit: int = 6, max_phrases: int = 4) -> dict:
    """Top terms and 2-3 word phrases of the page text, with uses and whether each appears in the title,
    description and headings."""
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9'’-]*[a-z0-9]|[a-z]", (main_text or "").lower())]
    counts = Counter(w for w in words if w not in STOP and len(w) > 2 and not w.isdigit())
    phrases = Counter()
    for n in (2, 3):
        for i in range(len(words) - n + 1):
            g = words[i:i + n]
            if g[0] in STOP or g[-1] in STOP or any(len(x) < 2 or x.isdigit() for x in g):
                continue
            phrases[" ".join(g)] += 1
    head = " ".join(headings).lower()
    t, dsc = (title or "").lower(), (desc or "").lower()

    def row(term, uses):
        return {"term": term, "uses": uses, "title": term in t, "description": term in dsc, "headings": term in head}

    top_phrases = [(p, c) for p, c in phrases.most_common(30) if c >= 2]
    # drop a 2-word phrase that is only part of a kept 3-word one with the same count
    kept: list[tuple[str, int]] = []
    for p, c in top_phrases:
        if any(p in k and c <= kc for k, kc in kept):
            continue
        kept = [(k, kc) for k, kc in kept if not (k in p and kc <= c)] + [(p, c)]
    return {"terms": [row(w, c) for w, c in counts.most_common(limit)],
            "phrases": [row(p, c) for p, c in kept[:max_phrases]], "words": len(words)}


def _pick_pages(conn, site, crawl, cf: dict, limit: int) -> list[str]:
    home = cf["by_url"].get(crawl["start_url"])
    home_url = (home["final_url"] if home else None) or crawl["start_url"]
    idx = {r["url"]: r for r in cf["indexable"]}
    picked = [home_url] if home_url in idx or home_url in cf["by_url"] else []
    inl = cf["inlinks"]
    # pages a client would call "key": no carts, legal pages, numeric slugs, articles or blog indexes
    ok = [u for u in idx if not PICK_SKIP.search(path_of(u) + "/") and not re.fullmatch(r"/\d+/?", path_of(u))
          and not checks.ARTICLE_PATH.search(path_of(u)) and not BLOGISH.search(path_of(u))
          and inl.get(u, 0) > 0]  # a page no other page links to (only in the sitemap) is not a key page
    rank = lambda u: (-inl.get(u, 0), (idx[u]["depth"] if idx[u]["depth"] is not None else 99), len(u))  # noqa: E731
    ok.sort(key=rank)
    by = lambda rx: [u for u in ok if rx.search(path_of(u))]  # noqa: E731
    gsc = [r[0] for r in conn.execute("""SELECT page, SUM(clicks) c FROM gsc_metrics WHERE site_id = ? AND query = ''
                                         GROUP BY page ORDER BY c DESC LIMIT 20""", (site["id"],))]
    for src, cap in ((by(BOOKING_PAGE), 1), (by(PRICE_PAGE), 2), (by(checks.MONEY_PATH), 2), (gsc, 3),
                     (by(ABOUT_PAGE), 1), (ok, limit)):
        added = 0
        for u in src:
            if len(picked) >= limit or added >= cap:
                break
            if u in idx and u not in picked:
                picked.append(u)
                added += 1
    return picked[:limit]


def _cache_path(site) -> Path:
    return data_dir() / "audit" / site["name"] / "pages.json"


def load_page_cache(site) -> dict:
    try:
        d = json.loads(_cache_path(site).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# words that say nothing about a page on their own (for comparing a title, an H1 and the address)
_PAGE_STOP = {"the", "and", "for", "with", "your", "our", "you", "from", "page", "home", "welcome", "best", "in", "of",
              "to", "a", "an", "on", "at", "by", "is", "are", "us", "usa", "online", "shop", "store", "new"}
# headings that belong to a pop-up, banner or widget rather than to the page
_WIDGET_HEADING = re.compile(r"^\s*(?:promos?|promotions?|sale!*|special offer|newsletter|subscribe|sign up|join us|"
                             r"menu|cart|your cart|search|cookies?|notice|announcement)\W*$", re.I)


def _words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        w = w[:-1] if len(w) > 4 and w.endswith("s") else w
        if len(w) > 2 and w not in _PAGE_STOP:
            out.add(w)
    return out


def _page_data(url: str, r, issue_refs: dict, by_code_pages: dict, proposals: dict, inl: int, gsc: dict | None,
               live: dict | None) -> dict:
    f = _json(r["facts"], {})
    title, desc, h1 = r["title"] or "", r["meta_description"] or "", r["h1"] or ""

    def check(field_issues: list[tuple[str, str]]) -> list[str]:
        return [msg for code, msg in field_issues if url in by_code_pages.get(code, ())]

    t_reasons = []
    if not title:
        t_reasons.append("No title tag.")
    else:
        n = len(title)
        if n > 60:
            t_reasons.append(f"{n} characters: Google cuts it at about 60.")
        elif n < 30:
            t_reasons.append(f"{n} characters: room to say what, where and who.")
        t_reasons += check([("duplicate_title", "Same title as another page."),
                            ("title_suffix_not_brand", "Doesn't end with the business name."),
                            ("title_keyword_stuffing", "Repeats the same word.")])
        main = re.split(r"\s+[|\-\u2013\u2014:]\s+", title)[0]
        if re.search(r"\s\d{1,2}$", main.strip()):
            t_reasons.append(f"Ends in \u201c{main.strip().rsplit(' ', 1)[-1]}\u201d: looks like the default name of a "
                             "copied page.")
        slug = _words(path_of(url).replace("-", " ").replace("_", " ").replace("/", " "))
        if slug and len(slug) <= 4 and not slug & _words(title):
            t_reasons.append(f"Doesn't match the page address ({path_of(url)}): check it is this page's own title.")
    d_reasons = []
    if not desc:
        d_reasons.append("No meta description: Google picks text from the page.")
    else:
        n = len(desc)
        if n > 160:
            d_reasons.append(f"{n} characters: cut off after about 160.")
        elif n < 70:
            d_reasons.append(f"{n} characters: short for a search snippet.")
        d_reasons += check([("duplicate_meta_description", "Same description as another page.")])
    h_reasons = []
    cnt = r["h1_count"] or 0
    if cnt == 0:
        h_reasons.append("No H1.")
    elif cnt > 1:
        h_reasons.append(f"{cnt} H1 headings: keep one, make the rest H2.")
    if h1 and len(h1) > 70:
        h_reasons.append(f"{len(h1)} characters long.")
    h_reasons += check([("duplicate_h1", "Same H1 as another page.")])
    if h1 and _WIDGET_HEADING.match(h1):
        h_reasons.append(f"\u201c{h1}\u201d reads like a pop-up or banner heading, not this page's main heading.")
    elif h1 and title and not _words(h1) & (_words(title) | _words(path_of(url).replace("-", " "))):
        h_reasons.append("Doesn't share a word with the title or the address: it may not say what the page is about.")

    def field(text, reasons, kind):
        prop = proposals.get((url, kind))
        return {"text": text, "length": len(text), "status": NEEDS if reasons else GOOD, "reasons": reasons,
                "suggestion": prop}

    headings = (live or {}).get("headings") or f.get("headings") or None
    kw = (live or {}).get("keywords")
    if not kw:  # from what is stored: the title's words against the description, H1 and address
        kw_rows = []
        for w in list(dict.fromkeys(_terms(title)))[:6]:
            kw_rows.append({"term": w, "uses": None, "title": True, "description": w in desc.lower(),
                            "headings": w in h1.lower(), "url": w in path_of(url).lower().replace("-", " ")})
        kw = {"terms": kw_rows, "phrases": [], "stored_only": True}
    return {
        "url": url, "path": path_of(url),
        "title": field(title, t_reasons, "title"), "description": field(desc, d_reasons, "meta_description"),
        "h1": {**field(h1, h_reasons, "h1"), "count": cnt},
        "words": r["word_count"], "main_words": f.get("main_words"), "inlinks": inl, "depth": r["depth"],
        "schema_types": f.get("schema_types") or [], "schema_missing": f.get("schema_missing") or [],
        "images": {"total": f.get("images") or 0, "missing_alt": f.get("images_missing_alt") or 0,
                   "no_size": f.get("images_no_size") or 0, "camera": f.get("images_camera_names") or 0,
                   "not_lazy": f.get("images_not_lazy") or 0, "live": (live or {}).get("images")},
        "ctas": f.get("ctas"), "social_proof": f.get("social_proof"), "tel_or_mail": f.get("tel_or_mail"),
        "headings": headings, "keywords": kw, "refs": issue_refs.get(url, []), "gsc": gsc,
        "live_at": (live or {}).get("fetched_at"),
    }


# --------------------------------------------------------------------------- the whole report, as data

def build(conn: sqlite3.Connection, site, *, pages_limit: int = 10) -> dict:
    """Everything the report shows, as plain data. Pure: reads the database (and the visual/page caches)."""
    from . import geo, insights, prospect, trends

    crawl = checks.latest_crawl(conn, site["id"])
    if crawl is None:
        raise LookupError(f"No completed crawl for {site['name']} yet. Run: seo crawl {site['name']}")
    owner = owner_text(site)
    platform = detect_platform(conn, site, crawl)
    cf = _crawl_facts(conn, site, crawl)
    ov = cf["overview"]
    total = len(cf["html"])
    speed = _speed_facts(conn, site)
    fs, ux_measured = findings(conn, site, crawl, cf, speed, platform)
    cards = [f for f in fs if not f["minor"]]
    minor = [f for f in fs if f["minor"]]
    site_facts = _json(crawl["site_facts"], {})
    domain = (urlsplit(site["base_url"]).hostname or site["name"]).removeprefix("www.")
    home_row = cf["by_url"].get(crawl["start_url"])
    home_url = (home_row["final_url"] if home_row else None) or crawl["start_url"]
    home_facts = _json(home_row["facts"], {}) if home_row else {}

    # --- areas
    try:  # the screenshot module is optional; without it there is no score sheet
        from . import visual as _visual

        design_sheet = getattr(_visual, "rubric", lambda name: None)(site["name"])
    except Exception:  # noqa: BLE001
        design_sheet = None
    design_cap = design_caps(fs, home_facts, site["name"])
    design_info: dict = {"sheet": design_sheet, "caps": design_cap, "score": None, "used": {}}
    auditor_scores = _json(site["config"], {}).get("auditor_scores") or {}
    areas = []
    for key, label, prefix in AREAS:
        afs = [f for f in fs if f["area"] == key]
        formula = area_score(afs)
        score, basis = formula, "findings"
        if key == "performance":
            if speed["median_perf"] is not None:
                score, basis = speed["median_perf"], "lighthouse"
            else:
                score, basis = None, "not_measured"
        elif key == "accessibility" and speed["median_a11y"] is not None:
            score, basis = round((speed["median_a11y"] + formula) / 2), "blend"
        elif key == "ux" and not ux_measured:
            score, basis = None, "not_measured"
        elif key == "ux":
            sheet_score, used = scoring.rubric_score(design_sheet, design_cap)
            if sheet_score is not None:
                design_info.update(score=sheet_score, used=used)
                if sheet_score < score or (design_sheet or {}).get("by") == "owner":  # the auditor's word is final
                    score, basis = sheet_score, "score_sheet"
        own = auditor_scores.get(key)
        if own and own.get("score") is not None:  # set by the auditor after reviewing the site: final
            score, basis = int(own["score"]), "auditor"
        areas.append({"key": key, "label": label, "prefix": prefix, "score": score, "status": status_of(score),
                      "basis": basis, "formula_score": formula,
                      "refs": [f["ref"] for f in afs if not f["minor"]],
                      "counts": {s: sum(1 for f in afs if not f["minor"] and f["severity"] == s) for s in SEVERITIES},
                      "minor": sum(1 for f in afs if f["minor"])})
    overall = scoring.overall_score(areas, has_critical=any(f["severity"] == "critical" for f in cards))
    counts = {s: sum(1 for f in cards if f["severity"] == s) for s in SEVERITIES}

    # --- KPIs
    mob_home = next((r for r in speed["mobile"] if r["url"] in (home_url, crawl["start_url"])), None)
    thin = next((f for f in fs if f["code"] == "thin_content"), None)
    kpis = []
    if mob_home and mob_home["lcp_ms"] is not None:
        kpis.append({"label": "Homepage LCP (phone)", "value": _secs(mob_home["lcp_ms"]),
                     "status": _metric_status(mob_home["lcp_ms"], 2500, 4000), "note": "Google's good mark: 2.5 s"})
    elif speed["worst_lcp"]:
        kpis.append({"label": "Slowest LCP (phone)", "value": _secs(speed["worst_lcp"]),
                     "status": _metric_status(speed["worst_lcp"], 2500, 4000), "note": "Google's good mark: 2.5 s"})
    else:
        kpis.append({"label": "Mobile LCP", "value": "Not tested", "status": None, "note": "Run a speed test"})
    if speed["median_perf"] is not None:
        kpis.append({"label": "Mobile speed score", "value": str(speed["median_perf"]),
                     "status": status_of(speed["median_perf"]),
                     "note": f"Lighthouse, median of {_plural(len(speed['mobile']), 'page')}"})
    kpis.append({"label": "Indexable pages", "value": f"{ov['indexable']:,}",
                 "status": None, "note": f"of {ov['crawled']:,} addresses crawled"})
    periods = insights.gsc_periods(conn, site["id"], days=28)
    if periods:
        kpis.append({"label": "Clicks from Google (28 days)", "value": f"{periods['current']['clicks']:,}",
                     "status": None, "note": f"{periods['previous']['clicks']:,} in the 28 days before"})
    elif thin and total:
        kpis.append({"label": "Thin pages", "value": f"{thin['pages']:,}", "status": POOR if thin["share"] > 0.5 else NEEDS
                     if thin["share"] > 0.2 else GOOD, "note": f"of {total:,} under 200 words of their own"})
    if "social_proof" in home_facts and len(kpis) < 4:
        kpis.append({"label": "Reviews on the homepage", "value": "Yes" if home_facts["social_proof"] else "None found",
                     "status": GOOD if home_facts["social_proof"] else POOR, "note": "testimonials, ratings or quotes"})
    kpis = kpis[:4]

    # --- foundations (fix or rebuild)
    by_code = {f["code"]: f for f in fs}

    def worst(codes: list[str]) -> str | None:
        sev = [by_code[c]["severity"] for c in codes if c in by_code and not by_code[c]["minor"]]
        if not sev:
            return None
        top = min(sev, key=lambda s: SEV_RANK[s])
        return POOR if top in ("critical", "high") else NEEDS

    vis_ux = [f for f in fs if f["source"] in ("visual", "expert") and f["area"] == "ux"]
    found_build = [f for f in cards if f["foundation"]]
    foundations = []
    design_status = (POOR if any(f["severity"] in ("critical", "high") for f in vis_ux) else NEEDS if vis_ux else GOOD
                     ) if ux_measured else None
    foundations.append({"label": "Design and brand", "status": design_status,
                        "saw": (f"{_plural(len(vis_ux), 'design finding')} from the visual review." if ux_measured
                                else "Not reviewed: no visual capture of the site was made for this audit.")})
    tmpl = [f for f in cards if f["template"]]
    foundations.append({"label": "Theme and build", "status": POOR if len(tmpl) >= 5 else NEEDS if tmpl else GOOD,
                        "saw": (f"{_plural(len(tmpl), 'problem')} repeat on most pages because they sit in the shared "
                                f"template ({', '.join(f['ref'] for f in tmpl[:6])}{'…' if len(tmpl) > 6 else ''})."
                                if tmpl else "No problem repeats across the template.")
                        + (f" Built on {PLATFORMS[platform]}." if platform != "custom" else "")})
    st_codes = ["broken_page", "broken_internal_link", "link_to_redirect", "orphan_page", "deep_page",
                "menu_too_many_items", "platform_address_links", "dead_end_page"]
    st = [by_code[c] for c in st_codes if c in by_code]
    foundations.append({"label": "Structure and navigation", "status": worst(st_codes) or (NEEDS if st else GOOD),
                        "saw": _sentence(f["title"] for f in st[:3]) if st else
                        "No broken pages or dead ends found in the pages crawled."})
    ct_codes = ["thin_content", "near_duplicate_content", "duplicate_content", "no_social_proof", "lorem_ipsum",
                "thin_template_pages_dominate", "unsupported_claims", "spelling_errors"]
    ct = [by_code[c] for c in ct_codes if c in by_code]
    foundations.append({"label": "Content and proof", "status": worst(ct_codes) or (NEEDS if ct else GOOD),
                        "saw": _sentence(f["title"] for f in ct[:3]) if ct else "Pages carry enough text of "
                        "their own, and key pages show proof."})
    mob_codes = ["missing_viewport", "viewport_blocks_zoom", "viewport_fixed_width", "a11y_tap_targets", "cwv_lcp_poor"]
    mob = [by_code[c] for c in mob_codes if c in by_code]
    foundations.append({"label": "Mobile experience", "status": worst(mob_codes) or (NEEDS if mob else GOOD if
                        speed["mobile"] else None),
                        "saw": (_sentence(f["title"] for f in mob[:3]) if mob else
                                "Pages are set up for phones." + ("" if speed["mobile"] else " Not speed-tested on a phone."))})
    seo_a = next(a for a in areas if a["key"] == "seo")
    perf_a = next(a for a in areas if a["key"] == "performance")
    ss = [a["score"] for a in (seo_a, perf_a) if a["score"] is not None]
    foundations.append({"label": "Search and speed", "status": status_of(min(ss)) if ss else None,
                        "saw": f"SEO {seo_a['score']}/100" + (f", mobile performance {perf_a['score']}/100."
                                                              if perf_a["score"] is not None else "; speed not tested.")})
    build_share = {"n": len(found_build), "total": len(cards)}
    rec = owner.get("recommendation") if owner.get("recommendation") in ("fix", "rebuild") else None
    suggested = ("rebuild" if (len(cards) and len(found_build) / len(cards) >= 0.4 and perf_a["score"] is not None
                               and perf_a["score"] < 50) else "fix")

    # --- priorities and matrix
    prio = sorted(cards, key=lambda f: (SEV_RANK[f["severity"]], -(1.0 if f["share"] is None or f["template"]
                                                                   else min(1.0, f["share"] * 2)),
                                        EFF_RANK[f["effort"]], -(f["pages"] or 0)))[:10]
    matrix = {"quick_wins": [], "major": [], "polish": [], "later": []}
    for f in cards:
        hi = f["severity"] in ("critical", "high")
        easy = f["effort"] == "low"
        matrix["quick_wins" if hi and easy else "major" if hi else "polish" if easy else "later"].append(f["ref"])

    # --- crawl table: every check, once, with reach
    crawl_table = []
    for f in sorted(fs, key=lambda f: (SEV_RANK[f["severity"]], -(f["pages"] or 0))):
        if f["source"] != "crawl":
            continue
        kind = "Issue" if f["severity"] in ("critical", "high") else "Warning" if f["severity"] == "medium" else "Opportunity"
        crawl_table.append({"ref": f["ref"], "title": f["check_title"], "type": kind, "urls": f["pages"] or None,
                            "pct": _pct(f["pages"], total) if f["pages"] and total else None, "area": f["area"]})

    # --- page by page
    refs_by_url: dict[str, list[str]] = defaultdict(list)
    pages_by_code: dict[str, set[str]] = defaultdict(set)
    for i in _issues(conn, site, crawl):
        if i["url"]:
            pages_by_code[i["code"]].add(i["url"])
    for f in cards:
        for u in pages_by_code.get(f["code"], ()):
            if f["ref"] not in refs_by_url[u]:
                refs_by_url[u].append(f["ref"])
    proposals = {}
    for p in conn.execute("""SELECT url, kind, after_value FROM proposals WHERE site_id = ? AND status IN
                             ('draft', 'pending', 'approved') AND kind IN ('title', 'meta_description', 'h1')""",
                          (site["id"],)):
        proposals[(p["url"], p["kind"])] = p["after_value"]
    cache = load_page_cache(site).get("pages", {})
    page_cards = []
    for u in _pick_pages(conn, site, crawl, cf, pages_limit):
        r = cf["by_url"].get(u)
        if r is None:
            continue
        g = conn.execute("""SELECT SUM(clicks) c, SUM(impressions) i,
                                   SUM(position * impressions) / NULLIF(SUM(impressions), 0) pos
                            FROM gsc_metrics WHERE site_id = ? AND page = ? AND query = ''""", (site["id"], u)).fetchone()
        gsc = None
        if g and g["i"]:
            qs = [dict(q) for q in conn.execute(
                """SELECT query, SUM(clicks) clicks, SUM(impressions) impressions FROM gsc_metrics
                   WHERE site_id = ? AND page = ? AND query != '' GROUP BY query ORDER BY clicks DESC, impressions DESC
                   LIMIT 5""", (site["id"], u))]
            gsc = {"clicks": g["c"] or 0, "impressions": g["i"] or 0,
                   "position": round(g["pos"], 1) if g["pos"] else None, "queries": qs}
        page_cards.append(_page_data(u, r, refs_by_url, pages_by_code, proposals, cf["inlinks"].get(u, 0), gsc,
                                     cache.get(u)))

    # --- Lighthouse cards
    lighthouse = []
    for r in speed["mobile"] + speed["desktop"]:
        metrics = [{"key": k, "label": lbl, "explain": ex, "value": _metric_value(k, r[k]),
                    "status": _metric_status(r[k], good, poor)} for k, lbl, ex, good, poor, _ in METRICS]
        lcp_s = _secs(r["lcp_ms"])
        summary = (f"On a {'phone' if r['device'] == 'mobile' else 'desktop'} profile the main content of "
                   f"{path_of(r['url'])} appears after {lcp_s}; Google's good mark is 2.5 s."
                   if r["lcp_ms"] is not None else "")
        top = sp_mod.biggest_lcp_phase((r.get("audits") or {}).get("lcp_phases"))
        if summary and top:
            summary += f" Most of that wait ({top['share']}%) is {top['label']}: {_secs(top['ms'])}."
        if r["tbt_ms"] and r["tbt_ms"] > 600:
            summary += f" Scripts then block taps for another {r['tbt_ms'] / 1000:.1f} s."
        lighthouse.append({
            "url": r["url"], "path": path_of(r["url"]), "device": r["device"], "source": r["source"],
            "tested_at": r["tested_at"], "scores": {"Performance": r["performance"], "Accessibility": r["accessibility"],
                                                    "Best practices": r["best_practices"], "SEO": r["seo"]},
            "metrics": metrics, "page_bytes": r["page_bytes"], "ttfb_ms": r["ttfb_ms"],
            "opportunities": [o for o in (r["opportunities"] or [])][:4], "field": r["field"], "summary": summary,
            "screenshot": _find_screenshot(site, r["url"], r["device"]),
        })

    # --- search console, AI, backlinks, technical
    search = None
    if periods:
        kws = insights.keywords(conn, site["id"], days=28)
        try:
            decay = trends.content_decay(conn, site)
        except Exception:  # noqa: BLE001
            decay = {"pages": []}
        search = {"periods": periods, "top_queries": kws[:10], "bands": insights.position_bands(kws),
                  "queries": len(kws), "losing": decay.get("pages", [])[:6],
                  "not_shown": len(decay.get("not_shown") or [])}
    ai = geo.visibility(conn, site)
    ai_bots = site_facts.get("ai_bots") or {}
    ai_fetch = site_facts.get("ai_fetch") or {}
    ai_data = {"totals": ai["totals"], "by_engine": ai["by_engine"],
               "competitors": ai["share_of_voice"][:6],
               "gaps": [p["prompt"] for p in ai["prompts"] if p["gap"]][:5],
               "bots": [{"bot": b, "kind": v.get("kind"), "allowed": v.get("allowed", True),
                         "status": ai_fetch.get(b)} for b, v in ai_bots.items()],
               "llms_txt": (site_facts.get("llms_txt") or {}).get("present")}
    from . import authority

    try:
        bl = authority.summary(conn, site)
        backlinks = bl["totals"] if bl["totals"]["referring_domains"] else None
        top_domains = bl["domains"][:6] if backlinks else []
    except Exception:  # noqa: BLE001
        backlinks, top_domains = None, []
    headers = site_facts.get("home_headers") or {}
    hsts = headers.get("strict-transport-security")
    hsts_off = bool(hsts) and bool(re.search(r"max-age\s*=\s*0\b", hsts))
    security = [
        {"name": "HTTPS", "ok": home_url.startswith("https://"), "note": "the site loads over https"
         if home_url.startswith("https://") else "the site loads over plain http"},
        {"name": "http:// redirects to https://", "ok": all(v.get("redirected") for k, v in
                                                            (site_facts.get("host_variants") or {}).items()) or None,
         "note": "checked for http:// and www. variants"},
        {"name": "Strict-Transport-Security (HSTS)", "ok": bool(hsts) and not hsts_off,
         "note": ("sent with max-age=0, which switches it off" if hsts_off else hsts or "not sent")},
        {"name": "X-Content-Type-Options", "ok": bool(headers.get("x-content-type-options")),
         "note": headers.get("x-content-type-options") or "not sent"},
        {"name": "Clickjacking protection", "ok": "clickjack_protection_missing" not in by_code,
         "note": "X-Frame-Options or CSP frame-ancestors" + (" not sent" if "clickjack_protection_missing" in by_code else "")},
        {"name": "Content-Security-Policy", "ok": "csp_missing" not in by_code,
         "note": "not sent" if "csp_missing" in by_code else "sent"},
    ]
    schema_types = Counter()
    for r in cf["html"]:
        for t in _json(r["facts"], {}).get("schema_types") or []:
            schema_types[t] += 1
    schema_missing = Counter()
    for i in _issues(conn, site, crawl, code="schema_missing_required"):
        d = _json(i["detail"], {})
        if isinstance(d, dict) and d.get("type"):
            schema_missing[(d["type"], ", ".join(d.get("missing") or []))] += 1
    lm = site_facts.get("sitemap_lastmod") or {}
    technical = {
        "security": security,
        "schema": {"types": schema_types.most_common(8), "pages_with": sum(1 for r in cf["html"]
                                                                          if _json(r["facts"], {}).get("schema_types")),
                   "missing": [{"type": t, "fields": m, "pages": n} for (t, m), n in schema_missing.most_common(5)],
                   "invalid": by_code.get("invalid_jsonld", {}).get("pages", 0)},
        "sitemap": {"urls": ov["sitemap_urls"], "files": _json(crawl["sitemaps"], []),
                    "lastmod_distinct": lm.get("distinct"), "lastmod_latest": lm.get("latest"),
                    "robots": crawl["robots_status"], "robots_lists_sitemap": "robots_no_sitemap" not in by_code,
                    "issues": [{"ref": by_code[c]["ref"], "title": by_code[c]["check_title"], "pages": by_code[c]["pages"]}
                               for c in ("sitemap_lists_redirect", "sitemap_lists_error", "noindex_in_sitemap",
                                         "canonical_elsewhere_in_sitemap", "not_in_sitemap", "sitemap_lastmod_fake")
                               if c in by_code]},
        "canonical": {"self": sum(1 for r in cf["html"] if r["canonical"] == r["url"]),
                      "missing": sum(1 for r in cf["html"] if not r["canonical"]),
                      "elsewhere": sum(1 for r in cf["html"] if r["canonical"] and r["canonical"] != r["url"])},
    }

    # --- working well (only what was checked and passed)
    working = {k: [] for k in AREA_LABEL}
    W = working

    def ok(area, cond, text):
        if cond:
            W[area].append(text)

    h = home_facts
    ok("seo", "missing_title" not in by_code and total, f"Every one of the {total:,} pages crawled has a title tag.")
    ok("seo", home_url.startswith("https://") and "http_not_redirected" not in by_code,
       "The whole site runs on https, and the http:// and www. addresses forward to it.")
    ok("seo", ov["sitemap_urls"], f"An XML sitemap lists {ov['sitemap_urls']:,} addresses.")
    ok("seo", h.get("schema_types"), f"The homepage carries structured data: {', '.join(h.get('schema_types') or [])}.")
    ok("seo", not any(not v.get("allowed", True) for v in ai_bots.values()) and ai_bots,
       "robots.txt lets Google and the AI search crawlers (ChatGPT, Claude, Perplexity) read the site.")
    ok("seo", "noindex_in_sitemap" not in by_code and "sitemap_lists_error" not in by_code and ov["sitemap_urls"],
       "The sitemap lists no broken or noindex pages among those checked.")
    ok("seo", h.get("lang"), f"Language declared ({h.get('lang')}).")
    mob_ok = [r for r in speed["mobile"] if r["ttfb_ms"] is not None and r["ttfb_ms"] < 600]
    ok("performance", mob_ok, f"The server answers fast (first byte in {round(min(r['ttfb_ms'] for r in mob_ok)) if mob_ok else 0} ms).")
    ok("performance", (headers.get("content-encoding") or "") in ("gzip", "br", "zstd"),
       f"Pages are compressed ({headers.get('content-encoding')}).")
    cls_ok = [r for r in speed["mobile"] if r["cls"] is not None and r["cls"] <= 0.1]
    ok("performance", cls_ok, f"Layout stays stable on {', '.join(path_of(r['url']) for r in cls_ok[:2])} "
                              f"(CLS {min(r['cls'] for r in cls_ok) if cls_ok else 0:.2f}).")
    ok("accessibility", speed["median_a11y"] is not None and speed["median_a11y"] >= 90,
       f"Lighthouse accessibility score {speed['median_a11y']}/100 on the pages tested.")
    ok("accessibility", "images_missing_alt" not in by_code and total, "Every image found has an alt attribute.")
    ok("accessibility", "viewport_blocks_zoom" not in by_code, "Visitors can zoom on phones.")
    ok("accessibility", "missing_lang" not in by_code, "Every page declares its language for screen readers.")
    ok("conversion", h.get("tel_or_mail"), "The homepage has a tappable phone number or email link.")
    ok("conversion", h.get("tracking"), f"Visits are measured ({', '.join(h.get('tracking') or [])}).")
    ok("conversion", "no_about_page" not in by_code and "no_contact_page" not in by_code,
       "About and Contact pages exist.")
    ok("conversion", (h.get("ctas") or 0) >= 1, f"The homepage has {_plural(h.get('ctas') or 0, 'call to action')} in "
                                                "the page itself.")
    ok("ux", "missing_viewport" not in by_code, "Every page is set up for phone screens (viewport tag).")
    ok("ux", "lorem_ipsum" not in by_code, "No placeholder text found.")
    ok("ux", h.get("favicon"), "A favicon is set, so the site shows its icon in tabs and Google results.")
    ok("ux", "outdated_copyright" not in by_code and h.get("copyright_year"), "The footer year is current.")

    # --- area KPIs and verdicts
    area_kpis = _area_kpis(fs, by_code, speed, total, home_facts, periods, ov)
    for a in areas:
        a["kpis"] = area_kpis.get(a["key"], [])
        a["working"] = working[a["key"]][:6]
        a["verdict"] = _verdict(a, [f for f in cards if f["area"] == a["key"]], speed, ux_measured)

    # --- narrative
    gen = _narrative(domain, ov, areas, overall, counts, prio, speed, working, cards, periods)
    headline = owner.get("headline") or gen["headline"]
    summary = owner.get("summary") if isinstance(owner.get("summary"), list) and owner.get("summary") else gen["summary"]
    agency = agency_profile()
    # the name the site uses for itself, not a structured-data name left over from another business
    client = (owner.get("client_name") or owner.get("client")
              or checks.brand_name(home_facts, crawl["start_url"], home_row["title"] if home_row else None) or domain)
    tool = {"pending": conn.execute("SELECT COUNT(*) FROM proposals WHERE site_id = ? AND status = 'pending'",
                                    (site["id"],)).fetchone()[0],
            "fixable": [f["ref"] for f in cards if f["fixable"]], "adapter": site_config(site).get("adapter")}
    roadmap = _roadmap(cards, matrix)
    from . import checks as _checks

    growth = _growth(fs, by_code, home_facts, search, ai_data, backlinks, cf, total, periods,
                     reader_site=bool(_checks._not_for_this_business(conn, site["id"])))
    gathered = datetime.now(timezone.utc)
    ref = f"AUD-{gathered.strftime('%y%m')}-{re.sub(r'[^A-Z]', '', domain.upper())[:4] or 'SITE'}"
    not_measured = []
    if not speed["mobile"]:
        not_measured.append(("Page speed", f"No Lighthouse test stored. Run: seo speed {site['name']}"))
    if not ux_measured:
        not_measured.append(("Visual design and layout", "No visual capture of the site was made, so UI and UX is "
                             "not scored. The UX findings below come from the page code only."))
    if not periods:
        not_measured.append(("Search Console", "Not connected: no real clicks, searches or pages losing traffic. "
                             "Connect it in Setup to add them."))
    if not ai["totals"]["answers"]:
        not_measured.append(("AI assistant answers", "No AI answers recorded yet; we only checked that AI crawlers "
                             "can read the site."))
    if not backlinks:
        not_measured.append(("Backlinks", "No link data imported (Search Console links export or Ahrefs CSV)."))
    if not cache:
        not_measured.append(("Heading outline and page text", "Page-by-page notes use the stored crawl facts (title, "
                             "description, first H1). Make the report with live page reading to add each page's "
                             "heading outline, keyword consistency and image sizes."))
    return {
        "site": {"name": site["name"], "url": site["base_url"], "domain": domain, "home": home_url},
        "platform": platform, "platform_label": PLATFORMS.get(platform, platform),
        "client": client, "agency": agency, "ref": ref,
        "generated": gathered.strftime("%Y-%m-%d"), "generated_label": f"{gathered.day} {gathered.strftime('%B %Y')}",
        "crawl": {"id": crawl["id"], "finished_at": crawl["finished_at"], **{k: ov[k] for k in
                                                                              ("crawled", "truncated", "max_pages", "sitemap_urls")}},
        "overview": ov, "areas": areas, "overall": overall, "overall_status": status_of(overall), "axe": _axe_info(site),
        "counts": counts, "minor_count": len(minor), "findings": cards, "minor": minor, "kpis": kpis,
        "headline": headline, "summary": summary, "narrative_source": "owner" if owner.get("headline") or
        owner.get("summary") else "generated",
        "foundations": foundations, "build_share": build_share,
        "rebuild_refs": [f["ref"] for f in found_build], "recommendation": rec, "suggested": suggested,
        "priorities": prio, "matrix": matrix, "crawl_table": crawl_table, "pages": page_cards,
        "lighthouse": lighthouse, "speed": {k: speed[k] for k in ("median_perf", "median_a11y", "worst_lcp", "worst_tbt",
                                                                  "min_perf", "max_perf")},
        "search": search, "ai": ai_data, "backlinks": backlinks, "top_domains": top_domains, "technical": technical,
        "growth": growth, "roadmap": roadmap, "tool": tool,
        "conclusion": owner.get("conclusion") or gen["conclusion"], "not_measured": not_measured,
        "ux_measured": ux_measured, "live_pages": bool(cache), "design": design_info, "auditor_scores": auditor_scores,
        "live_pages_at": load_page_cache(site).get("fetched_at") if cache else None,
    }


def _sentence(titles) -> str:
    """Finding titles joined into one sentence: "A; b; c." """
    t = [x for x in titles if x]
    return "; ".join([t[0]] + [x[0].lower() + x[1:] if x[:2] != x[:2].upper() else x for x in t[1:]]) + "." if t else ""


def _find_screenshot(site, url: str, device: str) -> str | None:
    """A screenshot of this page on this device from the visual review, if one was captured."""
    folder = data_dir() / "visual" / site["name"]
    try:
        from . import visual  # type: ignore[attr-defined]

        fn = getattr(visual, "screenshot_for", None)
        if fn:
            p = fn(site, url, device)
            if p and Path(p).exists():
                return str(p)
        data = visual.facts(site["name"]) if hasattr(visual, "facts") else None
        for pg in (data or {}).get("pages") or []:
            if pg.get("url") in (url, url.rstrip("/"), url + "/") and hasattr(visual, "_shot"):
                p = visual._shot(site["name"], pg, device)
                if p and Path(p).exists():
                    return str(p)
        if data:
            return None
    except Exception:  # noqa: BLE001
        pass
    if not folder.exists():
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", path_of(url).strip("/").lower()).strip("-") or "home"
    cands = [p for p in folder.rglob("*") if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
    for p in cands:
        name = p.stem.lower()
        if device in name and (slug in name or (slug == "home" and ("home" in name or "index" in name))):
            return str(p)
    return None


def _area_kpis(fs, by_code, speed, total, h, periods, ov) -> dict:
    def n(code):
        f = by_code.get(code)
        return f["pages"] if f else 0

    k = {}
    k["seo"] = [
        {"label": "Indexable pages", "value": f"{ov['indexable']:,}", "status": None,
         "note": f"of {ov['crawled']:,} addresses crawled"},
        {"label": "Unique titles", "value": f"{_pct(total - n('duplicate_title') - n('missing_title'), total)}%",
         "status": status_of(_pct(total - n('duplicate_title') - n('missing_title'), total)),
         "note": f"{n('duplicate_title'):,} pages share a title"},
        {"label": "Pages with one H1", "value": f"{_pct(total - n('multiple_h1') - n('missing_h1'), total)}%",
         "status": status_of(_pct(total - n('multiple_h1') - n('missing_h1'), total)),
         "note": f"{n('multiple_h1'):,} have several"},
        ({"label": "Clicks from Google", "value": f"{periods['current']['clicks']:,}", "status": None,
          "note": "last 28 days"} if periods else
         {"label": "Unique descriptions", "value": f"{_pct(total - n('duplicate_meta_description') - n('missing_meta_description'), total)}%",
          "status": status_of(_pct(total - n('duplicate_meta_description') - n('missing_meta_description'), total)),
          "note": f"{n('duplicate_meta_description'):,} reuse one"}),
    ]
    mob = speed["mobile"]
    if mob:
        heaviest = max((r for r in mob if r["page_bytes"]), key=lambda r: r["page_bytes"], default=None)
        k["performance"] = [
            {"label": "Mobile score (median)", "value": str(speed["median_perf"]), "status": status_of(speed["median_perf"]),
             "note": f"{_plural(len(mob), 'page')} tested"},
            {"label": "Slowest LCP", "value": _secs(speed["worst_lcp"]), "status": _metric_status(speed["worst_lcp"], 2500, 4000),
             "note": "good: under 2.5 s"},
            {"label": "Worst blocking time", "value": _metric_value("tbt_ms", speed["worst_tbt"]),
             "status": _metric_status(speed["worst_tbt"], 200, 600), "note": "good: under 200 ms"},
            {"label": "Heaviest page", "value": f"{heaviest['page_bytes'] / 1e6:.1f} MB" if heaviest else "–",
             "status": (GOOD if heaviest['page_bytes'] < 1.6e6 else NEEDS if heaviest['page_bytes'] < 3e6 else POOR)
             if heaviest else None, "note": path_of(heaviest["url"]) if heaviest else ""},
        ]
    k["accessibility"] = [
        {"label": "Lighthouse accessibility", "value": str(speed["median_a11y"]) if speed["median_a11y"] is not None else "–",
         "status": status_of(speed["median_a11y"]), "note": "median of pages tested" if speed["median_a11y"] is not None
         else "not tested"},
        {"label": "Pages with textless links", "value": f"{n('empty_links'):,}", "status": None, "note": f"of {total:,}"},
        {"label": "Pages skipping heading levels", "value": f"{n('heading_level_skipped'):,}", "status": None,
         "note": f"of {total:,}"},
        {"label": "Pages with images lacking alt", "value": f"{n('images_missing_alt'):,}", "status": GOOD
         if not n('images_missing_alt') else None, "note": f"of {total:,}"},
    ]
    k["conversion"] = [
        {"label": "Calls to action on homepage", "value": str(h.get("ctas") if h.get("ctas") is not None else "–"),
         "status": (GOOD if (h.get("ctas") or 0) >= 2 else NEEDS) if h.get("ctas") is not None else None,
         "note": "buttons or links to act, in the page body"},
        {"label": "Reviews on homepage", "value": "Yes" if h.get("social_proof") else "None found",
         "status": GOOD if h.get("social_proof") else POOR, "note": "testimonials or ratings"},
        {"label": "Phone or email link", "value": "Yes" if h.get("tel_or_mail") else "No",
         "status": GOOD if h.get("tel_or_mail") else POOR, "note": "on the homepage"},
        {"label": "Analytics", "value": ", ".join(h.get("tracking") or []) or "None found", "status": None,
         "note": "found in the homepage code"},
    ]
    vis = [f for f in fs if f["source"] in ("visual", "expert") and f["area"] == "ux"]
    k["ux"] = [
        {"label": "Visual review", "value": "Done" if vis else "Not done", "status": None,
         "note": f"{_plural(len(vis), 'finding')}" if vis else "no capture"},
        {"label": "Mobile layout tag", "value": f"{_pct(total - n('missing_viewport'), total)}%", "status":
         status_of(_pct(total - n('missing_viewport'), total)), "note": "pages with a viewport"},
        {"label": "Pages with placeholder text", "value": f"{n('lorem_ipsum'):,}",
         "status": GOOD if not n("lorem_ipsum") else POOR, "note": "lorem ipsum"},
    ]
    if by_code.get("menu_too_many_items"):
        k["ux"].append({"label": "Menu", "value": "Crowded", "status": NEEDS,
                        "note": by_code["menu_too_many_items"]["title"]})
    return k


def _verdict(a: dict, fs: list[dict], speed: dict, ux_measured: bool) -> str:
    if a["basis"] == "not_measured":
        return ("Not scored: no Lighthouse test is stored for this site." if a["key"] == "performance" else
                "Not scored: the site was not captured visually for this audit, so layout, design and readability "
                "were not reviewed. The findings below come from the page code.")
    worst = fs[:2]
    lead = {GOOD: "In good shape.", NEEDS: "Needs work.", POOR: "Poor."}[a["status"]]
    if a["key"] == "performance" and speed["worst_lcp"]:
        lead += (f" On a phone the slowest page tested shows its main content after {_secs(speed['worst_lcp'])} "
                 f"(good is under 2.5 s), and the median Lighthouse score is {speed['median_perf']}/100.")
    if worst:
        lead += " The biggest problems: " + "; ".join(f["title"][0].lower() + f["title"][1:] for f in worst) + "."
    elif not fs:
        lead += " We found nothing in this area that needs fixing."
    tmpl = [f for f in fs if f["template"]]
    if tmpl:
        lead += f" {_plural(len(tmpl), 'finding')} here come from the shared template, so one fix covers every page."
    return lead


def _narrative(domain, ov, areas, overall, counts, prio, speed, working, cards, periods) -> dict:
    scored = [a for a in areas if a["score"] is not None]
    weakest = min(scored, key=lambda a: a["score"]) if scored else None
    strongest = max(scored, key=lambda a: a["score"]) if scored else None
    tmpl = [f for f in cards if f["template"]]
    if counts["critical"]:
        headline = f"{_plural(counts['critical'], 'critical problem')} to fix first, then a clear path to a faster, " \
                   f"tidier site."
    elif weakest and weakest["key"] == "performance" and weakest["score"] < 50:
        headline = "The content is there; a slow mobile experience and template-wide issues hold the site back." if tmpl \
            else "The content is there; a slow mobile experience holds the site back."
    elif weakest and weakest["score"] is not None and weakest["score"] < 50:
        headline = f"Solid in places, but {weakest['label']} needs real work."
    elif overall is not None and overall >= 90:
        headline = "A healthy site: a few refinements, nothing urgent."
    else:
        headline = "A sound base with a focused list of fixes."
    crawl_txt = (f"We crawled {ov['crawled']:,} addresses on {domain}"
                 + (f" (the crawl limit; the sitemap lists {ov['sitemap_urls']:,})" if ov["truncated"] else "")
                 + f", of which {ov['indexable']:,} are indexable pages")
    tests = len(speed["mobile"])
    p1 = (crawl_txt + (f", and ran {_plural(tests, 'Lighthouse test')} on a phone profile" if tests else "") + ". "
          + (f"The overall score is {overall}/100 ({status_of(overall).lower()}), the average of the "
             f"{_plural(len(scored), 'area')} we could score." if overall is not None else "")
          + (f" {strongest['label']} is the strongest area ({strongest['score']}); {weakest['label']} the weakest "
             f"({weakest['score']})." if weakest and strongest and weakest is not strongest else ""))
    top = prio[:3]
    p2 = ""
    if top:
        p2 = ("The most important problems: " + "; ".join(f"{f['title'][0].lower() + f['title'][1:]} ({f['ref']})"
                                                            for f in top) + ".")
        if tmpl:
            p2 += (f" {_plural(len(tmpl), 'finding')} sit in the shared template, so fixing the template once fixes "
                   "them on every page.")
    good = [t for a in areas for t in working[a["key"]][:1]]
    quick = [f for f in cards if f["severity"] in ("critical", "high", "medium") and f["effort"] == "low"]
    p3 = (("What already works: " + " ".join(good[:3]) + " ") if good else "")
    if quick:
        p3 += (f"{_plural(len(quick), 'fix', 'fixes')} are quick (settings or text edits) and can be done in the first "
               f"two weeks: {', '.join(f['ref'] for f in quick[:6])}.")
    if not periods:
        p3 += " Search Console was not connected, so this audit contains no traffic figures."
    concl = (f"{domain} scores {overall}/100 overall. " if overall is not None else "") + (
        f"Start with {', '.join(f['ref'] for f in prio[:3])}: they matter most. " if prio else "") + (
        "Quick wins first (weeks 1–2), then the template and speed work (weeks 3–6), then the growth items. "
        "Re-run this audit after each phase: every number in it is measured again, so progress shows as facts.")
    return {"headline": headline, "summary": [p for p in (p1, p2, p3) if p], "conclusion": concl}


def _roadmap(cards: list[dict], matrix: dict) -> list[dict]:
    by_ref = {f["ref"]: f for f in cards}
    w1 = [r for r in matrix["quick_wins"]] + [f["ref"] for f in cards if f["severity"] == "critical"
                                             and f["ref"] not in matrix["quick_wins"]]
    w1 += [r for r in matrix["polish"] if by_ref[r]["severity"] == "medium"][:6]
    w2 = [r for r in matrix["major"] if r not in w1] + [r for r in matrix["later"] if by_ref[r]["severity"] == "medium"]
    w3 = [r for r in matrix["polish"] + matrix["later"] if r not in w1 and r not in w2]

    def items(refs):
        return [{"ref": r, "title": by_ref[r]["title"], "area": by_ref[r]["area"]} for r in refs]

    return [{"label": "Weeks 1–2", "title": "Quick wins", "text": "Settings and text edits with the biggest effect.",
             "items": items(w1)},
            {"label": "Weeks 3–6", "title": "Core fixes", "text": "Template, speed and content work.", "items": items(w2)},
            {"label": "Weeks 7–12", "title": "Polish and growth", "text": "Smaller items, then the growth "
             "recommendations.", "items": items(w3)}]


def _growth(fs, by_code, h, search, ai, backlinks, cf, total, periods, reader_site: bool = False) -> list[dict]:
    out = []
    if search and search["bands"].get("11-20"):
        out.append({"title": "Push page-two searches onto page one",
                    "text": f"{_plural(search['bands']['11-20'], 'search')} already show the site in positions 11–20. "
                            "Improving the pages that rank for them (title, a better answer, internal links) is the "
                            "closest gain in traffic."})
    if not h.get("social_proof") and not reader_site:
        out.append({"title": "Show reviews where people decide",
                    "text": "We found no testimonials or ratings on the homepage. Put three short, real customer quotes "
                            "(or your Google rating) next to the main button, and ask each happy customer for a "
                            "Google review."})
    if not ai["totals"]["prompts"]:
        out.append({"title": "Start tracking AI assistant answers",
                    "text": "AI assistants can read the site, but nobody has checked whether they recommend it. Track "
                            "ten questions your buyers or readers ask (for example 'best <what you offer> for <who>') monthly in SEO Command "
                            "Center, and see who gets cited instead."})
    elif ai["gaps"]:
        out.append({"title": "Answer the questions where competitors are cited",
                    "text": f"AI assistants cite others for {_plural(len(ai['gaps']), 'tracked question')}, e.g. "
                            f"“{ai['gaps'][0]}”. A clear page answering each one is the way in."})
    thin = by_code.get("thin_content")
    if thin and thin["share"] and thin["share"] > 0.3:
        out.append({"title": "Fewer, richer pages",
                    "text": f"{thin['pages']:,} of {total:,} crawled pages have under 200 words of their own. Merging "
                            "near-identical ones and adding real detail (specifics, prices, process, photos with "
                            "captions) to the rest gives Google fewer, stronger pages to rank."})
    blog = [r for r in cf["html"] if checks.ARTICLE_PATH.search(path_of(r["url"]))]
    if blog:
        out.append({"title": "Make the articles work harder",
                    "text": f"The site has {_plural(len(blog), 'article')} among the pages crawled. Add an author box "
                            "with real experience, a short answer at the top, and a link to the page where readers take "
                            "the next step (a service, product or sign-up) in each one."})
    if not backlinks:
        out.append({"title": "Measure and grow links from other sites",
                    "text": "No backlink data was available. Import the Search Console links report to see who links "
                            "to the site, then ask suppliers, partners and local directories for a listing."})
    if not periods:
        out.append({"title": "Connect Search Console",
                    "text": "With Google's own data the next audit can show real clicks, the searches that bring "
                            "visitors and the pages losing traffic, instead of only what the crawl sees."})
    return out[:6]


# --------------------------------------------------------------------------- live page reading (optional)

def read_pages(conn: sqlite3.Connection, site, *, pages_limit: int = 10, delay: float = 1.0, transport=None,
               max_images: int = 25) -> dict:
    """Read the report's key pages once more, politely, to add what the crawl doesn't store: the heading outline,
    the page's own text (for keyword consistency) and image file sizes. Only the owner's own site is read; the
    result is cached next to the database and used by build()."""
    import time

    import httpx
    from bs4 import BeautifulSoup

    from .config import USER_AGENT
    from .crawler import normalize_url

    crawl = checks.latest_crawl(conn, site["id"])
    if crawl is None:
        raise LookupError("No completed crawl yet.")
    cf = _crawl_facts(conn, site, crawl)
    urls = _pick_pages(conn, site, crawl, cf, pages_limit)
    out: dict = {}
    with httpx.Client(follow_redirects=True, timeout=20, headers={"User-Agent": USER_AGENT},
                      transport=transport) as client:
        for n, url in enumerate(urls):
            if n:
                time.sleep(delay)
            try:
                resp = client.get(url)
            except httpx.HTTPError as exc:
                out[url] = {"error": type(exc).__name__, "fetched_at": datetime.now(timezone.utc).isoformat()}
                continue
            if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
                out[url] = {"error": f"HTTP {resp.status_code}", "fetched_at": datetime.now(timezone.utc).isoformat()}
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            md = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
            desc = (md.get("content") or "").strip() if md else ""
            headings = [{"level": int(t.name[1]), "text": re.sub(r"\s+", " ", t.get_text(" ", strip=True))[:160]}
                        for t in soup.find_all(["h1", "h2", "h3", "h4"])][:120]
            imgs = []
            for img in soup.find_all("img")[:200]:
                src = img.get("src") or img.get("data-src") or img.get("data-image") or ""
                if not src or src.startswith("data:"):
                    continue
                imgs.append({"src": normalize_url(src, str(resp.url)) or src, "alt": img.get("alt")})
            for t in soup(["script", "style", "noscript", "nav", "header", "footer", "form", "svg", "button"]):
                t.decompose()
            for a in soup.find_all("a"):  # "Learn more", "Read more", short link lists: not the page's own words
                if len(a.get_text(" ", strip=True).split()) <= 4:
                    a.decompose()
            body = soup.find("main") or soup.find("article") or soup.body or soup
            text = re.sub(r"\s+", " ", body.get_text(" ", strip=True))
            sizes = []
            seen = set()
            for im in imgs:
                if len(sizes) >= max_images or im["src"] in seen or not im["src"].startswith("http"):
                    continue
                seen.add(im["src"])
                try:
                    h = client.head(im["src"], timeout=10)
                    size = int(h.headers.get("content-length") or 0)
                except (httpx.HTTPError, ValueError):
                    size = 0
                if size:
                    sizes.append({"src": im["src"], "kb": round(size / 1024)})

            def filename_alt(alt: str | None, src: str) -> bool:
                if not alt:
                    return False
                stem = Path(urlsplit(src).path).stem.lower()
                a = alt.strip().lower()
                return bool(re.match(r"^(img|dsc|dscn|image|photo|pxl|screenshot)[-_ ]?\d", a)
                            or re.search(r"\.(jpe?g|png|webp|gif|avif)$", a) or (stem and a == stem))

            images = {"total": len(imgs), "missing_alt": sum(1 for i in imgs if i["alt"] is None),
                      "decorative": sum(1 for i in imgs if i["alt"] == ""),
                      "filename_alt": [i["alt"] for i in imgs if filename_alt(i["alt"], i["src"])][:6],
                      "checked": len(sizes), "over_100kb": sorted([s for s in sizes if s["kb"] > 100],
                                                                  key=lambda s: -s["kb"])[:8]}
            out[url] = {"fetched_at": datetime.now(timezone.utc).isoformat(), "headings": headings, "images": images,
                        "keywords": keyword_table(text, title, desc, [h_["text"] for h_ in headings]),
                        "title": title, "description": desc}
    data = {"fetched_at": datetime.now(timezone.utc).isoformat(), "pages": out}
    p = _cache_path(site)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return data



# --------------------------------------------------------------------------- HTML

STATUS_CLASS = {GOOD: "good", NEEDS: "needs", POOR: "poor", None: "na"}
SEV_LABEL = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}


def _ring(score, size: int = 92, stroke: int = 9, *, dark: bool = False, label: str | None = None) -> str:
    st = STATUS_CLASS[status_of(score)]
    r = (size - stroke) / 2
    circ = 2 * math.pi * r
    frac = 0 if score is None else max(0, min(100, score)) / 100
    num = "–" if score is None else str(score)
    fs = round(size * (0.3 if score is not None else 0.26))
    return (f'<svg class="ring ring-{st}{" ring-dark" if dark else ""}" width="{size}" height="{size}" '
            f'viewBox="0 0 {size} {size}" role="img" aria-label="{e(label or "Score")}: {num} of 100">'
            f'<circle class="ring-bg" cx="{size / 2}" cy="{size / 2}" r="{r:.1f}" stroke-width="{stroke}" fill="none"/>'
            f'<circle class="ring-fg" cx="{size / 2}" cy="{size / 2}" r="{r:.1f}" stroke-width="{stroke}" fill="none" '
            f'stroke-linecap="round" stroke-dasharray="{circ * frac:.1f} {circ:.1f}" '
            f'transform="rotate(-90 {size / 2} {size / 2})"/>'
            f'<text x="50%" y="50%" dy=".35em" text-anchor="middle" font-size="{fs}">{num}</text></svg>')


def _status(st: str | None, text: str | None = None) -> str:
    if st is None and text is None:
        return ""
    return f'<span class="st st-{STATUS_CLASS[st]}">{e(text or st or "Not measured")}</span>'


def _sev(sev: str) -> str:
    return f'<span class="sev sev-{sev}"><i></i>{SEV_LABEL[sev]}</span>'


def _eff(eff: str) -> str:
    return f'<span class="eff">Effort: {eff.capitalize()}</span>'


def _chips(items, cls: str = "chip") -> str:
    return "".join(f'<span class="{cls}">{e(x)}</span>' for x in items)


def _kpi(k: dict) -> str:
    small = " kpi-value-sm" if len(str(k["value"])) > 12 else ""
    return (f'<div class="kpi"><div class="kpi-label">{e(k["label"])}</div><div class="kpi-value{small}">{e(k["value"])}</div>'
            f'<div class="kpi-foot">{_status(k["status"]) if k.get("status") else ""}<span>{e(k.get("note") or "")}</span>'
            f'</div></div>')


def _bar(score) -> str:
    st = STATUS_CLASS[status_of(score)]
    w = 0 if score is None else max(2, min(100, score))
    return f'<div class="bar"><div class="bar-fill bar-{st}" style="width:{w}%"></div></div>'


def _head(num: int, kicker: str, title: str, sub: str = "", right: str = "") -> str:
    return (f'<header class="sec-head"><div><div class="kicker"><b>{num:02d}</b>{e(kicker)}</div>'
            f'<h1>{e(title)}</h1>{f"<p class=lede>{sub}</p>" if sub else ""}</div>{right}</header>')


def _img(d: dict, path: str | None) -> str | None:
    if not path:
        return None
    uri = (d.get("embedded") or {}).get(path)
    if uri:
        return uri
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError:
        return None
    if len(raw) > 900_000:  # too big to embed unshrunk: leave it out rather than bloat the PDF
        return None
    mime = {".png": "image/png", ".webp": "image/webp"}.get(p.suffix.lower(), "image/jpeg")
    return f"data:{mime};base64,{base64.b64encode(raw).decode()}"


def _finding(f: dict, d: dict) -> str:
    tags = [_sev(f["severity"]), _eff(f["effort"])]
    if f["foundation"]:
        tags.append('<span class="tag tag-found">Foundation</span>')
    if f["template"]:
        tags.append('<span class="tag">Site-wide · template</span>')
    if f["source"] in ("visual", "expert"):
        tags.append(f'<span class="tag">{"Visual review" if f["source"] == "visual" else "Design review"}</span>')
    if f.get("fixable"):
        tags.append('<span class="tag tag-tool">Fix can be proposed in the tool</span>')
    steps = "".join(f"<li>{e(s)}</li>" for s in f["fix"])
    where = ""
    if f["where"]:
        more = f'<span class="more">+{f["where_more"]:,} more</span>' if f["where_more"] else ""
        where = f'<div class="where"><b>Where</b>{_chips(f["where"], "path")}{more}</div>'
    shot = ""
    uri = _img(d, f.get("screenshot"))
    if uri:
        shot = (f'<figure class="shot"><img src="{uri}" alt="Screenshot: {e(f["title"])}">'
                f'<figcaption>{e(f.get("caption") or "Screenshot from the visual review")}</figcaption></figure>')
    changed = f.get("rule") and f.get("base_severity") in SEV_RANK and f["base_severity"] != f["severity"]
    way = "raised" if changed and SEV_RANK.get(f["severity"], 9) < SEV_RANK[f["base_severity"]] else "lowered"
    rule = f'<p class="rule">Severity {way} from {e(f["base_severity"])}: {e(f["rule"])}.</p>' if changed else ""
    head = (f'<header><span class="ref">{e(f["ref"])}</span><h3>{e(f["title"])}</h3></header>'
            f'<div class="tags">{"".join(tags)}</div>')
    if shot:
        return (f'<article class="finding has-shot sevb-{f["severity"]}">{head}<div class="fshot"><div>'
                f'<h4>What we found</h4><p>{e(f["found"])}</p><h4>Why it matters</h4><p>{e(f["why"])}</p>'
                f'<div class="todo"><h4>What to do</h4><ol>{steps}</ol></div></div>{shot}</div>{where}{rule}</article>')
    return (f'<article class="finding sevb-{f["severity"]}">{head}'
            f'<div class="fcols"><div><h4>What we found</h4><p>{e(f["found"])}</p></div>'
            f'<div><h4>Why it matters</h4><p>{e(f["why"])}</p></div></div>'
            f'<div class="todo"><h4>What to do</h4><ol>{steps}</ol></div>{where}{rule}</article>')


def _cover(d: dict) -> str:
    a = d["agency"]
    brand = ""
    logo = _img(d, a.get("logo")) if a.get("logo") else None
    if logo:
        brand = f'<img class="logo" src="{logo}" alt="{e(a.get("name") or "Logo")}">'
    elif a.get("name"):
        brand = f'<div class="wordmark">{e(a["name"])}</div>'
    else:
        brand = "<div></div>"
    chips = "".join(f'<span>{e(lbl.upper())}</span>' for _, lbl, _ in AREAS)
    meta = [("Date", d["generated_label"]), ("Reference", d["ref"]),
            ("Pages reviewed", f'{d["overview"]["crawled"]:,}'), ("Platform", d["platform_label"].replace("a custom build", "Custom"))]
    meta_html = "".join(f'<div><span>{e(k)}</span><b>{e(v)}</b></div>' for k, v in meta)
    ov = d["overall"]
    return (f'<section class="cover"><div class="cover-top">{brand}<div class="prepared"><span>Prepared for</span>'
            f'<b>{e(d["client"])}</b></div></div>'
            f'<div class="cover-main"><div class="cover-kicker">Independent review · measured data</div>'
            f'<h1>Website<br>audit</h1><div class="cover-domain">{e(d["site"]["domain"])}</div>'
            f'<div class="cover-chips">{chips}</div></div>'
            f'<div class="cover-score">{_ring(ov, 132, 11, dark=True, label="Overall score")}'
            f'<div><span>Overall score</span><b>{e(d["overall_status"] or "Not scored")}</b>'
            f'<small>Average of the areas we could measure</small></div></div>'
            f'<div class="cover-meta">{meta_html}</div></section>')


# --------------------------------------------------------------------------- since the last audit

HISTORY_KEEP = 6


def snapshot(d: dict) -> dict:
    """What an audit found, kept in the site config so the next audit can say what changed."""
    from .config import utcnow

    found = {}
    for f in d["findings"] + d["minor"]:
        if f.get("code") and f["code"] not in found:
            found[f["code"]] = {"pages": f.get("pages"), "title": f.get("check_title") or f.get("title"),
                                "severity": f.get("severity")}
    return {"at": utcnow(), "label": d["generated_label"], "crawl_id": d["crawl"]["id"], "overall": d["overall"],
            "areas": {a["key"]: a["score"] for a in d["areas"]}, "findings": found}


def since_last(site, d: dict) -> dict | None:
    """Compare this audit with the latest earlier one made from a different crawl (None when there is none)."""
    hist = json.loads(site["config"] or "{}").get("audit_history") or []
    prev = next((h for h in reversed(hist) if h.get("crawl_id") != d["crawl"]["id"]), None)
    if not prev:
        return None
    now = {f["code"]: f for f in d["findings"] + d["minor"] if f.get("code")}
    before = prev.get("findings") or {}
    fixed = [{"code": c, "title": v.get("title") or c} for c, v in before.items() if c not in now]
    new = [{"code": c, "ref": f.get("ref"), "title": f.get("check_title") or f.get("title")}
           for c, f in now.items() if c not in before]
    better, worse = [], []
    for c, f in now.items():
        was, is_ = (before.get(c) or {}).get("pages"), f.get("pages")
        if c in before and isinstance(was, int) and isinstance(is_, int) and was != is_:
            row = {"code": c, "ref": f.get("ref"), "title": f.get("check_title") or f.get("title"), "was": was, "now": is_}
            (better if is_ < was else worse).append(row)
    areas = []
    for a in d["areas"]:
        old = (prev.get("areas") or {}).get(a["key"])
        if old is not None and a["score"] is not None and old != a["score"]:
            areas.append({"label": a["label"], "was": old, "now": a["score"]})
    change = (d["overall"] - prev["overall"]) if d["overall"] is not None and prev.get("overall") is not None else None
    return {"date": prev.get("label") or str(prev.get("at"))[:10], "overall_was": prev.get("overall"),
            "overall_change": change, "areas": areas, "fixed": fixed, "new": new,
            "better": sorted(better, key=lambda r: r["now"] - r["was"]), "worse": sorted(worse, key=lambda r: r["was"] - r["now"])}


def _since_html(d: dict) -> str:
    s = d.get("since")
    if not s:
        return ""
    ch = s["overall_change"]
    head = (f"Overall score {s['overall_was']} → {d['overall']} ({'+' if ch > 0 else ''}{ch})" if ch is not None else "")
    def items(rows, fmt, cap=8):
        more = f"<li>… and {len(rows) - cap} more</li>" if len(rows) > cap else ""
        return "".join(f"<li>{fmt(r)}</li>" for r in rows[:cap]) + more

    def ref(r) -> str:
        return f'<span class="ref">{e(r["ref"])}</span> ' if r.get("ref") else ""

    def moved(r) -> str:
        return f'{ref(r)}{e(r["title"])}: {r["was"]} → {r["now"]} pages'
    cols = []
    if s["fixed"]:
        cols.append(f'<div><h3>Fixed ({len(s["fixed"])})</h3><ul class="ticks">{items(s["fixed"], lambda r: e(r["title"]))}</ul></div>')
    if s["better"]:
        cols.append(f'<div><h3>On fewer pages ({len(s["better"])})</h3><ul>'
                    f'{items(s["better"], moved)}</ul></div>')
    if s["new"]:
        cols.append(f'<div><h3>New ({len(s["new"])})</h3><ul>{items(s["new"], lambda r: ref(r) + e(r["title"]))}</ul></div>')
    if s["worse"]:
        cols.append(f'<div><h3>On more pages ({len(s["worse"])})</h3><ul>'
                    f'{items(s["worse"], moved)}</ul></div>')
    areas = ", ".join(f'{e(a["label"])} {a["was"]} → {a["now"]}' for a in s["areas"])
    body = "".join(cols) or "<p class=\"small\">The same problems as last time, on the same number of pages.</p>"
    return (f'<div class="since"><h2>Since the last audit ({e(s["date"])})</h2>'
            + (f'<p class="small"><b>{e(head)}</b>{". " + areas + "." if areas else ""}</p>' if head or areas else "")
            + f'<div class="cols2">{body}</div></div>')


def _exec(d: dict, n: int) -> str:
    paras = "".join(f"<p>{e(p)}</p>" for p in d["summary"])
    bars = "".join(f'<div class="arow"><span>{e(a["label"])}</span>{_bar(a["score"])}'
                   f'<b>{a["score"] if a["score"] is not None else "–"}</b></div>' for a in d["areas"])
    score = (f'<aside class="scorecard">{_ring(d["overall"], 112, 11, label="Overall score")}'
             f'<div class="sc-status">{_status(d["overall_status"]) if d["overall_status"] else ""}</div>'
             f'<p class="tiny">Overall score: the average of the areas we could score.</p>{bars}'
             f'<p class="tiny">– = not measured in this audit</p></aside>')
    sev = "".join(f'<div class="sevbox sevbox-{s}"><b>{d["counts"][s]}</b><span>{SEV_LABEL[s].upper()}</span></div>'
                  for s in SEVERITIES)
    ov = d["overview"]
    nums = [("Total URLs found", ov["total_urls"]), ("Internal", ov["internal_urls"]), ("External", ov["external_urls"]),
            ("Crawled", ov["crawled"]), ("Indexable", ov["indexable"]), ("Broken", ov["broken"])]
    nums_html = "".join(f'<div><b>{v:,}</b><span>{e(k)}</span></div>' for k, v in nums)
    b = ov["breakdown"]
    parts = [f"{_plural(b['redirect'], 'redirect')}", f"{b['noindex']:,} set to noindex",
             f"{b['canonicalised']:,} pointing their canonical elsewhere", f"{b['broken']:,} broken"]
    if b["other"]:
        parts.append(f"{b['other']:,} other (files or non-HTML)")
    expl = (f"Of the {ov['crawled']:,} internal addresses we crawled, {ov['non_indexable']:,} are not indexable: "
            + ", ".join(parts) + ". Internal and external counts include every address linked from the pages crawled"
            + (f" and every address in the sitemap ({ov['sitemap_urls']:,})." if ov["sitemap_urls"] else "."))
    if ov["truncated"]:
        expl += f" The crawl stopped at its {ov['max_pages']:,}-page limit, so the rest of the site was not read."
    kpis = "".join(_kpi(k) for k in d["kpis"])
    nm = ""
    if d["not_measured"]:
        nm = ('<p class="notice-line"><b>Not measured in this audit:</b> '
              + "; ".join(e(k) for k, _ in d["not_measured"]) + ". Why, and how to add them: see Scope and method.</p>")
    src = ' <span class="tiny">(written by your consultant)</span>' if d["narrative_source"] == "owner" else ""
    return (f'<section class="page">{_head(n, "Executive summary", d["headline"])}'
            f'<div class="exec"><div class="exec-text">{paras}{src}</div>{score}</div>'
            f'{_since_html(d)}'
            f'<h2>Findings by severity</h2><div class="sevrow">{sev}</div>'
            f'<p class="tiny">{len(d["findings"])} findings in the area sections, plus {d["minor_count"]} smaller items '
            f'listed in the appendix. Each problem type is counted once, however many pages it is on.</p>'
            f'<h2>Website overview</h2><div class="overview">{nums_html}</div><p class="small">{e(expl)}</p>'
            f'<h2>Key numbers</h2><div class="kpis">{kpis}</div>{nm}</section>')


def _fix_or_rebuild(d: dict, n: int) -> str:
    rows = "".join(f'<tr><td><b>{e(f["label"])}</b></td><td>{_status(f["status"]) if f["status"] else _status(None, "Not reviewed")}</td>'
                   f'<td>{e(f["saw"])}</td></tr>' for f in d["foundations"])
    bs = d["build_share"]
    rec = d["recommendation"] or d["suggested"]
    owner = d["recommendation"] is not None
    plat = d["platform_label"]
    fix_card = ("Keep the current site" + (f" on {plat}" if d["platform"] != "custom" else "")
                + f" and work through the {len(d['findings'])} findings in the order of the roadmap. Quick wins first, "
                "then the template-wide items.")
    rb_card = (f"Rebuild on a lighter, well-structured template. That resolves the {bs['n']} findings that come from "
               "how the site is built in one go; the content, images and addresses carry over, with redirects for "
               "any address that changes.")
    refs = _chips(d["rebuild_refs"][:24], "refchip")
    card = lambda key, title, body: (  # noqa: E731
        f'<div class="option{" option-on" if rec == key else ""}"><div class="opt-k">'
        f'{("Our recommendation" if owner else "What the data points to") if rec == key else "The alternative"}</div>'
        f'<h3>{title}</h3><p>{e(body)}</p></div>')
    return (f'<section class="page">{_head(n, "Fix or rebuild", "Fix what is there, or rebuild the foundations?")}'
            f'<p>We rate the six foundations of the site. Poor foundations make every fix more expensive; good ones '
            f'mean the findings can simply be worked through.</p>'
            f'<table class="tbl found-tbl"><thead><tr><th>Foundation</th><th>Rating</th><th>What we saw</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>'
            f'<div class="callout"><b>{bs["n"]} of {bs["total"]}</b> findings come from how the site is built '
            f'(its theme, template or platform) rather than from one page\'s content.</div>'
            + (f'<h2>Findings a rebuild would resolve</h2><div class="refchips">{refs}</div>' if bs["n"] else "")
            + f'<div class="options">{card("fix", "Fix in place", fix_card)}{card("rebuild", "Rebuild", rb_card)}</div>'
            + ('<p class="tiny">The data suggestion: a rebuild is worth considering when at least 40% of the findings '
               'come from the build and the mobile speed score is under 50. Your consultant can set the '
               'recommendation in the report settings.</p>' if not owner else "")
            + "</section>")


def _priorities(d: dict, n: int) -> str:
    rows = "".join(f'<tr><td class="ref">{e(f["ref"])}</td><td>{e(f["title"])}</td><td>{e(AREA_LABEL[f["area"]])}</td>'
                   f'<td>{_sev(f["severity"])}</td><td>{e(f["effort"].capitalize())}</td></tr>' for f in d["priorities"])
    m = d["matrix"]
    quad = lambda key, title, sub: (  # noqa: E731
        f'<div class="quad quad-{key}"><h4>{title}</h4><p>{sub}</p><div class="refchips">'
        f'{_chips(m[key], "refchip") or "<span class=tiny>None</span>"}</div></div>')
    return (f'<section class="page">{_head(n, "Priorities", "Top priorities")}'
            f'<p>The ten findings that matter most, by severity and then by how quick they are to fix.</p>'
            f'<table class="tbl prio"><thead><tr><th>Ref</th><th>Issue</th><th>Area</th><th>Severity</th><th>Effort</th>'
            f'</tr></thead><tbody>{rows}</tbody></table>'
            f'<div class="matrix-wrap"><h2>Impact and effort</h2><div class="matrix"><div class="ylab">Impact</div>'
            f'<div class="mgrid">{quad("quick_wins", "Quick wins", "High impact, low effort: do these first.")}'
            f'{quad("major", "Major projects", "High impact, more effort: plan them.")}'
            f'{quad("polish", "Easy polish", "Lower impact, low effort: fit them in.")}'
            f'{quad("later", "Later", "Lower impact, more effort: schedule after the rest.")}</div>'
            f'<div class="xlab"><span>Low effort</span><span>Effort</span><span>Higher effort</span></div></div>'
            f'<p class="tiny">High impact = critical or high severity. Low effort = a setting or text edit.</p></div></section>')


def _area(d: dict, a: dict, n: int, extra: str = "") -> str:
    fs = [f for f in d["findings"] if f["area"] == a["key"]]
    right = (f'<div class="area-score">{_ring(a["score"], 96, 9, label=a["label"] + " score")}'
             f'{_status(a["status"]) if a["status"] else _status(None, "Not scored")}</div>')
    kpis = "".join(_kpi(k) for k in a["kpis"])
    working = "".join(f"<li>{e(w)}</li>" for w in a["working"])
    note = ((d.get("auditor_scores") or {}).get(a["key"]) or {}).get("note") or ""
    basis = {"auditor": "Score: set by the auditor after reviewing the site in person." + (f" {note}" if note else ""),
             "lighthouse": "Score: the median Lighthouse mobile performance score of the pages tested.",
             "blend": "Score: the average of the Lighthouse accessibility score and our findings score.",
             "findings": "Score: from 100, each finding takes off a share by its severity and reach; a critical or high "
                         "finding caps it (see Scope and method).",
             "score_sheet": "Score: the design score below, which is lower than the findings score.",
             "not_measured": ""}[a["basis"]]
    if a["key"] == "ux":
        extra = _design_sheet(d) + extra
    cards = "".join(_finding(f, d) for f in fs) or '<p class="muted">No findings in this area.</p>'
    pos = [x["key"] for x in d["areas"]].index(a["key"]) + 1
    return (f'<section class="page area">{_head(n, f"Area {pos} of {len(d["areas"])}", a["label"], right=right)}'
            f'<p class="verdict">{e(a["verdict"])}</p><p class="tiny">{e(basis)}</p>'
            + (f'<div class="kpis">{kpis}</div>' if kpis else "")
            + (f'<div class="working"><h2>What is working</h2><ul class="ticks">{working}</ul></div>' if working else "")
            + (f'<h2 class="fhead">Findings <span>{len(fs)}</span></h2>{cards}' if fs else cards)
            + extra + "</section>")


def _design_sheet(d: dict) -> str:
    """The design score sheet on the UI and UX page: each point, its score, what was seen, and measured limits."""
    info = d.get("design") or {}
    sheet = info.get("sheet") or {}
    if not sheet or info.get("score") is None:
        return ""
    used, caps, scores = info.get("used") or {}, info.get("caps") or {}, sheet.get("scores") or {}
    rows = []
    for key, label, what in scoring.RUBRIC:
        if key not in used:
            continue
        given = (scores.get(key) or {}).get("score")
        held = caps.get(key) is not None and given is not None and used[key] < given
        note = (scores.get(key) or {}).get("saw") or what
        rows.append(f'<tr><th>{e(label)}</th><td class="num">{used[key]:g}/10'
                    + (f'<div class="tiny">held to {caps[key]} by what we measured</div>' if held else "")
                    + f'</td><td class="small">{e(note)}</td></tr>')
    by = str(sheet.get("by") or "")
    verdict = f'<p class="small">{e(sheet.get("verdict"))}</p>' if sheet.get("verdict") else ""
    if by == "owner":
        return (f'<h2 class="fhead">Design score <span>{info["score"]}/100</span></h2>'
                f'<p class="tiny">Graded by the auditor, who reviewed the design in person.</p>{verdict}')
    who = "Claude" if by in ("mcp", "claude-code") or "claude" in by else "the local model" if by.startswith("ollama") else "the reviewer"
    return (f'<h2 class="fhead">Design score sheet <span>{info["score"]}/100</span></h2>'
            f'<p class="tiny">Graded by {e(who)} from the screenshots; points held down where our measurements say so '
            f'(template text, no call to action, no headline, no reviews or contact details).</p>{verdict}'
            f'<table class="tbl"><thead><tr><th>Point</th><th>Score</th><th>What was seen</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>')


def _yn(v) -> str:
    if v is None:
        return '<span class="yn yn-na">–</span>'
    return '<span class="yn yn-y">Yes</span>' if v else '<span class="yn yn-n">No</span>'


def _page_card(p: dict) -> str:
    def row(label, fdata, extra=""):
        sug = fdata.get("suggestion")
        st = fdata["status"]
        note = (" ".join(fdata["reasons"]) if fdata["reasons"] else "No change needed.")
        sug_html = (f'<div class="sug"><b>Proposed in the tool:</b> {e(sug)}</div>' if sug else "")
        return (f'<tr><th>{label}</th><td><div class="val">{e(fdata["text"]) or "<i>none</i>"}</div>'
                f'<div class="meta">{_status(st)}<span>{fdata["length"]} characters{extra}</span><span>{e(note)}</span></div>'
                f'{sug_html}</td></tr>')

    h = p["h1"]
    head_meta = [f'{p["inlinks"]:,} internal links in']
    if p["depth"] is not None:
        head_meta.append("homepage" if p["depth"] == 0 else f'{p["depth"]} click{"s" if p["depth"] != 1 else ""} from the homepage')
    if p["main_words"] is not None:
        head_meta.append(f'{p["main_words"]:,} words of its own')
    if p["gsc"]:
        head_meta.append(f'{p["gsc"]["clicks"]:,} clicks · {p["gsc"]["impressions"]:,} impressions (Search Console)')
    kw = p["keywords"]
    if kw.get("stored_only"):
        kw_rows = "".join(f'<tr><td>{e(r["term"])}</td><td>{_yn(r["description"])}</td><td>{_yn(r["headings"])}</td>'
                          f'<td>{_yn(r["url"])}</td></tr>' for r in kw["terms"])
        kw_html = (f'<h4>Title words used elsewhere</h4><table class="tbl mini"><thead><tr><th>Word in the title</th>'
                   f'<th>Description</th><th>H1</th><th>Address</th></tr></thead><tbody>{kw_rows}</tbody></table>'
                   if kw_rows else "")
    else:
        rows = [("term", r) for r in kw["terms"]] + [("phrase", r) for r in kw["phrases"]]
        kw_rows = "".join(f'<tr><td>{e(r["term"])}{" <span class=tiny>phrase</span>" if t == "phrase" else ""}</td>'
                          f'<td class="n">{r["uses"]}</td><td>{_yn(r["title"])}</td><td>{_yn(r["description"])}</td>'
                          f'<td>{_yn(r["headings"])}</td></tr>' for t, r in rows)
        kw_html = (f'<h4>Keyword consistency</h4><table class="tbl mini kw"><thead><tr><th>Most used in the text'
                   f'</th><th class="n">Uses</th><th>Title</th><th>Desc.</th><th>Headings</th></tr></thead>'
                   f'<tbody>{kw_rows}</tbody></table>' if kw_rows else "")
    outline = ""
    if p["headings"]:
        hs = p["headings"]
        shown = hs[:14]
        items = "".join(f'<li class="hl{x["level"]}"><span>H{x["level"]}</span>{e(x["text"]) or "<i>empty</i>"}</li>'
                        for x in shown)
        more = f'<li class="more">{len(hs) - len(shown)} more headings</li>' if len(hs) > len(shown) else ""
        outline = f'<h4>Heading outline</h4><ul class="outline">{items}{more}</ul>'
    im = p["images"]
    img_notes = [f'{im["total"]} images', f'{im["missing_alt"]} without alt text', f'{im["no_size"]} without width/height',
                 f'{im["camera"]} with camera file names']
    live = im.get("live")
    if live:
        if live.get("filename_alt"):
            img_notes.append("alt text that is just a file name: " + ", ".join(f"“{x}”" for x in live["filename_alt"][:3]))
        if live.get("checked"):
            big = live.get("over_100kb") or []
            img_notes.append(f'{len(big)} of {live["checked"]} image files checked are over 100 KB'
                             + (f' (largest {big[0]["kb"]:,} KB)' if big else ""))
    sd = ", ".join(p["schema_types"]) or "none"
    sd_note = "; ".join(f"{t} lacks {', '.join(m)}" for t, m in p["schema_missing"][:2])
    q = ""
    if p["gsc"] and p["gsc"]["queries"]:
        q = ("<p class='small'><b>Top searches:</b> " + ", ".join(f"{e(x['query'])} ({x['clicks']} clicks)"
                                                                  for x in p["gsc"]["queries"]) + "</p>")
    refs = _chips(p["refs"][:14], "refchip")
    return (f'<article class="pagecard"><header><h3>{e(p["path"])}</h3><p>{e(" · ".join(head_meta))}</p></header>'
            f'<table class="tbl meta3"><tbody>{row("Title", p["title"])}{row("Description", p["description"])}'
            f'{row("H1", h, f" · {h["count"]} H1 on the page")}</tbody></table>'
            f'<div class="pc-cols"><div>{kw_html}</div><div>{outline}'
            f'<h4>Images</h4><p class="small">{e("; ".join(img_notes))}.</p>'
            f'<h4>Structured data</h4><p class="small">{e(sd)}{(". " + e(sd_note)) if sd_note else ""}</p></div></div>'
            f'{q}' + (f'<div class="where"><b>Findings on this page</b>{refs}</div>' if refs else "") + "</article>")


def _lighthouse_card(c: dict, d: dict) -> str:
    rings = "".join(f'<div class="lh-ring">{_ring(v, 64, 6, label=k)}<span>{e(k)}</span></div>'
                    for k, v in c["scores"].items())
    rows = "".join(f'<tr><td><b>{e(m["label"])}</b> <span class="tiny">{e(m["explain"])}</span></td>'
                   f'<td class="n">{e(m["value"])}</td><td>{_status(m["status"]) if m["status"] else ""}</td></tr>'
                   for m in c["metrics"])
    shot = _img(d, c.get("screenshot"))
    thumb = (f'<div class="lh-shot lh-shot-{c["device"]}"><img src="{shot}" alt="Screenshot of {e(c["path"])}"></div>'
             if shot else "")
    extra = []
    if c["page_bytes"]:
        extra.append(f'page weight {c["page_bytes"] / 1e6:.1f} MB')
    if c["ttfb_ms"] is not None:
        extra.append(f'server response {round(c["ttfb_ms"])} ms')
    fld = ""
    if c["field"]:
        f = c["field"]
        bits = [f"{k.replace('_ms', '').upper()} {(_secs(v) if k.endswith('_ms') and k != 'inp_ms' else v)}"
                for k, v in f.items() if isinstance(v, (int, float))]
        if bits:
            fld = f'<p class="small"><b>Real visitors (Chrome UX Report, 75th percentile):</b> {e(", ".join(bits))}</p>'
    savings = ("<b>Biggest savings:</b> " + "; ".join(
        e(o.get("title")) + (f" (about {o['savings_ms'] / 1000:.1f} s)" if o.get("savings_ms") else
                             f" ({_size(o['savings_bytes'])} less to download)" if o.get("savings_bytes") else "")
        for o in c["opportunities"]) + ". ") if c["opportunities"] else ""
    return (f'<article class="lh"><header><h3>{e(c["path"])}</h3><span class="tag">{"Phone" if c["device"] == "mobile" else "Desktop"}</span>'
            f'<span class="tiny">Lighthouse {"(Google PageSpeed)" if c["source"] == "psi" else "(this PC, on the preview)" if "preview" in str(c["source"]) else "(this PC)"} · '
            f'{e(c["tested_at"][:10])}</span></header>'
            f'<div class="lh-body">{thumb}<div class="lh-main"><div class="lh-rings">{rings}</div>'
            f'<table class="tbl lh-tbl"><tbody>{rows}</tbody></table></div></div>'
            f'<p class="small lh-extra">{savings}{e(_first_upper("; ".join(extra))) + "." if extra else ""}</p>'
            + fld + (f'<p class="lh-sum">{e(c["summary"])}</p>' if c["summary"] else "") + "</article>")


def _first_upper(t: str) -> str:
    return t[:1].upper() + t[1:]


def _size(n: float) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{max(1, round(n / 1024)):,} KB"


def _seo_extras(d: dict) -> str:
    parts = []
    rows = "".join(f'<tr><td class="ref">{e(r["ref"])}</td><td>{e(r["title"])}</td><td><span class="ctype ctype-{r["type"].lower()}">'
                   f'{e(r["type"])}</span></td><td class="n">{r["urls"] if r["urls"] is not None else "site"}</td>'
                   f'<td class="n">{(str(r["pct"]) + "%") if r["pct"] is not None else "–"}</td></tr>'
                   for r in d["crawl_table"])
    parts.append(f'<div class="block"><h2>Crawl summary</h2><p class="small">Every check that found something, once, '
                 f'with how many of the {d["overview"]["html_pages"]:,} HTML pages crawled it affects. Issue = critical '
                 f'or high, Warning = medium, Opportunity = low.</p><table class="tbl crawl"><thead><tr><th>Ref</th>'
                 f'<th>Check</th><th>Type</th><th class="n">URLs</th><th class="n">% of pages</th></tr></thead>'
                 f'<tbody>{rows}</tbody></table></div>')
    t = d["technical"]
    sec = "".join(f'<tr><td>{e(s["name"])}</td><td>{_status(GOOD, "Yes") if s["ok"] else _status(POOR, "No") if s["ok"] is False else _status(None, "Unknown")}</td>'
                  f'<td class="small">{e(s["note"])}</td></tr>' for s in t["security"])
    sm = t["sitemap"]
    sm_items = [f'{sm["urls"]:,} addresses in the sitemap ({", ".join(path_of(u) for u in sm["files"][:2]) or "none found"})',
                f'robots.txt: {sm["robots"] or "not checked"}' + ("" if sm["robots_lists_sitemap"] else "; it does not list the sitemap")]
    if sm["lastmod_distinct"]:
        sm_items.append(f'{sm["lastmod_distinct"]:,} different "last modified" dates, newest {sm["lastmod_latest"]}')
    sm_items += [f'{x["ref"]}: {x["title"]}' + (f' ({x["pages"]})' if x["pages"] else "") for x in sm["issues"]]
    can = t["canonical"]
    sm_items.append(f'Canonical tags: {can["self"]:,} pages point to themselves, {can["elsewhere"]:,} elsewhere, '
                    f'{can["missing"]:,} have none')
    sch = t["schema"]
    types = ", ".join(f"{k} ({v})" for k, v in sch["types"]) or "none found"
    miss = "".join(f'<li>{e(m["type"])}: missing {e(m["fields"])} on {m["pages"]:,} pages</li>' for m in sch["missing"])
    parts.append(f'<div class="block"><h2>Technical checks</h2><div class="cols2"><div><h3>Security headers</h3>'
                 f'<table class="tbl mini"><tbody>{sec}</tbody></table></div><div><h3>Sitemap, robots and canonicals</h3>'
                 f'<ul class="small">{"".join(f"<li>{e(x)}</li>" for x in sm_items)}</ul></div></div>'
                 f'<h3>Structured data</h3><p class="small">{sch["pages_with"]:,} of {d["overview"]["html_pages"]:,} pages '
                 f'carry structured data. Types found (pages): {e(types)}.'
                 + (f' {sch["invalid"]} pages have JSON-LD that does not parse.' if sch["invalid"] else " All JSON-LD found parses.")
                 + "</p>" + (f'<ul class="small">{miss}</ul>' if miss else "") + "</div>")
    s = d["search"]
    if s:
        p = s["periods"]
        cur, prev = p["current"], p["previous"]
        qrows = "".join(f'<tr><td>{e(k["query"])}</td><td class="n">{k["clicks"]:,}</td><td class="n">{k["impressions"]:,}</td>'
                        f'<td class="n">{k["position"] if k["position"] is not None else "–"}</td></tr>' for k in s["top_queries"])
        lose = "".join(f'<li>{e(path_of(x["page"]))}: {x["clicks_peak"]:,} → {x["clicks_now"]:,} clicks. {e(x.get("action") or "")}</li>'
                       for x in s["losing"])
        parts.append(f'<div class="block"><h2>Google Search Console</h2><div class="kpis">'
                     + _kpi({"label": "Clicks (28 days)", "value": f'{cur["clicks"]:,}', "status": None, "note": f'{prev["clicks"]:,} before'})
                     + _kpi({"label": "Impressions", "value": f'{cur["impressions"]:,}', "status": None, "note": f'{prev["impressions"]:,} before'})
                     + _kpi({"label": "Average position", "value": str(cur["position"] or "–"), "status": None, "note": "lower is better"})
                     + _kpi({"label": "Searches on page two", "value": str(s["bands"].get("11-20", 0)), "status": None, "note": "positions 11–20"})
                     + f'</div><p class="tiny">Data up to {e(p["end"])}.</p>'
                     + (f'<h3>Top searches</h3><table class="tbl mini"><thead><tr><th>Search</th><th class="n">Clicks</th>'
                        f'<th class="n">Impressions</th><th class="n">Position</th></tr></thead><tbody>{qrows}</tbody></table>' if qrows else "")
                     + (f'<h3>Pages losing traffic</h3><ul class="small">{lose}</ul>' if lose else "")
                     + "</div>")
    ai = d["ai"]
    tot = ai["totals"]
    bots = "".join(f'<tr><td>{e(b["bot"])}</td><td>{e(b["kind"] or "")}</td><td>{"Allowed" if b["allowed"] else "Blocked"}</td>'
                   f'<td class="n">{e(b["status"]) if b["status"] else "–"}</td></tr>' for b in ai["bots"] if b["kind"] == "search" or b["status"])
    if tot["answers"]:
        comp = ", ".join(f'{c["domain"]} ({c["answers"]})' for c in ai["competitors"][:5])
        ai_txt = (f'<p class="small">{tot["prompts"]} questions tracked. In the latest answers the site was cited '
                  f'{tot["cited"]} times and named {tot["mentioned"]} times out of {tot["answers"]} answers.'
                  + (f' Cited instead: {e(comp)}.' if comp else "") + "</p>"
                  + ("<p class='small'><b>Questions where only competitors appear:</b> "
                     + "; ".join(f"“{e(g)}”" for g in ai["gaps"]) + "</p>" if ai["gaps"] else ""))
    else:
        ai_txt = ('<p class="small">No AI assistant answers recorded yet, so we can\'t say whether ChatGPT, Claude, '
                  'Perplexity or Google\'s AI recommend the site. What we did measure: whether their crawlers may and '
                  'can read it.</p>')
    parts.append(f'<div class="block"><h2>AI visibility</h2>{ai_txt}'
                 + (f'<table class="tbl mini"><thead><tr><th>AI crawler</th><th>Kind</th><th>robots.txt</th>'
                    f'<th class="n">Test fetch</th></tr></thead><tbody>{bots}</tbody></table>'
                    f'<p class="tiny">Test fetch: the HTTP status the site gave when we requested the homepage as that '
                    f'crawler (200 = readable).</p>' if bots else "") + "</div>")
    bl = d["backlinks"]
    if bl:
        doms = ", ".join(f'{x["domain"]}' for x in d["top_domains"])
        parts.append(f'<div class="block"><h2>Backlinks</h2><p class="small">{bl["referring_domains"]:,} sites link to '
                     f'this one ({bl["followed_domains"]:,} with followed links), {bl["links"]:,} links in all; '
                     f'{bl["new_domains_30d"]} new in the last 30 days. Strongest: {e(doms)}.</p></div>')
    return "".join(parts)


def _pages(d: dict, n: int) -> str:
    cards = "".join(_page_card(p) for p in d["pages"])
    src = ("Heading outlines, keyword tables and image sizes come from reading these pages again on "
           f"{e((d['live_pages_at'] or '')[:10])}." if d["live_pages"] else
           "From the stored crawl: title, description and the first H1. The keyword table compares the title's words "
           "with the description, H1 and address; heading outlines and image sizes need a live reading of the pages.")
    return (f'<section class="page">{_head(n, "Page by page", "Key pages, one by one")}'
            f'<p>The homepage and the pages that matter most for enquiries and search: the pages with the most internal '
            f'links and the money pages (pricing, services, booking, contact).</p><p class="tiny">{src} Suggested '
            f'rewrites are shown only when one has been proposed in the tool; otherwise we say what to change.</p>'
            f'{cards}</section>')


def _growth_html(d: dict, n: int) -> str:
    items = "".join(f'<li><h3>{e(g["title"])}</h3><p>{e(g["text"])}</p></li>' for g in d["growth"])
    return (f'<section class="page">{_head(n, "Growth", "Beyond the fixes")}'
            f'<p>Fixes remove what holds the site back. These are the next steps that add enquiries, each based on '
            f'what this audit measured.</p><ol class="growth">{items}</ol>' + _roadmap_html(d) + "</section>")


def _roadmap_html(d: dict) -> str:
    cols = ""
    for ph in d["roadmap"]:
        items = "".join(f'<li><span class="refchip">{e(x["ref"])}</span>{e(x["title"])}</li>' for x in ph["items"][:12])
        more = f'<li class="tiny">+ {len(ph["items"]) - 12} more</li>' if len(ph["items"]) > 12 else ""
        cols += (f'<div class="phase"><div class="ph-k">{e(ph["label"])}</div><h3>{e(ph["title"])}</h3>'
                 f'<p class="tiny">{e(ph["text"])}</p><ul>{items or "<li class=tiny>Nothing here</li>"}{more}</ul></div>')
    return f'<div class="roadmap-wrap"><h2>Roadmap</h2><div class="roadmap">{cols}</div></div>'


def _tool_html(d: dict, n: int) -> str:
    t = d["tool"]
    pub = {"wordpress": "published to WordPress through the connector plugin",
           "git": "published to the site's code repository"}.get(t["adapter"] or "",
                                                                  "handed over as an exact copy-and-paste checklist "
                                                                  f"for {d['platform_label']}")
    steps = [
        ("We draft each fix", f"For {_plural(len(t['fixable']), 'finding')} ({', '.join(t['fixable'][:10])}"
                              f"{'…' if len(t['fixable']) > 10 else ''}) the change itself (a new title, description, "
                              "heading, structured data or redirect) is written page by page, from the page's real "
                              "content." if t["fixable"] else "Each fix is written up page by page, from the page's real content."),
        ("You approve", "Every change waits in an approval queue with the current and the proposed version side by "
                        "side. Nothing changes on your site without a yes."),
        ("It goes live", f"Approved changes are {pub}."),
        ("We measure", "The tool re-checks each changed page after 14 and 30 days and compares it with untouched "
                       "pages, so you see what worked."),
    ]
    lis = "".join(f'<li><b>{e(a)}</b><p>{e(b)}</p></li>' for a, b in steps)
    pend = (f'<div class="callout"><b>{t["pending"]}</b> proposed change{"s" if t["pending"] != 1 else ""} '
            f'{"are" if t["pending"] != 1 else "is"} already waiting for approval.</div>' if t["pending"] else "")
    concl = f'<div class="conclusion"><h2>Conclusion</h2><p>{e(d["conclusion"])}</p></div>'
    return (f'<section class="page">{_head(n, "Next step", "Approve the fixes")}'
            f'<p>This audit is the starting point. The fixes are prepared and tracked in SEO Command Center, the tool '
            f'we use to look after the site.</p><ol class="steps">{lis}</ol>{pend}{concl}</section>')


def _scope(d: dict, n: int) -> str:
    ov = d["overview"]
    crawl_line = (f'{ov["crawled"]:,} internal addresses crawled on {e((ov["finished_at"] or "")[:10])}'
                  + (f' (stopped at the {ov["max_pages"]:,}-page limit; the sitemap lists {ov["sitemap_urls"]:,})'
                     if ov["truncated"] else "") + ".")
    lh = d["lighthouse"]
    how = [
        ("Crawl", "Our crawler read the site like a search engine: it follows links from the homepage and the "
                  "sitemap, obeys robots.txt and pauses between requests. " + crawl_line),
        ("Speed", f"{_plural(len(lh), 'Lighthouse lab test')} ({', '.join(sorted({c['device'] for c in lh}))}) on the "
                  "key pages. Lab tests vary a few points between runs." if lh else "No speed test was stored."),
        ("Search data", "Google Search Console, last 28 days against the 28 before." if d["search"] else
                        "Search Console was not connected."),
        ("AI visibility", "Answers from AI assistants recorded in the tool, plus a test fetch of the homepage as each "
                          "AI crawler." if d["ai"]["totals"]["answers"] else "Test fetch of the homepage as each AI "
                          "crawler; no AI answers recorded."),
        ("Visual review", "Screenshots and design review of key pages." if d["ux_measured"] else "Not done for this audit."),
    ]
    ax = d.get("axe") or {}
    if ax.get("pages"):
        how.append(("Accessibility", f"axe-core {ax['version']} (WCAG 2.0, 2.1 and 2.2, levels A and AA, including the "
                                     f"2.2 tap-target size rule) on {_plural(ax['pages'], 'key page')}, on a phone "
                                     "screen, plus Lighthouse where it ran. Automated tests find only part of the "
                                     "accessibility problems, so this is not a statement that the site conforms to "
                                     "WCAG; a manual keyboard and screen-reader test is recommended."))
    limits = [v for _, v in d["not_measured"]] + [
        "Not checked: the Google Business Profile, reviews on Google, competitors' sites, analytics goals, and "
        "forms by submitting them.",
        "Every figure in this report is measured. Where we could not measure something we say so; nothing is estimated.",
    ]
    sev = "".join(f'<tr><td>{_sev(s)}</td><td>{e(t)}</td></tr>' for s, t in (
        ("critical", "Stops the site being found or used, or a mobile main-content time over 10 s. Fix now."),
        ("high", "A clear loss of visitors or rankings, or a medium problem on most pages. Fix this month."),
        ("medium", "Worth fixing; a real but smaller effect, or a low one on most pages."),
        ("low", "Polish: fix when convenient.")))
    rules = ("Severity starts from the check's own rating, then: problems that keep the whole site out of Google are "
             "critical; mobile LCP over 10 s is critical and over 4 s high; a mobile speed score under 30 is high; "
             "broken pages or links touching the homepage or a key page are high; a high-rated problem on under 2% "
             "of pages, none of them key pages, is medium; a medium problem on more than half of the pages becomes "
             "high, and some low ones (headings, images, scripts) become medium.")
    formula = (" ".join(scoring.method_text()) + " Performance uses the median Lighthouse mobile score. "
               "Accessibility averages the Lighthouse accessibility score with the findings score. UI and UX is only "
               "scored after a visual review.")
    return (f'<section class="page">{_head(n, "Scope and method", "How we measured")}'
            f'<div class="cols2"><div><h3>Pages reviewed</h3><p class="small">{crawl_line} {len(d["pages"])} key pages '
            f'are reviewed one by one.</p>'
            + "".join(f'<h3>{e(k)}</h3><p class="small">{e(v)}</p>' for k, v in how)
            + f'</div><div><h3>Notes and limits</h3><ul class="small">{"".join(f"<li>{e(x)}</li>" for x in limits)}</ul>'
            f'<h3>Severity</h3><table class="tbl mini"><tbody>{sev}</tbody></table><p class="tiny">{e(rules)}</p>'
            f'<h3>Scores</h3><p class="small">{_status(GOOD, "Good 90–100")} {_status(NEEDS, "Needs work 50–89")} '
            f'{_status(POOR, "Poor 0–49")}</p><p class="tiny">{e(formula)}</p></div></div></section>')


def _appendix(d: dict, n: int) -> str:
    if not d["minor"]:
        return ""
    rows = "".join(f'<tr><td class="ref">{e(f["ref"])}</td><td>{e(f["check_title"])}</td><td>{e(AREA_LABEL[f["area"]])}</td>'
                   f'<td class="n">{f["pages"] or "site"}</td><td class="small">{e(f["fix"][0])}</td></tr>' for f in d["minor"])
    return (f'<section class="page">{_head(n, "Appendix", "Smaller items")}'
            f'<p class="small">Weak signals, or problems on a few pages only. Worth knowing; none needs to come first.</p>'
            f'<table class="tbl minor"><thead><tr><th>Ref</th><th>Check</th><th>Area</th><th class="n">Pages</th>'
            f'<th>Fix</th></tr></thead><tbody>{rows}</tbody></table></section>')


def _back(d: dict) -> str:
    a = d["agency"]
    lines = [x for x in (a.get("website"), a.get("email"), a.get("phone"), a.get("address")) if x]
    who = e(a.get("name") or "")
    return (f'<section class="back"><div class="back-in">{f"<div class=wordmark>{who}</div>" if who else ""}'
            f'<p class="back-t">Website audit · {e(d["site"]["domain"])}</p>'
            f'<div class="back-c">{"".join(f"<div>{e(x)}</div>" for x in lines)}</div>'
            f'<p class="back-f">Reference {e(d["ref"])} · {e(d["generated_label"])} · Measured with SEO Command Center</p>'
            f'</div></section>')


def _css(accent: str) -> str:
    return CSS.replace("--accent:#1f6f5c", f"--accent:{accent}")


CSS = """
@page{size:A4;margin:15mm 14mm 17mm 14mm}
@page cover{margin:0}
@page back{margin:0}
:root{--accent:#1f6f5c;--ink:#16211d;--muted:#5f6a66;--line:#e2e6e3;--soft:#f4f6f4;--cover:#0d1916;
--good:#177245;--good-bg:#e5f4ea;--needs:#a35a00;--needs-bg:#fdf0db;--poor:#b42318;--poor-bg:#fde7e4;
--crit:#7a1010;--crit-bg:#fbe1e1;--high:#c2410c;--high-bg:#ffeddf;--med:#946200;--med-bg:#fdf3d6;--low:#2b5c8a;--low-bg:#e5eef8}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:#fff}
body{color:var(--ink);font:12.4px/1.55 "Segoe UI",system-ui,-apple-system,Roboto,"Helvetica Neue",Arial,sans-serif;
-webkit-print-color-adjust:exact;print-color-adjust:exact}
h1,h2,h3,h4{margin:0;line-height:1.25;break-after:avoid}
h1{font:600 27px/1.2 Georgia,"Times New Roman",serif;letter-spacing:-.01em}
h2{font-size:15px;margin:16px 0 7px;font-weight:650}
h3{font-size:13.5px;font-weight:650}
h4{font-size:10.5px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:0 0 3px;font-weight:650}
p{margin:0 0 8px}ul,ol{margin:4px 0 8px;padding-left:18px}li{margin:2px 0}
.small{font-size:11.2px}.tiny{font-size:10px;color:var(--muted)}.muted{color:var(--muted)}
.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.page{break-before:page;padding:0}
.screen-wrap{max-width:820px;margin:0 auto}
@media screen{body{background:#e9ecea}.screen-wrap{padding:24px 0}.page,.cover,.back{background:#fff;padding:36px 44px;margin:0 0 20px;
box-shadow:0 1px 3px rgba(0,0,0,.12)}.cover,.back{min-height:1050px}}
/* cover */
.cover{page:cover;background:var(--cover);color:#fff;height:296.5mm;padding:22mm 20mm 18mm;position:relative;overflow:hidden;
display:flex;flex-direction:column;background-image:radial-gradient(circle at 85% 18%,rgba(255,255,255,.07),transparent 45%),
linear-gradient(160deg,rgba(255,255,255,.03),transparent 60%)}
.cover:after{content:"";position:absolute;left:20mm;right:20mm;top:47%;height:1px;background:linear-gradient(90deg,var(--accent),transparent)}
.cover-top{display:flex;justify-content:space-between;align-items:flex-start}
.wordmark{font:600 18px/1.2 Georgia,serif;letter-spacing:.02em}
.logo{max-height:44px;max-width:220px}
.prepared{text-align:right}.prepared span{display:block;font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:#9fb3ac}
.prepared b{font-size:15px;font-weight:600}
.cover-main{margin-top:44mm}
.cover-kicker{font-size:10.5px;letter-spacing:.18em;text-transform:uppercase;color:#9fb3ac;margin-bottom:14px}
.cover h1{font:500 78px/0.98 Georgia,"Times New Roman",serif;letter-spacing:-.02em;color:#fff}
.cover-domain{font-size:21px;margin-top:18px;color:#cfe3dc}
.cover-chips{margin-top:22px;display:flex;flex-wrap:wrap;gap:8px}
.cover-chips span{border:1px solid rgba(255,255,255,.28);border-radius:99px;padding:4px 12px;font-size:10px;letter-spacing:.12em;color:#dce9e4}
.cover-score{margin-top:30mm;display:flex;align-items:center;gap:22px}
.cover-score span{display:block;font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:#9fb3ac}
.cover-score b{display:block;font:500 26px/1.2 Georgia,serif}.cover-score small{color:#9fb3ac;font-size:11px}
.cover-meta{margin-top:auto;display:grid;grid-template-columns:repeat(4,1fr);gap:12px;border-top:1px solid rgba(255,255,255,.18);padding-top:14px}
.cover-meta span{display:block;font-size:9.5px;letter-spacing:.12em;text-transform:uppercase;color:#8fa59d}
.cover-meta b{font-size:13px;font-weight:600}
/* rings */
.ring text{font-family:Georgia,serif;font-weight:600;fill:var(--ink)}
.ring .ring-bg{stroke:#e7ebe9}.ring-dark .ring-bg{stroke:rgba(255,255,255,.14)}.ring-dark text{fill:#fff}
.ring-good .ring-fg{stroke:var(--good)}.ring-needs .ring-fg{stroke:#d98b0b}.ring-poor .ring-fg{stroke:#d1432f}.ring-na .ring-fg{stroke:#aab3af}
.ring-dark.ring-good .ring-fg{stroke:#5fd197}.ring-dark.ring-needs .ring-fg{stroke:#f2b347}.ring-dark.ring-poor .ring-fg{stroke:#ff7b66}
/* section heads */
.sec-head{display:flex;justify-content:space-between;align-items:flex-end;gap:18px;border-bottom:2px solid var(--ink);padding-bottom:10px;margin-bottom:14px}
.kicker{font-size:10px;letter-spacing:.16em;text-transform:uppercase;color:var(--accent);font-weight:650;margin-bottom:6px}
.kicker b{display:inline-block;margin-right:10px;color:var(--ink)}
.lede{color:var(--muted);margin:6px 0 0}
.area-score{display:flex;flex-direction:column;align-items:center;gap:4px}
/* status, severity, tags */
.st{display:inline-block;font-size:10px;font-weight:650;border-radius:4px;padding:1px 7px;white-space:nowrap}
.st-good{background:var(--good-bg);color:var(--good)}.st-needs{background:var(--needs-bg);color:var(--needs)}
.st-poor{background:var(--poor-bg);color:var(--poor)}.st-na{background:#eef0ef;color:#66706c}
.sev{display:inline-flex;align-items:center;gap:5px;font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;
border-radius:4px;padding:1px 7px;white-space:nowrap}
.sev i{width:7px;height:7px;border-radius:50%;display:inline-block;background:currentColor}
.sev-critical{background:var(--crit-bg);color:var(--crit)}.sev-high{background:var(--high-bg);color:var(--high)}
.sev-medium{background:var(--med-bg);color:var(--med)}.sev-low{background:var(--low-bg);color:var(--low)}
.eff,.tag{display:inline-block;font-size:10px;border:1px solid var(--line);border-radius:4px;padding:0 7px;color:var(--muted);white-space:nowrap}
.tag-found{border-color:var(--ink);color:var(--ink);font-weight:650;letter-spacing:.06em;text-transform:uppercase}
.tag-tool{border-color:var(--accent);color:var(--accent)}
.chip,.path{display:inline-block;font:10.5px/1.6 Consolas,"Cascadia Mono",monospace;background:var(--soft);border:1px solid var(--line);
border-radius:4px;padding:0 6px;margin:0 4px 3px 0;word-break:break-all}
.refchip{display:inline-block;font-size:10px;font-weight:700;letter-spacing:.03em;border-radius:4px;padding:1px 6px;
background:var(--ink);color:#fff;margin:0 4px 4px 0;white-space:nowrap}
.more{font-size:10px;color:var(--muted)}
/* exec */
.exec{display:grid;grid-template-columns:1fr 210px;gap:22px;align-items:start}
.exec-text p{font-size:12.8px}
.scorecard{border:1px solid var(--line);border-radius:10px;padding:14px;text-align:center;background:var(--soft)}
.sc-status{margin:4px 0}
.arow{display:grid;grid-template-columns:78px 1fr 24px;gap:6px;align-items:center;text-align:left;font-size:10.5px;margin:5px 0}
.arow b{text-align:right}
.bar{height:7px;border-radius:9px;background:#e3e8e5;overflow:hidden}.bar-fill{height:100%;border-radius:9px}
.bar-good{background:var(--good)}.bar-needs{background:#d98b0b}.bar-poor{background:#d1432f}.bar-na{background:transparent}
.sevrow{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.sevbox{border-radius:8px;padding:10px 12px;border-left:5px solid}
.sevbox b{display:block;font:600 26px/1.1 Georgia,serif}.sevbox span{font-size:10px;font-weight:700;letter-spacing:.1em}
.sevbox-critical{background:var(--crit-bg);color:var(--crit)}.sevbox-high{background:var(--high-bg);color:var(--high)}
.sevbox-medium{background:var(--med-bg);color:var(--med)}.sevbox-low{background:var(--low-bg);color:var(--low)}
.overview{display:grid;grid-template-columns:repeat(6,1fr);border:1px solid var(--line);border-radius:8px;margin-bottom:8px}
.overview div{padding:9px 10px;border-right:1px solid var(--line)}.overview div:last-child{border-right:0}
.overview b{display:block;font:600 19px/1.2 Georgia,serif}.overview span{font-size:10px;color:var(--muted)}
.kpis{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:8px 0 6px}
.kpi{border:1px solid var(--line);border-radius:8px;padding:10px 11px;break-inside:avoid}
.kpi-label{font-size:10px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;min-height:26px}
.kpi-value{font:600 22px/1.2 Georgia,serif;margin:2px 0 5px;word-break:break-word}
.kpi-value-sm{font-size:14px;line-height:1.3;margin:6px 0 6px}
.kpi-foot{display:flex;flex-wrap:wrap;gap:5px;align-items:center;font-size:9.8px;color:var(--muted)}
.notice{border:1px dashed #c6cdc9;border-radius:8px;padding:10px 14px;margin-top:14px;background:#fafbfa;break-inside:avoid}
.notice ul{margin:4px 0 0;font-size:11px}
.notice-line{font-size:10.6px;color:var(--muted);border-top:1px dashed #c6cdc9;padding-top:7px;margin-top:10px}
.sevrow+.tiny{margin-top:6px}
/* tables */
.tbl{width:100%;border-collapse:collapse;font-size:11.4px}
.tbl th{font-size:9.6px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);text-align:left;font-weight:650;
border-bottom:1.5px solid var(--ink);padding:5px 7px}
.tbl td{border-bottom:1px solid var(--line);padding:6px 7px;vertical-align:top}
.tbl tr{break-inside:avoid}
.tbl td.ref{font-weight:700;white-space:nowrap;font-size:10.5px}
.tbl.mini td,.tbl.mini th{padding:4px 6px;font-size:10.6px}
.found-tbl td:first-child{width:150px}.found-tbl td:nth-child(2){width:96px}
.callout{background:var(--soft);border-left:4px solid var(--accent);padding:10px 14px;margin:14px 0;border-radius:0 8px 8px 0}
.callout b{font:600 18px Georgia,serif}
.options{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:16px 0 8px}
.option{border:1px solid var(--line);border-radius:10px;padding:14px 16px;break-inside:avoid}
.option-on{border:2px solid var(--accent);background:linear-gradient(180deg,rgba(31,111,92,.05),transparent)}
.opt-k{font-size:9.6px;letter-spacing:.12em;text-transform:uppercase;color:var(--accent);font-weight:700;margin-bottom:4px}
.option h3{font:600 17px Georgia,serif;margin-bottom:6px}
/* priorities + matrix */
.prio td:nth-child(2){width:52%}
.matrix-wrap{break-inside:avoid;margin-top:8px}
.matrix{display:grid;grid-template-columns:22px 1fr;grid-template-rows:auto auto}
.ylab{writing-mode:vertical-rl;transform:rotate(180deg);font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);text-align:center}
.mgrid{display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;gap:8px}
.quad{border-radius:10px;padding:10px 12px;min-height:118px}
.quad h4{color:var(--ink);font-size:11px}.quad p{font-size:10.2px;color:var(--muted);margin-bottom:6px}
.quad-quick_wins{background:#e3f2ea}.quad-major{background:#fdf0dc}.quad-polish{background:#eef2f6}.quad-later{background:#f3f1ee}
.xlab{grid-column:2;display:flex;justify-content:space-between;font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);padding-top:4px}
/* area sections */
.verdict{font-size:13.2px;line-height:1.55}
.working{break-inside:avoid}
.ticks{list-style:none;padding:0;columns:2;column-gap:22px;font-size:11.4px}
.ticks li{padding-left:20px;position:relative;break-inside:avoid;margin:0 0 5px}
.ticks li:before{content:"";position:absolute;left:2px;top:4px;width:9px;height:5px;border-left:2px solid var(--good);border-bottom:2px solid var(--good);transform:rotate(-45deg)}
.fhead span{display:inline-block;background:var(--ink);color:#fff;border-radius:99px;font-size:10px;padding:0 7px;margin-left:6px;vertical-align:2px}
.finding{border:1px solid var(--line);border-left:4px solid;border-radius:8px;padding:12px 14px 10px;margin:0 0 12px;break-inside:avoid}
.sevb-critical{border-left-color:var(--crit)}.sevb-high{border-left-color:var(--high)}.sevb-medium{border-left-color:#d9a400}.sevb-low{border-left-color:var(--low)}
.finding header{display:flex;gap:10px;align-items:baseline}
.ref{font-weight:800;font-size:11px;letter-spacing:.04em;color:var(--accent);white-space:nowrap}
.finding h3{font-size:14px}
.tags{display:flex;flex-wrap:wrap;gap:5px;margin:6px 0 8px}
.fcols{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:16px}
.fcols p,.todo li{font-size:11.4px}
.todo ol{margin:2px 0 4px;padding-left:18px}
.where{margin-top:6px;font-size:10.5px}.where b{font-size:9.6px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin-right:8px}
.rule{font-size:9.8px;color:var(--muted);margin:4px 0 0;font-style:italic}
.fshot{display:grid;grid-template-columns:minmax(0,1fr) 176px;gap:16px;align-items:start}
.fshot p{font-size:11.4px}
.shot{margin:0}.shot img{display:block;max-width:176px;max-height:270px;object-fit:cover;object-position:top;
border:1px solid var(--line);border-radius:6px;margin:0 auto}
.shot figcaption{font-size:9.6px;color:var(--muted);text-align:center;margin-top:3px}
.block{margin-top:22px}
.block>h2{border-top:1px solid var(--line);padding-top:14px}
.crawl td:nth-child(2){width:58%}
.ctype{font-size:9.8px;font-weight:650}.ctype-issue{color:var(--poor)}.ctype-warning{color:var(--needs)}.ctype-opportunity{color:var(--low)}
.cols2{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:20px}
.since{break-inside:avoid;border:1px solid var(--line,#e5e7eb);border-radius:8px;padding:8px 14px;margin:10px 0 4px}
.since h3{font-size:12px;margin:6px 0 4px}.since ul{margin:0 0 6px;padding-left:16px;font-size:11.2px}.since .ticks{columns:1;padding:0}
.cols2 h3{margin:10px 0 4px}
.cols2>div,.block>table.mini{break-inside:avoid}
/* lighthouse */
.lh{border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:0 0 14px;break-inside:avoid}
.lh header{display:flex;gap:10px;align-items:center;margin-bottom:6px}
.lh-body{display:flex;gap:16px;align-items:flex-start}
.lh-main{flex:1}
.lh-rings{display:flex;gap:18px;margin-bottom:4px}
.lh-tbl td{padding:3px 6px;font-size:10.8px}
.lh-extra{margin:6px 0 0}
.lh-ring{display:flex;flex-direction:column;align-items:center;font-size:10px;color:var(--muted);gap:2px}
.lh-shot img{display:block;border:1px solid var(--line);border-radius:6px}
.lh-shot-mobile img{width:118px;max-height:250px;object-fit:cover;object-position:top}
.lh-shot-desktop img{width:190px;max-height:150px;object-fit:cover;object-position:top}
.lh-tbl td:first-child{width:62%}
.lh-sum{background:var(--soft);border-radius:6px;padding:7px 10px;font-size:11.4px;margin:6px 0 0}
/* page cards */
.pagecard{border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:0 0 14px;break-inside:avoid}
.pagecard header{border-bottom:1px solid var(--line);padding-bottom:6px;margin-bottom:6px;break-after:avoid}
.pagecard h3{font:600 14px Consolas,"Cascadia Mono",monospace;word-break:break-all}
.pagecard header p{font-size:10.4px;color:var(--muted);margin:2px 0 0}
.meta3 th{width:86px;text-transform:none;letter-spacing:0;font-size:11px;color:var(--ink);border-bottom:1px solid var(--line);vertical-align:top}
.meta3 .val{font-size:11.6px}.meta3 .meta{display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:10.2px;color:var(--muted);margin-top:2px}
.sug{margin-top:4px;font-size:11px;background:var(--good-bg);border-radius:4px;padding:3px 7px}
.pc-cols{display:grid;grid-template-columns:minmax(0,1.05fr) minmax(0,1fr);gap:16px;margin-top:8px}
.pc-cols h4{margin-top:6px}
.yn{font-size:9.8px;font-weight:650}.yn-y{color:var(--good)}.yn-n{color:var(--poor)}.yn-na{color:var(--muted)}
.outline{list-style:none;padding:0;margin:2px 0 6px;font-size:10.6px}
.outline li{margin:1px 0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.outline li span{display:inline-block;width:22px;font-size:9px;font-weight:700;color:var(--accent)}
.outline .hl2{padding-left:10px}.outline .hl3{padding-left:20px}.outline .hl4{padding-left:30px}
.outline .more{color:var(--muted);font-style:italic}
/* growth, roadmap, steps */
.growth{padding-left:20px}.growth li{margin-bottom:8px;break-inside:avoid}.growth h3{font-size:13px}.growth p{font-size:11.6px;margin:2px 0 0}
.roadmap-wrap{break-inside:avoid}
.roadmap{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.phase{border-top:4px solid var(--accent);background:var(--soft);border-radius:0 0 8px 8px;padding:10px 12px}
.phase:nth-child(2){border-top-color:#d98b0b}.phase:nth-child(3){border-top-color:#7b8a85}
.ph-k{font-size:9.6px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted);font-weight:700}
.phase ul{list-style:none;padding:0;font-size:10.6px}.phase li{margin:0 0 5px;line-height:1.35}
.steps{list-style:none;padding:0;counter-reset:s}
.steps li{counter-increment:s;position:relative;padding:0 0 10px 42px;break-inside:avoid}
.steps li:before{content:counter(s);position:absolute;left:0;top:0;width:28px;height:28px;border-radius:50%;background:var(--accent);
color:#fff;font:600 14px/28px Georgia,serif;text-align:center}
.steps p{margin:2px 0 0;font-size:11.6px}
.conclusion{margin-top:18px;border-top:2px solid var(--ink);padding-top:4px;break-inside:avoid}
.conclusion p{font:15px/1.6 Georgia,serif}
.minor td:nth-child(5){width:44%}.minor td:nth-child(3){white-space:nowrap}
.kw th{white-space:nowrap}.kw td:first-child{width:46%}
/* back cover */
.back{page:back;break-before:page;background:var(--cover);color:#fff;height:296.5mm;position:relative;overflow:hidden}
.back-in{position:absolute;left:20mm;right:20mm;bottom:26mm}
.back-t{font:500 26px Georgia,serif;margin:10px 0 14px}.back-c{color:#cfe3dc;font-size:12px;line-height:1.7}
.back-f{color:#8fa59d;font-size:10px;margin-top:22px}
/* grid and flex children may shrink below their content (long URLs, headings): nothing may widen the page */
.exec>*,.fcols>*,.fshot>*,.pc-cols>*,.cols2>*,.options>*,.mgrid>*,.roadmap>*,.kpis>*,.lh-main,.sevrow>*{min-width:0}
.tbl td{overflow-wrap:break-word}
@media print{.screen-wrap{max-width:none}}
"""


def render_html(d: dict) -> str:
    """The whole report as one self-contained HTML document (inline CSS and SVG, no scripts, no web fonts)."""
    n = 0

    def num():
        nonlocal n
        n += 1
        return n

    parts = [_cover(d), _exec(d, num()), _fix_or_rebuild(d, num()), _priorities(d, num())]
    for a in d["areas"]:
        extra = ""
        if a["key"] == "seo":
            extra = _seo_extras(d)
        elif a["key"] == "performance":
            if d["lighthouse"]:
                extra = ('<div class="block"><h2>Lighthouse results</h2><p class="small">Lab tests run with Google '
                         'Lighthouse. Scores: Good 90–100, Needs work 50–89, Poor 0–49.</p>'
                         + "".join(_lighthouse_card(c, d) for c in d["lighthouse"]) + "</div>")
            else:
                extra = ('<div class="notice"><h4>Not measured</h4><p class="small">No Lighthouse test is stored. Run '
                         f'<code>seo speed {e(d["site"]["name"])}</code> (or the Page speed screen) and make the report '
                         'again.</p></div>')
        parts.append(_area(d, a, num(), extra))
    parts.append(_pages(d, num()))
    parts.append(_growth_html(d, num()))
    parts.append(_tool_html(d, num()))
    parts.append(_scope(d, num()))
    parts.append(_appendix(d, num()))
    parts.append(_back(d))
    title = f'Website audit: {d["site"]["domain"]}'
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title>'
            f'<style>{_css(d["agency"]["color"])}</style></head><body><div class="screen-wrap">{"".join(parts)}</div>'
            f'</body></html>')


# --------------------------------------------------------------------------- files

def _footer(d: dict) -> str:
    return ('<div style="font:8px Segoe UI,Arial,sans-serif;color:#8a948f;width:100%;padding:0 14mm;'
            'display:flex;justify-content:space-between">'
            f'<span>{e(d["site"]["domain"])} · Website audit · {e(d["ref"])}</span>'
            '<span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>')


def _browser(p):
    from playwright.sync_api import Error as PwError

    from . import speed

    try:
        return p.chromium.launch()
    except PwError:
        exe = speed.chrome_path()
        if not exe:
            raise RuntimeError("No Chromium found for PDF printing (run: playwright install chromium)") from None
        return p.chromium.launch(executable_path=exe)


def shrink_images(paths: list[str], max_width: int = 900, quality: int = 72) -> dict[str, str]:
    """Screenshots as compact JPEG data URIs (resized in headless Chromium), so the PDF stays small."""
    out: dict[str, str] = {}
    paths = [p for p in dict.fromkeys(paths) if p and Path(p).exists()]
    if not paths:
        return out
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return out
    try:
        with sync_playwright() as p:
            browser = _browser(p)
            try:
                page = browser.new_page()
                for path in paths:
                    raw = Path(path).read_bytes()
                    mime = {".png": "image/png", ".webp": "image/webp"}.get(Path(path).suffix.lower(), "image/jpeg")
                    src = f"data:{mime};base64,{base64.b64encode(raw).decode()}"
                    page.set_content(f'<html><body style="margin:0"><img id="i" src="{src}" style="display:block;'
                                     f'max-width:{max_width}px;max-height:2400px"></body></html>')
                    box = page.locator("#i").bounding_box()
                    if not box or box["width"] < 2:
                        continue
                    page.set_viewport_size({"width": max(1, math.ceil(box["width"])),
                                            "height": max(1, min(2400, math.ceil(box["height"])))})
                    jpg = page.locator("#i").screenshot(type="jpeg", quality=quality)
                    out[path] = f"data:image/jpeg;base64,{base64.b64encode(jpg).decode()}"
            finally:
                browser.close()
    except Exception:  # noqa: BLE001  (fall back to embedding small originals)
        return out
    return out


def to_pdf(html_text: str, pdf_path: Path, d: dict) -> str | None:
    """Print to A4 with page numbers in the footer. Returns an error message, or None when it worked."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return 'PDF needs the render extra: pip install "seo-command-center[render]"'
    try:
        with sync_playwright() as p:
            browser = _browser(p)
            try:
                page = browser.new_page()
                page.emulate_media(media="print")
                page.set_content(html_text, wait_until="load")
                page.pdf(path=str(pdf_path), format="A4", print_background=True, prefer_css_page_size=True,
                         display_header_footer=True, header_template="<span></span>", footer_template=_footer(d),
                         margin={"top": "15mm", "bottom": "17mm", "left": "14mm", "right": "14mm"})
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001  (report it; the HTML is still there)
        return f"{type(exc).__name__}: {str(exc)[:200]}"
    return None


def save(conn: sqlite3.Connection, site, *, pdf: bool = True, folder: Path | None = None, pages_limit: int = 10,
         read_live: bool = False, transport=None, visual: bool = False, design_review: bool = False,
         reviewer: str = "claude", say=lambda m: None) -> dict:
    """Write the audit as HTML (and PDF). read_live=True first reads the key pages again for heading outlines,
    keyword tables and image sizes (the owner's own site only, politely). visual=True first makes sure there are
    phone and desktop screenshots from after the latest crawl, so the UI/UX section is never left empty.
    design_review: a designer's judgement on the screenshots, by reviewer "claude" (Claude Code, if installed) or
    "local" (a model in Ollama on this PC, free)."""
    from . import audit

    live_error = None
    visual_error = None
    reviewed_by = None
    if visual and not os.environ.get("SCC_NO_VISUAL"):
        from . import visual as visual_mod

        visual_error = visual_mod.ensure_fresh(conn, site)["error"]
        if design_review and not visual_error:
            review = design_review_by(conn, site, reviewer, say=say)
            reviewed_by = review.get("by")
            if review.get("error"):
                visual_error = f"design review: {review['error']}"
    if read_live:
        try:
            read_pages(conn, site, pages_limit=pages_limit, transport=transport)
        except Exception as exc:  # noqa: BLE001  (the report still works from the stored crawl)
            live_error = f"{type(exc).__name__}: {str(exc)[:200]}"
    d = build(conn, site, pages_limit=pages_limit)
    d["since"] = since_last(site, d)
    from . import sites as sites_mod

    hist = [h for h in (json.loads(site["config"] or "{}").get("audit_history") or [])
            if h.get("crawl_id") != d["crawl"]["id"]]  # one entry per crawl: the newest audit of it
    sites_mod.update_config(conn, site["name"], audit_history=(hist + [snapshot(d)])[-HISTORY_KEEP:])
    shots = [f["screenshot"] for f in d["findings"] if f.get("screenshot")] + \
            [c["screenshot"] for c in d["lighthouse"] if c.get("screenshot")]
    if d["agency"].get("logo"):
        shots.append(d["agency"]["logo"])
    d["embedded"] = shrink_images(shots) if shots else {}
    text = render_html(d)
    folder = folder or data_dir() / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{site['name']}-website-audit-{date.today().isoformat()}"
    html_path = folder / f"{stem}.html"
    html_path.write_text(text, encoding="utf-8")
    out = {"html_path": str(html_path), "pdf_path": None, "pdf_error": None, "html": text, "pages": None,
           "findings": len(d["findings"]), "overall": d["overall"], "live_error": live_error,
           "visual_error": visual_error, "ux_measured": d.get("ux_measured"), "reviewed_by": reviewed_by,
           "since": {k: (len(v) if isinstance(v, list) else v) for k, v in (d["since"] or {}).items()} or None}
    if pdf:
        pdf_path = folder / f"{stem}.pdf"
        err = to_pdf(text, pdf_path, d)
        out["pdf_path"] = None if err else str(pdf_path)
        out["pdf_error"] = err
        if not err:
            out["pages"] = _pdf_pages(pdf_path)
            out["pdf_bytes"] = pdf_path.stat().st_size
    audit.log(conn, "report.audit", site_id=site["id"],
              detail={"html": str(html_path), "pdf": out["pdf_path"], "findings": out["findings"]})
    return out


def design_review_by(conn: sqlite3.Connection, site, reviewer: str, *, say=lambda m: None) -> dict:
    """Run the design review with the chosen reviewer. Returns {"by": who actually reviewed or None, "error"}."""
    if reviewer == "local":
        from . import local_ai

        say("Design review by the local model (free, on this PC)")
        r = local_ai.design_review(conn, site, say=say)
        return {"by": f"local:{r['model']}" if r.get("model") and (r.get("ran") or not r.get("error")) else None,
                "error": r.get("error")}
    from . import fixer

    if not fixer.claude_path():
        return {"by": None, "error": None}  # no Claude Code: the measured UI/UX findings only, as before
    say("Design review by Claude")
    r = fixer.design_review(conn, site)
    return {"by": "claude", "error": r.get("error")}


def _pdf_pages(path: Path) -> int | None:
    """Page count from the PDF itself (Chromium writes one /Type /Page object per page)."""
    try:
        return len(re.findall(rb"/Type\s*/Page[^s]", path.read_bytes())) or None
    except OSError:
        return None


def latest_files(site) -> dict:
    """The newest audit files for a site in the reports folder."""
    folder = data_dir() / "reports"
    out = {}
    for ext in ("html", "pdf"):
        files = sorted(folder.glob(f"{site['name']}-website-audit-*.{ext}")) if folder.exists() else []
        out[ext] = str(files[-1]) if files else None
    return out
