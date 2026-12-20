# SEO Command Center — Master Plan v1 (digest)

Digest of the owner's plan dated 2026-11-12. It keeps every requirement; wording is shortened.
The build is checked against this document.

## What we are building

One open-source, free-first SEO engine in a single GitHub repo, exposed four ways: a desktop app, an MCP server that Claude and ChatGPT can drive, a Claude Code plugin, and a CLI. Every change it proposes lands in an approval queue; nothing publishes to a live site without the owner's click.

Decisions locked for v1:

- **Sites supported:** WordPress (self-hosted) and custom-coded sites. Shopify is out of scope.
- **Separate tool, not baked into each site.** It manages many sites. Custom sites only need a sitemap, a content folder or CMS endpoint, and a webhook/deploy hook.
- **Free first.** Google Search Console, Bing Webmaster Tools, PageSpeed/Lighthouse, IndexNow, Common Crawl and local AI cover most work at zero data cost. Paid data (DataForSEO) is an optional, budget-capped add-on.
- **AI is pluggable.** Claude, ChatGPT, Gemini free tier, OpenRouter free models or a local model (Ollama/Qwen). The engine does not depend on any one.
- **Approval is the product.** The tool proposes; the owner approves, edits or rejects; it then commits, tests and publishes, with a one-click rollback.
- **Hosting for custom sites is undecided.** The tool deploys through Git, so any Git-based host works.

## Architecture: one engine, four ways in

All intelligence lives in one Python engine; the desktop app, Claude, ChatGPT and the CLI are doors into it.

- **Desktop app** (Tauri or Electron, Windows-first): installs the engine locally, shows the approval queue and reports, stores data in SQLite on the PC.
- **Claude Desktop and Claude Code:** local MCP server (stdio); the owner types "audit my site" or "write next week's blog" and Claude calls the tool. The repo also ships as a Claude Code plugin with skills that reuse Claude SEO's audit logic.
- **ChatGPT:** only accepts remote MCP servers over HTTPS (Developer mode, paid plans), so the desktop app opens a secure tunnel (e.g. Cloudflare Tunnel) with a login token, or the engine is deployed to a small server later.
- **CLI + scheduler:** `seo audit`, `seo blog plan`, nightly jobs on the PC or in GitHub Actions.

Engine parts: crawler + audits (tech, on-page, GEO), blog engine (topics to drafts), off-page finder (links, mentions), AI model router (free, local, then paid), proposal + approval queue (risk level, diff, preview, rollback, audit log).
Data in: GSC, Bing WMT, PageSpeed/CrUX, GA4, IndexNow, Common Crawl, DataForSEO (optional).
Site adapters: WordPress (connector plugin + MCP Adapter); custom sites (branch, PR, checks, merge). Only approved changes reach live sites.

Recommended stack: Python 3.12 + FastAPI (engine and MCP server), SQLite (local) with a PostgreSQL option, Playwright for rendering, React dashboard inside the desktop shell. Repo layout: `engine/`, `mcp/`, `desktop/`, `plugin/` (Claude Code skills), `wp-connector/` (WordPress plugin), `site-starter/` (Astro template).

## SEO coverage map

Eleven disciplines; nine run on free data, two (competitor keywords, third-party backlink indexes) need an optional paid source.

