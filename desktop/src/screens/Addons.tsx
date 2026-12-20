import { useCallback, useEffect, useState } from 'react';
import { addonsApi, type Addon } from '../api';
import { Badge } from '../charts';
import { errText } from '../util';

export default function Addons({ notify, onError }: { notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [list, setList] = useState<Addon[] | null>(null);
  const load = useCallback(() => addonsApi.list().then((r) => setList(r.addons)).catch((e) => onError(errText(e))), [onError]);
  useEffect(() => { void load(); }, [load]);

  if (!list) return <p className="muted">Loading…</p>;
  const monthly = list.reduce((s, a) => s + (a.active ? a.cap_usd : 0), 0);
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Add-ons</h1>
          <p className="muted small">Optional paid services. Each stays off until you connect its key <em>and</em> set a monthly cap above $0;
            the tool stops at the cap. Everything else works free without them.</p>
        </div>
        <div className="muted small">{monthly > 0 ? `Total caps: $${monthly.toFixed(2)} a month` : 'Nothing paid is active.'}</div>
      </div>
      {list.map((a) => <AddonCard key={a.id} a={a} setList={setList} notify={notify} onError={onError} />)}
    </>
  );
}

function AddonCard({ a, setList, notify, onError }: {
  a: Addon; setList: (l: Addon[]) => void; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void;
}) {
  const [key, setKey] = useState('');
  const [cap, setCap] = useState('');
  const [busy, setBusy] = useState(false);
  const act = async (fn: () => Promise<{ addons: Addon[] }>, ok: string) => {
    setBusy(true);
    try { setList((await fn()).addons); notify(ok); } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const test = async () => {
    setBusy(true);
    try { notify((await addonsApi.test(a.id)).message); } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const used = a.cap_usd > 0 ? Math.min(1, a.spent_usd / a.cap_usd) : 0;
  const s = a.settings;
  return (
    <section className="panel addon">
      <div className="addon-head">
        <div>
          <h2>{a.name} <span className="tag">{a.category}</span></h2>
          <div className="muted small">{a.billing}</div>
        </div>
        {a.active ? <Badge status="good">Active</Badge> : a.connected ? <Badge status="warn">Connected, cap $0 (off)</Badge>
          : <span className="muted small">Not connected</span>}
      </div>

      <div className="grid">
        <div>
          <h3 className="small-h">What it adds</h3>
          <ul className="plain-list">{a.adds.map((x) => <li key={x}>{x}</li>)}</ul>
        </div>
        <div>
          <h3 className="small-h">Free without it</h3>
          <ul className="plain-list muted">{a.free_without.map((x) => <li key={x}>{x}</li>)}</ul>
        </div>
      </div>

      {!a.connected ? (
        <form className="filters" onSubmit={(e) => { e.preventDefault(); void act(() => addonsApi.connect(a.id, key), 'Key saved in Windows Credential Manager. Set a cap to turn it on.').then(() => setKey('')); }}>
          <input type="password" autoComplete="off" placeholder={a.key_label} aria-label={a.key_label} value={key}
                 onChange={(e) => setKey(e.target.value)} required className="grow" />
          <button className="btn primary" disabled={busy}>Connect</button>
          <a className="btn ghost" href={a.signup} target="_blank" rel="noreferrer">Get a key</a>
        </form>
      ) : (
        <>
          <div className="addon-spend">
            <div>
              <strong>${a.spent_usd.toFixed(2)}</strong> <span className="muted small">spent in {a.month} of a ${a.cap_usd.toFixed(2)} cap</span>
              <div className="bar" role="meter" aria-valuemin={0} aria-valuemax={a.cap_usd} aria-valuenow={a.spent_usd}
                   aria-label="Spent this month"><span style={{ width: `${used * 100}%` }} /></div>
            </div>
            <form className="filters" onSubmit={(e) => {
              e.preventDefault();
              const usd = Number(cap);
              if (Number.isFinite(usd)) void act(() => addonsApi.cap(a.id, usd), usd > 0 ? `Cap set to $${usd.toFixed(2)} a month.` : 'Turned off (cap $0).').then(() => setCap(''));
            }}>
              <input type="number" min={0} max={500} step={0.5} placeholder={`Cap, e.g. ${a.suggested_cap}`} value={cap}
                     onChange={(e) => setCap(e.target.value)} aria-label="Monthly cap in dollars" />
              <button className="btn" disabled={busy}>Set cap</button>
              {a.cap_usd > 0 && <button type="button" className="btn ghost" disabled={busy}
                onClick={() => void act(() => addonsApi.cap(a.id, 0), 'Turned off (cap $0).')}>Turn off</button>}
            </form>
          </div>
          {s && a.models && (
            <div className="addon-settings">
              <label>Model{' '}
                <select value={s.model} onChange={(e) => void act(() => addonsApi.aiSettings({ model: e.target.value }), 'Model changed.')} disabled={busy}>
                  {a.models.map((m) => <option key={m.id} value={m.id}>{m.label}: up to ${m.per_check_usd.toFixed(3)} per check, ${m.per_draft_usd.toFixed(4)} per draft</option>)}
                </select>
              </label>
              <label className="check-row">
                <input type="checkbox" checked={s.drafts} disabled={busy}
                       onChange={(e) => void act(() => addonsApi.aiSettings({ drafts: e.target.checked }), e.target.checked ? 'Nightly drafts on.' : 'Nightly drafts off.')} />
                Draft new titles and descriptions nightly for pages with those issues (they wait in Approvals)
              </label>
              <label className="check-row">
                <input type="checkbox" checked={s.visibility_engines.includes('claude')} disabled={busy}
                       onChange={(e) => {
                         const eng = new Set(s.visibility_engines);
                         if (e.target.checked) eng.add('claude'); else eng.delete('claude');
                         void act(() => addonsApi.aiSettings({ visibility_engines: [...eng] }), 'Saved.');
                       }} />
                Run weekly AI-visibility checks with Claude
              </label>
              <p className="muted small">Costs shown are upper estimates; the tool charges the real cost against the cap.
                Haiku is about five times cheaper for checks; Opus writes the best drafts.</p>
            </div>
          )}
          <div className="actions">
            <button className="btn" disabled={busy} onClick={() => void test()}>Test the key</button>
            <button className="btn ghost" disabled={busy}
                    onClick={() => { if (confirm(`Remove the ${a.name} key from this computer?`)) void act(() => addonsApi.disconnect(a.id), 'Key removed.'); }}>
              Disconnect</button>
          </div>
        </>
      )}
    </section>
  );
}
