import { useCallback, useEffect, useState } from 'react';
import { businessApi, type BusinessFields, type BusinessProfile as Profile } from '../api';
import { errText, when } from '../util';

const SHORT: { key: keyof BusinessFields; label: string; hint: string }[] = [
  { key: 'one_liner', label: 'What you offer, in one sentence', hint: 'e.g. Made-to-measure suits for weddings in Leeds' },
  { key: 'customers', label: 'Who buys', hint: 'e.g. Grooms and wedding parties, 25–40' },
  { key: 'area', label: 'Area you serve', hint: 'e.g. Leeds and West Yorkshire, or "online, UK-wide"' },
  { key: 'proof', label: 'Proof you can show', hint: 'Real reviews, ratings, results or known clients' },
  { key: 'prices', label: 'Prices or packages (if public)', hint: 'e.g. From £650; three packages' },
  { key: 'voice', label: 'Tone of voice', hint: 'e.g. Warm, plain English, no jargon' },
  { key: 'competitors', label: 'Main competitors', hint: 'Names or websites' },
];

/** The business profile of one site: a few short fields the checks use, and the full document (the marketing
 *  skills' "Product Marketing Context") that Claude reads before writing copy, emails or proposals. */
export default function BusinessProfile({ site, notify, onError }: { site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [p, setP] = useState<Profile | null>(null);
  const [fields, setFields] = useState<Partial<BusinessFields>>({});
  const [doc, setDoc] = useState('');
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await businessApi.get(site);
      setP(r); setFields(r.fields); setDoc(r.document ?? '');
    } catch (e) { onError(errText(e)); }
  }, [site, onError]);
  useEffect(() => { void load(); }, [load]);

  const save = async () => {
    setBusy(true);
    try {
      const r = await businessApi.save(site, fields, doc);
      setP(r); notify('Business profile saved. The next audit and every review use it.');
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const draft = async () => {
    setBusy(true);
    try {
      const r = await businessApi.draft(site);
      setDoc(r.document); setOpen(true);
      notify('A first draft from your website is below: fill in the gaps, then save.');
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };

  if (!p) return null;
  const set = (k: keyof BusinessFields, v: string) => setFields((f) => ({ ...f, [k]: v }));
  const empty = !p.fields.kind && !p.fields.main_action && !p.document;
  return (
    <section className="panel business">
      <div className="table-head">
        <h2>Business profile</h2>
        <span className="muted small">{p.updated_at ? `Saved ${when(p.updated_at)}` : 'Not filled in yet'}</span>
      </div>
      <p className="muted small">
        What {p.base_url.replace(/^https?:\/\//, '').replace(/\/$/, '')} sells, to whom and what a visitor should do. The audit
        uses it (a blog is not told to add a booking button), and Claude reads it before writing copy, emails or proposals,
        including every skill on the Marketing screen. Stored on this PC; your website is not changed.
      </p>
      {empty && <p className="small"><strong>Start here:</strong> pick the two fields below, then "Draft from my website".</p>}
      <div className="biz-grid">
        <label>
          <span className="small">Kind of business</span>
          <select value={fields.kind ?? ''} onChange={(e) => set('kind', e.target.value)}>
            <option value="">Not set (guess from the pages)</option>
            {Object.entries(p.kinds).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label>
          <span className="small">What should a visitor do?</span>
          <select value={fields.main_action ?? ''} onChange={(e) => set('main_action', e.target.value)}>
            <option value="">Not set</option>
            {Object.entries(p.actions).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        {SHORT.map((f) => (
          <label key={f.key} className={f.key === 'one_liner' ? 'wide' : undefined}>
            <span className="small">{f.label}</span>
            <input value={fields[f.key] ?? ''} placeholder={f.hint} onChange={(e) => set(f.key, e.target.value)} />
          </label>
        ))}
      </div>
      <details open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
        <summary className="small">Full profile document {p.document ? '' : '(empty)'}: product, audience, competitors, objections, voice, proof, goals</summary>
        <textarea className="biz-doc" value={doc} onChange={(e) => setDoc(e.target.value)} rows={18} spellCheck
                  placeholder="Click 'Draft from my website' for a start, or run the business-profile skill on the Marketing screen" />
      </details>
      <div className="actions">
        <button className="btn primary" disabled={busy} onClick={() => void save()}>{busy ? 'Saving…' : 'Save profile'}</button>
        <button className="btn" disabled={busy} onClick={() => void draft()}>Draft from my website</button>
        <span className="muted small">Or let Claude interview you: Marketing screen, skill <em>business-profile</em>.</span>
      </div>
    </section>
  );
}