| Discipline | What the tool checks | What it can propose (needs approval) | Free data source |
|---|---|---|---|
| Technical SEO | Crawlability, robots.txt, sitemaps, canonicals, redirects, 4xx/5xx, hreflang, JS rendering, indexing status | Fix redirects, canonicals, sitemap entries, broken links, noindex mistakes | Own crawler, GSC URL Inspection API, Bing WMT |
| Performance / Core Web Vitals | LCP, INP, CLS (lab + field), image weight, render-blocking assets | Image compression, lazy-load, preload hints, code fixes via PR | PageSpeed Insights API, CrUX API, Lighthouse CI, Unlighthouse |
| On-page SEO | Title/meta/H1 uniqueness, intent match, headings, alt text, thin content, keyword cannibalization | Rewritten titles, metas, intros, headings, FAQ blocks | Own crawler + GSC queries per page |
| Content / E-E-A-T | Author info, sources, freshness, topical coverage, decaying pages | Content refresh drafts, briefs, author boxes | GSC (declining pages), Trafilatura text extraction |
| Internal linking | Orphan pages, link depth, anchor variety, topical clusters | Context-matched links with a confidence score (only above a threshold) | Own crawl + local embeddings |
| Structured data | Schema.org presence, validity, content–schema mismatch | JSON-LD for Article, Organization, LocalBusiness, FAQ, Breadcrumb, Product (later) | Schema validator, Rich Results test (manual) |
| Local SEO | NAP consistency, LocalBusiness schema, service-area pages, Google Business Profile hygiene | Real location/service pages, schema, GBP post drafts | GBP (manual or API when eligible) |
| Off-page / backlinks | Referring domains, lost links, broken backlinks, unlinked brand mentions, competitor link gaps | Outreach targets and email drafts; never bought or automated links | Bing WMT backlinks, GSC Links export, Common Crawl, Ahrefs Webmaster Tools (free for verified sites) |
| AEO (answer engines) | Direct answers, question headings, concise definitions, FAQ/HowTo structure | Answer-first rewrites of sections | GSC queries phrased as questions |
| GEO / AI search visibility | AI crawler access (robots for GPTBot, ClaudeBot, PerplexityBot, Google-Extended), llms.txt, quotable facts, entity consistency, brand presence on Wikipedia/Reddit/YouTube/LinkedIn | robots rules, llms.txt, entity/About page fixes, citable stats blocks | Bing WMT AI Performance report (Copilot citations), manual prompt checks |
| Agent readiness | Can AI agents read and act on the site (clean HTML, Markdown versions, WebMCP) | Markdown mirrors, accessible forms | Lighthouse agentic checks via Claude SEO |

Other terms: SXO sits in On-page; LLMO/AIO are other names for GEO; pSEO is allowed only for genuinely distinct pages, never doorway pages; "LEO" has no standard meaning.

## Site connectors

Every site plugs in through one **SiteAdapter** interface with six operations: `list_pages`, `get_page`, `update_seo_fields`, `create_draft`, `publish`, `rollback`. The engine never cares whether the site is WordPress or custom.

### WordPress adapter

The Abilities API is in core since WordPress 6.9, and the official WordPress MCP Adapter plugin turns registered abilities into MCP tools. Abilities are private by default.

1. A small companion plugin, **SEO Command Center Connector**, registers a narrow set of abilities: read page SEO fields, write title/meta/canonical/schema, create a *draft* post, list internal links. No delete abilities at all.
2. It writes SEO fields to whichever SEO plugin the site uses (Yoast, Rank Math or SEOPress meta keys), or to its own fields if none is installed.
3. Authentication: a dedicated WordPress user with the Editor role and its own Application Password, never the admin login. Revocable in one click.
4. Fallback path: plain WP REST API (`/wp-json/wp/v2/posts`) for sites where plugins cannot be installed.
5. AI-written posts always arrive as **Draft** or **Pending Review**; only the approval queue moves them to Published or Scheduled.

### Custom-site adapter (Git-first)

Content lives as Markdown/MDX files in the repo; the host rebuilds on every merge.

1. The adapter reads the repo through the GitHub API and the live site through its sitemap.
2. Every approved change becomes a branch and a pull request: content edits, metadata, schema, internal links, code fixes.
3. GitHub Actions run Lighthouse CI and Playwright checks on the PR's preview deploy; failing checks block the merge.
4. Merge = publish. Rollback = revert the PR.
5. Recommended site starter: Astro (static, near-zero JavaScript), a `content/blog` folder, auto sitemap, RSS, JSON-LD components, and an `seo.config` file the tool reads.

Hosting stays open (Cloudflare Pages, Netlify, Vercel free tiers). A host without previews still works, with checks run in GitHub Actions. Shopify adapter: not built in v1; the interface leaves room for it.

## Free-first data sources and cost model

The whole v1 can run at $0 in data fees; the only real recurring cost is the AI model, which can also be $0.

