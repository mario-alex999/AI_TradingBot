import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import ChartsPage from '@/pages/ChartsPage';
import { useChartStore } from '@/stores/chartStore';
import { useDrawingStore } from '@/stores/drawingStore';
import {
  channelOffset,
  extendLine,
  fibPrices,
  hitTest,
  logicalToTime,
  makeTimeIndex,
  positionStats,
  timeToLogical,
} from '@/components/charts/drawings/geometry';
import { DEFAULT_STYLE, type Drawing } from '@/components/charts/drawings/types';
import { renderWithProviders } from './render';

// jsdom has no PointerEvent; a MouseEvent with a pointer id is enough for the drawing handlers.
class PointerEventStub extends MouseEvent {
  pointerId: number;
  constructor(type: string, init: MouseEventInit & { pointerId?: number } = {}) {
    super(type, init);
    this.pointerId = init.pointerId ?? 1;
  }
}

const H = 3600;
const ix = makeTimeIndex([0, H, 2 * H, 5 * H]); // a gap between bars 2 and 3

const drawing = (over: Partial<Drawing>): Drawing => ({ id: 'x', type: 'trend', points: [], ...DEFAULT_STYLE, ...over });

describe('drawing geometry', () => {
  it('maps times to fractional bars and back, inside, between and beyond the candles', () => {
    expect(ix.interval).toBe(H);
    expect(timeToLogical(ix, H / 2)).toBeCloseTo(0.5);
    expect(timeToLogical(ix, 3.5 * H)).toBeCloseTo(2.5); // half-way across the gap
    expect(timeToLogical(ix, 7 * H)).toBeCloseTo(5); // two intervals past the last bar
    expect(timeToLogical(ix, -H)).toBeCloseTo(-1);
    for (const l of [-2, 0.25, 2.5, 3, 6.75]) expect(timeToLogical(ix, logicalToTime(ix, l))).toBeCloseTo(l);
  });

  it('extends rays and lines past the pane', () => {
    const [s, e] = extendLine({ x: 10, y: 10 }, { x: 20, y: 20 }, 100, 100, 'ray');
    expect(s).toEqual({ x: 10, y: 10 });
    expect(e.x).toBeGreaterThan(100);
    const [s2] = extendLine({ x: 10, y: 10 }, { x: 20, y: 20 }, 100, 100, 'both');
    expect(s2.x).toBeLessThan(0);
  });

  it('computes Fibonacci levels, channel width and risk-reward', () => {
    const fib = fibPrices({ t: 0, p: 1.1 }, { t: H, p: 1.2 });
    expect(fib.find((f) => f.level === 0)!.price).toBeCloseTo(1.2);
    expect(fib.find((f) => f.level === 1)!.price).toBeCloseTo(1.1);
    expect(fib.find((f) => f.level === 0.5)!.price).toBeCloseTo(1.15);
    expect(channelOffset([{ t: 0, p: 1 }, { t: 2, p: 3 }, { t: 1, p: 2.5 }])).toBeCloseTo(0.5);
    const pos = positionStats([{ t: 0, p: 1.1 }, { t: H, p: 1.13 }, { t: H, p: 1.09 }])!;
    expect(pos.long).toBe(true);
    expect(pos.rr).toBeCloseTo(3);
  });

  it('hit-tests handles before bodies, and misses empty space', () => {
    const d = drawing({ type: 'trend', points: [{ t: 0, p: 1 }, { t: 1, p: 1 }] });
    const px = [{ x: 10, y: 10 }, { x: 110, y: 110 }];
    expect(hitTest(d, px, { x: 11, y: 11 }, 800, 400)).toEqual({ kind: 'handle', index: 0 });
    expect(hitTest(d, px, { x: 60, y: 61 }, 800, 400)).toEqual({ kind: 'body' });
    expect(hitTest(d, px, { x: 60, y: 120 }, 800, 400)).toBeNull();
    const h = drawing({ type: 'hline', points: [{ t: 0, p: 1 }] });
    expect(hitTest(h, [{ x: 400, y: 50 }], { x: 700, y: 52 }, 800, 400)).toEqual({ kind: 'body' });
    const f = drawing({ type: 'fib', points: [{ t: 0, p: 1 }, { t: 1, p: 2 }] });
    const fpx = [{ x: 0, y: 200 }, { x: 200, y: 0 }];
    expect(hitTest(f, fpx, { x: 150, y: 100 }, 800, 400)).toEqual({ kind: 'body' }); // the 0.5 level
    expect(hitTest(f, fpx, { x: 40, y: 140 }, 800, 400)).toBeNull(); // between levels
    const r = drawing({ type: 'rect', points: [{ t: 0, p: 1 }, { t: 1, p: 1 }] });
    expect(hitTest(r, [{ x: 10, y: 10 }, { x: 100, y: 100 }], { x: 50, y: 50 }, 800, 400)).toEqual({ kind: 'body' });
  });
});

