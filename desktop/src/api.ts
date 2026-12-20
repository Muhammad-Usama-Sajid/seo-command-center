// Talks to the local engine API. The session token arrives once in the URL fragment
// (#token=...), is kept in sessionStorage, and the fragment is wiped from the address bar.

const KEY = 'scc-token';

function takeToken(): string {
  const m = /(?:^|[#&])token=([^&]+)/.exec(window.location.hash);
  if (m) {
    try { sessionStorage.setItem(KEY, decodeURIComponent(m[1])); } catch { /* private mode */ }
    history.replaceState(null, '', window.location.pathname + window.location.search);
    return decodeURIComponent(m[1]);
  }
  try { return sessionStorage.getItem(KEY) ?? ''; } catch { return ''; }
}

const token = takeToken();
export const hasToken = () => token !== '';

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

/** A long task running in the engine (crawl, speed test, audit, report, prospect check, screenshots, ...). It keeps
 *  running while other screens are open; the sidebar's Activity panel and the task's own screen show it. */
export interface Job {
  id: string; kind: string; key: string; site: string | null; label: string; running: boolean;
  started_at: string; finished_at?: string; step: string; done: number | null; total: number | null;
  error?: string | null; result?: Record<string, unknown> | null;
}
export interface Started { started: boolean; job: Job }
export const jobsApi = {
  list: () => call<{ jobs: Job[] }>('GET', '/jobs'),
  /** One job with its full result (a report's HTML), once it has finished. */
  get: (kind: string, key: string) => call<Job>('GET', `/jobs/${encodeURIComponent(kind)}/${encodeURIComponent(key)}`),
};

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: { 'X-SCC-Token': token, ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, typeof data.detail === 'string' ? data.detail : res.statusText);
  return data as T;
}

export type Risk = 'low' | 'medium' | 'high';
export type Severity = Risk;

export interface Site {
  name: string; url: string; kind: string; gsc_property: string | null; publishing: string | null;
  last_crawl: string | null; pages: number; pending_proposals: number;
  issues: { total: number; by_severity: Partial<Record<Severity, number>>; by_discipline: Record<string, number> };
}

export interface Window {
  start: string; end: string; days_with_data: number; clicks: number; impressions: number;
  ctr: number | null; avg_position: number | null;
}

export interface HistoryEntry {
  approvals: { decision: string; reason: string | null; decided_by: string; decided_at: string }[];
  publish_events: { action: string; adapter: string; external_ref: string | null; ok: number; detail: string | null; at: string }[];
}

export interface Proposal {
  id: number; site: string; url: string; kind: string; field: string | null; risk: Risk; status: string;
  label: string; summary: string; path: string;
  evidence: { live?: boolean; live_note?: string; issue_code?: string | null };
  before_value: string | null; after_value: unknown; reason: string | null; created_by: string | null;
  ai_model: string | null; created_at: string; updated_at: string;
  confirmation_phrase: string | null; issue?: { code: string; title: string; fix: string } | null;
  history: HistoryEntry;
  receipt?: { step: string; done: boolean; at: string | null; note: string | null }[];
  published_at: string | null; scheduled_at: string | null;
  results: Record<string, { before: Window; after: Window; enough_data: boolean; verdict?: string; verdict_note?: string; uplift_clicks?: number }> | null;
}

export interface IssueGroup {
  code: string; severity: Severity; discipline: string; title: string; fix: string | null; count: number;
  examples: { url?: string; subject?: string; detail?: Record<string, unknown> }[];
}

export interface SiteIssues {
  counts: Site['issues'];
  groups: IssueGroup[];
  crawl: { crawl_id: number; finished_at: string; pages_fetched: number; html_pages: number;
           indexable_pages: number; truncated: boolean; robots_status: string } | null;
  gsc: { start: string; end: string; clicks: number; impressions: number } | null;
}

export const api = {
  health: () => call<{ ok: boolean; version: string; actor: string; demo: { site_url: string } | null }>('GET', '/health'),
  sites: () => call<{ sites: Site[] }>('GET', '/sites'),
  issues: (site: string) => call<SiteIssues>('GET', `/sites/${encodeURIComponent(site)}/issues`),
  /** Start a crawl as a background job (it keeps running when another screen is opened). */
  startCrawl: (site: string, max_pages = 500) =>
    call<Started>('POST', `/sites/${encodeURIComponent(site)}/crawl`, { max_pages, background: true }),
  crawl: (site: string, max_pages = 500) =>
    call<{ crawl_id: number; urls: number; audit: { open: number; new: number; resolved: number } }>(
      'POST', `/sites/${encodeURIComponent(site)}/crawl`, { max_pages }),
  proposals: (status = 'pending') => call<{ proposals: Proposal[] }>('GET', `/proposals?status=${status}`),
  approve: (id: number, body: { edited_value?: unknown; typed_confirmation?: string; publish?: boolean }) =>
    call<Proposal>('POST', `/proposals/${id}/approve`, body),
  approveLowRisk: (site: string, ids: number[]) =>
    call<{ approved: number[] }>('POST', `/sites/${encodeURIComponent(site)}/approve-low-risk`, { ids }),
  reject: (id: number, reason: string) => call<Proposal>('POST', `/proposals/${id}/reject`, { reason }),
  publish: (id: number) => call<Proposal>('POST', `/proposals/${id}/publish`),
  rollback: (id: number) => call<Proposal>('POST', `/proposals/${id}/rollback`),
  verify: (id: number) => call<Proposal>('POST', `/proposals/${id}/verify`),
};

// ------------------------------------------------------------------ dashboard screens

export interface Period { clicks: number; impressions: number; ctr: number | null; position: number | null }
export interface Periods { days: number; end: string; current: Period; previous: Period }
export type Bands = Record<'1-3' | '4-10' | '11-20' | '21+', number>;

export interface Overview {
  site: { name: string; url: string; kind: string };
  health: { now: number | null; pages: number; band: string | null; pages_with_errors: number | null;
            series: { at: string; health: number }[] };
  dashboard: Dashboard;
  ai_readiness: { issues: number; serious: number; blocked: string[] };
  issues: Site['issues'];
  search: { periods: Periods | null; daily: { date: string; clicks: number; impressions: number }[];
            keywords: number; bands: Bands };
  speed: { pages_tested: number; median_performance: number | null; median_lcp_ms: number | null;
           slow_pages: number; last_tested: string | null };
  backlinks: { links: number; referring_domains: number };
  ai: { prompts: number; answers: number; cited: number; mentioned: number };
  pending_proposals: number;
}

export interface DashArea {
  key: string; label: string; score: number | null; series: (number | null)[]; issues: number; worst: string | null; disciplines: string[];
}
export interface DashIssue extends Omit<WhatsNewRow, 'severity'> {
  severity: 'critical' | 'high' | 'medium' | 'low'; ref?: string; site_level?: boolean; source?: string;
  template_wide: boolean; effort: 'low' | 'medium' | 'high'; area: string; has_proposals: boolean;
}
export interface Dashboard {
  score?: number | null; band?: string | null; score_series?: (number | null)[]; pages?: number; pages_with_errors?: number | null;
  finding_counts?: { critical: number; high: number; medium: number; low: number } | null; minor_count?: number | null;
  areas: DashArea[]; top_issues: DashIssue[]; next: DashIssue[];
  status: { healthy: number; issues: number; redirects: number; broken: number; noindex: number } | null;
  change: { score: number | null; new: number | null; fixed: number | null; since: string } | null;
}

export interface WhatsNewRow {
  code: string; title: string; severity: Severity; discipline: string; fix: string | null;
  count: number; change: number | null; trend: number[];
}

export interface AuditTrend {
  crawl_id: number; at: string; health: number; pages: number; pages_with_errors: number;
  by_code: Record<string, number>; by_severity: Partial<Record<Severity, number>>;
}

export interface Keyword {
  query: string; page: string | null; clicks: number; impressions: number; ctr: number | null;
  position: number | null; previous_position: number | null; position_change: number | null;
  clicks_change: number; new: boolean;
}

export interface SpeedTest {
  id: number; url: string; device: 'mobile' | 'desktop'; source: string; tested_at: string;
  performance: number | null; accessibility: number | null; best_practices: number | null; seo: number | null;
  lcp_ms: number | null; cls: number | null; tbt_ms: number | null; fcp_ms: number | null; si_ms: number | null;
  ttfb_ms: number | null; page_bytes: number | null; error: string | null;
  field: { lcp_ms?: number; inp_ms?: number; cls?: number; category?: string; scope?: string } | null;
  opportunities: { id: string; title: string; savings_ms?: number | null; savings_bytes?: number | null }[];
  audits?: { lcp_phases?: LcpPhase[] } | null;
}

export interface LcpPhase { phase: string; label: string; ms: number }

const site = (name: string) => `/sites/${encodeURIComponent(name)}`;

export const screens = {
  overview: (name: string) => call<Overview>('GET', `${site(name)}/overview`),
  audit: (name: string) => call<{ whats_new: WhatsNewRow[]; trends: AuditTrend[] }>('GET', `${site(name)}/audit`),
  keywords: (name: string, days = 28) =>
    call<{ keywords: Keyword[]; bands: Bands; periods: Periods | null }>('GET', `${site(name)}/keywords?days=${days}`),
  speed: (name: string, device = 'mobile') =>
    call<{ tests: SpeedTest[]; available: { lighthouse: boolean; psi_key: boolean } }>('GET', `${site(name)}/speed?device=${device}`),
  runSpeed: (name: string, body: { urls?: string[]; limit?: number; device?: string }) =>
    call<{ tested: number; errors: string[] }>('POST', `${site(name)}/speed`, body),
  /** device 'both': phone and desktop in one job (Lighthouse runs once per screen size). */
  startSpeed: (name: string, body: { urls?: string[]; limit?: number; device?: 'mobile' | 'desktop' | 'both' }) =>
    call<Started>('POST', `${site(name)}/speed`, { ...body, background: true }),
};

export interface Finding { severity: Severity; text: string }
export interface Inspection {
  url: string;
  http: { status: number; final_url: string | null; response_ms: number; bytes: number; http_version: string;
          content_type: string | null; redirects: { url: string; status: number }[]; headers: Record<string, string> };
  robots_txt: { allowed: boolean; note: string };
  indexability: { indexable: boolean; reasons: string[] };
  content?: { title: string | null; title_length: number; meta_description: string | null; meta_description_length: number;
              h1s: string[]; headings: { level: number; text: string }[]; word_count: number; main_words?: number | null; lang: string | null;
              viewport: boolean; canonical: string | null; meta_robots: string | null; x_robots_tag: string | null };
  structured_data?: { jsonld: { type: string; block: number; missing_required: string[]; missing_recommended: string[]; fields: string[] }[];
                      errors: { block: number; error: string }[]; microdata: string[] };
  social?: { open_graph: Record<string, string>; twitter: Record<string, string>; missing: string[] };
  images?: { total: number; missing_alt: number; missing_size: number;
             items: { src: string | null; alt: string | null; has_size: boolean; lazy: boolean }[] };
  links?: { internal: number; external: number; nofollow: number;
            items: { url: string; anchor: string; internal: boolean; nofollow: boolean; sponsored: boolean; ugc: boolean }[] };
  hreflang?: { lang: string; url: string }[];
  mixed_content?: number;
  rendered?: { available: boolean; note?: string; error?: string; differences: string[]; word_count?: number; links?: number };
  summary?: Finding[];
  site?: { name: string; inbound_links: { url: string; anchor: string | null }[];
           search: { clicks: number; impressions: number; position: number | null;
                     queries: { query: string; clicks: number; impressions: number; position: number | null }[] };
           speed: SpeedTest | null; issues: { code: string; severity: Severity; subject: string; title: string }[] };
}

export const inspectApi = {
  pages: (name: string) => call<{ pages: { url: string; status_code: number | null; title: string | null }[] }>('GET', `${site(name)}/pages`),
  inspect: (name: string, url: string, render: boolean) =>
    call<Inspection>('GET', `${site(name)}/inspect?url=${encodeURIComponent(url)}&render=${render}`),
};

export interface Tracked {
  query: string; target_url: string | null; ranking_url: string | null; wrong_page: boolean;
  position: number | null; best: number | null; change_7d: number | null; change_28d: number | null; clicks_28d: number;
  series: { date: string; position: number | null; clicks: number; impressions: number }[];
}
export interface KeywordGroup {
  name: string; words: string[]; keywords: string[]; size: number; clicks: number; impressions: number;
  position: number | null; pages: string[]; split: boolean; opportunity: string | null;
}
export interface BreakdownRow {
  value: string; name: string; clicks: number; impressions: number; ctr: number | null; position: number | null;
  share: number; clicks_change: number;
}

export const kwApi = {
  tracker: (name: string) => call<{ end: string | null; keywords: Tracked[];
    suggestions: { query: string; position: number; impressions: number; page: string | null }[] }>('GET', `${site(name)}/rank-tracker`),
  track: (name: string, query: string, target_url?: string) =>
    call<{ query: string }>('POST', `${site(name)}/rank-tracker`, { query, target_url: target_url || null }),
  untrack: (name: string, query: string) =>
    call<{ removed: boolean }>('DELETE', `${site(name)}/rank-tracker?query=${encodeURIComponent(query)}`),
  groups: (name: string, days: number) => call<{ groups: KeywordGroup[] }>('GET', `${site(name)}/keyword-groups?days=${days}`),
  breakdown: (name: string, days: number) =>
    call<{ countries: BreakdownRow[]; devices: BreakdownRow[] }>('GET', `${site(name)}/search-breakdown?days=${days}`),
  cannibalization: (name: string, days: number) => call<{ searches: Cannibal[] }>('GET', `${site(name)}/cannibalization?days=${days}`),
  opportunities: (name: string, days: number) => call<Opportunities>('GET', `${site(name)}/opportunities?days=${days}`),
  setValue: (name: string, conversion_rate: number, customer_value: number, currency: string) =>
    call<{ saved: boolean }>('POST', `${site(name)}/value`, { conversion_rate, customer_value, currency }),
};

export interface Cannibal {
  query: string; impressions: number; clicks: number; main: string; advice: string;
  kind?: 'pages' | 'url_variants'; evenness?: number; swaps?: number; act?: boolean; signal?: 'strong' | 'medium' | 'weak';
  pages: { page: string; clicks: number; impressions: number; position: number | null }[];
}
export interface Opportunities {
  target: number; days: number; conversion_rate: number | null; customer_value: number | null;
  total_extra_clicks: number; total_extra_value: number | null;
  searches: { query: string; page: string | null; position: number; impressions_month: number; clicks_month: number;
              clicks_at_target: number; extra_clicks: number; extra_customers?: number; extra_value?: number }[];
}

export interface Idea { keyword: string; intent: string; sources: string[]; score: number;
  your_position: number | null; your_impressions: number | null; your_page: string | null }
export interface IdeasResult { seed: string; locale: string; ideas: Idea[]; questions: string[]; requests: number;
  note: string | null; counts: Record<string, number>;
  groups: { name: string; size: number; keywords: string[]; score: number; covered: number }[] }
export const ideasApi = {
  get: (name: string, seed: string, lang: string, country: string, deep: boolean) =>
    call<IdeasResult>('GET', `${site(name)}/ideas?seed=${encodeURIComponent(seed)}&lang=${lang}&country=${country}&deep=${deep}`),
};

export interface RefDomain { domain: string; links: number; pages: number; targets: number; followed: boolean;
  domain_rating: number | null; page_rank: number | null; first_seen: string | null; top_anchors: string[]; lost_links: number }
export interface BacklinkSummary {
  totals: { links: number; referring_domains: number; followed_domains: number; new_domains_30d: number; lost_links: number;
            median_domain_rating: number | null };
  own_page_rank: { score: number | null; global_rank: number | null } | null;
  domains: RefDomain[];
  anchors: { total: number; kinds: Record<string, number>; share: Record<string, number>; top: [string, number][]; warning: string | null };
  top_pages: { url: string; domains: number }[];
  new_by_month: { month: string; domains: number }[];
  history: { date: string; links: number; referring_domains: number; followed_domains: number }[];
  has_key: boolean;
}
export const backlinksApi = {
  summary: (name: string) => call<BacklinkSummary>('GET', `${site(name)}/backlinks`),
  upload: (name: string, filename: string, content_b64: string) =>
    call<{ rows: number; added: number; updated: number; skipped: number }>('POST', `${site(name)}/backlinks/import`, { filename, content_b64 }),
  pageRank: (name: string) => call<{ fetched: number; cached: number }>('POST', `${site(name)}/backlinks/page-rank`),
  bing: (name: string) => call<Job>('POST', `${site(name)}/backlinks/bing`),
  broken: (name: string, urls: string[]) => call<Job>('POST', `${site(name)}/backlinks/broken`, { urls }),
  spam: (name: string) => call<SpamWatch>('GET', `${site(name)}/backlinks/spam`),
  disavowPath: (name: string) => `${site(name)}/backlinks/disavow`,
};
export interface SpamWatch {
  domains: number; new_30d: number; usual_month: number; spike: boolean; new_spam_30d: number;
  spam_domains: { domain: string; first_seen: string | null; why: string[]; examples: { page: string; anchor: string }[] }[];
  bing_key: boolean; bing_last: string | null;
}
export interface DeadLink { dead_link: string; anchor: string; why: string; our_page: string | null; our_title: string | null }
export interface BrokenPage { page: string; title?: string; checked?: number; skipped?: string; dead: DeadLink[]; prospect?: boolean }
export interface WatchData {
  index: { pages: number; checked: number; indexed: number; last_check: string | null; connected: boolean; signed_in: boolean;
    live: boolean; not_indexed: { url: string; coverage: string | null; checked_at: string; dropped: boolean }[] };
  hack: { checked: number; last_check: string | null; live: boolean;
    problems: { url: string; kind: string; view: string; goes_to?: string; spam_words?: string[] }[] };
}
export interface LocalData {
  local: boolean; places: string[]; has_search_data: boolean; rule: string;
  ideas: { place: string; impressions: number; queries: string[]; needs: string[] }[];
  covered: { place: string; impressions: number; page: string }[];
  near_me: { impressions: number; queries: string[] };
  places_key: boolean;
  profile: { date: string; place_id: string | null; name: string | null; rating: number | null; reviews: number | null;
    status: string | null; has_hours: number | null; photos: number | null; maps_url: string | null; query: string | null;
    rank: number | null; competitors: { name: string; rating: number | null; reviews: number }[] } | null;
}
export const watchApi = {
  get: (name: string) => call<WatchData>('GET', `${site(name)}/watch`),
  index: (name: string) => call<Job>('POST', `${site(name)}/watch/index`),
  hack: (name: string) => call<Job>('POST', `${site(name)}/watch/hack`),
  local: (name: string) => call<LocalData>('GET', `${site(name)}/local`),
  profile: (name: string) => call<Job>('POST', `${site(name)}/local/profile`),
};

export interface EngineAnswer { cited: boolean; mentioned: boolean; position: number | null; competitors: string[];
  checked_at: string; excerpt: string | null; cited_urls: string[] }
export interface AiVisibility {
  prompts: { id: number; prompt: string; engines: Record<string, EngineAnswer>; last_checked: string | null; due: boolean; gap: boolean;
             bucket?: string; branded?: boolean; runs?: { count: number; named: number; stable: boolean | null; lost: boolean } }[];
  totals: { prompts: number; answers: number; cited: number; mentioned: number; due: number; gaps: number;
            unbranded_answers?: number; unbranded_cited?: number; unbranded_mentioned?: number; stable_share?: number | null; lost?: number };
  by_engine: Record<string, { checked: number; cited: number; mentioned: number }>;
  share_of_voice: { domain: string; answers: number }[];
  trend: { day: string; checks: number; cited: number; mentioned: number }[];
  brand_terms: string[]; suggestions: string[]; engines: string[];
  bing: { by_month: { month: string; engine: string; citations: number }[]; top_pages: { page: string; citations: number }[] };
}
export const aiApi = {
  get: (name: string) => call<AiVisibility>('GET', `${site(name)}/ai-visibility`),
  addPrompt: (name: string, prompt: string) => call<{ id: number }>('POST', `${site(name)}/ai-visibility/prompts`, { prompt }),
  removePrompt: (name: string, id: number) => call<{ removed: boolean }>('DELETE', `${site(name)}/ai-visibility/prompts/${id}`),
  record: (name: string, body: { prompt: string; engine: string; answer: string; sources: string[] }) =>
    call<{ cited: boolean; mentioned: boolean; competitors: string[] }>('POST', `${site(name)}/ai-visibility/answers`, body),
};

export const reportApi = {
  make: (name: string, days: number, pdf: boolean) =>
    call<{ html_path: string; pdf_path: string | null; pdf_error: string | null; html: string }>('POST', `${site(name)}/report`, { days, pdf }),
  start: (name: string, days: number, pdf: boolean) => call<Started>('POST', `${site(name)}/report`, { days, pdf, background: true }),
};

/** What changed since the previous audit (counts); null on the first audit of a site. */
export interface SinceCounts { date: string; overall_was: number | null; overall_change: number | null;
  fixed: number; new: number; better: number; worse: number }
export function sinceText(s: SinceCounts | null | undefined): string {
  if (!s) return '';
  const ch = s.overall_change;
  const parts = [ch !== null ? `score ${ch > 0 ? '+' : ''}${ch}` : '', s.fixed ? `${s.fixed} fixed` : '',
    s.better ? `${s.better} on fewer pages` : '', s.new ? `${s.new} new` : '', s.worse ? `${s.worse} on more pages` : '']
    .filter(Boolean);
  return `Since the audit of ${s.date}: ${parts.join(', ') || 'no change'}.`;
}
export interface AuditReportResult {
  since?: SinceCounts | null;
  html_path: string; pdf_path: string | null; pdf_error: string | null; html: string;
  pages: number | null; pdf_bytes?: number; findings: number; overall: number | null; live_error: string | null;
  visual_error?: string | null; ux_measured?: boolean;
}
export const auditReportApi = {
  make: (name: string, opts: { pdf: boolean; read_pages: boolean; pages?: number; visual?: boolean; design_review?: boolean }) =>
    call<AuditReportResult>('POST', `${site(name)}/audit-report`, { pages: 10, ...opts }),
  start: (name: string, opts: { pdf: boolean; read_pages: boolean; pages?: number; visual?: boolean; design_review?: boolean }) =>
    call<Started>('POST', `${site(name)}/audit-report`, { pages: 10, ...opts, background: true }),
  /** API path of the newest audit file, for download(). */
  filePath: (name: string, pdf: boolean) => `${site(name)}/audit-report/file${pdf ? '?pdf=true' : ''}`,
};

export interface PaidBudget { cap_usd: number; spent_usd: number; month: string; remaining_usd: number; configured: boolean }
export interface KwMetric { keyword: string; volume: number | null; cpc: number | null; competition: string | null; difficulty: number | null }
export const paidApi = {
  budget: () => call<PaidBudget>('GET', '/paid'),
  setCap: (usd: number) => call<PaidBudget>('POST', '/paid/cap', { usd }),
  metrics: (keywords: string[], country: string, lang: string) =>
    call<{ metrics: Record<string, KwMetric>; fetched: number; from_cache: number; budget: PaidBudget }>(
      'POST', '/paid/keyword-metrics', { keywords, country, lang }),
};

export interface ClaudeModel { id: string; label: string; per_check_usd: number; per_draft_usd: number }
export interface Addon {
  id: 'dataforseo' | 'anthropic' | 'perplexity'; name: string; category: string; key_label: string; signup: string; billing: string;
  suggested_cap: number; adds: string[]; free_without: string[];
  connected: boolean; cap_usd: number; spent_usd: number; remaining_usd: number; month: string; active: boolean;
  settings?: { model: string; visibility_engines: string[]; drafts: boolean }; models?: ClaudeModel[];
}
export interface PaidRankRow {
  keyword: string; device: string; position: number | null; previous: number | null; url: string | null;
  ai_overview: boolean; ai_cited: boolean; ai_sources: string[]; top: [number, string][];
}
export interface MapsGrid {
  keyword: string; date: string; points: { point: string; position: number | null }[];
  top3_share: number | null; top10_share: number | null; average: number | null; competitors: [number, string, number | null, number | null][];
}
export interface PaidRanks {
  date: string | null; previous_date?: string | null; rows: PaidRankRow[]; ai_overview_share?: number | null; ai_cited?: number;
  maps: MapsGrid[]; pending: number;
}
/** A fix made by a fixed rule (no AI), with how it was checked. */
export interface RuleFix { ref: string; what: string; files: string[]; proof?: string; partial?: string | null; proposals?: number[] | null }
export interface FixResult {
  route: 'code' | 'proposals'; proposals: number[]; changed: boolean; stat?: string; files?: string[];
  rule_fixed?: RuleFix[]; claude_ran?: boolean;
  fixed: { ref?: string; what?: string }[]; needs_owner: { ref?: string; why?: string }[]; summary: string;
}
export interface FixInfo {
  route: 'code' | 'proposals'; claude: boolean; kind: string; platform: string; connected: boolean;
  /** How approved changes reach the website; null = not connected (drafts only). */
  adapter: 'git' | 'wordpress' | null;
  /** 'login': the Claude Code login on this PC (Claude plan); 'api_key': ANTHROPIC_API_KEY (billed per use). */
  claude_account: 'login' | 'api_key';
  rule_codes?: string[];
  status:{ running: boolean; step?: string; error?: string; result?: FixResult };
}
export interface CodeDiff {
  diff: string; truncated: boolean; files: string[]; stat: string | null; summary: string;
  rule_fixed?: RuleFix[]; proof?: { files_checked: number; edits_undone: number } | null;
  fixed: { ref?: string; what?: string }[]; needs_owner: { ref?: string; why?: string }[];
}
export const handoffApi = {
  make: (name: string) => call<{ md: string; json: string; findings: number }>('POST', `${site(name)}/handoff`),
  filePath: (name: string, fmt: 'md' | 'json') => `${site(name)}/handoff/file?fmt=${fmt}`,
};
export const fixesApi = {
  get: (name: string) => call<FixInfo>('GET', `${site(name)}/fixes`),
  start: (name: string, refs: string[], useClaude = true, draftsOk = false) =>
    call<{ started: boolean }>('POST', `${site(name)}/fixes`, { refs, use_claude: useClaude, drafts_ok: draftsOk }),
  diff: (id: number) => call<CodeDiff>('GET', `/proposals/${id}/diff`),
};
export interface ClientAudit {
  name: string; url: string; added: string | null;
  last: { at: string; overall: number | null; findings: number | null; pdf_path: string | null; html_path: string | null;
          pages_read: number; pdf_error: string | null; visual_error: string | null; design_review: boolean;
          review?: Reviewer; reviewed_by?: string | null; speed_error?: string | null; since?: SinceCounts | null } | null;
  job: { running: boolean; step?: string; error?: string };
}
/** Audits of client websites: kept apart from the owner's own sites (not in the site picker, Setup or nightly jobs). */
export const clientAuditApi = {
  list: () => call<{ audits: ClientAudit[] }>('GET', '/client-audits'),
  /** speed: key pages speed-tested on a phone (0: none). */
  start: (address: string, pages: number, review: Reviewer, speed = 3) =>
    call<{ name: string; base_url: string; existing: boolean; started: boolean }>('POST', '/client-audits',
      { address, pages, review, speed }),
  /** reviewOnly: keep the last crawl and screenshots, only review the design again (e.g. with Claude). */
  rerun: (name: string, pages: number, review: Reviewer, reviewOnly = false, speed = 3) =>
    call<{ started: boolean }>('POST', `/client-audits/${encodeURIComponent(name)}/run`,
      { pages, review, review_only: reviewOnly, speed }),
  remove: (name: string) => call<{ removed: string }>('DELETE', `/client-audits/${encodeURIComponent(name)}`),
};
export interface ClaudeInfo { installed: boolean; account: 'login' | 'api_key' }
/** What a site sells, to whom, where and what a visitor should do. The checks, the design reviews and Claude's
 *  marketing skills read it. The document uses the marketing skills' "Product Marketing Context" format. */
export interface BusinessFields {
  kind: string | null; main_action: string | null; one_liner: string | null; area: string | null; customers: string | null;
  prices: string | null; proof: string | null; voice: string | null; competitors: string | null;
}
export interface BusinessProfile {
  site: string; base_url: string; fields: BusinessFields; document: string | null; updated_at: string | null;
  enquiry_site: boolean | null; kinds: Record<string, string>; actions: Record<string, string>;
}
/** The tool's marketing skills (Marketing screen): each run gives one skill to Claude Code for one site. */
export interface MarketingSkill { id: string; group: string; description: string; own: boolean }
export interface MarketingResult { file: string; skill: string | null; request: string | null; at: string | null; proposals: number; cost_usd?: number | null; by?: string | null }
export const marketingApi = {
  skills: () => call<{ skills: MarketingSkill[]; local: LocalAiInfo; claude: ClaudeInfo }>('GET', '/marketing/skills'),
  results: (name: string) => call<{ results: MarketingResult[] }>('GET', `${site(name)}/marketing`),
  result: (name: string, file: string) => call<{ file: string; text: string }>('GET', `${site(name)}/marketing/${encodeURIComponent(file)}`),
  /** engine 'local' (Ollama on this PC, free; the default) or 'claude' (optional, the Claude Code login). */
  run: (name: string, skill: string, request: string, engine: 'local' | 'claude' = 'local') =>
    call<Started>('POST', `${site(name)}/marketing`, { skill, request, engine }),
};
/** The auditor's own UI/UX design score (0-100): it overrides the AI's score sheet until cleared (null). */
export const designScoreApi = {
  set: (name: string, score: number | null, note = '') =>
    call<{ score: number | null; rewriting: boolean }>('POST', `${site(name)}/design-score`, { score, note, rewrite: true }),
};
export const businessApi = {
  get: (name: string) => call<BusinessProfile>('GET', `${site(name)}/business`),
  save: (name: string, fields: Partial<BusinessFields>, document?: string | null) =>
    call<BusinessProfile>('PUT', `${site(name)}/business`, { fields, document: document ?? null }),
  draft: (name: string) => call<{ document: string }>('POST', `${site(name)}/business/draft`),
};
/** Who looks at the screenshots like a designer: a model in Ollama on this PC (free), Claude, or nobody. */
export type Reviewer = 'local' | 'claude' | 'none';
export interface LocalAiInfo { installed: boolean; running: boolean; vision_model: string | null; ready: boolean; note: string;
  models: { name: string; vision: boolean; size_gb: number }[] }
export const localAiApi = {
  info: () => call<LocalAiInfo>('GET', '/local-ai'),
};
export const claudeApi = {
  info: () => call<ClaudeInfo>('GET', '/claude'),
};
export const visualApi = {
  /** designReview: also let Claude Code look at the screenshots (runs on the owner's Claude account). */
  capture: (name: string, designReview = true) =>
    call<{ started: boolean }>('POST', `${site(name)}/visual/capture`, { design_review: designReview }),
  status: (name: string) => call<{ status: { running: boolean; done?: number; total?: number | null; error?: string; finished_at?: string } }>('GET', `${site(name)}/visual`),
};
export const addonsApi = {
  list: () => call<{ addons: Addon[] }>('GET', '/addons'),
  connect: (id: string, key: string) => call<{ addons: Addon[] }>('POST', `/addons/${id}/key`, { key }),
  disconnect: (id: string) => call<{ addons: Addon[] }>('DELETE', `/addons/${id}/key`),
  cap: (id: string, usd: number) => call<{ addons: Addon[] }>('POST', `/addons/${id}/cap`, { usd }),
  test: (id: string) => call<{ ok: boolean; message: string }>('POST', `/addons/${id}/test`),
  aiSettings: (s: { model?: string; drafts?: boolean; visibility_engines?: string[] }) => call<{ addons: Addon[] }>('POST', '/addons/ai/settings', s),
  aiChecks: (name: string) => call<{ checked: number; spent: number; stopped: string | null; errors: string[] }>('POST', `${site(name)}/addons/ai-checks`),
  ranks: (name: string) => call<PaidRanks>('GET', `${site(name)}/paid-ranks`),
  startRanks: (name: string) => call<{ posted: number; note?: string }>('POST', `${site(name)}/paid-ranks/start`),
  collectRanks: (name: string) => call<{ collected: number }>('POST', `${site(name)}/paid-ranks/collect`),
  mapsGrid: (name: string, keywords: string[], lat: number, lng: number, spacing_km: number) =>
    call<{ posted: { posted: number; points: number }[] }>('POST', `${site(name)}/maps-grid`, { keywords, lat, lng, spacing_km }),
};

export interface SystemHealth {
  runs: { id: number; trigger: string; started_at: string; finished_at: string | null; status: 'running' | 'ok' | 'partial' | 'failed';
          errors: Record<string, Record<string, string>>; error: string | null; published: number; measured: number }[];
  sites: { name: string; last_crawl: string | null; gsc_property: string | null; gsc_data_until: string | null; site_watch?: SiteWatch | null }[];
  backups: { file: string; size: number; at: string }[];
  running: boolean; due: boolean; gsc_connected: boolean; gsc_connected_at: string | null;
  task: { installed: boolean | null; next_run_time?: string; status?: string; note?: string };
  warnings: string[]; database: string; notifications: boolean;
}
export interface SiteWatch {
  checked_at: string | null;
  homepage?: { ok: boolean; status?: number; ms?: number; error?: string } | null;
  certificate?: { ok: boolean; expires?: string; days_left?: number; error?: string } | null;
  domain?: { ok: boolean; name?: string; expires?: string | null; days_left?: number | null; error?: string } | null;
}

export const systemApi = {
  health: () => call<SystemHealth>('GET', '/system'),
  run: () => call<{ started: boolean }>('POST', '/system/run'),
  backup: () => call<{ file: string }>('POST', '/system/backup'),
  movePackage: (keys: boolean) =>
    call<{ path: string; bytes: number; sites: string[]; keys: string[] }>('POST', '/system/move-package', { keys }),
  setNotifications: (on: boolean) => call<{ notifications: boolean }>('POST', '/system/notifications', { on }),
  testNotification: () => call<{ sent: boolean }>('POST', '/system/notifications/test'),
};

type SaveResult = { saved: boolean; path?: string; cancelled?: boolean; error?: string };
declare global {
  interface Window { pywebview?: { api?: { save_download?: (path: string, filename: string) => Promise<SaveResult> } } }
}

/** Save a file the API returns (the session token rides in the header, so a plain link would not work).
 *  In the desktop window the app's own Save dialog is used, so a PDF is offered as "PDF document (*.pdf)"
 *  instead of only "All files". Resolves to where it was saved, or null when cancelled or in a browser. */
export async function download(path: string, filename: string): Promise<string | null> {
  const desktopSave = window.pywebview?.api?.save_download;
  if (desktopSave) {
    const r = await desktopSave(path, filename);
    if (r.error) throw new ApiError(0, r.error);
    return r.saved ? (r.path ?? null) : null;
  }
  const res = await fetch(`/api${path}`, { headers: { 'X-SCC-Token': token } });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new ApiError(res.status, typeof data.detail === 'string' ? data.detail : res.statusText);
  }
  const url = URL.createObjectURL(await res.blob());
  const a = Object.assign(document.createElement('a'), { href: url, download: filename });
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
  return null;
}

