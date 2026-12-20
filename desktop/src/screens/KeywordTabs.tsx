import { Fragment, useCallback, useEffect, useState } from 'react';
import { addonsApi, ideasApi, kwApi, paidApi, type PaidRanks, type BreakdownRow, type Cannibal, type IdeasResult, type KeywordGroup, type KwMetric,
  type Opportunities as OppData, type PaidBudget, type Tracked } from '../api';
import { Delta } from '../charts';
import { compact, errText, path, pct } from '../util';
import { Empty } from './Overview';

// ------------------------------------------------------------------ rank tracker

/** Position over time. Lower is better, so the line goes up when the ranking improves; days without data are gaps. */
function PositionSpark({ series, label }: { series: Tracked['series']; label: string }) {
  const pts = series.slice(-56);
  const vals = pts.map((s) => s.position).filter((v): v is number => v !== null);
  if (vals.length < 2) return <span className="muted small">not enough data</span>;
  const W = 140, H = 34, lo = Math.min(...vals), hi = Math.max(...vals), span = hi - lo || 1;
  const x = (i: number) => 3 + (i / (pts.length - 1)) * (W - 6);
  const y = (v: number) => 3 + ((v - lo) / span) * (H - 6); // smaller position = higher on the chart
  let d = '';
  let pen = false;
  pts.forEach((s, i) => {
    if (s.position === null) { pen = false; return; }
    d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(s.position).toFixed(1)}`;
    pen = true;
  });
  const lastIdx = pts.map((s) => s.position).lastIndexOf(vals[vals.length - 1]);
  return (
    <svg className="spark" width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img"
         aria-label={`${label}: position ${vals[0]} to ${vals[vals.length - 1]} over ${pts.length} days`}>
      <title>{`Best ${lo}, worst ${hi}`}</title>
      <path d={d} fill="none" className="spark-line" />
      <circle cx={x(lastIdx)} cy={y(vals[vals.length - 1])} r={4} className="spark-dot" />
    </svg>
  );
}

export function RankTracker({ site, onError, inspect }: { site: string; onError: (m: string) => void; inspect: (u: string) => void }) {
  const [data, setData] = useState<Awaited<ReturnType<typeof kwApi.tracker>> | null>(null);
  const [q, setQ] = useState('');
  const [target, setTarget] = useState('');
  const load = useCallback(() => kwApi.tracker(site).then(setData).catch((e) => onError(errText(e))), [site, onError]);
  useEffect(() => { void load(); }, [load]);

  const add = async (query: string, targetUrl?: string) => {
    try { await kwApi.track(site, query, targetUrl); setQ(''); setTarget(''); await load(); } catch (e) { onError(errText(e)); }
  };
  const remove = async (query: string) => {
    try { await kwApi.untrack(site, query); await load(); } catch (e) { onError(errText(e)); }
  };

  if (!data) return <p className="muted">Loading…</p>;
  return (
    <>
      <form className="panel inspect-form" onSubmit={(e) => { e.preventDefault(); if (q.trim()) void add(q.trim(), target.trim() || undefined); }}>
        <input placeholder="Keyword to track" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Keyword to track" required />
        <input type="url" placeholder="Page that should rank (optional)" value={target} onChange={(e) => setTarget(e.target.value)} aria-label="Target page" />
        <button className="btn primary">Track</button>
      </form>

      <section className="panel table-panel">
        <div className="table-head">
          <h2>{data.keywords.length} tracked keyword{data.keywords.length === 1 ? '' : 's'}</h2>
          <span className="muted small">Google's average position from Search Console{data.end ? `, up to ${data.end}` : ''}. Green arrows mean it moved up.</span>
        </div>
        {data.keywords.length === 0 ? <p className="muted pad">Nothing tracked yet. Add a keyword above, or pick one of the suggestions below.</p> : (
          <div className="scroll-x">
            <table className="data">
              <thead><tr><th>Keyword</th><th className="num">Position</th><th className="num">7 days</th><th className="num">28 days</th>
                <th className="num">Best</th><th>Last 8 weeks</th><th>Ranking page</th><th /></tr></thead>
              <tbody>
                {data.keywords.map((k) => (
                  <tr key={k.query}>
                    <td dir="auto"><strong>{k.query}</strong><div className="muted small">{k.clicks_28d} clicks in 28 days</div></td>
                    <td className="num">{k.position ?? <span className="muted" title="No impressions in the last 7 days">–</span>}</td>
                    <td className="num"><Delta value={k.change_7d} format={(n) => n.toFixed(1)} /></td>
                    <td className="num"><Delta value={k.change_28d} format={(n) => n.toFixed(1)} /></td>
                    <td className="num">{k.best ?? '–'}</td>
                    <td><PositionSpark series={k.series} label={k.query} /></td>
                    <td className="url-cell small">
                      {k.ranking_url ? <button className="linklike small" onClick={() => inspect(k.ranking_url!)}>{path(k.ranking_url)}</button> : '–'}
                      {k.wrong_page && <div className="warn-text">Not your target page ({path(k.target_url!)})</div>}
                    </td>
                    <td><button className="btn ghost small-btn" onClick={() => void remove(k.query)}>Remove</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <PaidRankPanel site={site} onError={onError} />

      {data.suggestions.length > 0 && (
        <section className="panel">
          <h2>Worth tracking</h2>
          <p className="muted small">Shown often, sitting at positions 4–20: the closest wins.</p>
          <ul className="suggest">
            {data.suggestions.map((s) => (
              <li key={s.query}>
                <button className="btn small-btn" onClick={() => void add(s.query)}>+ Track</button>
                <span dir="auto">{s.query}</span>
                <span className="muted small">position {s.position} · {compact(s.impressions)} impressions</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

/** Exact Google positions (and AI Overview citations) from the DataForSEO add-on; Search Console only gives averages. */
function PaidRankPanel({ site, onError }: { site: string; onError: (m: string) => void }) {
  const [d, setD] = useState<PaidRanks | null>(null);
  const [active, setActive] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState('');
  const load = useCallback(() => addonsApi.ranks(site).then(setD).catch((e) => onError(errText(e))), [site, onError]);
  useEffect(() => {
    addonsApi.list().then((r) => {
      const on = !!r.addons.find((a) => a.id === 'dataforseo')?.active;
      setActive(on);
      if (on) void load();
    }).catch(() => setActive(false));
  }, [load]);
  const start = async () => {
    setBusy(true);
    try { const r = await addonsApi.startRanks(site); setMsg(r.note ?? `${r.posted} checks queued. Results usually arrive within a few minutes.`); await load(); }
    catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const collect = async () => {
    setBusy(true);
    try { const r = await addonsApi.collectRanks(site); setMsg(`${r.collected} result(s) collected.`); await load(); }
    catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const [g, setG] = useState({ kw: '', lat: '', lng: '', km: '1' });
  const grid = async () => {
    const lat = Number(g.lat), lng = Number(g.lng);
    if (!Number.isFinite(lat) || !Number.isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180) { onError('Latitude and longitude must be numbers (copy them from Google Maps).'); return; }
    setBusy(true);
    try {
      const r = await addonsApi.mapsGrid(site, [g.kw.trim()], lat, lng, Number(g.km));
      setMsg(`${r.posted.reduce((n, x) => n + x.posted, 0)} grid points queued; this search is now checked weekly. Use Get results in a few minutes.`);
      await load();
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  if (active === null) return null;
  if (!active) {
    return (
      <section className="panel paid-box">
        <div>
          <strong>Exact positions and AI Overviews</strong> <span className="tag">paid · DataForSEO</span>
          <div className="muted small">Search Console gives averages, and only where you already appear. The DataForSEO add-on checks the real
            top 10 weekly (desktop and mobile), whether Google shows an AI Overview, and whether it cites you: about $0.50 per site a month.
            Turn it on under Add-ons.</div>
        </div>
      </section>
    );
  }
  return (
    <section className="panel table-panel">
      <div className="table-head">
        <h2>Google positions <span className="tag">paid · DataForSEO</span></h2>
        <span className="muted small">{d?.date ? `Checked ${d.date.slice(0, 10)}` : 'Not checked yet'}{d?.pending ? ` · ${d.pending} waiting` : ''}
          {d?.ai_overview_share !== null && d?.ai_overview_share !== undefined ? ` · AI Overview on ${pct(d.ai_overview_share)} of searches, cites you on ${d.ai_cited}` : ''}</span>
        <div className="actions">
          <span className="muted small">Billed to your DataForSEO key, within your monthly cap (about $0.50 per site a month).</span>
          <button className="btn" disabled={busy} onClick={() => void start()}>Check now</button>
          {!!d?.pending && <button className="btn ghost" disabled={busy} onClick={() => void collect()}>Get results</button>}
        </div>
      </div>
      {msg && <p className="muted small pad">{msg}</p>}
      {d && d.rows.length > 0 && (
        <div className="scroll-x"><table className="data">
          <thead><tr><th>Keyword</th><th>Device</th><th className="num">Position</th><th className="num">Change</th><th>AI Overview</th><th>Top result</th></tr></thead>
          <tbody>{d.rows.map((r) => (
            <tr key={`${r.keyword}|${r.device}`}>
              <td dir="auto">{r.keyword}</td><td className="small">{r.device}</td>
              <td className="num">{r.position ?? <span className="muted">not in top 10</span>}</td>
              <td className="num">{r.position !== null && r.previous !== null ? <Delta value={r.previous - r.position} /> : '–'}</td>
              <td className="small">{r.ai_overview ? (r.ai_cited ? <strong>Cites you</strong>
                : <span title={r.ai_sources.join(', ')}>Yes, cites {r.ai_sources.slice(0, 2).join(', ') || 'others'}</span>) : '–'}</td>
              <td className="small">{r.top[0]?.[1] ?? '–'}</td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      {d && d.maps.length > 0 && (
        <div className="pad">
          <h3 className="small-h">Google Maps grid (5×5 around the business)</h3>
          <div className="grid">{d.maps.map((m) => (
            <div key={m.keyword}>
              <strong dir="auto">{m.keyword}</strong> <span className="muted small">{m.date.slice(0, 10)}</span>
              <div className="maps-grid" role="img" aria-label={`Maps rank grid for ${m.keyword}: top 3 at ${pct(m.top3_share)} of points`}>
                {m.points.map((p) => {
                  const r = p.position;
                  return <span key={p.point} className={r !== null && r <= 3 ? 'g' : r !== null && r <= 10 ? 'w' : 'b'}>{r ?? '20+'}</span>;
                })}
              </div>
              <div className="muted small">Top 3 at {pct(m.top3_share)} of points, top 10 at {pct(m.top10_share)}, average {m.average}.
                {m.competitors[0] && <> Centre leader: {m.competitors[0][1]}{m.competitors[0][2] ? ` (${m.competitors[0][2]}★, ${m.competitors[0][3]} reviews)` : ''}.</>}</div>
            </div>
          ))}</div>
        </div>
      )}
      <form className="filters pad" onSubmit={(e) => { e.preventDefault(); void grid(); }}>
        <span className="small"><strong>Maps grid</strong> <span className="muted">(local businesses; 25 checks ≈ $0.02, then weekly)</span></span>
        <input placeholder="Search, e.g. web designer" value={g.kw} onChange={(e) => setG({ ...g, kw: e.target.value })} aria-label="Maps search" required />
        <input placeholder="Latitude" inputMode="decimal" value={g.lat} onChange={(e) => setG({ ...g, lat: e.target.value })} aria-label="Business latitude" required size={9} />
        <input placeholder="Longitude" inputMode="decimal" value={g.lng} onChange={(e) => setG({ ...g, lng: e.target.value })} aria-label="Business longitude" required size={9} />
        <select value={g.km} onChange={(e) => setG({ ...g, km: e.target.value })} aria-label="Distance between points">
          <option value="0.5">0.5 km apart</option><option value="1">1 km apart</option><option value="2">2 km apart</option><option value="3">3 km apart</option>
        </select>
        <button className="btn" disabled={busy}>Check Maps grid</button>
      </form>
    </section>
  );
}

// ------------------------------------------------------------------ keyword ideas

const COUNTRIES: [string, string][] = [['us', 'United States'], ['gb', 'United Kingdom'], ['ca', 'Canada'], ['au', 'Australia'],
  ['in', 'India'], ['pk', 'Pakistan'], ['ae', 'UAE'], ['sa', 'Saudi Arabia'], ['de', 'Germany'], ['fr', 'France'],
  ['es', 'Spain'], ['nl', 'Netherlands'], ['ie', 'Ireland'], ['nz', 'New Zealand'], ['za', 'South Africa'], ['sg', 'Singapore']];
const LANGS: [string, string][] = [['en', 'English'], ['ur', 'Urdu'], ['hi', 'Hindi'], ['ar', 'Arabic'], ['de', 'German'],
  ['fr', 'French'], ['es', 'Spanish'], ['nl', 'Dutch']];
const INTENT_LABEL: Record<string, string> = { question: 'Question', comparison: 'Comparison', local: 'Local', buying: 'Buying',
  research: 'Research', other: 'Other' };

export function Ideas({ site, onError }: { site: string; onError: (m: string) => void }) {
  const [seed, setSeed] = useState('');
  const [country, setCountry] = useState('us');
  const [lang, setLang] = useState('en');
  const [deep, setDeep] = useState(false);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<IdeasResult | null>(null);
  const [only, setOnly] = useState('all');
  const [tracked, setTracked] = useState<Set<string>>(new Set());
  useEffect(() => {
    kwApi.tracker(site).then((r) => setTracked(new Set(r.keywords.map((k) => k.query)))).catch(() => undefined);
  }, [site]);

  const run = async () => {
    if (!seed.trim()) return;
    setBusy(true);
    try { setRes(await ideasApi.get(site, seed.trim(), lang, country, deep)); setOnly('all'); } catch (e) { onError(errText(e)); }
    finally { setBusy(false); }
  };
  const track = async (q: string) => {
    try { await kwApi.track(site, q); setTracked((s) => new Set(s).add(q.toLowerCase())); } catch (e) { onError(errText(e)); }
  };
  const byKw = new Map((res?.ideas ?? []).map((i) => [i.keyword, i]));
  const [metrics, setMetrics] = useState<Record<string, KwMetric>>({});
  const [budget, setBudget] = useState<PaidBudget | null>(null);
  const [cap, setCap] = useState('');
  const [paying, setPaying] = useState(false);
  useEffect(() => { paidApi.budget().then(setBudget).catch(() => undefined); }, []);
  const getVolumes = async () => {
    if (!res) return;
    setPaying(true);
    try {
      const r = await paidApi.metrics(res.ideas.map((i) => i.keyword), country, lang);
      setMetrics((m) => ({ ...m, ...r.metrics }));
      setBudget(r.budget);
    } catch (e) { onError(errText(e)); } finally { setPaying(false); }
  };
  const saveCap = async () => {
    const usd = Number(cap);
    if (!Number.isFinite(usd)) return;
    try { setBudget(await paidApi.setCap(usd)); setCap(''); } catch (e) { onError(errText(e)); }
  };
  const m = (k: string) => metrics[k.toLowerCase()];

  return (
    <>
      <form className="panel inspect-form" onSubmit={(e) => { e.preventDefault(); void run(); }}>
        <input placeholder="Seed keyword, e.g. web design agency" value={seed} onChange={(e) => setSeed(e.target.value)}
               aria-label="Seed keyword" required maxLength={80} />
        <select value={country} onChange={(e) => setCountry(e.target.value)} aria-label="Country">
          {COUNTRIES.map(([c, n]) => <option key={c} value={c}>{n}</option>)}
        </select>
        <select value={lang} onChange={(e) => setLang(e.target.value)} aria-label="Language">
          {LANGS.map(([c, n]) => <option key={c} value={c}>{n}</option>)}
        </select>
        <label className="check" title="Also tries the seed followed by every letter: more ideas, about 45 lookups instead of 18.">
          <input type="checkbox" checked={deep} onChange={(e) => setDeep(e.target.checked)} /> Deep
        </label>
        <button className="btn primary" disabled={busy}>{busy ? 'Finding ideas… (about 15 s)' : 'Find ideas'}</button>
      </form>
      {!res && <p className="muted small">Ideas come from Google's search box (what people really type) and your own Search Console searches.
        There are no search volumes: those need a paid data source. Results are cached for 7 days.</p>}
      {res && (
        <>
          <div className="filters">
            <button className={only === 'all' ? 'chip on' : 'chip'} onClick={() => setOnly('all')}>All {res.ideas.length}</button>
            {Object.entries(res.counts).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
              <button key={k} className={only === k ? 'chip on' : 'chip'} onClick={() => setOnly(k)}>{INTENT_LABEL[k] ?? k} {n}</button>
            ))}
            <span className="muted small">{res.requests} lookup(s){res.note ? ` · ${res.note}` : ''}</span>
          </div>
          {budget && (
            <section className="panel paid-box">
              <div>
                <strong>Search volumes and difficulty</strong> <span className="tag">paid · DataForSEO</span>
                <div className="muted small">
                  {!budget.configured ? 'Not set up. Connect DataForSEO under Add-ons (you choose a monthly cap; it starts at $0).'
                    : `This month: $${budget.spent_usd.toFixed(2)} spent of a $${budget.cap_usd.toFixed(2)} cap. Volumes are cached for 30 days, so nothing is paid twice.`}
                </div>
              </div>
              {budget.configured && budget.cap_usd === 0 && (
                <form className="filters" onSubmit={(e) => { e.preventDefault(); void saveCap(); }}>
                  <input type="number" min={0} max={500} step={1} placeholder="Monthly cap, $" value={cap} onChange={(e) => setCap(e.target.value)}
                         aria-label="Monthly cap in dollars" />
                  <button className="btn">Set cap</button>
                </form>
              )}
              {budget.configured && budget.cap_usd > 0 && (
                <button className="btn primary" disabled={paying || budget.remaining_usd < 0.15} onClick={() => void getVolumes()}
                        title="About $0.10-0.15 for up to 1,000 keywords">
                  {paying ? 'Fetching…' : `Get volumes for ${Math.min(res.ideas.length, 1000)} ideas`}
                </button>
              )}
            </section>
          )}
          <div className="idea-groups">
            {res.groups.map((g) => {
              const items = g.keywords.map((k) => byKw.get(k)!).filter((i) => i && (only === 'all' || i.intent === only));
              if (!items.length) return null;
              return (
                <section key={g.name} className="panel">
                  <h2 className="break">{g.name} <span className="muted small">{g.size} idea{g.size === 1 ? '' : 's'}{g.covered ? ` · you rank for ${g.covered}` : ''}</span></h2>
                  <ul className="idea-list">
                    {items.map((i) => (
                      <li key={i.keyword}>
                        <button className={tracked.has(i.keyword.toLowerCase()) ? 'star on' : 'star'} disabled={tracked.has(i.keyword.toLowerCase())}
                                title="Track this keyword" aria-label={`Track ${i.keyword}`} onClick={() => void track(i.keyword)}>
                          {tracked.has(i.keyword.toLowerCase()) ? '★' : '☆'}</button>
                        <span dir="auto">{i.keyword}</span>
                        <span className="tag">{INTENT_LABEL[i.intent] ?? i.intent}</span>
                        {m(i.keyword) && <span className="small" title="Average monthly Google searches · keyword difficulty 0-100">
                          {m(i.keyword)!.volume != null ? `${m(i.keyword)!.volume!.toLocaleString()}/mo` : 'no volume'}
                          {m(i.keyword)!.difficulty != null ? ` · KD ${m(i.keyword)!.difficulty}` : ''}</span>}
                        {i.your_position !== null && <span className="muted small">you: #{i.your_position}</span>}
                        {i.sources.includes('search_console') && !i.sources.includes('google') && <span className="muted small">from your searches</span>}
                      </li>
                    ))}
                  </ul>
                </section>
              );
            })}
          </div>
        </>
      )}
    </>
  );
}

// ------------------------------------------------------------------ keyword groups

export function Groups({ site, days, onError, inspect }: { site: string; days: number; onError: (m: string) => void; inspect: (u: string) => void }) {
  const [groups, setGroups] = useState<KeywordGroup[] | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => { kwApi.groups(site, days).then((r) => setGroups(r.groups)).catch((e) => onError(errText(e))); }, [site, days, onError]);
  if (!groups) return <p className="muted">Loading…</p>;
  if (groups.length === 0) return <Empty text="No Search Console keywords yet." />;
  return (
    <section className="panel table-panel">
      <div className="table-head">
        <h2>{groups.length} groups</h2>
        <span className="muted small">Searches that mean the same thing, grouped by shared words and landing page.</span>
      </div>
      <div className="scroll-x">
        <table className="data">
          <thead><tr><th>Group</th><th className="num">Keywords</th><th className="num">Clicks</th><th className="num">Impressions</th><th className="num">Position</th><th>What to do</th></tr></thead>
          <tbody>
            {groups.map((g) => (
              <Fragment key={g.name}>
                <tr className="row" onClick={() => setOpen(open === g.name ? null : g.name)}>
                  <td dir="auto"><button className="linklike" aria-expanded={open === g.name}>{g.name}</button>
                    {g.words.length > 0 && <div className="muted small">{g.words.join(' · ')}</div>}</td>
                  <td className="num">{g.size}</td>
                  <td className="num">{g.clicks.toLocaleString()}</td>
                  <td className="num">{g.impressions.toLocaleString()}</td>
                  <td className="num">{g.position ?? '–'}</td>
                  <td className="small">{g.opportunity ?? <span className="muted">–</span>}</td>
                </tr>
                {open === g.name && (
                  <tr className="detail"><td colSpan={6}>
                    <div className="two-col">
                      <div><div className="label">Keywords</div><ul className="urls">{g.keywords.map((k) => <li key={k} dir="auto">{k}</li>)}</ul></div>
                      <div><div className="label">Pages Google shows{g.split ? ' (more than one: they compete)' : ''}</div>
                        <ul className="urls">{g.pages.map((p) => <li key={p}><button className="linklike small" onClick={() => inspect(p)}>{path(p)}</button></li>)}</ul></div>
                    </div>
                  </td></tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ opportunities (what a better ranking is worth)

export function Opportunities({ site, days, onError, inspect }: { site: string; days: number; onError: (m: string) => void; inspect: (u: string) => void }) {
  const [d, setD] = useState<OppData | null>(null);
  const [form, setForm] = useState({ rate: '', value: '', currency: 'USD' });
  const load = useCallback(() => kwApi.opportunities(site, days).then((r) => {
    setD(r);
    setForm((f) => ({ ...f, rate: r.conversion_rate ? String(+(r.conversion_rate * 100).toFixed(2)) : f.rate, value: r.customer_value ? String(r.customer_value) : f.value }));
  }).catch((e) => onError(errText(e))), [site, days, onError]);
  useEffect(() => { void load(); }, [load]);
  const save = async () => {
    try { await kwApi.setValue(site, Number(form.rate) / 100, Number(form.value), form.currency); await load(); } catch (e) { onError(errText(e)); }
  };
  if (!d) return <p className="muted">Loading…</p>;
  const money = (n: number) => `${n.toLocaleString(undefined, { maximumFractionDigits: 0 })} ${form.currency}`;
  return (
    <>
      <section className="panel">
        <h2>What better rankings are worth</h2>
        <p className="muted small">Extra visits per month if each search reached position {d.target}, from your Search Console impressions and
          typical click rates. Add your numbers to see the money value.</p>
        <form className="setup-form" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <label className="inline-field">Visitors who become customers
            <input inputMode="decimal" value={form.rate} onChange={(e) => setForm({ ...form, rate: e.target.value })} placeholder="2" aria-label="Conversion rate in percent" /> %</label>
          <label className="inline-field">Value of a customer
            <input inputMode="decimal" value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })} placeholder="500" aria-label="Customer value" /></label>
          <input className="currency" value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value.toUpperCase().slice(0, 3) })} aria-label="Currency" />
          <button className="btn" disabled={!(Number(form.rate) > 0 && Number(form.value) > 0)}>Save</button>
        </form>
        <div className="tiles">
          <div className="tile"><div className="tile-label">Extra visits / month</div><div className="tile-value">{d.total_extra_clicks.toLocaleString()}</div></div>
          {d.total_extra_value != null && <div className="tile"><div className="tile-label">Worth / month</div><div className="tile-value">{money(d.total_extra_value)}</div></div>}
        </div>
      </section>
      {d.searches.length === 0 ? <Empty text="No searches below the top 3 with enough impressions yet." /> : (
        <section className="panel table-panel">
          <div className="table-head"><h2>Biggest opportunities</h2><span className="muted small">Estimates: real click rates vary by search.</span></div>
          <div className="scroll-x">
            <table className="data">
              <thead><tr><th>Search</th><th className="num">Position</th><th className="num">Visits now</th><th className="num">At #{d.target}</th>
                <th className="num">Extra</th>{d.total_extra_value != null && <th className="num">Worth / month</th>}<th>Page</th></tr></thead>
              <tbody>{d.searches.map((s) => (
                <tr key={s.query}>
                  <td dir="auto">{s.query}</td><td className="num">{s.position}</td><td className="num">{s.clicks_month}</td>
                  <td className="num">{s.clicks_at_target}</td><td className="num"><strong>+{s.extra_clicks}</strong></td>
                  {d.total_extra_value != null && <td className="num">{s.extra_value != null ? money(s.extra_value) : '–'}</td>}
                  <td className="small">{s.page ? <button className="linklike small" onClick={() => inspect(s.page!)}>{path(s.page)}</button> : '–'}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}

// ------------------------------------------------------------------ cannibalization (own pages competing)

export function Cannibalization({ site, days, onError, inspect }: { site: string; days: number; onError: (m: string) => void; inspect: (u: string) => void }) {
  const [rows, setRows] = useState<Cannibal[] | null>(null);
  useEffect(() => { kwApi.cannibalization(site, days).then((r) => setRows(r.searches)).catch((e) => onError(errText(e))); }, [site, days, onError]);
  if (!rows) return <p className="muted">Loading…</p>;
  if (rows.length === 0) return <Empty text="No competing pages: for each search, Google shows one of your pages." />;
  return (
    <section className="panel table-panel">
      <div className="table-head">
        <h2>{rows.length} {rows.length === 1 ? 'search' : 'searches'} where your pages compete</h2>
        <span className="muted small">Google shows two or more of your pages for the same search, so neither ranks as well as one strong page would.</span>
      </div>
      <p className="muted small pad">Strongest first: Google swapping between your pages day to day, or splitting impressions evenly,
        means it can't decide. Searches where no page reaches the top 20 come last.</p>
      <div className="scroll-x">
        <table className="data">
          <thead><tr><th>Search</th><th className="num">Impressions</th><th>Pages (main page first)</th><th>What to do</th></tr></thead>
          <tbody>{rows.map((c) => (
            <tr key={c.query} className={c.act === false ? 'muted' : undefined}>
              <td dir="auto">{c.query}
                {c.signal && <div className="small"><span className={`pill ${c.signal === 'strong' ? 'high' : c.signal === 'medium' ? 'medium' : 'low'}`}>{c.signal}</span>
                  {' '}{c.swaps ? `Google swapped pages ${c.swaps}×` : 'no swaps'}</div>}</td>
              <td className="num">{c.impressions.toLocaleString()}</td>
              <td><ul className="urls">{c.pages.map((p) => (
                <li key={p.page}>
                  <button className="linklike small" onClick={() => inspect(p.page)}>{path(p.page) || '/'}</button>
                  {p.page === c.main && <span className="badge good"><span aria-hidden className="badge-icon">●</span>Keep as main</span>}
                  <div className="muted small">{p.clicks} clicks · {p.impressions} impressions · position {p.position ?? '–'}</div>
                </li>
              ))}</ul></td>
              <td className="small">{c.kind === 'url_variants' && <strong>Same page, several addresses. </strong>}{c.advice}</td>
            </tr>
          ))}</tbody>
        </table>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ countries & devices

export function Where({ site, days, onError }: { site: string; days: number; onError: (m: string) => void }) {
  const [data, setData] = useState<{ countries: BreakdownRow[]; devices: BreakdownRow[] } | null>(null);
  useEffect(() => { kwApi.breakdown(site, days).then(setData).catch((e) => onError(errText(e))); }, [site, days, onError]);
  if (!data) return <p className="muted">Loading…</p>;
  if (!data.countries.length && !data.devices.length) {
    return <Empty text="No country or device data yet. It arrives with the next Search Console pull (seo gsc pull)." />;
  }
  return (
    <div className="grid">
      <ShareTable title="Countries" rows={data.countries.slice(0, 20)} />
      <ShareTable title="Devices" rows={data.devices} />
    </div>
  );
}

function ShareTable({ title, rows }: { title: string; rows: BreakdownRow[] }) {
  return (
    <section className="panel table-panel">
      <div className="table-head"><h2>{title}</h2><span className="muted small">share of clicks</span></div>
      <div className="scroll-x">
        <table className="data">
          <thead><tr><th>{title.slice(0, -1)}</th><th>Share</th><th className="num">Clicks</th><th className="num">Impr.</th><th className="num">CTR</th><th className="num">Position</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.value}>
                <td>{r.name}</td>
                <td><span className="share" title={`${(r.share * 100).toFixed(1)}%`}><span style={{ width: `${r.share * 100}%` }} /></span> <span className="small">{pct(r.share, 0)}</span></td>
                <td className="num">{r.clicks.toLocaleString()} <Delta value={r.clicks_change} /></td>
                <td className="num">{compact(r.impressions)}</td>
                <td className="num">{pct(r.ctr)}</td>
                <td className="num">{r.position ?? '–'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
