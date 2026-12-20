import { useEffect, useState } from 'react';
import { inspectApi, type Inspection } from '../api';
import { Badge } from '../charts';
import { bytes, errText, grade, ms, path } from '../util';
import { Tile } from './Overview';

const SEV = { high: 'Error', medium: 'Warning', low: 'Notice' } as const;

type Section = 'content' | 'index' | 'schema' | 'social' | 'images' | 'links' | 'headers' | 'search';

export default function Inspector({ site, initialUrl, onError }: { site: string; initialUrl: string; onError: (m: string) => void }) {
  const [url, setUrl] = useState(initialUrl);
  const [render, setRender] = useState(false);
  const [pages, setPages] = useState<{ url: string; title: string | null }[]>([]);
  const [rep, setRep] = useState<Inspection | null>(null);
  const [busy, setBusy] = useState(false);
  const [section, setSection] = useState<Section>('content');

  useEffect(() => { inspectApi.pages(site).then((r) => setPages(r.pages)).catch(() => undefined); }, [site]);

  const run = async (target = url, withRender = render) => {
    if (!target.trim()) return;
    setBusy(true);
    try {
      setRep(await inspectApi.inspect(site, target.trim(), withRender));
      setSection('content');
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  // Opened from another screen with a URL: inspect it straight away.
  useEffect(() => { if (initialUrl) void run(initialUrl, false); }, [initialUrl]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Page inspector</h1>
          <p className="muted small">Everything about one page, checked live: can Google index it, and what it sees.</p>
        </div>
      </div>
      <form className="panel inspect-form" onSubmit={(e) => { e.preventDefault(); void run(); }}>
        <input type="url" list="crawled-pages" placeholder="https://… (any page, also a competitor's)" value={url}
               onChange={(e) => setUrl(e.target.value)} aria-label="Page address" required />
        <datalist id="crawled-pages">{pages.map((p) => <option key={p.url} value={p.url}>{p.title ?? ''}</option>)}</datalist>
        <label className="check" title="Loads the page in a browser to find content that only appears after JavaScript. Slower.">
          <input type="checkbox" checked={render} onChange={(e) => setRender(e.target.checked)} /> Also render with a browser
        </label>
        <button className="btn primary" disabled={busy}>{busy ? 'Inspecting…' : 'Inspect'}</button>
      </form>

      {rep && <Report rep={rep} section={section} setSection={setSection} inspect={(u) => { setUrl(u); void run(u, false); }} />}
    </>
  );
}

function Report({ rep, section, setSection, inspect }: {
  rep: Inspection; section: Section; setSection: (s: Section) => void; inspect: (u: string) => void;
}) {
  const h = rep.http;
  const c = rep.content;
  const sections: [Section, string, number | null][] = [
    ['content', 'Content', null],
    ['index', 'Indexability', rep.indexability.reasons.length || null],
    ['schema', 'Structured data', rep.structured_data ? rep.structured_data.jsonld.length + rep.structured_data.errors.length : null],
    ['social', 'Social', null],
    ['images', 'Images', rep.images?.total ?? null],
    ['links', 'Links', rep.links ? rep.links.internal + rep.links.external : null],
    ['headers', 'HTTP headers', null],
    ...(rep.site ? [['search', 'Search & speed', null] as [Section, string, null]] : []),
  ];
  return (
    <>
      <div className="grid">
        <section className="panel">
          <h2 className="break">{path(rep.url) || rep.url}</h2>
          <div className="verdict">
            {rep.indexability.indexable ? <Badge status="good">Indexable</Badge> : <Badge status="bad">Not indexable</Badge>}
            <span className="muted small">HTTP {h.status} · {h.response_ms} ms · {bytes(h.bytes)}{h.redirects.length ? ` · ${h.redirects.length} redirect(s)` : ''}</span>
          </div>
          {c && (
            <div className="serp">
              <div className="serp-title">{c.title || '(no title)'}</div>
              <div className="serp-url">{h.final_url ?? rep.url}</div>
              <div className="serp-desc">{c.meta_description || <em>No description: Google picks text from the page.</em>}</div>
            </div>
          )}
          {rep.site && (
            <div className="tiles inspect-tiles">
              <Tile label="Clicks" value={rep.site.search.clicks.toLocaleString()} />
              <Tile label="Impressions" value={rep.site.search.impressions.toLocaleString()} />
              <Tile label="Links in" value={String(new Set(rep.site.inbound_links.map((l) => l.url)).size)} hint="Other pages of this site that link here" />
              <Tile label="Speed" value={rep.site.speed?.performance != null ? String(rep.site.speed.performance) : '–'}
                    delta={rep.site.speed ? <Badge status={grade.score(rep.site.speed.performance)} /> : undefined} />
            </div>
          )}
        </section>
        <section className="panel">
          <h2>Findings</h2>
          {rep.summary && rep.summary.length > 0 ? (
            <ul className="findings">
              {rep.summary.map((f, i) => (
                <li key={i}><span className={`pill ${f.severity}`}>{SEV[f.severity]}</span> {f.text}</li>
              ))}
            </ul>
          ) : rep.summary ? <p><Badge status="good">No problems found</Badge></p>
            : <p className="muted">{rep.indexability.reasons.join('; ')}</p>}
          {rep.rendered && (
            <p className="muted small">
              Browser render: {!rep.rendered.available || rep.rendered.error ? rep.rendered.note ?? rep.rendered.error
                : rep.rendered.differences.length ? `${rep.rendered.differences.length} difference(s), listed above`
                : 'same as the plain HTML (good for AI crawlers that skip JavaScript)'}
            </p>
          )}
        </section>
      </div>

      {c && (
        <section className="panel table-panel">
          <div className="table-head">
            <div className="seg wrap" role="tablist" aria-label="Report sections">
              {sections.map(([id, label, n]) => (
                <button key={id} role="tab" aria-selected={section === id} className={section === id ? 'on' : ''} onClick={() => setSection(id)}>
                  {label}{n ? <span className="seg-count">{n}</span> : null}
                </button>
              ))}
            </div>
          </div>
          <div className="pad">
            {section === 'content' && <ContentPart rep={rep} />}
            {section === 'index' && <IndexPart rep={rep} />}
            {section === 'schema' && <SchemaPart rep={rep} />}
            {section === 'social' && <SocialPart rep={rep} />}
            {section === 'images' && <ImagesPart rep={rep} />}
            {section === 'links' && <LinksPart rep={rep} inspect={inspect} />}
            {section === 'headers' && <HeadersPart rep={rep} />}
            {section === 'search' && <SearchPart rep={rep} inspect={inspect} />}
          </div>
        </section>
      )}
      {!c && <section className="panel"><HeadersPart rep={rep} /></section>}
    </>
  );
}

function KV({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="kv">
      {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd dir="auto">{v ?? <span className="muted">–</span>}</dd></div>)}
    </dl>
  );
}

function ContentPart({ rep }: { rep: Inspection }) {
  const c = rep.content!;
  return (
    <div className="two-col">
      <KV rows={[
        ['Title', <>{c.title ?? '–'} <span className="muted small">({c.title_length} characters, aim for 30–60)</span></>],
        ['Description', <>{c.meta_description ?? '–'} <span className="muted small">({c.meta_description_length}, aim for 70–160)</span></>],
        ['H1', c.h1s.length ? c.h1s.join(' | ') : '–'],
        ['Words', c.main_words != null
          ? `${c.main_words.toLocaleString()} in the page's own content (${c.word_count.toLocaleString()} with menus and footer)`
          : c.word_count.toLocaleString()],
        ['Language', c.lang],
        ['Mobile viewport', c.viewport ? 'yes' : 'missing'],
        ['Canonical', c.canonical],
        ['Language versions', rep.hreflang?.length ? rep.hreflang.map((x) => `${x.lang}: ${path(x.url)}`).join(', ') : null],
      ]} />
      <div>
        <div className="label">Heading outline</div>
        {c.headings.length === 0 ? <p className="muted">No headings.</p> : (
          <ol className="outline-tree">
            {c.headings.map((x, i) => <li key={i} style={{ paddingLeft: `${(x.level - 1) * 14}px` }} dir="auto"><span className="hl">H{x.level}</span> {x.text || <em className="muted">(empty)</em>}</li>)}
          </ol>
        )}
      </div>
    </div>
  );
}

function IndexPart({ rep }: { rep: Inspection }) {
  const c = rep.content;
  return (
    <>
      {rep.indexability.indexable ? <p><Badge status="good">Google can index this page</Badge></p> : (
        <ul className="findings">{rep.indexability.reasons.map((r) => <li key={r}><Badge status="bad">Blocks indexing</Badge> {r}</li>)}</ul>
      )}
      <KV rows={[
        ['HTTP status', String(rep.http.status)],
        ['robots.txt', rep.robots_txt.note],
        ['Meta robots', c?.meta_robots ?? 'not set (index, follow)'],
        ['X-Robots-Tag', c?.x_robots_tag ?? rep.http.headers['x-robots-tag'] ?? 'not set'],
        ['Canonical', c?.canonical ? (c.canonical === (rep.http.final_url ?? rep.url) ? 'points to itself' : c.canonical) : 'not set'],
        ['Redirects', rep.http.redirects.length ? rep.http.redirects.map((r) => `${r.status} ${r.url}`).join(' → ') + ` → ${rep.http.final_url}` : 'none'],
      ]} />
    </>
  );
}

function SchemaPart({ rep }: { rep: Inspection }) {
  const sd = rep.structured_data!;
  if (!sd.jsonld.length && !sd.errors.length && !sd.microdata.length) {
    return <p className="muted">No structured data. Organization, Article, Product, FAQ or Breadcrumb markup helps Google and AI answers understand the page.</p>;
  }
  return (
    <>
      {sd.errors.map((e) => <p key={e.block}><Badge status="bad">Broken</Badge> Block {e.block}: {e.error}</p>)}
      <table className="data">
        <thead><tr><th>Type</th><th>Required fields missing</th><th>Recommended missing</th><th>Fields present</th></tr></thead>
        <tbody>
          {sd.jsonld.map((i, k) => (
            <tr key={k}>
              <td><strong>{i.type}</strong><div className="muted small">block {i.block}</div></td>
              <td>{i.missing_required.length ? <Badge status="bad">{i.missing_required.join(', ')}</Badge> : <Badge status="good">none</Badge>}</td>
              <td className="small">{i.missing_recommended.join(', ') || '–'}</td>
              <td className="small muted">{i.fields.join(', ')}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {sd.microdata.length > 0 && <p className="small">Microdata: {sd.microdata.join(', ')}</p>}
    </>
  );
}

function SocialPart({ rep }: { rep: Inspection }) {
  const s = rep.social!;
  const og = s.open_graph;
  return (
    <div className="two-col">
      <div className="og-card">
        {/* The image itself is not loaded: pages are untrusted and remote images would leak that you looked. */}
        <div className={og['og:image'] ? 'og-img' : 'og-img empty'}>
          {og['og:image'] ? <a href={og['og:image']} target="_blank" rel="noreferrer noopener">Open the share image</a> : 'No share image (og:image)'}
        </div>
        <div className="og-text">
          <div className="muted small">{(() => { try { return new URL(og['og:url'] ?? rep.url).hostname; } catch { return ''; } })()}</div>
          <strong>{og['og:title'] ?? rep.content?.title ?? '(no title)'}</strong>
          <div className="small muted">{og['og:description'] ?? rep.content?.meta_description ?? ''}</div>
        </div>
      </div>
      <div>
        {s.missing.length > 0 && <p><Badge status="warn">Missing</Badge> {s.missing.join(', ')}</p>}
        <KV rows={[...Object.entries(og), ...Object.entries(s.twitter)].map(([k, v]) => [k, v] as [string, React.ReactNode])} />
      </div>
    </div>
  );
}

function ImagesPart({ rep }: { rep: Inspection }) {
  const im = rep.images!;
  return (
    <>
      <p className="small">{im.total} images · {im.missing_alt} without alt text · {im.missing_size} without width/height</p>
      <div className="scroll-x">
        <table className="data">
          <thead><tr><th>Image</th><th>Alt text</th><th>Size set</th><th>Lazy</th></tr></thead>
          <tbody>
            {im.items.map((x, i) => (
              <tr key={i}>
                <td className="url-cell small">{x.src ? <a href={x.src} target="_blank" rel="noreferrer noopener">{path(x.src)}</a> : '–'}</td>
                <td dir="auto">{x.alt === null ? <Badge status="bad">missing</Badge> : x.alt === '' ? <span className="muted">empty (decorative)</span> : x.alt}</td>
                <td>{x.has_size ? 'yes' : <Badge status="warn">no</Badge>}</td>
                <td>{x.lazy ? 'yes' : 'no'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function LinksPart({ rep, inspect }: { rep: Inspection; inspect: (u: string) => void }) {
  const [only, setOnly] = useState<'all' | 'internal' | 'external'>('all');
  const l = rep.links!;
  const items = l.items.filter((x) => only === 'all' || (only === 'internal') === x.internal);
  return (
    <>
      <div className="filters">
        {(['all', 'internal', 'external'] as const).map((f) => (
          <button key={f} className={only === f ? 'chip on' : 'chip'} onClick={() => setOnly(f)}>
            {f === 'all' ? `All ${l.internal + l.external}` : f === 'internal' ? `Internal ${l.internal}` : `External ${l.external}`}
          </button>
        ))}
      </div>
      <div className="scroll-x">
        <table className="data">
          <thead><tr><th>Link</th><th>Anchor text</th><th>Type</th><th /></tr></thead>
          <tbody>
            {items.map((x, i) => (
              <tr key={i}>
                <td className="url-cell small"><a href={x.url} target="_blank" rel="noreferrer noopener">{x.internal ? path(x.url) : x.url}</a></td>
                <td dir="auto">{x.anchor || <span className="muted">(no text)</span>}</td>
                <td className="small">{[x.internal ? 'internal' : 'external', x.nofollow && 'nofollow', x.sponsored && 'sponsored', x.ugc && 'ugc'].filter(Boolean).join(', ')}</td>
                <td>{x.internal && <button className="btn small-btn" onClick={() => inspect(x.url)}>Inspect</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function HeadersPart({ rep }: { rep: Inspection }) {
  const h = rep.http;
  return <KV rows={[['Status', `${h.status} (${h.http_version})`], ['Response time', ms(h.response_ms)], ['Size', bytes(h.bytes)],
    ...Object.entries(h.headers).map(([k, v]) => [k, <code key={k} className="wrap-code">{v}</code>] as [string, React.ReactNode])]} />;
}

function SearchPart({ rep, inspect }: { rep: Inspection; inspect: (u: string) => void }) {
  const s = rep.site!;
  const linksIn = [...new Map(s.inbound_links.map((l) => [l.url, l])).values()];
  return (
    <div className="two-col">
      <div>
        <div className="label">Top searches for this page</div>
        {s.search.queries.length === 0 ? <p className="muted">No Search Console data for this page.</p> : (
          <table className="data">
            <thead><tr><th>Search</th><th className="num">Position</th><th className="num">Clicks</th><th className="num">Impr.</th></tr></thead>
            <tbody>{s.search.queries.map((q) => (
              <tr key={q.query}><td dir="auto">{q.query}</td><td className="num">{q.position ?? '–'}</td><td className="num">{q.clicks}</td><td className="num">{q.impressions}</td></tr>
            ))}</tbody>
          </table>
        )}
        {s.issues.length > 0 && <>
          <div className="label">Open audit issues</div>
          <ul className="findings">{s.issues.map((i, k) => <li key={k}><span className={`pill ${i.severity}`}>{SEV[i.severity]}</span> {i.title}</li>)}</ul>
        </>}
      </div>
      <div>
        <div className="label">Pages linking here ({linksIn.length})</div>
        {linksIn.length === 0 ? <p className="muted">None: this page is an orphan. Add links from related pages.</p> : (
          <ul className="urls">{linksIn.map((l) => (
            <li key={l.url}><button className="linklike" onClick={() => inspect(l.url)}>{path(l.url)}</button>{l.anchor && <span className="muted"> “{l.anchor}”</span>}</li>
          ))}</ul>
        )}
        {s.speed && <>
          <div className="label">Latest speed test ({s.speed.device})</div>
          <p className="small">Score {s.speed.performance ?? '–'} · LCP {ms(s.speed.field?.lcp_ms ?? s.speed.lcp_ms)} · CLS {(s.speed.field?.cls ?? s.speed.cls)?.toFixed(2) ?? '–'}</p>
        </>}
      </div>
    </div>
  );
}
