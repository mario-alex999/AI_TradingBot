import { useEffect, useState } from 'react';
import { AlertTriangle, OctagonX, Play, ShieldCheck } from 'lucide-react';
import { Card, CardBody, CardHeader } from '@/components/common/Card';
import { MetricCard } from '@/components/common/MetricCard';
import { DataTable, type Column } from '@/components/common/DataTable';
import { EmptyState } from '@/components/common/EmptyState';
import { QueryState } from '@/components/common/QueryState';
import { Button } from '@/components/common/Button';
import { Badge, type Tone } from '@/components/common/Badge';
import { Drawer } from '@/components/common/Drawer';
import { Select } from '@/components/common/Select';
import { Field, Modal } from '@/components/approvals/ApprovalBits';
import { ReasonDialog } from '@/components/orchestration/OrchBits';
import { canServer, useAuthStore } from '@/stores/authStore';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';
import { formatDateTime, formatNumber, formatPercent } from '@/utils/format';
import {
  useCancelRequest,
  useDiscrepancies,
  useExecOverview,
  useExecRequest,
  useExecRequests,
  useResetKillSwitch,
  useResolveDiscrepancy,
  useResolveRequest,
  useRunExecution,
  useSetKillSwitch,
} from '@/hooks/useExecution';
import {
  RESOLVE_OUTCOMES,
  type BrokerPosition,
  type Discrepancy,
  type ExecAccount,
  type ExecRequest,
  type ExecState,
  type ExecutionMode,
  type Protection,
} from '@/types/execution';

const useCan = (perm: string) => canServer(useAuthStore((s) => s.user), perm);
const when = (iso: string | null | undefined) => <span className="num text-xs text-ink-muted">{iso ? formatDateTime(iso) : '—'}</span>;
const num = (v: string | null | undefined) => (v == null || v === '' ? '—' : String(Number(v)));
const money = (v: string | null | undefined, ccy = '') => (v == null ? '—' : `${formatNumber(Number(v), 2)}${ccy ? ` ${ccy}` : ''}`);

// ---- badges ---------------------------------------------------------------------------------------------------------------
const STATE_TONE: Record<ExecState, Tone> = {
  RECEIVED: 'neutral',
  WAITING: 'gold',
  DRY_RUN_READY: 'info',
  SUBMITTING: 'info',
  PLACED: 'gold',
  UNKNOWN: 'warn',
  MANUAL_REVIEW: 'down',
  FILLED: 'up',
  PARTIALLY_FILLED: 'up',
  ACCEPTED: 'up',
  MODIFIED: 'up',
  CLOSED: 'up',
  CANCELLED: 'neutral',
  REJECTED: 'down',
  EXPIRED: 'neutral',
  FAILED: 'down',
};
const STATE_LABEL: Record<ExecState, string> = {
  RECEIVED: 'Received',
  WAITING: 'Waiting',
  DRY_RUN_READY: 'Dry run: would send',
  SUBMITTING: 'Sending',
  PLACED: 'Limit order waiting',
  UNKNOWN: 'Outcome unknown',
  MANUAL_REVIEW: 'Needs review',
  FILLED: 'Filled',
  PARTIALLY_FILLED: 'Partly filled',
  ACCEPTED: 'Accepted',
  MODIFIED: 'Modified',
  CLOSED: 'Closed',
  CANCELLED: 'Cancelled',
  REJECTED: 'Rejected',
  EXPIRED: 'Expired',
  FAILED: 'Failed',
};

export function ExecStateBadge({ status }: { status: ExecState }) {
  return <Badge tone={STATE_TONE[status] ?? 'neutral'}>{STATE_LABEL[status] ?? status}</Badge>;
}

const MODE_TEXT: Record<ExecutionMode, { tone: Tone; label: string; detail: string }> = {
  off: { tone: 'neutral', label: 'Switched off', detail: 'EXECUTION_MODE=off: approved trades wait in the Module 07 queue and nothing is sent.' },
  dry_run: { tone: 'info', label: 'Dry run', detail: 'EXECUTION_MODE=dry_run: every check runs against the live demo account, but no order is sent.' },
  demo: {
    tone: 'gold',
    label: 'Demo trading',
    detail: 'EXECUTION_MODE=demo: approved trades that pass every check are placed on the allowed DEMO account as limit orders at the approved entry.',
  },
};

export function ModeBadge({ mode }: { mode: ExecutionMode }) {
  const m = MODE_TEXT[mode] ?? MODE_TEXT.off;
  return <Badge tone={m.tone}>{m.label}</Badge>;
}