export type StepState = 'done' | 'needs_you' | 'todo' | 'waiting' | 'optional' | 'working';
export interface SetupStep {
  id: string; title: string; state: StepState; detail: string;
  found?: string[]; links?: Record<string, string>; method?: 'META' | 'FILE'; token?: string; automatic?: boolean;
  platform?: string; keys?: Record<string, boolean>; via?: 'mcp' | 'rest' | null;
}
export interface SetupLog { step: string; ok: boolean | null; message: string; at: string }
export interface SetupStatus {
  site: string | null; steps: SetupStep[]; next: string | null; complete: boolean;
  run: { state: 'idle' | 'running' | 'done' | 'failed'; log: SetupLog[]; started_at: string | null; finished_at: string | null; site: string | null };
}
export const setupApi = {
  status: (site?: string) => call<SetupStatus>('GET', `/setup${site ? `?site=${encodeURIComponent(site)}` : ''}`),
  remove: (site: string) => call<{ removed: string; rows: number }>('DELETE', `/sites/${encodeURIComponent(site)}`),
  addSite: (address: string) => call<{ name: string; base_url: string; platform: string; existing: boolean }>('POST', '/setup/site', { address }),
  auto: (site: string) => call<SetupStatus['run']>('POST', `/setup/auto?site=${encodeURIComponent(site)}`),
  clientFile: (body: { path?: string; content_b64?: string }) => call<{ project_id: string | null }>('POST', '/setup/google/client', body),
  signIn: () => call<{ state: string; error: string | null }>('POST', '/setup/google/signin'),
  verify: (site: string) => call<{ verified: boolean; message?: string; property?: string; sitemap?: { submitted: string | null; note?: string } }>(
    'POST', `/sites/${encodeURIComponent(site)}/setup/verification`),
  wordpress: (site: string, username: string, password: string, via: 'mcp' | 'rest' = 'rest') =>
    call<{ user: string; roles: string[]; warning: string | null; via: 'mcp' | 'rest' }>('POST', `/sites/${encodeURIComponent(site)}/setup/wordpress`, { username, password, via }),
  git: (site: string, repo: string) => call<{ repo: string; pages: number }>('POST', `/sites/${encodeURIComponent(site)}/setup/git`, { repo }),
  key: (which: string, value: string) => call<{ saved: string }>('POST', '/setup/keys', { which, value }),
  nightly: () => call<{ installed: boolean }>('POST', '/setup/nightly'),
};

