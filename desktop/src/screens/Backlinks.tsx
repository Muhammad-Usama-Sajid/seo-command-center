import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { backlinksApi, type BacklinkSummary } from '../api';
import { HBars, TimeChart } from '../charts';
import { compact, errText, path } from '../util';
import { Empty, Tile } from './Overview';
import BacklinkTools from './BacklinkTools';

const KIND_LABEL: Record<string, string> = { brand: 'Brand name', url: 'Web address', generic: 'Generic ("click here")',
  keyword: 'Keywords', empty: 'No text (image)' };

export default function Backlinks({ site, notify, onError, inspect }: {
  site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void; inspect: (u: string) => void;
}) {
  const [data, setData] = useState<BacklinkSummary | null>(null);
  const [busy, setBusy] = useState<'' | 'upload' | 'rank'>('');
  const [followedOnly, setFollowedOnly] = useState(false);
  const [sort, setSort] = useState<'dr' | 'links' | 'new'>('dr');
  const file = useRef<HTMLInputElement>(null);
  const load = useCallback(() => backlinksApi.summary(site).then(setData).catch((e) => onError(errText(e))), [site, onError]);
  useEffect(() => { void load(); }, [load]);

  const upload = async (f: File) => {
    if (f.size > 20_000_000) { onError('That file is over 20 MB.'); return; }
    setBusy('upload');
    try {
      const buf = new Uint8Array(await f.arrayBuffer());
      let bin = '';
      for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
      const r = await backlinksApi.upload(site, f.name, btoa(bin));
      notify(`Imported ${f.name}: ${r.added} new, ${r.updated} updated, ${r.skipped} skipped.`);
      await load();
    } catch (e) { onError(errText(e)); } finally { setBusy(''); if (file.current) file.current.value = ''; }
  };
  const fetchRank = async () => {
    setBusy('rank');
    try { const r = await backlinksApi.pageRank(site); notify(`Open PageRank: ${r.fetched} domains scored, ${r.cached} from cache.`); await load(); }
    catch (e) { onError(errText(e)); } finally { setBusy(''); }
  };

  const domains = useMemo(() => {
    const rows = (data?.domains ?? []).filter((d) => !followedOnly || d.followed);
    const key = (d: BacklinkSummary['domains'][number]) =>
      sort === 'dr' ? -((d.domain_rating ?? -1) * 10 + (d.page_rank ?? -1)) : sort === 'links' ? -d.links : -(Date.parse(d.first_seen ?? '') || 0);
    return [...rows].sort((a, b) => key(a) - key(b));
  }, [data, followedOnly, sort]);

  if (!data) return <p className="muted">Loading…</p>;
  const t = data.totals;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Backlinks</h1>
          <p className="muted small">From Bing (every week, free key), your exports (Search Console links, Ahrefs Webmaster Tools) and links the tool checked.</p>
        </div>
        <div className="actions">
          <input ref={file} type="file" accept=".csv,.tsv,.txt" hidden onChange={(e) => e.target.files?.[0] && void upload(e.target.files[0])} />
          <button className="btn primary" disabled={!!busy} onClick={() => file.current?.click()}>{busy === 'upload' ? 'Importing…' : 'Import CSV'}</button>
          <button className="btn" disabled={!!busy || !data.has_key || t.referring_domains === 0} onClick={() => void fetchRank()}
                  title={data.has_key ? 'Score every referring domain with Open PageRank (free)' : 'Add a free key first: seo keys set openpagerank'}>
            {busy === 'rank' ? 'Scoring…' : 'Get authority scores'}
          </button>
        </div>
      </div>

      <BacklinkTools site={site} notify={notify} onError={onError} reload={() => void load()} />

      {t.referring_domains === 0 ? (
        <section className="panel">
          <Empty text="No backlinks yet. Export your links from Google Search Console (Links → Export external links → Latest links)
            or Ahrefs Webmaster Tools (free for your own site), then click Import CSV." />
        </section>
      ) : (
        <>
          <div className="grid">
            <section className="panel">
              <h2>Profile</h2>
              <div className="tiles">
                <Tile label="Referring domains" value={compact(t.referring_domains)} />
                <Tile label="Followed" value={compact(t.followed_domains)} hint="Domains with at least one link without nofollow/sponsored/ugc" />
                <Tile label="Links" value={compact(t.links)} />
                <Tile label="New (30 days)" value={String(t.new_domains_30d)} />
                <Tile label="Median DR" value={t.median_domain_rating !== null ? String(t.median_domain_rating) : '–'} hint="Ahrefs Domain Rating, from Ahrefs exports" />
                <Tile label="Your PageRank" value={data.own_page_rank?.score != null ? data.own_page_rank.score.toFixed(1) : '–'}
                      hint="Open PageRank, 0-10 (free key)" />
              </div>
              {t.lost_links > 0 && <p className="small warn-text">{t.lost_links} link(s) no longer found on the linking page. See: seo backlinks lost</p>}
            </section>
            <section className="panel">
              <h2>Anchor text</h2>
              <HBars label="Links by anchor type" rows={Object.entries(data.anchors.kinds).sort((a, b) => b[1] - a[1])
                .map(([k, v]) => ({ name: KIND_LABEL[k] ?? k, value: v }))} />
              {data.anchors.warning && <p className="small warn-text">{data.anchors.warning}</p>}
            </section>
          </div>

          {data.history.length > 1 ? (
            <section className="panel">
              <h2>Referring domains over time</h2>
              <TimeChart points={data.history.map((h) => ({ x: h.date, y: h.referring_domains }))} label="Referring domains" height={130} />
            </section>
          ) : data.new_by_month.length > 1 ? (
            <section className="panel">
              <h2>New referring domains by month</h2>
              <HBars label="New referring domains by month" rows={data.new_by_month.map((m) => ({ name: m.month, value: m.domains }))} />
            </section>
          ) : null}

          <div className="grid">
            <section className="panel table-panel wide">
              <div className="table-head">
                <h2>{domains.length} referring domain{domains.length === 1 ? '' : 's'}</h2>
                <div className="filters">
                  <label className="check"><input type="checkbox" checked={followedOnly} onChange={(e) => setFollowedOnly(e.target.checked)} /> Followed only</label>
                  <select value={sort} onChange={(e) => setSort(e.target.value as typeof sort)} aria-label="Sort by">
                    <option value="dr">Strongest first</option><option value="links">Most links</option><option value="new">Newest first</option>
                  </select>
                </div>
              </div>
              <div className="scroll-x">
                <table className="data">
                  <thead><tr><th>Domain</th><th className="num">DR</th><th className="num">PageRank</th><th className="num">Links</th>
                    <th>Type</th><th>First seen</th><th>Anchors</th></tr></thead>
                  <tbody>
                    {domains.slice(0, 300).map((d) => (
                      <tr key={d.domain}>
                        <td><strong>{d.domain}</strong>{d.lost_links > 0 && <div className="warn-text">{d.lost_links} lost</div>}</td>
                        <td className="num">{d.domain_rating ?? '–'}</td>
                        <td className="num">{d.page_rank != null ? d.page_rank.toFixed(1) : '–'}</td>
                        <td className="num">{d.links}</td>
                        <td className="small">{d.followed ? 'followed' : 'nofollow'}</td>
                        <td className="small">{d.first_seen ?? '–'}</td>
                        <td className="small" dir="auto">{d.top_anchors.join(' · ') || '–'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
            <section className="panel">
              <h2>Most-linked pages</h2>
              <ul className="urls">
                {data.top_pages.map((p) => (
                  <li key={p.url}><button className="linklike small" onClick={() => inspect(p.url)}>{path(p.url) || '/'}</button>
                    <span className="muted small"> {p.domains} domain{p.domains === 1 ? '' : 's'}</span></li>
                ))}
              </ul>
            </section>
          </div>
        </>
      )}
    </>
  );
}