// ---- overview ---------------------------------------------------------------------------------------------------------------
function AccountCard({ account }: { account: ExecAccount }) {
  if (!account.connected) {
    return (
      <Card>
        <CardHeader title="Demo account" subtitle="Read live from the broker on every refresh. AURUM never shows a stored or invented balance." />
        <CardBody className="text-sm text-ink-muted">Not connected: {account.detail}</CardBody>
      </Card>
    );
  }
  const ccy = account.currency;
  return (
    <Card>
      <CardHeader
        title="Demo account"
        subtitle={`${account.broker} · ${account.server} · via ${account.adapter}`}
        actions={
          <div className="flex items-center gap-2">
            <Badge tone={account.environment === 'DEMO' ? 'gold' : 'down'}>{account.environment}</Badge>
            <Badge tone={account.allowed ? 'up' : 'warn'}>{account.allowed ? 'Allowed for execution' : 'Not on the allow list'}</Badge>
          </div>
        }
      />
      <CardBody>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
          <MetricCard label="Account" value={<span className="num">{account.account}</span>} info="Only the last three digits are shown." />
          <MetricCard label="Balance" value={<span className="num">{money(account.balance, ccy)}</span>} />
          <MetricCard label="Equity" value={<span className="num">{money(account.equity, ccy)}</span>} />
          <MetricCard label="Free margin" value={<span className="num">{money(account.freeMargin, ccy)}</span>} />
          <MetricCard label="Margin level" value={<span className="num">{account.marginLevel == null ? '—' : formatPercent(Number(account.marginLevel), 0)}</span>} />
          <MetricCard label="Leverage" value={<span className="num">1:{account.leverage}</span>} hint={account.marginMode} />
        </div>
        {account.investorMode && (
          <p className="mt-3 text-xs text-warn">
            The broker connection uses the investor (read-only) password, so the broker will refuse every order. Module 09 needs the demo account&apos;s
            trading password in MetaApi to place demo orders.
          </p>
        )}
      </CardBody>
    </Card>
  );
}

export function OverviewPanel({ onOpen }: { onOpen: (id: string) => void }) {
  const q = useExecOverview();
  const run = useRunExecution();
  const canOperate = useCan('orchestration:operate');
  return (
    <QueryState query={q} isEmpty={(d) => !d.data} empty={<EmptyState title="No execution data" description="The Module 09 backend did not return an overview." />}>
      {() => {
        const o = q.data?.data;
        if (!o) return null;
        const s = o.statistics;
        const mode = MODE_TEXT[o.health.mode] ?? MODE_TEXT.off;
        return (
          <div className="flex flex-col gap-5">
            {o.protection.active.map((p) => (
              <div key={p.id} role="alert" className="rounded-md border border-down/40 bg-down-faint p-3 text-sm text-down-text">
                <OctagonX className="mr-2 inline h-4 w-4" aria-hidden />
                Kill switch on ({p.scope}
                {p.target ? ` ${p.target}` : ''}) by {p.setBy}: {p.reason}. New orders are held; open positions are not touched.
              </div>
            ))}
            {o.health.problems.map((m) => (
              <div key={m} role="alert" className="rounded-md border border-warn/40 bg-base-raised p-3 text-sm text-warn">
                <AlertTriangle className="mr-2 inline h-4 w-4" aria-hidden />
                {m}
              </div>
            ))}
            <Card>
              <CardHeader
                icon={<ShieldCheck className="h-4 w-4" />}
                title="Execution mode"
                subtitle={mode.detail}
                actions={
                  canOperate && (
                    <Button
                      size="sm"
                      icon={<Play className="h-3.5 w-3.5" aria-hidden />}
                      loading={run.isPending}
                      onClick={() =>
                        run.mutate(undefined, {
                          onSuccess: () => toast({ tone: 'success', title: 'Execution pass finished', description: 'The same checks as the worker ran; see the monitor for results.' }),
                          onError: (e) => toast({ tone: 'error', title: 'Could not run', description: describeError(e).description }),
                        })
                      }
                    >
                      Run checks now
                    </Button>
                  )
                }
              />
              <CardBody className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
                <ModeBadge mode={o.health.mode} /> <Badge tone="gold">DEMO only</Badge> <Badge tone="neutral">Live trading disabled</Badge>
                <span>Module {o.health.moduleVersion} · {o.health.detail}</span>
              </CardBody>
            </Card>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
              <MetricCard label="Executed today" value={<span className="num">{s.executedToday}</span>} />
              <MetricCard label="Failed today" value={<span className="num">{s.failedToday}</span>} tone={s.failedToday ? 'down' : 'flat'} />
              <MetricCard label="Fill rate (30 d)" value={<span className="num">{s.fillRate == null ? '—' : formatPercent(s.fillRate * 100, 0)}</span>} info="Filled or partly filled, out of everything sent to the broker." />
              <MetricCard label="Unknown outcomes" value={<span className="num">{s.unknownOutcomes}</span>} tone={s.unknownOutcomes ? 'down' : 'flat'} info="Sent, but the broker's answer was lost. Never re-sent: reconciled against the account, then reviewed by a person." />
              <MetricCard label="Discrepancies" value={<span className="num">{s.openDiscrepancies}</span>} tone={s.openDiscrepancies ? 'down' : 'flat'} />
              <MetricCard label="Avg broker latency" value={<span className="num">{s.averageLatencyMs == null ? '—' : `${formatNumber(s.averageLatencyMs, 0)} ms`}</span>} />
            </div>
            <AccountCard account={o.account} />
            <RecentRequests onOpen={onOpen} />
          </div>
        );
      }}
    </QueryState>
  );
}

