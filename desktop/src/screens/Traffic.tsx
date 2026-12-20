import { useCallback, useEffect, useState } from 'react';
import { trafficApi, type BrandPeriod, type TrafficReport } from '../api';
import { day, errText, path } from '../util';

const signed = (v: number | null | undefined) => (v === null || v === undefined ? '–' : `${v > 0 ? '+' : ''}${Math.round(v * 100)}%`);
const ACTION_CLASS: Record<string, string> = { Refresh: 'medium', Retarget: 'medium', 'Rewrite title': 'low', 'Internal links': 'low', 'Consolidate or retire': 'high', 'Protect your name': 'high' };

/** Search Console, read for meaning: is traffic dropping and why, which pages decay, which titles underperform, brand vs new people. */
export default function Traffic({ site, notify, onError, inspect }: {
  site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void; inspect: (url: string) => void;
}) {
  const [r, setR] = useState<TrafficReport | null>(null);
  const load = useCallback(() => trafficApi.report(site).then(setR).catch((e) => onError(errText(e))), [site, onError]);
  useEffect(() => { void load(); }, [load]);
  if (!r) return <p className="muted">Loading…</p>;
  const noData = r.alerts.end === null;

  return (
    <>
      <div className="page-head"><div>
        <h1>Traffic</h1>
        <p className="muted small">What your Google numbers mean{r.alerts.end ? `, with data until ${day(r.alerts.end)}` : ''}. Search Console runs about 3 days behind.</p>
      </div></div>

      {noData ? (
        <section className="panel"><p className="muted">No Search Console data yet. Connect it on the Setup screen; a new site gets data a few days after Google starts showing it.</p></section>
      ) : (
        <>
          <section className={r.alerts.all_clear ? 'panel traffic-alerts ok' : 'panel traffic-alerts'}>
            <h2>{r.alerts.all_clear ? (r.drop.found ? 'No new alerts' : 'All clear') : `${r.alerts.alerts.length} alert${r.alerts.alerts.length === 1 ? '' : 's'}`}</h2>
            {r.alerts.all_clear
              ? <p className="muted small">{r.drop.found
                  ? 'Nothing new in the last two weeks, but clicks are still below where they were before the drop shown below.'
                  : 'No drop worth your time: week-over-week, level shifts, bad days and vanished pages are all checked every night.'}</p>
              : <ul className="alert-list">{r.alerts.alerts.map((a, i) => (
                  <li key={i} className={a.severity}><span className={`pill ${a.severity}`}>{a.severity}</span> {a.message}</li>
                ))}</ul>}
          </section>

          {r.drop.found && r.drop.causes && <DropPanel d={r.drop} inspect={inspect} />}

          <section className="panel table-panel">
            <div className="table-head"><div>
              <h2>Pages losing clicks</h2>
              <div className="muted small">Last 28 days against each page's best 28 days, ranked by clicks lost. One action each, chosen by what moved first.</div>
            </div></div>
            {r.decay.pages.length === 0 ? <p className="muted pad">{r.decay.note ?? 'No page has lost 20% or more of its clicks.'}</p> : (
              <div className="scroll-x"><table className="data">
                <thead><tr><th>Page</th><th className="num">Clicks (best → now)</th><th className="num">Position</th><th>Action</th></tr></thead>
                <tbody>{r.decay.pages.slice(0, 25).map((p) => (
                  <tr key={p.page}>
                    <td className="url-cell"><button className="linklike" onClick={() => inspect(p.page)}>{path(p.page)}</button>
                      <div className="small muted">{p.why}</div></td>
                    <td className="num">{p.clicks_peak} → {p.clicks_now} <span className="muted small">({signed(-p.drop)})</span></td>
                    <td className="num">{p.position_peak ?? '–'} → {p.position_now ?? '–'}</td>
                    <td><span className={`pill ${ACTION_CLASS[p.action] ?? "low"}`}>{p.action}</span></td>
                  </tr>
                ))}</tbody>
              </table></div>
            )}
            {(r.decay.not_shown?.length ?? 0) > 0 && (
              <details className="guide pad"><summary>{r.decay.not_shown!.length} indexable page(s) Google did not show once in 28 days</summary>
                <p className="small muted">{r.decay.not_shown_note}</p>
                <ul className="urls">{r.decay.not_shown!.slice(0, 40).map((u) => <li key={u}>{path(u)}</li>)}</ul>
              </details>
            )}
          </section>

          <section className="panel table-panel">
            <div className="table-head"><div>
              <h2>Titles that get too few clicks</h2>
              <div className="muted small">Steady position, but fewer clicks than results at that position usually get (your own click rates where you have enough data). Brand searches left out.</div>
            </div></div>
            {r.ctr.pages.length === 0 ? <p className="muted pad">{r.ctr.note ?? 'No clear title problems: click rates match the positions.'}</p> : (
              <div className="scroll-x"><table className="data">
                <thead><tr><th>Page</th><th>Searches</th><th className="num">Missed clicks / month</th></tr></thead>
                <tbody>{r.ctr.pages.map((p) => (
                  <tr key={p.page}><td className="url-cell"><button className="linklike" onClick={() => inspect(p.page)}>{path(p.page)}</button></td>
                    <td className="small">{p.searches.join(', ')}</td><td className="num">{p.missed_clicks}</td></tr>
                ))}</tbody>
              </table>
              <p className="muted small pad">Ask Claude to propose new titles and descriptions for these pages; they wait in Approvals.</p></div>
            )}
          </section>

          {(r.events?.length ?? 0) > 0 && (
            <section className="panel">
              <h2>Outside events <span className="muted small">last 4 months</span></h2>
              <p className="muted small">Things that move Google numbers without any change on your site, and your own published changes. Read drops and rises next to these dates.</p>
              <ul className="events">{r.events!.map((e, i) => (
                <li key={i} className={e.kind}><span className="muted small">{day(e.date)}{e.end && e.end !== e.date ? `–${day(e.end)}` : e.end === null && e.kind !== 'change' ? ' → now' : ''}</span> {e.label}</li>
              ))}</ul>
            </section>
          )}

          <BrandPanel site={site} b={r.brand} notify={notify} onError={onError} reload={load} />
          <QueryTypes q={r.query_types} />
        </>
      )}
    </>
  );
}

