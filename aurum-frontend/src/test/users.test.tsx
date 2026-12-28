import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import type { InternalAxiosRequestConfig } from 'axios';
import SettingsPage from '@/pages/SettingsPage';
import { mockApi } from './mockApi';
import { renderWithProviders } from './render';

const server = (permissions: string[], accountScope: string[] | null = null) => ({
  mode: 'server' as const, username: 'admin', serverRole: 'admin' as const, permissions, accountScope,
});
const row = (username: string, accountScope: string[] | null, manageable = true) => ({
  id: username, username, displayName: username, email: null, role: 'admin', isActive: true, accountScope,
  lastLoginAt: null, createdAt: '2026-12-01T00:00:00Z', manageable,
});

describe('Settings > Users', () => {
  it('is hidden without users:manage', () => {
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=users', mock: false, user: server(['approvals:view']) });
    expect(screen.queryByRole('tab', { name: 'Users' })).toBeNull();
  });

  it('creates a login with its own account and limits another login', async () => {
    const posted: { url?: string; body: unknown }[] = [];
    const record = (c: InternalAxiosRequestConfig) => {
      const body = JSON.parse(String(c.data)) as Record<string, unknown>;
      posted.push({ url: c.url, body });
      return body;
    };
    mockApi({
      'GET /auth/users': { users: [row('admin', null)], you: { username: 'admin', accountScope: null } },
      'POST /auth/users': (c: InternalAxiosRequestConfig) => {
        const b = record(c);
        return { status: 201, data: { user: row(String(b.username), b.accounts as string[]) } };
      },
      'POST /auth/users/admin/accounts': (c: InternalAxiosRequestConfig) => {
        const b = record(c);
        return { status: 200, data: { user: row('admin', b.accounts as string[]), signedOutYou: true } };
      },
    });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=users', mock: false, user: server(['users:manage']) });
    const form = await screen.findByRole('form', { name: 'Create a login' });
    fireEvent.change(within(form).getByLabelText('Username'), { target: { value: 'clinton' } });
    fireEvent.change(within(form).getByLabelText(/Password/), { target: { value: 'a-long-pass-phrase-9' } });
    fireEvent.change(within(form).getByLabelText(/Trading account/), { target: { value: '486472520' } });
    fireEvent.click(within(form).getByRole('button', { name: 'Create login' }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]?.body).toMatchObject({ username: 'clinton', role: 'admin', accounts: ['486472520'] });

    fireEvent.click(screen.getByRole('button', { name: 'Change accounts' }));
    fireEvent.change(screen.getByLabelText('Accounts for admin'), { target: { value: '492093735' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(posted).toHaveLength(2));
    expect(posted[1]).toMatchObject({ url: '/auth/users/admin/accounts', body: { accounts: ['492093735'] } });
  });

  it('a limited administrator must pick an account and cannot grant every account', async () => {
    mockApi({ 'GET /auth/users': { users: [row('clinton', ['486472520'])], you: { username: 'clinton', accountScope: ['486472520'] } } });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=users', mock: false, user: server(['users:manage'], ['486472520']) });
    const form = await screen.findByRole('form', { name: 'Create a login' });
    expect(within(form).getByLabelText(/Trading account/)).toHaveValue('486472520');
    fireEvent.click(screen.getByRole('button', { name: 'Change accounts' }));
    expect(screen.queryByRole('button', { name: 'Every account' })).toBeNull();
  });
});
