/**
 * Pure geometry for chart drawings: mapping bar times to fractional bar indexes, extending lines to the pane edge,
 * the derived shapes (channel, Fibonacci, position) and hit testing in pixel space. No chart objects here, so it is
 * unit tested directly.
 */
import { FIB_LEVELS, type Drawing, type Pt } from './types';

export interface XY {
  x: number;
  y: number;
}

/** Bar times of the loaded candles and the usual bar interval, used to place points between and beyond bars. */
export interface TimeIndex {
  times: number[];
  interval: number;
}

export function makeTimeIndex(times: number[]): TimeIndex {
  const diffs: number[] = [];
  for (let i = 1; i < times.length; i++) diffs.push(times[i]! - times[i - 1]!);
  diffs.sort((a, b) => a - b);
  const interval = diffs.length ? diffs[Math.floor(diffs.length / 2)]! : 3600;
  return { times, interval: interval > 0 ? interval : 3600 };
}

/** Fractional bar index of a time. Between bars it interpolates; before the first or after the last bar it steps by the interval. */
export function timeToLogical(ix: TimeIndex, t: number): number {
  const { times, interval } = ix;
  const n = times.length;
  if (n === 0) return 0;
  if (t <= times[0]!) return (t - times[0]!) / interval;
  if (t >= times[n - 1]!) return n - 1 + (t - times[n - 1]!) / interval;
  let lo = 0;
  let hi = n - 1;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (times[mid]! <= t) lo = mid;
    else hi = mid;
  }
  const a = times[lo]!;
  const b = times[hi]!;
  return lo + (b === a ? 0 : (t - a) / (b - a));
}

/** Inverse of timeToLogical. */
export function logicalToTime(ix: TimeIndex, l: number): number {
  const { times, interval } = ix;
  const n = times.length;
  if (n === 0) return 0;
  if (l <= 0) return times[0]! + l * interval;
  if (l >= n - 1) return times[n - 1]! + (l - (n - 1)) * interval;
  const i = Math.floor(l);
  const a = times[i]!;
  const b = times[i + 1]!;
  return a + (b - a) * (l - i);
}

/** Points where the line through a and b meets the pane edges. `ray` extends past b only; `both` extends both ways. */
export function extendLine(a: XY, b: XY, w: number, h: number, mode: 'ray' | 'both'): [XY, XY] {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  if (dx === 0 && dy === 0) return [a, b];
  // Largest step along the direction that stays inside a generous box around the pane.
  const big = (w + h) * 4;
  const len = Math.hypot(dx, dy);
  const ux = dx / len;
  const uy = dy / len;
  const end = { x: b.x + ux * big, y: b.y + uy * big };
  const start = mode === 'both' ? { x: a.x - ux * big, y: a.y - uy * big } : a;
  return [start, end];
}

export function distToSegment(p: XY, a: XY, b: XY): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len2 = dx * dx + dy * dy;
  const t = len2 === 0 ? 0 : Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len2));
  return Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy));
}

/** The channel's parallel line: p0→p1 shifted by the price distance of p2 from the p0→p1 line. */
export function channelOffset(points: Pt[]): number {
  const [a, b, c] = points;
  if (!a || !b || !c) return 0;
  const k = b.t === a.t ? 0 : (c.t - a.t) / (b.t - a.t);
  return c.p - (a.p + (b.p - a.p) * k);
}

/** Fibonacci retracement: level 1 at the first point, level 0 at the second. */
export function fibPrices(a: Pt, b: Pt): { level: number; price: number }[] {
  return FIB_LEVELS.map((level) => ({ level, price: b.p + (a.p - b.p) * level }));
}

/** Risk/reward of a position drawing: entry, target and stop prices and the reward-to-risk ratio. */
export function positionStats(points: Pt[]): { entry: number; target: number; stop: number; long: boolean; rr: number | null } | null {
  const [e, t, s] = points;
  if (!e || !t || !s) return null;
  const risk = Math.abs(e.p - s.p);
  const reward = Math.abs(t.p - e.p);
  return { entry: e.p, target: t.p, stop: s.p, long: t.p >= e.p, rr: risk > 0 ? reward / risk : null };
}

export const HIT_TOLERANCE = 6;
export const HANDLE_RADIUS = 8;

export function textFontSize(width: number): number {
  return 12 + (width - 1) * 2;
}

export type Hit = { kind: 'handle'; index: number } | { kind: 'body' };

/**
 * Whether a pixel point touches a drawing. `px` holds the drawing's points in pixels (same order as `points`;
 * a position's stop and a channel's third point included). Handles are tested first so a point can be dragged.
 */