function RecentRequests({ onOpen }: { onOpen: (id: string) => void }) {
  const q = useExecRequests({ limit: 10 });
  return (
    <Card>
      <CardHeader title="Recent execution requests" subtitle="Approved trades and position changes handed over by Module 07." />
      <RequestTable rows={q.data?.data?.items ?? []} onOpen={onOpen} />
    </Card>
  );
}

// ---- monitor ----------------------------------------------------------------------------------------------------------------
function RequestTable({ rows, onOpen }: { rows: ExecRequest[]; onOpen: (id: string) => void }) {
  const cols: Column<ExecRequest>[] = [
    { key: 'at', header: 'Received', sortValue: (r) => r.firstSeenAt, cell: (r) => when(r.firstSeenAt) },
    { key: 'sym', header: 'Instrument', sortValue: (r) => r.symbol, cell: (r) => <span className="font-medium text-ink">{r.symbol ?? '—'}</span> },
    { key: 'act', header: 'Action', cell: (r) => <span className="text-ink-muted">{r.action.replace(/_/g, ' ')}</span> },
    { key: 'vol', header: 'Volume', align: 'right', cell: (r) => <span className="num">{num(r.executedVolume ?? r.volume)}</span> },
    { key: 'lim', header: 'Limit', align: 'right', cell: (r) => <span className="num">{r.kind === 'trade' ? num(r.requestedPrice) : '—'}</span> },
    { key: 'px', header: 'Fill', align: 'right', cell: (r) => <span className="num">{num(r.fillPrice)}</span> },
    { key: 'st', header: 'Status', sortValue: (r) => r.status, cell: (r) => <ExecStateBadge status={r.status} /> },
    { key: 'msg', header: 'Detail', cell: (r) => <span className="line-clamp-1 max-w-[28ch] text-xs text-ink-muted">{r.message ?? ''}</span> },
  ];
  return (
    <DataTable
      columns={cols}
      rows={rows}
      rowKey={(r) => r.executionRequestId}
      onRowClick={(r) => onOpen(r.executionRequestId)}
      rowLabel={(r) => `Open execution ${r.executionRequestId.slice(0, 8)}`}
      empty={<EmptyState compact title="No execution requests" description="Approved trades appear here once Module 09 picks them up from Module 07." />}
      initialSort={{ key: 'at', dir: 'desc' }}
    />
  );
}

const STATUS_FILTERS = [
  { value: '', label: 'All statuses' },
  ...(Object.keys(STATE_LABEL) as ExecState[]).map((s) => ({ value: s, label: STATE_LABEL[s] })),
];

export function MonitorPanel({ onOpen }: { onOpen: (id: string) => void }) {
  const [status, setStatus] = useState('');
  const [kind, setKind] = useState('');
  const [symbol, setSymbol] = useState('');
  const q = useExecRequests({ status: status || undefined, kind: kind || undefined, symbol: symbol.trim() || undefined, limit: 200 });
  return (
    <Card>
      <CardHeader
        title="Execution monitor"
        subtitle="Every request with its state. Click a row for the checks, the state history and the broker's answer."
        actions={
          <div className="flex flex-wrap items-end gap-2">
            <Select label="Status" hideLabel value={status} onChange={setStatus} options={STATUS_FILTERS} />
            <Select
              label="Kind"
              hideLabel
              value={kind}
              onChange={setKind}
              options={[
                { value: '', label: 'Trades and changes' },
                { value: 'trade', label: 'New trades' },
                { value: 'management', label: 'Position changes' },
              ]}
            />
            <input className="field w-28 text-sm" aria-label="Instrument" placeholder="Instrument" value={symbol} onChange={(e) => setSymbol(e.target.value)} />
          </div>
        }
      />
      <QueryState query={q} isEmpty={() => false}>
        {() => <RequestTable rows={q.data?.data?.items ?? []} onOpen={onOpen} />}
      </QueryState>
    </Card>
  );
}

