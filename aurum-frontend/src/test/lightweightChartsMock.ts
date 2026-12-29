import { vi } from 'vitest';

function series() {
  return {
    setData: vi.fn(),
    applyOptions: vi.fn(),
    createPriceLine: vi.fn(() => ({})),
    removePriceLine: vi.fn(),
    setMarkers: vi.fn(),
    attachPrimitive: vi.fn(),
    detachPrimitive: vi.fn(),
    priceToCoordinate: vi.fn(() => 0),
    // Linear price scale for drawing tests: y = 0 is 1.2, each pixel is 0.0001 lower.
    coordinateToPrice: vi.fn((y: number) => 1.2 - y * 0.0001),
    priceScale: () => ({ applyOptions: vi.fn() }),
  };
}

export const createdCharts: { candleData: unknown[]; markers: unknown[]; priceLines: unknown[] }[] = [];

export function createChart() {
  const record = { candleData: [] as unknown[], markers: [] as unknown[], priceLines: [] as unknown[] };
  createdCharts.push(record);
  const timeScale = {
    fitContent: vi.fn(),
    setVisibleLogicalRange: vi.fn(),
    subscribeVisibleLogicalRangeChange: vi.fn(),
    unsubscribeVisibleLogicalRangeChange: vi.fn(),
    // 10 px per bar from x = 0; an 800 x 30 px time axis.
    logicalToCoordinate: vi.fn((l: number) => l * 10),
    width: vi.fn(() => 800),
    height: vi.fn(() => 30),
  };
  const chart = {
    addCandlestickSeries: () => {
      const s = series();
      // Primitives (drawings, boxes) get the chart and series, as the real library does.
      s.attachPrimitive = vi.fn((p: { attached?: (a: unknown) => void }) => p.attached?.({ chart, series: s, requestUpdate: () => undefined }));
      s.setData = vi.fn((d: unknown[]) => {
        record.candleData = d;
      });
      s.setMarkers = vi.fn((m: unknown[]) => {
        record.markers = m;
      });
      s.createPriceLine = vi.fn((l: unknown) => {
        record.priceLines.push(l);
        return {};
      });
      return s;
    },
    addHistogramSeries: series,
    addLineSeries: series,
    removeSeries: vi.fn(),
    applyOptions: vi.fn(),
    subscribeCrosshairMove: vi.fn(),
    timeScale: () => timeScale,
    priceScale: () => ({ applyOptions: vi.fn() }),
    takeScreenshot: vi.fn(() => document.createElement('canvas')),
    remove: vi.fn(),
  };
  return chart;
}

export const ColorType = { Solid: 'solid' };
export const CrosshairMode = { Normal: 0 };
export const LineStyle = { Solid: 0, Dotted: 1, Dashed: 2 };
