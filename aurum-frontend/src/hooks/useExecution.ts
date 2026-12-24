import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useAuthStore } from '@/stores/authStore';
import { useSettingsStore } from '@/stores/settingsStore';
import {
  getExecOverview,
  getExecRequest,
  listDiscrepancies,
  listExecRequests,
  resetKillSwitch,
  cancelExecRequest,
  resolveDiscrepancy,
  resolveExecRequest,
  runExecutionPass,
  setKillSwitch,
  type KillSwitchInput,
  type ResolveInput,
} from '@/services/executionService';
import type { ExecRequestFilters } from '@/types/execution';

/** Reads need a server session; in the demo workspace (or demo data mode) every query is empty rather than invented. */
function useMock() {
  const mockMode = useSettingsStore((s) => s.mockMode);
  const server = useAuthStore((s) => s.user?.mode === 'server');
  return mockMode || !server;
}

const POLL = 10_000;
const K = 'execution';

export function useExecOverview() {
  const mock = useMock();
  return useQuery({ queryKey: [K, 'overview', mock], queryFn: ({ signal }) => getExecOverview({ mock, signal }), refetchInterval: POLL });
}

export function useExecRequests(f: ExecRequestFilters) {
  const mock = useMock();
  return useQuery({ queryKey: [K, 'requests', mock, f], queryFn: ({ signal }) => listExecRequests({ mock, signal }, f), refetchInterval: POLL });
}

export function useExecRequest(id: string | null) {
  const mock = useMock();
  return useQuery({
    queryKey: [K, 'request', mock, id],
    queryFn: ({ signal }) => getExecRequest({ mock, signal }, id ?? ''),
    enabled: !!id,
    refetchInterval: POLL,
  });
}

export function useDiscrepancies(includeResolved: boolean) {
  const mock = useMock();
  return useQuery({
    queryKey: [K, 'discrepancies', mock, includeResolved],
    queryFn: ({ signal }) => listDiscrepancies({ mock, signal }, includeResolved),
    refetchInterval: POLL,
  });
}

/** Every action refreshes all Module 09 views (and the approvals that report its results): the server is the truth. */
function useAction<A, R>(fn: (a: A) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: [K] });
      void qc.invalidateQueries({ queryKey: ['approvals'] });
    },
  });
}

export const useSetKillSwitch = () => useAction((b: KillSwitchInput) => setKillSwitch(b));
export const useResetKillSwitch = () => useAction((a: { id: number; reason: string }) => resetKillSwitch(a.id, a.reason));
export const useResolveRequest = () => useAction((a: { id: string; body: ResolveInput }) => resolveExecRequest(a.id, a.body));
export const useCancelRequest = () => useAction((a: { id: string; reason: string }) => cancelExecRequest(a.id, a.reason));
export const useResolveDiscrepancy = () => useAction((a: { id: number; note: string }) => resolveDiscrepancy(a.id, a.note));
export const useRunExecution = () => useAction(() => runExecutionPass());
