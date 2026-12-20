import { useCallback, useEffect, useState } from 'react';
import { auditReportApi, clientAuditApi, designScoreApi, download, localAiApi, sinceText, type ClientAudit, type LocalAiInfo, type Reviewer } from '../api';
import { designReviewNote, useClaudeInfo } from '../claudeCost';
import { errText, when } from '../util';

const PAGE_CHOICES = [100, 300, 500, 1000];

/** Who reviewed the design, in plain words ("local:qwen3.5:4b" -> "local model qwen3.5:4b (free)"). */
export function reviewerText(by: string | null | undefined): string {
  if (!by) return 'none';
  return by === 'claude' ? 'Claude' : `local model ${by.replace(/^local:/, '')} (free)`;
}

/** The full website audit (PDF) for a client's site, without adding it to your own websites. Past audits stay
 *  listed here: download, run again, delete. */
/** The auditor's own UI/UX design score for this audit: replaces the AI's score sheet; the PDF is written again. */
function DesignScore({ name, onSaved, notify, onError }: {
  name: string; onSaved: () => void; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void;
}) {
  const [value, setValue] = useState('');
  const [busy, setBusy] = useState(false);
  const save = async (clear = false) => {
    const n = Number(value);
    if (!clear && (!value.trim() || !Number.isFinite(n) || n < 0 || n > 100)) { onError('The design score is 0 to 100.'); return; }
    setBusy(true);
    try {
      await designScoreApi.set(name, clear ? null : Math.round(n));
      notify(clear ? 'Your design score is removed; the next design review grades again.'
        : `Design score ${Math.round(n)}/100 saved as yours. The PDF is being written again with it.`);
      setValue(''); onSaved();
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  return (
    <span className="design-score" title="Your own UI/UX design score: it replaces the AI's score in the report.">
      <input type="number" min={0} max={100} value={value} onChange={(e) => setValue(e.target.value)}
             placeholder="Your design score" aria-label="Your design score, 0 to 100" />
      <button className="btn small-btn" disabled={busy || !value.trim()} onClick={() => void save()}>Set</button>
      <button className="btn small-btn ghost" disabled={busy} onClick={() => void save(true)} title="Remove your score">Clear</button>
    </span>
  );
}

export default function ClientAudits({ notify, onError }: { notify: (m: string, bad?: boolean) => void; onError: (m: string) => void }) {
  const [list, setList] = useState<ClientAudit[] | null>(null);
  const [address, setAddress] = useState('');
  const [pages, setPages] = useState(500);
  const [review, setReview] = useState<Reviewer | null>(null);  // chosen once we know what this PC has
  const [busy, setBusy] = useState(false);
  const [speedOn, setSpeedOn] = useState(true);
  const [savedTo, setSavedTo] = useState<string | null>(null);
  const claudeInfo = useClaudeInfo();
  const [local, setLocal] = useState<LocalAiInfo | null>(null);
  useEffect(() => { localAiApi.info().then(setLocal).catch(() => setLocal(null)); }, []);
  const localOk = !!local && (local.vision_model !== null || (local.installed && !local.running));
  const claudeOk = !!claudeInfo?.installed;
  // free first: the local model when this PC has one, Claude when needed
  const chosen: Reviewer = review ?? (localOk ? 'local' : 'none');

  const load = useCallback(() => clientAuditApi.list().then((r) => setList(r.audits)).catch((e) => onError(errText(e))), [onError]);
  useEffect(() => { void load(); }, [load]);
  const running = (list ?? []).some((a) => a.job.running);
  useEffect(() => {
    if (!running) return;
    const t = setTimeout(() => void load(), 4000);
    return () => clearTimeout(t);
  }, [running, list, load]);

  const start = async () => {
    setBusy(true);
    try {
      const r = await clientAuditApi.start(address.trim(), pages, chosen, speedOn ? 3 : 0);
      notify(`${r.existing ? 'Auditing again' : 'Auditing'} ${r.base_url}. This takes a few minutes; you can keep working.`);
      setAddress('');
      await load();
    } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const rerun = async (a: ClientAudit) => {
    try { await clientAuditApi.rerun(a.name, pages, chosen, false, speedOn ? 3 : 0); await load(); } catch (e) { onError(errText(e)); }
  };
  const askClaude = async (a: ClientAudit) => {
    try {
      await clientAuditApi.rerun(a.name, pages, 'claude', true);
      notify(`Claude is reviewing the design of ${a.url}. The audit is rewritten when it's done; the pages are not read again.`);
      await load();
    } catch (e) { onError(errText(e)); }
  };
  const remove = async (a: ClientAudit) => {
    if (!confirm(`Delete the audit of ${a.url} and everything stored for it? Their website is not changed.`)) return;
    try { await clientAuditApi.remove(a.name); notify(`Deleted the audit of ${a.url}.`); await load(); } catch (e) { onError(errText(e)); }
  };
  const get = (a: ClientAudit, pdf: boolean) => {
    void download(auditReportApi.filePath(a.name, pdf), `${a.name}-website-audit.${pdf ? 'pdf' : 'html'}`)
      .then(setSavedTo).catch((e) => onError(errText(e)));
  };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Client audits</h1>
          <p className="muted small">The full website audit (PDF) for any website, for example a client's. It is kept apart from your
            own websites: not in your site list, Setup or nightly checks, and nothing is ever changed on their site.</p>
        </div>
      </div>

      <section className="panel">
        <form className="client-form" onSubmit={(e) => { e.preventDefault(); void start(); }}>
          <label className="grow">
            <span className="small">Website address</span>
            <input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="clientsite.com" required
                   inputMode="url" autoComplete="off" aria-label="Website address" />
          </label>
          <label>
            <span className="small">Pages to read</span>
            <select value={pages} onChange={(e) => setPages(Number(e.target.value))} aria-label="Pages to read">
              {PAGE_CHOICES.map((n) => <option key={n} value={n}>up to {n}</option>)}
            </select>
          </label>
          <button className="btn primary" disabled={busy || !address.trim()}>{busy ? 'Starting…' : 'Make audit'}</button>
        </form>
        <label className="check small">
          <input type="checkbox" checked={speedOn} onChange={(e) => setSpeedOn(e.target.checked)} />
          {' '}Speed test of 3 key pages on a phone (free, about 1 minute per page)
        </label>
        <fieldset className="review-choice">
          <legend className="small">Design review of the screenshots</legend>
          <label className="check small">
            <input type="radio" name="review" checked={chosen === 'local'} disabled={!localOk} onChange={() => setReview('local')} />
            {' '}<strong>Local model</strong> (free, on this PC)
          </label>
          <label className="check small">
            <input type="radio" name="review" checked={chosen === 'claude'} disabled={!claudeOk} onChange={() => setReview('claude')} />
            {' '}<strong>Claude</strong> (better judgement, uses your Claude plan)
          </label>
          <label className="check small">
            <input type="radio" name="review" checked={chosen === 'none'} onChange={() => setReview('none')} />
            {' '}No design review
          </label>
        </fieldset>
        <p className="muted small">
          {chosen === 'local' ? (local?.note ?? '') : chosen === 'claude' ? designReviewNote(claudeInfo, 'After reading the pages') : ''}
        </p>
        <div className="review-gets small">
          <div><strong>Always, free, no AI:</strong> every SEO and technical check, speed, phone and desktop screenshots with
            the measured UI/UX findings, the scores, the roadmap and the PDF.</div>
          <div><strong>Local model adds:</strong> a quick design review of each first screen (main button, text, trust,
            clutter). It's rougher than Claude's, so read it before you send the PDF.</div>
          <div><strong>Claude adds:</strong> a designer-level review: it compares pages, reads the full-page shots and judges
            trust and polish. Use it for audits that matter, or click <em>Review with Claude</em> on an audit below later.</div>
        </div>
      </section>

      {savedTo && <p className="small" role="status">Saved: <code>{savedTo}</code></p>}

      <section className="panel">
        <h2>Your client audits</h2>
        {list === null ? <p className="muted">Loading…</p>
          : list.length === 0 ? <p className="muted">None yet. Type a website address above and click Make audit.</p>
          : (
            <ul className="client-list">
              {list.map((a) => (
                <li key={a.name}>
                  <div className="client-main">
                    <strong>{a.url.replace(/^https?:\/\//, '').replace(/\/$/, '')}</strong>
                    {a.job.running ? <span className="small" role="status">{a.job.step ?? 'Working'}…</span>
                      : a.last ? <span className="muted small">
                          {when(a.last.at)} · score {a.last.overall ?? '–'} · {a.last.findings ?? 0} findings · {a.last.pages_read} pages read
                          {a.last.design_review !== undefined && <><br />Design review: {reviewerText(a.last.reviewed_by ?? (a.last.design_review ? 'claude' : null))}</>}
                          {a.last.since && <><br />{sinceText(a.last.since)}</>}</span>
                      : <span className="muted small">No audit yet</span>}
                    {!a.job.running && a.job.error && <span className="warn-text small">Stopped: {a.job.error}</span>}
                    {!a.job.running && a.last?.pdf_error && <span className="warn-text small">No PDF: {a.last.pdf_error}</span>}
                    {!a.job.running && a.last?.visual_error && <span className="muted small">UI/UX: {a.last.visual_error}</span>}
                    {!a.job.running && a.last?.speed_error && <span className="muted small">Speed: {a.last.speed_error}</span>}
                  </div>
                  <div className="actions">
                    {a.last?.pdf_path && <button className="btn small-btn primary" disabled={a.job.running} onClick={() => get(a, true)}>Download PDF</button>}
                    {a.last?.html_path && <button className="btn small-btn" disabled={a.job.running} onClick={() => get(a, false)}>Web page</button>}
                    <button className="btn small-btn" disabled={a.job.running} onClick={() => void rerun(a)}>Run again</button>
                    {claudeOk && a.last && a.last.reviewed_by !== 'claude' && (
                      <button className="btn small-btn" disabled={a.job.running} onClick={() => void askClaude(a)}
                              title="Claude reviews the same screenshots and the audit is rewritten. The pages are not read again.">
                        Review with Claude</button>)}
                    <button className="btn small-btn ghost danger-text" onClick={() => void remove(a)}>Delete</button>
                    {a.last && !a.job.running && <DesignScore name={a.name} onSaved={() => void load()} notify={notify} onError={onError} />}
                  </div>
                </li>
              ))}
            </ul>
          )}
      </section>
    </>
  );
}
