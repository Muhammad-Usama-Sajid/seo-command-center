import { useMemo, useState } from 'react';
import { api, fixesApi, type CodeDiff, type Proposal, type Site } from '../api';
import { show, wordDiff } from '../diff';
import { errText, hostOf, path, when } from '../util';

// Changes whose value is an object, not a text: shown as a sentence, never as JSON.
export const isStructured = (kind: string) => kind === 'redirect' || kind === 'internal_link';

export function describe(p: Proposal): string {
  const v = (p.after_value ?? {}) as Record<string, unknown>;
  if (p.kind === 'redirect') return `Send visitors on to ${path(String(v.to ?? ''))} (${String(v.status ?? 301)} redirect)`;
  if (p.kind === 'internal_link') return `Turn the words "${String(v.anchor ?? '')}" into a link to ${path(String(v.target ?? ''))}`;
  if (p.kind === 'new_post') return String(v.title ?? p.summary);
  return show(p.after_value);
}

interface Post { title: string; description?: string; slug: string; body: string;
  faq?: { q: string; a: string }[]; sources?: string[]; tags?: string[] }

function PostPreview({ post }: { post: Post }) {
  const [open, setOpen] = useState(false);
  const words = post.body.split(/\s+/).filter(Boolean).length;
  const sections = post.body.split('\n').filter((l) => l.startsWith('## ')).map((l) => l.slice(3));
  return (
    <div className="post-preview">
      <div className="serp">
        <div className="serp-title">{post.title}</div>
        <div className="serp-url">/blog/{post.slug}/</div>
        <div className="serp-desc">{post.description}</div>
      </div>
      <p className="muted small">
        {words.toLocaleString()} words · {sections.length} sections
        {post.faq?.length ? ` · ${post.faq.length} FAQ` : ''}{post.tags?.length ? ` · tags: ${post.tags.join(', ')}` : ''}
      </p>
      {sections.length > 0 && <ol className="outline">{sections.map((s, i) => <li key={i}>{s}</li>)}</ol>}
      <button className="btn ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? 'Hide full text' : 'Read full text'}
      </button>
      {open && <pre className="value post-body">{post.body}{post.faq?.length
        ? '\n\n## Frequently asked questions\n' + post.faq.map((f) => `\n### ${f.q}\n${f.a}\n`).join('') : ''}</pre>}
      {post.sources && post.sources.length > 0 && (
        <p className="small">Sources: {post.sources.map((s, i) => (
          <a key={i} href={s} target="_blank" rel="noreferrer noopener">{hostOf(s)}{i < post.sources!.length - 1 ? ', ' : ''}</a>
        ))}</p>
      )}
    </div>
  );
}
interface CodeValue {
  branch: string; files?: string[]; stat?: string; refs?: string[];
  fixed?: { ref?: string; what?: string }[]; needs_owner?: { ref?: string; why?: string }[]; summary?: string;
  rule_fixed?: { ref: string; what: string; proof?: string; partial?: string | null }[];
  proof?: { files_checked: number; edits_undone: number }; live_checks?: unknown[];
}

/** Code fixes made on a review branch (rules first, then Claude Code): what was fixed, how it was checked,
 *  which files, and the full diff. */
