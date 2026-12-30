import { useMutation, useQuery } from '@tanstack/react-query';
import { Button } from '@/components/common/Button';
import { Badge } from '@/components/common/Badge';
import { SettingRow } from '@/components/common/SettingRow';
import { getSignalPostsStatus, sendSignalTestPost } from '@/services/signalPostsService';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';

/** Settings > Notifications: the Telegram channel that gets every idea sent for approval, with a chart. Admins only. */
export function ChannelPostsPanel() {
  const status = useQuery({ queryKey: ['signal-posts'], queryFn: ({ signal }) => getSignalPostsStatus(signal) });
  const test = useMutation({
    mutationFn: sendSignalTestPost,
    onSuccess: (r) => {
      const tg = r.telegram;
      if (tg?.status === 'sent') {
        toast({ tone: 'success', title: 'Test post sent', description: 'The newest idea, marked TEST POST, is in the channel. No trade request was opened.' });
      } else {
        toast({ tone: 'error', title: 'Test post not sent', description: tg?.reason ?? r.reason ?? 'The channel did not accept the post.' });
      }
    },
    onError: (e) => toast({ tone: 'error', title: 'Test post not sent', description: describeError(e).description }),
  });
  const tg = status.data?.telegram;
  return (
    <SettingRow
      title="Telegram channel posts"
      description="Every trade idea sent for approval is posted once to the channel with a chart (entry, stop loss, take profit). Replies follow when the entry is reached and when it ends, and a scorecard goes out on Sunday evening. Posts have no buttons and cannot approve anything."
    >
      {status.isLoading && <span className="text-xs text-neutral">Loading…</span>}
      {status.isError && <span className="text-xs text-down-text">Status unavailable: {describeError(status.error).description}</span>}
      {tg && (
        <div className="flex flex-wrap items-center gap-2">
          {tg.enabled && tg.configured ? <Badge tone="up">On</Badge> : <Badge tone="neutral">Off</Badge>}
          {tg.chat && <span className="num text-xs text-neutral">channel {tg.chat}</span>}
          <Button size="sm" loading={test.isPending} disabled={!(tg.enabled && tg.configured)} onClick={() => test.mutate()}>
            Send test post
          </Button>
          {!(tg.enabled && tg.configured) && (
            <span className="text-xs text-neutral">Set TELEGRAM_SIGNALS_ENABLED and TELEGRAM_SIGNALS_CHAT_ID on the server.</span>
          )}
        </div>
      )}
    </SettingRow>
  );
}
