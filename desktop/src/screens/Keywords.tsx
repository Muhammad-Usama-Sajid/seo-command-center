import { useEffect, useMemo, useState } from 'react';
import { kwApi, screens, type Bands, type Keyword, type Periods } from '../api';
import { Delta, HBars } from '../charts';
import { compact, errText, path, pct } from '../util';
import { Empty, Tile } from './Overview';
import { Cannibalization, Groups, Ideas, Opportunities, RankTracker, Where } from './KeywordTabs';

type SortKey = 'clicks' | 'impressions' | 'position' | 'position_change' | 'ctr' | 'query';
type Tab = 'all' | 'ideas' | 'tracker' | 'value' | 'groups' | 'cannibal' | 'where';
const TABS: [Tab, string][] = [['all', 'Your keywords'], ['ideas', 'Ideas'], ['tracker', 'Rank tracker'], ['value', 'Opportunities'],
  ['groups', 'Groups'], ['cannibal', 'Competing pages'], ['where', 'Countries & devices']];

export default function Keywords({ site, onError, inspect }: { site: string; onError: (m: string) => void; inspect: (url: string) => void }) {
  const [days, setDays] = useState(28);
  const [tab, setTab] = useState<Tab>(() => {
    try { const t = localStorage.getItem('scc-kw-tab'); return TABS.some(([id]) => id === t) ? (t as Tab) : 'all'; } catch { return 'all'; }
  });
  const pick = (t: Tab) => { setTab(t); try { localStorage.setItem('scc-kw-tab', t); } catch { /* fine */ } };
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Keywords</h1>
          <p className="muted small">Searches where Google showed your site, from Search Console.</p>
        </div>
        {tab !== 'tracker' && tab !== 'ideas' && (
          <div className="seg" role="group" aria-label="Period">
            {[7, 28, 90].map((d) => <button key={d} className={days === d ? 'on' : ''} aria-pressed={days === d} onClick={() => setDays(d)}>Last {d} days</button>)}
          </div>
        )}
      </div>
      <div className="seg wrap tabbar" role="tablist" aria-label="Keyword views">
        {TABS.map(([id, label]) => <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? 'on' : ''} onClick={() => pick(id)}>{label}</button>)}
      </div>
      {tab === 'all' ? <AllKeywords site={site} days={days} onError={onError} inspect={inspect} />
        : tab === 'ideas' ? <Ideas site={site} onError={onError} />
        : tab === 'tracker' ? <RankTracker site={site} onError={onError} inspect={inspect} />
        : tab === 'groups' ? <Groups site={site} days={days} onError={onError} inspect={inspect} />
        : tab === 'value' ? <Opportunities site={site} days={days} onError={onError} inspect={inspect} />
        : tab === 'cannibal' ? <Cannibalization site={site} days={days} onError={onError} inspect={inspect} />
        : <Where site={site} days={days} onError={onError} />}
    </>
  );
}

