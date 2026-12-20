import { useCallback, useEffect, useMemo, useState } from 'react';
import { marketingApi, type ClaudeInfo, type LocalAiInfo, type MarketingResult, type MarketingSkill } from '../api';
import { claudeCostText } from '../claudeCost';
import { JobProgress, useJob, useJobs } from '../jobs';
import { errText, when } from '../util';

const EXAMPLES: Record<string, string> = {
  copywriting: 'Rewrite my homepage hero and the three sections under it so more visitors book.',
  'seo-audit': 'Why is my site not ranking? Start with the problems that matter most.',
  cro: 'Review my homepage and my main service page for conversion and propose the top fixes.',
  'cold-email': 'Write a 3-email cold sequence to local businesses that need a new website.',
  'marketing-council': 'Should I raise my prices or add a cheaper package first?',
  pricing: 'Work out how I should price and package my services.',
  'content-strategy': 'Plan my blog for the next three months.',
  'business-profile': 'Set up my business profile: interview me about what is missing.',
  competitors: 'Compare me with my main competitors and suggest a comparison page.',
  'ai-seo': 'How do I show up in ChatGPT and Google AI answers?',
};

/** Run one of the tool's marketing skills for this site. Free first: the local model (Ollama on this PC) does it by
 *  default, with the facts the tool gathers. Claude is optional, on the owner's own Claude Code login: it looks up
 *  the data itself and can propose website changes, which wait in Approvals. */
