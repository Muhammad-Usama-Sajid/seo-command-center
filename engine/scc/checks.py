"""Audit checks over a stored crawl. Findings become rows in `issues`.

Re-running the audit is idempotent: an issue that is still present keeps its id and
first_seen; one that is gone gets resolved_at; a new one is inserted.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from . import audit, content
from . import schema_rules as rules
from .config import utcnow
from .crawler import site_key

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}

TITLE_MAX, TITLE_MIN = 60, 10
TITLE_SHORT = 30
DESC_MAX, DESC_MIN = 160, 50
THIN_WORDS = 200
# Pages where visitors decide: services, prices, products, booking.
# money pages; "/book" only as a booking page (/book, /book-now), not /book/<id> or /book-series (a catalogue of books)
MONEY_PATH = re.compile(r"/(services?|pricing|prices|plans|products?|solutions|hire|booking|quote|shop|store)(/|$|-)"
                        r"|/book(-now|-online|-an?-[a-z-]+|-appointment)?/?$", re.I)
DEEP_CLICKS = 3
SLOW_MS = 1500
HARD_GRADE = 11  # Flesch-Kincaid grade from which a service page is hard work for visitors
VERY_SLOW_MS = 8000  # the whole page takes this long to arrive: visitors leave, speed tests give up
SITE_SCHEMA_TYPES = rules.ENTITY_TYPES | {"WebSite"}
# Lighthouse accessibility audits -> issue codes (anything else becomes a11y_other).
A11Y_CODES = {"color-contrast": "a11y_contrast", "target-size": "a11y_tap_targets", "bypass": "a11y_skip_link",
              "link-name": "a11y_link_name", "button-name": "a11y_button_name", "image-alt": "a11y_image_alt",
              "input-image-alt": "a11y_image_alt", "role-img-alt": "a11y_image_alt", "heading-order": "a11y_heading_order",
              "label": "a11y_form_labels", "select-name": "a11y_form_labels", "form-field-multiple-labels": "a11y_form_labels",
              "html-has-lang": "a11y_page_language", "html-lang-valid": "a11y_page_language"}
MENU_MAX = 7
THIN_TEMPLATE_WORDS = 100


@dataclass(frozen=True)
class Check:
    code: str
    discipline: str
    severity: str
    title: str
    fix: str


CHECKS = [
    # --- technical
    Check("https_missing", "technical", "high", "Site is not served over HTTPS",
          "Install a TLS certificate and 301-redirect every http:// URL to https://."),
    Check("robots_unreachable", "technical", "high", "robots.txt errors or times out",
          "Google pauses crawling when robots.txt returns 5xx or times out. Fix the server so /robots.txt returns 200 (or 404)."),
    Check("robots_missing", "technical", "low", "No robots.txt",
          "Add /robots.txt with your sitemap URL (Sitemap: https://.../sitemap.xml)."),
    Check("sitemap_missing", "technical", "medium", "No XML sitemap found",
          "Publish /sitemap.xml listing every indexable URL and reference it in robots.txt."),
    Check("fetch_error", "technical", "high", "URL could not be fetched",
          "Check DNS, TLS and server timeouts for this URL."),
    Check("broken_page", "technical", "high", "URL returns 4xx",
          "Restore the page, or 301-redirect it to the closest live page and update links to it."),
    Check("server_error", "technical", "high", "URL returns 5xx",
          "Fix the server error; persistent 5xx gets pages dropped from the index."),
    Check("broken_internal_link", "technical", "medium", "Internal link to a broken URL",
          "Point the link at a live page or remove it."),
    Check("redirect_chain", "technical", "medium", "Redirect chain (more than one hop)",
          "Redirect straight to the final URL in one hop."),
    Check("link_to_redirect", "technical", "low", "Internal link goes through a redirect",
          "Update the link to point at the final URL."),
    Check("sitemap_lists_redirect", "technical", "medium", "Sitemap lists a redirecting URL",
          "List only final, 200-status URLs in the sitemap."),
    Check("sitemap_lists_error", "technical", "high", "Sitemap lists a broken URL",
          "Remove the URL from the sitemap or fix the page."),
    Check("noindex_in_sitemap", "technical", "high", "Sitemap lists a noindex page",
          "Either remove noindex (if the page should rank) or drop it from the sitemap."),
    Check("canonical_elsewhere_in_sitemap", "technical", "medium", "Sitemap lists a page canonicalised elsewhere",
          "List the canonical URL in the sitemap instead."),
    Check("canonical_to_bad_url", "technical", "high", "Canonical points to a redirect or error",
          "Point the canonical at a live 200 URL (usually the page itself)."),
    Check("canonical_missing", "technical", "low", "No canonical tag",
          "Add <link rel=\"canonical\" href=\"...\"> pointing at the page's preferred URL."),
    Check("not_in_sitemap", "technical", "low", "Indexable page missing from sitemap",
          "Add the URL to the XML sitemap."),
    Check("hreflang_no_self", "technical", "low", "hreflang set without a self-reference",
          "Each hreflang group must include the page itself."),
    Check("mixed_content", "technical", "medium", "HTTPS page loads http:// resources",
          "Load images, scripts and styles over https://."),
    Check("missing_lang", "technical", "low", "<html> has no lang attribute",
          "Add lang, e.g. <html lang=\"en\">."),
    Check("missing_viewport", "technical", "medium", "No mobile viewport meta tag",
          "Add <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">."),
    # --- performance
    Check("slow_response", "performance", "low", f"Slow server response (> {SLOW_MS} ms)",
          "Check hosting, caching and server-side rendering time. Run PageSpeed Insights for full Core Web Vitals."),
    Check("very_slow_response", "performance", "high", f"The server takes over {VERY_SLOW_MS // 1000} s to send the page",
          "Visitors see a blank screen for that long and speed tests give up. Check the hosting (CPU, memory), "
          "page caching, and slow database or API calls during server-side rendering."),
    Check("speed_score_low", "performance", "medium", "Low performance score (under 50, mobile)",
          "Work through the page's speed opportunities (seo speed / the Speed screen): images, unused JavaScript, render-blocking files."),
    Check("cwv_lcp_poor", "performance", "medium", "Largest Contentful Paint over 4 s",
          "Make the main image or heading appear sooner: compress and preload the hero image, cut render-blocking CSS/JS, faster hosting."),
    Check("cwv_lcp_slow", "performance", "low", "Largest Contentful Paint 2.5-4 s (needs improvement)",
          "Compress and preload the largest image; reduce render-blocking resources."),
    Check("cwv_cls_poor", "performance", "medium", "Layout shift (CLS) over 0.25",
          "Give images, videos, ads and embeds fixed width/height; avoid inserting content above what is already shown."),
    Check("cwv_cls_high", "performance", "low", "Layout shift (CLS) 0.1-0.25 (needs improvement)",
          "Reserve space for images and late-loading elements."),
    Check("cwv_inp_poor", "performance", "medium", "Slow response to clicks (INP over 500 ms, real visitors)",
          "Break up long JavaScript tasks, remove heavy third-party scripts, defer non-essential code."),
    Check("cwv_tbt_high", "performance", "low", "JavaScript blocks the page (Total Blocking Time over 600 ms)",
          "Remove or defer unused JavaScript and heavy third-party scripts."),
    Check("page_too_heavy", "performance", "low", "Page weighs more than 3 MB",
          "Compress images (WebP/AVIF), lazy-load below-the-fold media, drop unused scripts and fonts."),
    # --- on-page
    Check("missing_title", "on_page", "high", "Missing <title>",
          "Write a unique title (~50-60 chars) with the page's main topic first."),
    Check("title_too_long", "on_page", "low", f"Title longer than {TITLE_MAX} characters",
          "Shorten it so search results do not cut it off."),
    Check("title_too_short", "on_page", "low", f"Title shorter than {TITLE_MIN} characters",
          "Make it descriptive: topic plus a differentiator or brand."),
    Check("duplicate_title", "on_page", "medium", "Title used on several pages",
          "Give each page a unique title that matches its own intent."),
    Check("missing_meta_description", "on_page", "medium", "Missing meta description",
          "Write a 120-160 character summary that sells the click."),
    Check("meta_description_too_long", "on_page", "low", f"Meta description longer than {DESC_MAX} characters",
          "Trim it; Google truncates long descriptions."),
    Check("meta_description_too_short", "on_page", "low", f"Meta description shorter than {DESC_MIN} characters",
          "Expand it into a useful summary."),
    Check("duplicate_meta_description", "on_page", "low", "Meta description used on several pages",
          "Write a unique description per page."),
    Check("missing_h1", "on_page", "medium", "No H1 heading",
          "Add one H1 that states the page's main topic."),
    Check("multiple_h1", "on_page", "low", "More than one H1",
          "Keep one H1; turn the rest into H2s."),
    Check("thin_content", "on_page", "low", f"Fewer than {THIN_WORDS} words",
          "Expand with genuinely useful content, merge it into a related page, or noindex it."),
    Check("images_missing_alt", "on_page", "low", "Images without alt attribute",
          "Add descriptive alt text (alt=\"\" for purely decorative images)."),
    Check("missing_open_graph", "on_page", "low", "Missing Open Graph tags",
          "Add og:title, og:description and og:image so shares look right."),
    # --- structured data
    Check("invalid_jsonld", "schema", "high", "JSON-LD block does not parse",
          "Fix the JSON syntax; invalid blocks are ignored by search engines."),
    Check("homepage_no_entity_schema", "schema", "medium", "Homepage has no Organization/WebSite schema",
          "Add Organization (or LocalBusiness/Person) and WebSite JSON-LD to the homepage."),
    # --- internal linking
    Check("orphan_page", "internal_linking", "medium", "Orphan page (in sitemap, no internal links)",
          "Link to it from at least one relevant page, or remove it if obsolete."),
    Check("deep_page", "internal_linking", "low", f"More than {DEEP_CLICKS} clicks from the homepage",
          "Link it from a hub or category page closer to the homepage."),
    # --- GEO / AI search
    Check("ai_search_bot_blocked", "geo", "medium", "robots.txt blocks an AI search crawler",
          "This bot fetches pages to cite them in AI answers. Allow it unless blocking is deliberate."),
    Check("ai_training_bot_blocked", "geo", "low", "robots.txt blocks an AI training crawler",
          "Your choice, not an error. Blocking a training crawler (GPTBot, ClaudeBot, Google-Extended) does not remove you "
          "from AI search answers; those use separate search crawlers."),
    Check("llms_txt_missing", "geo", "low", "No /llms.txt (documentation site)",
          "Optional for documentation sites: coding agents read /llms.txt. Google says it doesn't use it, and AI search "
          "engines rarely request it, so it is not suggested for other sites."),
    *[Check(*c) for c in (
        # --- technical (extended)
        ("noindex_homepage", "technical", "high", "Homepage is set to noindex",
         "Remove noindex from the homepage unless the whole site should stay out of Google."),
        ("robots_blocks_site", "technical", "high", "robots.txt blocks Google from the whole site",
         "Remove 'Disallow: /' for Googlebot (or *) unless the site is meant to be private."),
        ("soft_404", "technical", "high", "Missing pages return 200 instead of 404",
         "Make unknown URLs return HTTP 404 (or 410). Otherwise Google indexes empty 'not found' pages."),
        ("duplicate_host", "technical", "medium", "www and non-www versions both load",
         "301-redirect one host to the other so Google sees one site, not two copies."),
        ("http_not_redirected", "technical", "high", "http:// version does not redirect to https://",
         "301-redirect every http:// URL to its https:// version."),
        ("robots_no_sitemap", "technical", "low", "robots.txt does not list the sitemap",
         "Add a line 'Sitemap: https://your-site/sitemap.xml' to robots.txt."),
        ("multiple_canonicals", "technical", "high", "More than one canonical tag",
         "Keep exactly one rel=canonical; with several, Google may ignore all of them."),
        ("canonical_relative", "technical", "low", "Canonical uses a relative URL",
         "Use the full absolute URL (https://...) in rel=canonical."),
        ("canonical_cross_domain", "technical", "medium", "Canonical points to another domain",
         "Only do this for syndicated copies. Otherwise point the canonical at this page."),
        ("multiple_title_tags", "technical", "medium", "More than one <title> tag",
         "Keep one <title> in the <head>; themes and plugins sometimes add a second."),
        ("multiple_meta_descriptions", "technical", "low", "More than one meta description",
         "Keep one meta description; remove the duplicate from the theme or plugin."),
        ("meta_refresh", "technical", "medium", "Page uses a meta refresh redirect",
         "Use a server-side 301 redirect instead of <meta http-equiv=\"refresh\">."),
        ("missing_charset", "technical", "low", "No character encoding declared",
         "Add <meta charset=\"utf-8\"> as the first tag in <head>."),
        ("missing_doctype", "technical", "low", "No <!DOCTYPE html>",
         "Start the page with <!DOCTYPE html> so browsers use standards mode."),
        ("uses_plugins", "technical", "medium", "Page uses Flash/object/embed plugins",
         "Replace plugin content with HTML5 video, images or text; browsers and Google do not run plugins."),
        ("temporary_redirect", "technical", "low", "Internal URL uses a temporary (302/307) redirect",
         "Use 301 for permanent moves so link value passes to the new URL."),
        ("url_uppercase", "technical", "low", "URL contains capital letters",
         "Use lower-case URLs; mixed case creates duplicate addresses on most servers."),
        ("url_underscores", "technical", "low", "URL uses underscores",
         "Use hyphens between words (web-design, not web_design)."),
        ("url_too_long", "technical", "low", "URL longer than 115 characters",
         "Shorten the URL to the few words that describe the page."),
        ("url_parameters", "technical", "low", "Indexable URL with query parameters",
         "Give important pages clean URLs, or canonicalise parameter versions to the clean one."),
        ("url_double_slash", "technical", "low", "URL contains a double slash",
         "Fix the link or route that produces '//' in the path."),
        ("url_non_ascii", "technical", "low", "URL contains spaces or non-ASCII characters",
         "Use plain lower-case letters, numbers and hyphens in URLs."),
        ("hreflang_invalid_code", "technical", "medium", "hreflang uses an invalid language/region code",
         "Use ISO 639-1 language codes with optional ISO 3166-1 region, e.g. en, en-gb, de-at, x-default."),
        ("hreflang_no_x_default", "technical", "low", "hreflang set without x-default",
         "Add an x-default alternate pointing at the page for all other languages."),
        ("hreflang_to_bad_url", "technical", "medium", "hreflang points to a broken, redirecting or noindex URL",
         "Point every hreflang alternate at a live, indexable 200 URL."),
        ("noindex_linked", "technical", "low", "noindex page receives many internal links",
         "Link to indexable pages instead, or reconsider whether this page should be noindex."),
        ("link_to_canonicalised", "technical", "low", "Internal link points to a non-canonical URL",
         "Link straight to the canonical URL."),
        ("duplicate_content", "on_page", "medium", "Duplicate pages: the same content on several URLs",
         "Keep one version: 301-redirect or canonicalise the copies to it. Short pages count too: two booking pages "
         "with the same heading, text and form split visits and links between them."),
        ("near_duplicate_content", "on_page", "low", "Near-duplicate content: the page's own text is almost the same as another page",
         "Make each page clearly different (its own facts, examples, local details), or merge them and 301-redirect "
         "or canonicalise the weaker one. Menus and footers are ignored in this comparison."),
        ("page_nofollow", "technical", "medium", "Indexable page has meta robots nofollow",
         "Remove nofollow so Google follows this page's links (unless deliberate)."),
        ("javascript_links", "technical", "low", "Links that only work with JavaScript (href=\"javascript:\")",
         "Use real <a href=\"/url\"> links so crawlers can follow them."),
        ("uncrawlable_links", "technical", "low", "Links crawlers can't follow (onclick or href on a button/div)",
         "Make each one a real <a href=\"/url\"> link (style it like a button if needed). Google and AI crawlers only "
         "follow <a href> links."),
        ("http_internal_links", "technical", "medium", "HTTPS page links to http:// versions of the site",
         "Update internal links to the https:// URLs."),
        ("viewport_blocks_zoom", "technical", "medium", "Viewport stops people zooming",
         "Remove user-scalable=no and maximum-scale=1: it fails accessibility and mobile usability."),
        ("viewport_fixed_width", "technical", "medium", "Viewport uses a fixed width",
         "Use width=device-width so the page fits phones."),
        ("favicon_missing", "technical", "low", "No favicon",
         "Add <link rel=\"icon\" href=\"/favicon.ico\">: Google shows it next to your result."),
        # --- security
        ("insecure_form", "security", "high", "Form sends data over http://",
         "Point the form's action at an https:// URL."),
        ("email_spf_missing", "security", "medium", "Email from the domain has no SPF record",
         "Add one SPF TXT record listing every service that sends your email, e.g. 'v=spf1 include:_spf.google.com ~all'."),
        ("email_spf_invalid", "security", "medium", "The domain's SPF record is broken or allows anyone",
         "Keep exactly one 'v=spf1' TXT record, and end it with ~all or -all (never +all)."),
        ("old_urls_lost", "technical", "low", "Old addresses now lead to a missing page",
         "Addresses the Web Archive saw on the site now answer 404 with no redirect, so links from other sites and old "
         "bookmarks end on an error page. Redirect each one (301) to its closest current page: run `seo lost-urls "
         "<site> --propose`, or use Site audit → Old addresses."),
        ("email_dmarc_missing", "security", "medium", "Email from the domain has no DMARC policy",
         "Add a TXT record at _dmarc.<domain>: start with 'v=DMARC1; p=none; rua=mailto:you@yourdomain' and move to "
         "p=quarantine once reports look clean."),
        ("email_dmarc_monitoring", "security", "low", "DMARC only monitors (p=none)",
         "After checking the DMARC reports, change p=none to p=quarantine (then p=reject), so forged mail is stopped."),
        ("wp_core_outdated", "security", "medium", "WordPress itself is not up to date",
         "Update WordPress (Dashboard → Updates) after a backup, and turn on automatic updates for minor releases."),
        ("wp_plugins_outdated", "security", "medium", "WordPress plugins are not up to date",
         "Update the listed plugins (Plugins → Update available) after a backup; remove plugins you no longer use."),
        ("cookie_check_redirect", "technical", "low", "Visitors without cookies are sent round a cookie check first",
         "Make sure Google and the AI search crawlers get each page directly: check a few addresses with Search "
         "Console's URL Inspection (live test). If they are redirected too, let crawlers through without the check."),
        ("hsts_missing", "security", "low", "No HSTS header (Strict-Transport-Security)",
         "Send 'Strict-Transport-Security: max-age=31536000' so browsers always use HTTPS."),
        ("nosniff_missing", "security", "low", "No X-Content-Type-Options header",
         "Send 'X-Content-Type-Options: nosniff'."),
        ("clickjack_protection_missing", "security", "low", "No clickjacking protection",
         "Send 'X-Frame-Options: SAMEORIGIN' or a CSP frame-ancestors rule."),
        ("csp_missing", "security", "low", "No Content-Security-Policy header",
         "Add a Content-Security-Policy to limit where scripts can load from."),
        # --- performance (from the HTML)
        ("no_compression", "performance", "medium", "HTML is not compressed (gzip/brotli)",
         "Turn on gzip or brotli compression on the server or CDN."),
        ("render_blocking_scripts", "performance", "low", "Scripts in <head> block rendering",
         "Add defer (or async) to scripts in <head>, or move them to the end of <body>."),
        ("too_many_scripts", "performance", "low", "More than 25 external scripts",
         "Remove unused plugins and third-party tags; bundle what remains."),
        ("too_many_stylesheets", "performance", "low", "More than 10 stylesheets",
         "Combine stylesheets and remove unused ones."),
        ("large_inline_scripts", "performance", "low", "Over 100 KB of inline JavaScript",
         "Move large inline scripts into cached external files."),
        ("large_inline_css", "performance", "low", "Over 50 KB of inline CSS",
         "Inline only critical CSS; load the rest from a cached file."),
        ("large_html", "performance", "low", "HTML over 500 KB",
         "Trim the HTML: remove inline data blobs, huge menus and unused markup."),
        ("images_missing_dimensions", "performance", "low", "Images without width and height",
         "Set width and height on images so the page does not jump while loading (CLS)."),
        ("images_not_lazy", "performance", "low", "Images further down the page are not lazy-loaded",
         "Add loading=\"lazy\" to images below the first screen."),
        ("speed_not_tested", "performance", "low", "No speed test yet",
         "Run a speed test (Page speed screen or seo speed) to measure Core Web Vitals."),
        # --- on-page (extended)
        ("template_leftovers", "conversion", "high", "Template text left on the live site",
         "Replace the site builder's sample text with your own: instructions meant for you (\"Let people know what to "
         "reach out about\"), fake phone numbers like (555) 555-5555 and empty store or blog lists. Visitors see them "
         "and conclude the business is not real or not cared for."),
        ("lorem_ipsum", "on_page", "high", "Placeholder text (lorem ipsum) on the page",
         "Replace placeholder text with real content before Google indexes it."),
        ("h1_too_long", "on_page", "low", "H1 longer than 70 characters",
         "Shorten the H1 to the page's main topic."),
        ("heading_level_skipped", "on_page", "low", "Heading levels skip (e.g. H1 to H3)",
         "Use headings in order (H1, H2, H3) so structure is clear to readers, screen readers and AI."),
        ("empty_heading", "on_page", "low", "Empty heading tag",
         "Remove the empty heading or give it text."),
        ("no_subheadings", "on_page", "low", "Long page without H2 subheadings",
         "Break long text into sections with descriptive H2s."),
        ("title_keyword_stuffing", "on_page", "medium", "Title repeats the same word 3+ times",
         "Write the title for people: say each thing once."),
        ("meta_keywords", "on_page", "low", "Meta keywords tag present",
         "Remove it: search engines ignore it and it shows competitors your targets."),
        ("low_text_ratio", "on_page", "low", "Very little text compared with code (under 10%)",
         "Add useful visible content or reduce code bloat."),
        ("description_same_as_title", "on_page", "low", "Meta description repeats the title",
         "Write a description that adds information beyond the title."),
        ("duplicate_h1", "on_page", "low", "H1 used on several pages",
         "Give each page an H1 that states its own topic."),
        ("empty_links", "on_page", "medium", "Links without text or an accessible name (often icon links)",
         "Give every link visible text. For icon links (social media, cart, search) add an aria-label such as "
         "aria-label=\"Instagram\", or a <title> inside the SVG; screen readers and Google read that name."),
        ("generic_anchor_text", "on_page", "low", "Links with generic text (\"click here\", \"read more\")",
         "Use descriptive link text that says where the link goes."),
        ("too_many_links", "on_page", "low", "More than 300 links on the page",
         "Trim menus and link lists; too many links dilute each one."),
        ("image_alt_too_long", "on_page", "low", "Image alt text over 125 characters",
         "Keep alt text short and descriptive; screen readers read it all."),
        ("image_camera_filename", "on_page", "low", "Image file names like IMG_1234.jpg",
         "Rename images to describe what they show (blue-office-chair.jpg)."),
        ("image_empty_src", "on_page", "medium", "Image with an empty src",
         "Remove the tag or give it a real image URL."),
        ("og_image_relative", "on_page", "low", "og:image uses a relative URL",
         "Use the full absolute URL for og:image; social networks need it."),
        ("twitter_card_missing", "on_page", "low", "No twitter:card tag",
         "Add <meta name=\"twitter:card\" content=\"summary_large_image\">."),
        # --- structured data (extended)
        ("schema_missing_required", "schema", "medium", "Structured data is missing required fields",
         "Add the missing fields; without them Google cannot show the rich result."),
        ("schema_missing_recommended", "schema", "low", "Structured data is missing recommended fields",
         "Add the recommended fields for richer results and better AI understanding."),
        ("schema_no_context", "schema", "medium", "JSON-LD without a schema.org @context",
         "Add \"@context\": \"https://schema.org\" to each JSON-LD block."),
        ("schema_deprecated", "schema", "medium", "Uses the retired data-vocabulary.org markup",
         "Switch to schema.org markup."),
        ("article_no_schema", "schema", "low", "Article without Article/BlogPosting schema",
         "Add BlogPosting JSON-LD with headline, author, datePublished, dateModified and image."),
        ("breadcrumb_missing", "schema", "low", "Deeper page without BreadcrumbList schema",
         "Add BreadcrumbList JSON-LD (and visible breadcrumbs) on pages two or more levels deep."),
        ("website_schema_missing", "schema", "low", "Homepage has no WebSite schema",
         "Add WebSite JSON-LD (name, url) next to Organization on the homepage."),
        ("org_no_logo", "schema", "low", "Organization schema without a logo",
         "Add a logo URL to the Organization JSON-LD."),
        # --- AEO: answers for featured snippets and AI answers
        ("no_question_headings", "aeo", "low", "Long page without question-style headings",
         "Add H2/H3 headings phrased the way people ask (\"How much does a website cost?\")."),
        ("questions_not_answered", "aeo", "low", "Question headings not followed by a short direct answer",
         "Answer each question in the first 40-60 words under its heading, then explain."),
        ("no_summary", "aeo", "low", "Long article without a summary or definition up front",
         "Open with a 2-3 sentence answer or 'Key takeaways' list; AI answers quote these."),
        ("no_lists_or_tables", "aeo", "low", "Long article without any list or table",
         "Use lists for steps and options, and tables for comparisons; they are easy to quote."),
        ("long_paragraphs", "aeo", "low", "Paragraphs over 150 words",
         "Split long paragraphs: one idea each, 2-4 sentences."),
        ("howto_no_steps", "aeo", "low", "\"How to\" page without numbered steps",
         "Put the steps in an ordered list (<ol>)."),
        ("faq_no_schema", "aeo", "low", "FAQ section without FAQPage schema",
         "Optional. Google stopped showing FAQ rich results for all sites on 7 May 2026, and adding schema did not raise "
         "AI citations in Ahrefs' 2026 test. Keep the questions and answers visible on the page; that is what counts."),
        # --- GEO: being cited by AI search
        ("noai_meta", "geo", "low", "Page opts out of AI use (noai / noimageai)",
         "A business choice: it can keep the page out of AI answers. Remove it if you want AI visibility."),
        ("llms_txt_invalid", "geo", "low", "llms.txt has no title or no links",
         "Start llms.txt with '# Site name', a one-line summary, then Markdown links to key pages."),
        ("entity_no_sameas", "geo", "low", "Organization/Person schema without sameAs links",
         "Add sameAs links to your official profiles (LinkedIn, Google Business Profile, Wikidata) so search engines can "
         "connect them. No study shows it gets you cited by AI; it keeps your identity consistent."),
        ("no_statistics", "geo", "low", "Long article without numbers or statistics",
         "Add specific, measurable facts with sources. Microsoft's AI-answer guidance asks for them; tests of the effect "
         "were simulated and helped lower-ranked pages most."),
        ("no_citations", "geo", "low", "Long article without links to sources",
         "Link to the sources behind your claims: it builds trust with readers, and quoting sources helped in AI-answer "
         "experiments (simulated)."),
        # --- E-E-A-T: experience, expertise, authority, trust
        ("no_author", "eeat", "medium", "Article without an author",
         "Show who wrote it (name, short bio, link to an author page) and add author to the schema."),
        ("no_date", "eeat", "low", "Article without a published or updated date",
         "Show the publish/update date and add datePublished/dateModified to the schema."),
        ("stale_content", "eeat", "low", "Article not updated in over 2 years",
         "Review it: refresh facts, examples and the dateModified, or merge/retire it."),
        ("no_about_page", "eeat", "medium", "No About page found",
         "Add an About page: who you are, experience, team. It is a basic trust signal."),
        ("no_contact_page", "eeat", "medium", "No Contact page found",
         "Add a Contact page with real ways to reach you."),
        ("no_privacy_page", "eeat", "low", "No privacy policy found",
         "Publish a privacy policy and link it in the footer (needed for forms and analytics)."),
        ("no_contact_details", "eeat", "low", "No phone, email or address on the homepage",
         "Show at least one contact detail (tel:, mailto: link or <address>) in the footer."),
        ("outdated_copyright", "eeat", "low", "Copyright year in the footer is out of date",
         "Update the year (or generate it automatically); an old year suggests a neglected site."),
        ("third_party_heavy", "performance", "low", "Third-party scripts slow the page (chat, tracking, widgets)",
         "Remove widgets and tags you no longer use, load chat and review widgets only where they are needed or after a "
         "click, and keep one Google tag instead of several."),
        ("no_imprint", "eeat", "medium", "No Impressum (legal notice) found",
         "German and Austrian business sites must link an Impressum from every page (name, address, contact, register "
         "and VAT number). Add the page and a footer link called 'Impressum'."),
        ("no_accessibility_statement", "eeat", "low", "No accessibility statement found",
         "Under the European Accessibility Act (from June 2025) businesses that sell to EU consumers must say how their "
         "service meets the accessibility rules; micro-enterprises are exempt. Publish an accessibility statement and "
         "link it in the footer."),
        ("no_terms_page", "eeat", "low", "No terms of service page found",
         "If you sell services or take orders, publish terms and link them in the footer."),
        ("ai_bot_firewall_blocked", "geo", "high", "Firewall or CDN blocks an AI crawler that robots.txt allows",
         "Your server answers this AI bot with an error although robots.txt allows it. Check Cloudflare/WAF "
         "'block AI bots' or bot-fight settings and allow the AI search crawlers you want to be cited by."),
        ("bing_blocked", "geo", "medium", "robots.txt blocks Bingbot",
         "Allow Bingbot: Bing's index also feeds Microsoft Copilot and ChatGPT search."),
        ("comparison_no_table", "aeo", "low", "Comparison page (best / vs / alternatives) without a comparison table",
         "Add a table: the options as rows, what buyers compare (price, features, fit) as columns. Google AI "
         "Overviews and chat assistants reuse tables when they answer comparison questions."),
        ("no_methodology", "eeat", "low", "Comparison page without a 'how we chose' section",
         "Add a short methodology section: what you compared, how you tested or scored it, and when. It shows "
         "first-hand experience, which both Google and AI assistants look for."),
        ("author_no_profile", "eeat", "low", "Article author without a profile link",
         "Link the author's name to an author or team page with their role, experience and social profiles "
         "(and use Person schema with sameAs)."),
        ("no_cta", "conversion", "medium", "Money page without a call to action",
         "Add a clear next step in the page itself (not only the menu): book a call, get a quote, buy, or a form. "
         "Match it to the visitor's intent: comparison readers are close to buying."),
        ("few_ctas", "conversion", "low", "Long article with at most one call to action",
         "Add calls to action near the top, in the middle and at the end, each matching the reader's stage "
         "(a guide or checklist for learners, a call or quote for buyers)."),
        ("hard_to_read", "conversion", "low", "Key page is hard to read (school grade 11 or higher)",
         "Visitors skim service and pricing pages. Long sentences and long words make them work too hard to see what "
         "you offer: aim for about grade 8 (sentences around 15-20 words, everyday words). This is for visitors, not a "
         "Google ranking factor."),
        ("no_social_proof", "conversion", "low", "Homepage or money page without testimonials or reviews",
         "Show real testimonials, review ratings, client logos or a short case result near the calls to action. "
         "Review markup (AggregateRating) can also show stars in search results."),
        ("no_cache_headers", "performance", "low", "Homepage has no Cache-Control header",
         "Set Cache-Control so browsers and CDNs can reuse responses (short for HTML, long for assets)."),
        ("too_many_iframes", "performance", "low", "More than 5 iframes on the page",
         "Embed fewer widgets, or load them only when clicked (facades for videos and maps)."),
        # --- internal linking (extended)
        ("internal_nofollow", "internal_linking", "medium", "nofollow on internal links",
         "Remove rel=nofollow from links to your own pages."),
        ("dead_end_page", "internal_linking", "low", "Page links to no other internal page",
         "Add links to related pages, a parent page or a next step."),
        ("weak_internal_links", "internal_linking", "low", "Only one internal link points here",
         "Link to this page from more related pages."),
        ("homepage_few_links", "internal_linking", "medium", "Homepage links to fewer than 3 pages",
         "Link the homepage to your main sections and most important pages."),
        ("html_over_2mb", "technical", "high", "Page HTML is over 2 MB: Googlebot stops reading",
         "Googlebot reads only the first 2 MB of HTML (Search Central, Mar 2026); anything later is ignored. Move the "
         "title, canonical, robots tag and structured data to the top and shrink inline code or data."),
        ("snippet_blocked", "aeo", "medium", "Page forbids snippets (nosnippet)",
         "nosnippet also keeps the page out of Google's AI Overviews and AI Mode, and limits Bing's AI answers. Remove "
         "it unless hiding the text is deliberate."),
        ("max_snippet_tiny", "aeo", "low", "max-snippet is very short",
         "A max-snippet under 50 characters leaves search and AI answers almost nothing to show or quote."),
        ("main_content_nosnippet", "aeo", "medium", "Main content is marked data-nosnippet",
         "Text inside data-nosnippet is not used for snippets or AI answers. Keep it for boilerplate only."),
        ("content_signal_no_ai", "geo", "medium", "robots.txt Content-Signal tells AI not to use your pages",
         "Content-Signal: ai-input=no (or search=no) asks AI answer engines not to use your content. Fine if deliberate; "
         "otherwise change it to yes."),
        ("back_button_hijack", "technical", "medium", "Page may trap the back button",
         "Scripts that add history entries and redirect when the visitor presses back break Google's spam policies "
         "(back button hijacking, enforced since June 2026). Check the scripts on this page."),
        ("sitemap_lastmod_fake", "technical", "low", "Every sitemap lastmod is the same date",
         "lastmod should be the date the page's content really changed. Bing and Google ignore or distrust lastmod when "
         "every URL gets the same date."),
        ("self_serving_reviews", "schema", "low", "The business marks up reviews of itself",
         "Google shows no review stars for reviews a business publishes about itself, and since July 2026 fake or "
         "undisclosed incentivized reviews break its review rules. Keep testimonials as plain text."),
        ("og_image_broken", "on_page", "medium", "Share image (og:image) does not load",
         "When the page is shared on Facebook, LinkedIn, WhatsApp or X, no picture appears. Point og:image at an image "
         "that loads (status 200), as a full https:// address."),
        ("og_image_small", "on_page", "low", "Share image is too small for a large preview",
         "Social sites show a large preview card only for images of at least 600×315 px; smaller or square ones become "
         "a small thumbnail. Use a 1200×630 px image (1.91:1), and give og:image:width/height its real size."),
        ("og_image_heavy", "on_page", "low", "Share image is over 5 MB",
         "X does not show share images over 5 MB, and large files load slowly when a link is shared. Save it as a JPEG "
         "or WebP of 1200×630 px, under 1 MB."),
        ("og_image_logo", "on_page", "low", "Share image is a logo",
         "Google and social sites use og:image as the page thumbnail; a logo or text-heavy image works poorly. Use a real "
         "photo or illustration of the page's subject."),
        ("canonical_in_body", "technical", "medium", "Canonical tag sits in the page body",
         "Move <link rel=\"canonical\"> into <head>: Google ignores a canonical placed in the body."),
        ("robots_txt_too_big", "technical", "medium", "robots.txt is over 500 KB",
         "Google reads only the first 500 KiB of robots.txt; rules after that are ignored. Shorten it."),
        ("hidden_ai_text", "geo", "high", "Hidden text addressed to AI assistants",
         "Remove it. Text hidden from people but written to ChatGPT, Claude and others is treated as spam, and "
         "often means the site was hacked: check who added it."),
        ("ai_crawl_delay", "geo", "low", "robots.txt slows an AI search crawler down (Crawl-delay over 5 s)",
         "A long Crawl-delay means AI search sees few of your pages. Lower or remove it for the crawlers you want."),
        ("unnamed_buttons", "technical", "low", "Buttons without a name",
         "Give every button visible text or an aria-label: screen readers and AI agents can't tell what it does."),
        ("dev_address", "technical", "high", "Links or tags point to a development or preview address",
         "Replace localhost, staging and preview addresses with your real domain (check the site's base URL "
         "setting in your site builder or CMS), then rebuild. Visitors and Google cannot reach those addresses."),
        # --- business details, brand and trust
        ("nap_mismatch", "local", "high", "Business address or phone differs between places on the site",
         "Use one exact address and phone number everywhere: the structured data (JSON-LD), the footer, the contact "
         "page and your Google Business Profile. When they disagree, Google and map apps trust the listing less. "
         "The detail lists each place and what it says."),
        ("schema_empty_values", "schema", "medium", "Structured data has empty values",
         "Fill in the empty fields listed, or remove them. Site builders write them when the matching setting is "
         "blank (on Squarespace: Settings > Business information); on a custom build, fix the template that writes them."),
        ("schema_name_mismatch", "schema", "high", "Structured data names a different business",
         "Correct the business name in the structured data so it matches the brand the site uses. On Squarespace "
         "it comes from Settings > Business information; on WordPress, from the SEO plugin's organisation settings."),
        ("site_name_not_brand", "schema", "low", "Site name is a keyword phrase, not the business name",
         "Set the site name (WebSite schema name and og:site_name; on most builders the 'site title' setting) to "
         "the business name. Google shows it above your results as the site name."),
        ("title_under_30", "on_page", "low", "Title shorter than 30 characters",
         "Use the space: the page topic plus a detail that earns the click (type, place, brand), about 50-60 "
         "characters."),
        ("title_suffix_not_brand", "on_page", "low", "Titles end with a phrase that is not the business name",
         "End titles with the business name ('Pricing | Your Business') or drop the ending. A keyword phrase repeated "
         "on every title wastes space and reads like stuffing."),
        ("thin_template_pages_dominate", "technical", "high", "Most of the sitemap is thin pages from one template",
         "Keep these pages out of Google: set them to noindex and remove them from the sitemap, or merge them into "
         "fewer, richer pages (one page per collection). Thousands of near-empty pages make Google crawl and rate "
         "the whole site lower."),
        ("alt_is_filename", "accessibility", "low", "Image alt text is a file name",
         "Replace file names like 'DSC_0118.jpg' with a few words about what the image shows. Screen readers read "
         "alt text aloud, and Google uses it to understand the image."),
        ("duplicate_google_tags", "performance", "low", "Several separate Google tag scripts load",
         "Load the Google tag (gtag.js) once and add each ID (Analytics, Ads) to it, or manage them in one Google "
         "Tag Manager container. Remove retired Universal Analytics (UA-) tags: they no longer collect data."),
        ("menu_too_many_items", "conversion", "low", "Main menu has more than 7 items",
         "Group pages under a few clear menu headings and keep the top level to about 5-7 entries. Put the phone "
         "number in a button or the header bar instead of the menu."),
        ("add_to_cart_on_appointment_site", "conversion", "high", "'Add to cart' buttons on a site that works by appointment",
         "If these items cannot really be bought online, replace 'Add to cart' (and the price, if it is misleading) "
         "with 'Book an appointment', or turn the shop off for these pages. Mixed signals confuse visitors and "
         "Google's shopping results."),
        ("unsupported_claims", "eeat", "medium", "Big claims ('the only', 'the finest') without proof",
         "Back each claim with proof right next to it (awards, numbers, reviews, years in business), or tone it "
         "down. Unproven superlatives lower trust with visitors, Google's quality raters and AI answers."),
        ("spelling_errors", "on_page", "medium", "Possible spelling mistakes",
         "Correct the words listed (each is shown with its surrounding text). Typos on a business site cost trust."),
        ("profanity", "on_page", "medium", "Swear words in the page text",
         "Check that each one is deliberate. Swearing, even masked (f*#k), can get pages filtered by SafeSearch and "
         "puts some customers off."),
        # --- Local SEO (local businesses only: business profile, or LocalBusiness structured data with an address)
        ("local_place_not_in_title", "local", "medium", "Homepage title doesn't name your town or area",
         "Put the main service and the place in the homepage title and H1, e.g. 'Wedding suits in Lahore | Name'. "
         "Google and Maps match local searches by place; the detail lists the places from your business profile."),
        ("local_business_schema_missing", "local", "medium", "Structured data doesn't say you're a local business",
         "Use LocalBusiness, or the exact type (Dentist, Plumber, ClothingStore ...), in the homepage's JSON-LD, with "
         "name, address, telephone, opening hours and the link to your Google Business Profile in sameAs."),
        ("local_no_maps_link", "local", "low", "No link to your Google Maps listing",
         "Link to your Google Business Profile (the Maps 'Share' link) from the contact page or footer, and add it to "
         "sameAs in your structured data. It ties the site to the listing that shows in Maps."),
        ("local_no_address", "local", "medium", "No address or map for customers who visit",
         "Show the address as text on the homepage or contact page (the same as on your Google Business Profile) and "
         "a map or directions link. People who visit need it, and Google checks it matches the listing."),
        # --- Google Business Profile (Places API, only with the owner's key; local businesses)
        ("gbp_not_found", "local", "high", "No Google Business Profile found for this website",
         "Google found no Maps listing whose website is this site. Create or claim the profile at "
         "business.google.com, or add this website's address to the profile you have, so the two are connected."),
        ("gbp_not_operational", "local", "high", "Google Maps doesn't show the business as open",
         "The listing is marked closed (temporarily or for good). If you are open, correct it in your Business Profile."),
        ("gbp_no_hours", "local", "medium", "Google Business Profile has no opening hours",
         "Add opening hours in your Business Profile: Google shows 'open now' and leaves listings without hours out of "
         "some searches."),
        ("gbp_few_reviews", "local", "medium", "Far fewer Google reviews than nearby competitors",
         "Ask every happy customer for a review (a short link from your Business Profile, after the job). Never buy or "
         "write reviews: Google removes them and can suspend the listing. The detail shows the nearby businesses."),
        ("gbp_low_rating", "local", "medium", "Google rating under 4.0",
         "Answer every review politely, fix what they complain about, and ask happy customers to review too. Most people "
         "choose businesses rated 4 or higher."),
        ("gbp_few_photos", "local", "low", "Few photos on the Google Business Profile",
         "Add real photos (outside, inside, team, work, products). Listings with photos get more clicks and calls."),
        # --- Index watch (Search Console URL Inspection) and Hack watch
        ("not_in_google", "technical", "high", "Google has not indexed this page",
         "The detail gives Google's own reason and what to do about it. After fixing it, ask Google to index the page "
         "again in Search Console (URL Inspection > Request indexing)."),
        ("dropped_from_google", "technical", "high", "Page dropped out of Google",
         "Google had this page in its results and has removed it. The detail gives Google's reason; fix it, then "
         "request indexing in Search Console."),
        ("google_other_canonical", "technical", "medium", "Google chose a different main address than your canonical",
         "Google shows another address for this page. Make the canonical tag, the sitemap and your internal links "
         "all use the address you want, or point the canonical at the one Google chose."),
        ("hacked_redirect", "security", "high", "Visitors from Google are sent to another site",
         "This is a typical hack: it only redirects people who come from a Google search (or Googlebot), so typing the "
         "address shows nothing wrong. Ask your web host or developer to clean the site now: look for changed theme "
         "or .htaccess files and unknown plugins or admin users, change all passwords, then check Search Console > "
         "Security issues."),
        ("cloaking", "security", "high", "Google is shown spam that visitors don't see",
         "Google (or visitors from Google) get spam words or a Japanese title that a normal visit does not show. This "
         "is a typical hack and Google can drop or flag the site. Have the site cleaned, change all passwords, then "
         "check Search Console > Security issues."),
        ("spam_pages", "security", "high", "Spam pages on the site",
         "Pages about pills, casinos or in Japanese that have nothing to do with the business usually mean the site "
         "was hacked. Remove them, find how they got there (an old plugin, a leaked password), and remove the "
         "addresses in Search Console > Removals."),
        ("spam_links_out", "security", "high", "Spam links to pills, casino or similar sites",
         "Links like these are usually added by a hacker or a spam comment and can get the site penalised. Remove "
         "them, check who added them, and close the hole (update plugins, change passwords, moderate comments)."),
        # --- accessibility (Lighthouse audits from the speed test, plus HTML checks)
        ("a11y_contrast", "accessibility", "medium", "Text with too little colour contrast",
         "Darken the text or lighten the background until the contrast ratio is at least 4.5:1 (3:1 for large "
         "text). The detail shows the colours that were measured."),
        ("a11y_tap_targets", "accessibility", "low", "Links or buttons too small to tap",
         "Make every link and button at least 24x24 px with space around it; small, tightly packed footer links are "
         "the usual cause."),
        ("a11y_skip_link", "accessibility", "low", "No 'Skip to content' link",
         "Add a 'Skip to content' link as the first thing in the page so keyboard and screen reader users can jump "
         "past the menu."),
        ("a11y_link_name", "accessibility", "medium", "Links without a readable name (Lighthouse)",
         "Give each link text or an aria-label that says where it goes."),
        ("a11y_button_name", "accessibility", "medium", "Buttons without a readable name (Lighthouse)",
         "Give each button text or an aria-label that says what it does."),
        ("a11y_image_alt", "accessibility", "medium", "Images without alt text (Lighthouse)",
         "Add alt text describing each meaningful image; use alt=\"\" for decoration."),
        ("a11y_heading_order", "accessibility", "low", "Headings out of order (Lighthouse)",
         "Use headings in order (H1, then H2, then H3) so screen reader users can follow the page's outline."),
        ("a11y_form_labels", "accessibility", "medium", "Form fields without labels (Lighthouse)",
         "Give every input a visible <label> (or aria-label) so people know what to type."),
        ("a11y_page_language", "accessibility", "medium", "Page language missing or invalid (Lighthouse)",
         "Set a valid lang on <html>, e.g. lang=\"en\", so screen readers pronounce the text correctly."),
        ("a11y_other", "accessibility", "low", "Other accessibility problems (Lighthouse)",
         "Open the detail for the failing Lighthouse audit and the elements it names, and fix them."),
    )],
]
CATALOG = {c.code: c for c in CHECKS}


@dataclass
class Finding:
    code: str
    url: str | None = None  # None = site-level
    subject: str = ""
    detail: dict = field(default_factory=dict)
    severity: str | None = None  # overrides the check's severity for this finding (e.g. icon-only empty links)


def _lost_urls(conn, crawl) -> dict | None:
    """The last Web Archive check of this site (``seo lost-urls``), when it found dead old addresses."""
    from . import wayback

    row = conn.execute("SELECT name FROM sites WHERE id = ?", (crawl["site_id"],)).fetchone() if conn else None
    res = wayback.saved(row["name"]) if row else None
    return res if res and res.get("lost") else None


def _ver(v: str) -> tuple:
    """'6.4.3' -> (6, 4, 3, 0) for comparing versions (anything unreadable counts as 0)."""
    parts = [int(x) if x.isdigit() else 0 for x in re.split(r"[.-]", str(v))[:4]]
    return tuple(parts + [0] * (4 - len(parts)))


def latest_crawl(conn: sqlite3.Connection, site_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
        (site_id,),
    ).fetchone()


def _is_loopback(url: str) -> bool:
    """A site served from this PC (local preview, the demo): plain http is expected there."""
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith("127.")


def _noindex(r) -> bool:
    return any("noindex" in (v or "").lower() for v in (r["meta_robots"], r["x_robots_tag"]))


def evaluate(conn: sqlite3.Connection, crawl: sqlite3.Row) -> list[Finding]:
    rows = conn.execute(
        """SELECT p.url, p.in_sitemap, s.* FROM crawl_snapshots s
           JOIN pages p ON p.id = s.page_id WHERE s.crawl_id = ?""",
        (crawl["id"],),
    ).fetchall()
    by_url = {r["url"]: r for r in rows}
    site_facts = json.loads(crawl["site_facts"] or "{}")
    has_sitemap = bool(json.loads(crawl["sitemaps"] or "[]"))
    out: list[Finding] = []
    add = out.append

    # ---- site level
    home = by_url.get(crawl["start_url"])
    home_final = (home["final_url"] if home else None) or crawl["start_url"]
    if home_final.startswith("http://") and not _is_loopback(home_final):
        add(Finding("https_missing", detail={"homepage": home_final}))
    rs = crawl["robots_status"] or ""
    if rs.startswith("HTTP 5") or rs.startswith("unreachable"):
        add(Finding("robots_unreachable", detail={"status": rs}))
    elif rs.startswith("HTTP 4"):
        add(Finding("robots_missing", detail={"status": rs}))
    if not has_sitemap:
        add(Finding("sitemap_missing"))
    for bot, info in (site_facts.get("ai_bots") or {}).items():
        if not info.get("allowed", True):
            code = "ai_search_bot_blocked" if info.get("kind") == "search" else "ai_training_bot_blocked"
            add(Finding(code, subject=bot, detail={"bot": bot}))
    llms = site_facts.get("llms_txt")
    # Google says llms.txt is not needed and AI search engines barely request it (Ahrefs 2026: 97% of files got no
    # requests); coding agents do read it, so it is suggested only for documentation and developer sites.
    docs_site = sum(1 for r in rows if re.search(r"/(docs?|documentation|api|reference|developers?|sdk|guides?)(/|$)",
                                                  urlsplit(r["url"]).path, re.I)) >= 3
    if llms is not None and not llms.get("present") and docs_site:
        add(Finding("llms_txt_missing", detail={"status": llms.get("status")}))

    def bad(url: str) -> str | None:
        """'error' / 'redirect' / None for a URL in this crawl (None also if not crawled)."""
        r = by_url.get(url)
        if r is None:
            return None
        if r["error"] or (r["status_code"] or 0) >= 400:
            return "error"
        if r["final_url"] and r["final_url"] != r["url"]:
            return "redirect"
        return None

    # ---- every fetched URL
    for r in rows:
        url = r["url"]
        if r["error"]:
            add(Finding("fetch_error", url, detail={"error": r["error"]}))
        elif (r["status_code"] or 0) >= 500:
            add(Finding("server_error", url, detail={"status": r["status_code"]}))
        elif (r["status_code"] or 0) >= 400:
            add(Finding("broken_page", url, detail={"status": r["status_code"]}))
        state = bad(url)
        if r["in_sitemap"] and state == "error":
            add(Finding("sitemap_lists_error", url, detail={"status": r["status_code"]}))
        if state == "redirect":
            chain = json.loads(r["redirect_chain"] or "[]")
            if len(chain) > 1:
                add(Finding("redirect_chain", url, detail={"hops": chain, "final": r["final_url"]}))
            if r["in_sitemap"]:
                add(Finding("sitemap_lists_redirect", url, detail={"final": r["final_url"]}))

    # ---- links between pages
    incoming: dict[str, set[str]] = defaultdict(set)
    for lk in conn.execute(
        """SELECT DISTINCT p.url AS src, l.to_url FROM links l JOIN pages p ON p.id = l.from_page_id
           WHERE l.crawl_id = ? AND l.internal = 1""", (crawl["id"],)):
        if lk["src"] != lk["to_url"]:
            incoming[lk["to_url"]].add(lk["src"])
        state = bad(lk["to_url"])
        if state == "error":
            add(Finding("broken_internal_link", lk["src"], subject=lk["to_url"],
                        detail={"target": lk["to_url"], "status": by_url[lk["to_url"]]["status_code"]}))
        elif state == "redirect":
            add(Finding("link_to_redirect", lk["src"], subject=lk["to_url"],
                        detail={"target": lk["to_url"], "final": by_url[lk["to_url"]]["final_url"]}))

    # ---- HTML pages that are the final URL
    html = [r for r in rows if r["status_code"] == 200 and not r["error"]
            and (r["content_type"] or "").startswith(("text/html", "application/xhtml"))
            and r["final_url"] == r["url"]]
    speed = {r["url"]: r for r in conn.execute(
        """SELECT * FROM speed_tests WHERE id IN (SELECT MAX(id) FROM speed_tests
           WHERE site_id = ? AND device = 'mobile' AND error IS NULL
             AND tested_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '-45 days') GROUP BY url)""",
        (crawl["site_id"],))}
    indexable = []
    for r in html:
        url = r["url"]
        f = json.loads(r["facts"] or "{}")
        if (r["response_ms"] or 0) > VERY_SLOW_MS:
            add(Finding("very_slow_response", url, detail={"ms": r["response_ms"]}))
        elif (r["response_ms"] or 0) > SLOW_MS:
            add(Finding("slow_response", url, detail={"ms": r["response_ms"]}))
        sp = speed.get(url)
        if sp is not None:
            fld = json.loads(sp["field"]) if sp["field"] else {}
            src = "real visitors (p75)" if fld else "lab test"
            lcp = fld.get("lcp_ms") if fld.get("lcp_ms") is not None else sp["lcp_ms"]
            cls = fld.get("cls") if fld.get("cls") is not None else sp["cls"]
            # Failed accessibility audits, the LCP element and JavaScript cost (speed tests from v17 on).
            found = (json.loads(sp["audits"]) if "audits" in sp.keys() and sp["audits"] else {}) or {}
            if sp["performance"] is not None and sp["performance"] < 50:
                extra = {k: found[k] for k in ("unused_js_bytes", "third_parties") if found.get(k)}
                add(Finding("speed_score_low", url, detail={"score": sp["performance"], **extra}))
            parties = [t for t in found.get("third_parties") or [] if isinstance(t, dict)]
            tp_ms = sum(int(t.get("main_thread_ms") or 0) for t in parties)
            tp_kb = round(sum(int(t.get("bytes") or 0) for t in parties) / 1024)
            if parties and (tp_ms >= 500 or tp_kb >= 500):
                add(Finding("third_party_heavy", url, detail={"parties": parties, "ms": tp_ms, "kb": tp_kb,
                                                              "tested_at": sp["tested_at"]},
                            severity="medium" if tp_ms >= 1500 else None))
            lcp_el = {"lcp_element": found["lcp_element"]} if found.get("lcp_element") else {}
            if lcp is not None and lcp > 4000:
                add(Finding("cwv_lcp_poor", url, detail={"lcp_ms": round(lcp), "source": src, **lcp_el}))
            elif lcp is not None and lcp > 2500:
                add(Finding("cwv_lcp_slow", url, detail={"lcp_ms": round(lcp), "source": src, **lcp_el}))
            for fail in found.get("accessibility") or []:
                code = A11Y_CODES.get(fail.get("id"), "a11y_other")
                add(Finding(code, url, subject=fail.get("id", "") if code == "a11y_other" else "",
                            detail={"lighthouse_audit": fail.get("id"), "what": fail.get("title"),
                                    "elements": fail.get("count"), "examples": fail.get("examples") or [],
                                    "tested_at": sp["tested_at"]}))
            if cls is not None and cls > 0.25:
                add(Finding("cwv_cls_poor", url, detail={"cls": cls, "source": src}))
            elif cls is not None and cls > 0.1:
                add(Finding("cwv_cls_high", url, detail={"cls": cls, "source": src}))
            if fld.get("inp_ms") is not None and fld["inp_ms"] > 500:
                add(Finding("cwv_inp_poor", url, detail={"inp_ms": fld["inp_ms"]}))
            elif not fld and sp["tbt_ms"] is not None and sp["tbt_ms"] > 600:
                add(Finding("cwv_tbt_high", url, detail={"tbt_ms": round(sp["tbt_ms"])}))
            if sp["page_bytes"] and sp["page_bytes"] > 3_000_000:
                add(Finding("page_too_heavy", url, detail={"bytes": sp["page_bytes"]}))
        if f.get("jsonld_errors"):
            add(Finding("invalid_jsonld", url, detail={"blocks": f["jsonld_blocks"], "errors": f["jsonld_errors"]}))
        if f.get("mixed_content"):
            add(Finding("mixed_content", url, detail={"resources": f["mixed_content"]}))
        if f and not f.get("viewport"):
            add(Finding("missing_viewport", url))
        if f and not f.get("lang"):
            add(Finding("missing_lang", url))
        hl = f.get("hreflang") or []
        if hl and url not in {h[1] for h in hl}:
            add(Finding("hreflang_no_self", url, detail={"hreflang": hl}))

        if "nosnippet" in (r["x_robots_tag"] or "").lower() and not (f.get("snippet") or {}).get("nosnippet"):
            add(Finding("snippet_blocked", url, detail={"source": "X-Robots-Tag header"}))
        if _noindex(r):
            if r["in_sitemap"]:
                add(Finding("noindex_in_sitemap", url))
            continue
        canon = r["canonical"]
        if canon and canon != url:
            if r["in_sitemap"]:
                add(Finding("canonical_elsewhere_in_sitemap", url, detail={"canonical": canon}))
            if bad(canon):
                add(Finding("canonical_to_bad_url", url, detail={"canonical": canon, "problem": bad(canon)}))
            continue
        indexable.append((r, f))

    for r, f in indexable:
        url = r["url"]
        if not r["canonical"]:
            add(Finding("canonical_missing", url))
        if has_sitemap and not r["in_sitemap"]:
            add(Finding("not_in_sitemap", url))
        title = (r["title"] or "").strip()
        if not title:
            add(Finding("missing_title", url))
        elif len(title) > TITLE_MAX:
            add(Finding("title_too_long", url, detail={"title": title, "length": len(title)}))
        elif len(title) < TITLE_MIN:
            add(Finding("title_too_short", url, detail={"title": title, "length": len(title)}))
        if title and len(title) < TITLE_SHORT:  # also counts the very short ones, like other audit tools
            add(Finding("title_under_30", url, detail={"title": title, "length": len(title)}))
        desc = (r["meta_description"] or "").strip()
        if not desc:
            add(Finding("missing_meta_description", url))
        elif len(desc) > DESC_MAX:
            add(Finding("meta_description_too_long", url, detail={"length": len(desc)}))
        elif len(desc) < DESC_MIN:
            add(Finding("meta_description_too_short", url, detail={"description": desc, "length": len(desc)}))
        if not r["h1_count"]:
            add(Finding("missing_h1", url))
        elif r["h1_count"] > 1:
            add(Finding("multiple_h1", url, detail={"count": r["h1_count"]}))
        own = f.get("main_words")  # the page's own text, without menus and footers (newer crawls)
        if (own if own is not None else r["word_count"] or 0) < THIN_WORDS:
            add(Finding("thin_content", url, detail={"words": own if own is not None else r["word_count"],
                                                     "words_with_template": r["word_count"]}))
        if f.get("images_missing_alt"):
            add(Finding("images_missing_alt", url, detail={"missing": f["images_missing_alt"], "images": f["images"]}))
        og = f.get("og")
        if og is not None and not all(og.get(k) for k in ("og:title", "og:description", "og:image")):
            add(Finding("missing_open_graph", url,
                        detail={"missing": [k for k in ("og:title", "og:description", "og:image") if not og.get(k)]}))
        if r["depth"] is None and r["in_sitemap"]:
            add(Finding("orphan_page", url))
        elif r["depth"] is not None and r["depth"] > DEEP_CLICKS:
            add(Finding("deep_page", url, detail={"clicks": r["depth"]}))

    for field_name, code in (("title", "duplicate_title"), ("meta_description", "duplicate_meta_description")):
        groups: dict[str, list[str]] = defaultdict(list)
        for r, _ in indexable:
            if (r[field_name] or "").strip():
                groups[r[field_name].strip().lower()].append(r["url"])
        for text, urls in groups.items():
            if len(urls) > 1:
                for u in urls:
                    others = [x for x in urls if x != u]
                    # Capped: 2,000 pages sharing a title must not store 4 million URLs.
                    add(Finding(code, u, detail={"text": text[:200], "also_on": others[:10],
                                                 "also_on_count": len(others)}))

    # Homepage entity schema (only if the homepage is an indexable HTML page).
    home_row = by_url.get(home_final)
    if home_row is not None and any(r["url"] == home_final for r, _ in indexable):
        types = set(json.loads(home_row["facts"] or "{}").get("schema_types") or [])
        if not types & SITE_SCHEMA_TYPES:
            add(Finding("homepage_no_entity_schema", home_final, detail={"schema_types": sorted(types)}))

    out.extend(_extended(conn, crawl, rows, by_url, html, indexable, site_facts, home_final, incoming, bad))
    out.extend(_dev_addresses(conn, crawl, html, site_facts))
    out.extend(_business_checks(conn, crawl, html, indexable, home_final))
    from . import hackwatch, indexwatch, localseo  # the watches: nothing is found before they ran

    out.extend(indexwatch.findings(conn, crawl, {r["url"] for r, _ in indexable}, home_final))
    out.extend(hackwatch.findings(conn, crawl, rows, home_final))
    out.extend(localseo.findings(conn, crawl, html, home_final))
    from . import places

    out.extend(places.findings(conn, crawl, home_final))
    return out


PRIVATE_HOST = re.compile(r"^(?:localhost|.+\.localhost|.+\.local|.+\.internal|0\.0\.0\.0|::1|127\.\d+\.\d+\.\d+|"
                          r"10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)$")
STAGING_SUB = re.compile(r"^(?:staging|stage|dev|develop|test|preview|beta|uat)\d*\.")


def dev_host(url: str | None, site_url: str, preview: str | None = None) -> str | None:
    """The host of `url` if it is a development address: this PC, a private network, the site's
    preview, or a staging subdomain of the site itself. None for normal addresses and for the
    site's own host (a site served from this PC, like the demo, links to itself normally)."""
    host = (urlsplit(url or "").hostname or "").lower()
    if not host or site_key(url) == site_key(site_url):
        return None
    if preview and host == (urlsplit(preview).hostname or "").lower():
        return host
    if PRIVATE_HOST.match(host):
        return host
    if STAGING_SUB.match(host) and host.endswith("." + site_key(site_url)):
        return host
    return None


