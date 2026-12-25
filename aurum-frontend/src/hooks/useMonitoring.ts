import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuthStore } from '@/stores/authStore';
import { useSettingsStore } from '@/stores/settingsStore';
import * as S from '@/services/monitoringService';
import type { AnalyticsFilters } from '@/types/monitoring';

/** Reads need a server session; in the demo workspace (or demo data mode) every query is empty rather than invented. */
function useMock() {
  const mockMode = useSettingsStore((s) => s.mockMode);
  const server = useAuthStore((s) => s.user?.mode === 'server');
  return mockMode || !server;
}

const K = 'monitoring';
const SLOW = 60_000; // analytics change when a trade closes; once a minute is plenty
const FAST = 30_000; // health and alerts

export function useM10<T>(key: unknown[], fn: (o: { mock: boolean; signal?: AbortSignal }) => Promise<T>, poll = SLOW, enabled = true) {
  const mock = useMock();
  return useQuery({ queryKey: [K, ...key, mock], queryFn: ({ signal }) => fn({ mock, signal }), refetchInterval: poll, enabled });
}

export const useOverview = (f: AnalyticsFilters) => useM10(['overview', f], (o) => S.getOverview(o, f));
export const usePerformance = (f: AnalyticsFilters) => useM10(['performance', f], (o) => S.getPerformance(o, f));
export const useAttribution = (f: AnalyticsFilters, by: string) => useM10(['attribution', f, by], (o) => S.getAttribution(o, f, by));
export const useTrades = (f: AnalyticsFilters) => useM10(['trades', f], (o) => S.getTrades(o, f));
export const useComparison = (f: AnalyticsFilters) => useM10(['comparison', f], (o) => S.getComparison(o, f));
export const useAi = (f: AnalyticsFilters) => useM10(['ai', f], (o) => S.getAi(o, f));
export const useExecutionAnalytics = (days: number) => useM10(['execution', days], (o) => S.getExecutionAnalytics(o, days));
export const usePortfolio = () => useM10(['portfolio'], (o) => S.getPortfolio(o), FAST);
export const useMonitoringOverview = () => useM10(['mon-overview'], (o) => S.getMonitoringOverview(o), FAST);
export const useWorkflows = () => useM10(['workflows'], (o) => S.getWorkflows(o));
export const useErrors = (module?: string) => useM10(['errors', module], (o) => S.getErrors(o, module));
export const useReliability = (days: number) => useM10(['reliability', days], (o) => S.getReliability(o, days));
export const useAlerts = (status?: string[]) => useM10(['alerts', status], (o) => S.getAlerts(o, status), FAST);
export const useAlert = (id: number | null) => useM10(['alert', id], (o) => S.getAlert(o, id ?? 0), FAST, id != null);
export const useIncidents = () => useM10(['incidents'], (o) => S.getIncidents(o), FAST);
export const useIncident = (id: string | null) => useM10(['incident', id], (o) => S.getIncident(o, id ?? ''), FAST, !!id);
export const useReports = () => useM10(['reports'], (o) => S.getReports(o));
export const useReport = (id: string | null) => useM10(['report', id], (o) => S.getReport(o, id ?? ''), SLOW, !!id);

/** Every action refreshes the Module 10 views: the server is the truth. */
function useAction<A, R>(fn: (a: A) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSettled: () => void qc.invalidateQueries({ queryKey: [K] }) });
}

export const useAcknowledgeAlert = () => useAction((a: { id: number; note?: string }) => S.acknowledgeAlert(a.id, a.note));
export const useResolveAlert = () => useAction((a: { id: number; note: string }) => S.resolveAlert(a.id, a.note));
export const useSuppressAlert = () => useAction((a: { id: number; minutes: number; note?: string }) => S.suppressAlert(a.id, a.minutes, a.note));
export const useCreateIncident = () => useAction((b: S.IncidentInput) => S.createIncident(b));
export const useUpdateIncident = () => useAction((a: { id: string; body: S.IncidentInput }) => S.updateIncident(a.id, a.body));
export const useGenerateReport = () => useAction((b: { kind: string; environment?: string; since?: string }) => S.generateReport(b));
export const useRunMonitoring = () => useAction(() => S.runMonitoringPass());
