import { apiGet, apiPost } from './api';
import { resolveSource, type RequestOptions } from './source';
import type { Sourced } from '@/types/api';
import type {
  Discrepancy,
  ExecOverview,
  ExecRequest,
  ExecRequestDetail,
  ExecRequestFilters,
  ProtectionView,
} from '@/types/execution';

/**
 * Module 09 endpoints (/api/v1/execution). Every call needs a signed-in session; actions also need the CSRF token, which
 * the API client adds. There is deliberately no call that places an order: orders come only from approved Module 07
 * hand-offs, after Module 09 re-checks them with Module 06. People can watch, stop and settle from here.
 *
 * No demo data: in demo mode every read is empty, so the app never shows an invented fill or balance.
 */
const enc = encodeURIComponent;

export const getExecOverview = (o: RequestOptions): Promise<Sourced<ExecOverview | null>> =>
  resolveSource(o, () => null, (signal) => apiGet<ExecOverview>('/execution/overview', { signal }));

export function listExecRequests(o: RequestOptions, f: ExecRequestFilters): Promise<Sourced<{ total: number; items: ExecRequest[] } | null>> {
  const params = Object.fromEntries(Object.entries(f).filter(([, v]) => v !== '' && v !== undefined));
  return resolveSource(o, () => null, (signal) => apiGet<{ total: number; items: ExecRequest[] }>('/execution/requests', { signal, params }));
}

export const getExecRequest = (o: RequestOptions, id: string): Promise<Sourced<ExecRequestDetail | null>> =>
  resolveSource(o, () => null, (signal) => apiGet<ExecRequestDetail>(`/execution/requests/${enc(id)}`, { signal }));

export const listDiscrepancies = (o: RequestOptions, includeResolved: boolean): Promise<Sourced<{ items: Discrepancy[] } | null>> =>
  resolveSource(o, () => null, (signal) =>
    apiGet<{ items: Discrepancy[] }>('/execution/discrepancies', { signal, params: { includeResolved } }),
  );

export interface KillSwitchInput {
  scope: 'global' | 'account' | 'symbol';
  target?: string;
  reason: string;
}

/** Holds new orders and modifications. It never closes or changes an open position. */
export const setKillSwitch = (b: KillSwitchInput) => apiPost<ProtectionView>('/execution/protection/kill-switch', b);
export const resetKillSwitch = (id: number, reason: string) =>
  apiPost<ProtectionView>(`/execution/protection/kill-switch/${id}/reset`, { reason });

export interface ResolveInput {
  outcome: string;
  note: string;
  positionId?: string;
  executedVolume?: string;
  fillPrice?: string;
}

/** Settles a request whose outcome was unknown, after a person checked the account. Admin only; sends nothing. */
export const resolveExecRequest = (id: string, b: ResolveInput) => apiPost<ExecRequestDetail>(`/execution/requests/${enc(id)}/resolve`, b);
/** Cancels a resting limit order (or a request not yet sent). It only ever reduces exposure; it never places anything. */
export const cancelExecRequest = (id: string, reason: string) => apiPost<ExecRequestDetail>(`/execution/requests/${enc(id)}/cancel`, { reason });
export const resolveDiscrepancy = (id: number, note: string) => apiPost<Discrepancy>(`/execution/discrepancies/${id}/resolve`, { note });

/** One pass now, exactly as the worker runs it: the same checks, never a forced send. */
export const runExecutionPass = () => apiPost<Record<string, unknown>>('/execution/run');