export interface BotReport {
  bots: { bot: string; kind: string; hits: number; pages: number; last_seen: string; status: Record<string, number> }[];
  daily: ({ date: string } & Record<string, number | string>)[];
  errors: { path: string; status: number; hits: number }[];
  top_ai_pages: { path: string; hits: number }[];
  not_crawled: string[];
  range: { from: string; to: string } | null;
}
export const logsApi = {
  report: (name: string) => call<BotReport>('GET', `${site(name)}/logs`),
  upload: (name: string, filename: string, content_b64: string) =>
    call<{ lines: number; bot_requests: number; from: string | null; to: string | null; bots: string[] }>(
      'POST', `${site(name)}/logs/import`, { filename, content_b64 }),
};

// ------------------------------------------------------------------ Launch Mode

export type LaunchItemState = 'pass' | 'fail' | 'warn' | 'unknown' | 'later' | 'todo';
export interface LaunchItem {
  key: string; group: 'blocker' | 'recommended' | 'after'; title: string; fix: string;
  state: LaunchItemState; count: number; examples: string[]; detail?: string;
}
export interface LadderPage {
  url: string; rungs: Record<'live' | 'seen' | 'top30' | 'top10' | 'click', string | null>;
  step: string | null; best_position: number | null; impressions: number; clicks: number; hint: string | null;
}
export interface Ladder {
  started: boolean; launched_at?: string; day?: number; days?: number; done?: boolean;
  rungs?: { key: string; label: string; pages: number }[]; total?: number; pages?: LadderPage[];
  milestones?: { rung: string; label: string; text: string; date: string; day: number; url: string }[];
  gsc_connected?: boolean; data_until?: string | null;
}
export interface LaunchOverview {
  site: string; base_url: string; mode: 'off' | 'preview' | 'live';
  state: { preview_url?: string; started_at?: string; launched_at?: string | null };
  preview?: { ok: boolean; url: string; status: number | null; error: string | null };
  checklist?: { items: LaunchItem[]; blockers_open: number; ready: boolean;
                crawl: { id: number; finished_at: string; pages: number; from_preview: string | null } | null };
  ladder?: Ladder;
}
export interface RedirectItem { old: string; old_title: string | null; target: string | null; score: number;
  bucket: 'apply' | 'review' | 'skip'; why: string; kind: string; clicks_90d: number; linking_sites: number }
