import { useCallback, useEffect, useState } from 'react';
import { api, type Proposal } from '../api';
import { errText, path, when } from '../util';
import { describe } from './Approvals';

const VERDICT: Record<string, string> = { worked: 'Worked', worse: 'Worse', 'no clear effect': 'No clear effect', 'too little data': 'Too little data' };

// Before/after Search Console numbers for a published change, once enough days have passed.
function Results({ p }: { p: Proposal }) {
  if (p.status !== 'published' && p.status !== 'measured') return null;
  const windows = Object.entries(p.results ?? {}).sort((a, b) => Number(a[0]) - Number(b[0]));
  if (windows.length === 0) {
    return <div className="results muted">Result: measured 14, 30 and 90 days after publishing, from Search Console.</div>;
  }
  const pos = (v: number | null) => (v === null ? '–' : v.toFixed(1));
  return (
    <div className="results">
      {windows.map(([days, r]) => (
        <div key={days} className={r.enough_data ? undefined : 'muted'}>
          <strong>{days} days:</strong> clicks {r.before.clicks} → {r.after.clicks}, impressions {r.before.impressions} → {r.after.impressions},
          {' '}position {pos(r.before.avg_position)} → {pos(r.after.avg_position)}
          {!r.enough_data && ' (not enough data yet)'}
          {r.verdict && r.verdict !== 'no comparison' && (
            <span className={r.verdict === 'worse' ? 'warn-text' : undefined}>
              {' '}· <strong>{VERDICT[r.verdict] ?? r.verdict}</strong>{r.verdict_note ? `: ${r.verdict_note}` : ''}
            </span>
          )}
        </div>
      ))}
      <div className="muted">Same number of days before and after. The verdict compares the page with your untouched pages over the same days, so seasons and Google updates cancel out.</div>
    </div>
  );
}

// The change's receipt: published -> on the live page -> crawled by Google -> result.
function Receipt({ p }: { p: Proposal }) {
  if (!p.receipt) return null;
  return (
    <ol className="receipt" aria-label="Proof trail">
      {p.receipt.map((s) => (
        <li key={s.step} className={s.done ? 'done' : ''} title={s.note ?? undefined}>
          <span aria-hidden>{s.done ? '✓' : '○'}</span> {s.step}{s.done && s.at ? ` ${when(s.at)}` : ''}
          {!s.done && s.note && <div className="muted small">{s.note}</div>}
        </li>
      ))}
    </ol>
  );
}

// --------------------------------------------------------------------------- history

export default function History({ notify, onError }: { notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [rows, setRows] = useState<Proposal[] | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const load = useCallback(async () => {
    try { setRows((await api.proposals('all')).proposals.filter((p) => p.status !== 'pending')); }
    catch (e) { onError(errText(e)); }
  }, [onError]);
  useEffect(() => { void load(); }, [load]);

  const act = async (id: number, fn: () => Promise<unknown>, msg: string) => {
    setBusy(id);
    try { await fn(); notify(msg); await load(); } catch (e) { onError(errText(e)); } finally { setBusy(null); }
  };

  if (!rows) return <p className="muted">Loading…</p>;
  if (rows.length === 0) return <div className="empty"><h2>No decisions yet</h2><p className="muted">Approved, rejected and published changes show up here.</p></div>;
  return (
    <table className="history">
      <thead><tr><th>#</th><th>Change</th><th>Page</th><th>Status</th><th>Last event</th><th /></tr></thead>
      <tbody>
        {rows.map((p) => {
          const ev = p.history.publish_events.at(-1);
          const dec = p.history.approvals.at(-1);
          return (
            <tr key={p.id}>
              <td>{p.id}</td>
              <td><span className={`pill ${p.risk}`}>{p.risk}</span> {p.label}<div className="muted small">{p.site}</div></td>
              <td className="url-cell"><span title={p.url}>{path(p.url)}</span><div className="small">{describe(p).slice(0, 80)}</div></td>
              <td><span className={`status ${p.status}`}>{p.status.replace('_', ' ')}</span>
                {p.status === 'published' && p.evidence?.live === false && (
                  <div className="not-live" title={p.evidence.live_note}>Not live yet: {p.evidence.live_note}</div>)}
                {dec?.reason && <div className="muted small">“{dec.reason}”</div>}</td>
              <td className="small">{ev ? <>{ev.action} {ev.ok ? 'ok' : 'failed'} · {when(ev.at)}<div className="muted">{ev.detail}</div></> : dec ? `${dec.decision} by ${dec.decided_by}` : ''}
                <Receipt p={p} />
                <Results p={p} /></td>
              <td>
                {p.status === 'approved' && <button className="btn primary" disabled={busy === p.id}
                  onClick={() => void act(p.id, () => api.publish(p.id), `#${p.id} published.`)}>Publish</button>}
                {(p.status === 'published' || p.status === 'measured') && <div className="row-gap">
                  <button className="btn" disabled={busy === p.id}
                    onClick={() => void act(p.id, async () => {
                      const r = await api.verify(p.id);
                      const live = r.receipt?.find((s) => s.step === 'on the live page');
                      if (live && !live.done) throw new Error(`#${p.id}: ${live.note ?? 'not on the live page yet'}`);
                    }, `#${p.id} is on the live page.`)}>Check live</button>
                  <button className="btn" disabled={busy === p.id}
                    onClick={() => { if (confirm(`Roll back #${p.id} on the live site?`)) void act(p.id, () => api.rollback(p.id), `#${p.id} rolled back.`); }}>Roll back</button>
                </div>}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
