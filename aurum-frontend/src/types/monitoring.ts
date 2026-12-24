/**
 * Module 10 (Intelligence & Observability Centre) response shapes, as /api/v1/analytics, /api/v1/monitoring and
 * /api/v1/reports return them (camelCase). Every figure comes from stored records; a figure that cannot be computed
 * honestly is null and shown as N/A.
 */
export type Environment = 'DEMO' | 'LIVE' | 'SIMULATION' | 'BACKTEST';
export type DataStatus = 'VALID' | 'INCOMPLETE' | 'ESTIMATED' | 'REQUIRES_RECONCILIATION' | 'INVALID';
export type HealthStatus = 'HEALTHY' | 'DEGRADED' | 'UNAVAILABLE' | 'UNKNOWN' | 'MAINTENANCE';
export type Severity = 'INFO' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
export type AlertStatus = 'OPEN' | 'ACKNOWLEDGED' | 'SUPPRESSED' | 'RESOLVED';
export type IncidentStatus = 'OPEN' | 'ACKNOWLEDGED' | 'INVESTIGATING' | 'MITIGATING' | 'RESOLVED' | 'CLOSED';

export interface AnalyticsFilters {
  environment: Environment;
  days: number;
  account?: string;
  instrument?: string;
  strategy?: string;
}

export interface Sample {
  size: number;
  minimum: number;
  sufficient: boolean;
  note: string | null;
}

export interface Period {
  period: string;
  trades: number;
  winRate: number | null;
  netProfit: number | null;
  netR: number | null;
}

export interface TradeStatistics {
  completedTrades: number;
  winningTrades: number;
  losingTrades: number;
  breakevenTrades: number;
  winRate: number | null;
  lossRate: number | null;
  grossProfit?: number | null;
  grossLoss?: number | null;
  netProfit?: number | null;
  averageWin?: number | null;
  averageLoss?: number | null;
  largestWin?: number | null;
  largestLoss?: number | null;
  profitFactor: number | null;
  profitFactorNote: string | null;
  expectancy?: number | null;
  rCoverage: number | null;
  tradesWithR: number;
  netR: number | null;
  expectancyR: number | null;
  averageR: number | null;
  realisedRr: number | null;
  averagePlannedRr: number | null;
  averageDurationHours: number | null;
  medianDurationHours: number | null;
  longestWinStreak: number;
  longestLossStreak: number;
  currentWinStreak: number;
  currentLossStreak: number;
  dataStatus: DataStatus;
  sample: Sample;
}

export interface Drawdown {
  points: number;
  maxDrawdownPct: number | null;
  maxDrawdownAbs: number | null;
  currentDrawdownPct: number | null;
  currentDrawdownHours: number | null;
  longestDrawdownHours: number | null;
  averageRecoveryHours: number | null;
  episodes: number;
}

export interface EquityBlock {
  account: string | null;
  source: string;
  points: number;
  startEquity: number | null;
  endEquity: number | null;
  endBalance: number | null;
  depositsWithdrawals: number;
  netChangeExcludingCashFlows: number | null;
  returnOnStartingEquityPct: number | null;
  gapNote: string | null;
  drawdown: Drawdown | null;
  recoveryFactor: number | null;
  returns: {
    observations: number;
    volatilityPct: number | null;
    sharpe: number | null;
    sortino: number | null;
    calmar: number | null;
    reason: string | null;
  } | null;
  curve: { time: string; balance: number; equity: number }[];
  drawdownSeries: { time: string; drawdownPct: number }[];
}

export interface QualityIssue {
  code: string;
  trades: number;
  explanation?: string;
}

export interface Performance {
  environment: Environment;
  account: string | null;
  basis: string;
  calculationVersion: string;
  reportingTimezone: string;
  statistics: TradeStatistics;
  notes: string[];
  cumulativeR: { time: string; cumulativeR: number; tradeId: string }[];
  rDistribution: { fromR: number; toR: number; trades: number }[];
  realisedCurve: { time: string; value: number; tradeId: string }[];
  monthly: Period[];
  weekly: Period[];
  daily: Period[];
  dataQuality: { status: DataStatus; findings: { code: string; ref: string; detail: string }[]; issues: QualityIssue[] };
  winLoss: { outcome: string; trades: number }[];
  durations: { bucket: string; trades: number }[];
  equity: EquityBlock | null;
}

export interface GroupRow {
  name: string;
  trades: number;
  winRate: number | null;
  netProfit: number | null;
  netR: number | null;
  profitFactor: number | null;
  expectancyR: number | null;
  averageR: number | null;
  averageDurationHours: number | null;
  maxDrawdownR: number | null;
  averageSlippagePoints: number | null;
  dataStatus: DataStatus;
  sampleSufficient: boolean;
}

export interface Attribution {
  by: string;
  items: GroupRow[];
  notes: string[];
  caution: string;
}

