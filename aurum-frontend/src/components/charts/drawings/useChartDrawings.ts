/**
 * Mouse, touch and keyboard handling for chart drawings. With a drawing tool chosen, presses on the price pane create
 * a drawing (press-and-drag or click-click, as in TradingView) instead of panning. With the cursor, a press on a
 * drawing selects it and drags it or one of its handles; a press anywhere else pans the chart as usual.
 */
import { useEffect, useMemo, useRef, useState, type MutableRefObject, type RefObject } from 'react';
import type { IChartApi, ISeriesApi } from 'lightweight-charts';
import type { Candle } from '@/types/market';
import { newDrawingId, useDrawingStore } from '@/stores/drawingStore';
import { hitTest, logicalToTime, makeTimeIndex, textFontSize, timeToLogical, type Hit, type XY } from './geometry';
import { DrawingsPrimitive } from './drawingsPrimitive';
import type { Mapper } from './mapper';
import { TOOL_POINTS, type Drawing, type DrawingType, type Pt, type ToolId } from './types';

const EMPTY: Drawing[] = [];
const DRAG_THRESHOLD = 4;

/** Alt + key picks a tool (by physical key, so it works on every keyboard layout). */
export const TOOL_SHORTCUTS: Partial<Record<string, ToolId>> = {
  KeyT: 'trend',
  KeyH: 'hline',
  KeyJ: 'hray',
  KeyV: 'vline',
  KeyC: 'channel',
  KeyR: 'rect',
  KeyF: 'fib',
  KeyM: 'measure',
  KeyP: 'position',
  KeyN: 'text',
  KeyB: 'brush',
};

type Op =
  | { kind: 'create'; d: Drawing; fixed: number; downs: number; down: XY; dragged: boolean }
  | { kind: 'brush'; d: Drawing }
  | { kind: 'drag'; orig: Drawing; hit: Hit; start: Pt; startL: number; moved: boolean };

export interface TextEditor {
  id: string;
  x: number;
  y: number;
  value: string;
  size: number;
  color: string;
}

interface Args {
  instrument: string | undefined;
  wrapperRef: RefObject<HTMLDivElement | null>;
  chartRef: MutableRefObject<IChartApi | null>;
  seriesRef: MutableRefObject<ISeriesApi<'Candlestick'> | null>;
  candles: Candle[];
  digits: number;
}

const isTyping = (t: EventTarget | null) =>
  t instanceof HTMLElement && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName));

