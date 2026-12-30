import { describe, expect, it } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import SettingsPage from '@/pages/SettingsPage';
import { mockApi } from './mockApi';
import { renderWithProviders } from './render';

const nyx = {
  mode: 'server' as const, username: 'mahyrio', serverRole: 'admin' as const,
  permissions: ['approvals:view', 'approvals:decide', 'approvals:policy'], accountScope: ['492093735'],
};
const policy = {
  version: 3,
  policy: {
    intake: { maxIdeasPerDay: 5, minScore: '60', minRiskReward: '3', minStopRoomFraction: '0.5', dayTimezone: 'UTC' },
    expiry: { byTimeframe: { M15: 15, H1: 60 }, untilIdeaExpiry: true },
    review: { nearEntryAlertFraction: '0.5', riskMaxAgeSeconds: 300 },
    notifications: { channels: { inApp: true } },
  },
  history: [],
};

describe('Settings > Notifications > Which trade ideas reach you', () => {
  it('shows the room-to-stop minimum as a percentage and saves it as a fraction, the rest unchanged', async () => {
    let sent: { policy: Record<string, Record<string, unknown>>; expectedVersion: number } | null = null;
    mockApi({
      'GET /telegram/link': { linked: false, available: true, buttons: true, canDecide: true, botUsername: 'b', accountScope: ['492093735'] },
      'GET /approvals/policy': policy,
      'PUT /approvals/policy': (c: { data: string }) => { sent = JSON.parse(c.data); return { status: 200, data: { ...policy, version: 4 } }; },
    });
    renderWithProviders(<SettingsPage />, { route: '/settings?tab=notifications', mock: false, user: nyx });
    const input = await screen.findByLabelText(/Room left before the stop-loss/);
    expect(input).toHaveValue('50');
    fireEvent.change(input, { target: { value: '40' } });
    const panel = input.closest('label')!.parentElement as HTMLElement;
    fireEvent.click(within(panel).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(sent).not.toBeNull());
    const body = sent as unknown as { policy: Record<string, Record<string, unknown>>; expectedVersion: number };
    expect(body.expectedVersion).toBe(3);
    expect(body.policy.intake).toMatchObject({ minStopRoomFraction: '0.4', minRiskReward: '3', maxIdeasPerDay: 5 });
    expect(body.policy.review).toEqual(policy.policy.review);
  });
});