function DropPanel({ d, inspect }: { d: TrafficReport['drop']; inspect: (url: string) => void }) {
  return (
    <section className="panel">
      <h2>Why clicks dropped since {d.break && day(d.break)}</h2>
      <p className="muted small">
        Clicks {d.before!.clicks.toLocaleString()} → {d.after!.clicks.toLocaleString()} ({signed(d.clicks_change)}),
        impressions {d.before!.impressions.toLocaleString()} → {d.after!.impressions.toLocaleString()} ({signed(d.impressions_change)}),
        average position {d.before!.position ?? '–'} → {d.after!.position ?? '–'}. Equal windows before and after the break.
      </p>
      <ul className="launch-items">
        {d.causes!.map((c) => (
          <li key={c.key} className="launch-item">
            <span className={`step-mark ${c.fits ? 'warn' : ''}`} aria-label={c.fits ? 'fits' : 'does not fit'}>{c.fits ? '!' : '–'}</span>
            <div className="step-body">
              <div className="step-head"><strong className={c.fits ? undefined : 'muted'}>{c.title}</strong>
                <span className={`step-pill ${c.fits ? 'warn' : ''}`}>{c.fits ? 'fits the data' : 'does not fit'}</span></div>
              <p className="muted small">{c.evidence}</p>
              {c.fits && <p className="small">{c.action}</p>}
            </div>
          </li>
        ))}
      </ul>
      {(d.outside_events?.length ?? 0) > 0 && (
        <p className="small"><strong>Around that date:</strong> {d.outside_events!.map((e) => e.label).join('; ')}.</p>
      )}
      {(d.pages?.length ?? 0) > 0 && (
        <div className="two-col" style={{ marginTop: 12 }}>
          <div><div className="label">Pages that lost most</div>
            <ul className="urls">{d.pages!.slice(0, 8).map((p) => (
              <li key={p.page}><button className="linklike" onClick={() => inspect(p.page)}>{path(p.page)}</button>{' '}
                <span className="muted small">{p.clicks_before} → {p.clicks_after}</span></li>))}</ul></div>
          <div><div className="label">Searches that lost most</div>
            <ul className="urls">{d.queries!.slice(0, 8).map((q) => (
              <li key={q.query}>{q.query} <span className="muted small">{q.clicks_before} → {q.clicks_after}, pos {q.position_before ?? '–'} → {q.position_after ?? '–'}</span></li>))}</ul></div>
        </div>
      )}
    </section>
  );
}

