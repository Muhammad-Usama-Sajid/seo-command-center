# Free data sources and projects the tool does not use yet

Saved 2026-11-13. The list from the conversation about free data, before the deep research. Estimates are
judgment, not measurements. "Status" is updated as items are built.

## Free sources (most useful first)

| Source | Cost / setup | What it gives | Helps | Status |
|---|---|---|---|---|
| Bing Webmaster Tools API | Free key; site in Bing (import from Search Console in one click) | Search volumes (Bing's own, a good guide), backlinks to your site automatically, crawl and index stats | Keyword research, backlinks | Not built (needs key) |
| Search Console URL Inspection | Free, ~2,000 checks per day per property; already connected | Every important page's index status nightly: indexed or not, and why | Indexing | Partly (used only by the live check) |
| Wayback Machine (Internet Archive CDX) | Free, no key | Every old address a site had (redirect maps, lost pages), competitors' page history | Redesigns, lost backlinks | Built 2026-11-14 (`seo lost-urls`) |
| Chrome UX Report History API | Same free Google key as PageSpeed | 6 months of real-visitor speed trends without running tests | Speed | Not built |
| Common Crawl index | Free, no key | A competitor's list of pages (content gaps) | Competitors | Not built |
| Google Places API | Free monthly quota, card needed | Reviews, ratings, Business Profile vs nearby competitors | Local SEO | Not built (open question #11) |
| Google Business Profile API | Free; apply and wait for Google's approval | Read your own profile; review-reply drafts into the approval queue | Local SEO | Not built |
| Google Analytics 4 Data API | Free | Conversions per page | Results in money | Not built (open question #8) |
| Tranco list | Free download | Popularity rank of the top 1 million domains | Prospects, link sources | Not built |

## Free GitHub projects

| Project | License | Adds |
|---|---|---|
| axe-core (Deque) | MPL-2.0 | Full accessibility (WCAG) audit through the tool's own browser |
| extruct | BSD | All structured-data formats (microdata, RDFa), not only JSON-LD |
| cdx_toolkit | Apache-2.0 | One library for the Wayback Machine and Common Crawl |

## Backlinks, honestly

- Your own site, free: Search Console links (export), Bing Webmaster (API), Ahrefs Webmaster Tools (free for verified
  sites, export only). The tool imports the exports; Bing can be automatic.
- Competitors: no good free source. Common Crawl's link graph is domain-level, updated a few times a year and huge.
  In practice: DataForSEO, Ahrefs or Semrush.

## Estimated effect (judgment)

| Area | Now | With these free sources |
|---|---|---|
| Keyword research | ~30% | ~55% (Bing volumes) |
| Indexing visibility | partial | large gain (URL Inspection for every important page) |
| Local SEO | ~20% | ~50% (Places API) |
| Overall | ~60% | ~70%; DataForSEO would take it to ~85% |

Planned order: URL Inspection index report and Wayback old addresses (nothing needed from the owner), then Bing
Webmaster and real-visitor speed history (free keys), then the axe-core accessibility audit.

## Deep research (2026-11-13)

Findings from articles, news, YouTube and X are added below when the research is done.

### 1. Practitioners (YouTube, X, Reddit, newsletters): report received 2026-11-13

X and YouTube pages could not be opened directly; those points come from write-ups and search snippets.

| Finding | Evidence | Source | Build idea |
|---|---|---|---|
| Search Console: AI Mode queries show up as long conversational queries and odd follow-ups ("yes, pricing") | Anecdote (Mueller thread) | seroundtable.com/google-search-console-ai-mode-queries-41821.html (Aug 2026) | Conversational-query segment feeding AI-visibility prompts |
| Search Console generative AI report live since 11 Aug 2026: impressions only, by page/country/device; not in the API | Confirmed | seroundtable.com/google-search-console-ai-report-live-41850.html | CSV import |
| Search Console hourly data in the API since Apr 2025 (~10 days); branded-queries filter (domain properties) since Nov 2025 / Mar 2026 | Confirmed | developers.google.com/search/blog/2025/04/san-hourly-data | Same-day alerts in Launch Mode and Site Watch |
| num=100 removed 8-10 Sep 2025: impressions fell, average position rose | Data | many trackers | Data-break markers on charts and reports |
| Bing Webmaster AI Performance (preview ~Feb 2026): Copilot citations, cited pages, grounding queries; no clicks | Confirmed (API unconfirmed) | searchinfluence.com/blog/bing-ai-performance-report-copilot-citations/ | Bing connector; grounding queries = real prompts |
| GA4 "AI Assistant" channel since 13 May 2026; ChatGPT sessions fell ~46% from 9 Oct 2026 as links lost their tags (traffic moved to Direct) | Data (LLM Pulse, Adobe) | llmpulse.ai/blog/chatgpt-referral-traffic-fell/ | GA4 import + data-break marker |
| ChatGPT runs 2+ fan-out searches on ~90% of prompts; ~33% of cited pages rank only for a fan-out query | Data (Growth Memo, Mar 2026, preview only) | Kevin Indig | Fan-out coverage check in briefs |
| Google's AI search guide (15 May 2026): llms.txt, "chunking" and AI-specific rewrites not needed; Ahrefs: 97% of llms.txt files never requested | Official + data | ahrefs.com/blog/llmstxt-study/ | Make the llms.txt check informational only |
| Self-promotional "best X" listicles: cited but not recommended 69% of the time; sites relying on them lost traffic in 2026 updates | Data (Lily Ray, 17 Jun 2026, small) | lilyraynyc.substack.com/p/why-calling-yourself-the-best-could | Track "recommended" vs "cited"; flag self-promo listicles |
| Branded web mentions correlate 0.664 with AI Overview visibility vs 0.218 for backlinks | Correlation (Ahrefs, 75k brands) | ahrefs.com/blog/ai-overview-brand-correlation/ | Brand-mention tracking |
| AI Overviews and clicks: Ahrefs -58% top-result CTR; Seer: cited brands +35% CTR; field study -38% | Data (different methods) | Ahrefs Feb 2026, Seer 2026, SEJ | Context for reports |
| Updates: core Dec 2025, Mar 2026, May 2026; Discover core Feb 2026; spam Jun and Aug 2026 | Confirmed dates | Search Status Dashboard | Data-break markers |
| Reviews policy Apr 2026: no staff quotas, no asking for specific content/staff names | Confirmed | ppc.land | Review-request template check |
| Business Profile Q&A removed Dec 2025, replaced by Gemini "Ask Maps" (worldwide May 2026) drawing on profile, reviews and website | Confirmed | seroundtable | Check site facts match the profile |
| Local: review recency now the top review factor; keywords in reviews contested | Survey (Whitespark 2026) + data (Sterling Sky) | whitespark.ca | Review-velocity tracking |
| Places API free allowance since Mar 2025: 10k Essentials / 5k Pro / 1k Enterprise calls a month | Confirmed (tier of rating fields unchecked) | Google Maps Platform | Review tracking vs top-3 competitors |

Their top 10 to build: data-break markers; Bing Webmaster connector; striking-distance refresh queue; conversational-query
segment; AI "recommended vs cited" + source types; GA4 import with AI channel; review-velocity tracker; fan-out coverage in
briefs; risk checks (self-promo listicles, doorway city pages, scaled thin pages; llms.txt informational); hourly GSC data
in Launch Mode and Site Watch.

### 2. Local SEO and AI-answer data: report received 2026-11-13 (prices from official pages, fetched that day)

**Google Places API (New)**: since 1 Mar 2025, a free allowance per SKU (developers.google.com/maps/billing-and-pricing/pricing).
Rating and review count are "Enterprise" fields: 1,000 free calls a month, then $20-35 per 1,000. Text Search returning
place IDs only: unlimited free. Billing account required; set quotas. **Terms: ratings, names and reviews may not be stored;
only place IDs.** So no rating history from Places: refetch live, keep history only for the client's own data (Business
Profile API).

**Google Business Profile API**: apply via the contact form ("Basic API Access"); profile verified 60+ days with a website;
agencies managing a client's profile qualify; approval ~14 days per Google, sometimes no answer. Gives calls, direction
requests, website clicks, impressions, search keywords, reviews, posts. The Q&A API ended 3 Nov 2025. Best source for each
client's own reviews and metrics (storable: it's their data).

**Maps rank grids**: DataForSEO Google Maps SERP $0.0006 per search (standard queue) = **$0.015 per 5x5 grid**; $50
minimum top-up (unconfirmed). No reliable free method. Google sued SerpApi (Dec 2025) over bypassing its bot protection;
most claims dismissed Jul 2026, one survived: don't scrape Google yourself, buy from a provider.

**Listings and reviews**: Yelp API has no free tier ($229+/month); Foursquare 500 free calls/month (unconfirmed, page
conflicting); Apple Business Connect API partners only; Bing Places no public API found; OpenStreetMap Overpass free (finding
competitors); Trustpilot and Facebook ratings effectively closed.

**AI visibility, first-party (free)**: Bing AI Performance (preview since 10 Feb 2026; citations, grounding queries, cited
pages, since Jun 2026 intents/topics/citation share; CSV export, API unconfirmed); Search Console Generative AI report
(impressions only, AI Overviews + AI Mode together, data from 18 May 2026); GA4 AI Assistant channel (13 May 2026);
utm_source=chatgpt.com (may have dropped Oct 2026).

**APIs that return AI answers (cost per check, ~1 search + ~2k tokens)**:

| API | Est. per check | Free | Storage terms |
|---|---|---|---|
| Gemini 2.5 Flash-Lite + Google Search grounding | ~$0.001 | 1,500 grounded requests/day free (paid tier) | Don't store answer text; store derived metrics only |
| Perplexity Agent API web_search | ~$0.003-0.005 | none | check |
| OpenAI gpt-5-nano + web search | ~$0.011 | none | outputs owned by customer (not re-read) |
| Claude Haiku 5.5 + web search | ~$0.011-0.03 | none | outputs owned by customer (not re-read) |

API answers are a proxy for what people see in the apps (different models, personalization).

**How stable AI answers are**: SparkToro/Gumshoe (Jan 2026, 2,961 runs): the same list twice <1% of the time; whether a
brand is included is fairly stable, its position is noise. arXiv 2603.08924 (Mar 2026): report citation share with
confidence intervals. Practice: 3-5 runs per prompt, track inclusion rate, not rank; flag only changes beyond the noise band.

**Cheapest reliable stack for 1 agency with ~20 clients: about $20-45 a month**
- Local, ~$2-8: Business Profile API (free) + Places within free caps (~880 calls/month for 20 clients + 10 competitors each,
  weekly) + DataForSEO Maps grids (20 clients x 5 keywords x 5x5 weekly ≈ $6) + Overpass.
- AI visibility, ~$15-35: 20 clients x 15 prompts x 3 runs/month per engine: Gemini ~$1, Perplexity ~$3-5, OpenAI ~$10,
  Claude optional ~$10-25; plus the free Bing, Search Console and GA4 AI data.

### 3. Free data APIs: report received 2026-11-13

| Source | What it gives | Free limits / setup | Fit |
|---|---|---|---|
| **Google Ads API keyword planning** | Google search volumes (12-month average + monthly for up to 4 years), competition, bid ranges | Developer tokens retired 9 Sep 2026: access now via a Google Cloud project; **Basic access (15,000 ops/day) auto-approved within minutes** after brand verification; Explorer access excludes keyword planning. Whether volumes come as ranges without ad spend: unconfirmed, needs a live test | **High**: the only free official Google volumes |
| **Microsoft Advertising GetKeywordIdeas** | Bing monthly searches, competition, bids, up to 3,000 ideas per call | Free developer token (Ads account); whether it needs spend: unconfirmed | Medium-high |
| **Search Console hourly data** | `HOUR` dimension, `dataState=hourly_all`, ~10 days | Free (already connected) | Medium-high: alerts within hours of a launch or redirect change |
| **Search Console Generative AI report** | AI Overviews + AI Mode impressions by page/country/device; launched 3 Jun 2026, all sites by 31 Aug 2026 | Not in the API: CSV import | High |
| **Common Crawl host/domain web graphs** | Quarterly harmonic-centrality and PageRank ranks; domain-level "who links to whom" (latest checked: Jul 2026; Aug-Oct 2026 listed) | Free over HTTPS, but files are 2-10 GiB | Medium (heavy) |
| **SerpApi** | Google results incl. SERP features and local pack | 250 free searches/month | Medium (spot checks) |
| **Serper** | Google results | 2,500 free queries (likely one-time) | Medium (reserve) |
| **Wikimedia pageviews** | Daily/monthly views per article since 2015 | Free, descriptive User-Agent, 200 requests/min | Medium (seasonality) |
| **Google Safe Browsing v4** | Is a site flagged as malware/phishing | Free but "non-commercial use only"; commercial = Web Risk | Medium (hacked-site checks; check terms) |
| Google Trends API | 5 years, consistent scaling | Alpha, apply; no quota published | Medium (apply, don't rely on it) |
| Majestic Million | Top 1M domains by referring subnets, CC BY | Free CSV | Low-medium |
| Bing AI Performance additions | Intents, Topics, Citation Share, Compare (16 Jun 2026) | CSV; API unconfirmed | Update our import |

**Not usable**: Google Custom Search JSON API (closed to new customers, shuts down 1 Jan 2027); Bing Search APIs (retired
11 Aug 2025); Ahrefs API (paid only); Moz free tier (unconfirmed, tiny); Brave (free tier reportedly replaced by credit);
YouTube Data API (no autocomplete); HTTP Archive on BigQuery (risk of a large bill).

**Conflict to resolve before building Gemini checks**: report 2 says paid-tier grounding allows storing derived metrics;
report 3 quotes the 23 Mar 2026 terms forbidding users to "cache... analyze... or otherwise learn from" grounded results.
Until the terms are read in full, Gemini is not used for tracking citations.

Their top 8: Google Ads API volumes; Search Console Generative AI CSV; hourly Search Console data; Microsoft Ads keyword
ideas; Common Crawl graphs; SerpApi/Serper free tiers for spot checks; Wikimedia pageviews; Safe Browsing.

### 4. Open-source projects: report received 2026-11-13 (stars/licence/last push checked with gh)

Most "free Semrush/Ahrefs" repos (open-seo 27.5k stars, geo-grid repos) are front ends on paid DataForSEO. The real value
is open data and free official APIs.

| Project | Licence, activity | What we'd use it for | Value |
|---|---|---|---|
| **ai-robots-txt/ai.robots.txt** | MIT, pushed 2026-11-12, 4.3k stars | Updatable list of AI bots (operator, training/search/user, respects robots?) plus the new IETF "aipref" robots.txt tokens (reported: Google and Bing support since Oct 2026, unverified here) | High: bot list for logs and robots audit |
| **commoncrawl/cc-webgraph** (rank + edge files) | Apache, 2026-11 | Free authority score, referring domains, link intersect from quarterly domain graph | High (heavy downloads) |
| **BERTopic / KeyBERT** | MIT, active | Topic clusters of Search Console queries with readable labels | High |
| **GLiNER** + Wikidata search | Apache, active, CPU | Entity/topic coverage of pages, gaps vs competitors | High |
| **pySHACL** + schema.org shapes (+ pyld) | Apache/BSD, active | Validate structured data against the schema.org vocabulary; schemarama's idea of "Google feature" shapes (archived) | Medium-high |
| **elmohq/elmo** | MIT, active, 598 stars | Ideas for AI visibility: citation gaps, share of voice, auditable metrics | Medium-high (ideas) |
| **search-console-mcp**, **seo-monster**, **mcp-gsc** | MIT | Ideas: Bing Webmaster data, GA4 AI referrals, CrUX history in an MCP | High (ideas) |
| **AnswerDotAI/llms-txt** (spec v2, Aug 2026) | Apache | Generate/validate llms.txt (informational only, see report 1) | Medium |
| **monperrus/crawler-user-agents** + vendors' IP-range JSON | MIT | Verify bot visits are genuine | Medium |
| **enthec/webappanalyzer** | GPL-3.0 (load as data only) | Technology detection for Prospect Snapshot | Medium |
| advertools, unlighthouse, LibreCrawl, seonaut | MIT | Ideas: Lighthouse per page template, crawl comparison, check lists | Low-medium |
| networkx (already common) | BSD | Internal PageRank per page next to Search Console clicks | Medium |

Not available as usable open source: geo-grid trackers, Business Profile audits, NAP checkers (all wrap paid APIs);
JS-render diff and hreflang validators (reimplement with our Playwright inspector). Abandoned: pytrends (archived),
spaCy-entity-linker, REL, schemarama.

Idea from this report: cluster keywords by **shared ranking URLs in Search Console** (no paid SERP data needed).

Their top 8: ai.robots.txt feed + IP verification; Common Crawl ranks/edges; Bing Webmaster API (+ IndexNow, already in the
tool as opt-in); BERTopic + URL-overlap clustering; GLiNER + Wikidata; pySHACL + schema.org shapes; elmo ideas;
webappanalyzer.

### 5. Core SEO changes 2025-2026: report received 2026-11-13 ([C] = confirmed on an official page, [R] = industry reports)

**Updates [C]** (status.search.google.com): core Mar 13 2025, Jun 30 2025, Dec 11 2025, Mar 27 2026, May 21 2026, and
**November 2026 core update rolling out since Nov 10**; Discover core Feb 5 2026; spam Aug 26 2025, Mar 24, Jun 24, Aug 18,
Sep 24 2026. Recovery: assess the whole site, no quick fixes, recovery takes months; small unannounced core updates can lift
improved sites (core-updates doc, Dec 2025).

**Spam policies [C]**: manipulating generative AI answers is spam (May 15 2026); scaled content explicitly includes mass AI
pages; **back button hijacking** is a violation (enforced Jun 15 2026); fake/undisclosed incentivized reviews in review
snippets (Jul 24 2026); manual actions can come from spam reports (Apr 2026).

**Rich results gone [C]**: FAQ (all sites, May 7 2026), HowTo (2023), Book Actions, Course Info, ClaimReview, Estimated
Salary, Learning Video, Special Announcement, Vehicle Listing (Jun 2025), Practice Problem (Nov 2025); Dataset only in
Dataset Search; breadcrumbs desktop-only. New/changed: loyalty programs, Organization-level shipping, merchant fields
(`priceType`, `validForMemberTier`, `returnPolicyCountry` required, `hasAdultConsideration`, `Product.category`),
DiscussionForum/QAPage properties, VideoObject `creator`.

**Crawling and rendering [C]**:
- **Googlebot reads only the first 2 MB of HTML** (per URL incl. headers; each JS/CSS file separately; PDFs 64 MB). Keep
  title, meta, canonical and JSON-LD near the top (crawler blog, Mar 2026).
- JavaScript (Dec 2025): non-200 pages may not be rendered; a noindex in the raw HTML can stop rendering; a JS canonical
  must match the raw HTML one.
- Robots meta outside `<head>` is obeyed (Mar 2026).
- CDN guidance (Nov 11 2026): don't challenge all bots; 429/503 for at most 1-2 days; never 403 Googlebot.
- Google plans a shared AI-training opt-out signal in robots.txt (IETF AIPREF) in 2027 (Oct 30 2026). New crawler
  Google-Agent (Mar 2026); IP ranges moved to /crawling/ipranges.

**Appearance [C]**: image thumbnails from schema image + og:image (no logos or text-heavy images); favicon formats listed
(Aug 2026); "Read more" deep links need content visible on load and the URL fragment kept; hyphens over underscores.

**AI features [C]** (AI optimization guide, May 15 2026): "Optimizing for generative AI search ... is still SEO"; only
requirement is indexed + snippet-eligible; **llms.txt, chunking, AI rewrites and special schema not needed**. Search
Console has a site-wide generative-AI include/exclude setting (Oct 2026). nosnippet/max-snippet:0 also removes a page from
AI Overviews. AI content: fact-check titles, descriptions, structured data and alt text too.

**Core Web Vitals**: thresholds unchanged (INP 200 ms); CrUX adds experimental soft-navigation metrics (Oct 2026). Chrome
HTTPS-first warning on HTTP-only sites (Chrome 154, Oct 2026) [R].

**Bing [C]**: sitemap `lastmod` must be the real content date; `changefreq`/`priority` ignored; supports data-nosnippet;
AI Performance (Feb 2026), Topics Portfolio (Oct 2026).

**Checks to change in our audit**: rewrite/drop `faq_no_schema`; mark FAQ, HowTo, Course, ClaimReview etc. as "no rich
result" in schema_rules (missing fields not errors); llms.txt checks info-only; 2 MB hard error (critical tags after byte
2,000,000); update merchant fields; show context and source per finding, not just a score.

**Checks to add**: raw vs rendered noindex/canonical mismatch; soft 404 in single-page apps; robots meta in body; Googlebot
vs browser response (403/challenge) with IP verification; back-button hijacking; og:image/schema image quality; favicon
format; "Read more" readiness; identical sitemap `lastmod`; self-serving review markup; HTTP-only severity up; robots.txt
percent-encoding; nosnippet note; update-date overlay on charts; underscores in URLs (exists); doorway/scaled location pages.

**Remove**: changefreq/priority advice, any FID mention, "add schema for AI visibility" advice.

### 6. AEO / GEO evidence: report received 2026-11-13

**Proven (large data or official docs)**
- Being retrievable is the gate: Google needs no special files, markup or schema for AI features (ai-features doc;
  blog 2025-05-21). nosnippet/data-nosnippet/max-snippet also limit AI features. Blocking OAI-SearchBot removes a site
  from ChatGPT search; GPTBot is training only; ChatGPT-User and Perplexity-User may ignore robots.txt; Anthropic's
  ClaudeBot, Claude-User, Claude-SearchBot obey it. **Major AI crawlers don't run JavaScript** (Vercel/MERJ, Dec 2024).
- Google rank explains only part of AI Overview citations: 38% of cited URLs are in the top 10, 31-37% outside the top 100
  (Ahrefs, Mar 2026, 863k keywords). Ranking for fan-out sub-queries correlates 0.77 with being cited (Surfer).
- Off-site brand mentions correlate 0.664 with AI Overview visibility vs backlinks 0.218 (Ahrefs, 75k brands; correlation).
- AI Overviews cut clicks: Pew 8% vs 15% clicks, 1% inside the summary; Ahrefs -58% position-1 CTR.
- AI answers are unstable: the same brand list <1 in 100 runs; position is near random; **SparkToro recommends 60-100 runs
  per prompt and a "visibility %"** (Jan 2026).
- llms.txt unused by AI search (Ahrefs 137k domains: 97% never requested; SE Ranking 300k: no correlation). Coding agents do
  read it.
- **Adding schema did not raise AI citations** (Ahrefs, May 2026, 1,885 pages vs ~4,000 controls; pages already cited).

**Likely**: answer early (44% of ChatGPT citations from the first 30% of a page, Indig, paywalled); Microsoft: question
headings with 1-2 sentence answers, tables/lists, key facts not hidden in tabs/PDFs/images, specific measurable facts;
quotes/statistics/sources helped in the GEO paper (simulated, gains mostly for lower-ranked pages; C-SEO Bench found most
rewriting ineffective); fresher pages cited more (ChatGPT strongest); Reddit and YouTube top-5 cited on all engines.

**Myths / unproven**: llms.txt helps; FAQ/schema gets you cited; position inside an AI answer is a KPI; AI-only page copies;
Wikidata/sameAs causes citations (no causal study). Hidden instructions to AI are spam (Google, May 2026).

**Checks to add**: AI rendering gap site-wide (main text only after JS; promote inspector.compare_render to a sampled crawl
check); snippet restrictions (meta + X-Robots-Tag + data-nosnippet); key content hidden (tabs, PDFs, images); answer
position; freshness consistency (visible date vs dateModified vs lastmod vs Last-Modified; lastmod bumped with unchanged
content); verified AI bot visits against official IP lists, user-triggered fetches split out; wider robots parsing
(Content-Signal, aipref, 402 pay-per-crawl); cited-domain mining → mentions plan; statistically sound tracking (visibility %
with confidence interval, minimum runs, no position KPI); agent readiness (accessible forms) as info.

**Checks to demote/reword**: llms_txt_missing → info (keep relevant for documentation sites); faq_no_schema and
entity_no_sameas → no AI claim; ai_training_bot_blocked → info (blocking GPTBot doesn't remove you from ChatGPT search);
no_statistics/no_citations → low with an evidence note; hidden_ai_text stays high (spam policy).

**Conflict between reports on runs per prompt**: report 2 suggested 3-5 runs; SparkToro (report 6) recommends 60-100.
Resolution: inclusion rate (named or not) is the metric; pool runs over a month and show a confidence interval; flag a
change only when intervals don't overlap.

---

## The combined plan (ranked, 2026-11-13)

Ranked by: fixes wrong advice first, then value for a new agency site and small clients, then cost and setup.

**A. Fix outdated or wrong advice (free, nothing needed from the owner)**
1. Relabel FAQ, HowTo, Course, ClaimReview, Special Announcement, Estimated Salary, Vehicle Listing, Practice Problem as
   "no Google rich result"; reword faq_no_schema and entity_no_sameas (no AI claims).
2. llms.txt checks and ai_training_bot_blocked → informational; evidence notes on no_statistics/no_citations.
3. Data-break markers on charts and in reports: num=100 (Sep 2025), core/spam updates incl. **November 2026 core update
   (rolling out since Nov 10)**, ChatGPT tag loss (Oct 2026), our own publishes.

**B. New checks (free)**
4. Googlebot's 2 MB limit (critical tags after byte 2,000,000 = error).
5. Snippet restrictions (nosnippet, max-snippet, data-nosnippet, X-Robots-Tag) that also hide pages from AI answers.
6. Raw HTML vs rendered page, sampled site-wide: noindex/canonical mismatches, main content only after JavaScript (AI
   crawlers don't run it), soft 404s in single-page apps.
7. Bot access: Googlebot and AI search bots vs a browser (403, challenge, 402), robots meta in the body, Content-Signal /
   aipref parsing; verified bot IPs and user-triggered AI fetches in log analysis (ai.robots.txt list + official IP files).
8. Smaller ones: back-button hijacking, freshness consistency (fake lastmod bumps), og:image/favicon quality, key content
   hidden in tabs/PDFs/images, answer position, doorway city pages, self-serving review markup.

**C. Free data connectors (the owner creates free keys or access)**
9. Search Console URL Inspection index report (no new setup).
10. **Google Ads API keyword volumes** (Cloud project; Basic access auto-approved) — the biggest data gap for a new site.
11. Bing Webmaster API (volumes, links, AI grounding queries) and Microsoft Ads keyword ideas.
12. Search Console hourly data, Generative AI report (CSV), GA4 with the AI Assistant channel.
13. Wayback old addresses (redirect maps), CrUX speed history.

**D. AI visibility done properly**
14. Visibility % with confidence intervals and minimum runs; no position KPI; "recommended vs cited".
15. Cited-domain mining per prompt → an off-site mentions plan (Reddit, YouTube, reviews, directories).
16. Striking-distance refresh queue and fan-out coverage in briefs.

**E. Local (needs owner action or a small budget)**
17. Business Profile API (apply; client's own reviews and metrics, storable).
18. Places API within the free caps (store place IDs only).
19. Maps rank grid via DataForSEO ($0.015 per 5x5 grid) once a cap is set; review-request template check (Apr 2026 policy).

**F. Later / heavier**
20. Common Crawl authority and referring domains; BERTopic/GLiNER topic and entity coverage; pySHACL schema validation.
