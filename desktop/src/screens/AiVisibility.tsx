import { Fragment, useCallback, useEffect, useState } from 'react';
import { addonsApi, aiApi, type AiVisibility as Data } from '../api';
import { Badge, HBars } from '../charts';
import { errText, path, when } from '../util';
import { Empty, Tile } from './Overview';
import CrawlerVisits from './CrawlerVisits';

const ENGINE: Record<string, string> = { claude: 'Claude', chatgpt: 'ChatGPT', perplexity: 'Perplexity', gemini: 'Gemini',
  google_ai_overviews: 'Google AI Overviews', bing_copilot: 'Copilot', other: 'Other' };
const pct = (n: number, d: number) => (d ? `${Math.round((n / d) * 100)}%` : '–');

const BUCKET: Record<string, string> = { brand: 'About you', comparison: 'Comparison', alternatives: 'Alternatives',
  problem: 'Problem', cost: 'Prices and costs', discovery: 'Finding a provider', use_case: 'How-to / use case', other: 'Other' };

export default function AiVisibility({ site, notify, onError }: { site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [d, setD] = useState<Data | null>(null);
  const [newPrompt, setNewPrompt] = useState('');
  const [open, setOpen] = useState<number | null>(null);
  const [rec, setRec] = useState({ prompt: '', engine: 'chatgpt', answer: '', sources: '' });
  const [copied, setCopied] = useState(false);
  const load = useCallback(() => aiApi.get(site).then(setD).catch((e) => onError(errText(e))), [site, onError]);
  useEffect(() => { void load(); }, [load]);

  const add = async (p: string) => {
    try { await aiApi.addPrompt(site, p); setNewPrompt(''); await load(); } catch (e) { onError(errText(e)); }
  };
  const remove = async (id: number) => {
    try { await aiApi.removePrompt(site, id); await load(); } catch (e) { onError(errText(e)); }
  };
  const record = async () => {
    try {
      const r = await aiApi.record(site, { ...rec, sources: rec.sources.split(/\s+/).filter(Boolean) });
      notify(`Saved. ${r.cited ? 'Your site was cited.' : r.mentioned ? 'Your brand was named, but not cited.' : 'Your site was not cited.'}`
        + (r.competitors.length ? ` ${r.cited ? 'Also cited' : 'Cited instead'}: ${r.competitors.slice(0, 3).join(', ')}.` : ''));
      setRec({ ...rec, answer: '', sources: '' });
      await load();
    } catch (e) { onError(errText(e)); }
  };
  const ask = `Use seo-command-center to run my AI visibility checks for ${site}.`;
  const [apiEngines, setApiEngines] = useState<string[]>([]);
  const [checking, setChecking] = useState(false);
  useEffect(() => {
    addonsApi.list().then((r) => setApiEngines(r.addons.filter((a) => a.active && a.id !== 'dataforseo')
      .map((a) => (a.id === 'anthropic' ? 'Claude' : 'Perplexity')))).catch(() => undefined);
  }, []);
  const runApi = async () => {
    setChecking(true);
    try {
      const r = await addonsApi.aiChecks(site);
      notify(`${r.checked} answer(s) recorded, $${r.spent.toFixed(3)} spent.${r.stopped ? ` ${r.stopped}` : ''}${r.errors.length ? ` ${r.errors.join(' ')}` : ''}`,
        r.errors.length > 0 && r.checked === 0);
      await load();
    } catch (e) { onError(errText(e)); } finally { setChecking(false); }
  };

  if (!d) return <p className="muted">Loading…</p>;
  const t = d.totals;
  const engines = Object.keys(d.by_engine).sort();
  return (
    <>
      <div className="page-head">
        <div>
          <h1>AI visibility</h1>
          <p className="muted small">Do AI assistants cite you when people ask about what you do? Tracked prompts, each engine's answer, and who gets cited instead.</p>
        </div>
      </div>

      <section className="panel ask-claude">
        <div>
          <strong>Let Claude run the checks.</strong> In Claude Desktop, say:
          <code className="ask">{ask}</code>
          <span className="muted small">Claude searches the web for each due prompt and records its answer here. It runs on your Claude plan: no API key, no extra cost.</span>
        </div>
        <button className="btn" onClick={() => { void navigator.clipboard?.writeText(ask).then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); }); }}>
          {copied ? 'Copied' : 'Copy'}</button>
      </section>
      {apiEngines.length > 0 && (
        <section className="panel paid-box">
          <div>
            <strong>Automatic checks</strong> <span className="tag">paid · {apiEngines.join(' + ')}</span>
            <div className="muted small">The nightly job asks due questions weekly through your API add-ons, within each monthly cap.
              Each question is billed to your own {apiEngines.join(' / ')} API key (set under Add-ons), not your Claude plan.</div>
          </div>
          <button className="btn primary" disabled={checking || t.due === 0} onClick={() => void runApi()}>
            {checking ? 'Asking…' : t.due === 0 ? 'Nothing due' : `Check ${t.due} due question${t.due === 1 ? '' : 's'} now`}</button>
        </section>
      )}

      <div className="grid">
        <section className="panel">
          <h2>Overview</h2>
          <div className="tiles">
            <Tile label="Prompts" value={String(t.prompts)} />
            <Tile label="Cited" value={pct(t.unbranded_cited ?? t.cited, t.unbranded_answers ?? t.answers)}
                  hint="Share of latest answers to questions that don't name you which list one of your pages as a source" />
            <Tile label="Mentioned" value={pct(t.unbranded_mentioned ?? t.mentioned, t.unbranded_answers ?? t.answers)}
                  hint="Share of latest answers to questions that don't name you which name your business" />
            {t.stable_share !== null && t.stable_share !== undefined &&
              <Tile label="Stable answers" value={`${Math.round(t.stable_share * 100)}%`} hint="Questions checked twice or more in 30 days where every run agreed on naming you or not" />}
            <Tile label="Due for a check" value={String(t.due)} hint="Not checked in the last 7 days" />
            <Tile label="Gaps" value={String(t.gaps)} hint="Prompts where competitors are cited and you are not" />
          </div>
        </section>
        <section className="panel">
          <h2>Who gets cited</h2>
          {d.share_of_voice.length === 0 ? <p className="muted small">Appears after the first recorded answers.</p> : (
            <HBars label="Domains cited across the latest answers"
                   rows={[{ name: 'You', value: t.cited }, ...d.share_of_voice.slice(0, 7).map((s) => ({ name: s.domain, value: s.answers }))]} />
          )}
        </section>
      </div>

      {engines.length > 0 && (
        <section className="panel table-panel">
          <div className="table-head"><h2>By engine</h2></div>
          <table className="data">
            <thead><tr><th>Engine</th><th className="num">Prompts checked</th><th className="num">Cited</th><th className="num">Mentioned</th></tr></thead>
            <tbody>{engines.map((e) => {
              const x = d.by_engine[e];
              return <tr key={e}><td>{ENGINE[e] ?? e}</td><td className="num">{x.checked}</td>
                <td className="num">{x.cited} ({pct(x.cited, x.checked)})</td><td className="num">{x.mentioned} ({pct(x.mentioned, x.checked)})</td></tr>;
            })}</tbody>
          </table>
        </section>
      )}

      <section className="panel table-panel">
        <div className="table-head">
          <h2>Tracked prompts</h2>
          <form className="filters" onSubmit={(e) => { e.preventDefault(); if (newPrompt.trim()) void add(newPrompt.trim()); }}>
            <input placeholder="e.g. best web design agency for startups" value={newPrompt} onChange={(e) => setNewPrompt(e.target.value)}
                   aria-label="New prompt" maxLength={300} />
            <button className="btn primary">Add prompt</button>
          </form>
        </div>
        {d.prompts.length === 0 ? <div className="pad"><Empty text="No prompts yet. Add the questions a customer would ask an AI assistant, or pick suggestions below." /></div> : (
          <div className="scroll-x">
            <table className="data">
              <thead><tr><th>Prompt</th>{engines.map((e) => <th key={e}>{ENGINE[e] ?? e}</th>)}<th>Cited instead</th><th>Last check</th><th /></tr></thead>
              <tbody>
                {d.prompts.map((p) => {
                  const comps = [...new Set(Object.values(p.engines).flatMap((a) => a.competitors))];
                  return (
                    <Fragment key={p.id}>
                      <tr className="row" onClick={() => setOpen(open === p.id ? null : p.id)}>
                        <td dir="auto"><button className="linklike" aria-expanded={open === p.id}>{p.prompt}</button>
                          {p.gap && <div className="warn-text">Competitors cited, you are not</div>}
                          <div className="muted small">{BUCKET[p.bucket ?? ''] ?? ''}{p.branded ? ' · names you (left out of the headline)' : ''}
                            {p.runs && p.runs.count > 0 && ` · named in ${p.runs.named} of ${p.runs.count} checks (30 days)`}
                            {p.runs?.stable === false && ' · answers vary'}{p.runs?.lost && ' · lost to competitors'}</div></td>
                        {engines.map((e) => {
                          const a = p.engines[e];
                          return <td key={e}>{!a ? <span className="muted small">not checked</span>
                            : a.cited ? <Badge status="good">{`Cited${a.position ? ` #${a.position}` : ''}`}</Badge>
                            : a.mentioned ? <Badge status="warn">Named</Badge> : <Badge status="bad">Not cited</Badge>}</td>;
                        })}
                        <td className="small">{comps.slice(0, 3).join(', ') || '–'}</td>
                        <td className="small">{p.last_checked ? when(p.last_checked) : <span className="muted">never</span>}{p.due && p.last_checked && <div className="muted">due</div>}</td>
                        <td><button className="btn ghost small-btn" onClick={(ev) => { ev.stopPropagation(); void remove(p.id); }}>Remove</button></td>
                      </tr>
                      {open === p.id && (
                        <tr className="detail"><td colSpan={engines.length + 4}>
                          {Object.keys(p.engines).length === 0 ? <p className="muted small">No answers recorded yet.</p> : (
                            <div className="two-col">{Object.entries(p.engines).map(([e, a]) => (
                              <div key={e}>
                                <div className="label">{ENGINE[e] ?? e} · {when(a.checked_at)}</div>
                                <p className="small" dir="auto">{a.excerpt || '–'}</p>
                                {a.cited_urls.length > 0 && <p className="small">Your pages cited: {a.cited_urls.map((u) => path(u) || '/').join(', ')}</p>}
                                {a.competitors.length > 0 && <p className="small muted">Also cited: {a.competitors.join(', ')}</p>}
                              </div>
                            ))}</div>
                          )}
                        </td></tr>
                      )}
                    </Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <div className="grid">
        <section className="panel">
          <h2>Record an answer yourself</h2>
          <p className="muted small">Asked ChatGPT, Perplexity or Gemini? Paste its answer and the source links; the tool works out whether you were cited.</p>
          <form className="record-form" onSubmit={(e) => { e.preventDefault(); void record(); }}>
            <input list="ai-prompts" placeholder="Prompt you asked" value={rec.prompt} onChange={(e) => setRec({ ...rec, prompt: e.target.value })} required aria-label="Prompt" />
            <datalist id="ai-prompts">{d.prompts.map((p) => <option key={p.id} value={p.prompt} />)}</datalist>
            <select value={rec.engine} onChange={(e) => setRec({ ...rec, engine: e.target.value })} aria-label="Engine">
              {d.engines.map((e) => <option key={e} value={e}>{ENGINE[e] ?? e}</option>)}
            </select>
            <textarea rows={4} placeholder="Paste the answer" value={rec.answer} onChange={(e) => setRec({ ...rec, answer: e.target.value })} required aria-label="Answer" />
            <textarea rows={3} placeholder="Source links, one per line" value={rec.sources} onChange={(e) => setRec({ ...rec, sources: e.target.value })} aria-label="Sources" />
            <button className="btn primary">Save answer</button>
          </form>
        </section>
        <section className="panel">
          <h2>Suggested prompts</h2>
          {d.suggestions.length === 0 ? <p className="muted small">Suggestions come from the question searches in your Search Console data.</p> : (
            <ul className="suggest">{d.suggestions.map((s) => (
              <li key={s}><button className="btn small-btn" onClick={() => void add(s)}>+ Track</button><span dir="auto">{s}</span></li>
            ))}</ul>
          )}
          {d.bing.by_month.length > 0 && (
            <>
              <div className="label">Copilot citations (Bing Webmaster Tools import)</div>
              <ul className="urls">{d.bing.by_month.filter((m) => m.engine === 'bing_copilot').slice(0, 6).map((m) => (
                <li key={m.month}>{m.month}: {m.citations}</li>
              ))}</ul>
            </>
          )}
        </section>
      </div>
      <CrawlerVisits site={site} notify={notify} onError={onError} />
    </>
  );
}
