"""SQLite storage. Schema changes are append-only migrations tracked by PRAGMA user_version."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from .config import db_path

NOW = "(strftime('%Y-%m-%dT%H:%M:%SZ','now'))"

MIGRATIONS: list[str] = [
    # v1: the core data model from the master plan.
    f"""
CREATE TABLE sites (
  id            INTEGER PRIMARY KEY,
  name          TEXT NOT NULL UNIQUE,
  base_url      TEXT NOT NULL,
  kind          TEXT NOT NULL CHECK (kind IN ('wordpress', 'custom')),
  gsc_property  TEXT,
  created_at    TEXT NOT NULL DEFAULT {NOW}
);

-- Secrets never live in this table: keyring_ref points into the OS keychain.
CREATE TABLE connections (
  id           INTEGER PRIMARY KEY,
  provider     TEXT NOT NULL,
  account      TEXT NOT NULL DEFAULT 'default',
  keyring_ref  TEXT NOT NULL,
  scopes       TEXT,
  created_at   TEXT NOT NULL DEFAULT {NOW},
  UNIQUE (provider, account)
);

CREATE TABLE pages (
  id          INTEGER PRIMARY KEY,
  site_id     INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  url         TEXT NOT NULL,
  first_seen  TEXT NOT NULL,
  last_seen   TEXT NOT NULL,
  in_sitemap  INTEGER NOT NULL DEFAULT 0,
  UNIQUE (site_id, url)
);

CREATE TABLE crawl_runs (
  id             INTEGER PRIMARY KEY,
  site_id        INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  started_at     TEXT NOT NULL,
  finished_at    TEXT,
  status         TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed')),
  start_url      TEXT NOT NULL,
  pages_crawled  INTEGER NOT NULL DEFAULT 0,
  max_pages      INTEGER NOT NULL,
  truncated      INTEGER NOT NULL DEFAULT 0,
  robots_status  TEXT,
  robots_txt     TEXT,
  sitemaps       TEXT  -- JSON list of sitemap URLs that loaded
);

CREATE TABLE crawl_snapshots (
  id                  INTEGER PRIMARY KEY,
  crawl_id            INTEGER NOT NULL REFERENCES crawl_runs(id) ON DELETE CASCADE,
  page_id             INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  status_code         INTEGER,
  final_url           TEXT,
  redirect_chain      TEXT,  -- JSON [[url, status], ...]
  content_type        TEXT,
  response_ms         INTEGER,
  title               TEXT,
  meta_description    TEXT,
  h1                  TEXT,
  h1_count            INTEGER,
  canonical           TEXT,
  meta_robots         TEXT,
  x_robots_tag        TEXT,
  word_count          INTEGER,
  internal_links_out  INTEGER,
  external_links_out  INTEGER,
  depth               INTEGER,  -- clicks from the homepage; NULL = not reachable by links
  content_hash        TEXT,
  error               TEXT,
  fetched_at          TEXT NOT NULL,
  UNIQUE (crawl_id, page_id)
);

CREATE TABLE links (
  id            INTEGER PRIMARY KEY,
  crawl_id      INTEGER NOT NULL REFERENCES crawl_runs(id) ON DELETE CASCADE,
  from_page_id  INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
  to_url        TEXT NOT NULL,
  anchor        TEXT,
  nofollow      INTEGER NOT NULL DEFAULT 0,
  internal      INTEGER NOT NULL
);
CREATE INDEX links_to ON links (crawl_id, to_url);

-- query = '' holds the page-level total (includes anonymized queries GSC hides per query).
CREATE TABLE gsc_metrics (
  site_id      INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date         TEXT NOT NULL,
  page         TEXT NOT NULL,
  query        TEXT NOT NULL,
  clicks       INTEGER NOT NULL,
  impressions  INTEGER NOT NULL,
  ctr          REAL NOT NULL,
  position     REAL NOT NULL,
  PRIMARY KEY (site_id, date, page, query)
) WITHOUT ROWID;

