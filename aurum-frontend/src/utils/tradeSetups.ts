import type { ApprovalRequest } from '@/types/approvals';
import type { ExecRequest, ExecState } from '@/types/execution';

/**
 * A trade's limit order setup as it is drawn on the chart: the approved entry (the limit price), the stop-loss and the
 * take-profit, with where the trade stands. Taken only from what Module 07 (approvals) and Module 09 (execution)
 * recorded; nothing is computed in the browser.
 */
export interface TradeSetup {
  id: string;
  symbol: string;
  direction: 'BUY' | 'SELL';
  entry: number;
  stopLoss: number;
  takeProfit: number | null;
  /** awaiting = waiting for a person's approval; pending = approved, not at the broker yet; resting = limit order at the
   * broker; filled = position open. */
  stage: 'awaiting' | 'pending' | 'resting' | 'filled';
  label: string;
  expiresAt: string | null;
}

const AWAITING = new Set(['PENDING', 'UNDER_REVIEW']);
const APPROVED = new Set(['APPROVED', 'EXECUTION_PENDING']);
const EXEC_STAGE: Partial<Record<ExecState, { stage: TradeSetup['stage']; label: string }>> = {
  RECEIVED: { stage: 'pending', label: 'approved, being checked' },
  WAITING: { stage: 'pending', label: 'approved, not placed yet' },
  DRY_RUN_READY: { stage: 'pending', label: 'dry run: would be placed' },
  SUBMITTING: { stage: 'pending', label: 'being placed' },
  UNKNOWN: { stage: 'pending', label: 'checking with the broker' },
  MANUAL_REVIEW: { stage: 'pending', label: 'needs review' },
  PLACED: { stage: 'resting', label: 'waiting at the broker' },
  FILLED: { stage: 'filled', label: 'filled, position open' },
  PARTIALLY_FILLED: { stage: 'filled', label: 'partly filled, position open' },
};

const n = (v: string | number | null | undefined) => (v == null || v === '' ? null : Number(v));

export function buildTradeSetups(symbol: string, approvals: ApprovalRequest[], executions: ExecRequest[]): TradeSetup[] {
  const sym = symbol.toUpperCase();
  const out: TradeSetup[] = [];
  const seen = new Set<string>();
  for (const r of executions) {
    if (r.kind !== 'trade' || (r.symbol ?? '').toUpperCase() !== sym) continue;
    const st = EXEC_STAGE[r.status];
    if (!st || (st.stage === 'filled' && !r.positionOpen)) continue;
    const entry = n(r.requestedPrice);
    const stop = n(r.stopLoss);
    if (entry == null || stop == null || (r.action !== 'BUY' && r.action !== 'SELL')) continue;
    if (r.approvalId) seen.add(r.approvalId);
    out.push({
      id: r.executionRequestId,
      symbol: sym,
      direction: r.action,
      entry: st.stage === 'filled' ? (n(r.fillPrice) ?? entry) : entry,
      stopLoss: stop,
      takeProfit: n(r.takeProfit),
      stage: st.stage,
      label: st.label,
      expiresAt: st.stage === 'filled' ? null : (r.orderExpiresAt ?? null),
    });
  }
  for (const a of approvals) {
    if (a.symbol.toUpperCase() !== sym || seen.has(a.approvalId)) continue;
    const awaiting = AWAITING.has(a.status);
    if (!awaiting && !APPROVED.has(a.status)) continue;
    out.push({
      id: a.approvalId,
      symbol: sym,
      direction: a.direction,
      entry: a.entry,
      stopLoss: a.stopLoss,
      takeProfit: a.takeProfit ?? null,
      stage: awaiting ? 'awaiting' : 'pending',
      label: awaiting ? 'awaiting your approval' : 'approved, not placed yet',
      expiresAt: a.expiresAt,
    });
  }
  return out;
}

/** The text on the chart's entry line, e.g. "SELL LIMIT · waiting at the broker". */
export const setupTitle = (s: TradeSetup) => (s.stage === 'filled' ? `${s.direction} filled` : `${s.direction} LIMIT · ${s.label}`);
