/**
 * Lightweight Charts series primitive that paints the person's drawings on the price pane, recomputing pixel
 * positions on every frame so drawings follow panning, zooming and resizes. Horizontal lines also get a price-scale
 * label and vertical lines a time-scale label. Included in the PNG export because it paints on the chart canvas.
 */
import type {
  IChartApiBase,
  ISeriesApi,
  ISeriesPrimitive,
  ISeriesPrimitiveAxisView,
  ISeriesPrimitivePaneRenderer,
  ISeriesPrimitivePaneView,
  SeriesAttachedParameter,
  SeriesType,
  Time,
} from 'lightweight-charts';
import { channelOffset, extendLine, fibPrices, handlePoint, positionStats, textFontSize, timeToLogical, type TimeIndex, type XY } from './geometry';
import { makeMapper, type Mapper } from './mapper';
import type { Drawing } from './types';

const UP = '#089981';
const DOWN = '#F23645';
const FONT = 'Inter, ui-sans-serif, sans-serif';

export function withAlpha(hex: string, alpha: number): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex);
  if (!m) return hex;
  const n = parseInt(m[1]!, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

/** Text colour that reads on a given background swatch. */
function contrast(hex: string): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex);
  if (!m) return '#FFFFFF';
  const n = parseInt(m[1]!, 16);
  const lum = 0.299 * ((n >> 16) & 255) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255);
  return lum > 160 ? '#131722' : '#FFFFFF';
}

export interface DrawingsSnapshot {
  drawings: Drawing[];
  draft: Drawing | null;
  selectedId: string | null;
  hidden: boolean;
  index: TimeIndex;
  digits: number;
}

export class DrawingsPrimitive implements ISeriesPrimitive<Time> {
  private chart: IChartApiBase<Time> | null = null;
  private series: ISeriesApi<SeriesType, Time> | null = null;
  private requestUpdate: (() => void) | null = null;
  private snap: DrawingsSnapshot = { drawings: [], draft: null, selectedId: null, hidden: false, index: { times: [], interval: 3600 }, digits: 5 };
  private readonly view: ISeriesPrimitivePaneView;

