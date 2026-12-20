import { useCallback, useEffect, useState } from 'react';
import { api, launchApi, redirectApi, type LadderPage, type LaunchItem, type LaunchOverview, type RedirectPlan } from '../api';
import { day, errText, path, when } from '../util';
import { designReviewNote, useClaudeInfo } from '../claudeCost';
import { JobProgress, useJob, useJobs } from '../jobs';

const MARK: Record<LaunchItem['state'], string> = { pass: '✓', fail: '✗', warn: '!', unknown: '?', later: '·', todo: '○' };
const GROUPS: { id: LaunchItem['group']; title: string; note: string }[] = [
  { id: 'blocker', title: 'Must pass before launch', note: 'Any of these can keep the site out of Google or break it for visitors.' },
  { id: 'recommended', title: 'Recommended', note: 'Not blocking, but cheaper to fix now than after launch.' },
  { id: 'after', title: 'After launch', note: 'These need the real domain.' },
];
const RUNG_ORDER = ['live', 'seen', 'top30', 'top10', 'click'] as const;
const RUNG_LABEL = { live: 'Live', seen: 'Seen in Google', top30: 'Top 30', top10: 'Top 10', click: 'First click' } as const;

type Props = {
  site: string; onSite: (name: string) => void; notify: (m: string, bad?: boolean) => void;
  onError: (m: string) => void; inspect: (url: string) => void;
};

/** Launch Mode: check a site before it has its domain, then follow each page's first 90 days in Google. */
export default function Launch({ site, onSite, notify, onError, inspect }: Props) {
  const [ov, setOv] = useState<LaunchOverview | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(!site);
  const claudeInfo = useClaudeInfo();
  const load = useCallback(async () => {
    if (!site) { setOv(null); setLoaded(true); return; }
    try { setOv(await launchApi.overview(site)); } catch (e) { onError(errText(e)); } finally { setLoaded(true); }
  }, [site, onError]);
  useEffect(() => { void load(); }, [load]);
  const jobs = useJobs();
  const crawlJob = useJob('crawl', site, () => void load());  // runs on while other screens are open

  // The button stays busy until the refreshed checklist is on screen, then the message appears.
  const act = async (key: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(key);
    try {
      const msg = await fn();
      await load();
      const text = typeof msg === 'string' ? msg : ok;
      if (text) notify(text);
    } catch (e) { onError(errText(e)); await load(); } finally { setBusy(null); }
  };

  if (!loaded) return <p className="muted">Loading…</p>;
  if (!ov || ov.mode === 'off') {
    return <StartLaunch existing={ov} busy={busy} onStart={(address, preview) => act('start', async () => {
      const r = await launchApi.start(address, preview);
      onSite(r.site);
      if (r.preview.ok === false && r.preview.error) throw new Error(`Saved. ${r.preview.error}`);
    }, 'Launch Mode is on. Click "Check now" to read the preview.')} />;
  }

  const cl = ov.checklist!;
  const crawl = () => act('crawl', async () => {
    await api.startCrawl(site);
    await jobs.refresh();
    return 'Reading the preview in the background. You can open other screens; the checklist updates when it is done.';
  });
  const checking = busy === 'crawl' || !!crawlJob?.running;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Launch</h1>
          <p className="muted small">
            <strong>{ov.base_url}</strong>{' '}
            {ov.mode === 'preview'
              ? <>is not live yet. It is read from the preview at <code>{ov.state.preview_url}</code>.</>
              : <>live since {ov.state.launched_at && day(ov.state.launched_at)}.</>}
          </p>
        </div>
        <div className="actions">
          <button className="btn primary" disabled={busy !== null || checking || (ov.mode === 'preview' && ov.preview?.ok === false)} onClick={() => void crawl()}>
            {checking ? 'Checking…' : 'Check now'}
          </button>
          <span className="muted small">{designReviewNote(claudeInfo, 'After the check')}</span>
          {crawlJob?.running && <JobProgress job={crawlJob} />}
        </div>
      </div>

      {ov.mode === 'preview' && ov.preview && !ov.preview.ok && (
        <div className="banner error" role="alert">{ov.preview.error}</div>
      )}

      {ov.mode === 'preview' ? (
        <>
          <Readiness cl={cl} />
          <RedirectPanel site={site} notify={notify} onError={onError} />
          <Checklist items={cl.items} />
          <PreviewSettings ov={ov} busy={busy} act={act} />
        </>
      ) : (
        <>
          <LadderView ov={ov} inspect={inspect} />
          <Checklist items={cl.items.filter((i) => i.group === 'after')} compact />
        </>
      )}

      <p className="muted small launch-foot">
        <button className="linklike" disabled={busy !== null} onClick={() => {
          if (confirm('Leave Launch Mode? The site and its data stay; crawls will use its address.')) void act('stop', () => launchApi.stop(site), 'Launch Mode is off.');
        }}>Leave Launch Mode</button>
      </p>
    </>
  );
}

