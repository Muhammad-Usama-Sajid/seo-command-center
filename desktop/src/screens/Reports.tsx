import { useEffect, useState } from 'react';
import { auditReportApi, download, jobsApi, reportApi, sinceText, type AuditReportResult, type Job } from '../api';
import { JobProgress, useJob, useJobs } from '../jobs';
import { errText } from '../util';
import { designReviewNote, useClaudeInfo } from '../claudeCost';

export default function Reports({ site, onError }: { site: string; onError: (m: string) => void }) {
  const [days, setDays] = useState(28);
  const [pdf, setPdf] = useState(true);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<Awaited<ReturnType<typeof reportApi.make>> | null>(null);
  const [copied, setCopied] = useState('');
  const jobs = useJobs();
  // Made in the engine: it carries on while other screens are open, and its result shows when it is done.
  const fetchResult = (j: Job) => {
    if (j.error) return;
    void jobsApi.get('report', site).then((full) => full.result && setRes(full.result as unknown as NonNullable<typeof res>))
      .catch(() => undefined);
  };
  const job = useJob('report', site, fetchResult);
  useEffect(() => { if (job && !job.running && !res) fetchResult(job); }, [job?.finished_at]);  // eslint-disable-line react-hooks/exhaustive-deps

  const make = async () => {
    setBusy(true);
    try { await reportApi.start(site, days, pdf); await jobs.refresh(); } catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const making = busy || !!job?.running;
  const copy = (text: string) => {
    void navigator.clipboard?.writeText(text).then(() => { setCopied(text); setTimeout(() => setCopied(''), 2000); });
  };
  const folder = res ? res.html_path.replace(/[\\/][^\\/]+$/, '') : '';

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Reports</h1>
          <p className="muted small">A report you can send to a client or keep: Google search, changes published, site health, speed, backlinks and AI visibility.</p>
        </div>
        <div className="actions">
          <div className="seg" role="group" aria-label="Period">
            {[7, 28, 90].map((d) => <button key={d} className={days === d ? 'on' : ''} aria-pressed={days === d} onClick={() => setDays(d)}>Last {d} days</button>)}
          </div>
          <label className="check"><input type="checkbox" checked={pdf} onChange={(e) => setPdf(e.target.checked)} /> PDF too</label>
          <button className="btn primary" disabled={making} onClick={() => void make()}>{making ? 'Writing…' : 'Create report'}</button>
          {job?.running && <JobProgress job={job} />}
        </div>
      </div>

      {res && (
        <>
          <section className="panel saved">
            <h2>Saved on this computer</h2>
            <ul className="files">
              <li><span className="tag">HTML</span> <code>{res.html_path}</code>
                <button className="btn small-btn" onClick={() => copy(res.html_path)}>{copied === res.html_path ? 'Copied' : 'Copy path'}</button></li>
              {res.pdf_path && <li><span className="tag">PDF</span> <code>{res.pdf_path}</code>
                <button className="btn small-btn" onClick={() => copy(res.pdf_path!)}>{copied === res.pdf_path ? 'Copied' : 'Copy path'}</button></li>}
            </ul>
            {res.pdf_error && <p className="warn-text">No PDF: {res.pdf_error}</p>}
            <p className="muted small">The HTML file is self-contained (no internet needed to view it), so you can email it as an attachment.
              Folder: <code>{folder}</code></p>
          </section>
          <section className="panel preview">
            <h2>Preview</h2>
            {/* sandbox="" = no scripts, no navigation: the report is shown, nothing in it can run. */}
            <iframe title="Report preview" sandbox="" srcDoc={res.html} />
          </section>
        </>
      )}
      {!res && <section className="panel"><p className="muted">Pick a period and click Create report.</p></section>}
      <AuditReport site={site} onError={onError} />
    </>
  );
}

/** The client-ready website audit: a multi-page A4 PDF (and HTML) built from the stored crawl, speed tests,
 *  Search Console, AI answers and the visual review. */