export interface RedirectPlan { items: RedirectItem[]; note?: string; old_pages?: number; new_pages?: number; kept?: number;
  counts?: { apply: number; review: number; skip: number } }
export const redirectApi = {
  plan: (name: string) => call<RedirectPlan>('GET', `${site(name)}/redirect-plan`),
  propose: (name: string, old_urls: string[]) => call<{ proposed: number[] }>('POST', `${site(name)}/redirect-plan/propose`, { old_urls }),
};
export interface LostUrl { url: string; path: string; status: number; first_archived: string; via_redirect: string | null;
  linking_sites: number; clicks: number; target: string | null; score: number; bucket: 'apply' | 'review' | 'skip'; why: string }
export interface LostUrlsResult { checked_at: string; archived: number; already_crawled: number; to_check: number; checked: number;
  check_truncated: boolean; live: number; redirected: number; other: number; lost: LostUrl[]; archive_errors: string[];
  archive_truncated: boolean }
export const lostApi = {
  status: (name: string) => call<{ running: boolean; error?: string; result: LostUrlsResult | null }>('GET', `${site(name)}/lost-urls`),
  check: (name: string) => call<{ started: boolean }>('POST', `${site(name)}/lost-urls/check`),
  propose: (name: string, paths: string[]) => call<{ proposed: number[] }>('POST', `${site(name)}/lost-urls/propose`, { paths }),
};
export const launchApi = {
  overview: (name: string) => call<LaunchOverview>('GET', `${site(name)}/launch`),
  start: (address: string, preview_url: string) =>
    call<{ site: string; base_url: string; preview_url: string; new: boolean; preview: { ok: boolean | null; error?: string | null } }>(
      'POST', '/launch/start', { address, preview_url }),
  preview: (name: string, preview_url: string) => call<LaunchOverview>('POST', `${site(name)}/launch/preview`, { preview_url }),
  live: (name: string, date?: string) => call<LaunchOverview>('POST', `${site(name)}/launch/live`, { date: date || null }),
  stop: (name: string) => call<LaunchOverview>('POST', `${site(name)}/launch/stop`),
};

