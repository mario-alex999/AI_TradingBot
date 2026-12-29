/**
 * Chart drawings: lines, shapes, Fibonacci levels, measurements and notes a person draws on the Charts & Analysis
 * chart, as in TradingView. They are the person's own annotations, kept in this browser (localStorage) per
 * instrument, and are never sent to the backend or used by any trading decision.
 */

/** A point anchored to the chart: a bar time (unix seconds, may fall between or beyond bars) and a price. */
export interface Pt {
  t: number;
  p: number;
}

export type DrawingType =
  | 'trend'
  | 'ray'
  | 'extended'
  | 'hline'
  | 'hray'
  | 'vline'
  | 'channel'
  | 'rect'
  | 'ellipse'
  | 'fib'
  | 'measure'
  | 'position'
  | 'arrow'
  | 'text'
  | 'brush';

export type ToolId = 'cursor' | DrawingType;

export interface DrawingStyle {
  color: string;
  width: number;
  dashed: boolean;
}

export interface Drawing extends DrawingStyle {
  id: string;
  type: DrawingType;
  points: Pt[];
  /** Note text (text tool only). */
  text?: string;
}

/**
 * How many points a drawing is made from. 1: one click. 2: press and drag, or click twice. 3: two points, then a
 * third click (channel width). 'free': press and drag (brush).
 */
export const TOOL_POINTS: Record<DrawingType, 1 | 2 | 3 | 'free'> = {
  trend: 2,
  ray: 2,
  extended: 2,
  hline: 1,
  hray: 1,
  vline: 1,
  channel: 3,
  rect: 2,
  ellipse: 2,
  fib: 2,
  measure: 2,
  position: 2,
  arrow: 2,
  text: 1,
  brush: 'free',
};

export const FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1, 1.618] as const;

/** Swatches offered for drawings. Fixed colours (not theme colours) so a drawing looks the same in both themes. */
export const DRAWING_COLORS = ['#2962FF', '#F23645', '#089981', '#FF9800', '#9C27B0', '#C9A227', '#787B86', '#131722', '#FFFFFF'] as const;

export const DEFAULT_STYLE: DrawingStyle = { color: '#2962FF', width: 2, dashed: false };