export function hitTest(d: Drawing, px: XY[], p: XY, w: number, h: number): Hit | null {
  const tol = HIT_TOLERANCE + d.width / 2;
  if (d.type !== 'brush') {
    for (let i = 0; i < px.length; i++) {
      const q = handlePoint(d, px, i, w);
      if (q && Math.hypot(q.x - p.x, q.y - p.y) <= HANDLE_RADIUS) return { kind: 'handle', index: i };
    }
  }
  const [a, b, c] = px;
  if (!a) return null;
  const near = (s: XY, e: XY) => distToSegment(p, s, e) <= tol;
  const inBox = (x1: number, y1: number, x2: number, y2: number) =>
    p.x >= Math.min(x1, x2) - tol && p.x <= Math.max(x1, x2) + tol && p.y >= Math.min(y1, y2) - tol && p.y <= Math.max(y1, y2) + tol;
  let hit = false;
  switch (d.type) {
    case 'hline':
      hit = Math.abs(p.y - a.y) <= tol;
      break;
    case 'hray':
      hit = Math.abs(p.y - a.y) <= tol && p.x >= a.x - tol;
      break;
    case 'vline':
      hit = Math.abs(p.x - a.x) <= tol;
      break;
    case 'text': {
      const size = textFontSize(d.width);
      const tw = Math.max(1, (d.text ?? '').length) * size * 0.6;
      hit = p.x >= a.x - 2 && p.x <= a.x + tw + 2 && p.y >= a.y - size - 2 && p.y <= a.y + 4;
      break;
    }
    case 'brush':
      for (let i = 1; i < px.length && !hit; i++) hit = near(px[i - 1]!, px[i]!);
      break;
    default: {
      if (!b) return null;
      if (d.type === 'trend' || d.type === 'arrow') hit = near(a, b);
      else if (d.type === 'ray') hit = near(...extendLine(a, b, w, h, 'ray'));
      else if (d.type === 'extended') hit = near(...extendLine(a, b, w, h, 'both'));
      else if (d.type === 'rect' || d.type === 'measure') hit = inBox(a.x, a.y, b.x, b.y);
      else if (d.type === 'ellipse') {
        const rx = Math.abs(b.x - a.x) / 2 + tol;
        const ry = Math.abs(b.y - a.y) / 2 + tol;
        const cx = (a.x + b.x) / 2;
        const cy = (a.y + b.y) / 2;
        hit = rx > 0 && ry > 0 && ((p.x - cx) / rx) ** 2 + ((p.y - cy) / ry) ** 2 <= 1;
      } else if (d.type === 'fib') {
        // Only the level lines and the diagonal, so candles between the levels stay clickable.
        const x1 = Math.min(a.x, b.x);
        const x2 = Math.max(a.x, b.x);
        hit = near(a, b) || FIB_LEVELS.some((lv) => near({ x: x1, y: b.y + (a.y - b.y) * lv }, { x: x2, y: b.y + (a.y - b.y) * lv }));
      } else if (d.type === 'channel') {
        if (!c) {
          hit = near(a, b);
        } else {
          const dy = c.y - (a.y + (b.y - a.y) * (b.x === a.x ? 0 : (c.x - a.x) / (b.x - a.x)));
          const a2 = { x: a.x, y: a.y + dy };
          const b2 = { x: b.x, y: b.y + dy };
          hit = near(a, b) || near(a2, b2) || (p.x >= Math.min(a.x, b.x) && p.x <= Math.max(a.x, b.x) && insideBand(p, a, b, dy));
        }
      } else if (d.type === 'position') {
        hit = !!c && (inBox(a.x, a.y, b.x, b.y) || inBox(a.x, a.y, b.x, c.y));
      }
    }
  }
  return hit ? { kind: 'body' } : null;
}

function insideBand(p: XY, a: XY, b: XY, dy: number): boolean {
  const y = a.y + (b.y - a.y) * (b.x === a.x ? 0 : (p.x - a.x) / (b.x - a.x));
  return p.y >= Math.min(y, y + dy) && p.y <= Math.max(y, y + dy);
}

/** Where a drawing's draggable handle i is drawn. A horizontal line's handle stays inside the pane. */
export function handlePoint(d: Drawing, px: XY[], i: number, w: number): XY | null {
  const q = px[i];
  if (!q) return null;
  if (d.type === 'hline') return { x: Math.min(Math.max(q.x, 12), w - 12), y: q.y };
  return q;
}