def _dev_addresses(conn, crawl, html, site_facts) -> list[Finding]:
    """Leftovers from building the site: links, canonicals, hreflang, sitemap entries and robots.txt
    lines that point to localhost, a staging copy or the preview. They break the day the site goes live."""
    out: list[Finding] = []
    start, preview = crawl["start_url"], site_facts.get("preview")
    per_page: dict[tuple[str, str], dict] = {}

    def hit(page: str, url: str, where: str) -> None:
        host = dev_host(url, start, preview)
        if host:
            d = per_page.setdefault((page, host), {"found_in": [], "examples": []})
            if where not in d["found_in"]:
                d["found_in"].append(where)
            if url not in d["examples"] and len(d["examples"]) < 5:
                d["examples"].append(url)

    for r in html:
        hit(r["url"], r["canonical"], "canonical")
        for _, href in json.loads(r["facts"] or "{}").get("hreflang") or []:
            hit(r["url"], href, "hreflang")
    for lk in conn.execute(
            """SELECT DISTINCT p.url AS src, l.to_url FROM links l JOIN pages p ON p.id = l.from_page_id
               WHERE l.crawl_id = ? AND l.internal = 0""", (crawl["id"],)):
        hit(lk["src"], lk["to_url"], "link")
    for (page, host), d in per_page.items():
        out.append(Finding("dev_address", page, subject=host, detail=d))

    by_host: dict[str, list[str]] = defaultdict(list)
    for u in (site_facts.get("sitemap_other_hosts") or {}).get("examples") or []:
        host = dev_host(u, start, preview)
        if host:
            by_host[host].append(u)
    for host, urls in by_host.items():
        out.append(Finding("dev_address", subject=f"sitemap:{host}",
                           detail={"found_in": ["sitemap"], "examples": urls[:5], "count": len(urls)}))
    for line in re.findall(r"^\s*sitemap\s*:\s*(\S+)", crawl["robots_txt"] or "", re.I | re.M):
        host = dev_host(line, start, preview)
        if host:
            out.append(Finding("dev_address", subject=f"robots:{host}",
                               detail={"found_in": ["robots.txt"], "examples": [line]}))
    return out