// ---- positions --------------------------------------------------------------------------------------------------------------
export function PositionsPanel() {
  const q = useExecOverview();
  const acct = q.data?.data?.account;
  const cols: Column<BrokerPosition>[] = [
    { key: 'id', header: 'Position', cell: (p) => <span className="num text-xs">{p.positionId}</span> },
    { key: 'sym', header: 'Instrument', sortValue: (p) => p.symbol, cell: (p) => <span className="font-medium text-ink">{p.symbol}</span> },
    { key: 'side', header: 'Side', cell: (p) => <Badge tone={p.side === 'BUY' ? 'up' : 'down'}>{p.side}</Badge> },
    { key: 'vol', header: 'Volume', align: 'right', cell: (p) => <span className="num">{num(p.volume)}</span> },
    { key: 'open', header: 'Open', align: 'right', cell: (p) => <span className="num">{num(p.openPrice)}</span> },
    { key: 'sl', header: 'Stop', align: 'right', cell: (p) => <span className={p.stopLoss ? 'num' : 'num text-down-text'}>{p.stopLoss ? num(p.stopLoss) : 'none'}</span> },
    { key: 'tp', header: 'Target', align: 'right', cell: (p) => <span className="num">{num(p.takeProfit)}</span> },
    { key: 'pl', header: 'P/L', align: 'right', sortValue: (p) => Number(p.profit ?? 0), cell: (p) => (
      <span className={Number(p.profit ?? 0) >= 0 ? 'num text-up' : 'num text-down-text'}>{money(p.profit)}</span>
    ) },
    { key: 'src', header: 'Opened by', cell: (p) => <Badge tone={p.aurum ? 'gold' : 'neutral'}>{p.aurum ? 'AURUM' : 'Manual / other'}</Badge> },
  ];
  return (
    <div className="flex flex-col gap-5">
      <Card>
        <CardHeader
          title="Open positions at the broker"
          subtitle="Read live from the demo account. Change or close a position from Trade Approvals: each change is approved by a person and re-checked by Module 09 before it is sent."
        />
        <QueryState query={q} isEmpty={() => false}>
          {() =>
            acct && !acct.connected ? (
              <CardBody className="text-sm text-ink-muted">Not connected: {acct.detail}</CardBody>
            ) : (
              <DataTable columns={cols} rows={acct?.connected ? acct.positions : []} rowKey={(p) => p.positionId} empty={<EmptyState compact title="No open positions" />} />
            )
          }
        </QueryState>
      </Card>
      <Card>
        <CardHeader
          title="Pending orders"
          subtitle="Every approved trade waits here as a limit order at its approved entry until it fills or AURUM cancels it. Orders not marked AURUM were placed outside AURUM."
        />
        <DataTable
          columns={[
            { key: 'id', header: 'Order', cell: (o) => <span className="num text-xs">{o.orderId}</span> },
            { key: 'by', header: 'Placed by', cell: (o) => <Badge tone={o.clientId?.startsWith('AU') ? 'gold' : 'neutral'}>{o.clientId?.startsWith('AU') ? 'AURUM' : 'Manual / other'}</Badge> },
            { key: 'sym', header: 'Instrument', cell: (o) => o.symbol },
            { key: 't', header: 'Type', cell: (o) => <span className="text-xs text-ink-muted">{o.orderType.replace('ORDER_TYPE_', '')}</span> },
            { key: 'v', header: 'Volume', align: 'right', cell: (o) => <span className="num">{num(o.volume)}</span> },
            { key: 'p', header: 'Price', align: 'right', cell: (o) => <span className="num">{num(o.openPrice)}</span> },
            { key: 'sl', header: 'Stop', align: 'right', cell: (o) => <span className="num">{num(o.stopLoss)}</span> },
            { key: 'tp', header: 'Target', align: 'right', cell: (o) => <span className="num">{num(o.takeProfit)}</span> },
          ]}
          rows={acct?.connected ? acct.pendingOrders : []}
          rowKey={(o) => o.orderId}
          empty={<EmptyState compact title="No pending orders" />}
        />
      </Card>
    </div>
  );
}