| Source | What it gives | Cost | Limit to know |
|---|---|---|---|
| Google Search Console API | Queries, clicks, impressions, CTR, avg position, URL Inspection, sitemaps | Free | Own verified sites only; position is an average |
| PageSpeed Insights + CrUX API | Lab + real-user Core Web Vitals | Free (API key) | CrUX needs enough traffic |
| GA4 Data API | Engagement, conversions from organic | Free | Own sites only |
| Bing Webmaster Tools | Search data, backlinks, site scan, AI Performance report (Copilot citations) | Free | AI report is CSV export only, no API yet |
| IndexNow | Instant URL submission to Bing, Yandex and others | Free | Google does not use it |
| Common Crawl | Public web graph for rough backlink discovery | Free | Months old, incomplete |
| Own crawler (Playwright/Scrapling) | Full site inventory, rendered HTML | Free | Respect robots.txt; crawl only own sites and polite competitor samples |
| Claude SEO plugin | 26 sub-skills, 19 agents: technical, schema, GEO, local, backlinks, drift monitoring | Free, MIT | Runs inside Claude Code |
| DataForSEO (optional) | Keyword volumes, SERPs, competitor backlinks | Pay-as-you-go | Hard daily/monthly budget cap in the tool; cache everything |
| OpenSEO (optional) | Ready-made UI over DataForSEO | Free app; data billed | Phase 5 only |

### AI model cost: four tiers, router decides

1. **The owner's Claude / ChatGPT subscription:** when the owner drives the tool from Claude Desktop, Claude Code or ChatGPT, thinking runs on the existing plan.
2. **Free API tiers:** Gemini free tier, OpenRouter free models, NVIDIA NIM, Cloudflare Workers AI, for background jobs (classification, meta drafts).
3. **Local model:** Ollama + Qwen for private/bulk work (slow on 8 GB RAM; fine for short tasks).
4. **Paid API:** only for long-form blog drafts if quality demands it, with a monthly cap.

A chat subscription does not include API access for unattended background jobs, so the scheduled "overnight audit" uses tiers 2–4.

## Automated blogs with approval

Blogs live inside the tool, not inside each website. The tool researches, writes and formats; the owner gets a notification, reads a preview, and taps Approve, Edit or Reject. Sites only receive finished, approved posts.

Pipeline:

1. **Discover topics** from GSC queries ranking 8–30 ("striking distance"), questions people ask, gaps versus 3–5 competitor sitemaps, and the service list. Each topic gets one target intent.
2. **Cannibalization check:** if an existing page already targets that intent, propose a *refresh* of that page instead of a new post.
3. **Brief:** outline, target questions, internal links to add (to and from), sources to cite, schema type, word range set by intent (not a fixed 2,000 words).
4. **Draft:** AI writes in the brand voice file, adds real examples from the owner's projects, an FAQ block where useful, alt text and a featured-image prompt.
5. **Quality gate (automatic):** fact claims must link a source; plagiarism/duplicate check against the own site; readability; no invented statistics, clients or locations; meta title/description length; schema validates.
6. **Owner review:** side-by-side preview as it will look on the site, the brief, sources and quality score. Approve / Edit inline / Reject with reason (the reason trains the voice file).
7. **Publish:** WordPress → status Scheduled; custom site → PR merged on the scheduled date. Then sitemap ping, IndexNow, and internal links inserted into older posts (also approved).
8. **Monitor at 14, 30 and 90 days:** impressions, clicks, position, Copilot citations; flag posts that need a refresh.

Cadence and guardrails: start at 2 posts per week per site; every post shows a real author with a bio page (E-E-A-T); nothing publishes without the owner's tap, and the tool keeps the full draft history.

## Backlinks and off-page SEO

The tool cannot "create" backlinks. It finds real opportunities, drafts the outreach, and tracks results. Buying links, link farms, PBNs and automated comment/forum spam violate Google's spam policies, so the tool never does them.

| Tactic | How the tool helps | Effort | Typical value |
|---|---|---|---|
| Fix lost/broken backlinks | Finds links pointing to 404s (Bing WMT, GSC Links) and proposes 301 redirects | Low | High |
| Unlinked brand mentions | Searches the web for the brand without a link; drafts a polite link request | Low | Medium–high |
| Business citations | Checklist of real directories: Google Business Profile, Bing Places, Clutch, GoodFirms, DesignRush, LinkedIn company page, local chambers | Low, one-time | Medium |
| Linkable assets | Suggests assets worth citing: free tools, calculators, original data, templates, case studies | High | High |
| Digital PR / expert quotes | Watches journalist-request platforms for the owner's topics and drafts answers | Medium | High |
| Guest posts / podcasts | Builds a prospect list of relevant sites, drafts a personalized pitch | Medium | Medium |
| Broken-link building | Finds dead pages on relevant sites and suggests the owner's page as replacement | Medium | Medium |
| Competitor gap | Shows sites linking to 2+ competitors but not the owner (needs paid data, Phase 5) | Medium | Medium–high |
| Portfolio footer links | For the web-design agency: a credit link on client sites, with client permission and `rel` set sensibly | Low | Medium |

