# SEO Command Center

**A local, free-first SEO engine for Windows: crawl, audit, score, track and fix websites, with a person approving every change.**

It works with WordPress, Git and static sites, Shopify, Wix, Squarespace and Webflow. Paid AI is off by default. When it is on, every call has a hard spending cap.

![Python](https://img.shields.io/badge/Python-3.12+-3776AB) ![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688) ![React](https://img.shields.io/badge/React_19-TypeScript-61DAFB) ![SQLite](https://img.shields.io/badge/SQLite-data-003B57) ![Tests](https://img.shields.io/badge/tests-476_passing-brightgreen) ![License](https://img.shields.io/badge/license-MIT-blue)

---

## Why I built it

SEO tools for small businesses usually cost $100 to $500 a month. They also want to change sites without asking. I wanted three things instead:

1. It runs on my own PC.
2. It costs **$0** for nearly all work.
3. It **never changes a live website** until a person has approved the change.

## Four ways to use it

| Interface | Size |
|---|---|
| Desktop dashboard (React 19 + TypeScript + Vite, in a pywebview window) | 36 screens and components |
| `seo` command line (Typer + Rich) | 130 commands |
| Local REST API (FastAPI) | 131 routes |
| MCP server for AI assistants, plus a Claude Code plugin | 53 tools, 4 skills |

## Capabilities

### Crawl and audit
- A polite crawler: it obeys robots.txt and skips cart, login and checkout links.
- **160+ checks**: technical SEO, security headers, on-page, schema / structured data, AEO/GEO (answer-engine readiness), E-E-A-T signals, conversion, local SEO, duplicate content, page changes between crawls, AI-filler and readability in drafts, and outdated WordPress plugins.
- A weighted score. I calibrated it by grading real client audits by hand, so a weak page can no longer hide behind a plain average.
- A page inspector for a single URL.

### Speed and visual checks
- Lighthouse on phone and desktop, Core Web Vitals, and PageSpeed / CrUX field data.
- Screenshots at 390 px and 1440 px. The UI/UX and accessibility checks (axe-core 4.14) use **no AI**.
- An optional design review by a local vision model (Ollama). It costs nothing.

### Search data
- Google Search Console, read-only: 16 months of data, traffic-drop alerts, content decay, low-CTR pages, and a brand vs non-brand split.
- Traffic-drop alerts use a statistical test, so small sites do not get false alarms.
- Keyword ideas from Google Suggest, a rank tracker, keyword groups, competing pages, and opportunities with an estimated money value.

### Backlinks and authority
- CSV imports, the Bing Webmaster API and Open PageRank.
- A broken-link finder, a negative-SEO watch with disavow-file export, redirects for lost links, and outreach drafts.

### AI visibility (GEO)
- Tracks prompts in AI search engines, citation rates, and how stable they are over repeated checks.

### Watches (scheduled)
- An index watch, and a hack / cloaking watch.
- Expiry watches for SSL certificates, domains and DNS.
- Wayback Machine lost-URL recovery.

### Local SEO
- Local checks, a town-page planner, and Google Business Profile data through the Places API.

### Content
- A blog engine: topics, briefs, a quality gate, scheduling and IndexNow.
- 53 marketing skill guides (third-party, MIT licensed, with attribution in `engine/scc/marketing_skills/THIRD-PARTY`).

### Fixing, always with approval
1. **Rule-based fixes first.** They are free and deterministic (`rulefix.py`).
2. **AI fixes run in isolation.** Claude Code runs headless in a separate Git worktree with a restricted tool list (`fixer.py`).
3. **Every change is verified** on the live page afterwards (`verify.py`).
4. **Fix lists for closed platforms.** For website builders with no publishing API (Shopify, Wix, Squarespace) it exports a fix list (`handoff.py`).

### Reports and business tools
- Client HTML and PDF reports, and a website-audit PDF.
- A "Prospect Snapshot" with cold-email drafts.
- **Launch Mode:** it crawls a pre-launch preview site and builds the redirect map for a redesign.

### Operations
- Nightly scheduled jobs, background jobs and Windows notifications.
- Backups, and `seo move` to move everything to a new PC.
- A one-click installer and a demo sandbox.
- A WordPress connector plugin (PHP) with narrow REST routes. It cannot delete anything, and AI writes need a hashed approval key.

## Platform support

| Platform | Audit | Fix list | Publish fixes |
|---|---|---|---|
| WordPress | ✅ | ✅ | ✅ through the connector plugin, after approval |
| Git / static sites | ✅ | ✅ | ✅ through a Git worktree, after approval |
| **Shopify** | ✅ | ✅ | ❌ hand-off list only |
| **Wix** | ✅ | ✅ | ❌ hand-off list only |
| Squarespace / Webflow | ✅ | ✅ | ❌ hand-off list only |

## 💰 AI cost

The rule is **free first**. A local model (Ollama, `qwen3.5:4b`) is the default. Paid APIs stay off until a key is added **and** a spending cap is set. Every cap starts at **$0**.

**Works at $0, with no AI or with the local model only:**
- crawling, all 160+ checks, scoring, Lighthouse, screenshots and UI/UX checks
- Search Console, keyword ideas, imported backlinks, rule-based fixes, reports and watches
- local design review: about 5 minutes for 10 screenshots on an RTX 2060

**Optional paid add-ons:**

| Task | Model | Cost |
|---|---|---|
| One AI-visibility check (2 web searches, about 15k tokens in / 2k out) | Claude Haiku | about **$0.012–0.017** |
| One AI-visibility check | Perplexity Fast | about **$0.003** (measured) |
| One AI-visibility check | Claude Opus | up to about **$0.12** |
| Blog drafts (Batch API, half price, about 2.5k in / 1.5k out each) | Claude | **under $2 a month** |
| One headless Claude Code fix run | Claude | about **$0.24** (measured) |
| All paid add-ons for 6 client sites | mixed | about **$9–12 a month** |

Model prices in the code, per million tokens (input / output): Opus $4 / $20, Sonnet $2 / $10, Haiku $0.10 / $0.50.

**How the budget is protected:**
- `paid.guard` estimates a **high** cost before each call. It refuses the call if the cap would be passed, then records the real cost.
- Suggested caps: Claude $5, Perplexity $2, DataForSEO $10.
- Before any Claude run, the dashboard says whether it will bill a Claude plan or an API key (`desktop/src/claudeCost.tsx`).

## Hard problems I solved

- **Approval safety in three layers:**
  1. A database trigger (`proposals_require_approval`) blocks unapproved publishing.
  2. The MCP server has **no publish tool**, and a test fails if anyone adds one.
  3. WordPress writes need a hashed approval key.
- **False positives cut on real sites.** Redirect warnings went from about 285 to 4 (a cookie-check loop). 42 false broken links were removed. Dead links are now confirmed through Google Public DNS plus a real browser GET.
- **GPU stability.** Only one local-model request runs at a time; before this, 6 of 10 screenshot reviews failed.
- **Speed.** Two pages are screenshotted in parallel: 7.5 min down to 2.2 min.
- **Prompt-injection defence.** Text inside screenshots is treated as page content, never as instructions.
- **Windows polish.** Helper processes start without console windows, and the installer rebuilds a virtual environment copied from another PC.

## Development timeline

The dates come from the project's private Git history (56 commits, 12–14 Nov 2026) and its dated method list. That history is not published, because it contains client details. Later work (Nov – Dec) was not committed at the time; it is included in this snapshot. From now on, new work is committed here.

**How it was built:** by me with AI coding assistants (Claude Code). I designed, directed, tested and reviewed every part.

| Date (2026) | Milestone |
|---|---|
| 12 Nov | Engine skeleton, crawler, Search Console sync, `seo` CLI and tests; IndexNow; new dashboard (overview, site audit, page speed, keywords); optional paid data behind a hard monthly budget; one-click setup assistant |
| 13 Nov | Prospect Snapshot (client-site check with report and emails); research reports turned into a ranked feature plan |
| 14 Nov – mid Dec | Testing on real client sites; scoring calibrated by hand-graded audits; local AI (Ollama) design review; Places / local SEO; marketing skills |
| 20 Dec | This public snapshot |

## Size

| Part | Files | Lines |
|---|---|---|
| Python engine | ~77 modules | 34,029 |
| Python tests | 77 files, 476 passing tests | 10,432 |
| TypeScript / React dashboard | 36 | 6,586 |
| PHP WordPress connector | 1 | 877 |
| CSS, PowerShell, Astro | – | ~1,175 |

## Tech stack

- **Engine:** Python 3.12+, FastAPI, uvicorn, Typer, Rich, httpx, BeautifulSoup, MCP SDK, keyring, pywebview, SQLite
- **Rendering and speed:** Playwright Chromium, Lighthouse, axe-core
- **Dashboard:** React 19, TypeScript, Vite
- **Connector:** PHP (WordPress plugin)
- **Site starter:** Astro, with a build-time SEO gate (parked)
- **Local AI:** Ollama

## Honest status

- The core engine (crawl, audit, scoring, Lighthouse, Search Console, reports, approvals) is used on real client sites.
- Several integrations are tested against **mock APIs only** so far, and are not yet proven on live accounts. The WordPress connector has not yet run on a real WordPress site.
- A ChatGPT connector is planned but not built.
- API keys are stored in Windows Credential Manager, never in files. This repository holds no keys or client data.

## Install

```powershell
# Windows 10/11
.\scripts\install.ps1        # or double-click "Install on this PC.cmd"
seo --help
```

## Author

**Muhammad Usama Sajid** · BS Computer Science, University of Gujrat (2022)

## License

MIT. See [LICENSE](LICENSE).
