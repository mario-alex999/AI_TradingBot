import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Button } from '@/components/common/Button';
import { Badge } from '@/components/common/Badge';
import { SettingRow } from '@/components/common/SettingRow';
import { createTelegramLink, getTelegramStatus, unlinkTelegram, type TelegramLinkCode } from '@/services/telegramService';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';
import { formatDateTime } from '@/utils/format';

/** Settings > Notifications: link your own Telegram chat. Trades for your account(s) then arrive there with buttons. */
export function TelegramPanel() {
  const qc = useQueryClient();
  const [code, setCode] = useState<TelegramLinkCode | null>(null);
  const status = useQuery({ queryKey: ['telegram-link'], queryFn: ({ signal }) => getTelegramStatus(signal) });
  const make = useMutation({
    mutationFn: createTelegramLink,
    onSuccess: (r) => setCode(r),
    onError: (e) => toast({ tone: 'error', title: 'No link made', description: describeError(e).description }),
  });
  const unlink = useMutation({
    mutationFn: unlinkTelegram,
    onSuccess: () => {
      setCode(null);
      void qc.invalidateQueries({ queryKey: ['telegram-link'] });
      toast({ tone: 'success', title: 'Telegram unlinked', description: 'No more AURUM messages go to that chat.' });
    },
    onError: (e) => toast({ tone: 'error', title: 'Not unlinked', description: describeError(e).description }),
  });
  const s = status.data;
  const accounts = s?.accountScope === null ? 'every account' : (s?.accountScope ?? []).join(', ');
  const description = s?.buttons && s.canDecide
    ? `Trade signals and trades waiting for your approval (${accounts}) go to your own chat, with Approve and Reject buttons. Approve asks you to confirm the exact values, and every dashboard check still applies.`
    : `Trade signals and approval requests for ${accounts} go to your own chat.`;
  return (
    <SettingRow title="Telegram" description={description}>
      {status.isLoading && <span className="text-xs text-neutral">Loading…</span>}
      {status.isError && <span className="text-xs text-down-text">Telegram status unavailable: {describeError(status.error).description}</span>}
      {s && !s.available && <span className="text-xs text-neutral">Telegram is not set up on the server.</span>}
      {s && s.available && (
        <div className="grid gap-2">
          {s.linked ? (
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="up">Linked</Badge>
              <span className="text-sm text-ink">{s.telegramName ?? 'Telegram account'}</span>
              {s.linkedAt && <span className="text-xs text-neutral">since {formatDateTime(s.linkedAt)}</span>}
              <Button size="sm" variant="ghost" loading={unlink.isPending} onClick={() => unlink.mutate()}>
                Unlink
              </Button>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="neutral">Not linked</Badge>
              <Button size="sm" loading={make.isPending} onClick={() => make.mutate()}>
                Link Telegram
              </Button>
            </div>
          )}
          {code && !s.linked && (
            <div className="grid gap-1 text-sm">
              {code.link ? (
                <a className="text-gold underline" href={code.link} target="_blank" rel="noreferrer">
                  Open the bot in Telegram and press Start
                </a>
              ) : (
                <span>Send this to the AURUM bot in a private chat:</span>
              )}
              <code className="num text-xs">/start {code.code}</code>
              <span className="text-xs text-neutral">Works once, until {formatDateTime(code.expiresAt)}. Then reload this page.</span>
              <Button size="sm" variant="ghost" onClick={() => void qc.invalidateQueries({ queryKey: ['telegram-link'] })}>
                I pressed Start
              </Button>
            </div>
          )}
          {s.linked && !s.buttons && <span className="text-xs text-neutral">Buttons are off on the server; decide in the dashboard.</span>}
        </div>
      )}
    </SettingRow>
  );
}
