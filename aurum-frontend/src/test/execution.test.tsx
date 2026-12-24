import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import ExecutionPage from '@/pages/ExecutionPage';
import { mockApi } from './mockApi';
import { renderWithProviders } from './render';

type Cfg = { data?: string; params?: Record<string, unknown> };

const ADMIN = ['view:dashboard', 'view:trading', 'approvals:view', 'execution:protect', 'execution:resolve', 'orchestration:operate'];
const OBSERVER = ['view:dashboard', 'view:trading', 'approvals:view'];
const server = (permissions: string[]) => ({ mode: 'server' as const, username: 'alice', serverRole: 'admin' as const, permissions, accountScope: null });

const REQ = {
  executionRequestId: 'aaaa1111-2222-3333-4444-555566667777', kind: 'trade', status: 'MANUAL_REVIEW', version: 4, environment: 'DEMO', mode: 'demo',
  clientId: 'AUAAAA111122223333', approvalId: 'ap-1', managementRequestId: null, tradeIdeaId: 'idea-1', riskAssessmentId: 'ra-1', correlationId: 'c-1',
  accountLogin: '1001', symbol: 'EURUSD', brokerSymbol: 'EURUSDm', action: 'BUY', orderType: 'BUY_LIMIT', requestedVolume: '0.10', volume: '0.10',
  executedVolume: null, requestedPrice: '1.10010', marketPrice: '1.10010', fillPrice: null, stopLoss: '1.09810', takeProfit: '1.10510',
  brokerOrderId: null, positionId: null, positionOpen: false, checks: { risk: { ok: true, detail: 'PASS valid' } },
  message: 'No answer from the broker and the order was not found on the account.', checksRun: 1, firstSeenAt: '2026-12-20T09:00:00+00:00',
  submittedAt: '2026-12-20T09:00:01+00:00', completedAt: null, reportedStatus: 'submitted', reportedAt: null, updatedAt: null,
};
const DETAIL = {
  ...REQ,
  transitions: [
    { id: 1, fromStatus: null, toStatus: 'RECEIVED', actor: 'module09', reason: 'Execution request received from Module 07.', details: null, at: '2026-12-20T09:00:00+00:00' },
    { id: 2, fromStatus: 'UNKNOWN', toStatus: 'MANUAL_REVIEW', actor: 'module09', reason: 'Not found after 5 minutes.', details: null, at: '2026-12-20T09:06:00+00:00' },
  ],
  attempt: { id: 1, request: {}, response: null, outcome: 'unknown', error: 'ReadTimeout', startedAt: '2026-12-20T09:00:01+00:00', finishedAt: null, latencyMs: null },
};
const OVERVIEW = {
  health: { status: 'degraded', moduleVersion: '1.0.0', mode: 'demo', environment: 'DEMO', liveTrading: false, killSwitches: [], problems: ['1 request(s) with an unknown outcome'], detail: 'Needs attention.' },
  protection: {
    mode: 'demo', environment: 'DEMO', liveTrading: false, allowedLogins: ['12345678'], killSwitchActive: false, active: [], recent: [],
    policy: { closures: 'allowed (they reduce risk); a kill switch never closes or changes a position' }, limits: { maxOrdersPerDay: 5 },
  },
  statistics: { since: 'x', byStatus: { FILLED: 3, MANUAL_REVIEW: 1 }, executedToday: 2, failedToday: 0, fillRate: 0.75, unknownOutcomes: 1, averageLatencyMs: 210, openDiscrepancies: 0 },
  account: {
    connected: true, broker: 'Exness', server: 'Exness-MT5Trial', account: '•••••678', allowed: true, environment: 'DEMO', currency: 'USD', leverage: 200,
    balance: '10000', equity: '10010', freeMargin: '9900', marginLevel: '9100', tradeAllowed: true, investorMode: false, marginMode: 'hedging', adapter: 'metaapi',
    positions: [{ positionId: '555', symbol: 'EURUSDm', side: 'BUY', volume: '0.1', openPrice: '1.1', currentPrice: '1.101', stopLoss: null, takeProfit: '1.11', profit: '10', swap: '0', commission: '0', magic: 909090, clientId: 'AU1', comment: 'AURUM', openedAt: null, aurum: true }],
    pendingOrders: [],
  },
};

const routes = (extra: Record<string, unknown> = {}) => ({
  'GET /execution/overview': OVERVIEW,
  'GET /execution/requests': { total: 1, items: [REQ] },
  [`GET /execution/requests/${REQ.executionRequestId}`]: DETAIL,
  'GET /execution/discrepancies': { items: [] },
  ...extra,
});

