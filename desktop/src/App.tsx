import { useCallback, useEffect, useRef, useState } from 'react';
import { api, hasToken, setupApi, type Job, type Proposal, type Site } from './api';
import { ActivityPanel, JobsProvider } from './jobs';
import { errText } from './util';
import AiVisibility from './screens/AiVisibility';
import Addons from './screens/Addons';
import Approvals from './screens/Approvals';
import Audit from './screens/Audit';
import Backlinks from './screens/Backlinks';
import ClientAudits from './screens/ClientAudits';
import History from './screens/History';
import Inspector from './screens/Inspector';
import Keywords from './screens/Keywords';
import Launch from './screens/Launch';
import Marketing from './screens/Marketing';
import Overview from './screens/Overview';
import Prospects from './screens/Prospects';
import Reports from './screens/Reports';
import Setup from './screens/Setup';
import Speed from './screens/Speed';
import Traffic from './screens/Traffic';
import System from './screens/System';

export type Screen = 'setup' | 'launch' | 'overview' | 'audit' | 'speed' | 'keywords' | 'traffic' | 'backlinks' | 'ai' | 'marketing' | 'inspect' | 'reports' | 'prospects' | 'clients' | 'approvals' | 'history' | 'addons' | 'system';

const NAV: { id: Screen; label: string; icon: string; perSite: boolean }[] = [
  { id: 'setup', label: 'Setup', icon: 'M13 2L4 14h7l-1 8 9-12h-7z', perSite: false },
  { id: 'launch', label: 'Launch', icon: 'M5 19l3-1 9-9a3 3 0 00-4-4l-9 9-1 3zM14 6l4 4M5 19c0-2 1-3 3-3', perSite: false },
  { id: 'overview', label: 'Overview', icon: 'M3 12h4l3-8 4 16 3-8h4', perSite: true },
  { id: 'audit', label: 'Site audit', icon: 'M9 11l3 3 8-8M20 12v7a2 2 0 01-2 2H6a2 2 0 01-2-2V5a2 2 0 012-2h9', perSite: true },
  { id: 'speed', label: 'Page speed', icon: 'M12 13l4-4M4 18a9 9 0 1116 0', perSite: true },
  { id: 'keywords', label: 'Keywords', icon: 'M11 19a8 8 0 100-16 8 8 0 000 16zM21 21l-4.3-4.3', perSite: true },
  { id: 'traffic', label: 'Traffic', icon: 'M3 17l6-6 4 4 8-8M14 7h7v7', perSite: true },
  { id: 'backlinks', label: 'Backlinks', icon: 'M10 14a4 4 0 005.7 0l3-3a4 4 0 00-5.7-5.7l-1 1M14 10a4 4 0 00-5.7 0l-3 3a4 4 0 005.7 5.7l1-1', perSite: true },
  { id: 'ai', label: 'AI visibility', icon: 'M12 3l1.9 5.6L19.5 10l-5.6 1.9L12 17.5l-1.9-5.6L4.5 10l5.6-1.4zM19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z', perSite: true },
  { id: 'marketing', label: 'Marketing', icon: 'M3 11v2a1 1 0 001 1h2l5 4V6L6 10H4a1 1 0 00-1 1zM15 9a3 3 0 010 6M18 6a7 7 0 010 12', perSite: true },
  { id: 'inspect', label: 'Page inspector', icon: 'M4 4h16v12H4zM8 20h8M12 16v4M9 9l2 2 4-4', perSite: true },
  { id: 'reports', label: 'Reports', icon: 'M7 3h7l5 5v13H7zM14 3v5h5M10 13h6M10 17h6', perSite: true },
  { id: 'prospects', label: 'Prospects', icon: 'M16 21v-2a4 4 0 00-4-4H6a4 4 0 00-4 4v2M9 11a4 4 0 100-8 4 4 0 000 8zM19 8v6M22 11h-6', perSite: false },
  { id: 'clients', label: 'Client audits', icon: 'M9 11l2 2 4-4M7 3h10a2 2 0 012 2v14a2 2 0 01-2 2H7a2 2 0 01-2-2V5a2 2 0 012-2z', perSite: false },
  { id: 'approvals', label: 'Approvals', icon: 'M5 12l5 5L20 7', perSite: false },
  { id: 'history', label: 'History', icon: 'M12 8v4l3 2M3 12a9 9 0 109-9 9 9 0 00-7 3.3M3 4v4h4', perSite: false },
  { id: 'addons', label: 'Add-ons', icon: 'M12 2v6M12 16v6M2 12h6M16 12h6M12 8a4 4 0 100 8 4 4 0 000-8z', perSite: false },
  { id: 'system', label: 'System', icon: 'M12 15a3 3 0 100-6 3 3 0 000 6zM19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-1.1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.1a1.7 1.7 0 001.5-1.1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3H9a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8V9a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z', perSite: false },
];

