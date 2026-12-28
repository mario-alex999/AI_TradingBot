import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import SettingsPage from '@/pages/SettingsPage';
import { mockApi } from './mockApi';
import { renderWithProviders } from './render';

const clinton = {
  mode: 'server' as const, username: 'clinton', serverRole: 'admin' as const, permissions: ['approvals:view', 'approvals:decide'],
  accountScope: ['486472520'],
};
const status = (linked: boolean) => ({
  linked, telegramName: linked ? 'Clinton' : null, linkedAt: linked ? '2026-12-28T03:40:00Z' : null, available: true,
  buttons: true, canDecide: true, botUsername: 'aurum_test_bot', accountScope: ['486472520'],
});

describe('Settings > Notifications > Telegram', () => {
  it('makes a one-time link for the bot and names the account', async () => {
    mockApi({
      'GET /telegram/link': status(false),
      'POST /telegram/link': { code: 'abc123', expiresAt: '2026-12-28T03:50:00Z', botUsername: 'aurum_test_bot', link: 'https://t.me/aurum_test_bot?start=abc123' },
    });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=notifications', mock: false, user: clinton });
    expect(await screen.findByText(/486472520/)).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Link Telegram' }));
    const a = await screen.findByRole('link', { name: /Open the bot in Telegram/ });
    expect(a).toHaveAttribute('href', 'https://t.me/aurum_test_bot?start=abc123');
    expect(screen.getByText('/start abc123')).toBeInTheDocument();
  });

  it('shows a linked chat and can unlink it', async () => {
    let unlinked = false;
    mockApi({
      'GET /telegram/link': () => ({ status: 200, data: status(!unlinked) }),
      'POST /telegram/unlink': () => { unlinked = true; return { status: 200, data: { linked: false } }; },
    });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=notifications', mock: false, user: clinton });
    fireEvent.click(await screen.findByRole('button', { name: 'Unlink' }));
    await waitFor(() => expect(unlinked).toBe(true));
    expect(await screen.findByRole('button', { name: 'Link Telegram' })).toBeInTheDocument();
  });
});
