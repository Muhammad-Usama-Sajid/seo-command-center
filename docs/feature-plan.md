# Feature plan: from basic to "Ahrefs-class" (2026-11-12)

Goal: the owner wants every useful feature from Ahrefs and Semrush (from his 10 screenshots), a UI that good, and every *free* feature from open-source projects. His SEO expert rated the current tool 4/10.

Rule: **free first.** Paid data (DataForSEO) is added later as an optional layer with a hard monthly budget cap, which is $0 today.

## What each screenshot shows, and how we get it

| Screenshot feature (Ahrefs / Semrush) | Free way to get it | Status |
|---|---|---|
| **Projects overview**: health score, traffic, keywords, tracked keywords, sparklines | Our audit + Search Console + GA4, with health score and charts computed by us | Build |
| **Site Audit "What's new"**: issues with change/added/new/removed counts and trend bars | Our issue history (data already stored per crawl) | Build |
| Health score | Computed from issues found per page crawled | Build |
| **Page inspector / SEO toolbar**: indexability, content, structured data, social, images, HTTP headers, outgoing links | Our crawler (most of it already collected) + a JavaScript-rendering mode (Playwright) | Build |
| **Web Vitals** (LCP, CLS, INP) | PageSpeed Insights + CrUX APIs (free key); Lighthouse run locally (no key) | Build |
| **Organic keywords for your own site**: position + change, clicks, URL, intent | Google Search Console (free, own sites only) | Build |
| Traffic by country, device | Search Console dimensions | Build |
| **Rank tracker** (tracked keywords by position bands 1–3 / 4–10 / 11–20 / 21+) | Search Console average position per query (free; daily, not live) | Build |
| **Keyword clusters** (by parent topic / terms) | Local AI embeddings on your Search Console queries (free, offline) | Build |
| **Keyword ideas** ("matching terms", questions) | Google Autocomplete suggestions + your Search Console queries + Claude | Build (autocomplete is unofficial; used gently) |
| Search volume, KD, CPC, traffic potential, SERP features for *any* keyword | **No free source.** DataForSEO (paid) or Google Keyword Planner (free with an Ads account, ranges only) | Paid layer, later |
| **Organic keywords / traffic of competitors** | **No free source.** DataForSEO Labs (paid) | Paid layer, later |
| **Backlink profile**: DR/UR, referring domains | Own sites: Search Console + Bing + Ahrefs Webmaster Tools exports (free). Authority score: Open PageRank (free API key). Any site: paid only | Partly built; add authority score |
| Broken backlinks | Already built (lost-link recovery) | Done |
| **AI citations** (AI Overview, ChatGPT, Perplexity, Gemini, Copilot) | Copilot: Bing AI Performance export (free). Others: an "AI answer panel" Claude runs on your subscription, plus manual logs. Ahrefs-size numbers need their database | Partly built; add panel |
| **Web analytics** (visitors, pages per visit, bounce) | Google Analytics 4 Data API (free) | Build |
| Log file analyzer (Semrush) | advertools (MIT) log parser | Later |
| Export to PDF, shareable reports | Our own report pages + print to PDF | Build |
| Content helper / templates | Blog engine + Claude (built); add a SERP-aware brief once SERP data exists | Later |

## Open-source projects and what we take from each

| Project | License | What we use | Decision |
|---|---|---|---|
| **OpenSEO** (every-app/open-seo) | MIT | Site-audit + Lighthouse approach, GA4, shareable reports, keyword-clustering approach | Take the ideas into our engine (credit kept) |
| **Unlighthouse** | MIT (verify) | Lighthouse on every page, run locally with Node | Use as the "site speed scan" engine |
| **Claude SEO** | MIT | Audit skills for the Claude Code plugin | After a SkillSpector scan |
| **Scrawly** | MIT | Its list of ~250 technical, GEO and agent checks | Use the list to grow our checks from 40 toward 150+ |
| **advertools** | MIT | robots.txt / sitemap analysis, log-file analysis | Use for the log analyzer |
| **Trafilatura** | Apache-2.0 | Main-content extraction (word counts, duplicates) | Use |
| LibreCrawl, SiteOne Crawler, seo-analyzer | various | Crawlers like ours | Not needed: ours plus Playwright does this |
| Open PageRank | free API | Domain authority score | Use (free key) |
| NVIDIA SkillSpector | Apache-2.0 | Scans third-party skills before install | Installed |

## Build order

1. **New UI**: left sidebar, project overview cards with sparklines, Site Audit with trends and health score, sortable and filterable tables (Ahrefs-style).
2. **Speed**: Lighthouse scan per page (local, free), PageSpeed/CrUX field data (free key), Web Vitals badges, image and resource checks.
3. **Page inspector**: every fact about one URL, including JavaScript rendering.
4. **Search performance**: organic keywords with position changes, countries, devices, GSC rank tracker, keyword clusters, GA4 visitors.
5. **More checks** (40 → 150+): technical, AEO (answer-first sections, question headings), GEO (real AI-crawler fetch tests, entity and schema completeness, llms.txt), E-E-A-T signals.
6. **Keyword ideas**: autocomplete, questions, your own queries, clusters.
7. **Backlinks and authority**: Open PageRank, Ahrefs Webmaster Tools import, referring-domain trends.
8. **AI visibility panel**: Claude-run prompt checks plus the Copilot import.
9. **Reports**: shareable page plus PDF.
10. **Paid layer (optional)**: DataForSEO with budget cap for volume, KD, SERP features, competitors and backlinks of any site.

## Needed from the owner

- A free **PageSpeed Insights / CrUX API key**, from the same Google Cloud project.
- A free **Open PageRank API key**.
- The SEO expert's list of 20–30 features, to check against this plan.
- Later: a decision on any paid data budget.