// ------------------------------------------------------------------ Search Console analyses

export interface TrafficAlert { kind: string; severity: 'high' | 'medium'; message: string; since?: string; pages?: { page: string }[] }
export interface DropCause { key: string; title: string; fits: boolean; evidence: string; action: string }
export interface TrafficWindow { start: string; end: string; clicks: number; impressions: number; ctr: number | null; position: number | null }
export interface DropDiagnosis {
  found: boolean; note?: string; break?: string; before?: TrafficWindow; after?: TrafficWindow;
  clicks_change?: number | null; impressions_change?: number | null; causes?: DropCause[]; likely?: string[];
  outside_events?: SearchEvent[];
  pages?: { page: string; clicks_before: number; clicks_after: number; position_before: number | null; position_after: number | null }[];
  queries?: { query: string; clicks_before: number; clicks_after: number; position_before: number | null; position_after: number | null }[];
}
export interface DecayPage {
  page: string; clicks_peak: number; clicks_now: number; lost: number; drop: number; severity: string;
  position_peak: number | null; position_now: number | null; action: string; why: string; top_lost_queries: { query: string; lost: number }[];
}
export interface BrandPeriod { total_clicks: number; brand: { clicks: number; impressions: number }; non_brand: { clicks: number; impressions: number };
  not_reported_clicks: number; brand_share: number | null; not_reported_share: number | null }
