import { AlertTriangle, Info, OctagonX } from 'lucide-react';
import { Field } from '@/components/approvals/ApprovalBits';
import { formatNumber } from '@/utils/format';
import { deadTradeReason, priceDigits } from '@/utils/approvals';
import { cn } from '@/utils/cn';
import type { ApprovalPrice } from '@/types/approvals';

const SOURCE_LABEL: Record<string, string> = {
  broker_live: 'live from the broker',
  'module_01.market_ticks': 'stored price feed',
  'module_01.m5_candle': 'last stored candle',
};

function sourceLabel(s: string | null): string {
  if (!s) return 'unknown source';
  if (s.startsWith('backup.')) return 'backup price feed';
  return SOURCE_LABEL[s] ?? s;
}

function distance(value: number | null, pips: number | null, unit: string, digits: number): string {
  if (value === null || value === undefined) return '—';
  if (pips !== null && pips !== undefined) return `${Number(pips).toFixed(1)} ${unit}`;
  return formatNumber(Number(value), digits);
}

/**
 * The current price next to the trade levels. Distances are positive while the price is still on the right side:
 * to the entry = how far the price still has to come for the limit order to fill; to the stop-loss and take-profit =
 * how much room is left before each is reached. A BUY is judged on the ask and a SELL on the bid, like Module 09.
 */
export function LivePrice({ price, loading, compact }: { price: ApprovalPrice | null | undefined; loading?: boolean; compact?: boolean }) {
  if (!price) {
    return <p className="text-sm text-ink-muted">{loading ? 'Loading the current price…' : 'The current price is not available right now.'}</p>;
  }
  const d = priceDigits(price.symbol);
  const dead = deadTradeReason(price);
  const sideWord = price.priceSide === 'ask' ? 'Ask (a BUY fills here)' : 'Bid (a SELL fills here)';
  const neg = (v: number | null) => v !== null && v !== undefined && Number(v) <= 0;
  return (
    <div className="flex flex-col gap-2" data-testid="live-price">
      {price.price === null ? (
        <p className="text-sm text-ink-muted">No current price for {price.symbol}. Approval stays possible only once a fresh price arrives.</p>
      ) : (
        <dl className={cn(compact && 'rounded-md border border-line bg-base-card px-3 py-1')}>
          <Field label={sideWord} strong>
            {formatNumber(Number(price.price), d)}
          </Field>
          {!compact && (
            <Field label="Bid / ask">
              {formatNumber(Number(price.bid), d)} / {formatNumber(Number(price.ask), d)}
            </Field>
          )}
          <Field label="To the entry">
            <span className={cn(neg(price.toEntry) && 'text-warn')}>{distance(price.toEntry, price.toEntryPips, price.pipUnit, d)}</span>
          </Field>
          <Field label="To the stop-loss">
            <span className={cn(neg(price.toStop) && 'text-down-text')}>{distance(price.toStop, price.toStopPips, price.pipUnit, d)}</span>
          </Field>
          <Field label="To the take-profit">
            <span className={cn(neg(price.toTarget) && 'text-down-text')}>{distance(price.toTarget, price.toTargetPips, price.pipUnit, d)}</span>
          </Field>
          <Field label="Price age">
            <span className={cn(!price.fresh && 'text-warn')}>
              {price.ageSeconds ?? '—'} s · {sourceLabel(price.source)}
            </span>
          </Field>
        </dl>
      )}
      {dead ? (
        <div role="alert" className="flex gap-2 rounded-md border border-down/40 bg-down-faint px-3 py-2 text-sm text-down-text">
          <OctagonX className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
          <span>
            {dead} This trade can no longer be approved{price.status === 'PENDING' || price.status === 'UNDER_REVIEW' ? '; AURUM closes it on its next check.' : '.'}
          </span>
        </div>
      ) : price.state === 'stale' ? (
        <div className="flex gap-2 rounded-md border border-warn/40 bg-warn-faint px-3 py-2 text-xs text-warn">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          The price is older than {price.maxAgeSeconds} s, so it cannot be relied on. Approval is refused until a fresh price arrives.
        </div>
      ) : price.state === 'through_entry' ? (
        <div className="flex gap-2 rounded-md border border-line bg-base-card px-3 py-2 text-xs text-ink-muted">
          <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
          The price is already past the entry. A limit order cannot rest there, so Module 09 waits for the price to come back.
        </div>
      ) : null}
    </div>
  );
}
