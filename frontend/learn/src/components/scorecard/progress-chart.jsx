import { useEffect, useLayoutEffect, useRef, useState } from 'react';

const SERIES = [
  { key: 'exam', label: 'Chapter Exams', color: 'var(--color-primary)' },
  { key: 'homework', label: 'Homework', color: 'var(--color-info)' },
  { key: 'additional_exam', label: 'Additional Exams', color: 'var(--color-warning)' },
];

const Y_TICKS = [0, 25, 50, 75, 100];
const PAD = { t: 12, r: 12, b: 26, l: 40 }; // room for "100%" on the left, the period labels below
const INSET = 14; // keeps the first and last points (and their labels) off the plot edges
const LABEL_SLOT = 48; // px one period label needs; narrower charts show every 2nd, 3rd... label
const TIP_GAP = 12; // between the crosshair and the tooltip card
const DAY_MS = 86400000;

// A bucket's `key` is the calendar date it starts on in the student's zone
// (backend exams.services._buckets: week = one day, month = six days, all =
// one calendar month). Read as a plain date (UTC) so no zone can shift it.
const DAY = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
const MONTH = new Intl.DateTimeFormat('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' });
const MONTH_SHORT = new Intl.DateTimeFormat('en-US', { month: 'short', timeZone: 'UTC' });

function bucketStart(bucket) {
  const [y, m, d] = String(bucket.key).split('-').map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  return Number.isNaN(date.getTime()) ? null : date;
}

/** The tooltip's date: "Dec 9, 2026" (week), "Dec 4 – 9, 2026" (a month bucket's six days), "December 2026" (all time). */
function tooltipDate(bucket, range) {
  const start = bucketStart(bucket);
  if (!start) return bucket.label;
  if (range === 'all') return MONTH.format(start);
  if (range === 'month') {
    const last = new Date(start.getTime() + 5 * DAY_MS);
    return typeof DAY.formatRange === 'function' ? DAY.formatRange(start, last) : `${DAY.format(start)} – ${DAY.format(last)}`;
  }
  return DAY.format(start);
}

/** The x-axis label: all time as "Dec ’26" (never "Dec 26"); week and month as the API labels them. */
function axisLabel(bucket, range) {
  const start = range === 'all' ? bucketStart(bucket) : null;
  return start ? `${MONTH_SHORT.format(start)} ’${String(start.getUTCFullYear()).slice(2)}` : bucket.label;
}

const hasScore = (bucket) => SERIES.some((s) => bucket[s.key] != null);
const MOVE = 'transform 180ms ease-out'; // crosshair and tooltip glide between dates

/**
 * A smooth path through the points that never overshoots them (monotone
 * cubic, as d3's curveMonotoneX): between two scores the line stays within
 * those two values, so it can never dip below 0% or rise above 100%.
 */
