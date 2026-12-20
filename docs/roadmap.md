# Review results and roadmap (2026-11-12)

Two panels of AI agents examined the tool:
- a **review panel** of 8 independent reviewers, each checking one area of the code
- an **innovation panel** of 5 idea-generators and 3 judges, plus a chair to rank the ideas

**Both stopped early** because the Claude account hit its 5-hour usage limit:
- **Review panel:** 2 of 8 reviewers finished (WordPress and the dashboard). Six areas are still unreviewed: crawling/audit, approval/publishing, blog/off-page, security, plan coverage, reliability.
- **Innovation panel:** all 5 idea-generators finished, but only 1 of the 3 judges (value to the owner). Feasibility and SEO-realism were not scored, and the chair never ran.

Re-running the missing parts after the limit resets would cost about the same again.

## Fixed after the review

| Finding | Severity | Fix |
|---|---|---|
| Two overlapping publish clicks could interleave Git operations: a change was marked published but lost, and its rollback reverted an unrelated commit | critical | One publish or rollback per site at a time (a lock shared by the dashboard, CLI and scheduler). The proposal is re-checked once the lock is held. Git publishing is all-or-nothing. |
| "Approve N low-risk" also approved proposals that arrived after the page was drawn | high | The dashboard sends the ids it showed, and only those are approved |
| "Published" didn't mean live (local-only commits, WordPress drafts) | high | Every publish now records whether it is live. Changes that aren't live show **"Not live yet: …"** with what to do, get no IndexNow ping, and aren't measured |
| A failed publish after approval left the card looking undecided, or showed "Internal Server Error" | high | A clear red message, then the queue refreshes. The API always explains what failed |
| WordPress posts arrived as raw Markdown, and the FAQ was dropped | high | Posts are converted to HTML (raw HTML is escaped) and the FAQ is included |
| A change could target another site's URL, and redirects could leave the site | high | Proposals must target the site's own pages. Redirects and internal links must stay on the same site |
| WordPress rollback overwrote later manual edits | medium | Rollback first checks the field still holds the value the tool set |
| `connect-wordpress` wiped the site's other settings, and allowed plain http | medium | Settings are merged, and https is required (except localhost) |
| A malformed source URL in a draft blanked the whole dashboard | medium | Fixed |
| The queue never refreshed, and a failed load looked like "Nothing waiting" | medium | Auto-refresh every 30 s, and the error is shown |
| "Crawl again" stopped at 200 pages and resolved issues on pages it never reached | medium | 500 pages. Issues on pages the crawl didn't reach, or that failed to load, are not resolved |
| Urdu and other right-to-left text showed left-to-right | medium | Text direction is detected automatically |
| Roll back vanished once a change reached its 90-day measurement | medium | Kept |

Also fixed while building the demo:
- Frontmatter edits handle a UTF-8 BOM and quoted keys, refuse duplicate keys, and verify that only the intended key changed.
- The quality gate no longer blocks plain uses of "research" or "report".
- CSV imports never read a number column as a URL.

## Still open from the review

**Dashboard**
- The diff doesn't show removed words, and the highlight colour is faint.
- An approval can't be undone before publishing.
- Blog-post review has no inline editing, no rendered preview, no quality report and no scheduling field.
- In the dark theme, the Reject button and form fields have low contrast, and focus is lost after each decision.
- The Issues screen has no "draft a fix" button and no sign that a fix is already queued.

**WordPress** (the plugin has still never run on a real site)
- The tool cannot yet publish or schedule a draft it created (the owner publishes it in WordPress).
- No cache purge, and no check of the live page after a write.
- SEO plugins other than Yoast, Rank Math and SEOPress get duplicate tags.
- "H1" is mapped to the post title.
- A lost response can make a retry record the new value as "previous".
- Robots-meta values are stored lossily.
- No plain-REST fallback for sites where the plugin can't be installed.

## Innovation ideas, ranked by value to the owner

The score is the owner-value judge's, from 1 to 10. Ideas that are the same thing are merged.

| Score | Idea | What it is | Effort |
|---|---|---|---|
| 9 / 8 | **Launch Runway / Launch Mode / Launch Gate** | Audit and fix a site *before it has a domain*: crawl the local build under its future URLs, run a pass/fail launch checklist, queue fixes, then follow each page up a "discovery ladder" (live → shown in Google → top 30 → top 10 → first click) for 90 days, with milestones instead of flat zero charts. Useful from day one, and for every client launch. | M–L |
| 8 | **Night Watch** | Make unattended jobs reliable on a laptop: run whenever the PC is on (not only at 03:00), back up the database, and show a plain health panel. It also warns about the Search Console login, which **expires after 7 days while the Google app is in Testing mode**. | M |
| 8 | **Monday Run** | Once a week the tool writes Claude a to-do list sized to the owner's 15 minutes; Claude works through it on his subscription and he only approves. (Check first that headless Claude Code runs on his plan.) | M |
| 8 | **Prospect Snapshot** | Enter a prospect's website and get a one-page branded health report plus a short personal email: a lead generator for the agency (robots.txt respected). | M |
| 7 | **Owner's Book / Verified Brand Facts** | The owner confirms true facts about the business once; any draft claiming a client, number or award that isn't on the list is blocked. | M |
| 7 | **Proof Trail** | After each publish, check the live page really changed; give every change a receipt (approved → on the site → seen by Google → result). | M |
| 7 | **Sixty-Second Review** | For long drafts, check that the cited sources exist and support the claims, render the post like the real site, and list only what a human must confirm. | M |
| 6 | Approve from your inbox, overnight fix packs, tracked-changes paragraph edits, local website study, taste memory, launch ladder | Good later. They need more volume, or more setup than the owner has today. | M |
| ≤ 5 | Drift guard, change sets, outcome verdicts, AI-answer panels, redesign migration guard, client sign-off, forecasts that grade themselves, randomized rollouts, cross-site playbooks | Useful with several client sites and real traffic; little value for a single new site. | M–L |

## Built since

- **Night Watch** (cf8cbc1).
- **Launch Mode** (2026-11-12): `seo launch`, the Launch screen, the `launch_checklist` MCP tool and a new audit check for links/tags to development addresses. The plan's "queue fixes" part uses the normal approval queue (Claude proposes, the owner approves).

## Recommended order

1. **Night Watch.** Everything unattended depends on it, and the 7-day Search Console expiry would silently break data collection. A quick win before any code: set the Google app to "In production". That needs the privacy-policy page the consent screen asked for.
2. ~~**Launch Mode / Launch Runway.**~~ Built. Makes the tool valuable before the agency site has a domain, and doubles as a selling point for client launches.
3. **Prospect Snapshot.** Turns the audit engine into leads for the agency.
4. **Owner's Book and Proof Trail.** Protect trust: no invented facts, and "published" means verified live.
5. Then the open review items above, and re-run the six unfinished reviewers.
