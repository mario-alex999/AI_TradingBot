import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Button } from '@/components/common/Button';
import { SettingRow } from '@/components/common/SettingRow';
import { Switch } from '@/components/common/Switch';
import { useApprovalPolicy } from '@/hooks/useApprovals';
import { updatePolicy } from '@/services/approvalService';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';

type Policy = Record<string, Record<string, unknown>>;

/** Settings > Notifications: how early a trade can be approved. Saving writes a new, audited Module 07 policy version
 * (only people with approvals:policy see this). Every other policy value is sent back unchanged. */
export function ApprovalTimingPanel() {
  const qc = useQueryClient();
  const q = useApprovalPolicy();
  const view = q.data?.data ?? null;
  const policy = (view?.policy ?? null) as Policy | null;
  const [open, setOpen] = useState(false);
  const [revalidate, setRevalidate] = useState(false);
  const [remind, setRemind] = useState(false);
  const [override, setOverride] = useState(true);
  useEffect(() => {
    if (!policy) return;
    setOpen(!!policy.expiry?.untilIdeaExpiry);
    setRevalidate(!!policy.review?.autoRevalidateOnApprove);
    setRemind(Number(policy.review?.nearEntryAlertFraction ?? 0) > 0);
    setOverride(policy.review?.allowRiskOverride !== false);
  }, [view?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = useMutation({
    mutationFn: () => {
      const next: Policy = {
        ...policy,
        expiry: { ...policy!.expiry, untilIdeaExpiry: open },
        review: { ...policy!.review, autoRevalidateOnApprove: revalidate, nearEntryAlertFraction: remind ? '0.5' : '0', allowRiskOverride: override },
      };
      return updatePolicy(next, 'Approval timing changed in Settings.', view!.version);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['approvals', 'policy'] });
      toast({ tone: 'success', title: 'Approval timing saved', description: 'New requests use these settings.' });
    },
    onError: (e) => toast({ tone: 'error', title: 'Not saved', description: describeError(e).description }),
  });
  const changed = !!policy && (open !== !!policy.expiry?.untilIdeaExpiry || revalidate !== !!policy.review?.autoRevalidateOnApprove
    || remind !== Number(policy.review?.nearEntryAlertFraction ?? 0) > 0 || override !== (policy.review?.allowRiskOverride !== false));
  return (
    <SettingRow
      title="Approval timing"
      description="AURUM usually finds a setup well before price reaches the entry. These settings give you time to approve while away. After approval the limit order rests at the broker until the entry fills or the setup is cancelled."
    >
      {q.isLoading && <span className="text-xs text-neutral">Loading…</span>}
      {q.isError && <span className="text-xs text-down-text">Policy unavailable: {describeError(q.error).description}</span>}
      {policy && (
        <div className="flex flex-col gap-3">
          <Switch label="Keep requests open until the setup expires" checked={open} onChange={() => setOpen(!open)}
            description="About 2 hours for a 15-minute setup and 8 hours for a 1-hour setup, instead of 15 or 60 minutes. Still closed early if price reaches the stop-loss or take-profit first." />
          <Switch label="Redo the risk check when I approve late" checked={revalidate} onChange={() => setRevalidate(!revalidate)}
            description="Module 06 checks again at the moment you press Approve (dashboard or Telegram). If the size, risk or warnings changed, nothing is approved and you see the new values." />
          <Switch label="Remind me when price nears the entry" checked={remind} onChange={() => setRemind(!remind)}
            description="One reminder, with Approve and Reject buttons in Telegram, when price is within half the stop distance of the entry." />
          <Switch label="Let me approve limit-blocked trades after review" checked={override} onChange={() => setOverride(!override)}
            description="Ideas blocked only by limits (reward-to-risk, risk per trade, minimum lot, open positions or total risk, spread, news, session, volatility) still reach you. You tick each block to override it, then approve as usual. Data, broker, market-closed, loss-limit and lock blocks always stop the trade." />
          <div className="flex items-center gap-2">
            <Button size="sm" disabled={!changed} loading={save.isPending} onClick={() => save.mutate()}>Save</Button>
            <span className="text-xs text-neutral">Policy version {view?.version}</span>
          </div>
        </div>
      )}
    </SettingRow>
  );
}
