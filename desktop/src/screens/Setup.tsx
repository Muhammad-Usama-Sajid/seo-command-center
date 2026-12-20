import { useCallback, useEffect, useRef, useState } from 'react';
import BusinessProfile from './BusinessProfile';
import { download, setupApi, type SetupStatus, type SetupStep } from '../api';
import { errText } from '../util';

const STATE_LABEL = { done: 'Done', needs_you: 'Needs you', todo: 'Automatic', waiting: 'Waiting', optional: 'Optional', working: 'Working…' } as const;
const STATE_ICON = { done: '✓', needs_you: '!', todo: '○', waiting: '○', optional: '–', working: '…' } as const;

function toBase64(buf: ArrayBuffer) {
  const bytes = new Uint8Array(buf);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

/** First-run assistant: type the address, click once; it does the rest and stops only where a person must act. */
const EMPTY: SetupStatus = { site: null, steps: [], next: null, complete: false,
  run: { state: 'idle', log: [], started_at: null, finished_at: null, site: null } };

export default function Setup({ site, adding = false, onSite, onAdd, onCancelAdd, onRemoved, notify, onError }: {
  site: string; adding?: boolean; onSite: (name: string) => void; onAdd?: () => void; onCancelAdd?: () => void;
  onRemoved?: () => void; notify: (m: string, bad?: boolean) => void; onError: (m: string) => void;
}) {
  const [s, setS] = useState<SetupStatus | null>(null);
  const [address, setAddress] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const load = useCallback(() => (adding ? Promise.resolve(setS(EMPTY)) : setupApi.status(site || undefined).then(setS))
    .catch((e) => onError(errText(e))), [site, adding, onError]);
  useEffect(() => { void load(); }, [load]);

  // While something runs in the background (the automatic run, Google sign-in), refresh every 2 s.
  const live = s?.run.state === 'running' || s?.steps.some((x) => x.state === 'working');
  const wasLive = useRef(false);
  const notifyRef = useRef(notify);
  notifyRef.current = notify;
  useEffect(() => {
    if (!live) {
      if (wasLive.current) notifyRef.current('Automatic setup finished its steps.');
      wasLive.current = false;
      return;
    }
    wasLive.current = true;
    const t = setInterval(() => void load(), 2000);
    return () => clearInterval(t);
  }, [live, load]);

  const act = async (key: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(key);
    try { await fn(); if (ok) notify(ok); } catch (e) { onError(errText(e)); } finally { setBusy(null); await load(); }
  };

  const start = () => act('start', async () => {
    const r = await setupApi.addSite(address);
    onSite(r.name);
    notify(`${r.existing ? 'Using' : 'Added'} ${r.base_url}. Automatic setup is running.`);
  });

  const remove = async () => {
    if (!name || !confirm(`Remove ${name} and everything this tool stored for it (crawls, issues, proposals)? Your website itself is not changed.`
      + (s?.run.state === 'running' ? ' Its automatic setup is still running; it stops and saves nothing.' : ''))) return;
    setBusy('remove');
    try { await setupApi.remove(name); notify(`Removed ${name}.`); onRemoved?.(); } catch (e) { onError(errText(e)); } finally { setBusy(null); }
  };

  if (!s) return <p className="muted">Loading…</p>;
  const name = adding ? null : s.site;
  const required = s.steps.filter((x) => x.state !== 'optional');
  const done = required.filter((x) => x.state === 'done').length;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Setup</h1>
          <p className="muted small">Type your website and click Start. Everything else runs by itself; it stops only when it needs you.</p>
        </div>
        {adding && onCancelAdd && <div className="actions"><button className="btn ghost" onClick={onCancelAdd}>Cancel</button></div>}
        {name && (
          <div className="actions">
            {onAdd && <button className="btn" onClick={onAdd}>+ Add another website</button>}
            <button className="btn ghost danger-text" disabled={busy !== null} onClick={() => void remove()}>
              {busy === 'remove' ? 'Removing…' : 'Remove this site'}</button>
            <button className="btn primary" disabled={s.run.state === 'running' || busy !== null}
                    onClick={() => void act('auto', () => setupApi.auto(name))}>
              {s.run.state === 'running' ? 'Running…' : s.complete ? 'Run setup again' : 'Continue automatically'}
            </button>
          </div>
        )}
      </div>

      {!name ? (
        <section className="panel setup-start">
          <h2>{adding ? 'Which website do you want to add?' : "What's your website?"}</h2>
          <form className="setup-form" onSubmit={(e) => { e.preventDefault(); void start(); }}>
            <input value={address} onChange={(e) => setAddress(e.target.value)} placeholder="example.com" aria-label="Website address"
                   autoFocus inputMode="url" autoComplete="url" />
            <button className="btn primary" disabled={!address.trim() || busy !== null}>{busy === 'start' ? 'Opening your site…' : 'Start automatic setup'}</button>
          </form>
          <p className="muted small">Only want a quick audit of someone else's site? Use <strong>Prospects</strong>: it checks any address without adding it here.
            Site not on its domain yet? Open <strong>Launch</strong> in the menu: it checks the local build or staging copy.</p>
          <div className="two-col setup-explain">
            <div>
              <div className="label">Done for you</div>
              <ul className="ticks">
                <li>Finds out what your site runs on</li>
                <li>Reads every page and lists what to fix</li>
                <li>Connects Google Search Console and sends your sitemap</li>
                <li>Checks the site every night and tells you when something needs you</li>
              </ul>
            </div>
            <div>
              <div className="label">Asks you only for</div>
              <ul className="ticks ask">
                <li>Signing in with Google (you allow access on Google's screen)</li>
                <li>Approving Google's ownership tag on your homepage, if Google doesn't know your site yet</li>
                <li>Optional: your WordPress app password, so fixes can be published after you approve them</li>
              </ul>
            </div>
          </div>
        </section>
      ) : (
        <>
          <section className="panel">
            <div className="setup-progress">
              <div><strong>{done} of {required.length}</strong> <span className="muted">steps done{name ? ` for ${name}` : ''}</span></div>
              <div className="bar" role="progressbar" aria-valuemin={0} aria-valuemax={required.length} aria-valuenow={done}>
                <span style={{ width: `${(done / Math.max(1, required.length)) * 100}%` }} />
              </div>
            </div>
            {s.run.log.length > 0 && (
              <ul className="setup-log" aria-live="polite">
                {s.run.log.map((l, i) => (
                  <li key={i} className={l.ok === false ? 'bad' : l.ok ? 'good' : ''}>
                    <span aria-hidden>{l.ok === false ? '✗' : l.ok ? '✓' : '•'}</span> {l.message}
                  </li>
                ))}
                {s.run.state === 'running' && <li className="muted">Working…</li>}
              </ul>
            )}
          </section>

          <ol className="steps">
            {s.steps.map((step) => (
              <li key={step.id} className={`step ${step.state}`}>
                <span className={`step-mark ${step.state}`} aria-hidden>{STATE_ICON[step.state]}</span>
                <div className="step-body">
                  <div className="step-head">
                    <strong>{step.title}</strong>
                    <span className={`step-pill ${step.state}`}>{STATE_LABEL[step.state]}</span>
                  </div>
                  <p className="muted small">{step.detail}</p>
                  {name && <StepAction step={step} site={name} busy={busy} act={act} />}
                </div>
              </li>
            ))}
          </ol>
          {name && <BusinessProfile site={name} notify={notify} onError={onError} />}
        </>
      )}
    </>
  );
}

function StepAction({ step, site, busy, act }: {
  step: SetupStep; site: string; busy: string | null;
  act: (key: string, fn: () => Promise<unknown>, ok?: string) => Promise<void>;
}) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [wp, setWp] = useState({ username: '', password: '' });
  const [wpVia, setWpVia] = useState<'mcp' | 'rest'>('mcp');
  const [repo, setRepo] = useState('');
  const [keys, setKeys] = useState<Record<string, string>>({});
  const [copied, setCopied] = useState(false);

  if (step.id === 'google_file' && step.state === 'needs_you') {
    const L = step.links ?? {};
    return (
      <div className="step-action">
        {(step.found ?? []).map((f) => (
          <button key={f} className="btn primary" disabled={busy !== null}
                  onClick={() => void act('file', () => setupApi.clientFile({ path: f }), 'Google connection file saved.')}>
            Use {f.split(/[\\/]/).pop()}
          </button>
        ))}
        <input ref={fileRef} type="file" accept=".json,application/json" hidden onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) void act('file', async () => setupApi.clientFile({ content_b64: toBase64(await f.arrayBuffer()) }), 'Google connection file saved.');
          e.target.value = '';
        }} />
        <button className="btn" disabled={busy !== null} onClick={() => fileRef.current?.click()}>Choose the file…</button>
        <details className="guide">
          <summary>How to get this file (once, about 5 minutes)</summary>
          <ol>
            <li><a href={L.project} target="_blank" rel="noreferrer noopener">Create a Google Cloud project</a> (any name, free).</li>
            <li>Turn on the <a href={L.search_console_api} target="_blank" rel="noreferrer noopener">Search Console API</a> and the{' '}
              <a href={L.verification_api} target="_blank" rel="noreferrer noopener">Site Verification API</a>: open each, click Enable.</li>
            <li><a href={L.consent} target="_blank" rel="noreferrer noopener">Set up the sign-in screen</a>: app name "SEO Command Center", your email, audience External.</li>
            <li>Under <a href={L.audience} target="_blank" rel="noreferrer noopener">Audience</a>, add your own Google address as a test user
              (or click Publish app so the sign-in doesn't expire after 7 days).</li>
            <li><a href={L.client} target="_blank" rel="noreferrer noopener">Create a client</a> of type <strong>Desktop app</strong>, then click Download JSON.
              Come back and click "Choose the file…". Files left in Downloads are found automatically.</li>
          </ol>
        </details>
      </div>
    );
  }
  if (step.id === 'google_signin' && step.state === 'needs_you') {
    return (
      <div className="step-action">
        <button className="btn primary" disabled={busy !== null} onClick={() => void act('signin', () => setupApi.signIn())}>Sign in with Google</button>
        <span className="muted small">A browser window opens. Choose your Google account and click Allow; then come back here.</span>
      </div>
    );
  }
  if (step.id === 'google_signin' && step.state === 'working') {
    return <div className="step-action"><span className="muted small">Finish signing in in the browser window that opened. This page updates by itself.</span></div>;
  }
  if (step.id === 'search_console' && step.state === 'needs_you') {
    const isFile = step.method === 'FILE';
    return (
      <div className="step-action column">
        {step.automatic ? (
          <>
            <p className="small">The tool will {isFile ? <>add the file <code>{step.token}</code> to your site's Git folder</> : <>add this tag to your homepage</>},
              then ask Google to check it. Nothing else on the site changes.</p>
            {!isFile && <code className="wrap-code">{step.token}</code>}
            <div className="row-gap">
              <button className="btn primary" disabled={busy !== null}
                      onClick={() => void act('verify', async () => {
                        const r = await setupApi.verify(site);
                        if (!r.verified) throw new Error(r.message ?? 'Google could not check it yet.');
                      }, 'Verified. Your site is in Search Console and the sitemap is sent.')}>
                {busy === 'verify' ? 'Checking with Google…' : 'Approve and verify'}
              </button>
            </div>
          </>
        ) : (
          <>
            <p className="small">Paste this tag into your homepage's <code>&lt;head&gt;</code>. Most site builders have a "Google verification" or "header code" box. Then click Check.</p>
            <code className="wrap-code">{step.token}</code>
            <div className="row-gap">
              <button className="btn" onClick={() => { void navigator.clipboard?.writeText(step.token ?? '').then(() => { setCopied(true); setTimeout(() => setCopied(false), 2000); }); }}>
                {copied ? 'Copied' : 'Copy tag'}</button>
              <button className="btn primary" disabled={busy !== null}
                      onClick={() => void act('verify', async () => {
                        const r = await setupApi.verify(site);
                        if (!r.verified) throw new Error(r.message ?? 'Google could not find the tag yet.');
                      }, 'Verified. Your site is in Search Console and the sitemap is sent.')}>
                {busy === 'verify' ? 'Checking with Google…' : "I've added it: check"}
              </button>
            </div>
          </>
        )}
      </div>
    );
  }
  if (step.id === 'publishing' && step.state !== 'done') {
    if (step.platform === 'wordpress') {
      return (
        <div className="step-action column">
          <ol className="small">
            <li><button className="linklike" onClick={() => void act('plugin', () => download('/setup/wp-plugin', 'seo-command-center-connector.zip'))}>
              Download the connector plugin</button>, then in WordPress: Plugins → Add New → Upload Plugin → Activate.</li>
            {wpVia === 'mcp' && (
              <li>WordPress 6.9 or newer: also install the <a href="https://github.com/WordPress/mcp-adapter/releases" target="_blank" rel="noreferrer noopener">MCP Adapter plugin</a> (download the zip, then Upload Plugin → Activate).</li>
            )}
            <li>In WordPress, open Users → Profile (best: a separate user with the Editor role) → Application Passwords → add one named "SEO Command Center".</li>
            <li>Paste the username and that password here:</li>
          </ol>
          <fieldset className="small" style={{ border: 0, padding: 0, margin: 0, display: 'grid', gap: 4 }}>
            <legend className="small" style={{ padding: 0, marginBottom: 4 }}>Publish through:</legend>
            <label><input type="radio" name="wp-via" value="mcp" checked={wpVia === 'mcp'} onChange={() => setWpVia('mcp')} />{' '}
              <strong>WordPress MCP Adapter</strong> (recommended on WordPress 6.9+)</label>
            <label><input type="radio" name="wp-via" value="rest" checked={wpVia === 'rest'} onChange={() => setWpVia('rest')} />{' '}
              <strong>Connector REST</strong> (works on any WordPress 6.2+, no extra plugin)</label>
            <span className="muted small">
              {wpVia === 'mcp'
                ? "Uses WordPress's official MCP connection. A secret approval key that only this app holds is set on your site, so other AI assistants connected to it can't make changes."
                : "Uses the connector plugin's own REST routes. Same changes, same approvals."}
            </span>
          </fieldset>
          <form className="setup-form" onSubmit={(e) => { e.preventDefault(); void act('wp', async () => {
            const r = await setupApi.wordpress(site, wp.username, wp.password, wpVia);
            setWp({ username: '', password: '' });
            if (r.warning) throw new Error(`Connected. ${r.warning}`);
          }, wpVia === 'mcp' ? 'WordPress connected through the MCP Adapter. Approved fixes can now be published.'
                             : 'WordPress connected. Approved fixes can now be published.'); }}>
            <input placeholder="WordPress username" value={wp.username} onChange={(e) => setWp({ ...wp, username: e.target.value })} aria-label="WordPress username" autoComplete="off" />
            <input placeholder="Application password" type="password" value={wp.password} onChange={(e) => setWp({ ...wp, password: e.target.value })} aria-label="Application password" autoComplete="new-password" />
            <button className="btn primary" disabled={!wp.username || !wp.password || busy !== null}>Connect</button>
          </form>
        </div>
      );
    }
    return (
      <div className="step-action column">
        <p className="small">If your site's files are in a Git folder on this PC, paste the folder path. Approved fixes become commits; rolling back is one click.</p>
        <form className="setup-form" onSubmit={(e) => { e.preventDefault(); void act('git', () => setupApi.git(site, repo), 'Git folder connected.'); }}>
          <input placeholder="C:\Users\you\my-site" value={repo} onChange={(e) => setRepo(e.target.value)} aria-label="Git folder" />
          <button className="btn" disabled={!repo.trim() || busy !== null}>Connect</button>
        </form>
      </div>
    );
  }
  if (step.id === 'nightly' && step.state === 'todo') {
    return (
      <div className="step-action">
        <button className="btn" disabled={busy !== null} onClick={() => void act('nightly', () => setupApi.nightly(), 'Nightly task installed.')}>Install now</button>
      </div>
    );
  }
  if (step.id === 'keys' && step.state !== 'done') {
    const LABEL: Record<string, string> = { psi: 'PageSpeed key (real-visitor speed)', openpagerank: 'Open PageRank key (link strength)', bing: 'Bing Webmaster key (your backlinks)',
      places: 'Google Places key (Business Profile, reviews)' };
    return (
      <div className="step-action column">
        {Object.entries(step.keys ?? {}).filter(([, have]) => !have).map(([k]) => (
          <form key={k} className="setup-form" onSubmit={(e) => { e.preventDefault(); void act(`key-${k}`, async () => {
            await setupApi.key(k, keys[k] ?? ''); setKeys({ ...keys, [k]: '' });
          }, 'Key saved.'); }}>
            <input type="password" placeholder={LABEL[k] ?? k} value={keys[k] ?? ''} onChange={(e) => setKeys({ ...keys, [k]: e.target.value })}
                   aria-label={LABEL[k] ?? k} autoComplete="off" />
            <button className="btn" disabled={!keys[k] || busy !== null}>Save</button>
            <a className="small" href={step.links?.[k]} target="_blank" rel="noreferrer noopener">Get a free key</a>
          </form>
        ))}
      </div>
    );
  }
  return null;
}