CREATE TABLE issues (
  id          INTEGER PRIMARY KEY,
  site_id     INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  page_id     INTEGER REFERENCES pages(id) ON DELETE CASCADE,
  crawl_id    INTEGER REFERENCES crawl_runs(id) ON DELETE SET NULL,
  discipline  TEXT NOT NULL,
  code        TEXT NOT NULL,
  severity    TEXT NOT NULL CHECK (severity IN ('low', 'medium', 'high')),
  detail      TEXT,
  first_seen  TEXT NOT NULL DEFAULT {NOW},
  last_seen   TEXT NOT NULL DEFAULT {NOW},
  resolved_at TEXT
);

CREATE TABLE proposals (
  id               INTEGER PRIMARY KEY,
  site_id          INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  page_id          INTEGER REFERENCES pages(id) ON DELETE SET NULL,
  issue_id         INTEGER REFERENCES issues(id) ON DELETE SET NULL,
  kind             TEXT NOT NULL,
  risk             TEXT NOT NULL CHECK (risk IN ('low', 'medium', 'high')),
  status           TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
                     ('draft', 'pending', 'approved', 'rejected', 'published', 'measured', 'rolled_back')),
  evidence         TEXT,
  before_value     TEXT,
  after_value      TEXT,
  screenshot_path  TEXT,
  ai_model         TEXT,
  rollback_ref     TEXT,
  created_at       TEXT NOT NULL DEFAULT {NOW},
  updated_at       TEXT NOT NULL DEFAULT {NOW}
);

CREATE TABLE approvals (
  id                  INTEGER PRIMARY KEY,
  proposal_id         INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
  decision            TEXT NOT NULL CHECK (decision IN ('approved', 'edited', 'rejected')),
  reason              TEXT,
  typed_confirmation  TEXT,
  decided_by          TEXT NOT NULL,
  decided_at          TEXT NOT NULL DEFAULT {NOW}
);

-- Safety net under the approval queue: the database itself refuses to mark a
-- proposal approved/published unless a human approval row exists.
CREATE TRIGGER proposals_require_approval
BEFORE UPDATE OF status ON proposals
WHEN NEW.status IN ('approved', 'published')
 AND NOT EXISTS (SELECT 1 FROM approvals
                 WHERE proposal_id = NEW.id AND decision IN ('approved', 'edited'))
BEGIN
  SELECT RAISE(ABORT, 'proposal has no human approval');
END;

CREATE TABLE publish_events (
  id            INTEGER PRIMARY KEY,
  proposal_id   INTEGER NOT NULL REFERENCES proposals(id) ON DELETE CASCADE,
  action        TEXT NOT NULL CHECK (action IN ('publish', 'rollback')),
  adapter       TEXT NOT NULL,
  external_ref  TEXT,
  ok            INTEGER NOT NULL,
  detail        TEXT,
  at            TEXT NOT NULL DEFAULT {NOW}
);

CREATE TABLE content_briefs (
  id          INTEGER PRIMARY KEY,
  site_id     INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  topic       TEXT NOT NULL,
  intent      TEXT,
  brief       TEXT,
  status      TEXT NOT NULL DEFAULT 'draft',
  created_at  TEXT NOT NULL DEFAULT {NOW}
);

CREATE TABLE drafts (
  id          INTEGER PRIMARY KEY,
  brief_id    INTEGER NOT NULL REFERENCES content_briefs(id) ON DELETE CASCADE,
  version     INTEGER NOT NULL,
  body        TEXT NOT NULL,
  ai_model    TEXT,
  quality     TEXT,
  created_at  TEXT NOT NULL DEFAULT {NOW},
  UNIQUE (brief_id, version)
);

CREATE TABLE backlink_prospects (
  id          INTEGER PRIMARY KEY,
  site_id     INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  domain      TEXT NOT NULL,
  url         TEXT,
  tactic      TEXT NOT NULL,
  relevance   REAL,
  spam_risk   REAL,
  status      TEXT NOT NULL DEFAULT 'new',
  notes       TEXT,
  created_at  TEXT NOT NULL DEFAULT {NOW}
);

