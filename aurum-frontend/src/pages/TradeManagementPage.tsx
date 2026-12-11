import { useState } from 'react';
import { Lock } from 'lucide-react';
import { differenceInMinutes } from 'date-fns';
import { PageHeader } from '@/components/common/PageHeader';
import { Card } from '@/components/common/Card';
import { SegmentedControl } from '@/components/common/SegmentedControl';
import { DataTable, type Column } from '@/components/common/DataTable';
import { DataSourceBadge } from '@/components/common/DataSourceBadge';
import { EmptyState } from '@/components/common/EmptyState';
import { QueryState } from '@/components/common/QueryState';
import { Badge } from '@/components/common/Badge';
import { PositionManagement } from '@/components/approvals/PositionManagement';
import { Select } from '@/components/common/Select';
import { useAccounts, useDailyHistory, useOpenTrades, useTradeHistory } from '@/hooks/queries';
import { formatCurrency, formatDateTime, formatDuration, formatNumber, PLACEHOLDER } from '@/utils/format';
import type { DailyHistoryDay, DayTotals, Position } from '@/types/trading';

type Tab = 'open' | 'pending' | 'closed' | 'daily';
const ALL = 'all';

/** A currency amount; falls back to a plain number when the account currency is not an ISO code. */
function money(v: number | null | undefined, currency?: string | null): string {
  try {
    return formatCurrency(v, currency || 'USD');
  } catch {
    return v == null ? PLACEHOLDER : `${formatNumber(v, 2)} ${currency ?? ''}`.trim();
  }
}

const pnlClass = (v: number | null | undefined) => ((v ?? 0) >= 0 ? 'num text-up' : 'num text-down-text');

interface DayRow extends DayTotals {
  key: string;
  day: string;
  label: string;
  currency: string | null;
  combined: boolean;
}

/** Each merged day: one row per account, then the combined total per currency. */
function dayRows(days: DailyHistoryDay[]): DayRow[] {
  return days.flatMap((d) => [
    ...d.accounts.map((a) => ({ ...a, key: `${d.day}-${a.login}`, day: d.day, label: `Account ${a.login}`, combined: false })),
    ...d.combined.map((c) => ({
      ...c,
      key: `${d.day}-all-${c.currency ?? ''}`,
      day: d.day,
      label: `All accounts (${c.accounts.length})`,
      combined: true,
    })),
  ]);
}

const dayColumns: Column<DayRow>[] = [
  { key: 'day', header: 'Trading day', cell: (r) => <span className="num">{r.day}</span> },
  {
    key: 'acct',
    header: 'Account',
    cell: (r) => (r.combined ? <Badge tone="neutral">{r.label}</Badge> : <span className="num text-ink">{r.label}</span>),
  },
  { key: 'trades', header: 'Trades', align: 'right', cell: (r) => <span className="num">{r.trades}</span> },
  { key: 'wins', header: 'Wins', align: 'right', cell: (r) => <span className="num">{r.wins}</span> },
  { key: 'losses', header: 'Losses', align: 'right', cell: (r) => <span className="num">{r.losses}</span> },
  {
    key: 'pnl',
    header: 'Net P/L',
    align: 'right',
    cell: (r) => <span className={`${pnlClass(r.pnl)}${r.combined ? ' font-semibold' : ''}`}>{money(r.pnl, r.currency)}</span>,
  },
];

function columns(kind: Tab, withAccount = false): Column<Position>[] {
  const price = (v: number | null | undefined) => <span className="num">{v == null ? PLACEHOLDER : formatNumber(v, 5)}</span>;
  const base: Column<Position>[] = [
    ...(withAccount ? [{ key: 'account', header: 'Account', sortValue: (r: Position) => r.account ?? '', cell: (r: Position) => <span className="num">{r.account ?? PLACEHOLDER}</span> }] : []),
    { key: 'ticket', header: 'Ticket', cell: (r) => <span className="num text-neutral">{r.ticket}</span> },
    { key: 'inst', header: 'Instrument', sortValue: (r) => r.instrument, cell: (r) => <span className="num font-semibold text-ink">{r.instrument}</span> },
    { key: 'side', header: 'Side', cell: (r) => <Badge tone={r.side === 'buy' ? 'up' : 'down'}>{r.side}</Badge> },
    { key: 'vol', header: 'Volume', align: 'right', sortValue: (r) => r.volume, cell: (r) => <span className="num">{r.volume.toFixed(2)}</span> },
    { key: 'entry', header: 'Entry', align: 'right', cell: (r) => price(r.entryPrice) },
    { key: 'sl', header: 'Stop loss', align: 'right', cell: (r) => price(r.stopLoss) },
    { key: 'tp', header: 'Take profit', align: 'right', cell: (r) => price(r.takeProfit) },
  ];
  if (kind === 'closed')
    return [
      ...base,
      { key: 'close', header: 'Close', align: 'right', cell: (r) => price(r.closePrice) },
      {
        key: 'pnl',
        header: 'Realised P/L',
        align: 'right',
        sortValue: (r) => r.realisedPnl ?? null,
        cell: (r) => <span className={pnlClass(r.realisedPnl)}>{withAccount ? money(r.realisedPnl, r.currency) : formatCurrency(r.realisedPnl)}</span>,
      },
      { key: 'closed', header: 'Closed (UTC)', cell: (r) => <span className="num text-xs text-ink-muted">{formatDateTime(r.closedAt ?? null)}</span> },
    ];
  return [
    ...base,
    ...(kind === 'open'
      ? [
          { key: 'cur', header: 'Current', align: 'right' as const, cell: (r: Position) => price(r.currentPrice) },
          {
            key: 'pnl',
            header: 'Floating P/L',
            align: 'right' as const,
            sortValue: (r: Position) => r.floatingPnl,
            cell: (r: Position) => <span className={pnlClass(r.floatingPnl)}>{withAccount ? money(r.floatingPnl, r.currency) : formatCurrency(r.floatingPnl)}</span>,
          },
        ]
      : [
          {
            key: 'type',
            header: 'Order type',
            cell: (r: Position) => <span className="text-xs text-ink-muted">{r.orderType ? r.orderType.replace(/_/g, ' ') : PLACEHOLDER}</span>,
          },
          { key: 'cur', header: 'Market', align: 'right' as const, cell: (r: Position) => price(r.currentPrice) },
        ]),
    {
      key: 'dur',
      header: 'Duration',
      align: 'right',
      sortValue: (r) => r.openedAt,
      cell: (r) => <span className="num text-ink-muted">{formatDuration(differenceInMinutes(new Date(), new Date(r.openedAt)) * 60_000)}</span>,
    },
  ];
}

