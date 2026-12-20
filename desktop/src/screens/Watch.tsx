import { useCallback, useEffect, useState } from 'react';
import { watchApi, type LocalData, type WatchData } from '../api';
import { JobProgress, useJob, useJobs } from '../jobs';
import { errText, path, when } from '../util';
import { Empty, Tile } from './Overview';

/** Overview panels: is each page in Google (Index watch), any sign of a hack (Hack watch), and local pages.
 *  Both checks also run every night by themselves; the buttons run them now. */
export function WatchPanels({ site, onError }: { site: string; onError: (m: string) => void }) {
  const [d, setD] = useState<WatchData | null>(null);
  const [local, setLocal] = useState<LocalData | null>(null);
  const { refresh } = useJobs();
  const load = useCallback(() => {
    watchApi.get(site).then(setD).catch((e) => onError(errText(e)));
    watchApi.local(site).then(setLocal).catch(() => setLocal(null));
  }, [site, onError]);
  useEffect(() => { load(); }, [load]);
  const indexJob = useJob('index_check', site, (j) => { if (j.error) onError(j.error); load(); });
  const hackJob = useJob('hack_check', site, (j) => { if (j.error) onError(j.error); load(); });
  const gbpJob = useJob('business_profile', site, (j) => { if (j.error) onError(j.error); load(); });
  const start = async (fn: () => Promise<unknown>) => {
    try { await fn(); await refresh(); } catch (e) { onError(errText(e)); }
  };
  if (!d) return null;
  const ix = d.index;
  const hk = d.hack;
  const why = !ix.live ? 'The site is in Launch Mode: not in Google yet.'
    : !ix.connected ? 'Connect Google Search Console for this site (Setup) to see which pages Google has.'
    : !ix.signed_in ? 'Sign in to Search Console again (Setup) to check.' : null;
  return (
    <>
      <section className="panel">
        <h2>In Google</h2>
        {ix.checked === 0 ? (
          <Empty text={why ?? 'Not checked yet. It runs every night, or check now.'} />
        ) : (
          <>
            <div className="tiles">
              <Tile label="In Google" value={`${ix.indexed} of ${ix.checked}`} hint="Pages checked with Search Console's URL Inspection" />
              <Tile label="Not in Google" value={String(ix.not_indexed.length)} />
              <Tile label="Pages to check" value={String(ix.pages)} hint="Pages that should be in Google (not noindex, own canonical)" />
            </div>
            {ix.not_indexed.slice(0, 5).map((m) => (
              <p key={m.url} className="small">
                <span className={m.dropped ? 'warn-text' : ''}>{path(m.url) || '/'}</span>
                <span className="muted"> · {m.dropped ? 'dropped out: ' : ''}{m.coverage ?? 'not indexed'}</span>
              </p>
            ))}
            {ix.not_indexed.length > 0 && <p className="muted small">What to do for each page is in Site audit ("Google has not indexed this page").</p>}
            <p className="muted small">Last check {when(ix.last_check)}. Every night: the homepage, and each other page once a week.</p>
          </>
        )}
        {indexJob?.running ? <JobProgress job={indexJob} /> : (
          <button className="btn ghost" disabled={!!why} title={why ?? 'Ask Google now'} onClick={() => void start(() => watchApi.index(site))}>
            Check now
          </button>
        )}
      </section>

      <section className="panel">
        <h2>Hack check</h2>
        {!hk.live ? <Empty text="The site is in Launch Mode: the hack check starts when it is live." />
          : hk.checked === 0 ? <Empty text="Not checked yet. It runs every night, or check now." />
          : hk.problems.length === 0 ? (
            <p className="small"><strong className="ok-text">No sign of a hack.</strong> Googlebot and visitors from Google get the
              same {hk.checked} key pages as you. <span className="muted">Last check {when(hk.last_check)}.</span></p>
          ) : (
            <>
              <p className="warn-text small"><strong>Possible hack.</strong> Have the site cleaned and change all passwords; details in Site audit.</p>
              {hk.problems.slice(0, 5).map((p) => (
                <p key={`${p.url}-${p.view}`} className="small">
                  {path(p.url) || '/'}: {p.view === 'from_google' ? 'visitors from Google' : 'Google'}{' '}
                  {p.kind === 'hacked_redirect' ? `are sent to ${p.goes_to}` : `see spam (${(p.spam_words ?? []).join(', ') || 'Japanese text'})`}
                </p>
              ))}
            </>
          )}
        <p className="muted small">Opens your key pages as a visitor, as a visitor from a Google search and as Googlebot, and
          compares them. Every crawl is also checked for spam pages and spam links.</p>
        {hackJob?.running ? <JobProgress job={hackJob} /> : (
          <button className="btn ghost" disabled={!hk.live} onClick={() => void start(() => watchApi.hack(site))}>Check now</button>
        )}
      </section>

      {local?.local && (
        <section className="panel">
          <h2>Google Business Profile</h2>
          {!local.places_key && !local.profile ? (
            <Empty text="Optional: add a Google Places key (Setup → Free data keys) to see your reviews, rating, hours and
              photos next to nearby competitors, every week. Google gives a free amount but wants a billing card." />
          ) : !local.profile ? <Empty text="Not checked yet. It runs every week, or check now." />
            : !local.profile.place_id ? (
              <p className="warn-text small">No Google listing found whose website is this site. Create or claim it at
                business.google.com, or add this website to it.</p>
            ) : (
              <>
                <div className="tiles">
                  <Tile label="Rating" value={local.profile.rating != null ? local.profile.rating.toFixed(1) : '–'} />
                  <Tile label="Reviews" value={String(local.profile.reviews ?? 0)} />
                  <Tile label="Photos" value={String(local.profile.photos ?? 0)} hint="Google returns up to 10" />
                </div>
                {!local.profile.has_hours && <p className="warn-text small">No opening hours on the profile.</p>}
                {local.profile.query && (
                  <p className="small">In “{local.profile.query}” you are {local.profile.rank ? `number ${local.profile.rank}` : 'not in the first 20'}.
                    {local.profile.competitors.length > 0 && <span className="muted"> Nearby: {local.profile.competitors.slice(0, 3)
                      .map((c) => `${c.name} (${c.reviews} reviews)`).join(', ')}.</span>}</p>
                )}
                <p className="muted small">Checked {local.profile.date}.{local.profile.maps_url &&
                  <> <a href={local.profile.maps_url} target="_blank" rel="noreferrer noopener">Open in Maps</a></>}</p>
              </>
            )}
          {gbpJob?.running ? <JobProgress job={gbpJob} /> : (
            <button className="btn ghost" disabled={!local.places_key} onClick={() => void start(() => watchApi.profile(site))}>Check now</button>
          )}
        </section>
      )}

      {local?.local && (
        <section className="panel">
          <h2>Local pages</h2>
          {local.places.length === 0 ? (
            <Empty text="Fill in 'Area served' in the business profile (Setup) to see which towns and areas need a page." />
          ) : (
            <>
              <p className="small">Areas served: {local.places.join(', ')}.</p>
              {local.covered.map((c) => <p key={c.place} className="small"><span className="ok-text">{c.place}</span>
                <span className="muted"> · has a page ({path(c.page)}){c.impressions ? `, ${c.impressions} impressions` : ''}</span></p>)}
              {local.ideas.map((i) => <p key={i.place} className="small"><strong>{i.place}</strong>
                <span className="muted"> · no page yet{i.impressions ? `, ${i.impressions} impressions` : ''}
                  {i.queries.length ? ` (${i.queries.slice(0, 2).join(', ')})` : ''}</span></p>)}
              {!local.has_search_data && <p className="muted small">No Search Console data yet, so no search demand is shown.</p>}
              {local.ideas.length > 0 && <p className="muted small">A page for a place needs real facts for it: {local.ideas[0].needs.join('; ')}.</p>}
              <p className="muted small">{local.rule}</p>
            </>
          )}
        </section>
      )}
    </>
  );
}