CREATE TABLE outreach (
  id            INTEGER PRIMARY KEY,
  prospect_id   INTEGER NOT NULL REFERENCES backlink_prospects(id) ON DELETE CASCADE,
  draft_email   TEXT,
  status        TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
                  ('draft', 'approved', 'sent', 'replied', 'live', 'lost')),
  sent_at       TEXT,
  link_url      TEXT,
  last_checked  TEXT
);

CREATE TABLE budgets (
  id            INTEGER PRIMARY KEY,
  provider      TEXT NOT NULL,
  period        TEXT NOT NULL CHECK (period IN ('daily', 'monthly')),
  cap_usd       REAL NOT NULL DEFAULT 0,
  spent_usd     REAL NOT NULL DEFAULT 0,
  period_start  TEXT NOT NULL,
  UNIQUE (provider, period)
);

CREATE TABLE audit_log (
  id       INTEGER PRIMARY KEY,
  at       TEXT NOT NULL DEFAULT {NOW},
  actor    TEXT NOT NULL,
  action   TEXT NOT NULL,
  site_id  INTEGER REFERENCES sites(id) ON DELETE SET NULL,
  detail   TEXT
);
""",
    # v2: Phase 1 audit. Extra page facts (JSON), site-level facts, issue identity.
    """
ALTER TABLE crawl_snapshots ADD COLUMN facts TEXT;   -- JSON: lang, viewport, og, jsonld, images, ...
ALTER TABLE crawl_runs ADD COLUMN site_facts TEXT;   -- JSON: AI-bot robots rules, llms.txt
-- subject separates several issues of one code on one page (e.g. each broken link target).
ALTER TABLE issues ADD COLUMN subject TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX issues_open_identity
  ON issues (site_id, IFNULL(page_id, 0), code, subject) WHERE resolved_at IS NULL;
CREATE INDEX issues_by_site ON issues (site_id, resolved_at, severity);
""",
    # v3: Phase 2 approval queue. Non-secret publishing config per site; proposal URL/reason.
    """
ALTER TABLE sites ADD COLUMN config TEXT;            -- JSON, e.g. {"adapter": "git", "repo_path": ...}
ALTER TABLE proposals ADD COLUMN url TEXT;
ALTER TABLE proposals ADD COLUMN reason TEXT;
ALTER TABLE proposals ADD COLUMN created_by TEXT;
-- One open (pending or approved) proposal per page and change kind.
CREATE UNIQUE INDEX proposals_one_open
  ON proposals (site_id, url, kind) WHERE status IN ('draft', 'pending', 'approved');
CREATE INDEX proposals_by_status ON proposals (site_id, status);
""",
    # v4: Phase 3 blog engine.
    """
ALTER TABLE content_briefs ADD COLUMN source TEXT;      -- gsc_striking | gsc_question | competitor_gap | service | manual
ALTER TABLE content_briefs ADD COLUMN evidence TEXT;    -- JSON
ALTER TABLE content_briefs ADD COLUMN action TEXT NOT NULL DEFAULT 'new';  -- new | refresh
ALTER TABLE content_briefs ADD COLUMN target_url TEXT;  -- page to refresh (action=refresh)
ALTER TABLE content_briefs ADD COLUMN updated_at TEXT;
CREATE UNIQUE INDEX content_briefs_topic ON content_briefs (site_id, lower(topic)) WHERE status != 'rejected';
ALTER TABLE drafts ADD COLUMN title TEXT;
ALTER TABLE drafts ADD COLUMN description TEXT;
ALTER TABLE drafts ADD COLUMN slug TEXT;
ALTER TABLE drafts ADD COLUMN meta TEXT;                -- JSON: faq, sources, tags
ALTER TABLE drafts ADD COLUMN created_by TEXT;
""",
    # v5: scheduling + results tracking.
    """
