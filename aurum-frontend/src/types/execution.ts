/** Module 09 (trade execution, DEMO only) as the /api/v1/execution endpoints return it. Decimals arrive as strings. */

export type ExecutionMode = 'off' | 'dry_run' | 'demo';

export type ExecState =
  | 'RECEIVED'
  | 'WAITING'
  | 'DRY_RUN_READY'
  | 'SUBMITTING'
  | 'PLACED'
  | 'UNKNOWN'
  | 'MANUAL_REVIEW'
  | 'FILLED'
  | 'PARTIALLY_FILLED'
  | 'ACCEPTED'
  | 'MODIFIED'
  | 'CLOSED'
  | 'CANCELLED'
  | 'REJECTED'
  | 'EXPIRED'
  | 'FAILED';

/** Outcomes a person may record after checking the account by hand (MANUAL_REVIEW only). */
export const RESOLVE_OUTCOMES: ExecState[] = ['FILLED', 'PARTIALLY_FILLED', 'CANCELLED', 'MODIFIED', 'CLOSED', 'FAILED'];

export interface ExecHealth {
  status: 'ok' | 'degraded' | 'not_ready' | string;
  moduleVersion: string;
  mode: ExecutionMode;
  environment: 'DEMO';
  liveTrading: false;
  killSwitches: Protection[];
  problems: string[];
  detail: string;
}

export interface Protection {
  id: number;
  scope: 'global' | 'account' | 'symbol';
  target: string | null;
  active: boolean;
  reason: string;
  setBy: string;
  setAt: string;
  clearedBy: string | null;
  clearedReason: string | null;
  clearedAt: string | null;
}

export interface ProtectionView {
  mode: ExecutionMode;
  environment: 'DEMO';
  liveTrading: false;
  allowedLogins: string[];
  killSwitchActive: boolean;
  active: Protection[];
  recent: Protection[];
  policy: Record<string, string>;
  limits: Record<string, number | null>;
}

export interface ExecStatistics {
  since: string;
  byStatus: Partial<Record<ExecState, number>>;
  executedToday: number;
  failedToday: number;
  fillRate: number | null;
  unknownOutcomes: number;
  averageLatencyMs: number | null;
  openDiscrepancies: number;
}

export interface BrokerPosition {
  positionId: string;
  symbol: string;
  side: 'BUY' | 'SELL' | '';
  volume: string;
  openPrice: string;
  currentPrice: string | null;
  stopLoss: string | null;
  takeProfit: string | null;
  profit: string | null;
  swap: string | null;
  commission: string | null;
  magic: number | null;
  clientId: string | null;
  comment: string | null;
  openedAt: string | null;
  aurum: boolean;
}

export interface BrokerOrder {
  orderId: string;
  symbol: string;
  orderType: string;
  volume: string;
  openPrice: string | null;
  stopLoss: string | null;
  takeProfit: string | null;
  clientId: string | null;
}

export type ExecAccount =
  | { connected: false; detail: string }
  | {
      connected: true;
      broker: string;
      server: string;
      /** Masked login: only the last three digits. */
      account: string;
      allowed: boolean;
      environment: 'DEMO' | 'REAL' | 'CONTEST' | 'UNKNOWN';
      currency: string;
      leverage: number;
      balance: string;
      equity: string;
      freeMargin: string;
      marginLevel: string | null;
      tradeAllowed: boolean | null;
      investorMode: boolean | null;
      marginMode: string;
      adapter: string;
      positions: BrokerPosition[];
      pendingOrders: BrokerOrder[];
    };

export interface ExecOverview {
  health: ExecHealth;
  protection: ProtectionView;
  statistics: ExecStatistics;
  account: ExecAccount;
}

export interface ExecCheck {
  ok: boolean;
  detail: string;
}

export interface ExecRequest {
  executionRequestId: string;
  kind: 'trade' | 'management';
  status: ExecState;
  version: number;
  environment: 'DEMO';
  mode: ExecutionMode;
  clientId: string;
  approvalId: string | null;
  managementRequestId: string | null;
  tradeIdeaId: string | null;
  riskAssessmentId: string | null;
  correlationId: string | null;
  accountLogin: string | null;
  symbol: string | null;
  brokerSymbol: string | null;
  action: string;
  /** BUY_LIMIT | SELL_LIMIT for new trades (BUY | SELL for a market entry at a slightly better price); MODIFY / CLOSE / CLOSE_PARTIAL for position changes. */
  orderType: string | null;
  requestedVolume: string | null;
  volume: string | null;
  executedVolume: string | null;
  requestedPrice: string | null;
  marketPrice: string | null;
  fillPrice: string | null;
  stopLoss: string | null;
  takeProfit: string | null;
  brokerOrderId: string | null;
  positionId: string | null;
  positionOpen: boolean;
  checks: Record<string, ExecCheck> | null;
  message: string | null;
  checksRun: number;
  firstSeenAt: string;
  submittedAt: string | null;
  completedAt: string | null;
  reportedStatus: string | null;
  reportedAt: string | null;
  updatedAt: string | null;
  /** When AURUM cancels a resting limit order that has not filled (the idea expiry, capped by EXECUTION_LIMIT_MAX_HOURS). */
  orderExpiresAt?: string | null;
  cancelReason?: string | null;
  cancelRequestedAt?: string | null;
  cancelRequestedBy?: string | null;
  orderMissingSince?: string | null;
}

export interface ExecTransition {
  id: number;
  fromStatus: ExecState | null;
  toStatus: ExecState;
  actor: string;
  reason: string | null;
  details: Record<string, unknown> | null;
  at: string;
}

export interface ExecAttempt {
  id: number;
  request: Record<string, unknown>;
  response: Record<string, unknown> | null;
  outcome: string;
  error: string | null;
  startedAt: string;
  finishedAt: string | null;
  latencyMs: number | null;
}

export interface ExecRequestDetail extends ExecRequest {
  transitions: ExecTransition[];
  attempt: ExecAttempt | null;
}

export interface Discrepancy {
  id: number;
  kind: string;
  ref: string;
  severity: 'info' | 'warning' | 'critical';
  detail: string;
  data: Record<string, unknown> | null;
  executionRequestId: string | null;
  accountLogin: string | null;
  resolved: boolean;
  resolvedBy: string | null;
  resolution: string | null;
  foundAt: string;
  lastSeenAt: string;
  resolvedAt: string | null;
}

export interface ExecRequestFilters {
  status?: string;
  symbol?: string;
  kind?: string;
  since?: string;
  limit?: number;
  offset?: number;
}