  constructor() {
    const renderer: ISeriesPrimitivePaneRenderer = {
      draw: (target) => {
        const m = this.mapper();
        if (!m) return;
        target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
          const { drawings, draft, selectedId, hidden } = this.snap;
          const list = hidden ? [] : drawings;
          for (const d of list) this.paint(ctx, m, d, mediaSize.width, mediaSize.height, d.id === selectedId);
          if (draft) this.paint(ctx, m, draft, mediaSize.width, mediaSize.height, true);
        });
      },
    };
    this.view = { zOrder: () => 'top', renderer: () => renderer };
  }

  mapper(): Mapper | null {
    return this.chart && this.series ? makeMapper(this.chart, this.series, this.snap.index) : null;
  }

  attached(p: SeriesAttachedParameter<Time>): void {
    this.chart = p.chart;
    this.series = p.series;
    this.requestUpdate = p.requestUpdate;
  }

  detached(): void {
    this.chart = null;
    this.series = null;
    this.requestUpdate = null;
  }

  set(snap: DrawingsSnapshot): void {
    this.snap = snap;
    this.requestUpdate?.();
  }

  paneViews(): readonly ISeriesPrimitivePaneView[] {
    return [this.view];
  }

  priceAxisViews(): readonly ISeriesPrimitiveAxisView[] {
    const series = this.series;
    if (!series || this.snap.hidden) return [];
    return this.snap.drawings
      .filter((d) => (d.type === 'hline' || d.type === 'hray') && d.points[0])
      .map((d) => {
        const price = d.points[0]!.p;
        return {
          coordinate: () => series.priceToCoordinate(price) ?? -100,
          text: () => price.toFixed(this.snap.digits),
          textColor: () => contrast(d.color),
          backColor: () => d.color,
        };
      });
  }

  timeAxisViews(): readonly ISeriesPrimitiveAxisView[] {
    const m = this.mapper();
    if (!m || this.snap.hidden) return [];
    return this.snap.drawings
      .filter((d) => d.type === 'vline' && d.points[0])
      .map((d) => {
        const pt = d.points[0]!;
        return {
          coordinate: () => m.toPx(pt)?.x ?? -100,
          text: () => new Date(Math.round(pt.t) * 1000).toISOString().slice(0, 16).replace('T', ' '),
          textColor: () => contrast(d.color),
          backColor: () => d.color,
        };
      });
  }

  private paint(ctx: CanvasRenderingContext2D, m: Mapper, d: Drawing, w: number, h: number, selected: boolean): void {
    const px = d.points.map((p) => m.toPx(p));
    if (px.some((p) => p == null)) return;
    const pts = px as XY[];
    const [a, b, c] = pts;
    if (!a) return;
    const digits = this.snap.digits;
    ctx.save();
    ctx.lineWidth = d.width;
    ctx.strokeStyle = d.color;
    ctx.fillStyle = d.color;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.setLineDash(d.dashed ? [6, 4] : []);
    const line = (s: XY, e: XY) => {
      ctx.beginPath();
      ctx.moveTo(s.x, s.y);
      ctx.lineTo(e.x, e.y);
      ctx.stroke();
    };
    const label = (text: string, x: number, y: number, color = d.color, align: CanvasTextAlign = 'left') => {
      ctx.save();
      ctx.setLineDash([]);
      ctx.font = `11px ${FONT}`;
      ctx.fillStyle = color;
      ctx.textAlign = align;
      ctx.textBaseline = 'bottom';
      ctx.fillText(text, x, y);
      ctx.restore();
    };
    const pill = (text: string, x: number, y: number, bg: string) => {
      ctx.save();
      ctx.setLineDash([]);
      ctx.font = `11px ${FONT}`;
      const tw = ctx.measureText(text).width;
      ctx.fillStyle = bg;
      ctx.fillRect(x - tw / 2 - 6, y - 9, tw + 12, 18);
      ctx.fillStyle = contrast(bg.startsWith('#') ? bg : '#131722');
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(text, x, y);
      ctx.restore();
    };

    switch (d.type) {
      case 'trend':
        if (b) line(a, b);
        break;
      case 'arrow':
        if (b) {
          line(a, b);
          const ang = Math.atan2(b.y - a.y, b.x - a.x);
          const size = 8 + d.width * 2;
          ctx.setLineDash([]);
          ctx.beginPath();
          ctx.moveTo(b.x, b.y);
          ctx.lineTo(b.x - size * Math.cos(ang - 0.45), b.y - size * Math.sin(ang - 0.45));
          ctx.lineTo(b.x - size * Math.cos(ang + 0.45), b.y - size * Math.sin(ang + 0.45));
          ctx.closePath();
          ctx.fill();
        }
        break;
      case 'ray':
        if (b) line(...extendLine(a, b, w, h, 'ray'));
        break;
      case 'extended':
        if (b) line(...extendLine(a, b, w, h, 'both'));
        break;
      case 'hline':
        line({ x: 0, y: a.y }, { x: w, y: a.y });
        break;
      case 'hray':
        line(a, { x: w, y: a.y });
        break;
      case 'vline':
        line({ x: a.x, y: 0 }, { x: a.x, y: h });
        break;
      case 'rect':
        if (b) {
          ctx.fillStyle = withAlpha(d.color, 0.15);
          ctx.fillRect(Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(b.x - a.x), Math.abs(b.y - a.y));
          ctx.strokeRect(Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(b.x - a.x), Math.abs(b.y - a.y));
        }
        break;
      case 'ellipse':
        if (b) {
          ctx.beginPath();
          ctx.ellipse((a.x + b.x) / 2, (a.y + b.y) / 2, Math.abs(b.x - a.x) / 2, Math.abs(b.y - a.y) / 2, 0, 0, Math.PI * 2);
          ctx.fillStyle = withAlpha(d.color, 0.15);
          ctx.fill();
          ctx.stroke();
        }
        break;
      case 'channel':
        if (b) {
          line(a, b);
          if (c) {
            const off = channelOffset(d.points);
            const a2 = m.toPx({ t: d.points[0]!.t, p: d.points[0]!.p + off });
            const b2 = m.toPx({ t: d.points[1]!.t, p: d.points[1]!.p + off });
            if (a2 && b2) {
              line(a2, b2);
              ctx.beginPath();
              ctx.moveTo(a.x, a.y);
              ctx.lineTo(b.x, b.y);
              ctx.lineTo(b2.x, b2.y);
              ctx.lineTo(a2.x, a2.y);
              ctx.closePath();
              ctx.fillStyle = withAlpha(d.color, 0.1);
              ctx.fill();
              ctx.save();
              ctx.lineWidth = 1;
              ctx.setLineDash([4, 4]);
              line({ x: a.x, y: (a.y + a2.y) / 2 }, { x: b.x, y: (b.y + b2.y) / 2 });
              ctx.restore();
            }
          }
        }
        break;
      case 'fib':
        if (b) {
          const x1 = Math.min(a.x, b.x);
          const x2 = Math.max(a.x, b.x);
          ctx.save();
          ctx.lineWidth = 1;
          ctx.setLineDash([4, 4]);
          ctx.globalAlpha = 0.6;
          line(a, b);
          ctx.restore();
          const levels = fibPrices(d.points[0]!, d.points[1]!);
          ctx.lineWidth = Math.max(1, d.width - 1);
          for (const { level, price } of levels) {
            const y = this.series?.priceToCoordinate(price);
            if (y == null) continue;
            const color = level === 0.5 || level === 0.618 ? d.color : withAlpha(d.color, 0.75);
            ctx.strokeStyle = color;
            line({ x: x1, y }, { x: x2, y });
            label(`${level} (${price.toFixed(digits)})`, x1 + 4, y - 2, color);
          }
        }
        break;
      case 'measure':
        if (b) {
          const p0 = d.points[0]!;
          const p1 = d.points[1]!;
          const up = p1.p >= p0.p;
          const tone = up ? UP : DOWN;
          ctx.fillStyle = withAlpha(tone, 0.15);
          ctx.fillRect(Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(b.x - a.x), Math.abs(b.y - a.y));
          ctx.strokeStyle = tone;
          ctx.lineWidth = 1;
          ctx.setLineDash([]);
          line({ x: (a.x + b.x) / 2, y: a.y }, { x: (a.x + b.x) / 2, y: b.y });
          const dp = p1.p - p0.p;
          const pct = p0.p !== 0 ? (dp / p0.p) * 100 : 0;
          const ix = this.snap.index;
          const bars = Math.round(timeToLogical(ix, p1.t) - timeToLogical(ix, p0.t));
          const sign = dp >= 0 ? '+' : '';
          pill(`${sign}${dp.toFixed(digits)} (${sign}${pct.toFixed(2)}%) · ${bars} bars`, (a.x + b.x) / 2, up ? Math.min(a.y, b.y) - 14 : Math.max(a.y, b.y) + 14, tone);
        }
        break;
      case 'position': {
        const s = positionStats(d.points);
        if (b && c && s) {
          const x1 = Math.min(a.x, b.x);
          const bw = Math.max(1, Math.abs(b.x - a.x));
          ctx.setLineDash([]);
          ctx.fillStyle = withAlpha(UP, 0.18);
          ctx.fillRect(x1, Math.min(a.y, b.y), bw, Math.abs(b.y - a.y));
          ctx.fillStyle = withAlpha(DOWN, 0.18);
          ctx.fillRect(x1, Math.min(a.y, c.y), bw, Math.abs(c.y - a.y));
          ctx.lineWidth = 1;
          ctx.strokeStyle = '#787B86';
          line({ x: x1, y: a.y }, { x: x1 + bw, y: a.y });
          const cx = x1 + bw / 2;
          const tDiff = Math.abs(s.target - s.entry);
          const sDiff = Math.abs(s.entry - s.stop);
          pill(`Target ${tDiff.toFixed(digits)}`, cx, b.y + (b.y < a.y ? -12 : 12), UP);
          pill(`Stop ${sDiff.toFixed(digits)}`, cx, c.y + (c.y > a.y ? 12 : -12), DOWN);
          pill(`${s.long ? 'Long' : 'Short'} · R:R ${s.rr == null ? '—' : s.rr.toFixed(2)}`, cx, a.y, '#131722');
        }
        break;
      }
      case 'text': {
        const size = textFontSize(d.width);
        ctx.font = `600 ${size}px ${FONT}`;
        ctx.textBaseline = 'alphabetic';
        ctx.fillText(d.text || (selected ? 'Text' : ''), a.x, a.y);
        break;
      }
      case 'brush':
        if (pts.length > 1) {
          ctx.beginPath();
          ctx.moveTo(a.x, a.y);
          for (const q of pts.slice(1)) ctx.lineTo(q.x, q.y);
          ctx.stroke();
        }
        break;
    }

    if (selected && d.type !== 'brush') {
      ctx.setLineDash([]);
      ctx.lineWidth = 1.5;
      for (let i = 0; i < pts.length; i++) {
        const q = handlePoint(d, pts, i, w);
        if (!q) continue;
        ctx.beginPath();
        ctx.arc(q.x, q.y, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = '#FFFFFF';
        ctx.fill();
        ctx.strokeStyle = d.type === 'position' ? '#2962FF' : d.color === '#FFFFFF' ? '#131722' : d.color;
        ctx.stroke();
      }
    }
    ctx.restore();
  }
}