function remembered(key: string, fallback: string) {
  try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; }
}
function remember(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* storage blocked: fine */ }
}

export default function App() {
  const [screen, setScreenState] = useState<Screen>(() => {
    const s = remembered('scc-screen', 'overview');
    return NAV.some((n) => n.id === s) ? (s as Screen) : 'overview';
  });
  const [site, setSiteState] = useState(() => remembered('scc-site', ''));
  const [sites, setSites] = useState<Site[]>([]);
  const [pending, setPending] = useState<Proposal[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<{ msg: string; bad: boolean } | null>(null);
  const [demo, setDemo] = useState<{ site_url: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [navOpen, setNavOpen] = useState(false);
  const [tick, setTick] = useState(0);
  const [inspectUrl, setInspectUrl] = useState('');
  const [adding, setAdding] = useState(false);

  const setScreen = (s: Screen) => { setScreenState(s); remember('scc-screen', s); setNavOpen(false); setError(null); if (s !== 'setup') setAdding(false); };
  const setSite = (s: string) => { setSiteState(s); remember('scc-site', s); setError(null); };

  const firstLoad = useRef(true);
  const refresh = useCallback(async () => {
    try {
      const [s, p] = await Promise.all([api.sites(), api.proposals('pending')]);
      // First start with no site yet: open the setup assistant instead of an empty dashboard.
      if (firstLoad.current && s.sites.length === 0) setScreenState('setup');
      firstLoad.current = false;
      setSites(s.sites);
      setPending(p.proposals);
      setError(null);
    } catch (e) {
      setError(errText(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);
  // New proposals from Claude appear without reloading the page.
  useEffect(() => {
    const t = setInterval(() => { if (document.visibilityState === 'visible') void refresh(); }, 30_000);
    return () => clearInterval(t);
  }, [refresh]);
  useEffect(() => { api.health().then((h) => setDemo(h.demo ?? null)).catch(() => undefined); }, []);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), toast.bad ? 15000 : 6000);
    return () => clearTimeout(t);
  }, [toast]);
  // Keep the chosen site valid when sites load or change.
  useEffect(() => {
    if (sites.length && !sites.some((s) => s.name === site)) setSiteState(sites[0].name);
  }, [sites, site]);

  const [removing, setRemoving] = useState(false);
  const onError = useCallback((m: string) => setError(m), []);
  const inspect = (url: string) => { setInspectUrl(url); setScreen('inspect'); };

  if (!hasToken()) {
    return (
      <div className="locked">
        <h1>SEO Command Center</h1>
        <p>This page needs the session link. Start it with <code>seo app</code> or <code>seo ui</code> and use the link it prints.</p>
      </div>
    );
  }

  const notify = (msg: string, bad = false) => { setToast({ msg, bad }); setTick((t) => t + 1); void refresh(); };
  // A background job finished (on this screen or another): say so wherever the owner is now.
  const jobFinished = (j: Job) => {
    const who = `${j.label}${j.site ? ` · ${j.site}` : ''}`;
    if (j.error) { setToast({ msg: `${who} stopped: ${j.error}`, bad: true }); return; }
    const r = (j.result ?? {}) as Record<string, any>;  // eslint-disable-line @typescript-eslint/no-explicit-any
    const detail = j.kind === 'crawl' && r.audit ? `${r.urls} addresses read, ${r.audit.open} open issues (${r.audit.new} new, ${r.audit.resolved} fixed).`
      : j.kind === 'speed' ? `${r.tested} test(s)${r.failed ? `, ${r.failed} failed: ${(r.errors ?? [])[0] ?? ''}` : ''}.`
      : j.kind === 'prospect' ? `${r.domain ?? ''} checked.`
      : j.kind === 'audit_report' || j.kind === 'report' ? 'Ready on the Reports screen.'
      : 'Done.';
    setToast({ msg: `${who} finished: ${detail}`, bad: j.kind === 'speed' && !!r.failed });
    void refresh();
  };
  const removeSite = async () => {
    if (!site || !confirm(`Remove ${site} and everything this tool stored for it (crawls, issues, proposals)? `
      + 'Your website itself is not changed. If its automatic setup is still running, it stops.')) return;
    setRemoving(true);
    try { await setupApi.remove(site); notify(`Removed ${site}.`); setSite(''); await refresh(); }
    catch (e) { onError(errText(e)); } finally { setRemoving(false); }
  };
  const current = NAV.find((n) => n.id === screen)!;
  const needsSite = current.perSite && !sites.some((s) => s.name === site);

  return (
    <JobsProvider onFinished={jobFinished}>
    <div className="layout">
      <aside className={navOpen ? 'side open' : 'side'}>
        <div className="brand">
          <span className="mark" aria-hidden>✓</span>
          <span>SEO Command Center</span>
          <button className="nav-toggle" aria-label="Menu" aria-expanded={navOpen} onClick={() => setNavOpen(!navOpen)}>☰</button>
        </div>
        {sites.length > 0 && (
          <label className="site-select">
            <span className="label">Site</span>
            <select value={site} onChange={(e) => setSite(e.target.value)}>
              {sites.map((s) => <option key={s.name} value={s.name}>{s.name}</option>)}
            </select>
          </label>
        )}
        {sites.length > 0 && (
          <div className="site-actions">
            <button className="add-site" onClick={() => { setAdding(true); setScreen('setup'); }}>+ Add website</button>
            <button className="add-site remove-site" disabled={removing} onClick={() => void removeSite()}>
              {removing ? 'Removing…' : 'Remove'}</button>
          </div>
        )}
        <nav className="nav">
          {NAV.map((n) => (
            <button key={n.id} className={screen === n.id ? 'nav-item on' : 'nav-item'} aria-current={screen === n.id ? 'page' : undefined}
                    onClick={() => { setInspectUrl(''); setScreen(n.id); }}>
              <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden><path d={n.icon} /></svg>
              <span>{n.label}</span>
              {n.id === 'approvals' && pending.length > 0 && <span className="count">{pending.length}</span>}
            </button>
          ))}
        </nav>
        <p className="side-foot muted small">Nothing reaches a live site until you approve it.</p>
      </aside>

      <div className="main">
        {demo && (
          <div className="banner demo">
            <strong>Practice mode.</strong> A sample site (
            <a href={demo.site_url + '/'} target="_blank" rel="noreferrer noopener">{demo.site_url}</a>) with invented
            numbers. Nothing here touches a real website, so try every button.
          </div>
        )}
        <ActivityPanel go={(s, siteName) => { if (siteName && sites.some((x) => x.name === siteName)) setSite(siteName); setScreen(s as Screen); }} />
        {error && <div className="banner error" role="alert">{error}</div>}
        {toast && <div className={toast.bad ? 'banner error' : 'banner ok'} role={toast.bad ? 'alert' : 'status'}>{toast.msg}</div>}

        <main className="content" key={`${screen}:${site}:${screen === 'overview' ? tick : 0}`}>
          {loading ? <p className="muted">Loading…</p>
            : needsSite ? (
              <div className="empty">
                <h2>No sites yet</h2>
                <p className="muted">Type your website's address and the setup assistant does the rest.</p>
                <button className="btn primary" onClick={() => setScreen('setup')}>Start setup</button>
              </div>
            )
            : screen === 'setup' ? <Setup key={adding ? 'new' : site} site={adding ? '' : site} adding={adding}
                onSite={(n) => { void refresh().then(() => { setAdding(false); setSite(n); }); }}
                onAdd={() => setAdding(true)} onCancelAdd={() => setAdding(false)}
                onRemoved={() => { setSite(''); void refresh(); }} notify={notify} onError={onError} />
            : screen === 'launch' ? <Launch site={site} onSite={(n) => { setSite(n); void refresh(); }} notify={notify} onError={onError} inspect={inspect} />
            : screen === 'overview' ? <Overview site={site} go={setScreen} onError={onError} />
            : screen === 'audit' ? <Audit site={site} notify={notify} onError={onError} inspect={inspect} />
            : screen === 'speed' ? <Speed site={site} notify={notify} onError={onError} inspect={inspect} />
            : screen === 'keywords' ? <Keywords site={site} onError={onError} inspect={inspect} />
            : screen === 'traffic' ? <Traffic site={site} notify={notify} onError={onError} inspect={inspect} />
            : screen === 'backlinks' ? <Backlinks site={site} notify={notify} onError={onError} inspect={inspect} />
            : screen === 'ai' ? <AiVisibility site={site} notify={notify} onError={onError} />
            : screen === 'marketing' ? <Marketing site={site} notify={notify} onError={onError} go={(s) => setScreen(s as Screen)} />
            : screen === 'inspect' ? <Inspector site={site} initialUrl={inspectUrl} onError={onError} />
            : screen === 'reports' ? <Reports site={site} onError={onError} />
            : screen === 'prospects' ? <Prospects notify={notify} onError={onError} />
            : screen === 'clients' ? <ClientAudits notify={notify} onError={onError} />
            : screen === 'approvals' ? (error && pending.length === 0 ? <p className="muted">Could not load the queue (see the message above).</p>
              : <><h1>Approvals</h1><Approvals proposals={pending} sites={sites} notify={notify} onError={onError} /></>)
            : screen === 'addons' ? <Addons notify={notify} onError={onError} />
            : screen === 'system' ? <System notify={notify} onError={onError} />
            : <><h1>History</h1><History notify={notify} onError={onError} /></>}
        </main>
      </div>
    </div>
    </JobsProvider>
  );
}