export function useChartDrawings({ instrument, wrapperRef, chartRef, seriesRef, candles, digits }: Args) {
  const [primitive] = useState(() => new DrawingsPrimitive());
  const [draft, setDraft] = useState<Drawing | null>(null);
  const [hover, setHover] = useState(false);
  const [editor, setEditor] = useState<TextEditor | null>(null);
  const drawings = useDrawingStore((s) => (instrument ? s.byInstrument[instrument] ?? EMPTY : EMPTY));
  const selectedId = useDrawingStore((s) => s.selectedId);
  const hidden = useDrawingStore((s) => s.hidden);
  const tool = useDrawingStore((s) => s.tool);
  const index = useMemo(() => makeTimeIndex(candles.map((c) => c.time)), [candles]);

  // Values the (once-bound) DOM listeners read.
  const live = useRef({ instrument, candles, index });
  live.current = { instrument, candles, index };
  const op = useRef<Op | null>(null);
  const editorRef = useRef<TextEditor | null>(null);
  editorRef.current = editor;

  useEffect(() => {
    const series = seriesRef.current;
    if (!instrument || !series) return;
    series.attachPrimitive(primitive);
    return () => {
      // On unmount the chart is removed first (its effect clears the ref), so only detach from a live series.
      // eslint-disable-next-line react-hooks/exhaustive-deps -- reading the ref at cleanup time is intended
      if (seriesRef.current === series) series.detachPrimitive(primitive);
    };
  }, [instrument, primitive, seriesRef]);

  useEffect(() => {
    primitive.set({ drawings, draft, selectedId, hidden, index, digits });
  }, [primitive, drawings, draft, selectedId, hidden, index, digits]);

  // A chosen tool or an open text box ends with a tool change or an instrument switch.
  useEffect(() => {
    op.current = null;
    setDraft(null);
  }, [tool, instrument]);

  useEffect(() => {
    const el = wrapperRef.current;
    if (!instrument || !el) return;
    const store = useDrawingStore.getState;

    const setScroll = (on: boolean) => chartRef.current?.applyOptions({ handleScroll: on, handleScale: on });
    const pos = (e: { clientX: number; clientY: number }): XY => {
      const r = el.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    const pane = () => {
      const ts = chartRef.current?.timeScale();
      return { w: ts?.width() ?? el.clientWidth, h: el.clientHeight - (ts?.height() ?? 0) };
    };
    const mapper = (): Mapper | null => primitive.mapper();
    const key = () => live.current.instrument!;

    /** The point under the pointer; with the magnet on, the nearest candle's open, high, low or close. */
    const pointAt = (m: Mapper, p: XY): Pt | null => {
      const raw = m.fromPx(p.x, p.y);
      if (!raw || !store().magnet) return raw;
      const { candles: cs } = live.current;
      const l = m.logicalAt(p.x);
      if (l == null || cs.length === 0) return raw;
      const i = Math.round(l);
      const bar = cs[Math.min(Math.max(i, 0), cs.length - 1)];
      if (!bar || i < 0 || i > cs.length - 1) return raw;
      const series = seriesRef.current;
      let best = raw.p;
      let bestD = Infinity;
      for (const v of [bar.open, bar.high, bar.low, bar.close]) {
        const y = series?.priceToCoordinate(v);
        if (y == null) continue;
        const d = Math.abs(y - p.y);
        if (d < bestD) {
          bestD = d;
          best = v;
        }
      }
      return { t: bar.time, p: best };
    };

    const hitAt = (m: Mapper, p: XY): { d: Drawing; hit: Hit } | null => {
      const s = store();
      if (s.hidden) return null;
      const { w, h } = pane();
      const list = s.byInstrument[key()] ?? [];
      // Selected first, then the most recently drawn on top.
      const ordered = [...list].reverse().sort((a, b) => Number(b.id === s.selectedId) - Number(a.id === s.selectedId));
      for (const d of ordered) {
        const px = d.points.map((q) => m.toPx(q));
        if (px.some((q) => q == null)) continue;
        const hit = hitTest(d, px as XY[], p, w, h);
        if (hit) return { d, hit };
      }
      return null;
    };

    const capture = (e: PointerEvent) => {
      try {
        el.setPointerCapture?.(e.pointerId);
      } catch {
        /* not supported (tests) */
      }
    };
    const release = (e: PointerEvent) => {
      try {
        el.releasePointerCapture?.(e.pointerId);
      } catch {
        /* ignore */
      }
    };

    const openEditor = (d: Drawing) => {
      const m = mapper();
      const q = d.points[0] && m?.toPx(d.points[0]);
      if (!q) return;
      const size = textFontSize(d.width);
      setEditor({ id: d.id, x: q.x, y: q.y - size - 4, value: d.text ?? '', size, color: d.color });
    };

    const finish = (d: Drawing) => {
      op.current = null;
      setDraft(null);
      setScroll(true);
      const s = store();
      const [a, b] = d.points;
      const needs = TOOL_POINTS[d.type];
      const degenerate = (needs === 2 || needs === 3) && a && b && a.t === b.t && a.p === b.p;
      if (degenerate || (d.type === 'brush' && d.points.length < 2)) return;
      s.add(key(), d);
      if (!s.keepDrawing) s.setTool('cursor');
      store().select(d.id);
      if (d.type === 'text') openEditor(d);
    };

    const start = (type: DrawingType, pt: Pt, p: XY): Extract<Op, { kind: 'create' | 'brush' }> | null => {
      const s = store();
      const base: Drawing = { id: newDrawingId(), type, points: [pt], ...s.style };
      const needs = TOOL_POINTS[type];
      if (needs === 1) {
        finish(type === 'text' ? { ...base, text: '' } : base);
        return null;
      }
      if (needs === 'free') return { kind: 'brush', d: base };
      const points = type === 'position' ? [pt, pt, pt] : [pt, pt];
      return { kind: 'create', d: { ...base, points }, fixed: 1, downs: 1, down: p, dragged: false };
    };

    /** Moves the point being placed (and a position's stop, kept 1:1 with the target until it is dragged). */
    const place = (o: Extract<Op, { kind: 'create' }>, pt: Pt): Drawing => {
      const points = [...o.d.points];
      const i = o.fixed;
      points[i] = pt;
      if (o.d.type === 'position' && i === 1) {
        const e = points[0]!;
        points[2] = { t: pt.t, p: 2 * e.p - pt.p };
      }
      return { ...o.d, points };
    };

    const onDown = (e: PointerEvent) => {
      if (e.button !== 0 || editorRef.current) return;
      const m = mapper();
      if (!m) return;
      const p = pos(e);
      const { w, h } = pane();
      const s = store();
      const current = op.current;
      if (current?.kind === 'create') {
        e.preventDefault();
        e.stopPropagation();
        current.downs += 1;
        current.down = p;
        current.dragged = false;
        return;
      }
      if (p.x < 0 || p.y < 0 || p.x > w || p.y > h) return;
      if (s.tool !== 'cursor') {
        const pt = pointAt(m, p);
        if (!pt) return;
        e.preventDefault();
        e.stopPropagation();
        const next = start(s.tool, pt, p);
        if (next) {
          op.current = next;
          setScroll(false);
          capture(e);
          setDraft(next.d);
        }
        return;
      }
      if (s.locked) return;
      const found = hitAt(m, p);
      if (!found) {
        if (s.selectedId) s.select(null);
        return;
      }
      e.preventDefault();
      e.stopPropagation();
      s.select(found.d.id);
      const startPt = m.fromPx(p.x, p.y);
      const startL = m.logicalAt(p.x);
      if (!startPt || startL == null) return;
      op.current = { kind: 'drag', orig: found.d, hit: found.hit, start: startPt, startL, moved: false };
      setScroll(false);
      capture(e);
    };

    const onMove = (e: PointerEvent) => {
      const m = mapper();
      if (!m) return;
      const p = pos(e);
      const o = op.current;
      if (!o) {
        const s = store();
        if (s.tool === 'cursor' && !s.locked && e.buttons === 0) {
          const over = !!hitAt(m, p);
          setHover((prev) => (prev === over ? prev : over));
        }
        return;
      }
      e.preventDefault();
      if (o.kind === 'create') {
        if (Math.hypot(p.x - o.down.x, p.y - o.down.y) > DRAG_THRESHOLD && e.buttons) o.dragged = true;
        const pt = pointAt(m, p);
        if (!pt) return;
        o.d = place(o, pt);
        setDraft(o.d);
      } else if (o.kind === 'brush') {
        const pt = m.fromPx(p.x, p.y);
        const last = o.d.points[o.d.points.length - 1];
        const lastPx = last && m.toPx(last);
        if (!pt || (lastPx && Math.hypot(lastPx.x - p.x, lastPx.y - p.y) < 2)) return;
        o.d = { ...o.d, points: [...o.d.points, pt] };
        setDraft(o.d);
      } else {
        const s = store();
        if (!o.moved) {
          s.checkpoint(key());
          o.moved = true;
        }
        const { index: ix } = live.current;
        const orig = o.orig;
        let points: Pt[];
        if (o.hit.kind === 'handle') {
          const i = o.hit.index;
          const pt = pointAt(m, p);
          if (!pt) return;
          points = [...orig.points];
          points[i] = pt;
          if (orig.type === 'position' && i === 1 && orig.points[2]) points[2] = { t: pt.t, p: orig.points[2].p };
          if (orig.type === 'position' && i === 2 && orig.points[1]) points[2] = { t: orig.points[1].t, p: pt.p };
        } else {
          const now = m.fromPx(p.x, p.y);
          const l = m.logicalAt(p.x);
          if (!now || l == null) return;
          const dL = l - o.startL;
          const dP = now.p - o.start.p;
          points = orig.points.map((q) => ({ t: logicalToTime(ix, timeToLogical(ix, q.t) + dL), p: q.p + dP }));
        }
        s.update(key(), { ...orig, points }, false);
      }
    };

    const onUp = (e: PointerEvent) => {
      const o = op.current;
      if (!o) return;
      e.preventDefault();
      e.stopPropagation();
      if (o.kind === 'brush') {
        release(e);
        finish(o.d);
        return;
      }
      if (o.kind === 'drag') {
        op.current = null;
        setScroll(true);
        release(e);
        return;
      }
      // First click without a drag: wait for the second click (click-click drawing).
      if (o.fixed === 1 && o.downs === 1 && !o.dragged) return;
      const needs = TOOL_POINTS[o.d.type] as number;
      o.fixed += 1;
      if (o.fixed >= needs) {
        release(e);
        finish(o.d);
        return;
      }
      // Channel: the third point sets the width; start it on the second line's position.
      const points = [...o.d.points, o.d.points[o.d.points.length - 1]!];
      o.d = { ...o.d, points };
      setDraft(o.d);
    };

    const onDblClick = (e: MouseEvent) => {
      const s = store();
      if (s.tool !== 'cursor' || s.locked) return;
      const m = mapper();
      if (!m) return;
      const found = hitAt(m, pos(e));
      if (found?.d.type === 'text') {
        e.stopPropagation();
        openEditor(found.d);
      }
    };

    const onKey = (e: KeyboardEvent) => {
      if (isTyping(e.target) || editorRef.current) return;
      const s = store();
      if (e.altKey && !e.ctrlKey && !e.metaKey && TOOL_SHORTCUTS[e.code]) {
        e.preventDefault();
        s.setToolbarOpen(true);
        s.setTool(TOOL_SHORTCUTS[e.code]!);
        return;
      }
      if (e.key === 'Escape') {
        if (op.current) {
          op.current = null;
          setDraft(null);
          setScroll(true);
        } else if (s.tool !== 'cursor') s.setTool('cursor');
        else if (s.selectedId) s.select(null);
        return;
      }
      if ((e.key === 'Delete' || e.key === 'Backspace') && s.selectedId && !s.locked) {
        e.preventDefault();
        s.remove(key(), s.selectedId);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        s.undo(key());
      }
    };

    el.addEventListener('pointerdown', onDown, true);
    el.addEventListener('pointermove', onMove, true);
    el.addEventListener('pointerup', onUp, true);
    el.addEventListener('dblclick', onDblClick, true);
    window.addEventListener('keydown', onKey);
    return () => {
      el.removeEventListener('pointerdown', onDown, true);
      el.removeEventListener('pointermove', onMove, true);
      el.removeEventListener('pointerup', onUp, true);
      el.removeEventListener('dblclick', onDblClick, true);
      window.removeEventListener('keydown', onKey);
      op.current = null;
    };
  }, [instrument, wrapperRef, chartRef, seriesRef, primitive]);

  const commitEditor = (value: string) => {
    const e = editorRef.current;
    editorRef.current = null;
    setEditor(null);
    if (!e || !instrument) return;
    const s = useDrawingStore.getState();
    const d = (s.byInstrument[instrument] ?? []).find((x) => x.id === e.id);
    if (!d) return;
    if (!value.trim()) s.remove(instrument, d.id);
    else if (value !== d.text) s.update(instrument, { ...d, text: value });
  };

  const drawingActive = tool !== 'cursor';
  const cursorClass = !instrument ? '' : drawingActive ? '[&_canvas]:!cursor-crosshair touch-none' : hover ? '[&_canvas]:!cursor-move' : '';

  return { editor, setEditor, commitEditor, cursorClass };
}
