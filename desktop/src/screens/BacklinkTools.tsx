import { useCallback, useEffect, useState } from 'react';
import { backlinksApi, download, type BrokenPage, type SpamWatch } from '../api';
import { JobProgress, useJob, useJobs } from '../jobs';
import { errText, path, when } from '../util';

/** Backlinks screen tools: links from Bing (free key), the broken-link finder, and the negative SEO watch. */
export default function BacklinkTools({ site, notify, onError, reload }: {
  site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void; reload: () => void;
}) {
  const [spam, setSpam] = useState<SpamWatch | null>(null);
  const [urls, setUrls] = useState('');
  const { refresh } = useJobs();
  const loadSpam = useCallback(() => backlinksApi.spam(site).then(setSpam).catch((e) => onError(errText(e))), [site, onError]);
  useEffect(() => { void loadSpam(); }, [loadSpam]);
  const bingJob = useJob('bing', site, (j) => {
    if (j.error) onError(j.error);
    else notify(`Bing: ${String(j.result?.links ?? 0)} links, ${String(j.result?.added ?? 0)} new.`);
    reload(); void loadSpam();
  });
  const brokenJob = useJob('broken_links', site, (j) => { if (j.error) onError(j.error); });
  const pages = ((brokenJob && !brokenJob.running ? brokenJob.result?.pages : null) ?? []) as BrokenPage[];

  const start = async (fn: () => Promise<unknown>) => {
    try { await fn(); await refresh(); } catch (e) { onError(errText(e)); }
  };
  const findBroken = () => {
    const list = urls.split(/\s+/).map((u) => u.trim()).filter(Boolean);
    if (!list.length) { onError('Paste at least one page address of another site.'); return; }
    void start(() => backlinksApi.broken(site, list));
  };
  const saveDisavow = async () => {
    try {
      const where = await download(backlinksApi.disavowPath(site), `${site}-disavow.txt`);
      if (where) notify(`Saved: ${where}`);
    } catch (e) { onError(errText(e)); }
  };

  return (
    <div className="grid">
      <section className="panel">
        <h2>Links from Bing</h2>
        <p className="small">Bing Webmaster Tools gives every link Bing knows to your site, free. The tool fetches them every week.</p>
        {spam && !spam.bing_key && (
          <p className="muted small">Add your free key first: Bing Webmaster Tools → Settings → API Access → Generate API Key, then
            Setup → Free data keys. Your site must be verified in Bing (you can import it from Search Console there).</p>
        )}
        {spam?.bing_last && <p className="muted small">Last fetched {when(spam.bing_last)}.</p>}
        {bingJob?.running ? <JobProgress job={bingJob} /> : (
          <button className="btn" disabled={!spam?.bing_key} onClick={() => void start(() => backlinksApi.bing(site))}>Get links from Bing now</button>
        )}
      </section>

      <section className="panel">
        <h2>Negative SEO watch</h2>
        {!spam ? <p className="muted small">Loading…</p> : (
          <>
            <p className="small">{spam.domains} sites link to you; {spam.new_30d} new in 30 days
              (a usual month: {spam.usual_month}).{spam.spike && <strong className="warn-text"> That is an unusual jump.</strong>}</p>
            {spam.spam_domains.length === 0 ? <p className="small ok-text">No spammy linking sites found.</p> : (
              <>
                <ul className="urls">
                  {spam.spam_domains.slice(0, 8).map((s) => (
                    <li key={s.domain} className="small"><strong>{s.domain}</strong>
                      <span className="muted"> · {s.why.join('; ')}{s.first_seen ? ` · since ${s.first_seen}` : ''}</span></li>
                  ))}
                </ul>
                {spam.spam_domains.length > 8 && <p className="muted small">…and {spam.spam_domains.length - 8} more.</p>}
                <p className="muted small">Google ignores most spam links by itself. Use a disavow file only after a manual action in
                  Search Console or a clear attack, and check every line first.</p>
                <button className="btn ghost" onClick={() => void saveDisavow()}>Download disavow file</button>
              </>
            )}
          </>
        )}
      </section>

      <section className="panel wide">
        <h2>Broken-link finder</h2>
        <p className="small">Paste pages of other sites that fit yours (resource lists, guides, supplier or partner pages), one per
          line. The tool finds their dead links and your page that could replace each one. A page with a fit is saved in
          Prospects, so you can write to them. Nothing is sent.</p>
        <textarea rows={3} value={urls} onChange={(e) => setUrls(e.target.value)} aria-label="Pages of other sites"
                  placeholder="https://example.org/useful-links" />
        {brokenJob?.running ? <JobProgress job={brokenJob} /> : (
          <button className="btn" onClick={findBroken}>Find dead links</button>
        )}
        {pages.map((p) => (
          <div key={p.page} className="small">
            <p><strong>{p.title || p.page}</strong>{' '}
              {p.skipped ? <span className="muted">· skipped: {p.skipped}</span>
                : <span className="muted">· {p.checked} links checked, {p.dead.length} dead{p.prospect ? ' · saved in Prospects' : ''}</span>}</p>
            <ul className="urls">
              {p.dead.map((d) => (
                <li key={d.dead_link}>{d.dead_link} <span className="muted">({d.why}{d.anchor ? `, "${d.anchor.replace(/^["'“”]+|["'“”]+$/g, '')}"` : ''})</span>
                  {d.our_page ? <> → offer <strong>{path(d.our_page) || '/'}</strong></> : <span className="muted"> · no page of yours fits</span>}</li>
              ))}
            </ul>
          </div>
        ))}
      </section>
    </div>
  );
}