# --------------------------------------------------------------------------- business, brand and template checks

DIRECTIONS = {"n", "s", "e", "w", "ne", "nw", "se", "sw", "north", "south", "east", "west"}
STREET_WORDS = {"street", "st", "avenue", "ave", "boulevard", "blvd", "road", "rd", "drive", "dr", "lane", "ln", "way",
                "court", "ct", "place", "pl", "parkway", "pkwy", "highway", "hwy", "terrace", "circle", "square", "plaza"}
BRAND_FILLER = {"the", "and", "inc", "llc", "ltd", "co", "company", "group", "gmbh", "of"}
NAP_PATH = re.compile(r"contact|appointment|book|visit|location|find-us|directions|store|studio", re.I)
TITLE_SEP = re.compile(r"\s+[|\-–—·•:]\s+")


def street_key(text: str | None) -> tuple[str, str] | None:
    """('732', 'santiago') for '732 North Santiago Street' and '738 N. Santiago St.' -> ('738', 'santiago')."""
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    if len(tokens) < 2 or not tokens[0].isdigit():
        return None
    name = [t for t in tokens[1:] if t not in DIRECTIONS and t not in STREET_WORDS]
    return (tokens[0], " ".join(name[:3])) if name else None


def phone_key(text: str | None) -> str | None:
    digits = re.sub(r"\D", "", text or "")
    return digits[-10:] if len(digits) >= 7 else None


