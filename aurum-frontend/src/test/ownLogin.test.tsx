import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import type { InternalAxiosRequestConfig } from 'axios';
import SettingsPage from '@/pages/SettingsPage';
import { useAuthStore } from '@/stores/authStore';
import { mockApi } from './mockApi';
import { renderWithProviders } from './render';

const server = { mode: 'server' as const, name: 'Admin', username: 'admin', serverRole: 'admin' as const, permissions: [], accountScope: ['492093735'] };

describe('Settings > Security: your own login', () => {
  it('renames the login, sets a new password and signs out', async () => {
    const posted: Record<string, unknown>[] = [];
    mockApi({
      'POST /auth/me/login': (c: InternalAxiosRequestConfig) => {
        posted.push(JSON.parse(String(c.data)) as Record<string, unknown>);
        return { status: 200, data: { user: { username: 'mario', displayName: 'Mario' }, signedOut: true } };
      },
      'POST /auth/logout': { signedOut: true },
    });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=security', mock: false, user: server });
    const form = await screen.findByRole('form', { name: 'Change your login' });
    const save = within(form).getByRole('button', { name: 'Save and sign in again' });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText('Username'), { target: { value: 'Mario' } });
    fireEvent.change(within(form).getByLabelText('Display name'), { target: { value: 'Mario' } });
    fireEvent.change(within(form).getByLabelText(/^New password/), { target: { value: 'a-long-pass-phrase-9' } });
    fireEvent.change(within(form).getByLabelText('Repeat new password'), { target: { value: 'a-long-pass-phrase-8' } });
    fireEvent.change(within(form).getByLabelText('Current password'), { target: { value: 'old-pass-phrase-1' } });
    expect(save).toBeDisabled();                                     // the two new passwords differ
    fireEvent.change(within(form).getByLabelText('Repeat new password'), { target: { value: 'a-long-pass-phrase-9' } });
    fireEvent.click(save);
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toEqual({ currentPassword: 'old-pass-phrase-1', username: 'Mario', displayName: 'Mario', newPassword: 'a-long-pass-phrase-9' });
    await waitFor(() => expect(useAuthStore.getState().user).toBeNull());
  });
});
