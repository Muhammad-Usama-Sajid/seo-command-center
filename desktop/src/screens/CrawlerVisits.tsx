import { useCallback, useEffect, useRef, useState } from 'react';
import { logsApi, type BotReport } from '../api';
import { errText, path } from '../util';

const KIND: Record<string, string> = { search: 'Search engine', ai_search: 'AI search', ai_user: 'AI (user asked)', ai_training: 'AI training' };

/** Bot visits from the site's own server logs: proof of which crawlers (Google, AI) really come. */
export default function CrawlerVisits({ site, notify, onError }: { site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [r, setR] = useState<BotReport | null>(null);
  const [busy, setBusy] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const load = useCallback(() => logsApi.report(site).then(setR).catch((e) => onError(errText(e))), [site, onError]);
  useEffect(() => { void load(); }, [load]);

  const upload = async (f: File) => {
    if (f.size > 50_000_000) { onError('That log is over 50 MB. Import it with: seo logs import <site> <file>'); return; }
    setBusy(true);
    try {
      const buf = new Uint8Array(await f.arrayBuffer());
      let bin = '';
      for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
      const s = await logsApi.upload(site, f.name, btoa(bin));
      notify(`Imported ${f.name}: ${s.bot_requests.toLocaleString()} bot visits (${s.from ?? '?'} to ${s.to ?? '?'}).`);
      await load();
    } catch (e) { onError(errText(e)); } finally { setBusy(false); if (file.current) file.current.value = ''; }
  };

  return (
    <section className="panel table-panel">
      <div className="table-head">
        <div>
          <h2>Crawler visits <span className="muted small">from your server logs</span></h2>
          <div className="muted small">Which search engines and AI crawlers really fetch your pages{r?.range ? `, ${r.range.from} to ${r.range.to}` : ''}.
            Only bot visits are kept, never visitors' addresses.</div>
        </div>
        <div>
          <input ref={file} type="file" accept=".log,.txt,.gz" hidden onChange={(e) => e.target.files?.[0] && void upload(e.target.files[0])} />
          <button className="btn" disabled={busy} onClick={() => file.current?.click()}>{busy ? 'Importing…' : 'Import access log'}</button>
        </div>
      </div>
      {!r || r.bots.length === 0 ? (
        <p className="muted pad">Download your access log from your host (cPanel: Metrics → Raw Access; Nginx/Apache: access.log) and import it.
          It shows whether GPTBot, ClaudeBot or PerplexityBot visit at all, and which pages they read.</p>
      ) : (
        <div className="pad">
          <div className="scroll-x">
            <table className="data">
              <thead><tr><th>Crawler</th><th>Type</th><th className="num">Requests</th><th className="num">Pages</th><th>Last seen</th><th className="num">Errors</th></tr></thead>
              <tbody>{r.bots.map((b) => (
                <tr key={b.bot}><td><strong>{b.bot}</strong></td><td className="small">{KIND[b.kind] ?? b.kind}</td>
                  <td className="num">{b.hits.toLocaleString()}</td><td className="num">{b.pages}</td><td className="small">{b.last_seen}</td>
                  <td className="num">{(b.status['4xx'] ?? 0) + (b.status['5xx'] ?? 0)}</td></tr>
              ))}</tbody>
            </table>
          </div>
          <div className="two-col" style={{ marginTop: 14 }}>
            <div>
              <div className="label">Pages AI crawlers read most</div>
              {r.top_ai_pages.length === 0 ? <p className="muted small">No AI crawler visits in these logs.</p> : (
                <ul className="urls">{r.top_ai_pages.map((p) => <li key={p.path}>{p.path} <span className="muted small">{p.hits}×</span></li>)}</ul>
              )}
              {r.errors.length > 0 && <>
                <div className="label">Errors served to crawlers</div>
                <ul className="urls">{r.errors.slice(0, 8).map((e) => <li key={e.path + e.status}>{e.path} <span className="warn-text">{e.status}</span> <span className="muted small">{e.hits}×</span></li>)}</ul>
              </>}
            </div>
            <div>
              <div className="label">Indexable pages Googlebot did not request in this period</div>
              {r.not_crawled.length === 0 ? <p className="muted small">None: Googlebot fetched every indexable page it knows.</p> : (
                <ul className="urls">{r.not_crawled.slice(0, 12).map((u) => <li key={u}>{path(u)}</li>)}</ul>
              )}
              <p className="muted small">Crawlers are recognised by the name they send, which can be faked; treat counts as claimed visits.</p>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