ALTER TABLE proposals ADD COLUMN scheduled_at TEXT;   -- publish on/after this UTC time (approved only)
ALTER TABLE proposals ADD COLUMN published_at TEXT;
ALTER TABLE proposals ADD COLUMN results TEXT;        -- JSON: {"14": {...}, "30": {...}, "90": {...}}
CREATE INDEX proposals_due ON proposals (status, scheduled_at);
""",
    # v6: Phase 4 off-page: backlinks, outreach details, citations, AI-answer citations.
    """
CREATE TABLE backlinks (
  id            INTEGER PRIMARY KEY,
  site_id       INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  source_url    TEXT NOT NULL,          -- '' when the export only lists our target pages
  target_url    TEXT NOT NULL,
  anchor        TEXT,
  link_count    INTEGER NOT NULL DEFAULT 1,
  origin        TEXT NOT NULL,          -- gsc | bing | ahrefs | csv | outreach | manual
  first_seen    TEXT NOT NULL,
  last_seen     TEXT NOT NULL,
  live          INTEGER,                -- link present on the source page at last check (NULL = never checked)
  rel           TEXT,
  last_checked  TEXT,
  UNIQUE (site_id, source_url, target_url)
);
CREATE INDEX backlinks_target ON backlinks (site_id, target_url);

ALTER TABLE backlink_prospects ADD COLUMN contact TEXT;
ALTER TABLE backlink_prospects ADD COLUMN page_title TEXT;
ALTER TABLE backlink_prospects ADD COLUMN signals TEXT;      -- JSON: why relevance/spam scores are what they are
ALTER TABLE backlink_prospects ADD COLUMN updated_at TEXT;
CREATE UNIQUE INDEX prospects_identity ON backlink_prospects (site_id, IFNULL(url, domain), tactic);
ALTER TABLE outreach ADD COLUMN subject TEXT;
ALTER TABLE outreach ADD COLUMN created_by TEXT;
ALTER TABLE outreach ADD COLUMN updated_at TEXT;

CREATE TABLE citations (
  id          INTEGER PRIMARY KEY,
  site_id     INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  directory   TEXT NOT NULL,
  url         TEXT,
  status      TEXT NOT NULL DEFAULT 'todo'
              CHECK (status IN ('todo', 'submitted', 'live', 'rejected', 'not_relevant')),
  nap_ok      INTEGER,
  nap_detail  TEXT,
  notes       TEXT,
  updated_at  TEXT,
  UNIQUE (site_id, directory)
);

-- Citations of our pages in AI answers (Bing AI Performance export, manual prompt checks).
CREATE TABLE ai_citations (
  site_id    INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date       TEXT NOT NULL,
  engine     TEXT NOT NULL,     -- bing_copilot | chatgpt | perplexity | gemini | claude | ...
  page       TEXT NOT NULL DEFAULT '',
  query      TEXT NOT NULL DEFAULT '',
  citations  INTEGER NOT NULL DEFAULT 0,
  source     TEXT NOT NULL,     -- bing_csv | manual
  note       TEXT,
  PRIMARY KEY (site_id, date, engine, page, query)
) WITHOUT ROWID;
""",
    # v7: dashboard trends + speed tests.
    """
ALTER TABLE crawl_runs ADD COLUMN audit_summary TEXT;  -- JSON: health score, counts by issue code/severity
CREATE TABLE speed_tests (
  id            INTEGER PRIMARY KEY,
  site_id       INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  url           TEXT NOT NULL,
  device        TEXT NOT NULL CHECK (device IN ('mobile', 'desktop')),
  source        TEXT NOT NULL,          -- lighthouse (lab, this PC) | psi (Google PageSpeed API)
  tested_at     TEXT NOT NULL,
  performance   INTEGER,                -- 0-100 category scores
  accessibility INTEGER,
  best_practices INTEGER,
  seo           INTEGER,
  lcp_ms        REAL,                   -- lab metrics
  cls           REAL,
  tbt_ms        REAL,
  fcp_ms        REAL,
  si_ms         REAL,
  ttfb_ms       REAL,
  page_bytes    INTEGER,
  field         TEXT,                   -- JSON: real-user (CrUX) p75 LCP/INP/CLS when Google has them
  opportunities TEXT,                   -- JSON: [{id, title, savings_ms, savings_bytes}]
  error         TEXT
);
CREATE INDEX speed_tests_latest ON speed_tests (site_id, url, device, id);
""",
    # v8: Search Console by country/device, and the rank tracker's keyword list.
    """