function AuditReport({ site, onError }: { site: string; onError: (m: string) => void }) {
  const [pdf, setPdf] = useState(true);
  const [readPages, setReadPages] = useState(false);
  const [visual, setVisual] = useState(true);
  const [busy, setBusy] = useState(false);
  const claudeInfo = useClaudeInfo();
  const [res, setRes] = useState<AuditReportResult | null>(null);
  const [preview, setPreview] = useState(false);

  const jobs = useJobs();
  const fetchResult = (j: Job) => {
    if (j.error) return;
    void jobsApi.get('audit_report', site).then((full) => { if (full.result) { setRes(full.result as unknown as AuditReportResult); setPreview(false); } })
      .catch(() => undefined);
  };
  const job = useJob('audit_report', site, fetchResult);
  useEffect(() => { if (job && !job.running && !res) fetchResult(job); }, [job?.finished_at]);  // eslint-disable-line react-hooks/exhaustive-deps
  const make = async () => {
    setBusy(true);
    try { await auditReportApi.start(site, { pdf, read_pages: readPages, visual }); await jobs.refresh(); }
    catch (e) { onError(errText(e)); } finally { setBusy(false); }
  };
  const making = busy || !!job?.running;
  const [savedTo, setSavedTo] = useState<string | null>(null);
  const get = (asPdf: boolean) => {
    const name = `${site}-website-audit.${asPdf ? 'pdf' : 'html'}`;
    void download(auditReportApi.filePath(site, asPdf), name).then(setSavedTo).catch((e) => onError(errText(e)));
  };

  return (
    <section className="panel audit-report">
      <h2>Website audit (client PDF)</h2>
      <p className="muted small">A full audit to hand to a client: overall and area scores, top priorities, an impact and effort
        matrix, every finding with what to do, Lighthouse results, key pages one by one, a roadmap and how it was measured.
        Every number comes from this tool's own measurements; what was not measured is said.</p>
      <div className="actions">
        <label className="check"><input type="checkbox" checked={pdf} onChange={(e) => setPdf(e.target.checked)} /> PDF too</label>
        <label className="check" title="Reads the 10 key pages of your own site once more, politely.">
          <input type="checkbox" checked={readPages} onChange={(e) => setReadPages(e.target.checked)} /> Read key pages again (heading outlines, image sizes)</label>
        <label className="check" title="Opens the key pages on a phone and a desktop screen and reviews what visitors see. Skipped when fresh screenshots exist.">
          <input type="checkbox" checked={visual} onChange={(e) => setVisual(e.target.checked)} /> UI/UX review (screenshots)</label>
        {visual && <p className="muted small">{designReviewNote(claudeInfo, 'Then')}</p>}
        <button className="btn primary" disabled={making} onClick={() => void make()}>{making ? (visual ? 'Taking screenshots and making the audit…' : 'Making the audit…') : 'Make website audit'}</button>
        {job?.running && <JobProgress job={job} />}
      </div>
      {res && (
        <>
          <p className="small">{res.findings} findings · overall score {res.overall ?? '–'}/100
            {res.pages ? ` · ${res.pages} pages` : ''}{res.pdf_bytes ? ` · ${(res.pdf_bytes / 1e6).toFixed(1)} MB` : ''}</p>
          <ul className="files">
            {res.pdf_path && <li><span className="tag">PDF</span> <code>{res.pdf_path}</code>
              <button className="btn small-btn" onClick={() => get(true)}>Download</button></li>}
            <li><span className="tag">HTML</span> <code>{res.html_path}</code>
              <button className="btn small-btn" onClick={() => get(false)}>Download</button>
              <button className="btn small-btn" aria-pressed={preview} onClick={() => setPreview(!preview)}>{preview ? 'Hide preview' : 'Preview'}</button></li>
          </ul>
          {res.since && <p className="small">{sinceText(res.since)}</p>}
          {savedTo && <p className="small" role="status">Saved: <code>{savedTo}</code></p>}
          {res.pdf_error && <p className="warn-text">No PDF: {res.pdf_error}</p>}
          {res.visual_error && <p className="warn-text">UI/UX review skipped: {res.visual_error}</p>}
          {res.live_error && <p className="warn-text">Could not read the pages again ({res.live_error}); the stored crawl was used.</p>}
          {/* sandbox="" = no scripts, no navigation: the report is shown, nothing in it can run. */}
          {preview && <div className="preview"><iframe title="Website audit preview" sandbox="" srcDoc={res.html} /></div>}
        </>
      )}
    </section>
  );
}
