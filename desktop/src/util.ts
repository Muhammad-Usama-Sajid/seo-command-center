import { ApiError } from './api';

export function errText(e: unknown) {
  return e instanceof ApiError ? e.message : e instanceof Error ? e.message : String(e);
}

export function when(iso: string | null | undefined) {
  if (!iso) return 'never';
  return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

export function day(iso: string) {
  return new Date(iso.length === 10 ? iso + 'T00:00:00' : iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

export function path(url: string) {
  try { const u = new URL(url); return u.pathname + u.search; } catch { return url; }
}

export function hostOf(url: string): string {
  try { return new URL(url).hostname; } catch { return url; }
}

/** 1,284 / 12.9K / 4.2M */
export function compact(n: number | null | undefined): string {
  if (n === null || n === undefined) return '–';
  if (Math.abs(n) < 10_000) return n.toLocaleString();
  return new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(n);
}

export function pct(v: number | null | undefined, digits = 1) {
  return v === null || v === undefined ? '–' : `${(v * 100).toFixed(digits)}%`;
}

export function ms(v: number | null | undefined) {
  if (v === null || v === undefined) return '–';
  return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`;
}

export function bytes(v: number | null | undefined) {
  if (v === null || v === undefined) return '–';
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)} MB`;
  return `${Math.round(v / 1000)} KB`;
}

export type Status = 'good' | 'warn' | 'bad';
export const STATUS_LABEL: Record<Status, string> = { good: 'Good', warn: 'Needs work', bad: 'Poor' };

/** Google's thresholds (Core Web Vitals and Lighthouse score bands). */
export const grade = {
  score: (s: number | null): Status | null => (s === null ? null : s >= 90 ? 'good' : s >= 50 ? 'warn' : 'bad'),
  health: (s: number | null): Status | null => (s === null ? null : s >= 80 ? 'good' : s >= 50 ? 'warn' : 'bad'),
  lcp: (v: number | null | undefined): Status | null => (v == null ? null : v <= 2500 ? 'good' : v <= 4000 ? 'warn' : 'bad'),
  cls: (v: number | null | undefined): Status | null => (v == null ? null : v <= 0.1 ? 'good' : v <= 0.25 ? 'warn' : 'bad'),
  inp: (v: number | null | undefined): Status | null => (v == null ? null : v <= 200 ? 'good' : v <= 500 ? 'warn' : 'bad'),
  tbt: (v: number | null | undefined): Status | null => (v == null ? null : v <= 200 ? 'good' : v <= 600 ? 'warn' : 'bad'),
};