CREATE TABLE gsc_dims (
  site_id      INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date         TEXT NOT NULL,
  dimension    TEXT NOT NULL CHECK (dimension IN ('country', 'device')),
  value        TEXT NOT NULL,          -- ISO 3166 alpha-3 country (lower case) or DESKTOP/MOBILE/TABLET
  clicks       INTEGER NOT NULL,
  impressions  INTEGER NOT NULL,
  position     REAL NOT NULL,
  PRIMARY KEY (site_id, date, dimension, value)
) WITHOUT ROWID;
CREATE TABLE tracked_keywords (
  id          INTEGER PRIMARY KEY,
  site_id     INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  query       TEXT NOT NULL,
  target_url  TEXT,                    -- the page that should rank (optional)
  added_at    TEXT NOT NULL,
  UNIQUE (site_id, query)
);
""",
    # v9: cache for search-box suggestions (keyword ideas), so repeat lookups send no requests.
    """
CREATE TABLE suggest_cache (
  engine       TEXT NOT NULL,          -- google
  locale       TEXT NOT NULL,          -- e.g. en-us
  query        TEXT NOT NULL,
  suggestions  TEXT NOT NULL,          -- JSON list
  fetched_at   TEXT NOT NULL,
  PRIMARY KEY (engine, locale, query)
) WITHOUT ROWID;
""",
    # v10: backlink authority, link attributes from Ahrefs exports, and history for trends.
    """
ALTER TABLE backlinks ADD COLUMN source_title TEXT;
ALTER TABLE backlinks ADD COLUMN source_rating REAL;     -- Ahrefs Domain Rating (0-100) from the export
ALTER TABLE backlinks ADD COLUMN link_attrs TEXT;        -- e.g. "nofollow", "sponsored,nofollow", "" = followed
ALTER TABLE backlinks ADD COLUMN found_at TEXT;          -- when the source first saw the link (from the export)
CREATE TABLE domain_authority (
  domain      TEXT NOT NULL,
  source      TEXT NOT NULL,          -- openpagerank
  score       REAL,                   -- Open PageRank 0-10
  global_rank INTEGER,
  fetched_at  TEXT NOT NULL,
  PRIMARY KEY (domain, source)
) WITHOUT ROWID;
CREATE TABLE backlink_history (
  site_id           INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date              TEXT NOT NULL,
  links             INTEGER NOT NULL,
  referring_domains INTEGER NOT NULL,
  followed_domains  INTEGER NOT NULL,
  PRIMARY KEY (site_id, date)
) WITHOUT ROWID;
""",
    # v11: AI visibility: prompts to watch, and each engine's answer to them.
    """