function BrandPanel({ site, b, notify, onError, reload }: {
  site: string; b: TrafficReport['brand']; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void; reload: () => Promise<void>;
}) {
  const [terms, setTerms] = useState((b.terms ?? []).join(', '));
  const [busy, setBusy] = useState(false);
  if (!b.current) return null;
  const save = async () => {
    setBusy(true);
    try { await trafficApi.setBrand(site, terms.split(',').map((t) => t.trim()).filter(Boolean)); await reload(); notify('Brand terms saved.'); }
    catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const row = (label: string, p: BrandPeriod) => (
    <tr key={label}><td>{label}</td><td className="num">{p.brand.clicks.toLocaleString()}</td><td className="num">{p.non_brand.clicks.toLocaleString()}</td>
      <td className="num">{p.not_reported_clicks.toLocaleString()}</td><td className="num">{p.total_clicks.toLocaleString()}</td></tr>
  );
  return (
    <section className="panel">
      <h2>People who know you vs new people</h2>
      <p className="muted small">Brand searches come from people who already know the business; growth there is demand, not SEO.
        "Not reported" are clicks Google gives no search for, so the brand share is a minimum.</p>
      <div className="scroll-x"><table className="data">
        <thead><tr><th>Period</th><th className="num">Brand</th><th className="num">Non-brand</th><th className="num">Not reported</th><th className="num">Total</th></tr></thead>
        <tbody>{row(`Last ${b.days} days`, b.current)}{row(`${b.days} days before`, b.previous!)}</tbody>
      </table></div>
      {b.verdict && <p className="small"><strong>{b.verdict}</strong></p>}
      <form className="launch-form" onSubmit={(e) => { e.preventDefault(); void save(); }}>
        <label><span className="label">Brand terms {b.terms_automatic ? '(automatic: change them if they are wrong)' : ''}</span>
          <input value={terms} onChange={(e) => setTerms(e.target.value)} placeholder="northwind, north wind, re:\bnw\b" /></label>
        <button className="btn" disabled={busy}>Save</button>
      </form>
      {(b.suggested_terms?.length ?? 0) > 0 && <p className="muted small">Searches that look like your brand (typos): {b.suggested_terms!.join(', ')}</p>}
    </section>
  );
}

function QueryTypes({ q }: { q: TrafficReport['query_types'] }) {
  if (q.months.length === 0) return null;
  const shown = q.types.filter((t) => q.months.some((m) => (m.share[t.key] ?? 0) > 0));
  return (
    <section className="panel table-panel">
      <div className="table-head"><div>
        <h2>How people search for you</h2>
        <div className="muted small">Share of impressions by kind of search, per month. Assistant-style searches grow as people search the way they talk to AI. {q.note}</div>
      </div></div>
      <div className="scroll-x"><table className="data">
        <thead><tr><th>Kind</th>{q.months.map((m) => <th key={m.month} className="num">{m.month}</th>)}</tr></thead>
        <tbody>{shown.map((t) => (
          <tr key={t.key}><td>{t.label}{t.examples.length > 0 && <div className="muted small">e.g. {t.examples.join(' · ')}</div>}</td>
            {q.months.map((m) => <td key={m.month} className="num">{m.share[t.key] ? `${(m.share[t.key] * 100).toFixed(1)}%` : '–'}</td>)}</tr>
        ))}</tbody>
      </table></div>
    </section>
  );
}
