import { formatNumber } from '@/utils/format';
import type { Environment } from '@/types/monitoring';

/** A figure the backend could not compute honestly is null: shown as N/A, never as 0. */
export const na = (v: number | null | undefined, digits = 2, suffix = '') => (v == null ? 'N/A' : `${formatNumber(v, digits)}${suffix}`);
export const pct = (v: number | null | undefined, digits = 1) => na(v, digits, '%');
export const rr = (v: number | null | undefined) => (v == null ? 'N/A' : `${v > 0 ? '+' : ''}${formatNumber(v, 2)} R`);
export const signed = (v: number | null | undefined, digits = 2) => (v == null ? 'N/A' : `${v > 0 ? '+' : ''}${formatNumber(v, digits)}`);
export const toneOf = (v: number | null | undefined): 'up' | 'down' | 'flat' | 'muted' => (v == null ? 'muted' : v > 0 ? 'up' : v < 0 ? 'down' : 'flat');
export const label = (s: string) => s.replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase());

export const ENVIRONMENTS: { value: Environment; label: string }[] = [
  { value: 'DEMO', label: 'Demo account' },
  { value: 'LIVE', label: 'Live account' },
  { value: 'SIMULATION', label: 'Simulated outcomes' },
  { value: 'BACKTEST', label: 'Backtest' },
];