CREATE TABLE ai_prompts (
  id        INTEGER PRIMARY KEY,
  site_id   INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  prompt    TEXT NOT NULL,
  added_at  TEXT NOT NULL,
  active    INTEGER NOT NULL DEFAULT 1,
  UNIQUE (site_id, prompt)
);
CREATE TABLE ai_answers (
  id           INTEGER PRIMARY KEY,
  site_id      INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  prompt_id    INTEGER NOT NULL REFERENCES ai_prompts(id) ON DELETE CASCADE,
  engine       TEXT NOT NULL,
  checked_at   TEXT NOT NULL,
  cited        INTEGER NOT NULL,       -- one of our URLs is among the answer's sources
  mentioned    INTEGER NOT NULL,       -- our brand or domain is named in the answer text
  position     INTEGER,                -- where our first source appears in the source list (1 = first)
  cited_urls   TEXT NOT NULL,          -- JSON: our URLs that were cited
  competitors  TEXT NOT NULL,          -- JSON: other domains cited
  excerpt      TEXT,                   -- start of the answer, for reference
  recorded_by  TEXT NOT NULL           -- mcp (Claude ran it) | manual
);
CREATE INDEX ai_answers_prompt ON ai_answers (site_id, prompt_id, engine, checked_at);
""",
    # v12: paid keyword data (DataForSEO), cached so the same keyword is never paid for twice in 30 days.
    """
CREATE TABLE keyword_metrics (
  keyword      TEXT NOT NULL,
  locale       TEXT NOT NULL,          -- e.g. en-us
  volume       INTEGER,                -- Google Ads average monthly searches
  cpc          REAL,
  competition  TEXT,
  difficulty   INTEGER,                -- 0-100 (DataForSEO Labs)
  fetched_at   TEXT NOT NULL,
  PRIMARY KEY (keyword, locale)
) WITHOUT ROWID;
""",
    # v13: Night Watch: a record of every unattended run (for catch-up and the health panel).
    """
CREATE TABLE job_runs (
  id           INTEGER PRIMARY KEY,
  kind         TEXT NOT NULL,           -- nightly
  trigger      TEXT NOT NULL,           -- schedule | catch_up | manual
  started_at   TEXT NOT NULL,
  finished_at  TEXT,
  status       TEXT NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'failed')),
  summary      TEXT                     -- JSON
);
""",
    # v14: search-engine and AI crawler visits from server access logs (aggregated, no IPs kept).
    """
CREATE TABLE bot_hits (
  site_id  INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date     TEXT NOT NULL,
  bot      TEXT NOT NULL,
  path     TEXT NOT NULL,
  status   INTEGER NOT NULL,
  hits     INTEGER NOT NULL,
  PRIMARY KEY (site_id, date, bot, path, status)
) WITHOUT ROWID;
""",
    # v15: Prospect Snapshot: sites of possible clients the agency checked, and where each lead stands.
    """
CREATE TABLE prospects (
  id           INTEGER PRIMARY KEY,
  url          TEXT NOT NULL,
  domain       TEXT NOT NULL,
  name         TEXT,
  city         TEXT,
  status       TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'emailed', 'replied', 'call', 'won', 'lost')),
  notes        TEXT,
  snapshot     TEXT NOT NULL,          -- JSON: sections, fixes, emails
  report_path  TEXT,
  pdf_path     TEXT,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);
""",
    # v16: paid add-ons: queued DataForSEO tasks, tracked Google ranks (with AI Overview citations), Maps grid ranks.
    """
CREATE TABLE paid_tasks (
  id            TEXT PRIMARY KEY,          -- the provider's task id
  provider      TEXT NOT NULL,
  kind          TEXT NOT NULL,             -- rank | maps
  site_id       INTEGER REFERENCES sites(id) ON DELETE CASCADE,
  keyword       TEXT NOT NULL,
  device        TEXT,
  point         TEXT,                      -- maps grid point "row,col"
  coordinate    TEXT,
  posted_at     TEXT NOT NULL,
  collected_at  TEXT,
  status        TEXT
);
CREATE TABLE serp_ranks (
  site_id       INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date          TEXT NOT NULL,
  keyword       TEXT NOT NULL,
  device        TEXT NOT NULL,
  position      INTEGER,                   -- NULL = not in the results fetched
  url           TEXT,
  ai_overview   INTEGER NOT NULL DEFAULT 0,
  ai_cited      INTEGER NOT NULL DEFAULT 0,  -- our domain among the AI Overview's references
  ai_sources    TEXT,                       -- JSON: domains the AI Overview cited
  top           TEXT,                       -- JSON: [[position, domain], ...] first results
  PRIMARY KEY (site_id, date, keyword, device)
) WITHOUT ROWID;
CREATE TABLE maps_ranks (
  site_id       INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date          TEXT NOT NULL,
  keyword       TEXT NOT NULL,
  point         TEXT NOT NULL,
  coordinate    TEXT NOT NULL,
  position      INTEGER,                   -- NULL = not in the top results
  top           TEXT,                      -- JSON: [[position, title, rating, reviews], ...]
  PRIMARY KEY (site_id, date, keyword, point)
) WITHOUT ROWID;
""",
    # v17: what a speed test found beyond the scores: failed accessibility audits (contrast, tap targets, ...),
    # the LCP element, unused JavaScript and third-party cost.
    """
