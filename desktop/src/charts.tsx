// Small, dependency-free SVG charts. One series each (never two y-scales), thin marks,
// recessive axes, a hover/focus tooltip, and a table view so no number is hover-only.
import { useEffect, useId, useMemo, useRef, useState } from 'react';

/** Width of an element in CSS pixels, kept up to date (charts draw at real size, so text never stretches). */
function useWidth<T extends HTMLElement>(fallback: number) {
  const ref = useRef<T>(null);
  const [w, setW] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setW(Math.max(200, Math.round(e.contentRect.width))));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}
import { compact, STATUS_LABEL, type Status } from './util';

// ------------------------------------------------------------------ status badge (icon + label, never colour alone)

const ICON: Record<Status, string> = { good: '●', warn: '▲', bad: '■' };

export function Badge({ status, children }: { status: Status | null; children?: React.ReactNode }) {
  if (!status) return <span className="muted">–</span>;
  return (
    <span className={`badge ${status}`}>
      <span aria-hidden className="badge-icon">{ICON[status]}</span>
      {children ?? STATUS_LABEL[status]}
    </span>
  );
}

// ------------------------------------------------------------------ ring meter (health score)

export function Ring({ value, status, size = 120, label }: { value: number | null; status: Status | null; size?: number; label: string }) {
  const stroke = 10;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const v = value ?? 0;
  return (
    <div className="ring" style={{ width: size, height: size }} role="img" aria-label={`${label}: ${value ?? 'no data'}${value === null ? '' : ' out of 100'}`}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`}>
        <circle cx={size / 2} cy={size / 2} r={r} className={`ring-track ${status ?? ''}`} strokeWidth={stroke} fill="none" />
        {value !== null && (
          <circle cx={size / 2} cy={size / 2} r={r} className={`ring-fill ${status ?? ''}`} strokeWidth={stroke} fill="none"
                  strokeDasharray={`${(v / 100) * c} ${c}`} strokeLinecap="round" transform={`rotate(-90 ${size / 2} ${size / 2})`} />
        )}
      </svg>
      <div className="ring-value">{value ?? '–'}</div>
    </div>
  );
}

// ------------------------------------------------------------------ sparkline (stat-tile trend)

export function Sparkline({ values, width = 120, height = 32, label }: { values: number[]; width?: number; height?: number; label: string }) {
  if (values.length < 2) return null;
  const lo = Math.min(...values), hi = Math.max(...values);
  const span = hi - lo || 1;
  const pts = values.map((v, i) => [(i / (values.length - 1)) * (width - 6) + 3, height - 3 - ((v - lo) / span) * (height - 6)]);
  const last = pts[pts.length - 1];
  return (
    <svg className="spark" width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img"
         aria-label={`${label}: ${values[0]} to ${values[values.length - 1]}`}>
      <polyline points={pts.map((p) => p.join(',')).join(' ')} fill="none" className="spark-line" />
      <circle cx={last[0]} cy={last[1]} r={4} className="spark-dot" />
    </svg>
  );
}

// ------------------------------------------------------------------ mini columns (issue trend per crawl)

export function MiniBars({ values, label }: { values: number[]; label: string }) {
  const max = Math.max(1, ...values);
  const shown = values.slice(-12);
  return (
    <span className="minibars" role="img" aria-label={`${label}, last ${shown.length} crawls: ${shown.join(', ')}`}>
      {shown.map((v, i) => (
        <span key={i} className={i === shown.length - 1 ? 'mb now' : 'mb'} style={{ height: `${Math.max(2, (v / max) * 22)}px` }}
              title={`Crawl ${values.length - shown.length + i + 1}: ${v}`} />
      ))}
    </span>
  );
}

// ------------------------------------------------------------------ horizontal bars (position bands)

export function HBars({ rows, label }: { rows: { name: string; value: number }[]; label: string }) {
  const max = Math.max(1, ...rows.map((r) => r.value));
  return (
    <div className="hbars" role="list" aria-label={label}>
      {rows.map((r) => (
        <div key={r.name} className="hbar" role="listitem" title={`${r.name}: ${r.value}`}>
          <span className="hbar-name">{r.name}</span>
          <span className="hbar-track"><span className="hbar-fill" style={{ width: `${(r.value / max) * 100}%` }} /></span>
          <span className="hbar-value">{r.value.toLocaleString()}</span>
        </div>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ area/line chart over time, with crosshair

export function TimeChart({ points, label, format = compact, height = 160 }: {
  points: { x: string; y: number }[]; label: string; format?: (n: number) => string; height?: number;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const ref = useRef<SVGSVGElement>(null);
  const id = useId();
  const [box, W] = useWidth<HTMLDivElement>(600);
  const H = height, padL = 44, padR = 12, padT = 10, padB = 24;
  const geo = useMemo(() => {
    const max = Math.max(1, ...points.map((p) => p.y));
    const step = niceStep(max / 3);
    const top = Math.ceil(max / step) * step;
    const x = (i: number) => padL + (points.length < 2 ? 0 : (i / (points.length - 1)) * (W - padL - padR));
    const y = (v: number) => padT + (1 - v / top) * (H - padT - padB);
    const ticks = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step);
    return { x, y, ticks };
  }, [points, H, W]);

  if (points.length === 0) return <p className="muted small">No data yet.</p>;
  const line = points.map((p, i) => `${i ? 'L' : 'M'}${geo.x(i).toFixed(1)},${geo.y(p.y).toFixed(1)}`).join('');
  const area = `${line}L${geo.x(points.length - 1)},${geo.y(0)}L${geo.x(0)},${geo.y(0)}Z`;
  const labelIdx = [...new Set([0, Math.floor((points.length - 1) / 2), points.length - 1])];
  // Several points on one day (e.g. crawls): show the time as well, or the labels repeat.
  const sameDay = points[0].x.length > 10 && shortDay(points[0].x) === shortDay(points[points.length - 1].x);
  const xLabel = (x: string) => (sameDay ? new Date(x).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' }) : shortDay(x));

  const pick = (clientX: number) => {
    const box = ref.current?.getBoundingClientRect();
    if (!box) return;
    const sx = ((clientX - box.left) / box.width) * W;
    const i = Math.round(((sx - padL) / (W - padL - padR)) * (points.length - 1));
    setHover(Math.max(0, Math.min(points.length - 1, i)));
  };
  const h = hover === null ? null : points[hover];

  return (
    <figure className="timechart">
      <div className="timechart-plot" ref={box}>
        <svg ref={ref} width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-labelledby={id} tabIndex={0}
             onPointerMove={(e) => pick(e.clientX)} onPointerLeave={() => setHover(null)}
             onFocus={() => setHover(points.length - 1)} onBlur={() => setHover(null)}
             onKeyDown={(e) => {
               if (e.key === 'ArrowLeft') setHover((v) => Math.max(0, (v ?? points.length) - 1));
               if (e.key === 'ArrowRight') setHover((v) => Math.min(points.length - 1, (v ?? -1) + 1));
             }}>
          <title id={id}>{label}</title>
          {geo.ticks.map((t) => (
            <g key={t}>
              <line x1={padL} x2={W - padR} y1={geo.y(t)} y2={geo.y(t)} className={t === 0 ? 'axis' : 'grid'} vectorEffect="non-scaling-stroke" />
              <text x={padL - 6} y={geo.y(t) + 4} className="tick" textAnchor="end">{compact(t)}</text>
            </g>
          ))}
          {labelIdx.map((i) => (
            <text key={i} x={geo.x(i)} y={H - 6} className="tick"
                  textAnchor={i === 0 ? 'start' : i === points.length - 1 ? 'end' : 'middle'}>
              {xLabel(points[i].x)}
            </text>
          ))}
          <path d={area} className="area" />
          <path d={line} className="line" vectorEffect="non-scaling-stroke" />
          {h && hover !== null && <line x1={geo.x(hover)} x2={geo.x(hover)} y1={padT} y2={H - padB} className="crosshair" vectorEffect="non-scaling-stroke" />}
        </svg>
        {h && hover !== null && (
          <div className="tip" style={{ left: `${(geo.x(hover) / W) * 100}%`, top: `${(geo.y(h.y) / H) * 100}%` }}>
            <strong>{format(h.y)}</strong><span>{sameDay ? `${shortDay(h.x)}, ${xLabel(h.x)}` : shortDay(h.x)}</span>
          </div>
        )}
        {h && hover !== null && (
          <span className="dot" style={{ left: `${(geo.x(hover) / W) * 100}%`, top: `${(geo.y(h.y) / H) * 100}%` }} />
        )}
      </div>
      <details className="as-table">
        <summary>See the numbers</summary>
        <table className="mini-table"><tbody>
          {points.map((p) => <tr key={p.x}><td>{sameDay ? `${shortDay(p.x)}, ${xLabel(p.x)}` : shortDay(p.x)}</td><td className="num">{p.y.toLocaleString()}</td></tr>)}
        </tbody></table>
      </details>
    </figure>
  );
}

function shortDay(iso: string) {
  return new Date(iso.length === 10 ? iso + 'T00:00:00' : iso).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function niceStep(raw: number) {
  if (raw <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(raw));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
}

// ------------------------------------------------------------------ delta (signed, coloured by whether up is good)

export function Delta({ value, upIsGood = true, format = (n: number) => n.toLocaleString(), suffix }: {
  value: number | null | undefined; upIsGood?: boolean; format?: (n: number) => string; suffix?: string;
}) {
  if (value === null || value === undefined) return null;
  if (value === 0) return <span className="delta flat">±0{suffix}</span>;
  const good = value > 0 === upIsGood;
  return <span className={`delta ${good ? 'up' : 'down'}`}>{value > 0 ? '▲' : '▼'} {format(Math.abs(value))}{suffix}</span>;
}