// ---- reconciliation ---------------------------------------------------------------------------------------------------------
const SEV_TONE: Record<Discrepancy['severity'], Tone> = { info: 'info', warning: 'warn', critical: 'down' };

export function ReconciliationPanel({ onOpen }: { onOpen: (id: string) => void }) {
  const [showResolved, setShowResolved] = useState(false);
  const q = useDiscrepancies(showResolved);
  const review = useExecRequests({ status: 'MANUAL_REVIEW', limit: 50 });
  const unknown = useExecRequests({ status: 'UNKNOWN', limit: 50 });
  const resolve = useResolveDiscrepancy();
  const canResolve = useCan('execution:resolve');
  const [target, setTarget] = useState<Discrepancy | null>(null);
  const stuck = [...(review.data?.data?.items ?? []), ...(unknown.data?.data?.items ?? [])];
  const cols: Column<Discrepancy>[] = [
    { key: 'sev', header: 'Severity', cell: (d) => <Badge tone={SEV_TONE[d.severity]}>{d.severity}</Badge> },
    { key: 'kind', header: 'What', cell: (d) => <span className="text-ink">{d.kind.replace(/_/g, ' ')}</span> },
    { key: 'det', header: 'Detail', cell: (d) => <span className="text-xs text-ink-muted">{d.detail}</span> },
    { key: 'seen', header: 'Last seen', sortValue: (d) => d.lastSeenAt, cell: (d) => when(d.lastSeenAt) },
    { key: 'res', header: '', align: 'right', cell: (d) =>
      d.resolved ? (
        <span className="text-xs text-ink-muted">Resolved by {d.resolvedBy}</span>
      ) : canResolve ? (
        <Button size="sm" variant="ghost" onClick={() => setTarget(d)}>Resolve</Button>
      ) : null },
  ];
  return (
    <div className="flex flex-col gap-5">
      <Card>
        <CardHeader
          title="Outcomes to settle"
          subtitle="Orders whose broker answer was lost. Module 09 never sends them again: it searches the account for them, and after a few minutes hands them to a person."
        />
        <RequestTable rows={stuck} onOpen={onOpen} />
      </Card>
      <Card>
        <CardHeader
          title="Account discrepancies"
          subtitle="Differences between what AURUM recorded and what the broker shows. Module 09 reports them; it never trades to fix one."
          actions={
            <label className="flex items-center gap-2 text-xs text-ink-muted">
              <input type="checkbox" checked={showResolved} onChange={(e) => setShowResolved(e.target.checked)} /> Show resolved
            </label>
          }
        />
        <QueryState query={q} isEmpty={() => false}>
          {() => (
            <DataTable columns={cols} rows={q.data?.data?.items ?? []} rowKey={(d) => String(d.id)} empty={<EmptyState compact title="No discrepancies" description="The demo account matches what AURUM recorded." />} />
          )}
        </QueryState>
      </Card>
      <ReasonDialog
        open={!!target}
        title="Resolve discrepancy"
        description="Say what you checked on the account and why this is settled. Resolving only records your note; it changes nothing at the broker."
        confirmLabel="Resolve"
        pending={resolve.isPending}
        error={resolve.error}
        onClose={() => {
          setTarget(null);
          resolve.reset();
        }}
        onSubmit={(note) =>
          target &&
          resolve.mutate(
            { id: target.id, note },
            { onSuccess: () => { setTarget(null); toast({ tone: 'success', title: 'Discrepancy resolved' }); } },
          )
        }
      />
    </div>
  );
}