export default function Marketing({ site, notify, onError, go }: {
  site: string; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void; go: (screen: string) => void;
}) {
  const [skills, setSkills] = useState<MarketingSkill[] | null>(null);
  const [claude, setClaude] = useState<ClaudeInfo | null>(null);
  const [local, setLocal] = useState<LocalAiInfo | null>(null);
  const [engine, setEngine] = useState<'local' | 'claude'>('local');
  const [results, setResults] = useState<MarketingResult[]>([]);
  const [chosen, setChosen] = useState('copywriting');
  const [request, setRequest] = useState('');
  const [filter, setFilter] = useState('');
  const [open, setOpen] = useState<{ file: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const jobs = useJobs();

  const loadResults = useCallback(async () => {
    try { setResults((await marketingApi.results(site)).results); } catch (e) { onError(errText(e)); }
  }, [site, onError]);
  const show = useCallback(async (file: string) => {
    try { setOpen(await marketingApi.result(site, file)); } catch (e) { onError(errText(e)); }
  }, [site, onError]);
  useEffect(() => {
    marketingApi.skills().then((r) => { setSkills(r.skills); setClaude(r.claude); setLocal(r.local); }).catch((e) => onError(errText(e)));
  }, [onError]);
  useEffect(() => { void loadResults(); }, [loadResults]);
  // A run goes on while other screens are open; its result opens here when it is done.
  const job = useJob('marketing', site, (j) => {
    void loadResults();
    const file = (j.result as { file?: string } | null)?.file;
    if (file) void show(file);
  });

  const groups = useMemo(() => {
    const q = filter.trim().toLowerCase();
    const out = new Map<string, MarketingSkill[]>();
    for (const s of skills ?? []) {
      if (q && !s.id.includes(q) && !s.description.toLowerCase().includes(q)) continue;
      out.set(s.group, [...(out.get(s.group) ?? []), s]);
    }
    return out;
  }, [skills, filter]);

  const run = async () => {
    setBusy(true);
    try {
      await marketingApi.run(site, chosen, request, engine);
      await jobs.refresh();
      notify(`${engine === 'local' ? 'The local model' : 'Claude'} is working on it with the ${chosen} skill. `
        + 'You can open other screens; the result opens here.');
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };

  if (!skills) return <p className="muted">Loading…</p>;
  const skill = skills.find((s) => s.id === chosen);
  const running = busy || !!job?.running;
  const localOk = !!local && (local.vision_model !== null || local.models.length > 0 || (local.installed && !local.running));
  const ready = engine === 'local' ? localOk : !!claude?.installed;
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Marketing</h1>
          <p className="muted small">{skills.length} marketing specialists for this site: SEO, copy, conversion, emails, ads, pricing,
            strategy. They work from your business profile and this tool's real data. Free on the local model; Claude is
            optional. Nothing goes live without your approval.</p>
        </div>
      </div>
      <div className="mkt">
        <aside className="panel mkt-list" aria-label="Skills">
          <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="Find a skill" aria-label="Find a skill" />
          {[...groups.entries()].map(([g, list]) => (
            <div key={g} className="mkt-group">
              <span className="label">{g}</span>
              {list.map((s) => (
                <button key={s.id} className={s.id === chosen ? 'mkt-skill on' : 'mkt-skill'} aria-pressed={s.id === chosen}
                        onClick={() => setChosen(s.id)} title={s.description}>{s.id}</button>
              ))}
            </div>
          ))}
        </aside>
        <div className="mkt-main">
          <section className="panel">
            <h2>{chosen}</h2>
            <p className="muted small">{skill?.description}</p>
            <label className="mkt-ask">
              <span className="small">What should it do for {site}?</span>
              <textarea rows={4} value={request} onChange={(e) => setRequest(e.target.value)}
                        placeholder={EXAMPLES[chosen] ?? 'Describe what you want, as you would to a marketing specialist.'} />
            </label>
            <fieldset className="review-choice">
              <legend className="small">Who does it</legend>
              <label className="check small">
                <input type="radio" name="engine" checked={engine === 'local'} onChange={() => setEngine('local')} />
                {' '}<strong>Local model</strong> (free, on this PC)
              </label>
              <label className="check small">
                <input type="radio" name="engine" checked={engine === 'claude'} disabled={!claude?.installed} onChange={() => setEngine('claude')} />
                {' '}<strong>Claude</strong> (optional: looks up all the data itself and can propose website changes)
              </label>
            </fieldset>
            <p className="muted small">
              {engine === 'local'
                ? (localOk ? 'Free, nothing leaves this PC. The tool gives it your business profile, key pages, top problems '
                    + 'and Google searches. It writes drafts and plans; it cannot change the website. About 1–3 minutes.'
                  : (local?.note ?? 'Ollama is not set up on this PC.'))
                : `${claude ? claudeCostText(claude) : ''} Website changes it proposes wait in Approvals. About 2–10 minutes.`}
            </p>
            <div className="actions">
              <button className="btn primary" disabled={running || !request.trim() || !ready} onClick={() => void run()}>
                {running ? 'Working…' : 'Run'}</button>
              {!request.trim() && EXAMPLES[chosen] && (
                <button className="btn ghost small-btn" onClick={() => setRequest(EXAMPLES[chosen])}>Use the example</button>)}
            </div>
            {job?.running && <JobProgress job={job} />}
            {!job?.running && job?.error && <p className="warn-text small">Last run stopped: {job.error}</p>}
          </section>

          {open && (
            <section className="panel mkt-result">
              <div className="table-head">
                <h2>Result</h2>
                <button className="btn ghost small-btn" onClick={() => setOpen(null)}>Close</button>
              </div>
              {/proposed, waiting in Approvals/.test(open.text) && (
                <p className="small"><button className="btn small-btn" onClick={() => go('approvals')}>Open Approvals</button></p>)}
              <div className="mkt-text">{open.text}</div>
            </section>
          )}

          <section className="panel">
            <h2>Earlier results</h2>
            {results.length === 0 ? <p className="muted small">None yet for {site}.</p> : (
              <ul className="mkt-results">
                {results.map((r) => (
                  <li key={r.file}>
                    <button className="linkish" onClick={() => void show(r.file)}>
                      <strong>{r.skill}</strong> <span className="muted small">{r.at ? when(r.at) : ''}
                        {r.by ? ` · ${r.by}` : ''}{r.proposals ? ` · ${r.proposals} proposed` : ''}</span>
                      <br /><span className="small">{(r.request ?? '').slice(0, 140)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </>
  );
}
