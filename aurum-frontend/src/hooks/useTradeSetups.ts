import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useAuthStore } from '@/stores/authStore';
import { useSettingsStore } from '@/stores/settingsStore';
import { listApprovals } from '@/services/approvalService';
import { listExecRequests } from '@/services/executionService';
import { buildTradeSetups, type TradeSetup } from '@/utils/tradeSetups';

const POLL_MS = 15_000;

/**
 * Limit order setups for one instrument: trades awaiting approval (Module 07), approved trades not placed yet, limit
 * orders resting at the broker and filled positions (Module 09). Needs a server session; empty otherwise.
 */
export function useTradeSetups(symbol: string, enabled = true): { setups: TradeSetup[]; loading: boolean } {
  const mockMode = useSettingsStore((s) => s.mockMode);
  const server = useAuthStore((s) => s.user?.mode === 'server');
  const mock = mockMode || !server;
  const on = enabled && !mock && !!symbol;
  const approvals = useQuery({
    queryKey: ['approvals', 'chart-setups', symbol],
    queryFn: ({ signal }) =>
      listApprovals({ mock, signal }, { symbol, status: 'PENDING,UNDER_REVIEW,APPROVED,EXECUTION_PENDING', pageSize: 50 }),
    enabled: on,
    refetchInterval: POLL_MS,
  });
  const executions = useQuery({
    queryKey: ['execution', 'chart-setups', symbol],
    queryFn: ({ signal }) => listExecRequests({ mock, signal }, { symbol, kind: 'trade', limit: 50 }),
    enabled: on,
    refetchInterval: POLL_MS,
  });
  const setups = useMemo(
    () => (on ? buildTradeSetups(symbol, approvals.data?.data?.items ?? [], executions.data?.data?.items ?? []) : []),
    [on, symbol, approvals.data, executions.data],
  );
  return { setups, loading: on && (approvals.isPending || executions.isPending) };
}
