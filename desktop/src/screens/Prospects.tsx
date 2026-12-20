import { useCallback, useEffect, useState } from 'react';
import { download, prospectApi, type Agency, type ProspectRow, type ProspectSnap } from '../api';
import { errText, when } from '../util';
import { JobProgress, useJob, useJobs } from '../jobs';

const STATUS_LABEL: Record<string, string> = { ok: 'OK', warning: 'Worth fixing', critical: 'Fix first', unverified: 'Could not check' };
const SERVICE_LABEL: Record<string, string> = { web_design: 'Web design', seo: 'SEO', speed: 'Speed', tracking: 'Tracking / analytics' };

/** Prospect Snapshot: a possible client's site in, three fixes, a report and honest email drafts out. Nothing is sent. */
export default function Prospects({ notify, onError }: { notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [rows, setRows] = useState<ProspectRow[] | null>(null);
  const [agency, setAgency] = useState<Agency | null>(null);
  const [statuses, setStatuses] = useState<string[]>([]);
  const [current, setCurrent] = useState<ProspectSnap | null>(null);
  const [form, setForm] = useState({ url: '', name: '', city: '', speed: true });
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try { const r = await prospectApi.list(); setRows(r.prospects); setAgency(r.agency); setStatuses(r.statuses); }
    catch (e) { onError(errText(e)); }
  }, [onError]);
  useEffect(() => { void load(); }, [load]);
  const open = async (id: number) => { try { setCurrent(await prospectApi.get(id)); } catch (e) { onError(errText(e)); } };

  // Each check runs in the engine (it carries on while other screens are open). The one started here opens when done.
  const jobs = useJobs();
  const [started, setStarted] = useState('');
  useJob('prospect', started, (j) => { void load(); const id = (j.result as { id?: number } | null)?.id; if (id) void open(id); });
  const checking = jobs.jobs.filter((j) => j.kind === 'prospect' && j.running);
  const before = checking.length;
  useEffect(() => { if (before === 0) void load(); }, [before, load]);

  const run = async () => {
    setBusy(true);
    try {
      const r = await prospectApi.start(form.url, form.name, form.city, form.speed);
      setStarted(r.job.key);
      await jobs.refresh();
      notify('Checking in the background. You can start another check or open other screens.');
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const setStatus = async (id: number, status: string) => {
    try { await prospectApi.status(id, status); await load(); if (current?.id === id) setCurrent({ ...current, status }); }
    catch (e) { onError(errText(e)); }
  };

  if (!rows || !agency) return <p className="muted">Loading…</p>;
  const missingProfile = !agency.name || !agency.sender;

  return (
    <>
      <div className="page-head"><div>
        <h1>Prospects</h1>
        <p className="muted small">Check a possible client's website: three fixes they can verify in a minute, a one-page report, and email drafts you send yourself.</p>
      </div></div>

      <AgencyPanel agency={agency} open={missingProfile} onSaved={(a) => { setAgency(a); notify('Agency details saved.'); }} onError={onError} />

      <section className="panel">
        <h2>Check a website</h2>
        <form className="launch-form" onSubmit={(e) => { e.preventDefault(); void run(); }}>
          <label><span className="label">Their website</span>
            <input value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} placeholder="rosiesbakery.co.uk" inputMode="url" autoComplete="off" /></label>
          <label><span className="label">Contact name (optional)</span>
            <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Rosie Smith" autoComplete="off" /></label>
          <label><span className="label">City (optional)</span>
            <input value={form.city} onChange={(e) => setForm({ ...form, city: e.target.value })} placeholder="Leeds" autoComplete="off" /></label>
          <label className="check"><input type="checkbox" checked={form.speed} onChange={(e) => setForm({ ...form, speed: e.target.checked })} /> Phone speed test (+30 s)</label>
          <button className="btn primary" disabled={!form.url.trim() || busy}>{busy ? 'Starting…' : 'Check'}</button>
        </form>
        <p className="muted small">Reads up to 30 public pages, politely (their robots.txt is obeyed). Only check businesses you intend to contact.</p>
        {checking.map((j) => <div key={j.id} className="job-row"><strong className="small">{j.key}</strong><JobProgress job={j} /></div>)}
      </section>

      {current && <Result s={current} statuses={statuses} setStatus={setStatus} onError={onError} />}

      <section className="panel table-panel">
        <div className="table-head"><h2>Your prospects</h2></div>
        {rows.length === 0 ? <p className="muted pad">None yet.</p> : (
          <div className="scroll-x"><table className="data">
            <thead><tr><th>Site</th><th>First fix</th><th>Checked</th><th>Status</th></tr></thead>
            <tbody>{rows.map((r) => (
              <tr key={r.id}>
                <td><button className="linklike" onClick={() => void open(r.id)}>{r.domain}</button>{r.name && <div className="muted small">{r.name}</div>}</td>
                <td className="small">{r.top[0] ?? '–'}</td>
                <td className="small">{when(r.created_at)}</td>
                <td><select value={r.status} aria-label={`Status of ${r.domain}`} onChange={(e) => void setStatus(r.id, e.target.value)}>
                  {statuses.map((s) => <option key={s} value={s}>{s}</option>)}</select></td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>
    </>
  );
}

function AgencyPanel({ agency, open, onSaved, onError }: { agency: Agency; open: boolean; onSaved: (a: Agency) => void; onError: (m: string) => void }) {
  const [a, setA] = useState(agency);
  const field = (k: keyof Agency, label: string, ph: string) => (
    <label><span className="label">{label}</span><input value={a[k] as string} placeholder={ph} onChange={(e) => setA({ ...a, [k]: e.target.value })} autoComplete="off" /></label>
  );
  const toggle = (svc: string) => setA({ ...a, services: a.services.includes(svc) ? a.services.filter((x) => x !== svc) : [...a.services, svc] });
  return (
    <details className="panel agency-panel" open={open}>
      <summary><strong>Your agency details</strong> <span className="muted small">{agency.name ? `${agency.name} · ${agency.sender}` : 'used in reports and email signatures: fill these in first'}</span></summary>
      <form className="launch-form" onSubmit={async (e) => { e.preventDefault(); try { onSaved(await prospectApi.agency(a)); } catch (err) { onError(errText(err)); } }}>
        {field('name', 'Agency name', 'Northwind Studio')}{field('sender', 'Your name', 'Sam')}{field('email', 'Email', 'sam@…')}
        {field('website', 'Website', 'northwind.studio')}{field('phone', 'Phone', '')}{field('address', 'Business address', 'for the email footer')}
        <fieldset className="services"><legend className="label">Services you sell (other findings are left out)</legend>
          {Object.entries(SERVICE_LABEL).map(([k, v]) => (
            <label key={k} className="check"><input type="checkbox" checked={a.services.includes(k)} onChange={() => toggle(k)} /> {v}</label>
          ))}</fieldset>
        <button className="btn">Save</button>
      </form>
    </details>
  );
}

function Copy({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  return <button className="btn" onClick={() => { void navigator.clipboard?.writeText(text).then(() => { setDone(true); setTimeout(() => setDone(false), 2000); }); }}>{done ? 'Copied' : label}</button>;
}

function Result({ s, statuses, setStatus, onError }: { s: ProspectSnap; statuses: string[]; setStatus: (id: number, st: string) => Promise<void>; onError: (m: string) => void }) {
  const em = s.emails;
  return (
    <>
      <section className="panel">
        <div className="table-head"><div>
          <h2>{s.name ? `${s.name}: ` : ''}{s.domain}</h2>
          <div className="muted small">{s.pages_checked} pages read · {s.checked_on ?? s.checked_at.slice(0, 10)}</div>
        </div>
        <div className="row-gap">
          <button className="btn" onClick={() => void download(`/prospects/${s.id}/report`, `${s.domain}-check.html`).catch((e) => onError(errText(e)))}>Report (HTML)</button>
          {s.pdf_path && <button className="btn" onClick={() => void download(`/prospects/${s.id}/report?pdf=true`, `${s.domain}-check.pdf`).catch((e) => onError(errText(e)))}>PDF</button>}
          {s.status && <select value={s.status} aria-label="Status" onChange={(e) => void setStatus(s.id, e.target.value)}>
            {statuses.map((x) => <option key={x} value={x}>{x}</option>)}</select>}
        </div></div>
        <h3 className="label">The three things worth mentioning</h3>
        <ol className="prospect-top">{s.top.map((t) => (
          <li key={t.code}><strong>{t.title}</strong><div className="small">{t.why}</div><div className="muted small">How they can check: {t.check}</div></li>
        ))}{s.top.length === 0 && <li>Nothing urgent found: a good site. A short, honest note still works.</li>}</ol>
        <div className="prospect-areas">{s.sections.map((x) => (
          <div key={x.key} className={`area ${x.status}`}><span className="label">{x.label}</span><strong>{STATUS_LABEL[x.status]}</strong><span className="small muted">{x.note}</span></div>
        ))}</div>
        <details className="guide"><summary>What this check could not see</summary><ul>{s.not_checked.map((n) => <li key={n} className="small">{n}</li>)}</ul></details>
      </section>

      <section className="panel">
        <h2>Emails to send yourself</h2>
        <p className="muted small">{em.note}</p>
        {em.checks.map((c) => <div key={c} className="warn-text">{c}</div>)}
        <div className="two-col">
          <div>
            <div className="label">1. First email ({em.first.words} words, no link)</div>
            <div className="small"><strong>Subject:</strong> {em.first.subject}</div>
            <pre className="email">{em.first.body}</pre>
            <Copy text={`Subject: ${em.first.subject}\n\n${em.first.body}`} label="Copy first email" />
          </div>
          <div>
            <div className="label">2. Only if they reply yes (attach the report)</div>
            <div className="small"><strong>Subject:</strong> {em.follow_up.subject}</div>
            <pre className="email">{em.follow_up.body}</pre>
            <Copy text={`Subject: ${em.follow_up.subject}\n\n${em.follow_up.body}`} label="Copy follow-up" />
          </div>
        </div>
        <div className="label" style={{ marginTop: 12 }}>Phone opener</div>
        <p className="small">{em.phone}</p>
        <p className="muted small">{em.legal}</p>
      </section>
    </>
  );
}
