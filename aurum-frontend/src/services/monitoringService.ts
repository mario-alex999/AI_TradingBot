import { apiDownload, apiGet, apiPost } from './api';
import { resolveSource, type RequestOptions } from './source';
import type { Sourced } from '@/types/api';
import type {
  AiOverview,
  AlertDetail,
  AlertList,
  AnalyticsFilters,
  Attribution,
  ComparisonRow,
  ErrorIndex,
  ExecutionAnalytics,
  Incident,
  IncidentDetail,
  MonitoringOverview,
  Overview,
  Performance,
  Portfolio,
  Reliability,
  Report,
  ReportHead,
  TradeRow,
  WorkflowStats,
} from '@/types/monitoring';

/**
 * Module 10 endpoints (/api/v1/analytics, /api/v1/monitoring, /api/v1/reports). Everything here only READS trading data:
 * Module 10 has no call that places, changes or closes an order, approves a trade or changes a risk setting. The only
 * writes are a person's own alert/incident notes and report generation.
 *
 * No demo data: in demo mode every read is empty (null), so the app never shows an invented result.
 */
const enc = encodeURIComponent;

export function analyticsParams(f: AnalyticsFilters): Record<string, string> {
  const since = new Date(Date.now() - f.days * 86_400_000).toISOString();
  const out: Record<string, string> = { environment: f.environment, since };
  if (f.account) out.account = f.account;
  if (f.instrument) out.instrument = f.instrument;
  if (f.strategy) out.strategy = f.strategy;
  return out;
}

const read = <T>(o: RequestOptions, url: string, params?: Record<string, unknown>): Promise<Sourced<T | null>> =>
  resolveSource(o, () => null, (signal) => apiGet<T>(url, { signal, params }));

export const getOverview = (o: RequestOptions, f: AnalyticsFilters) => read<Overview>(o, '/analytics/overview', analyticsParams(f));
export const getPerformance = (o: RequestOptions, f: AnalyticsFilters) => read<Performance>(o, '/analytics/performance', analyticsParams(f));
export const getAttribution = (o: RequestOptions, f: AnalyticsFilters, by: string) =>
  read<Attribution>(o, '/analytics/attribution', { ...analyticsParams(f), by });
export const getTrades = (o: RequestOptions, f: AnalyticsFilters) =>
  read<{ total: number; items: TradeRow[]; notes: string[] }>(o, '/analytics/trades', { ...analyticsParams(f), limit: 200 });
export const getComparison = (o: RequestOptions, f: AnalyticsFilters) =>
  read<{ items: ComparisonRow[]; caution: string; demoMinusBacktestExpectancyR: number | null }>(o, '/analytics/comparison', analyticsParams(f));
export const getAi = (o: RequestOptions, f: AnalyticsFilters) => read<AiOverview>(o, '/analytics/ai/overview', analyticsParams(f));
export const getExecutionAnalytics = (o: RequestOptions, days: number) =>
  read<ExecutionAnalytics>(o, '/analytics/execution/overview', { since: new Date(Date.now() - days * 86_400_000).toISOString() });
export const getPortfolio = (o: RequestOptions) => read<Portfolio>(o, '/analytics/portfolio');

export const getMonitoringOverview = (o: RequestOptions) => read<MonitoringOverview>(o, '/monitoring/overview');
export const getWorkflows = (o: RequestOptions) => read<{ items: WorkflowStats[] }>(o, '/monitoring/workflows');
export const getErrors = (o: RequestOptions, module?: string) => read<ErrorIndex>(o, '/monitoring/errors', module ? { module } : undefined);
export const getReliability = (o: RequestOptions, days: number) => read<Reliability>(o, '/monitoring/reliability', { days });
/** FastAPI reads a repeated query key (status=OPEN&status=ACKNOWLEDGED), not axios' default status[]=…, so it is built here. */
export const getAlerts = (o: RequestOptions, status?: string[]) =>
  read<AlertList>(o, `/monitoring/alerts${status?.length ? `?${status.map((s) => `status=${enc(s)}`).join('&')}` : ''}`);
export const getAlert = (o: RequestOptions, id: number) => read<AlertDetail>(o, `/monitoring/alerts/${id}`);
export const getIncidents = (o: RequestOptions) => read<{ items: Incident[]; active: number }>(o, '/monitoring/incidents');
export const getIncident = (o: RequestOptions, id: string) => read<IncidentDetail>(o, `/monitoring/incidents/${enc(id)}`);
export const getReports = (o: RequestOptions) => read<{ items: ReportHead[] }>(o, '/reports');
export const getReport = (o: RequestOptions, id: string) => read<Report>(o, `/reports/${enc(id)}`);

// ---- a person's actions (they never trade) ------------------------------------------------------------------------------
export const acknowledgeAlert = (id: number, note?: string) => apiPost<AlertDetail>(`/monitoring/alerts/${id}/acknowledge`, { note });
export const resolveAlert = (id: number, note: string) => apiPost<AlertDetail>(`/monitoring/alerts/${id}/resolve`, { note });
export const suppressAlert = (id: number, minutes: number, note?: string) =>
  apiPost<AlertDetail>(`/monitoring/alerts/${id}/suppress`, { minutes, note });
export const assignAlert = (id: number, to: string) => apiPost<AlertDetail>(`/monitoring/alerts/${id}/assign`, { to });
export interface IncidentInput {
  title?: string;
  category?: string;
  severity?: string;
  summary?: string;
  status?: string;
  note?: string;
  owner?: string;
  rootCause?: string;
  resolutionNotes?: string;
}
export const createIncident = (b: IncidentInput) => apiPost<IncidentDetail>('/monitoring/incidents', b);
export const updateIncident = (id: string, b: IncidentInput) => apiPost<IncidentDetail>(`/monitoring/incidents/${enc(id)}`, b);
export const generateReport = (b: { kind: string; environment?: string; since?: string; until?: string }) =>
  apiPost<Report>('/reports/generate', b);
export const runMonitoringPass = () => apiPost<Record<string, unknown>>('/monitoring/run');

export async function downloadReportCsv(id: string): Promise<void> {
  const blob = await apiDownload(`/reports/${enc(id)}/download`, { params: { format: 'csv' } });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `aurum-report-${id.slice(0, 8)}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}
