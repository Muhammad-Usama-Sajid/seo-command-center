# Paid add-ons for about $10-20 a month (research 2026-11-13)

Every paid add-on is **off until the owner connects a key and sets a monthly cap above $0**. Without it the tool keeps
working on free data. Prices were checked on the providers' official pages on 2026-11-13; re-check before budgeting
(DataForSEO raised some prices 20% on 2026-07-01).

## Status: built (2026-11-13)

Add-ons screen and `seo addons`: connect a key (kept in Windows Credential Manager), set a cap, test the key, see spend.
What runs when an add-on is active (the nightly job; nothing runs at a $0 cap):

| Add-on | Nightly behaviour | By hand |
|---|---|---|
| DataForSEO | Collects finished results every night (free); posts rank checks weekly (top 10, desktop + mobile), with AI Overview loading in the first week of the month; Maps grid weekly once set up; LLM mentions on the 1st | Rank tracker tab: Check now / Get results / Maps grid; Ideas tab: volumes; `seo paid track|ranks|maps-grid|ideas|mentions` |
| Claude API | Weekly AI-visibility checks of due questions (web search, 2 searches max per question); nightly Message Batch of title/description drafts for pages with those issues, collected the next night into Approvals | AI visibility: Check due questions now; `seo addons ai-check NAME`; `seo addons model` |
| Perplexity API | Weekly AI-visibility checks (Sonar, Fast Search) | Same button as Claude |

Each call is checked against the provider's remaining cap with a deliberately high estimate first, then the real cost is
charged. Opus 5.5 and Sonnet 5.5 calls use server-side fallbacks, so an overloaded model falls back instead of failing.
Not tested against the real services yet (no accounts): tests use fake APIs shaped like the official docs.

## Verdict

**DataForSEO is the best value by far** (already integrated). The full scenario costs ~$9-12/month for 6 sites (agency +
5 clients) and ~$17-20 for 11 sites. Every subscription alternative (SerpApi $25, Local Falcon $25, BrightLocal $41,
Ahrefs $129, Semrush $139+) costs more than the whole budget on its own. Catch: **$50 minimum top-up**, but the balance
**never expires**.

**AI APIs**: only AI-visibility checks cost real money (~$0.01 per web search at Claude/OpenAI). Drafting, writing help and
labelling together cost under $2/month even on the best models. **Gemini grounding is cheapest but its terms forbid storing
or analysing grounded answers** (Gemini API terms, 23 Mar 2026), which is what visibility tracking does: not used.

## DataForSEO prices used (standard queue unless noted)

| Data | Price |
|---|---|
| Labs keyword ideas (volume + difficulty included) | $0.012/task + $0.00012/keyword (limit 100-1,000) |
| Google Ads search volume | $0.06/task (up to 1,000 keywords) |
| SERP organic | $0.0006 per 10-result page (top 20 = 2x, top 100 = 10x); AI Overview loading 2x |
| Google AI Mode SERP | $0.0012 |
| Google Maps SERP (1 grid point) | $0.0006 → 5x5 grid $0.015 |
| Backlinks (summary, referring domains) | $0.024/task + $0.000036/row; bulk up to 1,000 targets; no monthly minimum since Jul 2026 |
| LLM Mentions | $0.10/task + $0.001/row |
| LLM Scraper (ChatGPT etc.) | $0.0012 per result |

Scenario per site per month: rank tracking 100 keywords x 2 devices weekly top 10 ≈ $0.52 (top 20 ≈ $1.04; daily top 10
≈ $3.60); 2,000 keyword ideas ≈ $0.48; 100 SERP-feature/AI Overview checks ≈ $0.12; 5x5 Maps grid, 5 keywords weekly ≈
$1.62 per local client; backlinks for site + 3 competitors ≈ $0.20 (bulk < $0.02); LLM Mentions ≈ $0.30.

## AI API prices used (per million tokens in/out)