function StartLaunch({ existing, busy, onStart }: {
  existing: LaunchOverview | null; busy: string | null; onStart: (address: string, preview: string) => void;
}) {
  // A local address (the practice site, a dev server) is never the address a site will have.
  const local = /^https?:\/\/(localhost|127\.|\[::1\]|0\.0\.0\.0)/i.test(existing?.base_url ?? '');
  const [address, setAddress] = useState(local ? '' : existing?.base_url ?? '');
  const [preview, setPreview] = useState('http://localhost:4321');
  return (
    <>
      <div className="page-head"><div>
        <h1>Launch</h1>
        <p className="muted small">Check a new site before it has its domain, then follow its first 90 days in Google.</p>
      </div></div>
      <section className="panel setup-start">
        <h2>A site that isn't live yet</h2>
        <form className="launch-form" onSubmit={(e) => { e.preventDefault(); onStart(address, preview); }}>
          <label><span className="label">Address it will have</span>
            <input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="youragency.com" inputMode="url" autoComplete="off" /></label>
          <label><span className="label">Where it runs now</span>
            <input value={preview} onChange={(e) => setPreview(e.target.value)} placeholder="http://localhost:4321" inputMode="url" autoComplete="off" /></label>
          <button className="btn primary" disabled={!address.trim() || !preview.trim() || busy !== null}>
            {busy === 'start' ? 'Starting…' : 'Start Launch Mode'}</button>
        </form>
        <div className="two-col setup-explain">
          <div>
            <div className="label">What it does</div>
            <ul className="ticks">
              <li>Reads your local build (or staging copy) as if it were already on its domain, so every screen works now</li>
              <li>A pass/fail launch checklist: leftover noindex, "Disallow: /", links to localhost, broken pages, missing titles</li>
              <li>After launch: each page's climb from live to seen in Google, top 30, top 10 and the first click</li>
            </ul>
          </div>
          <div>
            <div className="label">Where it runs now</div>
            <ul className="ticks ask">
              <li>Start your site's preview first, for example <code>npm run dev</code> or <code>npm run preview</code></li>
              <li>A staging address (like a Netlify or Vercel preview) works too</li>
              <li>Nothing is published and Google is not contacted until launch</li>
            </ul>
          </div>
        </div>
      </section>
    </>
  );
}

function Readiness({ cl }: { cl: NonNullable<LaunchOverview['checklist']> }) {
  const blockers = cl.items.filter((i) => i.group === 'blocker');
  const passed = blockers.filter((i) => i.state === 'pass').length;
  return (
    <section className={cl.ready ? 'panel launch-ready ok' : 'panel launch-ready'}>
      <div>
        <div className="launch-verdict">
          {!cl.crawl ? 'Not checked yet' : cl.ready ? 'Ready to launch' : `${cl.blockers_open} blocker${cl.blockers_open === 1 ? '' : 's'} left`}
        </div>
        <p className="muted small">
          {!cl.crawl ? 'Click "Check now" to read every page of the preview.'
            : <>Last check {when(cl.crawl.finished_at)}, {cl.crawl.pages} addresses. {cl.ready
              ? 'Put the site on its domain, then click "It\'s live" below.'
              : 'Fix the red items in your build, then check again. Fixes Claude proposes wait in Approvals.'}</>}
        </p>
      </div>
      <div className="setup-progress">
        <div><strong>{passed} of {blockers.length}</strong> <span className="muted">launch checks pass</span></div>
        <div className="bar" role="progressbar" aria-valuemin={0} aria-valuemax={blockers.length} aria-valuenow={passed}>
          <span style={{ width: `${(passed / Math.max(1, blockers.length)) * 100}%` }} />
        </div>
      </div>
    </section>
  );
}