def _compact(text: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", (text or "").lower())]
    if words and words[0] == "the":
        words = words[1:]
    return "".join(words)


def brand_name(hf: dict, start_url: str, title: str | None = None) -> str | None:
    """What the business is called: the name the site uses for itself (site name, og:site_name, the title's ending)
    when it matches the domain or the title; the structured-data business name only when it agrees. A Squarespace
    "Business information" left from another business ("Puff And Pass" on fattirehousela.com) must not win."""
    domain = _compact(site_key(start_url or "").split(".")[0])
    title = title or ""
    own = [n for n in (hf.get("website_name"), hf.get("og_site_name")) if isinstance(n, str) and 2 < len(n.strip()) < 80]
    schema = [n for n in (hf.get("brand_names") or []) if isinstance(n, str) and 2 < len(n.strip()) < 80]

    def fits(n: str) -> bool:  # the domain is the reliable signal (a keyword site name also sits in every title)
        c = _compact(n)
        return len(c) >= 4 and len(domain) >= 4 and (c in domain or domain in c)
    for n in own + schema:
        if fits(n):
            return n.strip()
    return (schema or own or [None])[0]


def schema_name_wrong(hf: dict, start_url: str, title: str | None = None) -> dict | None:
    """The structured data names a different business than the site itself: {"schema_name", "site_name"} or None."""
    schema = [n for n in (hf.get("brand_names") or []) if isinstance(n, str) and n.strip()]
    brand = brand_name(hf, start_url, title)
    if not schema or not brand or is_brand(brand, schema):
        return None
    return {"schema_name": schema[0], "site_name": brand}


def is_brand(name: str | None, brands: list[str]) -> bool:
    """Is `name` the business name (allowing 'The', punctuation, and a name inside a longer phrase)?"""
    c = _compact(name or "")
    if not c:
        return True
    for b in brands:
        cb = _compact(b)
        if cb and (cb in c or c in cb):
            return True
        words = {w for w in re.findall(r"[a-z0-9]+", b.lower()) if w not in BRAND_FILLER and len(w) > 2}
        have = set(re.findall(r"[a-z0-9]+", (name or "").lower()))
        if words and len(words & have) / len(words) >= 0.67:
            return True
    return False


def _business_checks(conn, crawl, html, indexable, home_final) -> list[Finding]:
    """Site-level checks a person would make reading the site as a customer: are the business details the same
    everywhere, is the site named after the business, do buttons match how it sells, are most pages thin
    template pages. Each skips quietly when the crawl predates the facts it needs."""
    out: list[Finding] = []
    add = out.append
    facts = {r["url"]: json.loads(r["facts"] or "{}") for r in html}
    by_url = {r["url"]: r for r in html}
    hf = facts.get(home_final) or {}
    has = lambda key: any(key in f for f in facts.values())  # noqa: E731

    # -- name, address, phone: homepage plus contact / booking / location pages
    if has("businesses"):
        pages = [home_final] if home_final in facts else []
        pages += sorted(u for u in facts if u != home_final and NAP_PATH.search(urlsplit(u).path))[:9]
        streets: list[dict] = []
        phones: list[dict] = []
        for u in pages:
            f = facts[u]
            for b in f.get("businesses") or []:
                src = f"structured data ({b.get('type')}{': ' + b['name'] if b.get('name') else ''})"
                if b.get("street"):
                    streets.append({"source": src, "page": u, "value": b["street"], "key": street_key(b["street"])})
                if b.get("phone"):
                    phones.append({"source": src, "page": u, "value": b["phone"], "key": phone_key(b["phone"])})
            for s in f.get("streets") or []:
                streets.append({"source": s.get("where", "page text"), "page": u, "value": s["street"],
                                "key": street_key(s["street"])})
            for t in f.get("tels") or []:
                phones.append({"source": "phone link (tel:)", "page": u, "value": t, "key": phone_key(t)})
        # Same street, different house number: one of them is wrong. (Different streets may be branches.)
        numbers: dict[str, set[str]] = defaultdict(set)
        for s in streets:
            if s["key"]:
                numbers[s["key"][1]].add(s["key"][0])
        bad_streets = {name for name, nums in numbers.items() if len(nums) > 1}
        schema_phones = {p["key"] for p in phones if p["key"] and p["source"].startswith("structured")}
        link_phones = {p["key"] for p in phones if p["key"] and not p["source"].startswith("structured")}
        bad_phone = len(schema_phones) > 1 or bool(schema_phones and link_phones and not schema_phones & link_phones)

        def listed(items, keep) -> list[dict]:
            seen, rows = set(), []
            for i in items:
                if keep(i) and (i["source"], i["value"]) not in seen:
                    seen.add((i["source"], i["value"]))
                    rows.append({"source": i["source"], "value": i["value"], "page": i["page"]})
            return rows[:12]

        if bad_streets or bad_phone:
            detail = {}
            if bad_streets:
                detail["addresses"] = listed(streets, lambda i: i["key"] and i["key"][1] in bad_streets)
            if bad_phone:
                detail["phones"] = listed(phones, lambda i: i["key"])
            add(Finding("nap_mismatch", detail=detail))

    # -- empty values in structured data (template-wide: one finding listing each property)
    empty: Counter = Counter()
    example: dict[str, str] = {}
    for u, f in facts.items():
        for prop in f.get("schema_empty") or []:
            empty[prop] += 1
            example.setdefault(prop, u)
    if empty:
        at = home_final if hf.get("schema_empty") else None
        add(Finding("schema_empty_values", at, detail={"empty": [
            {"property": p, "pages": n, "example": example[p]} for p, n in empty.most_common(20)]}))

    # -- the structured data names another business than the site (left-over "Business information" settings):
    #    the structured data is what is wrong, not the site name
    wrong_schema = schema_name_wrong(hf, crawl["start_url"], (by_url.get(home_final) or {"title": None})["title"])
    if wrong_schema:
        add(Finding("schema_name_mismatch", home_final, detail=wrong_schema))
    # -- site name vs business name
    brands = hf.get("brand_names") or []
    if brands and not wrong_schema:
        named = {k: hf.get(k) for k in ("website_name", "og_site_name") if hf.get(k)}
        wrong = {k: v for k, v in named.items() if not is_brand(v, brands)}
        if wrong:
            add(Finding("site_name_not_brand", home_final, detail={"business_name": brands[0], **wrong}))

    # -- title endings that are not the brand
    domain = site_key(crawl["start_url"]).split(".")[0]
    titles = [(r["title"] or "").strip() for r, _ in indexable if (r["title"] or "").strip()]
    endings = Counter(TITLE_SEP.split(t)[-1].strip() for t in titles if len(TITLE_SEP.split(t)) > 1)
    for ending, n in endings.most_common(3):
        if n < 3 or not ending:
            break
        if is_brand(ending, brands) or _compact(ending) in domain.replace("-", "") or domain.replace("-", "") in _compact(ending):
            continue
        add(Finding("title_suffix_not_brand", subject=ending[:100], detail={
            "ending": ending, "titles": n, "of_titles": len(titles),
            "examples": [t for t in titles if t.endswith(ending)][:5]}))

    # -- separate Google tag scripts, header menu size, skip link (template-wide: the homepage, else any page)
    tagged = next(((u, f) for u, f in [(home_final, hf), *facts.items()] if len(f.get("google_tags") or []) > 1), None)
    if tagged:
        tags = tagged[1]["google_tags"]
        add(Finding("duplicate_google_tags", tagged[0], detail={
            "tags": tags, "retired": [t for t in tags if t.upper().startswith("UA-")]}))
    if hf.get("menu_items", 0) > MENU_MAX:
        add(Finding("menu_too_many_items", home_final, detail={"items": hf["menu_items"], "labels": hf.get("menu_labels")}))
    if "skip_link" in hf and not hf["skip_link"]:
        add(Finding("a11y_skip_link", home_final, detail={"source": "page HTML"}))

    # -- buy buttons on a site that says it works by appointment
    appointment = next(((u, f["appointment_only"]) for u, f in facts.items() if f.get("appointment_only")), None)
    buying = sorted(u for u, f in facts.items() if f.get("buy_buttons"))
    if appointment and buying:
        add(Finding("add_to_cart_on_appointment_site", detail={
            "says": appointment[1], "said_on": appointment[0], "pages_with_buy_buttons": len(buying),
            "examples": buying[:10]}))

    # -- per page: alt text that is a file name, claims, typos, swearing
    claim_pages: dict[str, list[str]] = defaultdict(list)
    for u, f in facts.items():
        for c in f.get("claims") or []:
            claim_pages[c].append(u)
    # A sentence on 3+ pages is footer or template text: reported once, on the homepage if it is there.
    shared = sorted(c for c, us in claim_pages.items() if len(us) >= 3)
    shared_at = None
    if shared:
        shared_at = home_final if any(home_final in claim_pages[c] for c in shared) else min(claim_pages[shared[0]])
    for u, f in facts.items():
        if f.get("alt_filenames"):
            add(Finding("alt_is_filename", u, detail={"count": f["alt_filenames"], "images": f.get("images"),
                                                       "examples": f.get("alt_filename_examples")}))
        own = [c for c in f.get("claims") or [] if c not in shared]
        if u == shared_at:
            add(Finding("unsupported_claims", u, detail={"claims": (own + shared)[:8], "repeated_on_pages": max(
                len(claim_pages[c]) for c in shared)}))
        elif own:
            add(Finding("unsupported_claims", u, detail={"claims": own}))
        if f.get("typos"):
            add(Finding("spelling_errors", u, detail={"words": [t["word"] for t in f["typos"]], "examples": f["typos"][:5]}))
        if f.get("profanity"):
            add(Finding("profanity", u, detail={"words": sorted({p["word"] for p in f["profanity"]}),
                                                "examples": f["profanity"][:5]}))

    out.extend(_thin_templates(conn, crawl, html, facts, by_url))
    return out


def _thin_templates(conn, crawl, html, facts, by_url) -> list[Finding]:
    """Is most of the sitemap one kind of thin page (fabric swatches, tag pages, product variants)?

    Sitemap URLs are grouped by section (/<section>/...) and depth. A section is thin when the pages crawled from
    it have little text of their own. Sections at the same depth that were not crawled count as the same template
    (sites build those from one page type), but at least a quarter of the sitemap must be in sections the crawl
    really checked."""
    if not crawl["finished_at"]:
        return []
    sitemap = [u for (u,) in conn.execute(
        "SELECT url FROM pages WHERE site_id = ? AND in_sitemap = 1 AND last_seen >= ?",
        (crawl["site_id"], crawl["finished_at"]))]
    if len(sitemap) < 50:
        return []
    groups: dict[tuple[int, str], list[str]] = defaultdict(list)
    for u in sitemap:
        segs = [s for s in urlsplit(u).path.split("/") if s]
        if len(segs) >= 2:
            groups[(len(segs), segs[0].lower())].append(u)
    best = None
    for depth in sorted({d for d, _ in groups}):
        thin_urls = unknown_urls = 0
        thin_sections, sampled = [], []
        for (d, section), urls in groups.items():
            if d != depth:
                continue
            seen = [u for u in urls if u in facts and facts[u].get("main_words") is not None]
            if not seen:
                if len(urls) >= 5:
                    unknown_urls += len(urls)
                    thin_sections.append((section, len(urls), False))
                continue
            thin = [u for u in seen if facts[u]["main_words"] < THIN_TEMPLATE_WORDS]
            if len(thin) >= 0.6 * len(seen):
                thin_urls += len(urls)
                thin_sections.append((section, len(urls), True))
                sampled += seen
        family = thin_urls + unknown_urls
        if len(sampled) >= 5 and thin_urls >= 0.25 * len(sitemap) and family > 0.5 * len(sitemap):
            if best is None or family > best[1]:
                best = (depth, family, thin_urls, thin_sections, sampled)
    if best is None:
        return []
    depth, family, thin_urls, sections, sampled = best
    words = sorted(facts[u]["main_words"] for u in sampled)
    descs = Counter((by_url[u]["meta_description"] or "").strip().lower() for u in sampled)
    pattern = "/{section}" + "/{page}" * (depth - 1)
    sections.sort(key=lambda s: -s[1])
    return [Finding("thin_template_pages_dominate", subject=pattern, detail={
        "sitemap_urls": len(sitemap), "thin_template_urls": family, "share_pct": round(100 * family / len(sitemap)),
        "pattern": pattern, "sections": len(sections), "sections_checked": sum(1 for s in sections if s[2]),
        "urls_in_checked_sections": thin_urls, "pages_sampled": len(sampled), "median_words": words[len(words) // 2],
        "short_titles_pct": round(100 * sum(1 for u in sampled if len((by_url[u]["title"] or "").strip()) < TITLE_SHORT)
                                  / len(sampled)),
        "duplicate_descriptions_pct": round(100 * sum(n for d, n in descs.items() if d and n > 1) / len(sampled)),
        "biggest_sections": [[s, n] for s, n, _ in sections[:10]], "examples": sorted(sampled)[:5]})]


# --------------------------------------------------------------------------- extended checks

ARTICLE_PATH = re.compile(r"/(?:blog|news|articles?|guides?|posts?|insights|resources|learn|knowledge)/[^/]+", re.I)
ABOUT_RE = re.compile(r"(?:^|/)(?:about|about-us|who-we-are|our-story|team|company)(?:/|$|\.)", re.I)
CONTACT_RE = re.compile(r"(?:^|/)(?:contact|contact-us|get-in-touch)(?:/|$|\.)", re.I)
PRIVACY_RE = re.compile(r"privacy|datenschutz|gdpr", re.I)
TERMS_RE = re.compile(r"terms|conditions|agb|legal", re.I)
IMPRINT_RE = re.compile(r"impressum|imprint|legal[-_ ]?notice|mentions[-_ ]l[eé]gales|anbieterkennzeichnung", re.I)
A11Y_STATEMENT_RE = re.compile(r"accessibility|barrierefrei|erkl[aä]rung[-_ ]zur[-_ ]barriere|accessibilit[eé]|"
                               r"accesibilidad|accessibilit[aà]|toegankelijkheid|tillg[aä]nglighet|saavutettavuus", re.I)
EU_TLDS = {"de", "at", "fr", "es", "it", "nl", "be", "lu", "ie", "pt", "pl", "cz", "sk", "hu", "ro", "bg", "gr", "hr",
           "si", "dk", "se", "fi", "ee", "lv", "lt", "mt", "cy", "eu"}
EU_LANGS = {"de", "fr", "es", "it", "nl", "pt", "pl", "cs", "sk", "hu", "ro", "bg", "el", "hr", "sl", "da", "sv", "fi",
            "et", "lv", "lt", "mt"}


def _is_article(url: str, f: dict, words: int) -> bool:
    types = set(f.get("schema_types") or [])
    return bool(types & {"Article", "BlogPosting", "NewsArticle", "TechArticle"}) or (
        words >= 300 and bool(ARTICLE_PATH.search(urlsplit(url).path)))


def _date(value: str | None):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value or "")
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def _extended(conn, crawl, rows, by_url, html, indexable, site_facts, home_final, incoming, bad) -> list[Finding]:
    """The checks added for the full audit (technical, security, performance, content, schema, AEO, GEO, E-E-A-T).
    Every check skips quietly when the crawl predates the fact it needs."""
    out: list[Finding] = []
    add = out.append
    start = crawl["start_url"]
    local = _is_loopback(start)
    og_images = {x["url"]: x for x in site_facts.get("og_images") or [] if isinstance(x, dict) and x.get("url")}
    noindex_urls = {r["url"] for r in html if _noindex(r)}
    indexable_urls = {r["url"] for r, _ in indexable}

    # ---- site level
    lm = site_facts.get("sitemap_lastmod") or {}
    if lm.get("count", 0) >= 10 and lm.get("distinct") == 1:
        add(Finding("sitemap_lastmod_fake", detail=lm))
    soft = site_facts.get("soft_404") or {}
    if soft.get("status") == 200:
        add(Finding("soft_404", detail={"tested": soft.get("url")}))
    for variant, info in (site_facts.get("host_variants") or {}).items():
        if info.get("status") is None:
            continue
        is_http = variant.startswith("http://") and start.startswith("https://")
        final = info.get("final") or ""
        if is_http and (not info.get("redirected") or final.startswith("http://")):
            add(Finding("http_not_redirected", detail={"url": variant, "status": info["status"], "final": final}))
        elif not is_http and info["status"] == 200 and not info.get("redirected"):
            add(Finding("duplicate_host", detail={"url": variant}))
    robots_txt = crawl["robots_txt"]
    if robots_txt:
        parser = RobotFileParser()
        parser.parse(robots_txt.splitlines())
        if not parser.can_fetch("Googlebot", start):
            add(Finding("robots_blocks_site"))
        if not parser.can_fetch("bingbot", start):
            add(Finding("bing_blocked"))
        if not re.search(r"^\s*sitemap\s*:", robots_txt, re.I | re.M):
            add(Finding("robots_no_sitemap"))
        for line in re.findall(r"^\s*content-signal\s*:\s*(.+)$", robots_txt, re.I | re.M):
            sig = {k.strip().lower(): v.strip().lower() for k, _, v in (p.partition("=") for p in line.split(","))}
            if sig.get("ai-input") == "no" or sig.get("search") == "no":
                add(Finding("content_signal_no_ai", detail={"signal": line.strip()[:200]}))
                break
        if len(robots_txt.encode("utf-8")) > 500 * 1024:
            add(Finding("robots_txt_too_big", detail={"bytes": len(robots_txt.encode("utf-8"))}))
        for bot, kind in (("OAI-SearchBot", "search"), ("PerplexityBot", "search"), ("Claude-SearchBot", "search")):
            delay = parser.crawl_delay(bot)
            if delay and float(delay) > 5 and parser.can_fetch(bot, start):
                add(Finding("ai_crawl_delay", subject=bot, detail={"bot": bot, "seconds": float(delay)}))
    home_ok = (by_url.get(home_final) or {"status_code": None})["status_code"] == 200
    for bot, status in (site_facts.get("ai_fetch") or {}).items():
        allowed = (site_facts.get("ai_bots") or {}).get(bot, {}).get("allowed", True)
        if home_ok and allowed and status != 200:  # "challenge" = a 200 that is really a bot check page
            add(Finding("ai_bot_firewall_blocked", subject=bot, detail={"bot": bot, "status": status}))
    llms = site_facts.get("llms_txt") or {}
    if llms.get("present") and "has_title" in llms and (not llms["has_title"] or not llms.get("links")):
        add(Finding("llms_txt_invalid", detail={"has_title": llms["has_title"], "links": llms.get("links")}))
    lost = _lost_urls(conn, crawl)
    if lost:
        valued = [x for x in lost["lost"] if x.get("linking_sites") or x.get("clicks")]
        add(Finding("old_urls_lost", severity="medium" if valued else None, detail={
            "count": len(lost["lost"]), "checked": lost.get("checked"), "to_check": lost.get("to_check"),
            "with_value": len(valued), "examples": [x["path"] for x in (valued + lost["lost"])[:5]],
            "checked_at": lost.get("checked_at")}))
    mail = site_facts.get("email_auth") or {}
    if mail.get("mx"):  # only for domains that use email
        spf = mail.get("spf") or []
        if not spf:
            add(Finding("email_spf_missing", detail={"domain": mail["domain"], "mx": mail["mx"]}))
        elif len(spf) > 1 or re.search(r"(^|\s)\+all\b", spf[0]):
            add(Finding("email_spf_invalid", detail={"domain": mail["domain"], "spf": spf}))
        if mail.get("dmarc_lookup_ok"):
            dmarc = mail.get("dmarc") or []
            if not dmarc:
                add(Finding("email_dmarc_missing", detail={"domain": mail["domain"]}))
            elif re.search(r"(^|;)\s*p\s*=\s*none\b", dmarc[0], re.I):
                add(Finding("email_dmarc_monitoring", detail={"domain": mail["domain"], "dmarc": dmarc[0][:200]}))
    wpv = site_facts.get("wordpress") or {}
    core = wpv.get("core") or {}
    if core.get("installed") and core.get("latest") and _ver(core["installed"]) < _ver(core["latest"]):
        behind = _ver(core["latest"])[:2] > _ver(core["installed"])[:2]
        add(Finding("wp_core_outdated", detail={"installed": core["installed"], "latest": core["latest"]},
                    severity="high" if behind and (_ver(core["latest"])[0] > _ver(core["installed"])[0]
                                                    or _ver(core["latest"])[1] - _ver(core["installed"])[1] >= 2) else None))
    old = [p for p in wpv.get("plugins") or [] if _ver(p["installed"]) < _ver(p["latest"])]
    if old:
        add(Finding("wp_plugins_outdated", detail={"plugins": old[:25], "checked": len(wpv.get("plugins") or [])}))
    cc = site_facts.get("cookie_check")
    if cc and cc.get("pages"):
        add(Finding("cookie_check_redirect", detail={"pages": cc["pages"], "example": cc.get("example")}))
    hh = site_facts.get("home_headers")
    if hh is not None and not local:
        if start.startswith("https://") and "strict-transport-security" not in hh:
            add(Finding("hsts_missing"))
        if "x-content-type-options" not in hh:
            add(Finding("nosniff_missing"))
        csp = hh.get("content-security-policy", "")
        if "x-frame-options" not in hh and "frame-ancestors" not in csp:
            add(Finding("clickjack_protection_missing"))
        if not csp:
            add(Finding("csp_missing"))
        if "content-encoding" not in hh:
            add(Finding("no_compression"))
        if "cache-control" not in hh:
            add(Finding("no_cache_headers"))
    if not conn.execute("SELECT 1 FROM speed_tests WHERE site_id = ? LIMIT 1", (crawl["site_id"],)).fetchone():
        add(Finding("speed_not_tested"))

    home = by_url.get(home_final)
    hf = json.loads(home["facts"] or "{}") if home is not None else {}
    if home is not None and home_final in noindex_urls:
        add(Finding("noindex_homepage", home_final))
    if home is not None and "title_count" in hf:
        if (home["internal_links_out"] or 0) < 3:
            add(Finding("homepage_few_links", home_final, detail={"links": home["internal_links_out"]}))
        types = set(hf.get("schema_types") or [])
        if types & SITE_SCHEMA_TYPES:
            if "WebSite" not in types:
                add(Finding("website_schema_missing", home_final))
            if not hf.get("entity_logo"):
                add(Finding("org_no_logo", home_final))
            if not hf.get("entity_sameas"):
                add(Finding("entity_no_sameas", home_final))
        if not (hf.get("tel_or_mail") or hf.get("address")):
            add(Finding("no_contact_details", home_final))
        year = hf.get("copyright_year")
        if year and year < date.today().year - 1:
            add(Finding("outdated_copyright", home_final, detail={"year": year}))

    # Trust pages: by URL or by link text anywhere on the site.
    if len(html) >= 3:
        anchors = [a for (a,) in conn.execute(
            "SELECT DISTINCT LOWER(anchor) FROM links WHERE crawl_id = ? AND internal = 1 AND anchor IS NOT NULL",
            (crawl["id"],))]
        paths = [urlsplit(r["url"]).path for r in rows]
        # a "Contact us" button may open a chat or form service on another address: it still is a way to get in touch
        contact_anywhere = any(a and (a in ("contact", "contact us", "get in touch") or CONTACT_RE.search(a))
                               for (a,) in conn.execute("SELECT DISTINCT LOWER(anchor) FROM links WHERE crawl_id = ? "
                                                        "AND anchor IS NOT NULL", (crawl["id"],)))
        for code, rx, words in (("no_about_page", ABOUT_RE, ("about", "about us", "our story", "who we are")),
                                ("no_contact_page", CONTACT_RE, ("contact", "contact us", "get in touch")),
                                ("no_privacy_page", PRIVACY_RE, ("privacy", "privacy policy")),
                                ("no_terms_page", TERMS_RE, ("terms", "terms of service", "terms and conditions"))):
            if code == "no_contact_page" and contact_anywhere:
                continue
            if not any(rx.search(p) for p in paths) and not any(a and (a in words or rx.search(a)) for a in anchors):
                add(Finding(code))
        # Legal pages that depend on where the business sells: judged only when the domain or language says so.
        tld = (urlsplit(crawl["start_url"] or "").hostname or "").rsplit(".", 1)[-1].lower()
        langs = Counter(str(json.loads(r["facts"] or "{}").get("lang") or "").lower()[:2] for r in html)
        lang = langs.most_common(1)[0][0] if langs else ""
        german = tld in ("de", "at") or lang == "de"
        eu = german or tld in EU_TLDS or lang in EU_LANGS
        if german and not any(IMPRINT_RE.search(p) for p in paths) and not any(a and IMPRINT_RE.search(a) for a in anchors):
            add(Finding("no_imprint", detail={"tld": tld, "lang": lang}))
        if eu and not any(A11Y_STATEMENT_RE.search(p) for p in paths)                 and not any(a and A11Y_STATEMENT_RE.search(a) for a in anchors):
            add(Finding("no_accessibility_statement", detail={"tld": tld, "lang": lang}))

    # ---- redirects
    for r in rows:
        chain = json.loads(r["redirect_chain"] or "[]")
        if any(status in (302, 303, 307) for _, status in chain):
            add(Finding("temporary_redirect", r["url"], detail={"hops": chain}))

    # ---- every HTML page (indexable or not)
    canon_of = {}
    for r in html:
        url, f = r["url"], json.loads(r["facts"] or "{}")
        if r["canonical"] and r["canonical"] != url:
            canon_of[url] = r["canonical"]
            if site_key(r["canonical"]) != site_key(url):
                add(Finding("canonical_cross_domain", url, detail={"canonical": r["canonical"]}))
        if "title_count" not in f:
            continue
        for key, code, limit in (("canonical_count", "multiple_canonicals", 1), ("title_count", "multiple_title_tags", 1),
                                 ("desc_count", "multiple_meta_descriptions", 1), ("scripts", "too_many_scripts", 25),
                                 ("stylesheets", "too_many_stylesheets", 10), ("inline_js_bytes", "large_inline_scripts", 100_000),
                                 ("inline_css_bytes", "large_inline_css", 50_000), ("html_bytes", "large_html", 500_000),
                                 ("links_total", "too_many_links", 300), ("iframes", "too_many_iframes", 5)):
            if (f.get(key) or 0) > limit:
                add(Finding(code, url, detail={key: f[key]}))
        for key, code in (("canonical_relative", "canonical_relative"), ("meta_refresh", "meta_refresh"),
                          ("viewport_no_zoom", "viewport_blocks_zoom"), ("viewport_fixed", "viewport_fixed_width"),
                          ("lorem", "lorem_ipsum"), ("schema_no_context", "schema_no_context"),
                          ("template_text", "template_leftovers"),
                          ("schema_deprecated", "schema_deprecated"), ("noai", "noai_meta"),
                          ("og_image_relative", "og_image_relative"), ("canonical_in_body", "canonical_in_body")):
            if f.get(key):
                add(Finding(code, url, detail={"examples": f[key]} if key == "template_text" else None))
        if f.get("late_tags"):
            add(Finding("html_over_2mb", url, detail={"bytes": f.get("html_total_bytes"), "after_2mb": f["late_tags"]}))
        sn = f.get("snippet") or {}
        if sn.get("nosnippet"):
            add(Finding("snippet_blocked", url))
        elif sn.get("max_snippet") is not None and sn["max_snippet"] < 50:
            add(Finding("max_snippet_tiny", url, detail={"max_snippet": sn["max_snippet"]}))
        if sn.get("main_hidden"):
            add(Finding("main_content_nosnippet", url))
        if f.get("history_trap"):
            add(Finding("back_button_hijack", url))
        if f.get("self_review"):
            add(Finding("self_serving_reviews", url))
        if f.get("og_image_logo"):
            add(Finding("og_image_logo", url))
        img = og_images.get(f.get("og_image_url") or "")
        if img:
            size = img.get("size")
            if img.get("status") != 200 or not str(img.get("type") or "image/").startswith("image/"):
                add(Finding("og_image_broken", url, detail={"image": img["url"], "status": img.get("status"),
                                                             "type": img.get("type"), "error": img.get("error")}))
            elif size and (size[0] < 600 or size[1] < 315):
                add(Finding("og_image_small", url, detail={"image": img["url"], "size": size,
                                                           "declared": f.get("og_image_declared")}))
            if (img.get("bytes") or 0) > 5_000_000:
                add(Finding("og_image_heavy", url, detail={"image": img["url"], "bytes": img["bytes"]}))
        if f.get("hidden_ai_text"):
            add(Finding("hidden_ai_text", url, detail={"blocks": f["hidden_ai_text"]}))
        if f.get("unnamed_buttons") and f["unnamed_buttons"] >= 2:
            add(Finding("unnamed_buttons", url, detail={"unnamed": f["unnamed_buttons"], "buttons": f.get("buttons")}))
        for key, code in (("plugins", "uses_plugins"), ("insecure_forms", "insecure_form"),
                          ("blocking_scripts", "render_blocking_scripts"), ("js_links", "javascript_links"),
                          ("http_internal_links", "http_internal_links"), ("internal_nofollow", "internal_nofollow"),
                          ("images_empty_src", "image_empty_src"),
                          ("images_long_alt", "image_alt_too_long"), ("images_camera_names", "image_camera_filename"),
                          ("empty_headings", "empty_heading")):
            if f.get(key):
                add(Finding(code, url, detail={"count": f[key]}))
        if f.get("uncrawlable_links"):
            add(Finding("uncrawlable_links", url, detail={"count": f["uncrawlable_links"],
                                                          "examples": f.get("uncrawlable_examples") or []}))
        if f.get("empty_links"):
            icons = f.get("empty_icon_links")
            add(Finding("empty_links", url, detail={"count": f["empty_links"], "icon_links": icons},
                        severity="low" if icons is not None and icons >= f["empty_links"] else None))
        if f.get("images_no_size", 0) >= 2:
            add(Finding("images_missing_dimensions", url, detail={"count": f["images_no_size"]}))
        if f.get("images_not_lazy", 0) >= 3:
            add(Finding("images_not_lazy", url, detail={"count": f["images_not_lazy"]}))
        if f.get("generic_anchors", 0) >= 2:
            add(Finding("generic_anchor_text", url, detail={"count": f["generic_anchors"]}))
        if not f.get("charset"):
            add(Finding("missing_charset", url))
        if not f.get("doctype"):
            add(Finding("missing_doctype", url))
        if f.get("hreflang_invalid"):
            add(Finding("hreflang_invalid_code", url, detail={"codes": f["hreflang_invalid"]}))
        hl = f.get("hreflang") or []
        if hl and not f.get("hreflang_x_default"):
            add(Finding("hreflang_no_x_default", url))
        for lang, target in hl:
            if target and target != url and (bad(target) or target in noindex_urls):
                add(Finding("hreflang_to_bad_url", url, subject=target, detail={"lang": lang, "target": target}))
        if url == home_final and not f.get("favicon"):
            add(Finding("favicon_missing", url))

    # ---- indexable pages: content, schema, AEO, GEO, E-E-A-T, URLs, links
    hashes: dict[str, list[str]] = defaultdict(list)
    prints: dict[str, int] = {}
    h1s: dict[str, list[str]] = defaultdict(list)
    today = date.today()
    for r, f in indexable:
        url = r["url"]
        if r["content_hash"]:
            hashes[r["content_hash"]].append(url)
        if f.get("simhash"):
            prints[url] = int(f["simhash"], 16)
        if (r["h1"] or "").strip():
            h1s[r["h1"].strip().lower()].append(url)
        path = urlsplit(url).path
        if any(c.isupper() for c in path):
            add(Finding("url_uppercase", url))
        if "_" in path:
            add(Finding("url_underscores", url))
        if len(url) > 115:
            add(Finding("url_too_long", url, detail={"length": len(url)}))
        if urlsplit(url).query:
            add(Finding("url_parameters", url))
        if "//" in path:
            add(Finding("url_double_slash", url))
        if any(ord(c) > 127 or c == " " for c in url) or "%20" in url:
            add(Finding("url_non_ascii", url))
        if url != home_final and len(incoming.get(url, ())) == 1:
            add(Finding("weak_internal_links", url, detail={"from": sorted(incoming[url])}))
        if "title_count" not in f:
            continue
        words = f["main_words"] if f.get("main_words") is not None else r["word_count"] or 0
        if f.get("robots_nofollow"):
            add(Finding("page_nofollow", url))
        if url != home_final and (r["internal_links_out"] or 0) == 0:
            add(Finding("dead_end_page", url))
        if any(n > 70 for n in f.get("h1_lengths") or []):
            add(Finding("h1_too_long", url, detail={"lengths": f["h1_lengths"]}))
        if f.get("heading_skip"):
            add(Finding("heading_level_skipped", url))
        if words > 600 and not f.get("h2"):
            add(Finding("no_subheadings", url, detail={"words": words}))
        title = (r["title"] or "").lower()
        counts = Counter(w for w in re.findall(r"[^\W_]{3,}", title))
        if counts and counts.most_common(1)[0][1] >= 3:
            add(Finding("title_keyword_stuffing", url, detail={"word": counts.most_common(1)[0][0]}))
        if f.get("meta_keywords"):
            add(Finding("meta_keywords", url))
        if f.get("text_ratio") is not None and f["text_ratio"] < 0.1 and f.get("html_bytes", 0) > 30_000:
            add(Finding("low_text_ratio", url, detail={"ratio": f["text_ratio"]}))
        desc = (r["meta_description"] or "").strip().lower()
        if desc and desc == title.strip():
            add(Finding("description_same_as_title", url))
        if url == home_final and not f.get("twitter_card"):  # a template setting: report it once
            add(Finding("twitter_card_missing", url))
        for t, fields in f.get("schema_missing") or []:
            add(Finding("schema_missing_required", url, subject=t, detail={"type": t, "missing": fields}))
        for t, fields in f.get("schema_optional") or []:
            add(Finding("schema_missing_recommended", url, subject=t, detail={"type": t, "missing": fields}))
        types = set(f.get("schema_types") or [])
        if len([s for s in path.split("/") if s]) >= 2 and "BreadcrumbList" not in types:
            add(Finding("breadcrumb_missing", url))
        if f.get("faq_section") and "FAQPage" not in types:
            add(Finding("faq_no_schema", url))
        if f.get("long_paragraphs"):
            add(Finding("long_paragraphs", url, detail={"count": f["long_paragraphs"]}))
        if words >= 600 and not f.get("questions"):
            add(Finding("no_question_headings", url, detail={"words": words}))
        if f.get("questions") and f.get("answered", 0) < f["questions"] / 2:
            add(Finding("questions_not_answered", url, detail={"questions": f["questions"], "answered": f.get("answered")}))
        if (r["title"] or "").lower().startswith("how to") and not f.get("ordered_lists"):
            add(Finding("howto_no_steps", url))
        if "ctas" in f:  # crawls from before these facts existed are not judged
            comparison = f.get("comparison_page") and words >= 400
            money = url == home_final or comparison or bool(MONEY_PATH.search(path))
            if comparison and not f.get("tables"):
                add(Finding("comparison_no_table", url))
            if comparison and words >= 600 and not f.get("methodology"):
                add(Finding("no_methodology", url))
            if money and not f["ctas"] and not f.get("tel_or_mail"):
                add(Finding("no_cta", url))
            elif not money and words >= 1200 and f["ctas"] <= 1:
                add(Finding("few_ctas", url, detail={"ctas": f["ctas"]}))
            if (url == home_final or MONEY_PATH.search(path)) and not f.get("social_proof") \
                    and not f.get("review_widget"):  # reviews loaded by script are there for visitors
                add(Finding("no_social_proof", url))
            rd = f.get("reading") or {}
            if (url == home_final or MONEY_PATH.search(path)) and (rd.get("grade") or 0) >= HARD_GRADE:
                add(Finding("hard_to_read", url, detail=rd))
        if _is_article(url, f, words):
            if f.get("author") and "author_profile" in f and not f["author_profile"]:
                add(Finding("author_no_profile", url))
            if not types & {"Article", "BlogPosting", "NewsArticle", "TechArticle"}:
                add(Finding("article_no_schema", url))
            if not f.get("author"):
                add(Finding("no_author", url))
            dates = f.get("dates") or {}
            newest = max((d for d in map(_date, dates.values()) if d), default=None)
            if not dates:
                add(Finding("no_date", url))
            elif newest and (today - newest).days > 730:
                add(Finding("stale_content", url, detail={"last": newest.isoformat()}))
            if words >= 800 and not f.get("summary"):
                add(Finding("no_summary", url))
            if words >= 800 and not (f.get("lists") or f.get("tables")):
                add(Finding("no_lists_or_tables", url))
            if words >= 600 and not f.get("stats"):
                add(Finding("no_statistics", url))
            if words >= 600 and not f.get("external_links"):
                add(Finding("no_citations", url))

    # ---- across pages
    # Duplicates: the same HTML; the same main text (menus and footers ignored, any length but at least a few
    # words); or the same H1 with almost the same main text (two booking pages that differ by a sentence).
    dup: dict[str, dict[str, str]] = defaultdict(dict)

    def pair_up(urls: list[str], how: str) -> None:
        for u in urls:
            for x in urls:
                if x != u:
                    dup[u].setdefault(x, how)

    for urls in hashes.values():
        if len(urls) > 1:
            pair_up(urls, "identical page")
    mains: dict[str, list[str]] = defaultdict(list)
    for r, f in indexable:
        if f.get("main_hash") and (f.get("main_words") or 0) >= 5:
            mains[f["main_hash"]].append(r["url"])
    for urls in mains.values():
        if 1 < len(urls) <= 200:
            pair_up(urls, "identical main text")
    for urls in h1s.values():
        if 1 < len(urls) <= 50:
            for i, a in enumerate(urls):
                for b in urls[i + 1:]:
                    if a in prints and b in prints and (prints[a] ^ prints[b]).bit_count() <= 12:
                        pair_up([a, b], "same H1, nearly the same text")
    for u in sorted(dup):
        same = sorted(dup[u])
        add(Finding("duplicate_content", u, detail={"same_as": same[:10], "how": sorted(set(dup[u].values()))}))
    for u, others in sorted(content.near_duplicates(prints).items()):
        others = [x for x in others if x not in dup.get(u, {})]
        if others:
            add(Finding("near_duplicate_content", u, detail={"similar_to": others[:10], "count": len(others)}))
    for text, urls in h1s.items():
        if len(urls) > 1:
            for u in urls:
                add(Finding("duplicate_h1", u, detail={"h1": text[:120], "also_on": [x for x in urls if x != u][:10]}))
    for url in noindex_urls:
        if len(incoming.get(url, ())) >= 5:
            add(Finding("noindex_linked", url, detail={"links_in": len(incoming[url])}))
    for target, sources in incoming.items():
        canon = canon_of.get(target)
        if canon and canon in indexable_urls:
            for src in sorted(sources)[:20]:
                add(Finding("link_to_canonicalised", src, subject=target, detail={"target": target, "canonical": canon}))
    return out


# checks that assume visitors should buy, book or enquire: not for a publisher or a site people come to read
READER_SITE_SKIP = {"no_cta", "few_ctas", "no_social_proof", "no_contact_details"}


def _not_for_this_business(conn: sqlite3.Connection, site_id: int) -> set[str]:
    """Check codes the site's business profile rules out (empty when there is no profile)."""
    row = conn.execute("SELECT config FROM sites WHERE id = ?", (site_id,)).fetchone()
    try:
        prof = (json.loads((row["config"] if row else None) or "{}").get("business") or {})
    except ValueError:
        return set()
    if prof.get("kind") == "publisher" or prof.get("main_action") == "read":
        return set(READER_SITE_SKIP)
    return set()


def run_audit(conn: sqlite3.Connection, site_id: int, crawl_id: int | None = None) -> dict:
    crawl = (conn.execute("SELECT * FROM crawl_runs WHERE id = ? AND site_id = ?", (crawl_id, site_id)).fetchone()
             if crawl_id else latest_crawl(conn, site_id))
    if crawl is None:
        raise LookupError("No completed crawl for this site yet.")
    findings = {}
    skip = _not_for_this_business(conn, site_id)
    for f in evaluate(conn, crawl):
        if f.code not in skip:
            findings.setdefault((f.url, f.code, f.subject), f)

    page_ids = dict(conn.execute("SELECT url, id FROM pages WHERE site_id = ?", (site_id,)).fetchall())
    now = utcnow()
    new = kept = 0
    with conn:
        open_rows = {(r["page_id"] or 0, r["code"], r["subject"]): r["id"] for r in conn.execute(
            "SELECT id, page_id, code, subject FROM issues WHERE site_id = ? AND resolved_at IS NULL", (site_id,))}
        seen = set()
        for (url, code, subject), f in findings.items():
            check = CATALOG[code]
            severity = f.severity or check.severity
            pid = page_ids.get(url) if url else None
            key = (pid or 0, code, subject)
            seen.add(key)
            detail = json.dumps(f.detail) if f.detail else None
            if key in open_rows:
                conn.execute(
                    "UPDATE issues SET last_seen = ?, crawl_id = ?, detail = ?, severity = ? WHERE id = ?",
                    (now, crawl["id"], detail, severity, open_rows[key]))
                kept += 1
            else:
                conn.execute(
                    """INSERT INTO issues (site_id, page_id, crawl_id, discipline, code, severity, detail,
                                           subject, first_seen, last_seen)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (site_id, pid, crawl["id"], check.discipline, code, severity, detail,
                     subject, now, now))
                new += 1
        # An open issue that was not found again is resolved, but only if this crawl could tell:
        # a page the crawl never reached (page limit hit) or that failed to load proves nothing.
        looked_at = {r["page_id"]: r for r in conn.execute(
            "SELECT page_id, status_code, error FROM crawl_snapshots WHERE crawl_id = ?", (crawl["id"],))}
        gone = []
        for key in open_rows.keys() - seen:
            page_id, code = key[0], key[1]
            if page_id:
                snap = looked_at.get(page_id)
                if snap is None and crawl["truncated"]:
                    continue
                failing = snap is not None and (snap["error"] or (snap["status_code"] or 0) >= 500
                                                or snap["status_code"] == 429)
                if failing and code not in ("fetch_error", "server_error"):
                    continue
            gone.append(open_rows[key])
        conn.executemany("UPDATE issues SET resolved_at = ? WHERE id = ?", [(now, i) for i in gone])

    summary = {"crawl_id": crawl["id"], "open": len(findings), "new": new, "still_open": kept,
               "resolved": len(gone)}
    snapshot = crawl_summary(conn, crawl, findings.values())
    with conn:
        conn.execute("UPDATE crawl_runs SET audit_summary = ? WHERE id = ?", (json.dumps(snapshot), crawl["id"]))
    summary["health"] = snapshot["health"]
    audit.log(conn, "audit.run", site_id=site_id, detail=summary)
    return summary


def crawl_summary(conn: sqlite3.Connection, crawl: sqlite3.Row, findings) -> dict:
    """What this crawl found, kept with the crawl so trends survive later fixes.

    Health score (0-100) = share of crawled HTML pages with no high-severity problem, the way
    the big audit tools define it ("URLs without errors").
    """
    by_code: dict[str, int] = defaultdict(int)
    by_sev: dict[str, int] = defaultdict(int)
    bad_pages: set[str] = set()
    for f in findings:
        by_code[f.code] += 1
        sev = f.severity or CATALOG[f.code].severity
        by_sev[sev] += 1
        if sev == "high" and f.url:
            bad_pages.add(f.url)
    pages = conn.execute(
        """SELECT COUNT(*) FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
           WHERE s.crawl_id = ? AND s.error IS NULL""", (crawl["id"],)).fetchone()[0]
    health = round(100 * (pages - len(bad_pages)) / pages) if pages else None
    return {"health": health, "pages": pages, "pages_with_errors": len(bad_pages),
            "by_code": dict(by_code), "by_severity": dict(by_sev), "at": crawl["finished_at"]}


def trends(conn: sqlite3.Connection, site_id: int, limit: int = 12) -> list[dict]:
    """Audit summaries of the last crawls, oldest first (for health and issue trend charts)."""
    rows = conn.execute("SELECT id, finished_at, pages_crawled, audit_summary FROM crawl_runs "
                        "WHERE site_id = ? AND status = 'done' AND audit_summary IS NOT NULL "
                        "ORDER BY id DESC LIMIT ?", (site_id, limit)).fetchall()
    return [{"crawl_id": r["id"], "at": r["finished_at"], **json.loads(r["audit_summary"])} for r in reversed(rows)]


def whats_new(conn: sqlite3.Connection, site_id: int) -> list[dict]:
    """Per issue type: count now, change since the previous crawl, and the trend (Site Audit "What's new")."""
    t = trends(conn, site_id)
    if not t:
        return []
    now, prev = t[-1]["by_code"], (t[-2]["by_code"] if len(t) > 1 else None)
    rows = []
    for code in sorted(set(now) | set(prev or {})):
        c = CATALOG.get(code)
        if c is None:
            continue
        rows.append({"code": code, "title": c.title, "severity": c.severity, "discipline": c.discipline,
                     "fix": c.fix, "count": now.get(code, 0),
                     "change": None if prev is None else now.get(code, 0) - prev.get(code, 0),
                     "trend": [x["by_code"].get(code, 0) for x in t]})
    rows.sort(key=lambda r: (SEVERITY_ORDER[r["severity"]], -abs(r["change"] or 0), -r["count"]))
    return rows


def open_issues(conn: sqlite3.Connection, site_id: int, *, severity: str | None = None,
                discipline: str | None = None, code: str | None = None) -> list[dict]:
    sql = """SELECT i.*, p.url FROM issues i LEFT JOIN pages p ON p.id = i.page_id
             WHERE i.site_id = ? AND i.resolved_at IS NULL"""
    args: list = [site_id]
    for col, val in (("severity", severity), ("discipline", discipline), ("code", code)):
        if val:
            sql += f" AND i.{col} = ?"
            args.append(val)
    rows = [dict(r) for r in conn.execute(sql, args)]
    rows.sort(key=lambda r: (SEVERITY_ORDER[r["severity"]], r["discipline"], r["code"], r["url"] or "", r["subject"]))
    return rows


def grouped(issues: list[dict], max_urls: int = 10) -> list[dict]:
    """One entry per issue code: what it is, how to fix it, which URLs."""
    groups: dict[str, dict] = {}
    for i in issues:
        c = CATALOG.get(i["code"])
        g = groups.setdefault(i["code"], {
            "code": i["code"], "severity": i["severity"], "discipline": i["discipline"],
            "title": c.title if c else i["code"], "fix": c.fix if c else None,
            "count": 0, "examples": [],
        })
        g["count"] += 1
        if len(g["examples"]) < max_urls:
            ex = {"url": i["url"]} if i["url"] else {}
            if i["subject"]:
                ex["subject"] = i["subject"]
            if i["detail"]:
                ex["detail"] = json.loads(i["detail"])
            g["examples"].append(ex)
    return sorted(groups.values(), key=lambda g: (SEVERITY_ORDER[g["severity"]], -g["count"], g["code"]))


def counts(issues: list[dict]) -> dict:
    by_sev: dict[str, int] = defaultdict(int)
    by_disc: dict[str, int] = defaultdict(int)
    for i in issues:
        by_sev[i["severity"]] += 1
        by_disc[i["discipline"]] += 1
    return {"total": len(issues),
            "by_severity": {k: by_sev[k] for k in ("high", "medium", "low") if by_sev[k]},
            "by_discipline": dict(sorted(by_disc.items(), key=lambda kv: -kv[1]))}