function smoothPath(points) {
  if (points.length < 2) return '';
  const n = points.length;
  const dx = [];
  const slope = [];
  for (let i = 0; i < n - 1; i++) {
    dx.push(points[i + 1].x - points[i].x);
    slope.push((points[i + 1].y - points[i].y) / dx[i]);
  }
  const tangent = [slope[0]];
  for (let i = 1; i < n - 1; i++) {
    const a = slope[i - 1];
    const b = slope[i];
    if (a * b <= 0) {
      tangent.push(0);
    } else {
      const p = (a * dx[i] + b * dx[i - 1]) / (dx[i - 1] + dx[i]);
      tangent.push(Math.sign(a) * Math.min(Math.abs(a), Math.abs(b), 0.5 * Math.abs(p)) * 2);
    }
  }
  tangent.push(slope[n - 2]);
  let d = `M${points[0].x} ${points[0].y}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i] / 3;
    d += ` C${points[i].x + h} ${points[i].y + tangent[i] * h} ${points[i + 1].x - h} ${points[i + 1].y - tangent[i + 1] * h} ${points[i + 1].x} ${points[i + 1].y}`;
  }
  return d;
}

/**
 * Score trend (Learn ProgressChart): one smooth line per category through the
 * buckets the scorecard API returns, a marker at every real score. A bucket
 * without a score has no marker and no value; the line joins the real scores
 * either side. Hovering (mouse) or tapping / dragging (touch) picks the
 * nearest date: a crosshair marks it, its markers fill in, and a tooltip card
 * beside the crosshair lists the three categories ("—" where there is no
 * score). Drawn in px from the measured box, so text stays readable on phones
 * and the chart fills its card when the card is stretched to the ring card.
 */
export function ProgressChart({ buckets, range }) {
  const [hover, setHover] = useState(null);
  const wrapRef = useRef(null);
  const svgRef = useRef(null);
  const tipRef = useRef(null);
  const [box, setBox] = useState(null);
  const [tipSize, setTipSize] = useState(null);
  const tipShown = useRef(false);
  // Below md the cards stack, so the chart can be taller (room for the tooltip).
  const [stacked, setStacked] = useState(() => typeof window !== 'undefined' && !window.matchMedia('(min-width: 768px)').matches);
  useEffect(() => {
    const query = window.matchMedia('(min-width: 768px)');
    const update = () => setStacked(!query.matches);
    query.addEventListener('change', update);
    return () => query.removeEventListener('change', update);
  }, []);

  useLayoutEffect(() => {
    const el = wrapRef.current;
    if (!el) return undefined;
    const measure = () => setBox({ w: el.clientWidth, h: el.clientHeight });
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // The tooltip's size, for placing it beside the crosshair inside the chart.
  useLayoutEffect(() => {
    if (hover == null) {
      setTipSize(null);
      return;
    }
    if (!tipRef.current) return;
    const w = tipRef.current.offsetWidth;
    const h = tipRef.current.offsetHeight;
    setTipSize((s) => (s && s.w === w && s.h === h ? s : { w, h }));
  }, [hover]);

  // A tap outside the chart, or Escape, closes it (a mouse closes it by leaving).
  useEffect(() => {
    if (hover == null) return undefined;
    const onPointerDown = (e) => {
      if (!wrapRef.current?.contains(e.target)) setHover(null);
    };
    const onKeyDown = (e) => {
      if (e.key === 'Escape') setHover(null);
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [hover]);

  // Glide only from one placed date to the next, never when the tooltip first appears.
  const glide = tipShown.current && hover != null;

  const width = box?.w || 0;
  // Natural height from the width (180-260px beside the ring card, 220-280px
  // on phones); the box grows past it only when the card is stretched.
  const naturalH = stacked
    ? Math.max(220, Math.min(280, Math.round(width * 0.75)))
    : Math.max(180, Math.min(260, Math.round(width * 0.4)));
  const height = Math.max(box?.h || 0, naturalH);
  const plotW = Math.max(width - PAD.l - PAD.r, 0);
  const plotH = Math.max(height - PAD.t - PAD.b, 0);
  const n = buckets.length;
  const xAt = (i) => (n <= 1 ? PAD.l + plotW / 2 : PAD.l + INSET + (i / (n - 1)) * (plotW - 2 * INSET));
  const yAt = (v) => PAD.t + (1 - Math.max(0, Math.min(100, v)) / 100) * plotH;
  const labelStep = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / LABEL_SLOT))));

  const visible = SERIES.filter((s) => buckets.some((b) => b[s.key] != null));
  const pointsOf = (key) => buckets.flatMap((b, i) => (b[key] == null ? [] : [{ x: xAt(i), y: yAt(b[key]) }]));

  // The nearest date that has a score: an empty date gets no crosshair or tooltip.
  const pick = (e) => {
    if (!n || !svgRef.current) return;
    const x = e.clientX - svgRef.current.getBoundingClientRect().left;
    let best = null;
    for (let i = 0; i < n; i++) {
      if (hasScore(buckets[i]) && (best == null || Math.abs(xAt(i) - x) < Math.abs(xAt(best) - x))) best = i;
    }
    setHover(best);
  };

  // Beside the crosshair (on the roomier side) so it never covers the hovered
  // points; on a narrow chart where neither side fits, over the crosshair at
  // the height that covers the fewest of those points. Always inside the chart.
  let tip = null;
  if (hover != null && hover < n && tipSize) {
    const cx = xAt(hover);
    const { w, h } = tipSize;
    let x;
    let crossing = false;
    const leftFits = cx - TIP_GAP - w >= 0;
    const rightFits = cx + TIP_GAP + w <= width;
    if (leftFits && (cx > width / 2 || !rightFits)) x = cx - TIP_GAP - w;
    else if (rightFits) x = cx + TIP_GAP;
    else {
      x = Math.min(Math.max(cx - w / 2, 0), Math.max(width - w, 0));
      crossing = true;
    }
    let y = PAD.t;
    if (crossing) {
      const ys = SERIES.map((s) => buckets[hover][s.key]).filter((v) => v != null).map(yAt);
      const covered = (top) => ys.filter((py) => py + 6 > top && py - 6 < top + h).length;
      const lowest = Math.max(PAD.t, PAD.t + plotH - h);
      for (let top = PAD.t, best = Infinity; top <= lowest; top += 2) {
        const c = covered(top);
        if (c < best) {
          best = c;
          y = top;
        }
      }
    }
    tip = { x, y: Math.min(Math.max(y, 0), Math.max(height - h, 0)) };
  }
  useEffect(() => {
    tipShown.current = tip != null;
  });

  return (
    <div className="flex flex-1 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        {visible.map((s) => (
          <span key={s.key} className="text-text-muted inline-flex items-center gap-1.5 text-xs">
            <span className="inline-block h-2 w-2 rounded-full" style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
      </div>
      {/* Never shorter than the natural height; taller only when the card is. */}
      <div ref={wrapRef} className="relative flex-1" style={{ minHeight: box ? naturalH : undefined }}>
        {box && width > 0 && (
          <svg
            ref={svgRef}
            width={width}
            height={height}
            viewBox={`0 0 ${width} ${height}`}
            className="absolute inset-0"
            role="img"
            aria-label="Score trend by category"
            onPointerLeave={(e) => e.pointerType === 'mouse' && setHover(null)}
          >
            {Y_TICKS.map((g) => (
              <g key={g}>
                <line
                  x1={PAD.l}
                  x2={width - PAD.r}
                  y1={yAt(g)}
                  y2={yAt(g)}
                  stroke="var(--color-border-light)"
                  strokeWidth="1"
                  strokeDasharray={g === 0 ? undefined : '4 4'}
                />
                <text x={PAD.l - 8} y={yAt(g) + 4} textAnchor="end" fontSize="11" fill="var(--color-text-muted)">
                  {g}%
                </text>
              </g>
            ))}
            {buckets.map((b, i) =>
              i % labelStep === 0 ? (
                <text key={b.key} x={xAt(i)} y={height - 8} textAnchor="middle" fontSize="11" fill="var(--color-text-muted)">
                  {axisLabel(b, range)}
                </text>
              ) : null
            )}
            {hover != null && hover < n && (
              <line
                x1="0"
                x2="0"
                y1={PAD.t}
                y2={PAD.t + plotH}
                stroke="var(--color-text-muted)"
                strokeOpacity="0.45"
                strokeWidth="1"
                style={{ transform: `translateX(${xAt(hover)}px)`, transition: glide ? MOVE : 'none' }}
              />
            )}
            {visible.map((s) => (
              <path
                key={s.key}
                d={smoothPath(pointsOf(s.key))}
                fill="none"
                stroke={s.color}
                strokeWidth="2.25"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ))}
            {visible.map((s) =>
              buckets.map((b, i) =>
                b[s.key] == null ? null : (
                  <circle
                    key={`${s.key}-${b.key}`}
                    cx={xAt(i)}
                    cy={yAt(b[s.key])}
                    r={hover === i ? 4.5 : 3.25}
                    fill={hover === i ? s.color : 'var(--color-surface-elevated)'}
                    stroke={s.color}
                    strokeWidth="2"
                  />
                )
              )
            )}
            {/* One hit area over the whole plot: the nearest date follows the pointer. */}
            <rect
              x={PAD.l}
              y={PAD.t}
              width={plotW}
              height={plotH}
              fill="transparent"
              style={{ touchAction: 'pan-y' }}
              onPointerMove={pick}
              onPointerDown={pick}
            />
          </svg>
        )}
        {hover != null && hover < n && (
          <div
            ref={tipRef}
            aria-hidden="true"
            className="border-border-light bg-surface-elevated pointer-events-none absolute top-0 left-0 z-10 rounded-xl border px-3 py-2 shadow-md sm:px-3.5 sm:py-2.5"
            style={{
              transform: tip ? `translate(${tip.x}px, ${tip.y}px)` : undefined,
              transition: glide ? MOVE : 'none',
              visibility: tip ? 'visible' : 'hidden',
            }}
          >
            <p className="text-text-primary text-xs font-semibold sm:text-sm">{tooltipDate(buckets[hover], range)}</p>
            {SERIES.map((s) => (
              <p key={s.key} className="mt-0.5 text-xs font-medium whitespace-nowrap tabular-nums sm:mt-1 sm:text-sm" style={{ color: s.color }}>
                {s.label} : {buckets[hover][s.key] == null ? '—' : `${buckets[hover][s.key]}%`}
              </p>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