function CodeChange({ id, value }: { id: number; value: CodeValue }) {
  const [diff, setDiff] = useState<CodeDiff | null>(null);
  const [open, setOpen] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const show = async () => {
    setOpen(!open);
    if (!diff && !open) {
      try { setDiff(await fixesApi.diff(id)); } catch (e) { setErr(errText(e)); }
    }
  };
  return (
    <div className="code-change">
      <p className="small"><strong>{value.files?.length ?? 0} file(s)</strong> on branch <code>{value.branch}</code>
        {value.stat ? ` · ${value.stat}` : ''}. Approving adds this exact diff to the site's code as one commit
        (Roll back undoes it).</p>
      {(value.rule_fixed?.length ?? 0) > 0 && <>
        <p className="small"><strong>Fixed by rules (no AI)</strong></p>
        <ul className="small">{value.rule_fixed!.map((f, i) =>
          <li key={i}><span className="ref">{f.ref}</span> {f.what}{f.partial ? <span className="muted"> (not all: {f.partial})</span> : null}</li>)}</ul>
        <p className="small proof-note"><strong>Checked before you approve:</strong> {value.proof?.files_checked ?? 0} edit(s)
          tested with the audit's own checks. Each problem is gone, and nothing else on the page changed (title,
          description, headings, links, text, structured data).{(value.proof?.edits_undone ?? 0) > 0
            ? ` ${value.proof!.edits_undone} edit(s) failed that test and were undone.` : ''}
          {(value.live_checks?.length ?? 0) > 0 && ` After publishing, ${value.live_checks!.length} checks run on the live pages (History shows the result).`}</p>
      </>}
      {(value.fixed?.length ?? 0) > 0 && <>
        {(value.rule_fixed?.length ?? 0) > 0 && <p className="small"><strong>Fixed by Claude</strong></p>}
        <ul className="small">{value.fixed!.map((f, i) =>
          <li key={i}>{f.ref && <span className="ref">{f.ref}</span>} {f.what}</li>)}</ul>
      </>}
      {(value.needs_owner?.length ?? 0) > 0 && <>
        <p className="small"><strong>Not changed, needs you:</strong></p>
        <ul className="small">{value.needs_owner!.map((f, i) => <li key={i}>{f.ref && <span className="ref">{f.ref}</span>} {f.why}</li>)}</ul>
      </>}
      <button className="btn ghost" aria-expanded={open} onClick={() => void show()}>{open ? 'Hide the code changes' : 'Show the code changes'}</button>
      {err && <p className="error-text">{err}</p>}
      {open && diff && (
        <pre className="code-diff" aria-label="Code changes">{diff.diff.split('\n').map((line, i) => (
          <span key={i} className={line.startsWith('+') && !line.startsWith('+++') ? 'add'
            : line.startsWith('-') && !line.startsWith('---') ? 'del' : line.startsWith('diff ') || line.startsWith('@@') ? 'hunk' : undefined}>
            {line}{'\n'}</span>))}{diff.truncated ? '\n… (diff cut short; see the branch in the repository)' : ''}</pre>
      )}
    </div>
  );
}

const RISK_RULE: Record<string, string> = {
  low: 'Low risk: can be batch-approved',
  medium: 'Medium risk: review one by one',
  high: 'High risk: needs typed confirmation',
};

// --------------------------------------------------------------------------- queue

export default function Approvals({ proposals, sites, notify, onError }: {
  proposals: Proposal[]; sites: Site[]; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void;
}) {
  const lowBySite = useMemo(() => {
    const m = new Map<string, number>();
    for (const p of proposals) if (p.risk === 'low') m.set(p.site, (m.get(p.site) ?? 0) + 1);
    return m;
  }, [proposals]);

  if (proposals.length === 0) {
    return (
      <div className="empty">
        <h2>Nothing waiting for you</h2>
        <p className="muted">
          Proposals appear here when Claude (via the MCP server) or <code>seo propose</code> suggests a change.
          Nothing reaches a live site until you approve it here.
        </p>
        {sites.length === 0 && <p className="muted">No sites yet: <code>seo site add &lt;name&gt; &lt;url&gt;</code></p>}
      </div>
    );
  }

  const batch = async (site: string) => {
    try {
      const shown = proposals.filter((p) => p.site === site && p.risk === 'low').map((p) => p.id);
      const r = await api.approveLowRisk(site, shown);
      notify(`Approved ${r.approved.length} low-risk change${r.approved.length === 1 ? '' : 's'} on ${site}. Publish them from History.`);
    } catch (e) { onError(errText(e)); }
  };

  return (
    <>
      <div className="queue-head">
        <h2>{proposals.length} change{proposals.length === 1 ? '' : 's'} waiting</h2>
        <div className="batch">
          {[...lowBySite].map(([site, n]) => (
            <button key={site} className="btn" onClick={() => void batch(site)}>
              Approve {n} low-risk on {site}
            </button>
          ))}
        </div>
      </div>
      <ul className="cards">
        {proposals.map((p) => <ProposalCard key={p.id} p={p} site={sites.find((s) => s.name === p.site)} notify={notify} />)}
      </ul>
    </>
  );
}