export interface SearchEvent { date: string; end: string | null; kind: string; label: string; url?: string }
export interface TrafficReport {
  events?: SearchEvent[];
  alerts: { end: string | null; alerts: TrafficAlert[]; all_clear: boolean; note: string | null };
  drop: DropDiagnosis;
  decay: { pages: DecayPage[]; note?: string; history_days?: number; not_shown?: string[]; not_shown_note?: string };
  ctr: { pages: { page: string; missed_clicks: number; searches: string[]; action: string }[]; note?: string };
  brand: { note?: string; days?: number; terms?: string[]; terms_automatic?: boolean; current?: BrandPeriod; previous?: BrandPeriod;
           growth?: { total: number; brand: number; non_brand: number }; verdict?: string | null; suggested_terms?: string[] };
  query_types: { months: { month: string; impressions: number; share: Record<string, number> }[]; types: { key: string; label: string; examples: string[] }[]; note?: string };
}
export interface PageChange { field: string; level: 'red' | 'yellow'; before: unknown; after: unknown; why: string; expected: number | null }
export interface CrawlChanges {
  note?: string | null; before?: { id: number; finished_at: string }; after?: { id: number; finished_at: string };
  counts?: { red: number; yellow: number; expected: number }; pages: { url: string; level: 'red' | 'yellow' | 'expected'; changes: PageChange[] }[];
}
export const changesApi = { get: (name: string) => call<CrawlChanges>('GET', `${site(name)}/changes`) };

