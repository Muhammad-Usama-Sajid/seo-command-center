import { useEffect, useRef, useState } from 'react';
import { download, fixesApi, handoffApi, screens, visualApi, type DashArea, type FixInfo, type DashIssue, type Dashboard, type Overview as Data } from '../api';
import { Badge, Delta, HBars, Ring, Sparkline, TimeChart } from '../charts';
import { compact, errText, grade, ms, pct, when } from '../util';
import type { Screen } from '../App';
import { WatchPanels } from './Watch';

const SEV_LABEL = { critical: 'Critical', high: 'Error', medium: 'Warning', low: 'Notice' } as const;
const SEV_ICON = { critical: '◆', high: '■', medium: '▲', low: '●' } as const;
const EFFORT_LABEL = { low: 'Quick fix', medium: 'Some work', high: 'Project' } as const;
const SCORE_HELP = 'Average of the area scores below. Each area starts at 100; every open problem costs points by '
  + 'how serious it is and how many pages it touches (minor notices cost at most 20 per area). Speed and accessibility '
  + 'also use the Lighthouse scores of the tested pages. Good 90-100 · Needs work 50-89 · Poor 0-49.';

export default function Overview({ site, go, onError }: { site: string; go: (s: Screen) => void; onError: (m: string) => void }) {
  const [d, setD] = useState<Data | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (tick === 0) setD(null);
    screens.overview(site).then(setD).catch((e) => onError(errText(e)));
  }, [site, onError, tick]);
  useEffect(() => setTick(0), [site]);
  if (!d) return <p className="muted">Loading…</p>;

  const p = d.search.periods;
  const sp = d.speed;
  const dash = d.dashboard;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{d.site.name}</h1>
          <a className="muted small" href={d.site.url} target="_blank" rel="noreferrer noopener">{d.site.url}</a>
        </div>
        <div className="actions">
          <button className="btn" onClick={() => go('reports')}>Client audit PDF</button>
          {d.pending_proposals > 0 && (
            <button className="btn primary" onClick={() => go('approvals')}>
              Review {d.pending_proposals} waiting change{d.pending_proposals === 1 ? '' : 's'}
            </button>
          )}
        </div>
      </div>

      {d.health.now === null ? (
        <section className="panel"><Empty text="Crawl the site to see its score, the problems that matter most and what to do first."
          action="Go to Site audit" onClick={() => go('audit')} /></section>
      ) : (
        <>
          <ScoreHero d={d} dash={dash} go={go} />
          {dash.next.length > 0 && <NextSteps items={dash.next} go={go} />}
          <div className="area-grid">
            {dash.areas.map((a) => <AreaCard key={a.key} a={a} go={go} site={site} onError={onError} onDone={() => setTick((t) => t + 1)} />)}
          </div>
          {dash.top_issues.length > 0 && <TopIssues rows={dash.top_issues} go={go} pages={dash.pages ?? d.health.pages} site={site} onError={onError} />}
        </>
      )}

      <div className="grid">
        <section className="panel">
          <h2>Search performance {p && <span className="muted small">last {p.days} days</span>}</h2>
          {!p ? <Empty text="Connect Google Search Console to see clicks, impressions and keywords." /> : (
            <div className="tiles">
              <Tile label="Clicks" value={compact(p.current.clicks)} delta={<Delta value={p.current.clicks - p.previous.clicks} />} />
              <Tile label="Impressions" value={compact(p.current.impressions)}
                    delta={<Delta value={p.current.impressions - p.previous.impressions} format={compact} />} />
              <Tile label="Average position" value={p.current.position?.toFixed(1) ?? '–'}
                    delta={<Delta value={p.current.position !== null && p.previous.position !== null
                      ? +(p.previous.position - p.current.position).toFixed(1) : null} format={(n) => n.toFixed(1)} />}
                    hint="Lower is better. The arrow shows places gained or lost." />
              <Tile label="Click rate" value={pct(p.current.ctr)} />
            </div>
          )}
          {p && <p className="muted small">Compared with the {p.days} days before. Data up to {p.end}.</p>}
        </section>

        <section className="panel">
          <h2>AI search</h2>
          <div className="tiles">
            <Tile label="Readiness problems" value={String(d.ai_readiness.serious)}
                  hint="Things that stop AI search tools from reading or quoting the site (from the audit)" />
            <Tile label="Questions tracked" value={String(d.ai.prompts)} />
            <Tile label="Answers citing you" value={d.ai.answers ? `${Math.round((100 * d.ai.cited) / d.ai.answers)}%` : '–'}
                  hint="Measured: share of the latest AI answers that list one of your pages as a source" />
          </div>
          {d.ai_readiness.blocked.length > 0 && <p className="warn-text small">{d.ai_readiness.blocked.join(' · ')}</p>}
          <p className="muted small">Readiness comes from the audit; citations are measured from real AI answers. They are kept apart on purpose.</p>
          <button className="btn ghost" onClick={() => go('ai')}>Open AI visibility →</button>
        </section>

        <WatchPanels site={site} onError={onError} />

        {d.search.daily.length > 0 && (
          <>
            <section className="panel wide">
              <h2>Clicks from Google, per day</h2>
              <TimeChart points={d.search.daily.map((x) => ({ x: x.date, y: x.clicks }))} label="Clicks per day" />
            </section>
            <section className="panel wide">
              <h2>Impressions, per day</h2>
              <TimeChart points={d.search.daily.map((x) => ({ x: x.date, y: x.impressions }))} label="Impressions per day" height={120} />
            </section>
          </>
        )}

        <section className="panel">
          <h2>Keywords <span className="muted small">{d.search.keywords} with impressions</span></h2>
          {d.search.keywords === 0 ? <Empty text="No keyword data yet." /> : (
            <HBars label="Keywords by Google position" rows={Object.entries(d.search.bands).map(([name, value]) => ({ name: `Position ${name}`, value }))} />
          )}
          <button className="btn ghost" onClick={() => go('keywords')}>Open keywords →</button>
        </section>

        <section className="panel">
          <h2>Page speed <span className="muted small">mobile</span></h2>
          {sp.pages_tested === 0 ? (
            <Empty text="No pages tested yet." action="Test speed" onClick={() => go('speed')} />
          ) : (
            <>
              <div className="tiles">
                <Tile label="Median score" value={String(sp.median_performance ?? '–')} delta={<Badge status={grade.score(sp.median_performance)} />} />
                <Tile label="Median LCP" value={ms(sp.median_lcp_ms)} delta={<Badge status={grade.lcp(sp.median_lcp_ms)} />}
                      hint="Largest Contentful Paint: when the main content appears. Good is 2.5 s or less." />
                <Tile label="Slow pages" value={String(sp.slow_pages)} hint="Pages scoring under 50" />
              </div>
              <p className="muted small">{sp.pages_tested} page{sp.pages_tested === 1 ? '' : 's'} tested · last {when(sp.last_tested)}</p>
            </>
          )}
          <button className="btn ghost" onClick={() => go('speed')}>Open speed →</button>
        </section>

        <section className="panel">
          <h2>Backlinks</h2>
          <div className="tiles">
            <Tile label="Links found" value={compact(d.backlinks.links)} />
            <Tile label="Referring domains" value={compact(d.backlinks.referring_domains)} />
          </div>
          <p className="muted small">From Bing (every week, with the free key), your link exports and links the tool checked.</p>
          <button className="btn ghost" onClick={() => go('backlinks')}>Open backlinks →</button>
        </section>
      </div>
    </>
  );
}