function ProposalCard({ p, site, notify }: { p: Proposal; site?: Site; notify: (m: string, bad?: boolean) => void }) {
  const [mode, setMode] = useState<'view' | 'edit' | 'reject'>('view');
  const [draft, setDraft] = useState(show(p.after_value));
  const [reason, setReason] = useState('');
  const [phrase, setPhrase] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const canPublish = !!site?.publishing;
  const edited = mode === 'edit' && draft !== show(p.after_value);
  const structured = isStructured(p.kind);
  const after = mode === 'edit' ? draft : describe(p);
  const needsPhrase = p.risk === 'high';
  const phraseOk = !needsPhrase || phrase.trim() === p.confirmation_phrase;

  const run = async (fn: () => Promise<unknown>, msg: string) => {
    setBusy(true);
    setErr(null);
    try { await fn(); notify(msg); } catch (e) {
      // The approval may have been saved even though publishing failed: refresh and say so.
      notify(`#${p.id}: ${errText(e)}`, true);
      setErr(errText(e));
    } finally { setBusy(false); }
  };

  const approve = (publish: boolean) => run(
    () => api.approve(p.id, {
      edited_value: edited ? (p.kind === 'schema_jsonld' ? draft : draft) : undefined,
      typed_confirmation: needsPhrase ? phrase.trim() : undefined,
      publish,
    }),
    publish ? `#${p.id} approved and published.` : `#${p.id} approved. Publish it from History.`,
  );

  return (
    <li className={`card risk-${p.risk}`}>
      <div className="card-head">
        <span className={`pill ${p.risk}`} title={RISK_RULE[p.risk]}>{p.risk} risk</span>
        <strong>{p.label}</strong>
        <span className="muted">#{p.id} · {p.site}</span>
      </div>
      <a className="url" href={p.url} target="_blank" rel="noreferrer noopener">{path(p.url)}</a>
      {p.reason && <p className="reason">{p.reason}</p>}
      {p.issue && <p className="issue muted">Fixes: {p.issue.title}</p>}

      {p.kind === 'code_change' ? <CodeChange id={p.id} value={p.after_value as CodeValue} /> : p.kind === 'new_post' ? <PostPreview post={p.after_value as Post} /> : <div className="diff">
        <div className="col">
          <div className="label">Now</div>
          <pre className="value before" dir="auto">{p.before_value
            || <span className="muted">{p.kind === 'internal_link' ? 'These words are not a link yet' : '(empty)'}</span>}</pre>
        </div>
        <div className="col">
          <div className="label">Proposed{edited && ' (your edit)'}</div>
          {mode === 'edit' ? (
            <textarea dir="auto" value={draft} onChange={(e) => setDraft(e.target.value)} rows={p.kind === 'schema_jsonld' ? 10 : 3}
                      aria-label="Your version" />
          ) : (
            <pre className="value after" dir="auto">
              {structured ? <span className="ins">{after}</span> : wordDiff(p.before_value ?? '', after).map((part, i) =>
                part.kind === 'del' ? null
                  : <span key={i} className={part.kind === 'add' ? 'ins' : undefined}>{part.text}</span>)}
            </pre>
          )}
          {(p.kind === 'title' || p.kind === 'meta_description') && (
            <div className="muted small">{after.length} characters{p.kind === 'title' ? ' (aim for 30–60)' : ' (aim for 70–160)'}</div>
          )}
        </div>
      </div>}

      <p className="muted small">
        Proposed by {p.created_by ?? 'unknown'}{p.ai_model ? ` (${p.ai_model})` : ''} · {when(p.created_at)}
      </p>

      {mode === 'reject' ? (
        <div className="actions">
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why? (teaches future proposals)"
                 aria-label="Reason for rejecting" autoFocus />
          <button className="btn danger" disabled={busy || !reason.trim()}
                  onClick={() => void run(() => api.reject(p.id, reason.trim()), `#${p.id} rejected.`)}>Reject</button>
          <button className="btn ghost" onClick={() => setMode('view')}>Cancel</button>
        </div>
      ) : (
        <div className="actions">
          {needsPhrase && (
            <label className="confirm">
              Type <code>{p.confirmation_phrase}</code>
              <input value={phrase} onChange={(e) => setPhrase(e.target.value)} aria-label="Typed confirmation" />
            </label>
          )}
          {canPublish && (
            <button className="btn primary" disabled={busy || !phraseOk} onClick={() => void approve(true)}>
              {edited ? 'Approve edit & publish' : 'Approve & publish'}
            </button>
          )}
          <button className={canPublish ? 'btn' : 'btn primary'} disabled={busy || !phraseOk} onClick={() => void approve(false)}>
            {edited ? 'Approve edit' : 'Approve'}
          </button>
          {p.kind === 'new_post' || p.kind === 'code_change' || structured ? null : mode === 'edit'
            ? <button className="btn ghost" onClick={() => { setMode('view'); setDraft(show(p.after_value)); }}>Discard edit</button>
            : <button className="btn ghost" onClick={() => setMode('edit')}>Edit</button>}
          <button className="btn ghost" onClick={() => setMode('reject')}>Reject…</button>
        </div>
      )}
      {!canPublish && <p className="muted small">This site has no publishing connection yet, so approving only queues it.</p>}
      {err && <p className="error-text" role="alert">{err}</p>}
    </li>
  );
}