export interface ProspectItem { code: string; title: string; why: string; check: string; page: string; impact: string; effort: string; level: string }
export interface Agency { name: string; sender: string; email: string; website: string; phone: string; address: string; services: string[] }
export interface ProspectSnap {
  id: number; domain: string; name: string; city: string; home: string; status?: string; notes?: string | null;
  checked_at: string; checked_on?: string; pages_checked: number; report_path: string; pdf_path: string | null;
  sections: { key: string; label: string; status: 'ok' | 'warning' | 'critical' | 'unverified'; note: string }[];
  top: ProspectItem[]; more: ProspectItem[]; not_checked: string[];
  emails: { first: { subject: string; body: string; words: number }; follow_up: { subject: string; body: string };
            phone: string; legal: string; checks: string[]; note: string };
}
export interface ProspectRow { id: number; domain: string; name: string; status: string; notes: string | null; created_at: string; top: string[] }
export const prospectApi = {
  list: () => call<{ prospects: ProspectRow[]; agency: Agency; statuses: string[] }>('GET', '/prospects'),
  check: (url: string, name: string, city: string, speed: boolean) => call<ProspectSnap>('POST', '/prospects', { url, name, city, speed }),
  start: (url: string, name: string, city: string, speed: boolean) =>
    call<Started>('POST', '/prospects', { url, name, city, speed, background: true }),
  get: (id: number) => call<ProspectSnap>('GET', `/prospects/${id}`),
  status: (id: number, status: string, notes?: string) => call<ProspectSnap>('POST', `/prospects/${id}/status`, { status, notes }),
  agency: (a: Partial<Agency>) => call<Agency>('POST', '/agency', a),
};

export const trafficApi = {
  report: (name: string) => call<TrafficReport>('GET', `${site(name)}/traffic`),
  setBrand: (name: string, terms: string[]) => call<TrafficReport['brand']>('POST', `${site(name)}/brand-terms`, { terms }),
};