| Model | Standard | Batch | Search |
|---|---|---|---|
| Claude Haiku 5.5 | $0.10 / $0.50 | $0.05 / $0.25 | $10 per 1k searches + results as input tokens |
| Claude Sonnet 5.5 | $2 / $10 | $1 / $5 | same |
| Claude Opus 5.5 | $4 / $20 | $2 / $10 | same |
| OpenAI gpt-6-luna | $0.10 / $0.50 | $0.05 / $0.25 | $10 per 1k calls + content as tokens |
| Perplexity sonar (Agent API) | $0.25 / $2.50 | none | $2.50 per 1k searches, Fast $1.00 |
| Gemini Flash-Lite + grounding | cheapest | | **terms forbid storing/analysing results** |

Per AI-visibility check (~1-1.5 searches, ~10-15k input, ~600 output): Claude Haiku ~$0.012-0.017; OpenAI ~$0.017;
Perplexity Fast ~$0.0033. Training: Anthropic, OpenAI (API), Gemini paid tier and Perplexity don't train on API data by
default. Hard caps: OpenAI and Anthropic consoles have monthly spend limits; Perplexity is prepaid credits.

## Recommended plans

**$10/month**
- DataForSEO (top up $50 once, ~5 months): weekly top-10 rank tracking on desktop + mobile for 6 sites ($3.1); 100
  AI Overview checks ($0.12); ~2,000 keyword ideas ($0.5); weekly Maps grid for local clients ($1.6); backlinks via
  bulk endpoints (<$0.5); LLM Mentions for 3 sites (~$1).
- AI: Perplexity Fast for automatic AI-visibility checks (~$1.2 for 360 checks) and Claude for drafting fixes into the
  approval queue (batch, <$1).

**$20/month**: as above plus top-20 rank tracking (~$6.2), monthly AI Overview loading on all tracked keywords (~$0.6),
Claude Haiku web-search checks as a second engine (~$4-6), Claude Opus/Sonnet for briefs and reviews (<$1).

## What stays free without add-ons

Search Console (real positions, clicks, AI-mode-era queries), Google autocomplete ideas, the full audit, Bing Webmaster
(when connected), Places API within free caps, manual AI-visibility recording (Claude Desktop on the owner's plan),
backlink exports, and everything in the approval queue.

## API details used by the code (official docs, 2026-11-13)

**DataForSEO v3** (HTTP Basic, JSON array of tasks; `task_post` up to 100 tasks, `/live` one task):
- Status: 20000 ok, 20100 created, 40601/40602 not ready, 40102 no results, 40200/40210 or HTTP 402 = no funds.
  Balance: `GET /v3/appendix/user_data` (free) → `tasks[0].result[0].money.balance`.
- Organic rank tracking: `POST /v3/serp/google/organic/task_post` {keyword, location_code, language_code, device,
  depth, load_async_ai_overview, tag}; `GET .../tasks_ready` (free, last 3 days); `GET .../task_get/advanced/{id}`.
  Items: `type` organic → rank_absolute, url, domain; `type` ai_overview → `references[]` {domain, url, title} (also
  inside items[]). No AI Overview: "ai_overview" not in `item_types`.
- Maps: `POST /v3/serp/google/maps/task_post` {keyword, location_coordinate "lat,lng,14z", language_code, depth};
  `task_get/advanced/{id}` items `maps_search` {rank_group, title, domain, url, place_id, cid, rating{value, votes_count}}.
- Keyword ideas: `POST /v3/dataforseo_labs/google/keyword_ideas/live` {keywords[≤200], location_code, language_code,
  limit} → items[] keyword, keyword_info.search_volume/cpc/competition_level, keyword_properties.keyword_difficulty,
  search_intent_info.main_intent.
- Backlinks: `POST /v3/backlinks/bulk_referring_domains/live` {targets[≤1000]} → items[] target, referring_domains,
  referring_main_domains; `summary/live` {target}.
- LLM Mentions: `POST /v3/ai_optimization/llm_mentions/search_mentions/live` {target:[{domain, search_filter:"include"}],
  platform "chat_gpt"|"google", location_code, language_code, limit} → items[] platform, question, answer, sources[]
  {domain, url, title}.

**Perplexity Agent API**: `POST https://api.perplexity.ai/v1/agent`, `Authorization: Bearer`, body {model
"perplexity/sonar", input, max_output_tokens, tools:[{type:"web_search", search_type:"fast", max_results}]}. Answer:
`output[]` type "message" → content[] type "output_text" → text. Sources: `output[]` type "search_results" →
results[].url. Cost: `usage.cost.total_cost` (USD).
