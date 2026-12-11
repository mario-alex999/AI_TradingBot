import { describe, expect, it } from 'vitest';
import { fireEvent, screen, within } from '@testing-library/react';
import type { InternalAxiosRequestConfig } from 'axios';
import TradeManagementPage from '@/pages/TradeManagementPage';
import { mockApi } from './mockApi';
import { renderWithProviders } from './render';

const ACCOUNTS = {
  items: [
    { login: '111', currency: 'USD', environment: 'demo', updatedAt: '2026-03-03T08:00:00Z' },
    { login: '222', currency: 'USD', environment: 'demo', updatedAt: '2026-03-03T08:00:00Z' },
  ],
  current: '111',
  linked: null,
};
const closed = (account: string, ticket: string, pnl: number) => ({
  ticket, account, currency: 'USD', instrument: 'EURUSD', side: 'buy', volume: 0.1, entryPrice: 1.1, stopLoss: null, takeProfit: null,
  currentPrice: null, floatingPnl: null, openedAt: '2026-03-02T09:00:00Z', closedAt: '2026-03-02T10:00:00Z', closePrice: 1.101,
  realisedPnl: pnl, kind: 'closed',
});
const DAILY = {
  timezone: 'Etc/UTC',
  days: [
    {
      day: '2026-03-02',
      mergedAt: '2026-03-03T00:05:00Z',
      accounts: [
        { login: '111', currency: 'USD', trades: 1, wins: 1, losses: 0, pnl: 50 },
        { login: '222', currency: 'USD', trades: 2, wins: 1, losses: 1, pnl: 10 },
      ],
      combined: [{ currency: 'USD', accounts: ['111', '222'], trades: 3, wins: 2, losses: 1, pnl: 60 }],
    },
  ],
};

describe('several MT5 accounts', () => {
  it('shows one account by default and every account, tagged, when "All accounts" is chosen', async () => {
    const asked: (string | undefined)[] = [];
    mockApi({
      'GET /account/accounts': ACCOUNTS,
      'GET /trades/open': [],
      'GET /trades/history': (c: InternalAxiosRequestConfig) => {
        const login = (c.params as { login?: string } | undefined)?.login;
        asked.push(login);
        return { status: 200, data: login === 'all' ? [closed('111', '1', 50), closed('222', '1', -20)] : [closed('111', '1', 50)] };
      },
    });
    renderWithProviders(<TradeManagementPage />, { mock: false });
    fireEvent.click(await screen.findByRole('radio', { name: 'Closed trades / history' }));
    const select = await screen.findByLabelText('MT5 account');
    expect(within(select).getByText('My account (111)')).toBeInTheDocument();
    expect(await screen.findByText('$50.00')).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Account' })).toBeNull();
    fireEvent.change(select, { target: { value: 'all' } });
    expect(await screen.findByText('-$20.00')).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: /Account/ })).toBeInTheDocument();
    expect(screen.getByText('222')).toBeInTheDocument();
    expect(asked).toContain('all');
  });

  it('lists the end-of-day merge per account with the combined total', async () => {
    mockApi({ 'GET /account/accounts': ACCOUNTS, 'GET /trades/open': [], 'GET /trades/history': [], 'GET /trades/history/daily': DAILY });
    renderWithProviders(<TradeManagementPage />, { mock: false });
    fireEvent.click(await screen.findByRole('radio', { name: 'Daily merged history' }));
    expect(await screen.findByText('All accounts (2)')).toBeInTheDocument();
    expect(screen.getByText('Account 111')).toBeInTheDocument();
    expect(screen.getByText('Account 222')).toBeInTheDocument();
    expect(screen.getByText('$60.00')).toBeInTheDocument();
    expect(screen.getByText(/midnight Etc\/UTC/)).toBeInTheDocument();
  });

  it('never invents accounts or merged days in the demo workspace', async () => {
    renderWithProviders(<TradeManagementPage />);
    fireEvent.click(screen.getByText('Daily merged history'));
    expect(await screen.findByText('No merged days yet')).toBeInTheDocument();
    expect(screen.queryByLabelText('MT5 account')).toBeNull();
  });
});