export interface TradeRow {
  tradeId: string;
  symbol: string;
  direction: string;
  openTime: string | null;
  closeTime: string | null;
  pnl: number | null;
  r: number | null;
  initialRisk: number | null;
  environment: Environment;
  account: string | null;
  currency: string | null;
  origin: string;
  strategy: string | null;
  timeframe: string | null;
  session: string | null;
  slippagePoints: number | null;
  issues: string[];
  outcome: string;
  durationHours: number | null;
}

export interface ComparisonRow {
  environment: Environment;
  trades: number;
  winRate: number | null;
  netR: number | null;
  expectancyR: number | null;
  averageR: number | null;
  sampleSufficient: boolean;
  notes: string[];
}

export interface FunnelRow {
  ideaId: string;
  createdAt: string | null;
  symbol: string | null;
  timeframe: string | null;
  strategy: string | null;
  approvalStatus: string | null;
  riskDecision: string | null;
  executionStatus: string | null;
  positionId: string | null;
  stage: string;
}

export interface AiOverview {
  funnel: {
    ideas: number;
    stages: { stage: string; ideas: number }[];
    approved: number;
    sentToBroker: number;
    executed: number;
    completed: number;
    open: number;
    conversion: Record<string, number | null>;
  };
  denominators: Record<string, string>;
  notes: string[];
  quality: {
    available: boolean;
    decisionSuccessRate: number | null;
    aiReviews: number;
    verdicts: Record<string, number>;
    models: string[];
    medianLatencyMs: number | null;
    p95LatencyMs: number | null;
    costUsd: number | null;
  };
  byGradeBroker: GroupRow[];
  byGradeSimulated: GroupRow[];
  byModelBroker: GroupRow[];
  confidenceBucketsSimulated: GroupRow[];
  calibration: { available: boolean; reason: string };
  recent: FunnelRow[];
}

export interface ExecutionAnalytics {
  available: boolean;
  detail?: string;
  requests: number;
  byStatus: { status: string; count: number }[];
  sentToBroker: number;
  filled: number;
  partiallyFilled: number;
  cancelled: number;
  expired: number;
  brokerRejected: number;
  rejectedBeforeSending: number;
  unknownOutcomes: number;
  resting: number;
  executionSuccessRate: number | null;
  brokerRejectionRate: number | null;
  latencyMs: { samples: number; average: number | null; median: number | null; p95: number | null; note: string | null };
  timeToFillMinutes: { samples: number; median: number | null; max: number | null };
  slippage: { samples: number; averagePoints: number | null; maxAdversePoints: number | null; reference: string };
  failures: { symbol: { status: string; count: number }[]; orderType: { status: string; count: number }[]; code: { status: string; count: number }[] };
  reconciliation: { openDiscrepancies: number; critical: number; byKind: { status: string; count: number }[] };
}

export interface AccountRow {
  account: string;
  currency: string | null;
  environment: Environment;
  lastSnapshotAt: string | null;
  balance: number | null;
  equity: number | null;
  margin: number | null;
  marginLevel: number | null;
  leverage: number | null;
  unrealisedPnl: number | null;
}

export interface OpenPosition {
  account: string;
  positionId: string;
  symbol: string;
  side: string;
  volume: number | null;
  openTime: string | null;
  openPrice: number | null;
  stopLoss: number | null;
  takeProfit: number | null;
  pnlSoFar: number | null;
  origin: 'aurum' | 'external';
}

export interface Portfolio {
  accounts: AccountRow[];
  openPositions: OpenPosition[];
  pendingOrders: { account: string; symbol: string; type: string; volume: number | null; price: number | null; placedAt: string | null }[];
  exposure: { account: string; symbol: string; positions: number; longVolume: number; shortVolume: number; netVolume: number }[];
  aggregateOpenRisk: { total: number; bySymbol: Record<string, number>; positions: number };
  note: string;
}

export interface Overview {
  environment: Environment;
  account: string | null;
  cards: {
    netProfit: number | null;
    netR: number | null;
    winRate: number | null;
    profitFactor: number | null;
    expectancy: number | null;
    expectancyR: number | null;
    completedTrades: number;
    maxDrawdownPct: number | null;
    currentDrawdownPct: number | null;
  };
  sample: Sample;
  dataQuality: DataStatus;
  notes: string[];
  equityCurve: { time: string; balance: number; equity: number }[];
  drawdownSeries: { time: string; drawdownPct: number }[];
  cumulativeR: { time: string; cumulativeR: number }[];
  monthly: Period[];
}

// ---- operations ------------------------------------------------------------------------------------------------------
export interface ComponentHealth {
  component: string;
  name: string;
  status: HealthStatus;
  detail: string;
  lastSuccessAt: string | null;
  latencyMs?: number | null;
  dependencies: string[];
  upstreamUnavailable: string[];
  module08Check?: { status: string; detail: string | null; lastCheckedAt: string | null };
}

