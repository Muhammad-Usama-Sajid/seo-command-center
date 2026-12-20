import { Fragment, useCallback, useEffect, useState } from 'react';
import { screens, type LcpPhase, type SpeedTest } from '../api';
import { Badge } from '../charts';
import { bytes, errText, grade, ms, path, when, type Status } from '../util';
import { Tile } from './Overview';
import { JobProgress, useJob, useJobs } from '../jobs';

export default function Speed({ site, notify, onError, inspect }: { site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void; inspect: (url: string) => void }) {
  const [device, setDevice] = useState<'mobile' | 'desktop'>('mobile');
  const [data, setData] = useState<{ tests: SpeedTest[]; available: { lighthouse: boolean; psi_key: boolean } } | null>(null);
  const [running, setRunning] = useState(false);
  const [limit, setLimit] = useState(5);
  const [open, setOpen] = useState<number | null>(null);

  const load = useCallback(async () => {
    try { setData(await screens.speed(site, device)); } catch (e) { onError(errText(e)); }
  }, [site, device, onError]);
  useEffect(() => { void load(); }, [load]);
  const jobs = useJobs();
  // The test runs in the engine: it carries on (and stays visible) while other screens are open.
  const job = useJob('speed', site, () => void load());

  /** Phone and desktop in one go (Lighthouse needs one run per screen size); a single page re-test only for the
   *  screen size being looked at. */
  const run = async (urls?: string[]) => {
    setRunning(true);
    try {
      await screens.startSpeed(site, { urls, limit, device: urls ? device : 'both' });
      await jobs.refresh();
      notify(urls ? 'Testing that page in the background.'
        : 'Testing on a phone and on a desktop screen in the background. You can open other screens meanwhile.');
    } catch (e) { onError(errText(e)); } finally { setRunning(false); }
  };
  const busy = running || !!job?.running;

  if (!data) return <p className="muted">Loading…</p>;
  const ok = data.tests.filter((t) => !t.error);
  const can = data.available.lighthouse || data.available.psi_key;
  const median = (xs: number[]) => (xs.length ? [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)] : null);
  const perf = median(ok.map((t) => t.performance).filter((v): v is number => v !== null));
  const lcp = median(ok.map((t) => t.field?.lcp_ms ?? t.lcp_ms).filter((v): v is number => v != null));
  const seconds = (data.available.psi_key ? 15 : 25) * limit;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Page speed</h1>
          <p className="muted small">
            {data.available.psi_key ? 'Google PageSpeed Insights, with real-visitor data where Google has it.'
              : data.available.lighthouse ? 'Lighthouse on this computer (lab test). Add a free PageSpeed key for real-visitor data: seo keys set psi'
              : 'No speed tester is set up.'}
          </p>
        </div>
        <div className="actions">
          <div className="seg" role="group" aria-label="Device">
            {(['mobile', 'desktop'] as const).map((d) => (
              <button key={d} className={device === d ? 'on' : ''} aria-pressed={device === d} onClick={() => setDevice(d)}>{d === 'mobile' ? 'Mobile' : 'Desktop'}</button>
            ))}
          </div>
          <select value={limit} onChange={(e) => setLimit(Number(e.target.value))} aria-label="Pages to test">
            {[1, 3, 5, 10, 25].map((n) => <option key={n} value={n}>{n} key page{n === 1 ? '' : 's'}</option>)}
          </select>
          <button className="btn primary" disabled={busy || !can} onClick={() => void run()}
                  title="Tests every page on a phone and on a desktop screen.">
            {busy ? 'Testing…' : `Run test (phone + desktop, about ${Math.ceil((seconds * 2) / 60)} min)`}
          </button>
        </div>
      </div>
      {job?.running && <div className="panel job-panel"><strong>{job.label}</strong><JobProgress job={job} /></div>}
      {!can && <div className="banner error">Install Lighthouse (see the manual) or add a free PageSpeed Insights key with <code>seo keys set psi</code>.</div>}

      <div className="grid">
        <section className="panel">
          <h2>Summary <span className="muted small">{device}</span></h2>
          <div className="tiles">
            <Tile label="Median score" value={String(perf ?? '–')} delta={<Badge status={grade.score(perf)} />} />
            <Tile label="Median LCP" value={ms(lcp)} delta={<Badge status={grade.lcp(lcp)} />} hint="Good: 2.5 s or less" />
            <Tile label="Pages tested" value={String(ok.length)} />
            <Tile label="Under 50" value={String(ok.filter((t) => (t.performance ?? 100) < 50).length)} />
          </div>
        </section>
        <section className="panel">
          <h2>What the numbers mean</h2>
          <ul className="legend-list small">
            <li><strong>LCP</strong>: when the main content shows. Good ≤ 2.5 s, poor &gt; 4 s.</li>
            <li><strong>CLS</strong>: how much the page jumps while loading. Good ≤ 0.1, poor &gt; 0.25.</li>
            <li><strong>INP</strong>: how fast it reacts to taps (real visitors only). Good ≤ 200 ms.</li>
            <li><strong>TBT</strong>: lab stand-in for INP. Good ≤ 200 ms.</li>
          </ul>
          <p className="muted small"><Badge status="good" /> <Badge status="warn" /> <Badge status="bad" /> use Google's own limits.</p>
        </section>
      </div>

      <section className="panel table-panel">
        <div className="table-head"><h2>Pages</h2></div>
        {data.tests.length === 0 ? <p className="muted pad">No {device} tests yet. Run a test to check the homepage and your most visited pages.</p> : (
          <div className="scroll-x">
            <table className="data">
              <thead><tr><th>Page</th><th className="num">Score</th><th>LCP</th><th>CLS</th><th>{device === 'mobile' ? 'INP / TBT' : 'TBT'}</th><th className="num">Size</th><th>Tested</th><th /></tr></thead>
              <tbody>
                {data.tests.map((t) => {
                  const f = t.field;
                  return (
                    <Fragment key={t.id}>
                      <tr className="row" onClick={() => setOpen(open === t.id ? null : t.id)}>
                        <td className="url-cell"><button className="linklike" aria-expanded={open === t.id}>{path(t.url)}</button>
                          {f && <div className="muted small">real-visitor data{f.scope === 'origin' ? ' (whole site)' : ''}</div>}</td>
                        {t.error ? <td colSpan={5} className="error-text small">{t.error}</td> : <>
                          <td className="num"><Score v={t.performance} /></td>
                          <td><Metric v={f?.lcp_ms ?? t.lcp_ms} status={grade.lcp(f?.lcp_ms ?? t.lcp_ms)} fmt={ms} /></td>
                          <td><Metric v={f?.cls ?? t.cls} status={grade.cls(f?.cls ?? t.cls)} fmt={(v) => v.toFixed(2)} /></td>
                          <td>{f?.inp_ms != null ? <Metric v={f.inp_ms} status={grade.inp(f.inp_ms)} fmt={ms} />
                            : <Metric v={t.tbt_ms} status={grade.tbt(t.tbt_ms)} fmt={ms} />}</td>
                          <td className="num">{bytes(t.page_bytes)}</td>
                        </>}
                        <td className="small muted">{when(t.tested_at)}</td>
                        <td><button className="btn small-btn" disabled={busy} onClick={(e) => { e.stopPropagation(); void run([t.url]); }}>Re-test</button></td>
                      </tr>
                      {open === t.id && <tr className="detail"><td colSpan={8}><SpeedDetail t={t} /><button className="btn small-btn" onClick={() => inspect(t.url)}>Inspect this page</button></td></tr>}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}

function Score({ v }: { v: number | null }) {
  const s = grade.score(v);
  return v === null ? <span className="muted">–</span> : <span className={`score ${s}`}><Badge status={s}>{v}</Badge></span>;
}

function Metric({ v, status, fmt }: { v: number | null | undefined; status: Status | null; fmt: (v: number) => string }) {
  if (v === null || v === undefined) return <span className="muted">–</span>;
  return <Badge status={status}>{fmt(v)}</Badge>;
}

function SpeedDetail({ t }: { t: SpeedTest }) {
  return (
    <div className="issue-detail">
      <div className="tiles">
        <Tile label="Accessibility" value={String(t.accessibility ?? '–')} />
        <Tile label="Best practices" value={String(t.best_practices ?? '–')} />
        <Tile label="SEO" value={String(t.seo ?? '–')} />
        <Tile label="First paint" value={ms(t.fcp_ms)} />
        <Tile label="Server response" value={ms(t.ttfb_ms)} />
      </div>
      {t.field && (
        <p className="small">Real visitors (Chrome, last 28 days): LCP {ms(t.field.lcp_ms)}, INP {ms(t.field.inp_ms)}, CLS {t.field.cls?.toFixed(2) ?? '–'}
          {t.field.category && <> · Google rates it <strong>{t.field.category.toLowerCase()}</strong></>}</p>
      )}
      <LcpPhases phases={t.audits?.lcp_phases} />
      {t.opportunities.length > 0 ? (
        <>
          <div className="label">Biggest wins</div>
          <ul className="opps">
            {t.opportunities.map((o) => (
              <li key={o.id}><span>{o.title}</span><span className="muted small">
                {o.savings_ms ? `save ~${ms(o.savings_ms)}` : ''}{o.savings_ms && o.savings_bytes ? ' · ' : ''}{o.savings_bytes ? bytes(o.savings_bytes) : ''}</span></li>
            ))}
          </ul>
        </>
      ) : <p className="muted small">No big speed wins found on this page.</p>}
      <p className="muted small">Source: {t.source === 'psi' ? 'PageSpeed Insights' : t.source.includes('preview') ? 'Lighthouse on this computer, on the preview (not live yet)' : 'Lighthouse on this computer'} · {t.device}</p>
    </div>
  );
}

/** Where the time to the main content goes (Lighthouse's LCP breakdown); the longest part is in bold. */
function LcpPhases({ phases }: { phases?: LcpPhase[] }) {
  const total = (phases ?? []).reduce((n, p) => n + p.ms, 0);
  if (!phases?.length || total <= 0) return null;
  const top = Math.max(...phases.map((p) => p.ms));
  return (
    <>
      <div className="label">Where the main-content wait goes</div>
      <ul className="opps">
        {phases.map((p) => (
          <li key={p.phase}><span>{p.ms === top ? <strong>{p.label}</strong> : p.label}</span>
            <span className="muted small">{ms(p.ms)} · {Math.round((p.ms / total) * 100)}%</span></li>
        ))}
      </ul>
    </>
  );
}