export default function TradeManagementPage() {
  const [tab, setTab] = useState<Tab>('open');
  const [account, setAccount] = useState('');
  const accounts = useAccounts();
  const items = accounts.data?.data.items ?? [];
  const login = account || undefined;
  const open = useOpenTrades(login);
  const history = useTradeHistory(login);
  const daily = useDailyHistory(tab === 'daily');
  const all = account === ALL;
  const q = tab === 'closed' ? history : open;
  const rows = (q.data?.data ?? []).filter((p) => (tab === 'open' ? p.kind === 'position' : tab === 'pending' ? p.kind === 'pending' : true));
  const current = accounts.data?.data.current;
  const accountOptions = [
    { value: '', label: current ? `My account (${current})` : 'My account' },
    ...(items.length > 1 ? [{ value: ALL, label: 'All accounts (combined)' }] : []),
    ...items.map((a) => ({ value: a.login, label: `Account ${a.login}${a.currency ? ` · ${a.currency}` : ''}` })),
  ];
  const shown = tab === 'daily' ? daily : q;

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        eyebrow="Trading"
        title="Trade Management"
        description="Positions, pending orders and history reported by the backend from each MT5 account, and the bot's combined history."
        actions={<DataSourceBadge source={shown.data?.source} fetchedAt={shown.data?.fetchedAt} />}
      />
      <div className="flex items-center gap-2 rounded-card border border-line bg-base-card px-4 py-3 text-xs text-ink-muted">
        <Lock className="h-4 w-4 shrink-0 text-neutral" aria-hidden />
        AURUM never places or changes orders by itself. Position changes are requests that a person approves below; approved changes are handed to Module 09 (the
        execution module), which checks them again before acting.
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <SegmentedControl
          label="Trade view"
          value={tab}
          onChange={setTab}
          options={[
            { value: 'open', label: 'Open positions' },
            { value: 'pending', label: 'Pending orders' },
            { value: 'closed', label: 'Closed trades / history' },
            { value: 'daily', label: 'Daily merged history' },
          ]}
        />
        {tab !== 'daily' && items.length > 0 && (
          <Select label="MT5 account" value={account} onChange={setAccount} options={accountOptions} className="min-w-[14rem]" />
        )}
      </div>
      <Card>
        {tab === 'daily' ? (
          <QueryState query={daily}>
            {(res) => (
              <div className="flex flex-col gap-3">
                <p className="text-xs text-ink-muted">
                  At the end of each trading day (midnight {res.data.timezone}) every account&apos;s closed trades are merged into the bot&apos;s overall history. Each
                  trade keeps its account; combined totals are per currency. Today&apos;s trades are in the live views until the day is over.
                </p>
                <DataTable
                  caption="daily merged history"
                  columns={dayColumns}
                  rows={dayRows(res.data.days)}
                  rowKey={(r) => r.key}
                  empty={<EmptyState title="No merged days yet" description="The first merge runs after the current trading day ends." />}
                />
              </div>
            )}
          </QueryState>
        ) : (
          <QueryState query={q}>
            {() => (
              <DataTable
                caption={tab}
                columns={columns(tab, all)}
                rows={rows}
                rowKey={(r) => `${r.account ?? ''}-${r.kind}-${r.ticket}`}
                empty={
                  <EmptyState
                    title={tab === 'open' ? 'No open positions' : tab === 'pending' ? 'No pending orders' : 'No trade history'}
                    description={q.data?.source === 'demo' ? 'Account data is never simulated. Connect the backend to see MT5 positions.' : undefined}
                  />
                }
              />
            )}
          </QueryState>
        )}
      </Card>
      <PositionManagement />
    </div>
  );
}
