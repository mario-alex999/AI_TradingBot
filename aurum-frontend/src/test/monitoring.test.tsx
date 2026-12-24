import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import TradingIntelligencePage from '@/pages/TradingIntelligencePage';
import SystemHealthPage from '@/pages/SystemHealthPage';
import ReportsPage from '@/pages/ReportsPage';
import { mockApi } from './mockApi';
import { renderWithProviders } from './render';

const TRADER = ['view:dashboard', 'view:trading', 'approvals:view', 'monitoring:respond', 'orchestration:view'];
const OBSERVER = ['view:dashboard', 'view:trading', 'approvals:view', 'orchestration:view'];
const server = (permissions: string[]) => ({ mode: 'server' as const, username: 'tom', serverRole: 'trader' as const, permissions, accountScope: null });

const SAMPLE = { size: 2, minimum: 30, sufficient: false, note: '2 completed trade(s): below 30, these figures say little about the future.' };
const OVERVIEW = {
  environment: 'DEMO', account: '•001', filters: {}, dataQuality: 'VALID', notes: [], sample: SAMPLE,
  cards: { netProfit: -8, netR: -0.4, winRate: 50, profitFactor: 0.6, expectancy: -4, expectancyR: -0.2, completedTrades: 2, maxDrawdownPct: -1, currentDrawdownPct: null },
  equityCurve: [], drawdownSeries: [], cumulativeR: [], monthly: [{ period: '2026-11', trades: 2, winRate: 50, netProfit: -8, netR: -0.4 }],
};
const COMPONENT = (component: string, name: string, status: string) => ({
  component, name, status, detail: `${name} detail`, lastSuccessAt: null, dependencies: [], upstreamUnavailable: [],
});
const ALERT = {
  id: 7, alertKey: 'drawdown:•001', ruleId: 'drawdown', category: 'trading', severity: 'HIGH', status: 'OPEN', title: 'Drawdown threshold breached',
  detail: 'Equity is 11 % below its peak.', module: 'module_10', subject: '•001', occurrences: 3, firstSeenAt: '2026-12-24T10:00:00+00:00',
  lastSeenAt: '2026-12-24T10:10:00+00:00', acknowledgedBy: null, acknowledgedAt: null, assignedTo: null, escalatedAt: null, resolvedBy: null,
  resolvedAt: null, resolution: null, suppressedUntil: null, incidentId: null, notifiedAt: null,
};
const MON = {
  health: {
    checkedAt: '2026-12-24T10:10:00+00:00', overall: 'DEGRADED', counts: {}, marketOpen: true, watchdog: null,
    items: [COMPONENT('database', 'Database', 'HEALTHY'), COMPONENT('module_09', 'Module 09 - Trade Execution', 'MAINTENANCE'), COMPONENT('module_01', 'Module 01 - Market Data', 'DEGRADED')],
  },
  alerts: { total: 1, counts: {}, activeBySeverity: {}, items: [ALERT] },
  incidents: { items: [], active: 0 },
  cards: { overall: 'DEGRADED', healthy: 1, degraded: 1, unavailable: 0, unknown: 0, maintenance: 1, activeAlerts: 1, activeIncidents: 0, mt5: 'DEGRADED', execution: 'MAINTENANCE', n8n: 'UNKNOWN', workflowsFailing: 0 },
  timeline: [],
};
const ACTIVE = '/monitoring/alerts?status=OPEN&status=ACKNOWLEDGED&status=SUPPRESSED';

describe('Module 10 Intelligence Centre', () => {
  it('asks demo users to sign in', () => {
    renderWithProviders(<TradingIntelligencePage />, { mock: false });
    expect(screen.getByText('Sign in with a backend account')).toBeInTheDocument();
  });

  it('shows backend results, labels a small sample and shows N/A for what cannot be computed', async () => {
    mockApi({ 'GET /analytics/overview': OVERVIEW });
    renderWithProviders(<TradingIntelligencePage />, { mock: false, user: server(OBSERVER) });
    expect(await screen.findByText(SAMPLE.note)).toBeInTheDocument();
    expect(screen.getAllByText('-0.40 R').length).toBeGreaterThan(0);
    expect(screen.getAllByText('N/A').length).toBeGreaterThan(0);          // current drawdown is null
    expect(screen.getAllByText('Demo account')[0]).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /buy|sell|place|submit|close position|approve/i })).toBeNull();
  });

  it('shows module health and lets a trader acknowledge an alert', async () => {
    let posted = '';
    mockApi({
      'GET /monitoring/overview': MON,
      [`GET ${ACTIVE}`]: MON.alerts,
      'GET /monitoring/alerts/7': { ...ALERT, events: [{ action: 'created', actor: 'monitoring', note: null, at: ALERT.firstSeenAt }] },
      'POST /monitoring/alerts/7/acknowledge': (c: { url?: string; data?: string }) => {
        posted = c.url ?? '';
        return { status: 200, data: { ...ALERT, status: 'ACKNOWLEDGED', events: [] } };
      },
    });
    renderWithProviders(<SystemHealthPage />, { mock: false, user: server(TRADER) });
    expect(await screen.findByTestId('component-module_09')).toHaveTextContent('Maintenance');
    fireEvent.click(screen.getByRole('tab', { name: 'Alerts' }));
    fireEvent.click(await screen.findByText('Drawdown threshold breached'));
    const drawer = await screen.findByRole('dialog');
    fireEvent.click(await within(drawer).findByRole('button', { name: 'Acknowledge' }));
    await waitFor(() => expect(posted).toBe('/monitoring/alerts/7/acknowledge'));
  });

  it('hides alert actions from an observer', async () => {
    mockApi({
      'GET /monitoring/overview': MON,
      [`GET ${ACTIVE}`]: MON.alerts,
      'GET /monitoring/alerts/7': { ...ALERT, events: [] },
    });
    renderWithProviders(<SystemHealthPage initialTab="alerts" />, { mock: false, user: server(OBSERVER) });
    fireEvent.click(await screen.findByText('Drawdown threshold breached'));
    const drawer = await screen.findByRole('dialog');
    expect(await within(drawer).findByText('Equity is 11 % below its peak.')).toBeInTheDocument();
    expect(within(drawer).queryByRole('button', { name: 'Acknowledge' })).toBeNull();
    expect(within(drawer).queryByRole('button', { name: 'Resolve' })).toBeNull();
  });

  it('lists reports and generates one', async () => {
    const head = {
      reportId: 'r1', kind: 'weekly', title: 'Weekly report 2026-W51', periodStart: '2026-12-14T00:00:00+00:00', periodEnd: '2026-12-21T00:00:00+00:00',
      environment: 'DEMO', account: '•001', timezone: 'Africa/Lagos', dataStatus: 'VALID', calculationVersion: 'm10-1.0', generatedBy: 'tom',
      generatedAt: '2026-12-24T10:00:00+00:00', scheduled: false,
    };
    let body: Record<string, unknown> = {};
    mockApi({
      'GET /reports': { items: [] },
      'POST /reports/generate': (c: { data?: string }) => {
        body = JSON.parse(c.data ?? '{}');
        return { status: 200, data: { ...head, content: {} } };
      },
      'GET /reports/r1': { ...head, content: { summary: { completedTrades: 2, netR: null } } },
    });
    renderWithProviders(<ReportsPage />, { mock: false, user: server(TRADER) });
    expect(await screen.findByText('No reports yet')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(await screen.findByRole('button', { name: /Download CSV/ })).toBeInTheDocument();
    expect(body).toEqual({ kind: 'weekly', environment: 'DEMO' });
  });
});
