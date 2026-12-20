import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { api, changesApi, lostApi, screens, type AuditTrend, type CrawlChanges, type IssueGroup, type LostUrlsResult, type SiteIssues, type WhatsNewRow } from '../api';
import { Badge, Delta, MiniBars, Ring, TimeChart } from '../charts';
import { errText, grade, path, when } from '../util';
import { designReviewNote, useClaudeInfo } from '../claudeCost';
import { JobProgress, useJob, useJobs } from '../jobs';
import { Tile } from './Overview';

const AREA: Record<string, string> = {
  technical: 'Technical', performance: 'Performance', on_page: 'On-page', schema: 'Structured data',
  internal_linking: 'Internal links', security: 'Security', aeo: 'AEO (answers)', geo: 'GEO (AI search)', eeat: 'E-E-A-T (trust)',
  conversion: 'Conversion', accessibility: 'Accessibility', local: 'Local (business details)',
};
const areaName = (a: string) => AREA[a] ?? a.replace('_', ' ');

const SEV_NAME = { high: 'Error', medium: 'Warning', low: 'Notice' } as const;

export default function Audit({ site, notify, onError, inspect }: { site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void; inspect: (url: string) => void }) {
  const [rows, setRows] = useState<WhatsNewRow[] | null>(null);
  const claudeInfo = useClaudeInfo();
  const [trends, setTrends] = useState<AuditTrend[]>([]);
  const [issues, setIssues] = useState<SiteIssues | null>(null);
  const [sev, setSev] = useState<'all' | 'high' | 'medium' | 'low'>('all');
  const [area, setArea] = useState('all');
  const [showFixed, setShowFixed] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [crawling, setCrawling] = useState(false);
  const [changes, setChanges] = useState<CrawlChanges | null>(null);

  const load = useCallback(async () => {
    try {
      const [a, i, c] = await Promise.all([screens.audit(site), api.issues(site), changesApi.get(site)]);
      setChanges(c);
      setRows(a.whats_new);
      setTrends(a.trends);
      setIssues(i);
    } catch (e) { onError(errText(e)); }
  }, [site, onError]);
  useEffect(() => { setRows(null); void load(); }, [load]);
  const jobs = useJobs();
  const crawlJob = useJob('crawl', site, () => void load());  // keeps running while other screens are open

  const groups = useMemo(() => new Map((issues?.groups ?? []).map((g) => [g.code, g])), [issues]);
  const areas = useMemo(() => [...new Set((rows ?? []).map((r) => r.discipline))].sort(), [rows]);

  const crawl = async () => {
    setCrawling(true);
    try {
      await api.startCrawl(site);
      await jobs.refresh();
      notify('Crawling in the background. You can open other screens; the Activity panel shows how far it is.');
    } catch (e) { onError(errText(e)); } finally { setCrawling(false); }
  };
  const crawlRunning = crawling || !!crawlJob?.running;

  if (!rows) return <p className="muted">Loading…</p>;
  const now = trends.at(-1);
  const prev = trends.at(-2);
  const shown = rows.filter((r) => (sev === 'all' || r.severity === sev) && (area === 'all' || r.discipline === area)
    && (showFixed || r.count > 0));
  const fixedCount = rows.filter((r) => r.count === 0).length;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Site audit</h1>
          <p className="muted small">
            {issues?.crawl ? <>Last crawl {when(issues.crawl.finished_at)} · {issues.crawl.pages_fetched} pages
              {issues.crawl.truncated && ' (stopped at the page limit)'} · robots.txt {issues.crawl.robots_status}</> : 'Not crawled yet'}
          </p>
        </div>
        <div className="crawl-action">
          <button className="btn primary" disabled={crawlRunning} onClick={() => void crawl()}>{crawlRunning ? 'Crawling…' : 'Crawl now'}</button>
          {crawlJob?.running ? <JobProgress job={crawlJob} />
            : <span className="muted small">{designReviewNote(claudeInfo, 'After the crawl')}</span>}
        </div>
      </div>

      {now && (
        <div className="grid">
          <section className="panel health-panel">
            <h2>Health score</h2>
            <div className="health-body">
              <Ring value={now.health} status={grade.health(now.health)} label="Health score" />
              <div>
                <Badge status={grade.health(now.health)} />
                {prev && <div className="small"><Delta value={now.health - prev.health} suffix=" since last crawl" /></div>}
                <p className="muted small">{now.pages - now.pages_with_errors} of {now.pages} pages have no errors.</p>
              </div>
            </div>
          </section>
          <section className="panel">
            <h2>Issues found</h2>
            <div className="tiles">
              {(['high', 'medium', 'low'] as const).map((s) => (
                <Tile key={s} label={`${SEV_NAME[s]}s`} value={String(now.by_severity[s] ?? 0)}
                      delta={prev ? <Delta value={(now.by_severity[s] ?? 0) - (prev.by_severity[s] ?? 0)} upIsGood={false} /> : undefined} />
              ))}
            </div>
            {!prev && <p className="muted small">Changes appear after the next crawl.</p>}
          </section>
          {trends.length > 1 && (
            <section className="panel wide">
              <h2>Health over the last {trends.length} crawls</h2>
              <TimeChart points={trends.map((t) => ({ x: t.at, y: t.health }))} label="Health score per crawl" height={110} />
            </section>
          )}
        </div>
      )}

      {changes && changes.pages.length > 0 && <Changes c={changes} inspect={inspect} />}

      <LostUrls site={site} notify={notify} onError={onError} />

      <section className="panel table-panel">
        <div className="table-head">
          <h2>What's new</h2>
          <div className="filters" role="group" aria-label="Filter issues">
            {(['all', 'high', 'medium', 'low'] as const).map((f) => (
              <button key={f} className={sev === f ? 'chip on' : 'chip'} onClick={() => setSev(f)}>
                {f === 'all' ? 'All' : `${SEV_NAME[f]}s`}
              </button>
            ))}
            <select value={area} onChange={(e) => setArea(e.target.value)} aria-label="Area">
              <option value="all">All areas</option>
              {areas.map((a) => <option key={a} value={a}>{areaName(a)}</option>)}
            </select>
            {fixedCount > 0 && (
              <label className="check"><input type="checkbox" checked={showFixed} onChange={(e) => setShowFixed(e.target.checked)} /> Show fixed ({fixedCount})</label>
            )}
          </div>
        </div>
        {shown.length === 0 ? <p className="muted pad">{rows.length === 0 ? 'Crawl the site to find issues.' : 'Nothing matches these filters.'}</p> : (
          <div className="scroll-x">
            <table className="data">
              <thead><tr><th>Issue</th><th>Type</th><th className="num">Pages</th><th className="num">Change</th><th>Trend</th></tr></thead>
              <tbody>
                {shown.map((r) => (
                  <Fragment key={r.code}>
                    <tr className={open === r.code ? 'row open' : 'row'} onClick={() => setOpen(open === r.code ? null : r.code)}>
                      <td>
                        <button className="linklike" aria-expanded={open === r.code}>{r.title}</button>
                        <div className="muted small">{areaName(r.discipline)}</div>
                      </td>
                      <td><span className={`pill ${r.severity}`}>{SEV_NAME[r.severity]}</span></td>
                      <td className="num">{r.count.toLocaleString()}</td>
                      <td className="num">{r.change === null ? <span className="muted">new scan</span> : <Delta value={r.change} upIsGood={false} />}</td>
                      <td><MiniBars values={r.trend} label={`${r.title} per crawl`} /></td>
                    </tr>
                    {open === r.code && <tr className="detail"><td colSpan={5}><IssueDetail row={r} group={groups.get(r.code)} inspect={inspect} /></td></tr>}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

function IssueDetail({ row, group, inspect }: { row: WhatsNewRow; group?: IssueGroup; inspect: (url: string) => void }) {
  return (
    <div className="issue-detail">
      {row.fix && <p><strong>How to fix:</strong> {row.fix}</p>}
      {group && group.examples.length > 0 ? (
        <>
          <div className="label">Affected pages{group.count > group.examples.length ? ` (first ${group.examples.length} of ${group.count})` : ''}</div>
          <ul className="urls">
            {group.examples.map((ex, i) => (
              <li key={i}>
                {ex.url ? <a href={ex.url} target="_blank" rel="noreferrer noopener">{path(ex.url)}</a> : <span>site-wide</span>}
                {ex.subject && ex.subject !== ex.url && <span className="muted"> → {path(ex.subject)}</span>}
                {ex.url && <button className="btn ghost small-btn" onClick={() => inspect(ex.url!)}>Inspect</button>}
              </li>
            ))}
          </ul>
        </>
      ) : row.count === 0 ? <p className="muted">Fixed: no pages have this issue any more.</p> : null}
      <p className="muted small">Issue code: <code>{row.code}</code> · Claude can propose fixes for this through the MCP server.</p>
    </div>
  );
}

/** Old addresses the Web Archive saw that now answer 404: each with its best current page, queued for approval. */
function LostUrls({ site, notify, onError }: { site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [res, setRes] = useState<LostUrlsResult | null>(null);
  const [running, setRunning] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const s = await lostApi.status(site);
      setRunning(s.running);
      if (s.error) onError(`Old addresses check stopped: ${s.error}`);
      setRes(s.result);
      setPicked(new Set((s.result?.lost ?? []).filter((x) => x.bucket === 'apply').map((x) => x.path)));
      return s.running;
    } catch (e) { onError(errText(e)); return false; }
  }, [site, onError]);
  useEffect(() => { setRes(null); void load(); }, [load]);
  useEffect(() => {  // poll while a check runs
    if (!running) return;
    const t = window.setInterval(() => { void load(); }, 5000);
    return () => window.clearInterval(t);
  }, [running, load]);

  const start = async () => {
    try { const r = await lostApi.check(site); setRunning(true); if (!r.started) notify('A check is already running.'); }
    catch (e) { onError(errText(e)); }
  };
  const queue = async () => {
    setBusy(true);
    try { const r = await lostApi.propose(site, [...picked]); notify(`${r.proposed.length} redirect(s) wait in Approvals (each needs your typed confirmation).`); }
    catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const toggle = (p: string) => { const n = new Set(picked); if (n.has(p)) n.delete(p); else n.add(p); setPicked(n); };
  const year = (s: string) => s.slice(0, 4);

  return (
    <section className="panel table-panel">
      <div className="table-head"><div>
        <h2>Old addresses</h2>
        <div className="muted small">
          {res ? <>Checked {when(res.checked_at)}: the Web Archive knows {res.archived.toLocaleString()} page addresses of this site.
            Of the {res.to_check.toLocaleString()} the last crawl did not reach, {res.checked.toLocaleString()} were checked: {res.live} work,
            {' '}{res.redirected} redirect, <strong>{res.lost.length} are lost</strong> (404 with no redirect).
            {res.check_truncated && ' Run the check again to look at more.'}</>
            : 'Pages the site used to have (from the Web Archive, free) that now lead to an error page, so links from other sites and bookmarks are wasted. Checks up to 300 old addresses, one every half second; takes a few minutes.'}
        </div>
        {res?.archive_errors.map((e) => <div key={e} className="warn-text small">{e}</div>)}
      </div>
      <div className="next-actions">
        <button className="btn" disabled={running} onClick={() => void start()}>{running ? 'Checking…' : res ? 'Check again' : 'Check old addresses'}</button>
        {res && res.lost.length > 0 && <button className="btn primary" disabled={busy || picked.size === 0} onClick={() => void queue()}>Queue {picked.size} redirect(s) for approval</button>}
      </div></div>
      {res && res.lost.length > 0 && (
        <div className="scroll-x"><table className="data">
          <thead><tr><th /><th>Old address</th><th>Archived since</th><th>Redirect to</th><th>Match</th><th className="num">Linking sites</th><th className="num">Clicks (90 days)</th></tr></thead>
          <tbody>{res.lost.map((x) => (
            <tr key={x.path} className={x.bucket === 'skip' ? 'muted' : undefined}>
              <td><input type="checkbox" aria-label={`Redirect ${x.path}`} disabled={!x.target} checked={picked.has(x.path)} onChange={() => toggle(x.path)} /></td>
              <td className="url-cell"><a href={x.url} target="_blank" rel="noreferrer noopener">{x.path}</a>
                <div className="small muted">answers {x.status}{x.via_redirect ? ` after redirecting to ${path(x.via_redirect)}` : ''}</div></td>
              <td>{year(x.first_archived)}</td>
              <td className="url-cell">{x.target ? path(x.target) : '–'}<div className="small muted">{x.why}</div></td>
              <td><span className={`pill ${x.bucket === 'apply' ? 'low' : x.bucket === 'review' ? 'medium' : 'high'}`}>{x.bucket === 'apply' ? 'sure' : x.bucket === 'review' ? 'check' : 'none'}</span></td>
              <td className="num">{x.linking_sites}</td><td className="num">{x.clicks}</td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
    </section>
  );
}

const FIELD: Record<string, string> = { page: 'Page', status: 'Status', robots: 'Indexing', canonical: 'Canonical', h1: 'H1', lang: 'Language',
  title: 'Title', meta_description: 'Description', schema: 'Structured data', links: 'Internal links', words: 'Words' };

function Changes({ c, inspect }: { c: CrawlChanges; inspect: (url: string) => void }) {
  const [all, setAll] = useState(false);
  const pages = all ? c.pages : c.pages.filter((p) => p.level === 'red').concat(c.pages.filter((p) => p.level === 'yellow')).slice(0, 12);
  return (
    <section className="panel table-panel changes-panel">
      <div className="table-head"><div>
        <h2>Changed since the last crawl</h2>
        <div className="muted small">{c.counts!.red} serious, {c.counts!.yellow} to check, {c.counts!.expected} you approved.
          Changes made through the tool are marked; anything else came from the site itself (an edit, a plugin, a theme update).</div>
        {c.note && <div className="warn-text">{c.note}</div>}
      </div>
      {c.pages.length > 12 && <button className="btn" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${c.pages.length}`}</button>}</div>
      <ul className="change-list">
        {pages.map((p) => (
          <li key={p.url} className={p.level}>
            <button className="linklike" onClick={() => inspect(p.url)}>{path(p.url)}</button>
            <ul>{p.changes.map((ch, i) => (
              <li key={i} className={ch.expected ? 'expected' : ch.level}>
                <strong>{FIELD[ch.field] ?? ch.field}</strong>: <span className="muted">{String(ch.before ?? '–').slice(0, 90)}</span> → {String(ch.after ?? '–').slice(0, 90)}
                {ch.expected ? <span className="muted small"> (your approved change #{ch.expected})</span> : <div className="small">{ch.why}</div>}
              </li>
            ))}</ul>
          </li>
        ))}
      </ul>
    </section>
  );
}