// ------------------------------------------------------------------ score, page status, change since last crawl

function ScoreHero({ d, dash, go }: { d: Data; dash: Dashboard; go: (s: Screen) => void }) {
  const score = dash.score ?? null;
  const st = grade.score(score);
  const series = (dash.score_series ?? []).filter((x): x is number => x !== null);
  const by = d.issues.by_severity;
  const ch = dash.change;
  const fc = dash.finding_counts;
  return (
    <section className="panel score-hero">
      <div className="score-main">
        <Ring value={score} status={st} size={132} label="Site score" />
        <div className="score-text">
          <div className="label">Site score <button className="help" title={SCORE_HELP} aria-label={SCORE_HELP}>?</button></div>
          <div className="score-band"><Badge status={st}>{dash.band ?? 'Not measured'}</Badge></div>
          {ch && ch.score !== null ? (
            <p className="small"><Delta value={ch.score} suffix=" since the last crawl" />
              {(ch.new ?? 0) > 0 && <span className="muted"> · {ch.new} new problem{ch.new === 1 ? '' : 's'}</span>}
              {(ch.fixed ?? 0) > 0 && <span className="muted"> · {ch.fixed} fixed</span>}</p>
          ) : <p className="muted small">The trend appears after the next crawl.</p>}
          {series.length > 1 && <Sparkline values={series} label="Site score over the last crawls" />}
        </div>
      </div>
      <div className="score-side">
        {dash.status && <PageStatus s={dash.status} />}
        {fc ? (
          <>
            <div className="sev-row">
              {(['critical', 'high', 'medium', 'low'] as const).map((k) => (
                <button key={k} className={`sev ${k}`} onClick={() => go('audit')}>
                  <strong>{fc[k] ?? 0}</strong> <span aria-hidden>{SEV_ICON[k]}</span> {k}
                </button>
              ))}
            </div>
            <p className="muted small">Problem types, each counted once however many pages it is on (as in the client PDF)
              {dash.minor_count ? `, plus ${dash.minor_count} smaller items` : ''}.</p>
          </>
        ) : (
          <div className="sev-row">
            {(['high', 'medium', 'low'] as const).map((k) => (
              <button key={k} className={`sev ${k}`} onClick={() => go('audit')}>
                <strong>{compact(by[k] ?? 0)}</strong> <span aria-hidden>{SEV_ICON[k]}</span> {SEV_LABEL[k].toLowerCase()}{(by[k] ?? 0) === 1 ? '' : 's'}
              </button>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}

const STATUS_PARTS = [
  { key: 'healthy', label: 'Healthy', cls: 'good' },
  { key: 'issues', label: 'With problems', cls: 'warn' },
  { key: 'redirects', label: 'Redirects', cls: 'neutral' },
  { key: 'noindex', label: 'Not indexed', cls: 'muted' },
  { key: 'broken', label: 'Broken', cls: 'bad' },
] as const;

/** One whole (crawled URLs) split into parts: thin segmented bar, legend with counts below (never colour alone). */
function PageStatus({ s }: { s: NonNullable<Dashboard['status']> }) {
  const total = STATUS_PARTS.reduce((n, p) => n + s[p.key], 0);
  if (!total) return null;
  return (
    <div className="page-status">
      <div className="label">Crawled URLs <span className="muted">{total}</span></div>
      <div className="segbar" role="img" aria-label={STATUS_PARTS.map((p) => `${p.label} ${s[p.key]}`).join(', ')}>
        {STATUS_PARTS.filter((p) => s[p.key] > 0).map((p) => (
          <span key={p.key} className={p.cls} style={{ flexGrow: s[p.key] }} title={`${p.label}: ${s[p.key]} (${Math.round((100 * s[p.key]) / total)}%)`} />
        ))}
      </div>
      <ul className="seg-legend">
        {STATUS_PARTS.map((p) => (
          <li key={p.key}><span className={`dot ${p.cls}`} aria-hidden /> {p.label} <strong>{s[p.key]}</strong></li>
        ))}
      </ul>
    </div>
  );
}

// ------------------------------------------------------------------ what to do next

function NextSteps({ items, go }: { items: DashIssue[]; go: (s: Screen) => void }) {
  return (
    <section className="panel next-steps">
      <h2>Do these first <span className="muted small">serious problems with the quickest fixes</span></h2>
      <ol>
        {items.map((r) => (
          <li key={r.code}>
            <div className="next-main">
              <SevChip sev={r.severity} />
              {r.ref && <span className="ref">{r.ref}</span>}
              <strong>{r.title}</strong>
              {r.template_wide && <span className="tag" title="On most pages: it comes from the site template, so one fix repairs them all">site-wide</span>}
            </div>
            <div className="muted small">{r.site_level ? 'Site-wide' : `${r.count} page${r.count === 1 ? '' : 's'}`} · {EFFORT_LABEL[r.effort]}{r.fix ? ` · ${r.fix}` : ''}</div>
            <div className="next-actions">
              <button className="btn small-btn" onClick={() => go('audit')}>See pages</button>
              {r.has_proposals && <button className="btn primary small-btn" onClick={() => go('approvals')}>Fixes waiting</button>}
            </div>
          </li>
        ))}
      </ol>
    </section>
  );
}

// ------------------------------------------------------------------ area cards

/** Poll quickly right after a click (a stopped preview fails within a second), then every 4 s. */
function since_poll_ms(startedAt: number | null): number {
  return startedAt !== null && Date.now() - startedAt < 15000 ? 1500 : 4000;
}

function AreaCard({ a, go, site, onError, onDone }: {
  a: DashArea; go: (s: Screen) => void; site: string; onError: (m: string) => void; onDone: () => void;
}) {
  const [shooting, setShooting] = useState(false);
  const [progress, setProgress] = useState('');
  // When this card started a capture: only a finish after that moment counts (an older one is not this run's end).
  const startedAt = useRef<number | null>(null);
  const isUx = a.key === 'ux' && a.score === null;
  // A capture may already be running (a crawl starts one); follow it and refresh the dashboard when it ends.
  useEffect(() => {
    if (!isUx) return;
    let stop = false;
    let seen = false;
    const poll = async () => {
      try {
        const v = await visualApi.status(site);
        if (stop) return;
        const st = v.status;
        const since = startedAt.current;
        const endedAfterClick = since !== null && !!st.finished_at && Date.parse(st.finished_at) >= since - 2000;
        if (st.running) {
          seen = true;
          setShooting(true);
          setProgress(st.total ? `${st.done ?? 0} of ${st.total} pages` : 'starting');
        } else if (seen || endedAfterClick) {
          stop = true;
          startedAt.current = null;
          setShooting(false);
          if (st.error) onError(`UI/UX review: ${st.error}`); else onDone();
          return;
        }
      } catch { /* the next poll tries again */ }
      if (!stop) setTimeout(() => void poll(), since_poll_ms(startedAt.current));
    };
    void poll();
    return () => { stop = true; };
  }, [isUx, site, shooting, onDone, onError]);
  const st = grade.score(a.score);
  const vals = a.series.filter((x): x is number => x !== null);
  const isSpeed = a.key === 'speed' || a.key === 'performance';
  const isVisual = a.key === 'ux';
  const target: Screen = isSpeed ? 'speed' : a.key === 'ai' ? 'ai' : 'audit';
  if (isVisual && a.score === null) {
    const shoot = async () => {
      try { startedAt.current = Date.now(); await visualApi.capture(site, true); setShooting(true); setProgress('starting'); }
      catch (e) { startedAt.current = null; onError(errText(e)); }
    };
    return (
      <div className="area-card">
        <div className="area-top"><span className="area-label">{a.label}</span><span className="muted small">Not measured</span></div>
        <div className="meter" aria-hidden><span style={{ width: 0 }} /></div>
        <div className="area-foot stack">
          {shooting ? <span className="muted small" role="status">Taking phone and desktop screenshots of the key pages
              ({progress}), then the design review. This card updates by itself.</span>
            : <><button className="btn small-btn" onClick={() => void shoot()}>Review the design (screenshots)</button>
                <span className="muted small">Free: screenshots, then the local model reviews the design on this PC.</span></>}
        </div>
      </div>
    );
  }
  return (
    <button className="area-card" onClick={() => go(target)}>
      <div className="area-top">
        <span className="area-label">{a.label}</span>
        {a.score !== null ? <Badge status={st}>{a.score}</Badge> : <span className="muted small">Not measured</span>}
      </div>
      <div className={`meter ${st ?? ''}`} aria-hidden><span style={{ width: `${a.score ?? 0}%` }} /></div>
      <div className="area-foot">
        <span className="muted small area-worst">{a.score === null
          ? (isSpeed ? 'Run a speed test' : 'Run a speed test to measure it')
          : a.worst ?? 'No problems found'}</span>
        {vals.length > 1 && <Sparkline values={vals} width={72} height={22} label={`${a.label} score over the last crawls`} />}
      </div>
    </button>
  );
}

// ------------------------------------------------------------------ top issues

function TopIssues({ rows, go, pages, site, onError }: {
  rows: DashIssue[]; go: (s: Screen) => void; pages: number; site: string; onError: (m: string) => void;
}) {
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const toggle = (ref: string) => setPicked((old) => {
    const next = new Set(old);
    if (next.has(ref)) next.delete(ref); else next.add(ref);
    return next;
  });
  return (
    <section className="panel table-panel">
      <div className="table-head">
        <h2>Top problems</h2>
        <span className="muted small">Same order and refs as the client audit PDF. Change is since the last crawl.</span>
      </div>
      <FixBar site={site} refs={[...picked]} go={go} onError={onError} />
      <div className="scroll-x">
        <table className="data top-issues">
          <thead><tr><th><span className="sr-only">Pick to fix</span></th><th>Severity</th><th>Problem</th><th className="num">Pages</th><th className="num">Change</th><th>Trend</th><th>Effort</th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.code} className="clickable" onClick={() => go('audit')}>
              <td onClick={(e) => e.stopPropagation()}>{r.ref && (
                <input type="checkbox" checked={picked.has(r.ref)} onChange={() => toggle(r.ref!)}
                       aria-label={`Fix ${r.ref}: ${r.title}`} />)}</td>
              <td><SevChip sev={r.severity} /></td>
              <td>{r.ref && <span className="ref">{r.ref}</span>} {r.title}{r.template_wide && <> <span className="tag">site-wide</span></>}</td>
              <td className="num">{r.site_level ? <span className="muted small">site-wide</span> : <>{r.count}{pages && (!r.source || r.source === 'crawl')
                ? <span className="muted small"> · {Math.round((100 * Math.min(r.count, pages)) / pages)}%</span> : null}</>}</td>
              <td className="num">{r.change === null ? <span className="muted">–</span> : <Delta value={r.change} upIsGood={false} />}</td>
              <td>{r.trend.length > 1 ? <Sparkline values={r.trend} width={64} height={18} label={`${r.title} over the last crawls`} /> : <span className="muted small">–</span>}</td>
              <td className="small">{EFFORT_LABEL[r.effort]}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </section>
  );
}

/** The fix list for whoever builds the site (another AI website builder, a developer): made from the latest
 *  crawl, saved as Markdown (for people and AI tools) or JSON. Nothing on the website changes from here. */
function HandoffRow({ site, onError }: { site: string; onError: (m: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  const save = async (fmt: 'md' | 'json') => {
    setBusy(true);
    setSaved(null);
    try {
      const made = await handoffApi.make(site);
      const name = (fmt === 'md' ? made.md : made.json).split(/[\\/]/).pop() ?? `${site}-fix-list.${fmt}`;
      const where = await download(handoffApi.filePath(site, fmt), name);
      setSaved(`${made.findings} findings${where ? ` saved to ${where}` : ''}.`);
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  return (
    <div className="fix-row">
      <button className="btn" disabled={busy} onClick={() => void save('md')}>
        {busy ? 'Making the fix list…' : 'Fix list for your website builder'}</button>
      <button className="link-btn small" disabled={busy} onClick={() => void save('json')}>as JSON</button>
      <span className="muted small">{saved ?? 'Every finding with its pages, for another AI tool or a developer to fix. Re-crawl afterwards to check.'}</span>
    </div>
  );
}

/** Fix: fixed rules first (free, no AI, every edit checked with the audit's own tests), then Claude Code only
 *  for what needs judgement, when allowed. A "Before you start" box always says whether the website can change and
 *  what costs money; the first click asks to confirm. Changes wait in Approvals; nothing goes live from here. */
function FixBar({ site, refs, go, onError }: { site: string; refs: string[]; go: (s: Screen) => void; onError: (m: string) => void }) {
  const [info, setInfo] = useState<FixInfo | null>(null);
  const [busy, setBusy] = useState(false);
  const [useClaude, setUseClaude] = useState(true);
  const [confirming, setConfirming] = useState(false);
  useEffect(() => {
    let stop = false;
    const poll = async () => {
      try {
        const v = await fixesApi.get(site);
        if (stop) return;
        setInfo(v);
        if (v.status.running) setTimeout(() => void poll(), 4000);
      } catch { /* shown on the next action */ }
    };
    void poll();
    return () => { stop = true; };
  }, [site, busy]);
  useEffect(() => { setConfirming(false); }, [site, refs.length]);
  if (!info) return null;
  const running = info.status.running;
  const res = info.status.result;
  const claude = info.claude && useClaude;
  const connected = info.adapter !== null;
  const start = async () => {
    setBusy(true);
    setConfirming(false);
    try { await fixesApi.start(site, refs, claude, !connected); } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const label = connected
    ? (refs.length ? `Fix ${refs.length} selected` : 'Fix all main problems')
    : (refs.length ? `Prepare draft fixes (${refs.length} selected)` : 'Prepare draft fixes');
  const website = info.adapter === 'git'
    ? 'Connected through its code folder (Git). Changes wait in Approvals; nothing goes live until you approve.'
    : info.adapter === 'wordpress'
      ? 'Connected through WordPress. Changes wait in Approvals; nothing goes live until you approve.'
      : 'NOT connected. Nothing on your website will change. Fixes are only saved as drafts in Approvals until you connect the site in Setup.';
  const cost = !info.claude ? "Claude Code isn't installed on this PC, so only the rules run."
    : !useClaude ? 'Claude is turned off below, so only the rules run.'
    : info.claude_account === 'api_key'
      ? 'Claude then uses the ANTHROPIC_API_KEY set on this PC. Anthropic bills it per use.'
      : 'Claude then uses the Claude Code login on this PC. It counts against your Claude plan.';
  const ruleFixed = res?.rule_fixed ?? [];
  return (
    <div className="fix-bar">
      <div className={confirming ? 'before-start confirming' : 'before-start'} role={confirming ? 'alertdialog' : undefined}
           aria-label="Before you start">
        <p className="small"><strong>Before you start</strong></p>
        <ul className="small">
          <li><strong>Website:</strong> {website}
            {!connected && <> <button className="link-btn" onClick={() => go('setup')}>Open Setup</button></>}</li>
          <li><strong>AI and cost:</strong> The rules are free and use no AI. {cost}</li>
        </ul>
        {confirming && (
          <div className="fix-row">
            <button className="btn primary" disabled={busy} onClick={() => void start()} autoFocus>
              {connected ? 'Yes, start' : 'Yes, make drafts only'}</button>
            <button className="btn ghost" onClick={() => setConfirming(false)}>Cancel</button>
          </div>
        )}
      </div>
      {!confirming && (
        <div className="fix-row">
          <button className="btn primary" disabled={running || busy} onClick={() => setConfirming(true)}>
            {running ? 'Fixing…' : label}
          </button>
          <span className="muted small">Rules fix the mechanical problems first and check every edit with the audit's own test.
            Claude only gets what needs judgement (writing, photos, design).</span>
        </div>
      )}
      <HandoffRow site={site} onError={onError} />
      <label className="small fix-claude">
        <input type="checkbox" checked={claude} disabled={!info.claude || running} onChange={(e) => setUseClaude(e.target.checked)} />
        {' '}Use Claude for what rules can't do (writing titles and descriptions, describing photos, design)
      </label>
      {info.route === 'proposals' && info.platform === 'custom' && (
        <p className="small">This is a coded site: <button className="link-btn" onClick={() => go('setup')}>connect its code folder (Git) in Setup</button> and
          the rules and Claude fix the code itself, layout and design problems included.</p>
      )}
      {info.route === 'proposals' && ['squarespace', 'wix', 'webflow', 'shopify'].includes(info.platform) && (
        <p className="small">This site is built on {info.platform[0].toUpperCase() + info.platform.slice(1)}: publishing to it
          from here is not built yet, so approved changes are made by hand in its editor (each finding in the audit says where).</p>
      )}
      {running && <p className="small" role="status">{info.status.step ?? 'Starting'}. This can take several minutes; you can keep working.</p>}
      {!running && info.status.error && <p className="warn-text">Fix stopped: {info.status.error}</p>}
      {!running && res && (
        <div className="fix-result">
          <p className="small"><strong>{res.changed ? (res.route === 'code' ? `Code changed (${res.stat ?? ''})` : `${res.proposals.length} changes queued`) : 'Nothing was changed'}</strong>
            {res.changed && <> · <button className="link-btn" onClick={() => go('approvals')}>Review in Approvals</button></>}</p>
          {ruleFixed.length > 0 && <>
            <p className="small"><strong>Fixed by rules (no AI)</strong>, each edit checked before it was kept:</p>
            <ul className="small">{ruleFixed.map((f, i) => <li key={i}><span className="ref">{f.ref}</span> {f.what}
              {f.partial && <span className="muted"> (not all: {f.partial})</span>}</li>)}</ul>
          </>}
          {res.fixed.length > 0 && <>
            <p className="small"><strong>Fixed by Claude:</strong></p>
            <ul className="small">{res.fixed.map((f, i) => <li key={i}><span className="ref">{f.ref}</span> {f.what}</li>)}</ul>
          </>}
          {res.needs_owner.length > 0 && <>
            <p className="small"><strong>Needs you</strong> (nothing was guessed):</p>
            <ul className="small">{res.needs_owner.map((f, i) => <li key={i}><span className="ref">{f.ref}</span> {f.why}</li>)}</ul>
          </>}
        </div>
      )}
    </div>
  );
}

function SevChip({ sev }: { sev: 'critical' | 'high' | 'medium' | 'low' }) {
  return <span className={`pill ${sev}`}><span aria-hidden>{SEV_ICON[sev]}</span> {SEV_LABEL[sev]}</span>;
}

export function Tile({ label, value, delta, hint }: { label: string; value: string; delta?: React.ReactNode; hint?: string }) {
  return (
    <div className="tile" title={hint}>
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      {delta && <div className="tile-delta">{delta}</div>}
    </div>
  );
}

export function Empty({ text, action, onClick }: { text: string; action?: string; onClick?: () => void }) {
  return (
    <div className="empty-mini">
      <p className="muted">{text}</p>
      {action && <button className="btn" onClick={onClick}>{action}</button>}
    </div>
  );
}
