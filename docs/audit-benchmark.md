# Audit benchmark: what the best audit tools and agency audits include (2026-11-13)

**Goal:** make SEO Command Center's audit clearly better than a competitor agency's 45-page audit PDF.

**Method:** web research on 2026-11-13. I preferred vendor changelogs and docs, Google/W3C/EU primary sources, and 2025-2026 material. Where only secondary coverage was available (trade press, vendor blogs), the entry says **(secondary)**. I also checked the codebase (`engine/scc/`) so we don't re-recommend what exists: GSC cannibalization (`keywords.py`), `javascript:` link check (`checks.py`), crawl-to-crawl drift (`drift.py`), SSL/domain/NS watch (`sitewatch.py`), the citations checklist + NAP (`citations.py`) and the Flesch readability used for blog drafts (`blog.py`). Items that are only partly covered are marked **Partial**.

Dates of the main tool releases checked: Screaming Frog 21.0 (Nov 2024) to 25.1 (4 Nov 2026), Ahrefs "AI Discoverability" (Sep 2026, posted 28 Oct 2026), Semrush AI Search checks (1 Jul 2025), Lighthouse 13 (10 Oct 2025), JetOctopus H1 2026 review, the GSC branded filter (Nov 2025, all eligible sites by Mar 2026), and Bing AI Performance (public preview Feb 2026).

---

## What to add (ranked)

Ranking = value to a small agency's clients (local service businesses, WordPress sites) × how much it sets us apart from a 45-page PDF ÷ effort. Effort: S = days, M = 1–2 weeks, L = more.

