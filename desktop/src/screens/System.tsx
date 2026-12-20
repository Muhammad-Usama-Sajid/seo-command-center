import { useCallback, useEffect, useState } from 'react';
import { systemApi, type SiteWatch, type SystemHealth } from '../api';
import { Badge } from '../charts';
import { bytes, errText, when } from '../util';

const STATUS = { ok: 'good', partial: 'warn', failed: 'bad', running: null } as const;
const STATUS_TEXT = { ok: 'OK', partial: 'Some problems', failed: 'Failed', running: 'Running…' };
const TRIGGER = { schedule: 'Scheduled', catch_up: 'Catch-up', manual: 'By hand' } as Record<string, string>;

export default function System({ notify, onError }: { notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [h, setH] = useState<SystemHealth | null>(null);
  const load = useCallback(() => systemApi.health().then(setH).catch((e) => onError(errText(e))), [onError]);
  useEffect(() => { void load(); }, [load]);
  // While a run is going, refresh every 5 s.
  useEffect(() => {
    if (!h?.running) return;
    const t = setInterval(() => void load(), 5000);
    return () => clearInterval(t);
  }, [h?.running, load]);

  const run = async () => {
    try { await systemApi.run(); notify('Nightly job started. This page updates when it finishes.'); setTimeout(() => void load(), 800); }
    catch (e) { onError(errText(e)); }
  };
  const setNotifications = async (on: boolean) => {
    try { await systemApi.setNotifications(on); notify(on ? 'Notifications on.' : 'Notifications off.'); await load(); }
    catch (e) { onError(errText(e)); }
  };
  const testNotification = async () => {
    try {
      const r = await systemApi.testNotification();
      notify(r.sent ? 'Test notification sent. Check the corner of your screen.'
        : 'Windows did not show it. Check Settings → System → Notifications.', !r.sent);
    } catch (e) { onError(errText(e)); }
  };
  const backup = async () => {
    try { const r = await systemApi.backup(); notify(`Backup saved: ${r.file}`); await load(); } catch (e) { onError(errText(e)); }
  };

  if (!h) return <p className="muted">Loading…</p>;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>System</h1>
          <p className="muted small">The unattended work: nightly crawl and audit, Search Console, speed tests, scheduled publishing, results, backups.</p>
        </div>
        <div className="actions">
          <button className="btn" onClick={() => void backup()}>Back up now</button>
          <button className="btn primary" disabled={h.running} onClick={() => void run()}>{h.running ? 'Running…' : 'Run nightly job now'}</button>
        </div>
      </div>

      {h.warnings.length > 0 && (
        <section className="panel">
          <h2>Needs attention</h2>
          <ul className="findings">{h.warnings.map((w) => <li key={w}><Badge status="warn">Check</Badge> {w}</li>)}</ul>
        </section>
      )}

      <div className="grid">
        <section className="panel">
          <h2>Schedule</h2>
          <dl className="kv">
            <div><dt>Windows task</dt><dd>{h.task.installed ? <>Installed{h.task.next_run_time ? `, next run ${h.task.next_run_time}` : ''}</>
              : h.task.installed === false ? <>Not installed. Run <code>seo jobs install --yes</code> to run every night at 3 am.</> : 'Unknown'}</dd></div>
            <div><dt>Catch-up</dt><dd>When the app opens and the last run is over a day old, it runs in the background.</dd></div>
            <div><dt>Notifications</dt><dd>
              <label className="check-row">
                <input type="checkbox" checked={h.notifications} onChange={(e) => void setNotifications(e.target.checked)} />
                After unattended runs, tell me when changes wait for approval, serious issues appear or something fails
              </label>
              <button className="btn ghost small-btn" onClick={() => void testNotification()}>Send a test</button>
            </dd></div>
            <div><dt>Search Console</dt><dd>{h.gsc_connected ? `Connected ${when(h.gsc_connected_at)}` : 'Not connected'}</dd></div>
            <div><dt>Database</dt><dd><code className="wrap-code">{h.database}</code></dd></div>
          </dl>
        </section>
        <section className="panel">
          <h2>Sites</h2>
          {h.sites.length === 0 ? <p className="muted">No sites yet.</p> : (
            <div className="scroll-x"><table className="data">
              <thead><tr><th>Site</th><th>Last crawl</th><th>Search Console data until</th><th>Online, certificate, domain</th></tr></thead>
              <tbody>{h.sites.map((s) => (
                <tr key={s.name}><td>{s.name}</td><td className="small">{when(s.last_crawl)}</td>
                  <td className="small">{s.gsc_data_until ?? (s.gsc_property ? 'no data yet' : 'not linked')}</td>
                  <td className="small"><WatchCell w={s.site_watch} /></td></tr>
              ))}</tbody>
            </table></div>
          )}
        </section>
      </div>

      <section className="panel table-panel">
        <div className="table-head"><h2>Recent runs</h2></div>
        {h.runs.length === 0 ? <p className="muted pad">No runs yet.</p> : (
          <div className="scroll-x">
            <table className="data">
              <thead><tr><th>Started</th><th>How</th><th>Result</th><th className="num">Published</th><th className="num">Measured</th><th>Problems</th></tr></thead>
              <tbody>{h.runs.map((r) => (
                <tr key={r.id}>
                  <td className="small">{when(r.started_at)}</td>
                  <td className="small">{TRIGGER[r.trigger] ?? r.trigger}</td>
                  <td>{r.status === 'running' ? <span className="muted">Running…</span> : <Badge status={STATUS[r.status]}>{STATUS_TEXT[r.status]}</Badge>}</td>
                  <td className="num">{r.published}</td><td className="num">{r.measured}</td>
                  <td className="small">{r.error ?? (Object.entries(r.errors).map(([site, e]) =>
                    `${site}: ${Object.entries(e).map(([k, v]) => `${k.replace('_error', '')} (${v.slice(0, 80)})`).join(', ')}`).join('; ') || '–')}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>

      <section className="panel">
        <h2>Backups <span className="muted small">last {h.backups.length}, newest first</span></h2>
        {h.backups.length === 0 ? <p className="muted small">None yet. Each nightly run makes one; the last 14 are kept.</p> : (
          <ul className="urls">{h.backups.slice(0, 5).map((b) => <li key={b.file}><code>{b.file}</code> <span className="muted small">{bytes(b.size)} · {when(b.at)}</span></li>)}</ul>
        )}
        <p className="muted small">To restore: close the app, then copy a backup over the database file shown above.</p>
      </section>

      <MoveToPc onError={onError} />
    </>
  );
}

/** Move everything to another PC: one zip on the Desktop; on the other PC, unzip and double-click the installer. */
function MoveToPc({ onError }: { onError: (m: string) => void }) {
  const [keys, setKeys] = useState(true);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<{ path: string; bytes: number; sites: string[]; keys: string[] } | null>(null);
  const make = async () => {
    setBusy(true);
    try { setRes(await systemApi.movePackage(keys)); } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  return (
    <section className="panel">
      <h2>Move to another PC</h2>
      <p className="small">Makes one zip with the program, all your sites, reports and screenshots. On the other PC: copy the
        zip there, unzip it into your user folder, open the <code>SEO-Command-Center</code> folder and double-click
        <strong> Install on this PC</strong>. It installs everything it needs and opens the app with your sites.</p>
      <label className="check small">
        <input type="checkbox" checked={keys} onChange={(e) => setKeys(e.target.checked)} />
        {' '}Include saved keys (Google connection file, add-on API keys, WordPress passwords)
      </label>
      {keys && <p className="muted small">The zip then holds those keys: keep it private and delete it once the other PC works.</p>}
      <button className="btn primary" disabled={busy} onClick={() => void make()}>{busy ? 'Packing (about a minute)…' : 'Make the move package'}</button>
      {res && <p className="small" role="status">Saved: <code>{res.path}</code> ({bytes(res.bytes)}) · {res.sites.length} site(s),
        {' '}{res.keys.length} saved key(s).</p>}
    </section>
  );
}

function WatchCell({ w }: { w?: SiteWatch | null }) {
  if (!w || !w.checked_at) return <span className="muted">Checked nightly once the site is live.</span>;
  const soon = (days?: number | null, limit = 30) => days !== null && days !== undefined && days <= limit;
  return (
    <div className="watch-cell">
      <div>{w.homepage?.ok ? <Badge status="good">Online</Badge> : <Badge status="bad">{w.homepage?.error ?? 'Down'}</Badge>}</div>
      {w.certificate && <div>{w.certificate.ok ? <span className={soon(w.certificate.days_left, 14) ? 'warn-text' : undefined}>Certificate until {w.certificate.expires}</span>
        : <span className="warn-text">{w.certificate.error}</span>}</div>}
      {w.domain && <div>{w.domain.ok ? (w.domain.expires ? <span className={soon(w.domain.days_left) ? 'warn-text' : undefined}>{w.domain.name} until {w.domain.expires}</span>
        : <span className="muted">{w.domain.name}: expiry not public</span>) : <span className="muted">{w.domain.name}: {w.domain.error}</span>}</div>}
      <div className="muted">checked {when(w.checked_at)}</div>
    </div>
  );
}
