/** Converts drawing points (bar time, price) to pane pixels and back, using fractional bar indexes. */
import type { IChartApiBase, ISeriesApi, Logical, SeriesType, Time } from 'lightweight-charts';
import { logicalToTime, timeToLogical, type TimeIndex, type XY } from './geometry';
import type { Pt } from './types';

export interface Mapper {
  toPx: (pt: Pt) => XY | null;
  fromPx: (x: number, y: number) => Pt | null;
  /** Fractional bar index at a pixel x. */
  logicalAt: (x: number) => number | null;
}

export function makeMapper(chart: IChartApiBase<Time>, series: ISeriesApi<SeriesType, Time>, ix: TimeIndex): Mapper {
  // Lightweight Charts rounds coordinateToLogical to whole bars; derive the bar spacing to keep fractions.
  const frame = () => {
    const ts = chart.timeScale();
    const x0 = ts.logicalToCoordinate(0 as Logical);
    const x1 = ts.logicalToCoordinate(1 as Logical);
    if (x0 == null || x1 == null || x1 === x0) return null;
    return { x0, spacing: x1 - x0 };
  };
  const logicalAt = (x: number) => {
    const f = frame();
    return f ? (x - f.x0) / f.spacing : null;
  };
  return {
    logicalAt,
    toPx: (pt) => {
      const f = frame();
      const y = series.priceToCoordinate(pt.p);
      if (!f || y == null) return null;
      return { x: f.x0 + f.spacing * timeToLogical(ix, pt.t), y };
    },
    fromPx: (x, y) => {
      const l = logicalAt(x);
      const p = series.coordinateToPrice(y);
      if (l == null || p == null) return null;
      return { t: logicalToTime(ix, l), p };
    },
  };
}