function AllKeywords({ site, days, onError, inspect }: { site: string; days: number; onError: (m: string) => void; inspect: (url: string) => void }) {
  const [tracked, setTracked] = useState<Set<string>>(new Set());
  const [data, setData] = useState<{ keywords: Keyword[]; bands: Bands; periods: Periods | null } | null>(null);
  const [q, setQ] = useState('');
  const [band, setBand] = useState<string>('all');
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: 'clicks', desc: true });

  useEffect(() => {
    screens.keywords(site, days).then(setData).catch((e) => onError(errText(e)));
  }, [site, days, onError]);

  const rows = useMemo(() => {
    if (!data) return [];
    const inBand = (p: number | null) => band === 'all' || (p !== null && (
      band === '1-3' ? p <= 3.5 : band === '4-10' ? p > 3.5 && p <= 10.5 : band === '11-20' ? p > 10.5 && p <= 20.5 : p > 20.5));
    const needle = q.trim().toLowerCase();
    const out = data.keywords.filter((k) => (!needle || k.query.toLowerCase().includes(needle)) && inBand(k.position));
    const val = (k: Keyword) => (sort.key === 'query' ? k.query : k[sort.key] ?? (sort.desc ? -Infinity : Infinity));
    out.sort((a, b) => {
      const x = val(a), y = val(b);
      const c = typeof x === 'string' ? x.localeCompare(String(y)) : (x as number) - (y as number);
      return sort.desc ? -c : c;
    });
    return out;
  }, [data, q, band, sort]);

  useEffect(() => {
    kwApi.tracker(site).then((r) => setTracked(new Set(r.keywords.map((k) => k.query)))).catch(() => undefined);
  }, [site]);
  const toggleTrack = async (query: string) => {
    try {
      if (tracked.has(query)) await kwApi.untrack(site, query); else await kwApi.track(site, query);
      setTracked((s) => { const n = new Set(s); if (n.has(query)) n.delete(query); else n.add(query); return n; });
    } catch (e) { onError(errText(e)); }
  };

  if (!data) return <p className="muted">Loading…</p>;
  const p = data.periods;
  if (!p) return <Empty text="Connect Google Search Console (seo gsc auth, then seo gsc pull) to see the searches your site shows up for." />;

  const head = (key: SortKey, label: string, num = true) => (
    <th className={num ? 'num' : undefined} aria-sort={sort.key === key ? (sort.desc ? 'descending' : 'ascending') : 'none'}>
      <button className="sort" onClick={() => setSort({ key, desc: sort.key === key ? !sort.desc : key !== 'position' && key !== 'query' })}>
        {label}{sort.key === key ? (sort.desc ? ' ↓' : ' ↑') : ''}
      </button>
    </th>
  );

  return (
    <>
      <div className="grid">
        <section className="panel">
          <h2>Totals <span className="muted small">vs the {p.days} days before · data up to {p.end}</span></h2>
          <div className="tiles">
            <Tile label="Clicks" value={compact(p.current.clicks)} delta={<Delta value={p.current.clicks - p.previous.clicks} />} />
            <Tile label="Impressions" value={compact(p.current.impressions)} delta={<Delta value={p.current.impressions - p.previous.impressions} format={compact} />} />
            <Tile label="Avg position" value={p.current.position?.toFixed(1) ?? '–'}
                  delta={<Delta value={p.current.position !== null && p.previous.position !== null ? +(p.previous.position - p.current.position).toFixed(1) : null} format={(n) => n.toFixed(1)} />} />
            <Tile label="Keywords" value={String(data.keywords.length)} delta={<span className="muted small">{data.keywords.filter((k) => k.new).length} new</span>} />
          </div>
        </section>
        <section className="panel">
          <h2>Positions</h2>
          <HBars label="Keywords by Google position" rows={Object.entries(data.bands).map(([name, value]) => ({ name: `Position ${name}`, value }))} />
          <p className="muted small">Position 4–20 is where small fixes pay off most: page one is close.</p>
        </section>
      </div>

      <section className="panel table-panel">
        <div className="table-head">
          <h2>{rows.length} keyword{rows.length === 1 ? '' : 's'}</h2>
          <div className="filters">
            <input type="search" placeholder="Filter keywords" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter keywords" />
            <select value={band} onChange={(e) => setBand(e.target.value)} aria-label="Position band">
              <option value="all">All positions</option>
              {Object.keys(data.bands).map((b) => <option key={b} value={b}>Position {b}</option>)}
            </select>
          </div>
        </div>
        <div className="scroll-x">
          <table className="data">
            <thead><tr>
              <th><span className="sr-only">Track</span></th>{head('query', 'Keyword', false)}{head('position', 'Position')}{head('position_change', 'Change')}
              {head('clicks', 'Clicks')}{head('impressions', 'Impressions')}{head('ctr', 'Click rate')}<th>Page</th>
            </tr></thead>
            <tbody>
              {rows.map((k) => (
                <tr key={k.query}>
                  <td><button className={tracked.has(k.query) ? 'star on' : 'star'} aria-pressed={tracked.has(k.query)}
                              title={tracked.has(k.query) ? 'Stop tracking' : 'Track this keyword'}
                              aria-label={`${tracked.has(k.query) ? 'Stop tracking' : 'Track'} ${k.query}`}
                              onClick={() => void toggleTrack(k.query)}>{tracked.has(k.query) ? '★' : '☆'}</button></td>
                  <td dir="auto">{k.query} {k.new && <span className="tag">new</span>}</td>
                  <td className="num">{k.position?.toFixed(1) ?? '–'}</td>
                  <td className="num"><Delta value={k.position_change} format={(n) => n.toFixed(1)} /></td>
                  <td className="num">{k.clicks.toLocaleString()} {k.clicks_change !== 0 && !k.new && <Delta value={k.clicks_change} />}</td>
                  <td className="num">{k.impressions.toLocaleString()}</td>
                  <td className="num">{pct(k.ctr)}</td>
                  <td className="url-cell small">{k.page ? <button className="linklike small" title="Inspect this page" onClick={() => inspect(k.page!)}>{path(k.page)}</button> : '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {rows.length === 0 && <p className="muted pad">No keywords match.</p>}
      </section>
    </>
  );
}