describe('drawing store', () => {
  beforeEach(() => useDrawingStore.setState({ byInstrument: {}, past: {}, selectedId: null, tool: 'cursor' }));

  it('keeps drawings per instrument with undo', () => {
    const s = useDrawingStore.getState();
    s.add('EURUSD', drawing({ id: 'a', type: 'hline', points: [{ t: 0, p: 1.1 }] }));
    s.add('XAUUSD', drawing({ id: 'b', type: 'hline', points: [{ t: 0, p: 2000 }] }));
    s.update('EURUSD', drawing({ id: 'a', type: 'hline', points: [{ t: 0, p: 1.2 }] }));
    expect(useDrawingStore.getState().byInstrument.EURUSD![0]!.points[0]!.p).toBe(1.2);
    s.undo('EURUSD');
    expect(useDrawingStore.getState().byInstrument.EURUSD![0]!.points[0]!.p).toBe(1.1);
    s.clear('EURUSD');
    expect(useDrawingStore.getState().byInstrument.EURUSD).toEqual([]);
    expect(useDrawingStore.getState().byInstrument.XAUUSD).toHaveLength(1);
    s.undo('EURUSD');
    expect(useDrawingStore.getState().byInstrument.EURUSD).toHaveLength(1);
  });
});

describe('Draw toolbar on the chart', () => {
  const realHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
  beforeAll(() => {
    (globalThis as unknown as { PointerEvent: typeof PointerEventStub }).PointerEvent = PointerEventStub;
    Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 500 });
  });
  afterAll(() => {
    if (realHeight) Object.defineProperty(HTMLElement.prototype, 'clientHeight', realHeight);
  });
  beforeEach(() => {
    useChartStore.setState({ instrument: 'EURUSD', timeframe: 'H1' });
    useDrawingStore.setState({ byInstrument: {}, past: {}, selectedId: null, tool: 'cursor', toolbarOpen: false, magnet: false, keepDrawing: false, locked: false, hidden: false });
  });

  const pointer = (el: Element, type: 'pointerDown' | 'pointerMove' | 'pointerUp', x: number, y: number, buttons = 1) =>
    fireEvent[type](el, { clientX: x, clientY: y, button: 0, buttons, pointerId: 1 });

  it('opens from the Draw button and places a horizontal line with one click', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ChartsPage />);
    const chart = await screen.findByTestId('candlestick-chart');
    expect(screen.queryByTestId('draw-toolbar')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^draw/i }));
    const bar = screen.getByTestId('draw-toolbar');
    await user.click(within(bar).getByRole('button', { name: /^horizontal line/i }));
    expect(useDrawingStore.getState().tool).toBe('hline');

    pointer(chart, 'pointerDown', 100, 50);
    pointer(chart, 'pointerUp', 100, 50, 0);
    const list = useDrawingStore.getState().byInstrument.EURUSD!;
    expect(list).toHaveLength(1);
    expect(list[0]!.type).toBe('hline');
    expect(list[0]!.points[0]!.p).toBeCloseTo(1.195);
    // Back to the cursor with the new line selected; the Draw button counts it.
    expect(useDrawingStore.getState().tool).toBe('cursor');
    expect(useDrawingStore.getState().selectedId).toBe(list[0]!.id);
    expect(screen.getByRole('button', { name: /^draw \(1\)/i })).toBeInTheDocument();

    // Delete removes it, Ctrl+Z brings it back.
    fireEvent.keyDown(window, { key: 'Delete' });
    expect(useDrawingStore.getState().byInstrument.EURUSD).toHaveLength(0);
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true });
    expect(useDrawingStore.getState().byInstrument.EURUSD).toHaveLength(1);
  });

  it('draws a trend line by press and drag, and by two clicks', async () => {
    renderWithProviders(<ChartsPage />);
    const chart = await screen.findByTestId('candlestick-chart');
    act(() => useDrawingStore.setState({ toolbarOpen: true, tool: 'trend' }));
    await screen.findByTestId('draw-toolbar');

    pointer(chart, 'pointerDown', 100, 50);
    pointer(chart, 'pointerMove', 200, 80);
    pointer(chart, 'pointerUp', 200, 80, 0);
    let list = useDrawingStore.getState().byInstrument.EURUSD!;
    expect(list).toHaveLength(1);
    const [a, b] = list[0]!.points;
    expect(b!.t - a!.t).toBeGreaterThan(0); // 10 bars to the right
    expect(b!.p).toBeCloseTo(1.192);

    act(() => useDrawingStore.getState().setTool('trend'));
    pointer(chart, 'pointerDown', 300, 100);
    pointer(chart, 'pointerUp', 300, 100, 0);
    expect(useDrawingStore.getState().byInstrument.EURUSD).toHaveLength(1); // waiting for the second click
    pointer(chart, 'pointerMove', 400, 120, 0);
    pointer(chart, 'pointerDown', 400, 120);
    pointer(chart, 'pointerUp', 400, 120, 0);
    list = useDrawingStore.getState().byInstrument.EURUSD!;
    expect(list).toHaveLength(2);
    expect(list[1]!.points[1]!.p).toBeCloseTo(1.188);
  });

  it('adds a text note through the inline editor', async () => {
    const user = userEvent.setup();
    renderWithProviders(<ChartsPage />);
    const chart = await screen.findByTestId('candlestick-chart');
    act(() => useDrawingStore.setState({ toolbarOpen: true, tool: 'text' }));
    pointer(chart, 'pointerDown', 120, 60);
    pointer(chart, 'pointerUp', 120, 60, 0);
    const input = await screen.findByRole('textbox', { name: 'Drawing text' });
    await user.type(input, 'Liquidity sweep{Enter}');
    await waitFor(() => expect(useDrawingStore.getState().byInstrument.EURUSD![0]!.text).toBe('Liquidity sweep'));
  });
});
