import { apiGet } from './api';
import { resolveSource, type RequestOptions } from './source';
import type { AccountList, AccountSummary, DailyHistory, PerformanceReport, Position } from '@/types/trading';
import type { Sourced } from '@/types/api';

/**
 * Read-only trading data. There are intentionally no order-placement or
 * position-modification calls anywhere in the frontend.
 *
 * Account balances, positions and performance are never mocked: mock mode
 * returns "no data" so nothing fabricated can be mistaken for a real figure.
 */
export function getAccountSummary(opts: RequestOptions): Promise<Sourced<AccountSummary | null>> {
  return resolveSource(opts, () => null, (signal) => apiGet<AccountSummary>('/account/summary', { signal }));
}

/** `login`: one MT5 account number, `'all'` for every account the person may see, or undefined for their default account. */
const loginParams = (login?: string) => (login ? { login } : undefined);

export function getOpenTrades(opts: RequestOptions, login?: string): Promise<Sourced<Position[]>> {
  return resolveSource(opts, () => [], (signal) => apiGet<Position[]>('/trades/open', { signal, params: loginParams(login) }));
}

export function getTradeHistory(opts: RequestOptions, login?: string): Promise<Sourced<Position[]>> {
  return resolveSource(opts, () => [], (signal) => apiGet<Position[]>('/trades/history', { signal, params: loginParams(login) }));
}

/** The mirrored MT5 accounts this person may see, and the one used by default. */
export function getAccounts(opts: RequestOptions): Promise<Sourced<AccountList>> {
  return resolveSource(
    opts,
    () => ({ items: [], current: null, linked: null }),
    (signal) => apiGet<AccountList>('/account/accounts', { signal }),
  );
}

/** The end-of-day merge: per trading day, each account's totals and the combined totals per currency. */
export function getDailyHistory(opts: RequestOptions): Promise<Sourced<DailyHistory>> {
  return resolveSource(
    opts,
    () => ({ timezone: 'Etc/UTC', days: [] }),
    (signal) => apiGet<DailyHistory>('/trades/history/daily', { signal }),
  );
}

export type PerformanceFilters = Partial<Record<'from' | 'to' | 'strategy' | 'instrument' | 'timeframe' | 'session', string>>;

export function getPerformance(
  opts: RequestOptions,
  kind: 'live' | 'backtest',
  filters: PerformanceFilters = {},
): Promise<Sourced<PerformanceReport | null>> {
  const params = Object.fromEntries(Object.entries(filters).filter(([, v]) => v));
  return resolveSource(
    opts,
    () => null,
    (signal) => apiGet<PerformanceReport>(kind === 'live' ? '/performance/summary' : '/backtests/latest', { signal, params }),
  );
}