describe('Module 09 execution page', () => {
  it('asks demo users to sign in', () => {
    renderWithProviders(<ExecutionPage />, { mock: false });
    expect(screen.getByText('Sign in with a backend account')).toBeInTheDocument();
  });

  it('shows the mode, the DEMO account and the problems from the backend, and has no order button', async () => {
    mockApi(routes());
    renderWithProviders(<ExecutionPage />, { mock: false, user: server(ADMIN) });
    expect(await screen.findByText('1 request(s) with an unknown outcome')).toBeInTheDocument();
    expect(screen.getAllByText('Demo trading').length).toBeGreaterThan(0);
    expect(screen.getByText('•••••678')).toBeInTheDocument();
    expect(screen.getByText('75%')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /buy|sell|place order|submit order/i })).toBeNull();
  });

  it('hides the kill switch from a view-only person', async () => {
    mockApi(routes());
    renderWithProviders(<ExecutionPage />, { mock: false, user: server(OBSERVER) });
    fireEvent.click(screen.getByRole('tab', { name: 'Protection' }));
    expect(await screen.findByText('No kill switch is on.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Stop execution' })).toBeNull();
  });

  it('turns the kill switch on only with a reason and sends it to the backend', async () => {
    let body: Record<string, unknown> = {};
    mockApi(routes({
      'POST /execution/protection/kill-switch': (c: Cfg) => {
        body = JSON.parse(c.data ?? '{}');
        return { status: 200, data: OVERVIEW.protection };
      },
    }));
    renderWithProviders(<ExecutionPage />, { mock: false, user: server(ADMIN) });
    fireEvent.click(screen.getByRole('tab', { name: 'Protection' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Stop execution' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop execution' });
    const submit = within(dialog).getByRole('button', { name: 'Stop execution' });
    expect(submit).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText(/Reason/), { target: { value: 'news spike' } });
    fireEvent.click(submit);
    await waitFor(() => expect(body).toEqual({ scope: 'global', reason: 'news spike' }));
  });

  it('settles an unknown outcome from the detail drawer with a note', async () => {
    let body: Record<string, unknown> = {};
    mockApi(routes({
      [`POST /execution/requests/${REQ.executionRequestId}/resolve`]: (c: Cfg) => {
        body = JSON.parse(c.data ?? '{}');
        return { status: 200, data: { ...DETAIL, status: 'FAILED' } };
      },
    }));
    renderWithProviders(<ExecutionPage />, { mock: false, user: server(ADMIN) });
    fireEvent.click(await screen.findByRole('row', { name: /Open execution aaaa1111/ }));
    expect(await screen.findByText('Not found after 5 minutes.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Settle outcome' }));
    const dialog = await screen.findByRole('dialog', { name: 'Settle unknown outcome' });
    fireEvent.change(within(dialog).getByLabelText(/What you found/), { target: { value: 'not on the account' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Record outcome' }));
    await waitFor(() => expect(body).toEqual({ outcome: 'FAILED', note: 'not on the account' }));
  });

  it('shows a waiting limit order and cancels it only with a reason', async () => {
    let body: Record<string, unknown> = {};
    const placed = { ...REQ, status: 'PLACED', brokerOrderId: '777', orderExpiresAt: '2026-12-24T22:22:00+00:00', message: 'Limit order placed.' };
    mockApi(routes({
      'GET /execution/requests': { total: 1, items: [placed] },
      [`GET /execution/requests/${REQ.executionRequestId}`]: { ...DETAIL, ...placed },
      [`POST /execution/requests/${REQ.executionRequestId}/cancel`]: (c: Cfg) => {
        body = JSON.parse(c.data ?? '{}');
        return { status: 200, data: { ...DETAIL, ...placed, status: 'CANCELLED' } };
      },
    }));
    renderWithProviders(<ExecutionPage />, { mock: false, user: server(ADMIN) });
    fireEvent.click(await screen.findByRole('row', { name: /Open execution aaaa1111/ }));
    expect(await screen.findByText(/BUY LIMIT at 1\.1001/)).toBeInTheDocument();
    expect(screen.getAllByText('Limit order waiting').length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel limit order' }));
    const dialog = await screen.findByRole('dialog', { name: 'Cancel limit order' });
    fireEvent.change(within(dialog).getByLabelText(/Reason/), { target: { value: 'changed my mind' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(body).toEqual({ reason: 'changed my mind' }));
  });

  it('does not offer a cancel button to a view-only person', async () => {
    const placed = { ...REQ, status: 'PLACED' };
    mockApi(routes({
      'GET /execution/requests': { total: 1, items: [placed] },
      [`GET /execution/requests/${REQ.executionRequestId}`]: { ...DETAIL, ...placed },
    }));
    renderWithProviders(<ExecutionPage />, { mock: false, user: server(OBSERVER) });
    fireEvent.click(await screen.findByRole('row', { name: /Open execution aaaa1111/ }));
    expect(await screen.findByText(/BUY LIMIT at/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel limit order' })).toBeNull();
  });

  it('lists live positions and flags a missing stop', async () => {
    mockApi(routes());
    renderWithProviders(<ExecutionPage />, { mock: false, user: server(OBSERVER) });
    fireEvent.click(screen.getByRole('tab', { name: 'Positions & Orders' }));
    expect(await screen.findByText('EURUSDm')).toBeInTheDocument();
    expect(screen.getByText('none')).toBeInTheDocument();
    expect(screen.getByText('AURUM')).toBeInTheDocument();
  });
});
