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

describe('Settings > Notifications > Approval timing', () => {
  const nyx = { ...clinton, username: 'admin', permissions: ['approvals:view', 'approvals:decide', 'approvals:policy'], accountScope: null };
  const policy = {
    version: 1,
    policy: {
      expiry: { byTimeframe: { M15: 15, H1: 60 }, minMinutes: 2, maxMinutes: 1440, expiringSoonMinutes: 2, honourIdeaExpiry: true },
      review: { riskReviewPolicy: 'acknowledge', riskMaxAgeSeconds: 300, marketDataMaxAgeSeconds: 120, rejectionReasons: ['other'],
        requireCommentOnApprove: false, multiPerson: { enabled: false, requiredApprovals: 2 } },
      management: { expiryMinutes: 15, allowStopWidening: false, emergency: { confirmationPhrase: 'CLOSE {symbol}', allowSelfAuthorisation: true } },
      notifications: { channels: { inApp: true } },
    },
    history: [],
  };

  it('saves a new policy version with the three switches on and everything else unchanged', async () => {
    let sent: Record<string, unknown> | null = null;
    mockApi({
      'GET /telegram/link': status(false),
      'GET /approvals/policy': policy,
      'PUT /approvals/policy': (c: { data: string }) => { sent = JSON.parse(c.data); return { status: 200, data: { ...policy, version: 2 } }; },
    });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=notifications', mock: false, user: nyx });
    fireEvent.click(await screen.findByRole('switch', { name: /Keep requests open until the setup expires/ }));
    fireEvent.click(screen.getByRole('switch', { name: /Redo the risk check/ }));
    fireEvent.click(screen.getByRole('switch', { name: /Remind me when price nears/ }));
    // Idea limits has its own Save button; the timing one is the one the switches enabled
    fireEvent.click(screen.getAllByRole('button', { name: 'Save' }).find((b) => !(b as HTMLButtonElement).disabled)!);
    await waitFor(() => expect(sent).not.toBeNull());
    const body = sent as unknown as { policy: typeof policy.policy & Record<string, Record<string, unknown>>; expectedVersion: number; reason: string };
    expect(body.expectedVersion).toBe(1);
    expect(body.reason.length).toBeGreaterThan(5);
    expect(body.policy.expiry).toMatchObject({ untilIdeaExpiry: true, byTimeframe: { M15: 15, H1: 60 } });
    expect(body.policy.review).toMatchObject({ autoRevalidateOnApprove: true, nearEntryAlertFraction: '0.5', riskMaxAgeSeconds: 300 });
    expect(body.policy.management).toEqual(policy.policy.management);
  });

  it('is hidden without the policy permission', async () => {
    mockApi({ 'GET /telegram/link': status(false), 'GET /approvals/policy': policy });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=notifications', mock: false, user: clinton });
    expect(await screen.findByText(/486472520/)).toBeInTheDocument();
    expect(screen.queryByText('Approval timing')).not.toBeInTheDocument();
  });
});

describe('Settings > Notifications > Telegram channel posts', () => {
  const admin = { ...clinton, username: 'admin', permissions: ['approvals:view', 'orchestration:manage'], accountScope: null };
  const chan = { telegram: { enabled: true, configured: true, chat: '-1005601245693' }, whatsapp: { enabled: false, provider: 'green-api', configured: false } };

  it('sends a test post to the channel', async () => {
    let posted = false;
    mockApi({
      'GET /telegram/link': status(true),
      'GET /orchestration/signal-posts/status': chan,
      'POST /orchestration/signal-posts/test': () => { posted = true; return { status: 200, data: { status: 'sent', telegram: { status: 'sent', withChart: true, messageId: 4 } } }; },
    });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=notifications', mock: false, user: admin });
    expect(await screen.findByText('channel -1005601245693')).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Send test post' }));
    await waitFor(() => expect(posted).toBe(true));
  });

  it('is hidden from people who cannot manage workflows', async () => {
    mockApi({ 'GET /telegram/link': status(true) });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=notifications', mock: false, user: clinton });
    expect(await screen.findByText('Telegram')).toBeInTheDocument();
    expect(screen.queryByText('Telegram channel posts')).not.toBeInTheDocument();
  });
});