export interface ModulesHealth {
  checkedAt: string;
  overall: HealthStatus;
  counts: Record<HealthStatus, number>;
  items: ComponentHealth[];
  marketOpen: boolean;
  watchdog: { at: string; overall: string | null } | null;
}

export interface Alert {
  id: number;
  alertKey: string;
  ruleId: string;
  category: 'trading' | 'operations';
  severity: Severity;
  status: AlertStatus;
  title: string;
  detail: string;
  module: string | null;
  subject: string;
  occurrences: number;
  firstSeenAt: string;
  lastSeenAt: string;
  acknowledgedBy: string | null;
  acknowledgedAt: string | null;
  assignedTo: string | null;
  escalatedAt: string | null;
  resolvedBy: string | null;
  resolvedAt: string | null;
  resolution: string | null;
  suppressedUntil: string | null;
  incidentId: string | null;
  notifiedAt: string | null;
}

export interface AlertDetail extends Alert {
  events: { action: string; actor: string; note: string | null; at: string }[];
}

export interface AlertList {
  total: number;
  counts: Record<AlertStatus, number>;
  activeBySeverity: Record<Severity, number>;
  items: Alert[];
}

export interface Incident {
  incidentId: string;
  title: string;
  category: string;
  severity: Severity;
  status: IncidentStatus;
  modules: string[];
  owner: string | null;
  detectedBy: string;
  rootCause: string | null;
  resolutionNotes: string | null;
  summary: string | null;
  openedAt: string;
  resolvedAt: string | null;
  closedAt: string | null;
  durationMinutes: number | null;
}

export interface IncidentDetail extends Incident {
  timeline: { kind: string; fromStatus: string | null; toStatus: string | null; actor: string; note: string | null; at: string }[];
  alerts: Alert[];
  report: string;
}

export interface MonitoringOverview {
  health: ModulesHealth;
  alerts: AlertList;
  incidents: { items: Incident[]; active: number };
  cards: {
    overall: HealthStatus;
    healthy: number;
    degraded: number;
    unavailable: number;
    unknown: number;
    maintenance: number;
    activeAlerts: number;
    activeIncidents: number;
    mt5: HealthStatus;
    execution: HealthStatus;
    n8n: HealthStatus;
    workflowsFailing: number;
  };
  timeline: { component: string; status: HealthStatus; at: string; detail: string }[];
}

export interface WorkflowStats {
  workflowId: string;
  name: string;
  state: string;
  health: string | null;
  core: boolean;
  executions: number;
  succeeded: number;
  failed: number;
  running: number;
  failureRate: number | null;
  retries: number;
  averageDurationSeconds: number | null;
  lastSuccessAt: string | null;
  lastExecutionAt: string | null;
  errors: { error: string; count: number }[];
}

export interface ErrorRow {
  module: string;
  code: string | null;
  message: string | null;
  severity: string;
  at: string | null;
  correlationId: string | null;
  ref: string | null;
}

export interface ErrorIndex {
  total: number;
  items: ErrorRow[];
  groups: { module: string; code: string | null; message: string | null; severity: string; count: number; firstAt: string | null; lastAt: string | null }[];
  trend: { day: string; errors: number }[];
}

export interface Reliability {
  days: number;
  items: {
    component: string;
    name: string;
    observedHours: number;
    availabilityPct: number | null;
    targetPct: number;
    meetsTarget: boolean | null;
    outages: number;
    longestOutageHours: number;
    errorBudgetUsedPct: number | null;
  }[];
  note: string;
}

export interface ReportHead {
  reportId: string;
  kind: string;
  title: string;
  periodStart: string;
  periodEnd: string;
  environment: Environment;
  account: string | null;
  timezone: string;
  dataStatus: DataStatus;
  calculationVersion: string;
  generatedBy: string;
  generatedAt: string;
  scheduled: boolean;
}

export interface Report extends ReportHead {
  content: Record<string, unknown>;
}

export const REPORT_KINDS = [
  'daily', 'weekly', 'monthly', 'quarterly', 'annual', 'custom', 'strategy', 'instrument', 'session', 'model', 'execution',
  'account', 'risk', 'system_health', 'workflow_reliability', 'incident',
] as const;

export const ATTRIBUTION_DIMENSIONS = [
  { id: 'strategy', label: 'Strategy' },
  { id: 'instrument', label: 'Instrument' },
  { id: 'session', label: 'Session' },
  { id: 'timeframe', label: 'Timeframe' },
  { id: 'direction', label: 'Direction' },
  { id: 'grade', label: 'Grade' },
  { id: 'setup', label: 'Setup' },
  { id: 'market_condition', label: 'Market condition' },
  { id: 'model', label: 'AI model' },
  { id: 'weekday', label: 'Weekday' },
  { id: 'entry_hour', label: 'Entry hour' },
  { id: 'origin', label: 'Origin' },
] as const;