// ---- protection -------------------------------------------------------------------------------------------------------------
function KillSwitchDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const set = useSetKillSwitch();
  const [scope, setScope] = useState<'global' | 'account' | 'symbol'>('global');
  const [target, setTarget] = useState('');
  const [reason, setReason] = useState('');
  useEffect(() => {
    if (open) {
      setScope('global');
      setTarget('');
      setReason('');
      set.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const ok = reason.trim().length > 0 && (scope === 'global' || target.trim().length > 0);
  return (
    <Modal open={open} title="Stop execution" onClose={onClose}>
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (!ok) return;
          set.mutate(
            { scope, target: scope === 'global' ? undefined : target.trim(), reason: reason.trim() },
            {
              onSuccess: () => {
                onClose();
                toast({ tone: 'success', title: 'Kill switch on', description: 'New orders are held and waiting limit orders in scope are cancelled. Open positions are not touched.' });
              },
            },
          );
        }}
      >
        <p className="text-sm text-ink-muted">
          Holds every new order and modification in scope, and cancels AURUM&apos;s waiting limit orders in scope at the broker. It does not close or change any
          open position, and closing a position stays possible.
        </p>
        <Select
          label="Scope"
          value={scope}
          onChange={(v) => setScope(v as typeof scope)}
          options={[
            { value: 'global', label: 'Everything' },
            { value: 'account', label: 'One account' },
            { value: 'symbol', label: 'One instrument' },
          ]}
        />
        {scope !== 'global' && (
          <label className="flex flex-col gap-1 text-xs text-ink-muted">
            {scope === 'account' ? 'Account login' : 'Instrument (e.g. XAUUSD)'}
            <input className="field text-sm" value={target} onChange={(e) => setTarget(e.target.value)} required />
          </label>
        )}
        <label className="flex flex-col gap-1 text-xs text-ink-muted" htmlFor="ks-reason">
          Reason (recorded in the audit log)
          <textarea id="ks-reason" className="field min-h-[72px] text-sm" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} required />
        </label>
        {!!set.error && (
          <p role="alert" className="rounded-md border border-down/40 bg-down-faint p-2 text-xs text-down-text">
            {describeError(set.error).description}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" size="sm" onClick={onClose}>Close</Button>
          <Button type="submit" size="sm" variant="danger" loading={set.isPending} disabled={!ok} disabledReason="Give a reason (and a target) first">
            Stop execution
          </Button>
        </div>
      </form>
    </Modal>
  );
}

export function ProtectionPanel() {
  const q = useExecOverview();
  const canProtect = useCan('execution:protect');
  const reset = useResetKillSwitch();
  const [stopping, setStopping] = useState(false);
  const [resetting, setResetting] = useState<Protection | null>(null);
  const p = q.data?.data?.protection;
  const scopeText = (x: Protection) => (x.scope === 'global' ? 'Everything' : `${x.scope}: ${x.target}`);
  return (
    <QueryState query={q} isEmpty={(d) => !d.data} empty={<EmptyState title="No protection data" />}>
      {() =>
        p && (
          <div className="flex flex-col gap-5">
            <Card>
              <CardHeader
                icon={<OctagonX className="h-4 w-4" />}
                title="Kill switch"
                subtitle="Stops new orders and modifications and cancels waiting limit orders. It never closes positions. Every change is recorded with your name and reason."
                actions={
                  canProtect && (
                    <Button size="sm" variant="danger" icon={<OctagonX className="h-3.5 w-3.5" aria-hidden />} onClick={() => setStopping(true)}>
                      Stop execution
                    </Button>
                  )
                }
              />
              <CardBody>
                {p.active.length === 0 ? (
                  <p className="text-sm text-ink-muted">No kill switch is on.</p>
                ) : (
                  <ul className="flex flex-col gap-2">
                    {p.active.map((x) => (
                      <li key={x.id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-down/40 bg-down-faint p-3 text-sm">
                        <span className="text-down-text">
                          <strong>{scopeText(x)}</strong> · {x.reason} · {x.setBy}, {formatDateTime(x.setAt)}
                        </span>
                        {canProtect && (
                          <Button size="sm" variant="ghost" onClick={() => setResetting(x)}>Reset</Button>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
              </CardBody>
            </Card>
            <Card>
              <CardHeader title="Rules Module 09 applies" subtitle="Set on the server (environment variables). Shown here so you can see why a request waits or is refused." />
              <CardBody>
                <dl>
                  <Field label="Environment">DEMO only · live trading disabled</Field>
                  <Field label="Allowed accounts">{p.allowedLogins.length ? p.allowedLogins.map((l) => `•••${l.slice(-3)}`).join(', ') : 'none (no account may trade)'}</Field>
                  {Object.entries(p.limits).map(([k, v]) => (
                    <Field key={k} label={k.replace(/([A-Z])/g, ' $1').toLowerCase()}>{v ?? '—'}</Field>
                  ))}
                  {Object.entries(p.policy).map(([k, v]) => (
                    <Field key={k} label={k.replace(/([A-Z])/g, ' $1').toLowerCase()}>{v}</Field>
                  ))}
                </dl>
              </CardBody>
            </Card>
            <Card>
              <CardHeader title="Kill switch history" />
              <DataTable
                columns={[
                  { key: 's', header: 'Scope', cell: (x: Protection) => scopeText(x) },
                  { key: 'r', header: 'Reason', cell: (x: Protection) => <span className="text-xs text-ink-muted">{x.reason}</span> },
                  { key: 'b', header: 'Set by', cell: (x: Protection) => x.setBy },
                  { key: 'a', header: 'Set', cell: (x: Protection) => when(x.setAt) },
                  { key: 'c', header: 'Reset', cell: (x: Protection) => (x.active ? <Badge tone="down">Active</Badge> : <span className="text-xs text-ink-muted">{x.clearedBy}: {x.clearedReason}</span>) },
                ]}
                rows={p.recent}
                rowKey={(x) => String(x.id)}
                empty={<EmptyState compact title="Never used" />}
              />
            </Card>
            <KillSwitchDialog open={stopping} onClose={() => setStopping(false)} />
            <ReasonDialog
              open={!!resetting}
              title="Reset kill switch"
              description="New orders in this scope will be checked and sent again on the next pass. Say why it is safe to resume."
              confirmLabel="Reset"
              danger
              pending={reset.isPending}
              error={reset.error}
              onClose={() => {
                setResetting(null);
                reset.reset();
              }}
              onSubmit={(reason) =>
                resetting &&
                reset.mutate(
                  { id: resetting.id, reason },
                  { onSuccess: () => { setResetting(null); toast({ tone: 'success', title: 'Kill switch reset' }); } },
                )
              }
            />
          </div>
        )
      }
    </QueryState>
  );
}

// ---- detail drawer ------------------------------------------------------------------------------------------------------------
function ResolveDialog({ id, open, onClose }: { id: string; open: boolean; onClose: () => void }) {
  const resolve = useResolveRequest();
  const [outcome, setOutcome] = useState<string>('FAILED');
  const [note, setNote] = useState('');
  const [positionId, setPositionId] = useState('');
  useEffect(() => {
    if (open) {
      setOutcome('FAILED');
      setNote('');
      setPositionId('');
      resolve.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  const opened = outcome === 'FILLED' || outcome === 'PARTIALLY_FILLED';
  const ok = note.trim().length > 0 && (!opened || positionId.trim().length > 0);
  return (
    <Modal open={open} title="Settle unknown outcome" onClose={onClose}>
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (!ok) return;
          resolve.mutate(
            { id, body: { outcome, note: note.trim(), ...(positionId.trim() ? { positionId: positionId.trim() } : {}) } },
            { onSuccess: () => { onClose(); toast({ tone: 'success', title: 'Outcome recorded' }); } },
          );
        }}
      >
        <p className="text-sm text-ink-muted">
          Check the demo account in your broker&apos;s app first. Record what actually happened: this sends nothing to the broker and is reported to Module 07
          with your name.
        </p>
        <Select label="What happened at the broker" value={outcome} onChange={setOutcome} options={RESOLVE_OUTCOMES.map((o) => ({ value: o, label: STATE_LABEL[o] }))} />
        {opened && (
          <label className="flex flex-col gap-1 text-xs text-ink-muted">
            Position id at the broker
            <input className="field text-sm" value={positionId} onChange={(e) => setPositionId(e.target.value)} required />
          </label>
        )}
        <label className="flex flex-col gap-1 text-xs text-ink-muted" htmlFor="resolve-note">
          What you found (recorded in the audit log)
          <textarea id="resolve-note" className="field min-h-[72px] text-sm" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} required />
        </label>
        {!!resolve.error && (
          <p role="alert" className="rounded-md border border-down/40 bg-down-faint p-2 text-xs text-down-text">
            {describeError(resolve.error).description}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" size="sm" onClick={onClose}>Close</Button>
          <Button type="submit" size="sm" loading={resolve.isPending} disabled={!ok} disabledReason="Describe what you found first">
            Record outcome
          </Button>
        </div>
      </form>
    </Modal>
  );
}

export function RequestDrawer({ id, onClose }: { id: string | null; onClose: () => void }) {
  const q = useExecRequest(id);
  const canResolve = useCan('execution:resolve');
  const canProtect = useCan('execution:protect');
  const cancel = useCancelRequest();
  const [resolving, setResolving] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const d = q.data?.data;
  const cancellable = !!d && d.kind === 'trade' && ['PLACED', 'RECEIVED', 'WAITING', 'DRY_RUN_READY'].includes(d.status);
  return (
    <Drawer open={!!id} onClose={onClose} title={d ? `${d.action.replace(/_/g, ' ')} ${d.symbol ?? ''}` : 'Execution request'} subtitle={id ?? undefined} width="w-[min(94vw,560px)]">
      <QueryState query={q} isEmpty={(r) => !r.data}>
        {() =>
          d && (
            <div className="flex flex-col gap-4 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <ExecStateBadge status={d.status} /> <ModeBadge mode={d.mode} /> <Badge tone="gold">{d.environment}</Badge>
                {d.status === 'MANUAL_REVIEW' && canResolve && (
                  <Button size="sm" onClick={() => setResolving(true)}>Settle outcome</Button>
                )}
                {cancellable && canProtect && (
                  <Button size="sm" variant="danger" onClick={() => setCancelling(true)}>
                    {d.status === 'PLACED' ? 'Cancel limit order' : 'Cancel request'}
                  </Button>
                )}
              </div>
              {d.message && <p className="text-ink-muted">{d.message}</p>}
              <dl>
                {d.kind === 'trade' && (
                  <Field label="Order">
                    {d.orderType ? d.orderType.replace('_', ' ') : `${d.action} LIMIT`} at {num(d.requestedPrice)}
                    {d.orderExpiresAt ? ` · cancelled if not filled by ${formatDateTime(d.orderExpiresAt)}` : ''}
                  </Field>
                )}
                {d.cancelReason && <Field label="Cancel requested">{d.cancelReason}{d.cancelRequestedBy ? ` (${d.cancelRequestedBy})` : ''}</Field>}
                <Field label="Volume (approved → sent → filled)">{num(d.requestedVolume)} → {num(d.volume)} → {num(d.executedVolume)}</Field>
                <Field label="Price (limit / market when checked / fill)">{num(d.requestedPrice)} / {num(d.marketPrice)} / {num(d.fillPrice)}</Field>
                <Field label="Stop / target">{num(d.stopLoss)} / {num(d.takeProfit)}</Field>
                <Field label="Broker order / position">{d.brokerOrderId ?? '—'} / {d.positionId ?? '—'}</Field>
                <Field label="Client id">{d.clientId}</Field>
                <Field label="Reported to Module 07">{d.reportedStatus ?? 'not yet'}</Field>
              </dl>
              {d.checks && (
                <section>
                  <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral">Checks (pass {d.checksRun})</h3>
                  <ul className="flex flex-col gap-1">
                    {Object.entries(d.checks).map(([k, c]) => (
                      <li key={k} className="flex items-baseline justify-between gap-3 border-b border-line-soft py-1 last:border-0">
                        <span className="text-xs text-ink">{k.replace(/([A-Z])/g, ' $1').toLowerCase()}</span>
                        <span className={c.ok ? 'text-right text-xs text-up' : 'text-right text-xs text-down-text'}>{c.ok ? '✓' : '✗'} {c.detail}</span>
                      </li>
                    ))}
                  </ul>
                </section>
              )}
              <section>
                <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral">State history</h3>
                <ol className="flex flex-col gap-1">
                  {d.transitions.map((t) => (
                    <li key={t.id} className="flex flex-col border-b border-line-soft py-1 last:border-0">
                      <span className="flex items-center gap-2">
                        <ExecStateBadge status={t.toStatus} /> {when(t.at)} <span className="text-xs text-ink-muted">{t.actor}</span>
                      </span>
                      {t.reason && <span className="text-xs text-ink-muted">{t.reason}</span>}
                    </li>
                  ))}
                </ol>
              </section>
              {d.attempt && (
                <section>
                  <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral">Broker call</h3>
                  <dl>
                    <Field label="Outcome">{d.attempt.outcome}</Field>
                    <Field label="Latency">{d.attempt.latencyMs == null ? '—' : `${d.attempt.latencyMs} ms`}</Field>
                    {d.attempt.error && <Field label="Error">{d.attempt.error}</Field>}
                  </dl>
                </section>
              )}
              <ResolveDialog id={d.executionRequestId} open={resolving} onClose={() => setResolving(false)} />
              <ReasonDialog
                open={cancelling}
                title={d.status === 'PLACED' ? 'Cancel limit order' : 'Cancel execution request'}
                description={
                  d.status === 'PLACED'
                    ? 'AURUM cancels the waiting order at the broker now. Nothing is filled or closed, and the trade is not placed again. Say why.'
                    : 'Nothing has been sent yet. The request is closed and never sent. Say why.'
                }
                confirmLabel="Cancel order"
                danger
                pending={cancel.isPending}
                error={cancel.error}
                onClose={() => {
                  setCancelling(false);
                  cancel.reset();
                }}
                onSubmit={(reason) =>
                  cancel.mutate(
                    { id: d.executionRequestId, reason },
                    { onSuccess: (r) => { setCancelling(false); toast({ tone: 'success', title: r.status === 'CANCELLED' || r.status === 'REJECTED' ? 'Cancelled' : 'Cancel requested', description: r.message ?? undefined }); } },
                  )
                }
              />
            </div>
          )
        }
      </QueryState>
    </Drawer>
  );
}