ALTER TABLE speed_tests ADD COLUMN audits TEXT;  -- JSON: {accessibility: [{id, title, count, examples}], lcp_element, ...}
""",
    # v18: Index watch (is each page in Google? Search Console URL Inspection) and Hack watch (what Googlebot and
    # visitors from Google get, compared with a normal visit).
    """
CREATE TABLE index_status (
  site_id          INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  url              TEXT NOT NULL,
  checked_at       TEXT NOT NULL,
  verdict          TEXT,                    -- PASS | PARTIAL | FAIL | NEUTRAL
  coverage         TEXT,                    -- Google's words, e.g. 'Crawled - currently not indexed'
  indexing         TEXT,
  fetch            TEXT,
  robots           TEXT,
  last_crawl       TEXT,
  google_canonical TEXT,
  user_canonical   TEXT,
  was_indexed      INTEGER NOT NULL DEFAULT 0, -- Google had it indexed at some check
  PRIMARY KEY (site_id, url)
) WITHOUT ROWID;
CREATE TABLE hack_checks (
  site_id          INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  url              TEXT NOT NULL,
  checked_at       TEXT NOT NULL,
  result           TEXT NOT NULL,           -- JSON: {problems: [{kind, ...}], views: {...}}
  PRIMARY KEY (site_id, url)
) WITHOUT ROWID;
""",
    # v19: the Google Business Profile as Google's Places API shows it (weekly; only with the owner's Places key).
    """
CREATE TABLE gbp_snapshots (
  site_id       INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
  date          TEXT NOT NULL,
  place_id      TEXT,                     -- NULL: no listing found for this website
  name          TEXT,
  rating        REAL,
  reviews       INTEGER,
  status        TEXT,                     -- OPERATIONAL | CLOSED_TEMPORARILY | ...
  has_hours     INTEGER,
  photos        INTEGER,
  maps_url      TEXT,
  query         TEXT,                     -- the local search used for the comparison
  rank          INTEGER,                  -- our place in that search (NULL: not in the first 20)
  competitors   TEXT,                     -- JSON: [{name, rating, reviews, website}] the first results
  PRIMARY KEY (site_id, date)
) WITHOUT ROWID;
""",
]


def migrate(conn: sqlite3.Connection) -> int:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {number};\nCOMMIT;")
        except sqlite3.OperationalError:
            if conn.in_transaction:
                conn.rollback()
            # Two processes opening the database at once (the app and the CLI, or the dashboard's threads)
            # can both see the old version; the second one fails here. If the other one finished this
            # migration, carry on; anything else is a real error.
            if conn.execute("PRAGMA user_version").fetchone()[0] >= number:
                continue
            raise
    return conn.execute("PRAGMA user_version").fetchone()[0]


_migrate_lock = threading.Lock()


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or db_path()), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # On a brand-new database, switching to WAL fails at once (no busy wait) while another
    # connection is still creating the tables: the dashboard's first requests arrive together.
    for attempt in range(80):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            break
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or attempt == 79:
                conn.close()
                raise
            time.sleep(0.25)
    with _migrate_lock:  # threads of one process take turns; other processes are handled inside migrate()
        migrate(conn)
    return conn
