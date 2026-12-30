import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Button } from '@/components/common/Button';
import { SettingRow } from '@/components/common/SettingRow';
import { useApprovalPolicy } from '@/hooks/useApprovals';
import { updatePolicy } from '@/services/approvalService';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';

type Policy = Record<string, Record<string, unknown>>;

/** Settings > Notifications: which Module 05 trade ideas become approval requests (policy section `intake`). Saving writes a
 * new, audited Module 07 policy version; every other policy value is sent back unchanged. */
export function IdeaLimitsPanel() {
  const qc = useQueryClient();
  const q = useApprovalPolicy();
  const view = q.data?.data ?? null;
  const policy = (view?.policy ?? null) as Policy | null;
  const [perDay, setPerDay] = useState('5');
  const [score, setScore] = useState('60');
  const [rr, setRr] = useState('3');
  const [room, setRoom] = useState('50');
  const roomPct = () => String(Math.round(Number(stored('minStopRoomFraction', '0.5')) * 100));
  const stored = (k: string, d: string) => String(policy?.intake?.[k] ?? d);
  useEffect(() => {
    if (!policy) return;
    setPerDay(stored('maxIdeasPerDay', '5'));
    setScore(String(Number(stored('minScore', '60'))));
    setRr(String(Number(stored('minRiskReward', '3'))));
    setRoom(roomPct());
  }, [view?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  const valid = /^\d+$/.test(perDay) && Number(perDay) <= 100 && /^\d+(\.\d+)?$/.test(score) && Number(score) <= 100
    && /^\d+(\.\d+)?$/.test(rr) && Number(rr) <= 20 && /^\d+$/.test(room) && Number(room) <= 99;
  const changed = !!policy && (perDay !== stored('maxIdeasPerDay', '5') || Number(score) !== Number(stored('minScore', '60'))
    || Number(rr) !== Number(stored('minRiskReward', '3')) || room !== roomPct());
  const save = useMutation({
    mutationFn: () => {
      const next: Policy = {
        ...policy,
        intake: { ...(policy!.intake ?? {}), maxIdeasPerDay: Number(perDay), minScore: score, minRiskReward: rr,
          minStopRoomFraction: String(Number(room) / 100) },
      };
      return updatePolicy(next, 'Trade idea limits changed in Settings.', view!.version);
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['approvals', 'policy'] });
      toast({ tone: 'success', title: 'Trade idea limits saved', description: 'New ideas use these limits.' });
    },
    onError: (e) => toast({ tone: 'error', title: 'Not saved', description: describeError(e).description }),
  });
  return (
    <SettingRow
      title="Which trade ideas reach you"
      description="Ideas that miss these limits are never sent for approval. The day runs midnight to midnight UTC; an idea sent to both accounts counts once. When more ideas qualify at the same time, the highest scores go first."
    >
      {q.isLoading && <span className="text-xs text-neutral">Loading…</span>}
      {q.isError && <span className="text-xs text-down-text">Policy unavailable: {describeError(q.error).description}</span>}
      {policy && (
        <div className="flex flex-col gap-3">
          <label className="flex flex-col gap-1 text-xs">
            <span>Most ideas a day (0 = no limit)</span>
            <input className="field num h-8 w-24 text-xs" inputMode="numeric" value={perDay} onChange={(e) => setPerDay(e.target.value.trim())} />
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span>Score must be above (0-100, AURUM's evidence score, not a win chance)</span>
            <input className="field num h-8 w-24 text-xs" inputMode="decimal" value={score} onChange={(e) => setScore(e.target.value.trim())} />
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span>Lowest reward-to-risk, 1 : (also checked when you approve; 0 = off)</span>
            <input className="field num h-8 w-24 text-xs" inputMode="decimal" value={rr} onChange={(e) => setRr(e.target.value.trim())} />
          </label>
          <label className="flex flex-col gap-1 text-xs">
            <span>Room left before the stop-loss when the idea arrives, % of the stop distance (0 = off)</span>
            <input className="field num h-8 w-24 text-xs" inputMode="numeric" value={room} onChange={(e) => setRoom(e.target.value.trim())} />
            <span className="text-neutral">An idea whose price is already past the entry and close to the stop is held back until the price moves away again.</span>
          </label>
          <div className="flex items-center gap-2">
            <Button size="sm" disabled={!changed || !valid} loading={save.isPending} onClick={() => save.mutate()}>Save</Button>
            {!valid && <span className="text-xs text-down-text">Check the numbers.</span>}
            <span className="text-xs text-neutral">Policy version {view?.version}</span>
          </div>
        </div>
      )}
    </SettingRow>
  );
}