function Checklist({ items, compact }: { items: LaunchItem[]; compact?: boolean }) {
  return (
    <>
      {GROUPS.map((g) => {
        const list = items.filter((i) => i.group === g.id);
        if (!list.length) return null;
        return (
          <section key={g.id} className="panel launch-group">
            <h2>{g.title}</h2>
            {!compact && <p className="muted small">{g.note}</p>}
            <ul className="launch-items">
              {list.map((it) => (
                <li key={it.key} className={`launch-item ${it.state}`}>
                  <span className={`step-mark ${it.state}`} aria-label={it.state}>{MARK[it.state]}</span>
                  <div className="step-body">
                    <div className="step-head">
                      <strong>{it.title}</strong>
                      {it.count > 0 && <span className={`step-pill ${it.state}`}>{it.count}</span>}
                    </div>
                    {it.detail && <p className="muted small">{it.detail}</p>}
                    {(it.state === 'fail' || it.state === 'warn' || it.state === 'todo') && <p className="small">{it.fix}</p>}
                    {it.examples.length > 0 && (it.state === 'fail' || it.state === 'warn') && (
                      <details className="guide"><summary>Where</summary>
                        <ul className="urls">{it.examples.map((u) => <li key={u}>{u.startsWith('http') ? path(u) : u}</li>)}</ul>
                      </details>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        );
      })}
    </>
  );
}

function PreviewSettings({ ov, busy, act }: {
  ov: LaunchOverview; busy: string | null; act: (key: string, fn: () => Promise<unknown>, ok?: string) => Promise<void>;
}) {
  const [preview, setPreview] = useState(ov.state.preview_url ?? '');
  const [date, setDate] = useState('');
  return (
    <section className="panel two-col launch-settings">
      <form className="launch-form" onSubmit={(e) => { e.preventDefault(); void act('preview', () => launchApi.preview(ov.site, preview), 'Preview address saved.'); }}>
        <label><span className="label">Preview address</span>
          <input value={preview} onChange={(e) => setPreview(e.target.value)} inputMode="url" autoComplete="off" /></label>
        <button className="btn" disabled={!preview.trim() || preview === ov.state.preview_url || busy !== null}>Save</button>
      </form>
      <form className="launch-form" onSubmit={(e) => {
        e.preventDefault();
        if (confirm(`Is ${ov.base_url} live on its domain now? From now on the tool reads the real site.`)) {
          void act('live', () => launchApi.live(ov.site, date), 'Launched. Next: Setup connects Search Console and sends your sitemap.');
        }
      }}>
        <label><span className="label">Launch day (empty = today)</span>
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} max={new Date().toISOString().slice(0, 10)} /></label>
        <button className="btn primary" disabled={busy !== null}>It's live</button>
      </form>
    </section>
  );
}

function LadderView({ ov, inspect }: { ov: LaunchOverview; inspect: (url: string) => void }) {
  const lad = ov.ladder!;
  if (!lad.started) return null;
  const total = lad.total ?? 0;
  const pages = lad.pages ?? [];
  return (
    <>
      <section className="panel launch-ladder">
        <div className="table-head">
          <div>
            <h2>Discovery ladder <span className="muted small">day {lad.day} of {lad.days}</span></h2>
            <div className="muted small">
              {lad.done ? 'The first 90 days are over; Keywords and Overview carry on from here.'
                : 'New sites start invisible. Each page climbs these steps; the first ones usually take days to weeks.'}
              {!lad.gsc_connected && !lad.data_until && ' Search Console is not connected yet, so only the first step can be seen (Setup screen).'}
              {lad.data_until && ` Google data until ${day(lad.data_until)}.`}
            </div>
          </div>
        </div>
        <div className="launch-bar" role="progressbar" aria-label="Days since launch" aria-valuemin={0} aria-valuemax={lad.days} aria-valuenow={lad.day}>
          <span style={{ width: `${Math.min(100, ((lad.day ?? 0) / (lad.days ?? 90)) * 100)}%` }} />
        </div>
        <ol className="ladder">
          {(lad.rungs ?? []).map((r) => (
            <li key={r.key} className={r.pages ? 'rung on' : 'rung'}>
              <div className="tile-label">{r.label}</div>
              <div className="tile-value">{r.pages}<span className="muted small"> / {total}</span></div>
              <div className="hbar-track"><div className="hbar-fill" style={{ width: `${(r.pages / Math.max(1, total)) * 100}%` }} /></div>
            </li>
          ))}
        </ol>
        {(lad.milestones ?? []).length > 0 && (
          <ul className="milestones">
            {lad.milestones!.map((m) => (
              <li key={m.rung}><strong>Day {m.day}</strong> {m.text}: {path(m.url)} <span className="muted small">({day(m.date)})</span></li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel table-panel launch-ladder">
        <div className="table-head"><h2>Pages</h2></div>
        <div className="scroll-x">
          <table className="data">
            <thead><tr><th>Page</th><th>Progress</th><th className="num">Best position</th><th className="num">Impressions</th><th className="num">Clicks</th></tr></thead>
            <tbody>{pages.map((p) => <LadderRow key={p.url} p={p} inspect={inspect} />)}</tbody>
          </table>
        </div>
      </section>
    </>
  );
}

function LadderRow({ p, inspect }: { p: LadderPage; inspect: (url: string) => void }) {
  return (
    <tr>
      <td className="url-cell">
        <button className="linklike" onClick={() => inspect(p.url)}>{path(p.url)}</button>
        {p.hint && <div className="small warn-text">{p.hint}</div>}
      </td>
      <td>
        <span className="rung-dots" aria-label={p.step ?? 'not live yet'}>
          {RUNG_ORDER.map((k) => <span key={k} className={p.rungs[k] ? 'dot on' : 'dot'} title={`${RUNG_LABEL[k]}: ${p.rungs[k] ? day(p.rungs[k]!) : 'not yet'}`} />)}
        </span>
      </td>
      <td className="num">{p.best_position ?? '–'}</td>
      <td className="num">{p.impressions.toLocaleString()}</td>
      <td className="num">{p.clicks.toLocaleString()}</td>
    </tr>
  );
}

/** A redesign of a live site: old addresses the new build no longer has, each with its new page. */
function RedirectPanel({ site, notify, onError }: { site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [plan, setPlan] = useState<RedirectPlan | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    redirectApi.plan(site).then((p) => { setPlan(p); setPicked(new Set(p.items.filter((i) => i.bucket === 'apply').map((i) => i.old))); })
      .catch((e) => onError(errText(e)));
  }, [site, onError]);
  if (!plan || plan.items.length === 0) return null;
  const queue = async () => {
    setBusy(true);
    try { const r = await redirectApi.propose(site, [...picked]); notify(`${r.proposed.length} redirect(s) wait in Approvals (each needs your typed confirmation).`); }
    catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const toggle = (u: string) => { const n = new Set(picked); if (n.has(u)) n.delete(u); else n.add(u); setPicked(n); };
  return (
    <section className="panel table-panel launch-group">
      <div className="table-head"><div>
        <h2>Old addresses that disappear</h2>
        <div className="muted small">The live site has {plan.old_pages} pages, the new build {plan.new_pages}; {plan.kept} keep their address.
          The others lose their Google rankings and links unless they redirect to the right new page. Most valuable first; never to the homepage.</div>
      </div>
      <button className="btn primary" disabled={busy || picked.size === 0} onClick={() => void queue()}>Queue {picked.size} redirect(s) for approval</button></div>
      <div className="scroll-x"><table className="data">
        <thead><tr><th /><th>Old page</th><th>New page</th><th>Match</th><th className="num">Clicks (90 days)</th><th className="num">Linking sites</th></tr></thead>
        <tbody>{plan.items.map((i) => (
          <tr key={i.old} className={i.bucket === 'skip' ? 'muted' : undefined}>
            <td><input type="checkbox" aria-label={`Redirect ${path(i.old)}`} disabled={!i.target} checked={picked.has(i.old)} onChange={() => toggle(i.old)} /></td>
            <td className="url-cell">{path(i.old)}</td>
            <td className="url-cell">{i.target ? path(i.target) : '–'}<div className="small muted">{i.why}</div></td>
            <td><span className={`pill ${i.bucket === 'apply' ? 'low' : i.bucket === 'review' ? 'medium' : 'high'}`}>{i.bucket === 'apply' ? 'sure' : i.bucket === 'review' ? 'check' : 'none'}</span></td>
            <td className="num">{i.clicks_90d}</td><td className="num">{i.linking_sites}</td>
          </tr>
        ))}</tbody>
      </table></div>
    </section>
  );
}