### 1. Response-vs-rendered diff across the site + "invisible to AI crawlers" flag (built 2026-11-14 for the key pages)
- **What:** for every page (or a sample per template), compare the raw HTML with the Playwright-rendered DOM: main text, links, title, canonical, meta robots, schema, H1. Flag content or links that exist only after JavaScript runs, and canonicals or noindex that JS changes.
- **Why:** Google renders JS, but the major AI crawlers studied do not. Vercel/MERJ found that none of GPTBot, OAI-SearchBot, ClaudeBot and others executed JavaScript ([Vercel, Dec 2024](https://vercel.com/blog/the-rise-of-the-ai-crawler)). Ahrefs added "pages require JS rendering" and "slow or heavy pages for AI crawlers" to its new AI Discoverability category ([Ahrefs, Sep 2026](https://ahrefs.com/blog/new-features-september-2026/)). Sitebulb has a whole "Rendered" hint category ([Sitebulb hints](https://sitebulb.com/hints/)). Today we render only single pages.
- **How:** Playwright (already installed). Render a sample per template, diff text length, link sets and head tags, and report "X% of the body text needs JS". Free.
- **Effort:** M.

### 2. Full axe-core WCAG 2.2 AA scan across the site + an honest accessibility risk statement (built 2026-11-14: key pages, phone screen)
- **What:** run axe-core (not only Lighthouse's subset) in the Playwright browser on a page sample per template. Report by WCAG level, with the element, its selector and a screenshot crop. Turn on the `target-size` rule (2.5.8), which axe ships disabled by default.
- **Why:** Lighthouse's accessibility score is a weighted subset of axe rules, and a high score does not prove compliance ([Chrome docs](https://developer.chrome.com/docs/lighthouse/accessibility/scoring)). axe-core 4.14 has 63 WCAG 2.0/2.1 A/AA rules, and its only WCAG 2.2 rule, `target-size`, is off by default ([axe rule list](https://github.com/dequelabs/axe-core/blob/develop/doc/rule-descriptions.md)). Screaming Frog (since 21.0) and Lumar both run axe and report by WCAG level ([SF 21](https://www.screamingfrog.co.uk/blog/seo-spider-21/), [Lumar](https://www.lumar.io/platform/accessibility-metrics/)).
- **Legal context:**
  - US: 3,117 website-accessibility lawsuits were filed in federal court in 2025, up 27% on 2024. New York and Florida had the most, and state courts are extra ([Seyfarth, Mar 2026](https://www.adatitleiii.com/2026/03/federal-court-website-accessibility-lawsuit-filings-bounce-back-in-2025/)).
  - EU: the European Accessibility Act has applied since 28 June 2025. Microenterprises providing services (fewer than 10 staff and ≤ €2 m turnover or balance sheet) are exempt ([Directive 2019/882, Art. 4(5)](https://eur-lex.europa.eu/eli/dir/2019/882/oj)).
- **What the audit should state:** automated tools find only part of the problems. Deque's own (vendor) figure is 57% of issues by volume, and automation covers about 16 of the 50 WCAG 2.1 AA success criteria ([Deque report](https://accessibility.deque.com/hubfs/Accessibility-Coverage-Report.pdf), [Deque coverage](https://www.deque.com/automated-accessibility-testing-coverage/)). So the report must say "not a conformance claim; manual keyboard and screen-reader test recommended", and list scope, sample and tools, as the [W3C report template](https://www.w3.org/WAI/test-evaluate/report-template/) suggests.
- **How:** axe-core (MPL-2.0, already listed in `docs/free-data-sources.md`, not built). Free.
- **Effort:** M. This extends the Lighthouse accessibility work now in progress.

### 3. Google Business Profile completeness + map-pack competitor comparison
- **What:** look up the client's place and the top 3 to 5 map-pack competitors for their main service. Compare primary category and other types, hours, website link, phone, photo count, rating, review count and business status.
- **Why:** most of our target clients are local. In Whitespark's 2026 expert survey, GBP is the largest local-pack factor group (about 32% in secondary summaries) ([Whitespark](https://whitespark.ca/local-search-ranking-factors/), figures **(secondary)**). A side-by-side "you vs the 3 businesses above you" is the most persuasive local slide there is.
- **How:** Places API (New) Text Search + Place Details.
  - Since March 2025 each SKU has a free monthly allowance: 10,000 calls for Essentials, 5,000 for Pro, 1,000 for Enterprise ([Google Maps billing](https://developers.google.com/maps/billing-and-pricing/march-2025)).
  - Rating and review fields sit in the higher SKUs, which is still free at our volume. A card is needed (open question #11). Paid alternative: DataForSEO.
- **Effort:** M.

### 4. Review health: recency, velocity, response rate, response time
- **What:** reviews per month (last 12 months), the date of the latest review, the share answered by the owner, the median reply time, and the rating trend. Benchmark against competitors where possible.
- **Why:** in BrightLocal's 2026 survey (1,002 US adults), 74% only care about reviews from the last 3 months, and 19% expect a reply the same day ([BrightLocal](https://www.brightlocal.com/research/local-consumer-review-survey/); figures via [PinMeTo](https://www.pinmeto.com/news/brightlocal-local-consumer-review-survey-2026/) **(secondary)**). Secondary summaries of Whitespark 2026 put review recency and velocity near the top of the factors.
- **How:**
  - Full history needs the Business Profile APIs with owner/manager OAuth. Access must be requested from Google ([Performance API](https://developers.google.com/my-business/reference/performance/rest)).
  - The Places API returns only up to 5 reviews, which is enough for "latest review date" for competitors.
  - Reply drafts can go into the approval queue. Free.
- **Effort:** M.

### 5. Competitor benchmark panel (speed, accessibility, schema, reviews)
- **What:** one page comparing the client with 3 competitors:
  - CrUX field Core Web Vitals per origin
  - Lighthouse home-page scores
  - axe violation count
  - schema types found
  - GBP rating and review count
  - indexable page count (from the sitemap)
- **Why:** agency reports win when they show "you vs them", not absolute scores. Baymard's benchmarks rate each site against a large peer set ([Baymard benchmark](https://baymard.com/research/homepage-and-category-usability)). The CrUX API answers for any public origin with enough traffic ([CrUX API](https://developer.chrome.com/docs/crux/api)).
- **How:** CrUX API (free key, already used), local Lighthouse, our crawler in "light" mode (home page + sitemap only), and Places (item 3). Free.
- **Effort:** M.

### 6. Group issues by template / page type ("fix once, fixes 312 pages") (built 2026-11-14 by URL section in the website audit; DOM-skeleton clustering and per-segment scores not yet)
- **What:** cluster URLs by template, using URL pattern + DOM skeleton + CMS post type. Show each issue as "template X, N pages", and recompute the scores per segment.
- **Why:** this turns a 2,000-row issue list into 8 developer tasks. Ahrefs segments recompute every report and the health score ([Ahrefs Academy](https://ahrefs.com/academy/how-to-use-ahrefs/site-audit/sa-overview)). Screaming Frog has had segments since 19.0 ([release history](https://www.screamingfrog.co.uk/seo-spider/release-history/)).
- **How:** our crawl data, a SimHash of the DOM structure (already have SimHash) and the WP post type via the connector. Free.
- **Effort:** M.

### 7. Revenue / lead impact as ranges, with stated assumptions
- **What:** for each top priority, estimate extra clicks as a range: GSC impressions × the CTR gap (low/high). Turn clicks into leads with the client's own conversion rate and lead value. Show the assumptions on the page.
- **Why:** clients buy outcomes. CTR curves are moving (desktop CTR up, mobile down, branded and unbranded behave differently) ([AWR Q4 2025](https://www.advancedwebranking.com/blog/ctr-google-2025-q4)). Searches with an AI summary got a click on a normal result in 8% of visits, against 15% without one ([Pew, Jul 2025](https://www.pewresearch.org/short-reads/2025/07/22/google-users-are-less-likely-to-click-on-links-when-an-ai-summary-appears-in-the-results/)). So the estimate must be a range, never a single number.
- **How:** GSC (have) + GA4 Data API conversions (not built) + client inputs. Free.
- **Effort:** M.

### 8. Fix-or-rebuild verdict
- **What:** a rule-based recommendation (fix / refresh design / rebuild / replatform) with the reasons listed. Inputs:
  - CMS, PHP and theme age, and whether they are end-of-life
  - vulnerable plugins (item 9)
  - share of issues that are template-level (item 6)
  - field Core Web Vitals failing
  - accessibility violation density
  - mobile problems
  - the cost of migration risk (lost URLs, item 30)
- **Why:** this is the question a web-design agency's prospect really asks, and the competitor's PDF probably doesn't answer it. Practitioner frameworks map cosmetic problems to a redesign, structural ones to a rebuild and platform limits to a replatform, and warn that rebuilds carry SEO migration risk ([LeanLabs](https://www.leanlabs.com/faq/b2b-websites/how-do-you-decide-between-redesigning-rebuilding-or-replatforming-a-website), [Lowcode](https://www.lowcode.agency/blog/website-redesign-decision-framework)) **(secondary; practice, not research)**.
- **How:** rules over data we already have, with Claude writing the explanation. Free.
- **Effort:** S–M.

### 9. WordPress core/plugin/theme vulnerability check (outdated versions built 2026-11-14; vulnerability matching waits for a Wordfence key)
- **What:** detect the WP core version and the plugin/theme slugs and versions. Sources: `?ver=` asset parameters, `readme.txt`, and the REST API when connected. Match them against a vulnerability feed and list "update now" items.
- **Why:** our clients are mostly WordPress, and this sells maintenance plans. Patchstack's 2026 report counts 11,334 new WordPress vulnerabilities in 2025, about 91% of them in plugins ([Patchstack](https://patchstack.com/whitepaper/state-of-wordpress-security-in-2026/), figures **(secondary)**).
- **How:** the Wordfence Intelligence vulnerability feed is free for commercial use. v3 needs a free API key, and v1/v2 were switched off on 9 Mar 2026 ([Wordfence docs](https://www.wordfence.com/help/wordfence-intelligence/v2-accessing-and-consuming-the-vulnerability-data-feed/)). MITRE attribution must be displayed. Our WP connector can read exact versions.
- **Effort:** M.

### 10. Cookie consent and pre-consent tracking check (built 2026-11-14, Consent Mode v2 signals too)
- **What:** load the page in a fresh Playwright context and record cookies and requests to analytics/ad hosts before any click. Check whether "Reject" is on the first layer, is a button and not a link, and has comparable contrast. Check whether Google Consent Mode v2 signals (`ad_user_data`, `ad_personalization`) are present on sites running Google tags.
- **Why:**
  - Most EU regulators expect "reject" on the first layer. They treat a reject link instead of a button, or a low-contrast reject, as potentially deceptive ([EDPB cookie banner taskforce, Jan 2023](https://www.edpb.europa.eu/system/files/2023-01/edpb_20230118_report_cookie_banner_taskforce_en.pdf)).
  - Consent Mode v2 has been needed for EEA remarketing and audience features since March 2024 ([Google Tag Manager help](https://support.google.com/tagmanager/answer/14754100)).
  - The overlay/cookie-banner detection in progress covers presence only, not compliance.
- **How:** Playwright network log + DOM heuristics. Report it as "likely issues", not legal advice. Free.
- **Effort:** M.

### 11. Uncrawlable links beyond `javascript:` (built 2026-11-14: `uncrawlable_links`)
- **What:** links made with `onclick`, `href` on non-`<a>` elements, `<a>` without `href`, and buttons used as navigation.
- **Why:** Screaming Frog 24.0 added exactly this ("Pages With Uncrawlable Internal Outlinks") ([SF 24](https://www.screamingfrog.co.uk/blog/seo-spider-24/)). Google asks for `<a href>` links ([Google: crawlable links](https://developers.google.com/search/docs/crawling-indexing/links-crawlable)). We already check only `href="javascript:"`.
- **How:** parser rules in `crawler.py`. Free.
- **Effort:** S.

### 12. Configurable issue type and priority per client
- **What:** each check gets a type (Issue / Warning / Opportunity) and a priority (Critical / High / Medium / Low / Insight). Both can be overridden per site or per client and saved in the config. Disabled checks stop counting in the score.
- **Why:** Screaming Frog 25.0 shipped "Configurable Issues" for exactly this reason: to match the agency's standards or the client's priorities ([SF 25](https://www.screamingfrog.co.uk/blog/seo-spider-25/)). Sitebulb uses Critical→Insight tags ([Sitebulb help](https://support.sitebulb.com/en/articles/9854034-about-sitebulb-hints)). In Ahrefs, disabling an error-level check raises the score ([Ahrefs help](https://help.ahrefs.com/en/articles/1424673-what-is-health-score-and-how-is-it-calculated-in-ahrefs-site-audit)).
- **How:** a config table. Free.
- **Effort:** S.

### 13. Issue change summary: new / fixed / regressed, in the email and the report (built 2026-11-14: report block, and fixed/new counts in the nightly notification; there is no email)
- **What:** `drift.py` already compares pages between crawls. Add an issue-level diff (new, fixed, still open, came back), a "since last audit" block at the top of the report, and a table in the nightly email.
- **Why:** Screaming Frog 24.0 added auto-compare plus change tables in the notification email ([SF 24](https://www.screamingfrog.co.uk/blog/seo-spider-24/)). Ahrefs shows Change/Added/New/Removed/Missing columns ([Ahrefs Academy](https://ahrefs.com/academy/how-to-use-ahrefs/site-audit/sa-overview)). Conductor keeps page snapshots for every change ([Conductor](https://www.conductor.com/docs/monitoring/change-tracking-on-pages/)). Showing "fixed since you hired us" is retention gold.
- **How:** issue history is already stored per crawl (see `docs/feature-plan.md`). Free.
- **Effort:** S.

### 14. Branded vs non-branded traffic split
- **What:** split GSC clicks and impressions into brand and non-brand queries, with a trend chart. Non-brand growth is the real measure of SEO work.
- **Why:** Google added an ML-based branded filter and an Insights card in Nov 2025 ([Google Search Central](https://developers.google.com/search/blog/2025/11/search-console-branded-filter)).
- **How:** a brand-term list per site (name, misspellings, domain) as a regex over GSC queries. Free.
- **Effort:** S.

### 15. 40-week field-speed trend (CrUX History)
- **What:** a chart of LCP, INP and CLS at p75 over up to 40 weekly periods, for the origin and the key URLs.
- **Why:** it shows "getting faster or slower" without running tests. The API was extended to 40 weeks, and Google retired the CrUX Dashboard after Nov 2025 in favour of CrUX Vis ([CrUX History API](https://developer.chrome.com/docs/crux/history-api), [deprecation](https://developer.chrome.com/blog/crux-dashboard-deprecation)). Already listed as "not built" in `free-data-sources.md`.
- **How:** same free key as PageSpeed.
- **Effort:** S.

### 16. Move Lighthouse cards to the Lighthouse 13 "insight" audits (built 2026-11-14: insights read as fixes, LCP phases shown)
- **What:** use the new IDs (`lcp-phases-insight`, `lcp-discovery-insight`, `interaction-to-next-paint-insight`, `cls-culprits-insight`, `third-parties-insight`, `image-delivery-insight`, `document-latency-insight`, `use-cache-insight` and so on). Stop showing removed audits (`offscreen-images`, `font-size`, `uses-rel-preload`, `third-party-facades` and others).
- **Why:** Lighthouse 13 (Oct 2025) replaced or removed these. It dropped `font-size` because "there are no signals that this remains an SEO concern" ([Lighthouse 13](https://developer.chrome.com/blog/lighthouse-13-0)). The LCP phases ("which part of LCP is slow") are the most actionable speed output there is.
- **Effort:** S.

### 17. Third-party script cost (chat widgets, review widgets, tag bloat) (built 2026-11-14 per tested page; 'used on one page only' not yet)
- **What:** a per-vendor table (chat, reviews, heatmaps, ads, fonts) with transfer size and main-thread time. Flag widgets that load on every page but are used on one.
- **Why:** small-business sites often carry 3–5 widgets. Lighthouse's `third-parties-insight` gives the data ([Lighthouse 13](https://developer.chrome.com/blog/lighthouse-13-0)).
- **How:** the Lighthouse JSON we already store. Free.
- **Effort:** S.

### 18. Service × location page coverage matrix (local)
- **What:** a grid of the client's services (from GBP categories, nav and schema) against the areas they serve. Each cell shows whether a dedicated, indexable, unique page exists, plus its GSC clicks. Flag near-duplicate city pages as doorway risk.
- **Why:** secondary summaries of Whitespark 2026 rank a dedicated page per service highly for AI and local visibility ([Whitespark](https://whitespark.ca/local-search-ranking-factors/) **(secondary)**). Google's spam policies name doorway pages ([Google spam policies](https://developers.google.com/search/docs/essentials/spam-policies)).
- **How:** crawl + SimHash (have) + GSC + client input for the service areas. Free.
- **Effort:** M.

### 19. Form UX deep check (built 2026-11-14: required fields, placeholder-only labels, input types, autocomplete; CAPTCHA type and the empty-submit error test not yet)
- **What:** field count, `type=email/tel`, `autocomplete` attributes (WCAG 1.3.5), visible labels (not placeholder-only), CAPTCHA type, an inline error test (submit empty in Playwright and read the messages), and phone/email alternatives.
- **Why:** Baymard's 2024 benchmark puts the average checkout at 11.3 form fields, and says most sites need only 8 ([Baymard, Jun 2024](https://baymard.com/blog/checkout-flow-average-form-fields)). The same "ask less" principle applies to quote forms.
- **How:** DOM + Playwright. Free.
- **Effort:** S.

### 20. Mobile ergonomics for local services (Partial)
- **What:**
  - tap targets ≥ 24×24 CSS px (WCAG 2.5.8) via axe `target-size`
  - a click-to-call `tel:` link visible in the mobile header or first screen
  - sticky call/book button
  - no horizontal scroll
  - font size readable without zoom
- **Why:** WCAG 2.2 AA requires 2.5.8 ([W3C Understanding 2.5.8](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html)). We check `tel:` only in the footer today (`checks.py`).
- **How:** Playwright at a mobile viewport. Free.
- **Effort:** S.

### 21. Mobile vs desktop parity (built 2026-11-14 for the key pages: text, links, canonical/robots)
- **What:** compare the rendered mobile and desktop versions: main text, internal links, headings, schema, images with alt.
- **Why:** Google indexes the mobile version, and content missing on mobile is effectively missing ([Google mobile-first indexing](https://developers.google.com/search/docs/crawling-indexing/mobile/mobile-sites-mobile-first-indexing)). The screenshot work in progress gives us both renders anyway.
- **How:** reuse the item 1 diff code. Free.
- **Effort:** M (S if built together with item 1).

### 22. Email domain authentication (SPF / DMARC / MX) (built 2026-11-14; DKIM not checked: selectors are unknown)
- **What:** DNS lookups for SPF, DMARC policy and MX, plus DKIM for common selectors.
- **Why:** contact-form and quote emails landing in spam lose leads silently. Gmail requires SPF or DKIM for all senders, and SPF + DKIM + DMARC for bulk senders ([Google sender guidelines](https://support.google.com/mail/answer/81126)). Web-design clients rarely know about this, and it is an easy win for an agency.
- **How:** DNS queries (dnspython). Free.
- **Effort:** S.

### 23. Hacked content / cloaking / blocklist check
- **What:**
  - fetch key pages with a Googlebot user-agent and with a browser user-agent, and diff them
  - scan for known spam patterns (Japanese keyword hack, pharma links, hidden links)
  - check URLs against Google's threat lists
- **Why:** hacked WordPress sites are common (item 9), and cloaking is a named spam policy ([Google spam policies](https://developers.google.com/search/docs/essentials/spam-policies)).
- **How:** our fetcher. For blocklists, the [Web Risk API](https://cloud.google.com/web-risk/docs) is the commercial-use route; the Safe Browsing Lookup API is for non-commercial use. Free tier / low cost.
- **Effort:** S–M.

### 24. Accessibility statement and legal-page check (built 2026-11-14)
- **What:** detect an accessibility statement page; and an imprint (Impressum) for DE/AT sites. The privacy page check already exists.
- **Why:** under the EAA, service providers must publish information on how their service meets the accessibility requirements ([Directive 2019/882, Art. 13 and Annex V](https://eur-lex.europa.eu/eli/dir/2019/882/oj)). This is cheap to check and easy to sell.
- **How:** link-text and URL heuristics. Free.
- **Effort:** S.

### 25. Conversion tracking presence + conversions per page
- **What:**
  - detect GA4 / Google Ads / Meta tags
  - check that key events exist (form submit, `tel:` click, booking) where GA4 is connected
  - show conversions per landing page next to the SEO issues
- **Why:** this is needed for item 7. Without it, "impact" is guesswork.
- **How:** GA4 Data API (free; open question #8) + page tag detection (duplicate Google tags are already in progress).
- **Effort:** M.

### 26. First-screen "5-second test" rubric (Partial: first-screen CTA and Claude design review in progress)
- **What:** Claude reads the mobile and desktop first-screen screenshots and answers a fixed rubric: what is offered, for whom, where (local), why choose them, what to do next, and whether there is proof. Score each 0–2.
- **Why:** in NN/g's eyetracking work, 57% of viewing time went to the first screenful and 74% to the first two ([NN/g](https://www.nngroup.com/articles/scrolling-and-attention/)).
- **How:** screenshots (in progress) + Claude with a fixed rubric, so the results can be repeated.
- **Effort:** S.

### 27. Trust-signal inventory for local services (Partial: social proof exists)
- **What:** licences and insurance, guarantees, years in business, real team or work photos (images reused across many unrelated sites as a stock-photo hint), review widget freshness (the date of the newest review shown), and case studies with real places.
- **Why:** review recency matters to buyers (item 4). A review widget whose newest review is 2 years old works against the site.
- **How:** DOM + Claude classification. Free.
- **Effort:** S.

### 28. Lost-URL check before and after redesigns (Wayback) (built 2026-11-14: `seo lost-urls`, Site audit → Old addresses)
- **What:** list historic URLs from the Wayback CDX API. Flag the ones that now return 404 without a redirect, weighted by backlinks and GSC history.
- **Why:** it supports the rebuild verdict (item 8) and protects redesign launches, which are a web-design agency's core business. Listed as "not built" in `free-data-sources.md`.
- **How:** Wayback CDX (free, no key).
- **Effort:** M.

### 29. Keyword cannibalization upgrade: semantic clusters (Partial: GSC-based cannibalization exists in `keywords.py`)
- **What:** add embedding-based page similarity, so pages that compete on topic are found even without shared queries. Show a cluster map.
- **Why:** Screaming Frog 22.0 added semantic similarity, clustering and a cluster diagram ([SF 22](https://www.screamingfrog.co.uk/seo-spider-22/)).
- **How:** local embeddings (already planned for keyword clusters). Free.
- **Effort:** M.

### 30. Social preview validation (built 2026-11-14: loads, is an image, pixel size, file size; a rendered preview card in the report not yet)
- **What:** check that the OG/X image URL returns 200, check its size and ratio, show a rendered preview card in the report.
- **Why:** Screaming Frog 25.0 added a Social tab with exactly these checks ([SF 25](https://www.screamingfrog.co.uk/blog/seo-spider-25/)).
- **Effort:** S.

### 31. Microdata / RDFa structured data parsing (built 2026-11-14 without extruct: schema.org types, logo and sameAs)
- **What:** read schema in all formats, not only JSON-LD. Many older WP themes use microdata.
- **How:** extruct (BSD; listed in `free-data-sources.md`).
- **Effort:** S.

### 32. Readability grade on service pages (UX only) (built 2026-11-14: homepage and money pages, grade 11+)
- **What:** reuse the `blog.py` Flesch functions for all indexable pages, and flag service pages above about grade 10.
- **Why:** helps conversion and clarity. **Not** a ranking factor (see Claims to avoid).
- **Effort:** S.

### 33. Citations: add Apple Business Connect and Bing Places checks (Partial: `citations.py` checklist exists)
- **What:** add Apple Business Connect and Bing Places, and the AI-relevant directories, to the checklist. Where a public listing URL exists, auto-check its NAP.
- **Why:** 2026 local audits now cover Apple Maps and Bing too, and summaries of Whitespark 2026 report citations mattering more for AI search ([Whitespark](https://whitespark.ca/local-search-ranking-factors/) **(secondary)**).
- **How:** semi-manual; BrightLocal and Whitespark citation tools are paid.
- **Effort:** M.

### 34. Page weight / CO2 estimate
- **What:** bytes per page and a CO2 estimate by template.
- **Why:** some clients care, and Screaming Frog has had a carbon rating since 20.0 ([release history](https://www.screamingfrog.co.uk/seo-spider/release-history/)). Low priority: present it as an estimate from a model (Sustainable Web Design), not a measurement.
- **Effort:** S.

### 35. Query fan-out coverage (experimental)
- **What:** for a priority topic, have an LLM list the sub-questions an AI answer would cover, then check which ones the site answers.
- **Why:** JetOctopus shipped a "Fan-Out Analyzer" in H1 2026 ([JetOctopus](https://jetoctopus.com/jetoctopus-h1-2026-results-h2-vision/)). There is **no published evidence** that coverage scores predict citations, so show it as content ideas, not a score.
- **Effort:** M.

### Already have (excluded from the list above)
AI crawler access in robots/firewall, llms.txt, Content-Signal, AI visibility tracking, Copilot citations via Bing AI Performance export (partly built), schema validation, Core Web Vitals lab + field, GSC decay/CTR gaps/rank tracker, Maps grid (DataForSEO), GSC cannibalization, `javascript:` links, crawl drift, SSL/domain/nameserver watch, NAP consistency + citations checklist, log bot analysis, MCP server, approval queue → publish → verify, and everything listed as "being added now" in the brief (accessibility failures via Lighthouse, screenshots, overlays, design findings, the 45-page-style PDF).

---

## Report design: what the best audits do

- **Three outputs from one audit, chosen by reader.** Sitebulb's PDF builder suggests scores and graphs only for executives, a prioritised hint list for developers, and a reduced report for prospects ([Sitebulb prioritisation](https://sitebulb.com/prioritization/)). Our 45-page PDF should come with a 1-page executive version and a developer task list (CSV/markdown) built from the same data.
- **Every finding card answers four things:** what it is, why it matters, how to fix it, and how big it is. Sitebulb hints carry the URL count, % of the site, and indexable vs non-indexable counts ([Sitebulb help](https://support.sitebulb.com/en/articles/9854034-about-sitebulb-hints)). Ahrefs links each count straight to the affected URLs ([Ahrefs Academy](https://ahrefs.com/academy/how-to-use-ahrefs/site-audit/sa-overview)).
- **Severity is explained, not asserted.** NN/g rates usability problems on frequency, impact and persistence ([NN/g](https://www.nngroup.com/articles/how-to-rate-the-severity-of-usability-problems/)). Show the three factors, plus a screenshot as evidence, on each UX/CRO finding.
- **Issue type separate from priority.** Screaming Frog 25 separates type (Issue / Warning / Opportunity) from priority (High / Medium / Low), and both are configurable ([SF 25](https://www.screamingfrog.co.uk/blog/seo-spider-25/)). "Opportunity" lets the report include growth ideas without inflating the "errors" count.
- **Exec summary of 3–5 bullets, then an impact/effort roadmap in phases** (quick wins first). This is common practitioner guidance ([Prateeksha](https://prateeksha.com/blog/technical-seo-audit-presentation-clients-understand) **(secondary)**). Our impact/effort matrix is already planned; put the phase-1 list on page 2.
- **"Since last audit" block.** New / fixed / regressed counts and a health trend chart (Ahrefs change columns; Sitebulb's audit comparison with clickable history charts that go into reports ([Sitebulb](https://sitebulb.com/prioritization/))). One-off PDFs can't show this. Our monitoring can.
- **Peer benchmark, not only absolute scores.** Baymard reports each site against a large benchmark set ([Baymard](https://baymard.com/research/homepage-and-category-usability)). Use item 5's competitor panel early in the report.
- **Group by template.** "Fix the service-page template → 140 pages fixed" (item 6) is clearer and cheaper to quote than 140 rows.
- **Honest scope and method section.** What was crawled, the sample per template, tools and versions, what automation can't detect (accessibility, especially), and the data dates. The W3C evaluation report template is a good skeleton ([W3C](https://www.w3.org/WAI/test-evaluate/report-template/)).
- **Money as ranges with assumptions** (item 7), never a single forecast.
- **A clear verdict.** Fix vs rebuild (item 8), with effort in hours or price bands. Practitioner write-ups agree the audit should precede and decide the redesign ([Lowcode](https://www.lowcode.agency/blog/what-is-a-website-audit-vs-a-website-redesign) **(secondary)**).
- **Interactive web report, with the PDF as an export.** Screaming Frog 25's custom dashboards export for stakeholder presentations ([SF 25](https://www.screamingfrog.co.uk/blog/seo-spider-25/)). SE Ranking's report builder exports PDF/XLS/HTML and schedules emails ([SE Ranking](https://seranking.com/seo-report-template.html)). A live link lets each finding open its affected URLs and a "propose fix" button, which a PDF can't do. No study found showing web reports convert better than PDFs; this is a usability argument.
- **Prospect lead magnet.** SEOptimer's main draw for agencies is a branded PDF plus an embeddable "enter your URL" audit form that captures leads ([G2 listing](https://www.g2.com/products/seoptimer/) **(secondary)**). Our one-page prospect snapshot could get the same embed.
- **Before/after mockups and video walkthroughs:** widely used, but evidence of effect is anecdotal (see Claims to avoid). If used, generate them from our own screenshots plus Claude's design proposal, so they come at near-zero marginal cost.

## Dashboard UI patterns worth copying

1. **One health score with a published formula and labelled bands.** Ahrefs: % of internal URLs with no error-level issue, banded Weak 0–30 / Fair 31–70 / Good 71–90 / Excellent 91–100 ([Ahrefs help](https://help.ahrefs.com/en/articles/1424673-what-is-health-score-and-how-is-it-calculated-in-ahrefs-site-audit)). Show the formula in a tooltip.
2. **Crawled-pages status bar** under the score: healthy / with issues / broken / redirects / blocked, as one stacked bar ([Semrush overview](https://www.semrush.com/kb/540-site-audit-overview)).
3. **Top-10 issues table** with colour severity chips (red error, yellow warning, blue notice), affected count, and change columns (New / Fixed / Δ). Every number is a link to the filtered URL list ([Ahrefs Academy](https://ahrefs.com/academy/how-to-use-ahrefs/site-audit/sa-overview)).
4. **Thematic cards with their own mini-scores:** Crawlability, Speed (field), Accessibility (A / AA), Local, AI readiness, Security, Content. Semrush has thematic reports ([Semrush](https://www.semrush.com/kb/540-site-audit-overview)), Sitebulb per-report scores ([Sitebulb](https://sitebulb.com/features/audit-scores/)), Lumar separate A / AA / AAA scores ([Lumar](https://www.lumar.io/platform/accessibility-metrics/)).
5. **Sparkline trend on every score and every issue.** Lumar keeps a trend line per score, category and issue. Sitebulb's history datapoints are clickable.
6. **Segment switcher at the top** that recalculates every widget and the score (Ahrefs segments; item 6).
7. **"AI readiness" kept separate from "AI visibility."** Semrush shows an AI Search Health score plus a "Blocked from AI Search" page count ([Semrush KB](https://www.semrush.com/kb/1601-ai-search-health-audit)). Put our *measured* citations (AI visibility tracking) beside it, clearly labelled, so readiness isn't mistaken for results.
8. **Issue drawer:** what / why / how, the affected URLs, "seen since" date, and our differentiator: a **"Propose fix" button** that drafts the change into the approval queue, then a "Verified live" badge after publishing. No competitor closes this loop.
9. **Alert sensitivity levels** (Low / Medium / High / Always), and alerts only for unexpected changes. Conductor separates tracked changes from alerts and warns against alerting on everything ([Conductor](https://www.conductor.com/docs/monitoring/configuring-alerts/)). `drift.py` already marks approved changes as expected.
10. **Per-page timeline with snapshots** (Conductor's "view snapshot" per change) on the page inspector.
11. **"What to do next" panel:** the 3 highest impact-per-effort open items, each with an estimated time. This turns the dashboard into a to-do list rather than a status report.
12. **Custom, exportable dashboard widgets** (Screaming Frog 25), so the agency can build a client-specific overview and export it as slides or a PDF page.
13. **Email digest** that mirrors the dashboard: score Δ, new/fixed issues table, top next action ([SF 24](https://www.screamingfrog.co.uk/blog/seo-spider-24/)).

## Claims to avoid

- **"Add llms.txt / AI files / chunk your content / special schema to appear in Google's AI features."** Google's guide says these are not needed, that Google Search ignores AI text files, and that "there's no special schema.org markup you need to add" ([Google AI optimization guide](https://developers.google.com/search/docs/fundamentals/ai-optimization-guide)). Keep our llms.txt check, but present it as "for other AI services, no proven effect".
- **"Schema markup gets you cited by AI."** Ahrefs tracked 1,885 pages that added JSON-LD against matched controls. It found no clear positive effect on AI Overview, AI Mode or ChatGPT citations, though only for already-cited pages ([Ahrefs, May 2026](https://ahrefs.com/blog/schema-ai-citations/)). Recommend schema for rich results and entity clarity only.
- **"An AI readiness score means you will be cited."** Semrush's AI Search Health measures access and technical readiness, not citations ([Semrush KB](https://www.semrush.com/kb/1601-ai-search-health-audit)). Label any readiness score as readiness.
- **"This widget/overlay makes your site ADA/WCAG compliant."** The FTC fined accessiBe $1 million in 2025 and barred unsupported compliance claims ([FTC, Apr 2025](https://www.ftc.gov/news-events/news/press-releases/2025/04/ftc-approves-final-order-requiring-accessibe-pay-1-million)).
- **"Passed our accessibility scan = compliant" / "Lighthouse accessibility 100 = compliant."** The score is a weighted subset of automated audits ([Chrome docs](https://developer.chrome.com/docs/lighthouse/accessibility/scoring)). Automated coverage is partial: Deque's vendor figure is 57% by issue volume, about 16 of 50 AA criteria ([Deque](https://www.deque.com/automated-accessibility-testing-coverage/)).
- **"Raise your Lighthouse performance score to rank higher."** Google uses Core Web Vitals field data within its ranking systems, and relevance still dominates ([Google page experience](https://developers.google.com/search/docs/appearance/page-experience)). Report field CWV pass/fail first and lab scores as diagnostics.
- **"Add more words / improve readability score / text-to-HTML ratio for rankings."** Google's John Mueller has said word count and reading-level scores are not ranking factors ([SEJ](https://www.searchenginejournal.com/word-count-not-a-quality-factor/397288), [SER](https://seroundtable.com/google-reading-levels-algorithm-search-25157.html)) **(secondary reports of his statements)**. Keep readability as a UX metric only.
- **"AI-written content gets penalised" / AI-detector percentages.** Google's guidance targets quality, not how content was produced ([Google, Feb 2023](https://developers.google.com/search/blog/2023/02/google-search-and-ai-content)). OpenAI withdrew its own AI-text classifier for low accuracy ([OpenAI](https://openai.com/index/new-ai-classifier-for-indicating-ai-written-text/)). Don't put "AI content %" in client audits as a defect.
- **Single-number traffic or revenue forecasts from a fixed CTR curve.** CTR shifts by device, brand and SERP features ([AWR](https://www.advancedwebranking.com/blog/ctr-google-2025-q4)), and AI summaries roughly halve clicks on classic results when shown ([Pew](https://www.pewresearch.org/short-reads/2025/07/22/google-users-are-less-likely-to-click-on-links-when-an-ai-summary-appears-in-the-results/)). Use ranges.
- **"A Loom video audit doubles your close rate."** I found only self-reported anecdotes, and one freelancer reported the opposite after switching to written proposals ([example](https://www.pravinkumar.co/blog/stopped-video-proposals-webflow-clients-2026)). Test it on our own pipeline.
- **Repeated review statistics without a source** (e.g. "73% won't use a business with under 30 reviews"). I could not trace this to BrightLocal, and similar numbers are misattributed across blogs. Quote only from the original survey page.
- **"EAA fines of €X are already hitting small businesses."** I found no authoritative enforcement-outcome source. Several blog figures are unsourced. Fines are set per member state, and microenterprise service providers are exempt ([Directive 2019/882](https://eur-lex.europa.eu/eli/dir/2019/882/oj)).
- **Precise local-ranking-factor percentages as fact.** Whitespark's numbers come from an expert survey, not measurement, and the secondary summaries disagree. Cite them as "experts rank…", not "Google weights…".