Outreach workflow: prospect list → tool scores relevance and spam risk → drafts a personal email → **the owner approves and sends from their own inbox** (the tool never mass-emails) → tool tracks replies and checks whether the link went live and stays live.

For GEO, "off-page" also means being mentioned where AI models look: Reddit, YouTube, LinkedIn articles, Wikipedia/Wikidata (only if notable), review sites. The tool tracks brand mentions there; posting stays human.

## Approval, safety and data model

Every AI output becomes a **Proposal** with a risk level; risk decides how much approval it needs. AI agents only ever create proposals; publishing is done by the engine after approval, so a confused or prompt-injected agent cannot change a live site.

| Risk level | Examples | Approval rule |
|---|---|---|
| Low | Alt text, meta description, adding one internal link | Batch-approve many at once; optional auto-approve per site after 30 days of clean history |
| Medium | Title rewrite, new blog post, schema change, content refresh | One-by-one approval with preview |
| High | Redirects, robots.txt, canonicals, URL changes, sitewide templates, deleting anything | Approval + typed confirmation; staged on preview first |

Each proposal stores: site, URL, issue, evidence (data snapshot), before/after diff, screenshot, AI model used, risk, rollback reference, and status (draft → pending → approved/rejected → published → measured).

Core tables: `sites`, `connections` (encrypted tokens), `pages`, `crawl_snapshots`, `gsc_metrics`, `issues`, `proposals`, `approvals`, `publish_events`, `content_briefs`, `drafts`, `backlink_prospects`, `outreach`, `budgets`, `audit_log`.

Safety rules:

- Secrets live in the OS keychain (Windows Credential Manager), never in the repo or chat.
- WordPress user = Editor role with an Application Password; GitHub = fine-grained token limited to the site repos; GSC = read-only scope.
- Content fetched from the web is treated as data, never as instructions to the agent.
- Every third-party skill/plugin passes SkillSpector before install; pin versions.
- Hard budget caps on any paid API; the tool stops, not overspends.
- Rankings claims only from measured GSC data over comparable date ranges.

## Build roadmap

Six phases, each ending in a test visible on one real site.

1. **Phase 0 — Repo + one site.** Monorepo, core engine skeleton, SQLite, GSC OAuth, site crawler. *Gate:* a full page inventory and GSC data for one site in the database.
2. **Phase 1 — Audit + MCP.** Technical/on-page/schema/GEO checks, local MCP server, Claude Desktop + Claude Code connected. *Gate:* the owner asks Claude Desktop "what's wrong with my site?" and it answers from the tool's data.
3. **Phase 2 — Proposals + desktop app.** Approval queue UI, diffs, risk levels, WordPress connector plugin, custom-site PR flow, rollback. *Gate:* approve a title change on WordPress and on a custom site; roll both back.
4. **Phase 3 — Blog engine.** Topic discovery, briefs, drafts, quality gate, scheduling, IndexNow, internal-link insertion. *Gate:* 4 posts published through approval with zero manual copy-paste.
5. **Phase 4 — Off-page + GEO tracking.** Lost-link recovery, brand mentions, citations checklist, outreach drafts, Bing AI Performance import, ChatGPT connector via tunnel. *Gate:* first outreach batch sent; ChatGPT can query the tool.
6. **Phase 5 — Paid data + multisite.** Optional DataForSEO/OpenSEO with budgets, 3-site scheduler, client reports (PDF). *Gate:* paid data shows value beyond GSC in a 30-day test.

## Open decisions

- Which site is the pilot (one WordPress or one custom site)?
- ChatGPT access needed in v1, or Claude only first?
- Desktop shell: Tauri or Electron?
- Which SEO plugin runs on the WordPress sites (Yoast, Rank Math, none)?
- Blog cadence and brand voice samples (3–5 of the best existing pages).
- Monthly ceiling for any paid AI/data (suggested $0 until Phase 5).
- Internal-only, or a product for clients later? (Affects auth and multi-tenant design.)

The owner runs a web-design agency; first site planned is the agency's own site (no domain yet).
