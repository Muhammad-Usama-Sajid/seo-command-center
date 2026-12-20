import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { jobsApi, type Job } from './api';

/** Background jobs seen from every screen: a task started on one screen keeps running (and stays visible) while the
 *  owner opens others. The list is read every 2.5 s while something runs, every 15 s otherwise. */
interface JobsState {
  jobs: Job[];
  /** The job of this kind and key (site name, address...), running or recently finished. */
  jobFor: (kind: string, key: string) => Job | undefined;
  /** Read the list now (right after starting a job, so its screen shows it at once). */
  refresh: () => Promise<void>;
}

const Ctx = createContext<JobsState>({ jobs: [], jobFor: () => undefined, refresh: async () => undefined });

export function JobsProvider({ children, onFinished }: { children: ReactNode; onFinished: (j: Job) => void }) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const running = useRef<Set<string>>(new Set());
  const finishedCb = useRef(onFinished);
  finishedCb.current = onFinished;

  const refresh = useCallback(async () => {
    try {
      const r = await jobsApi.list();
      const nowRunning = new Set(r.jobs.filter((j) => j.running).map((j) => j.id));
      for (const id of running.current) {
        const j = r.jobs.find((x) => x.id === id);
        if (j && !j.running) finishedCb.current(j);
      }
      running.current = nowRunning;
      setJobs(r.jobs);
    } catch { /* the engine is busy or restarting: try again on the next tick */ }
  }, []);

  const anyRunning = jobs.some((j) => j.running);
  useEffect(() => {
    void refresh();
    const t = setInterval(() => void refresh(), anyRunning ? 2500 : 15000);
    return () => clearInterval(t);
  }, [refresh, anyRunning]);

  const jobFor = useCallback((kind: string, key: string) => jobs.find((j) => j.kind === kind && j.key === key), [jobs]);
  return <Ctx.Provider value={{ jobs, jobFor, refresh }}>{children}</Ctx.Provider>;
}

export const useJobs = () => useContext(Ctx);

/** The job of this kind/key, and a callback that runs once each time it finishes while this screen is open
 *  (to reload the screen's data). Also fires when the screen opens after the job finished in the background. */
export function useJob(kind: string, key: string, onDone?: (j: Job) => void): Job | undefined {
  const { jobFor } = useJobs();
  const job = jobFor(kind, key);
  const seen = useRef<string | null>(null);
  const cb = useRef(onDone);
  cb.current = onDone;
  useEffect(() => {
    if (!job || job.running || !job.finished_at) return;
    const mark = `${job.id}@${job.finished_at}`;
    if (seen.current === null) { seen.current = mark; return; }  // finished before this screen opened: shown, not re-run
    if (seen.current !== mark) { seen.current = mark; cb.current?.(job); }
  }, [job]);
  useEffect(() => {
    if (job?.running && seen.current === null) seen.current = 'running';
  }, [job]);
  return job;
}

/** "Page 2 of 5: /about" with a thin progress bar, for a running job. */
export function JobProgress({ job }: { job: Job }) {
  const pct = job.total ? Math.min(100, Math.round(((job.done ?? 0) / job.total) * 100)) : null;
  return (
    <div className="job-progress" role="status" aria-live="polite">
      <span className="small">{job.step}</span>
      <div className={pct === null ? 'job-bar busy' : 'job-bar'}><span style={pct === null ? undefined : { width: `${pct}%` }} /></div>
    </div>
  );
}

const SCREEN_OF: Record<string, string> = {
  crawl: 'audit', speed: 'speed', audit_report: 'reports', report: 'reports', prospect: 'prospects',
  visual: 'overview', client_audit: 'clients', fix: 'audit', nightly: 'system', marketing: 'marketing',
  index_check: 'overview', hack_check: 'overview', bing: 'backlinks', broken_links: 'backlinks', business_profile: 'overview',
};

/** The sidebar's list: what is running now (with progress) and what finished in the last minutes. */
export function ActivityPanel({ go }: { go: (screen: string, site: string | null) => void }) {
  const { jobs } = useJobs();
  const shown = [...jobs.filter((j) => j.running), ...jobs.filter((j) => !j.running).slice(0, 3)];
  if (!shown.length) return null;
  return (
    <section className="activity" aria-label="Running in the background">
      <span className="label">Activity</span>
      <ul>
        {shown.map((j) => (
          <li key={j.id} className={j.running ? 'run' : j.error ? 'bad' : 'ok'}>
            <button onClick={() => go(SCREEN_OF[j.kind] ?? 'overview', j.site)}
                    title={j.error ?? j.step}>
              <span className="act-title">
                <span className="act-dot" aria-hidden>{j.running ? '' : j.error ? '!' : '✓'}</span>
                {j.label}{j.site ? <span className="muted"> · {j.site}</span> : null}
              </span>
              {j.running ? <JobProgress job={j} /> : <span className="small muted">{j.error ? 'Stopped' : 'Done'}</span>}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
