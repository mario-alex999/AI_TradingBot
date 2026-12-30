import { useState } from 'react';
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Badge } from '@/components/common/Badge';
import { DataTable, type Column } from '@/components/common/DataTable';
import { EmptyState } from '@/components/common/EmptyState';
import { MetricCard } from '@/components/common/MetricCard';
import { QueryState } from '@/components/common/QueryState';
import { Select } from '@/components/common/Select';
import { ChartCard } from '@/components/analytics/ChartCard';
import { axisProps, gridProps, SERIES, tooltipProps } from '@/components/analytics/chartStyles';
import {
  useAi,
  useAttribution,
  useComparison,
  useExecutionAnalytics,
  useOverview,
  usePerformance,
  usePortfolio,
  useTrades,
} from '@/hooks/useMonitoring';
import { formatDateTime, formatInZone, formatNumber } from '@/utils/format';
import {
  ATTRIBUTION_DIMENSIONS,
  type AnalyticsFilters,
  type GroupRow,
  type OpenPosition,
  type Period,
  type TradeRow,
} from '@/types/monitoring';
import { DataBadge, EnvBadge, Notes, SampleNote, Section } from './Shared';
import { label, na, pct, rr, signed, toneOf } from './format';
import { winRangeLabel } from '@/utils/winRange';

const dayTick = (iso: string) => formatInZone(iso, 'UTC', { day: '2-digit', month: 'short' });
const when = (iso: string | null | undefined) => <span className="num text-xs text-ink-muted">{iso ? formatDateTime(iso) : '—'}</span>;
const noData = (env: string) =>
  env === 'LIVE'
    ? 'No live account is connected. AURUM trades only on demo accounts.'
    : 'No completed trade in this period. Results appear once a position that Module 09 opened is closed on the broker.';

// ---- overview -------------------------------------------------------------------------------------------------------------
export function OverviewPanel({ f }: { f: AnalyticsFilters }) {
  const q = useOverview(f);
  return (
    <QueryState query={q} isEmpty={(d) => !d?.data}>
      {(d) => {
        const o = d!.data!;
        const c = o.cards;
        return (
          <div className="flex flex-col gap-5">
            <div className="flex flex-wrap items-center gap-2">
              <EnvBadge env={o.environment} />
              {o.account && <Badge>Account {o.account}</Badge>}
              <DataBadge status={o.dataQuality} />
            </div>
            <SampleNote sample={o.sample} />
            <section aria-label="Key results" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
              <MetricCard label="Net profit" value={signed(c.netProfit)} tone={toneOf(c.netProfit)} info="Realised result of closed trades, after swap, commission and fees, as the broker reported it." />
              <MetricCard label="Net R" value={rr(c.netR)} tone={toneOf(c.netR)} info="Sum of R multiples: each trade's result divided by the risk a person approved in Module 07." />
              <MetricCard label="Win rate" value={pct(c.winRate)} hint={winRangeLabel(c.winRate, c.completedTrades) ? `likely ${winRangeLabel(c.winRate, c.completedTrades)}` : undefined} info="Winning trades / completed trades. Breakeven trades count in the total. The range below is where the true win rate likely lies (95%), given how few trades there are." />
              <MetricCard label="Profit factor" value={na(c.profitFactor)} info="Gross profit / gross loss." />
              <MetricCard label="Expectancy" value={rr(c.expectancyR)} hint={c.expectancy == null ? undefined : `${signed(c.expectancy)} per trade`} />
              <MetricCard label="Completed trades" value={String(c.completedTrades)} />
              <MetricCard label="Max drawdown" value={pct(c.maxDrawdownPct, 2)} tone={c.maxDrawdownPct ? 'down' : 'flat'} info="Largest fall of equity from a peak, from broker-confirmed account snapshots." />
              <MetricCard label="Current drawdown" value={pct(c.currentDrawdownPct, 2)} />
            </section>
            <div className="grid gap-5 xl:grid-cols-2">
              <EquityChart data={o.equityCurve} />
              <DrawdownChart data={o.drawdownSeries} />
            </div>
            <CumulativeR data={o.cumulativeR} />
            <PeriodTable title="Monthly results" rows={o.monthly} />
            <Notes notes={o.notes} />
          </div>
        );
      }}
    </QueryState>
  );
}

function EquityChart({ data }: { data: { time: string; balance: number; equity: number }[] }) {
  return (
    <ChartCard title="Equity and balance" subtitle="Broker-confirmed account snapshots" empty={data.length < 2} emptyDescription="Needs at least two account snapshots.">
      <ResponsiveContainer>
        <LineChart data={data}>
          <CartesianGrid {...gridProps} />
          <XAxis dataKey="time" tickFormatter={dayTick} {...axisProps} minTickGap={24} />
          <YAxis {...axisProps} width={64} domain={['auto', 'auto']} />
          <Tooltip {...tooltipProps} labelFormatter={(v: string) => formatDateTime(v)} formatter={(v: number) => formatNumber(v, 2)} />
          <Line type="monotone" dataKey="equity" stroke={SERIES.accent} dot={false} strokeWidth={2} name="Equity" />
          <Line type="monotone" dataKey="balance" stroke={SERIES.reference} dot={false} strokeWidth={1} name="Balance" />
        </LineChart>
      </ResponsiveContainer>
    </ChartCard>
  );
}

function DrawdownChart({ data }: { data: { time: string; drawdownPct: number }[] }) {
  return (
    <ChartCard title="Drawdown" subtitle="Equity below its running peak" empty={data.length < 2} emptyDescription="Needs at least two account snapshots.">
      <ResponsiveContainer>
        <AreaChart data={data}>
          <CartesianGrid {...gridProps} />
          <XAxis dataKey="time" tickFormatter={dayTick} {...axisProps} minTickGap={24} />
          <YAxis {...axisProps} width={56} tickFormatter={(v: number) => `${v}%`} />
          <Tooltip {...tooltipProps} labelFormatter={(v: string) => formatDateTime(v)} formatter={(v: number) => `${formatNumber(v, 2)}%`} />
          <Area type="monotone" dataKey="drawdownPct" stroke={SERIES.down} fill={SERIES.down} fillOpacity={0.15} name="Drawdown" />
        </AreaChart>
      </ResponsiveContainer>
    </ChartCard>
  );
}

function CumulativeR({ data }: { data: { time: string; cumulativeR: number }[] }) {
  return (
    <ChartCard title="Cumulative R" subtitle="Trades traced to an approved risk amount" empty={data.length === 0} emptyDescription="No completed trade with a known initial risk.">
      <ResponsiveContainer>
        <LineChart data={data}>
          <CartesianGrid {...gridProps} />
          <XAxis dataKey="time" tickFormatter={dayTick} {...axisProps} minTickGap={24} />
          <YAxis {...axisProps} width={48} />
          <Tooltip {...tooltipProps} labelFormatter={(v: string) => formatDateTime(v)} formatter={(v: number) => `${formatNumber(v, 2)} R`} />
          <Line type="stepAfter" dataKey="cumulativeR" stroke={SERIES.accent} dot={false} strokeWidth={2} name="Cumulative R" />
        </LineChart>
      </ResponsiveContainer>
    </ChartCard>
  );
}

function PeriodTable({ title, rows }: { title: string; rows: Period[] }) {
  const cols: Column<Period>[] = [
    { key: 'period', header: 'Period', cell: (r) => <span className="num">{r.period}</span> },
    { key: 'trades', header: 'Trades', cell: (r) => r.trades, align: 'right' },
    { key: 'win', header: 'Win rate', cell: (r) => pct(r.winRate), align: 'right' },
    { key: 'net', header: 'Net profit', cell: (r) => signed(r.netProfit), align: 'right' },
    { key: 'r', header: 'Net R', cell: (r) => rr(r.netR), align: 'right' },
  ];
  return (
    <Section title={title}>
      <DataTable columns={cols} rows={rows} rowKey={(r) => r.period} dense empty={<EmptyState compact title="No completed trades" />} />
    </Section>
  );
}

// ---- performance ------------------------------------------------------------------------------------------------------------
export function PerformancePanel({ f }: { f: AnalyticsFilters }) {
  const q = usePerformance(f);
  return (
    <QueryState query={q} isEmpty={(d) => !d?.data}>
      {(d) => {
        const p = d!.data!;
        const s = p.statistics;
        if (s.completedTrades === 0) return <EmptyState title="No completed trades" description={noData(p.environment)} />;
        return (
          <div className="flex flex-col gap-5">
            <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
              <EnvBadge env={p.environment} />
              <DataBadge status={s.dataStatus} />
              <span>Basis: {p.basis} · times in {p.reportingTimezone} · calculation {p.calculationVersion}</span>
            </div>
            <SampleNote sample={s.sample} />
            <section aria-label="Trade statistics" className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
              <MetricCard label="Trades" value={String(s.completedTrades)} hint={`${s.winningTrades} W · ${s.losingTrades} L · ${s.breakevenTrades} BE`} />
              <MetricCard label="Win rate" value={pct(s.winRate)} />
              <MetricCard label="Net R" value={rr(s.netR)} tone={toneOf(s.netR)} hint={`R known for ${pct(s.rCoverage, 0)} of trades`} />
              <MetricCard label="Expectancy" value={rr(s.expectancyR)} tone={toneOf(s.expectancyR)} />
              <MetricCard label="Profit factor" value={na(s.profitFactor)} hint={s.profitFactorNote ?? undefined} />
              <MetricCard label="Net profit" value={s.netProfit === undefined ? 'N/A' : signed(s.netProfit)} hint={s.netProfit === undefined ? 'Currencies are not added together' : undefined} />
              <MetricCard label="Average win" value={na(s.averageWin)} />
              <MetricCard label="Average loss" value={na(s.averageLoss)} />
              <MetricCard label="Realised R:R" value={na(s.realisedRr)} hint={`planned ${na(s.averagePlannedRr)}`} />
              <MetricCard label="Average hold" value={na(s.averageDurationHours, 1, ' h')} />
              <MetricCard label="Longest streaks" value={`${s.longestWinStreak} W / ${s.longestLossStreak} L`} />
              <MetricCard label="Current streak" value={s.currentLossStreak ? `${s.currentLossStreak} losses` : `${s.currentWinStreak} wins`} />
            </section>
            {p.equity?.returns && (
              <Section title="Risk-adjusted returns" subtitle="Daily equity returns, deposits and withdrawals excluded">
                <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
                  <MetricCard label="Sharpe" value={na(p.equity.returns.sharpe)} />
                  <MetricCard label="Sortino" value={na(p.equity.returns.sortino)} />
                  <MetricCard label="Calmar" value={na(p.equity.returns.calmar)} />
                  <MetricCard label="Volatility" value={pct(p.equity.returns.volatilityPct)} />
                  <MetricCard label="Recovery factor" value={na(p.equity.recoveryFactor)} />
                </div>
                {p.equity.returns.reason && <p className="mt-2 text-xs text-ink-muted">{p.equity.returns.reason}</p>}
              </Section>
            )}
            <div className="grid gap-5 xl:grid-cols-2">
              <ChartCard title="R-multiple distribution" empty={p.rDistribution.length === 0} emptyDescription="No trade has a known initial risk.">
                <ResponsiveContainer>
                  <BarChart data={p.rDistribution.map((b) => ({ name: `${b.fromR}…${b.toR}`, trades: b.trades, mid: b.fromR }))}>
                    <CartesianGrid {...gridProps} />
                    <XAxis dataKey="name" {...axisProps} />
                    <YAxis {...axisProps} width={32} allowDecimals={false} />
                    <Tooltip {...tooltipProps} />
                    <Bar dataKey="trades">
                      {p.rDistribution.map((b) => (
                        <Cell key={b.fromR} fill={b.fromR >= 0 ? SERIES.up : SERIES.down} fillOpacity={0.75} />
                      ))}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </ChartCard>
              <ChartCard title="Holding time" empty={false}>
                <ResponsiveContainer>
                  <BarChart data={p.durations}>
                    <CartesianGrid {...gridProps} />
                    <XAxis dataKey="bucket" {...axisProps} />
                    <YAxis {...axisProps} width={32} allowDecimals={false} />
                    <Tooltip {...tooltipProps} />
                    <Bar dataKey="trades" fill={SERIES.accent} fillOpacity={0.75} />
                  </BarChart>
                </ResponsiveContainer>
              </ChartCard>
            </div>
            <PeriodTable title="Weekly results" rows={p.weekly} />
            <DataQuality q={p.dataQuality} />
            <Notes notes={p.notes} />
          </div>
        );
      }}
    </QueryState>
  );
}

function DataQuality({ q }: { q: { status: string; findings: { code: string; ref: string; detail: string }[]; issues: { code: string; trades: number; explanation?: string }[] } }) {
  if (!q.issues.length && !q.findings.length) return null;
  return (
    <Section title="Data quality" subtitle="Problems found in the records behind these figures. Nothing is filled in or guessed.">
      <ul className="flex flex-col gap-2 text-sm">
        {q.issues.map((i) => (
          <li key={i.code}>
            <Badge tone="warn">{label(i.code)}</Badge> <span className="num">{i.trades}</span> trade(s){i.explanation ? `: ${i.explanation}` : ''}
          </li>
        ))}
        {q.findings.map((x) => (
          <li key={x.ref + x.code} className="text-ink-muted">
            {x.detail}
          </li>
        ))}
      </ul>
    </Section>
  );
}

// ---- attribution and comparison -----------------------------------------------------------------------------------------------
const groupCols = (first: string): Column<GroupRow>[] => [
  { key: 'name', header: first, cell: (r) => r.name, sortValue: (r) => r.name },
  { key: 'trades', header: 'Trades', cell: (r) => r.trades, sortValue: (r) => r.trades, align: 'right' },
  { key: 'win', header: 'Win rate', cell: (r) => pct(r.winRate), sortValue: (r) => r.winRate, align: 'right' },
  { key: 'netr', header: 'Net R', cell: (r) => rr(r.netR), sortValue: (r) => r.netR, align: 'right' },
  { key: 'exp', header: 'Expectancy', cell: (r) => rr(r.expectancyR), sortValue: (r) => r.expectancyR, align: 'right' },
  { key: 'pf', header: 'Profit factor', cell: (r) => na(r.profitFactor), sortValue: (r) => r.profitFactor, align: 'right' },
  { key: 'net', header: 'Net profit', cell: (r) => signed(r.netProfit), sortValue: (r) => r.netProfit, align: 'right' },
  { key: 'dd', header: 'Max DD (R)', cell: (r) => na(r.maxDrawdownR), sortValue: (r) => r.maxDrawdownR, align: 'right' },
  {
    key: 'q',
    header: 'Sample',
    cell: (r) => (r.sampleSufficient ? <Badge tone="up">30+</Badge> : <Badge tone="warn">Small</Badge>),
  },
];

export function AttributionPanel({ f }: { f: AnalyticsFilters }) {
  const [by, setBy] = useState('strategy');
  const q = useAttribution(f, by);
  const c = useComparison(f);
  const dim = ATTRIBUTION_DIMENSIONS.find((d) => d.id === by)?.label ?? by;
  return (
    <div className="flex flex-col gap-5">
      <Section
        title={`Results by ${dim.toLowerCase()}`}
        subtitle="Trades without that classification are grouped as Unclassified; nothing is inferred."
        actions={<Select label="Group by" hideLabel value={by} options={ATTRIBUTION_DIMENSIONS.map((d) => ({ value: d.id, label: d.label }))} onChange={setBy} />}
      >
        <QueryState query={q} isEmpty={(d) => !d?.data}>
          {(d) => (
            <div className="flex flex-col gap-3">
              <DataTable columns={groupCols(dim)} rows={d!.data!.items} rowKey={(r) => r.name} dense initialSort={{ key: 'trades', dir: 'desc' }}
                empty={<EmptyState compact title="No completed trades" description={noData(f.environment)} />} />
              <p className="text-xs text-ink-muted">{d!.data!.caution}</p>
            </div>
          )}
        </QueryState>
      </Section>
      <Section title="Backtest, simulation, demo and live" subtitle="Each environment is computed on its own and never added together.">
        <QueryState query={c} isEmpty={(d) => !d?.data}>
          {(d) => (
            <div className="flex flex-col gap-3">
              <DataTable
                rows={d!.data!.items}
                rowKey={(r) => r.environment}
                dense
                columns={[
                  { key: 'env', header: 'Environment', cell: (r) => <EnvBadge env={r.environment} /> },
                  { key: 't', header: 'Trades', cell: (r) => r.trades, align: 'right' },
                  { key: 'w', header: 'Win rate', cell: (r) => pct(r.winRate), align: 'right' },
                  { key: 'e', header: 'Expectancy', cell: (r) => rr(r.expectancyR), align: 'right' },
                  { key: 'n', header: 'Net R', cell: (r) => rr(r.netR), align: 'right' },
                  { key: 'notes', header: 'Notes', cell: (r) => <span className="text-xs text-ink-muted">{r.notes.join(' ')}</span> },
                ]}
              />
              <p className="text-xs text-ink-muted">{d!.data!.caution}</p>
            </div>
          )}
        </QueryState>
      </Section>
    </div>
  );
}

// ---- trades -----------------------------------------------------------------------------------------------------------------
export function TradesPanel({ f }: { f: AnalyticsFilters }) {
  const q = useTrades(f);
  const cols: Column<TradeRow>[] = [
    { key: 'close', header: 'Closed', cell: (r) => when(r.closeTime), sortValue: (r) => r.closeTime },
    { key: 'sym', header: 'Instrument', cell: (r) => r.symbol, sortValue: (r) => r.symbol },
    { key: 'dir', header: 'Side', cell: (r) => r.direction },
    { key: 'strat', header: 'Strategy', cell: (r) => r.strategy ?? '—' },
    { key: 'pnl', header: 'Result', cell: (r) => signed(r.pnl), sortValue: (r) => r.pnl, align: 'right' },
    { key: 'r', header: 'R', cell: (r) => rr(r.r), sortValue: (r) => r.r, align: 'right' },
    { key: 'risk', header: 'Initial risk', cell: (r) => na(r.initialRisk), align: 'right' },
    { key: 'dur', header: 'Held', cell: (r) => na(r.durationHours, 1, ' h'), align: 'right' },
    { key: 'origin', header: 'Sent by', cell: (r) => (r.origin === 'aurum' ? <Badge tone="gold">AURUM</Badge> : r.origin === 'external' ? <Badge>Not AURUM</Badge> : label(r.origin)) },
    { key: 'issues', header: 'Data', cell: (r) => (r.issues.length ? <span className="text-xs text-warn">{r.issues.map(label).join(', ')}</span> : <span className="text-xs text-ink-muted">ok</span>) },
  ];
  return (
    <Section title="Completed trades" subtitle="Closed positions as the broker reported them. Open positions are on the Portfolio tab.">
      <QueryState query={q} isEmpty={(d) => !d?.data}>
        {(d) => (
          <DataTable columns={cols} rows={d!.data!.items} rowKey={(r) => r.tradeId} dense initialSort={{ key: 'close', dir: 'desc' }}
            empty={<EmptyState compact title="No completed trades" description={noData(f.environment)} />} />
        )}
      </QueryState>
    </Section>
  );
}

// ---- AI ---------------------------------------------------------------------------------------------------------------------
export function AiPanel({ f }: { f: AnalyticsFilters }) {
  const q = useAi(f);
  return (
    <QueryState query={q} isEmpty={(d) => !d?.data}>
      {(d) => {
        const a = d!.data!;
        const stages = a.funnel.stages.filter((s) => s.ideas > 0);
        return (
          <div className="flex flex-col gap-5">
            <section aria-label="Idea funnel" className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
              <MetricCard label="Ideas" value={String(a.funnel.ideas)} />
              <MetricCard label="Approved" value={String(a.funnel.approved)} />
              <MetricCard label="Sent to broker" value={String(a.funnel.sentToBroker)} />
              <MetricCard label="Filled" value={String(a.funnel.executed)} />
              <MetricCard label="Open" value={String(a.funnel.open)} />
              <MetricCard label="Completed" value={String(a.funnel.completed)} />
            </section>
            <Section title="Where each idea stopped" subtitle="Every Module 05 idea traced through risk, approval and execution.">
              {stages.length === 0 ? (
                <EmptyState compact title="No trade ideas in this period" />
              ) : (
                <ul className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
                  {stages.map((s) => (
                    <li key={s.stage} className="flex items-center justify-between rounded-md border border-line px-3 py-2 text-sm">
                      <span>{label(s.stage)}</span>
                      <span className="num">{s.ideas}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
            <Section title="Conversion" subtitle="Each rate names its denominator.">
              <ul className="flex flex-col gap-2 text-sm">
                {Object.entries(a.funnel.conversion).map(([k, v]) => (
                  <li key={k} className="flex flex-wrap justify-between gap-2">
                    <span>
                      {label(k.replace(/([A-Z])/g, '_$1'))}
                      <span className="block text-xs text-ink-muted">{a.denominators[k]}</span>
                    </span>
                    <span className="num">{pct(v)}</span>
                  </li>
                ))}
              </ul>
            </Section>
            <Section title="AI review quality" subtitle="Module 05 decision runs and AI second opinions">
              <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
                <MetricCard label="Decision success" value={pct(a.quality.decisionSuccessRate)} />
                <MetricCard label="AI reviews" value={String(a.quality.aiReviews)} />
                <MetricCard label="Agree / caution / reject" value={`${a.quality.verdicts.agree ?? 0} / ${a.quality.verdicts.caution ?? 0} / ${a.quality.verdicts.reject ?? 0}`} />
                <MetricCard label="Median latency" value={na(a.quality.medianLatencyMs, 0, ' ms')} />
                <MetricCard label="AI cost" value={a.quality.costUsd == null ? 'N/A' : `$${formatNumber(a.quality.costUsd, 2)}`} />
              </div>
              <p className="mt-2 text-xs text-ink-muted">Confidence calibration: {a.calibration.reason}</p>
            </Section>
            <div className="grid gap-5 xl:grid-cols-2">
              <Section title="Broker results by grade">
                <DataTable columns={groupCols('Grade').slice(0, 5)} rows={a.byGradeBroker} rowKey={(r) => r.name} dense empty={<EmptyState compact title="No completed trades" />} />
              </Section>
              <Section title="Simulated outcomes by grade" subtitle="Price-path outcomes of every idea (no spread or slippage)">
                <DataTable columns={groupCols('Grade').slice(0, 5)} rows={a.byGradeSimulated} rowKey={(r) => r.name} dense empty={<EmptyState compact title="No resolved simulated outcomes" />} />
              </Section>
            </div>
            <Notes notes={a.notes} />
          </div>
        );
      }}
    </QueryState>
  );
}

// ---- execution --------------------------------------------------------------------------------------------------------------
export function ExecutionPanel({ days }: { days: number }) {
  const q = useExecutionAnalytics(days);
  return (
    <QueryState query={q} isEmpty={(d) => !d?.data}>
      {(d) => {
        const e = d!.data!;
        if (!e.available) return <EmptyState title="Execution data unavailable" description={e.detail} />;
        return (
          <div className="flex flex-col gap-5">
            <section aria-label="Execution quality" className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
              <MetricCard label="Requests" value={String(e.requests)} />
              <MetricCard label="Sent to broker" value={String(e.sentToBroker)} />
              <MetricCard label="Filled" value={String(e.filled)} hint={e.partiallyFilled ? `${e.partiallyFilled} partly` : undefined} />
              <MetricCard label="Resting limit orders" value={String(e.resting)} />
              <MetricCard label="Success rate" value={pct(e.executionSuccessRate)} />
              <MetricCard label="Broker rejections" value={String(e.brokerRejected)} hint={`rate ${pct(e.brokerRejectionRate)}`} tone={e.brokerRejected ? 'down' : 'flat'} />
              <MetricCard label="Refused before sending" value={String(e.rejectedBeforeSending)} info="Module 09 stopped the request before it reached the broker (risk, price, account or spread check)." />
              <MetricCard label="Unknown outcomes" value={String(e.unknownOutcomes)} tone={e.unknownOutcomes ? 'down' : 'flat'} />
              <MetricCard label="Median latency" value={na(e.latencyMs.median, 0, ' ms')} hint={e.latencyMs.p95 == null ? e.latencyMs.note ?? undefined : `p95 ${na(e.latencyMs.p95, 0, ' ms')}`} />
              <MetricCard label="Time to fill" value={na(e.timeToFillMinutes.median, 1, ' min')} hint="median" />
              <MetricCard label="Average slippage" value={na(e.slippage.averagePoints, 1, ' pts')} hint={`${e.slippage.samples} fills`} info={`Measured against ${e.slippage.reference}. Positive is against you.`} />
              <MetricCard label="Open discrepancies" value={String(e.reconciliation.openDiscrepancies)} tone={e.reconciliation.critical ? 'down' : 'flat'} />
            </section>
            <div className="grid gap-5 xl:grid-cols-3">
              {(['symbol', 'orderType', 'code'] as const).map((k) => (
                <Section key={k} title={`Failures by ${k === 'orderType' ? 'order type' : k}`}>
                  {e.failures[k].length === 0 ? (
                    <p className="text-sm text-ink-muted">None.</p>
                  ) : (
                    <ul className="flex flex-col gap-1 text-sm">
                      {e.failures[k].map((x) => (
                        <li key={x.status} className="flex justify-between">
                          <span>{x.status}</span>
                          <span className="num">{x.count}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </Section>
              ))}
            </div>
          </div>
        );
      }}
    </QueryState>
  );
}

// ---- portfolio --------------------------------------------------------------------------------------------------------------
export function PortfolioPanel() {
  const q = usePortfolio();
  return (
    <QueryState query={q} isEmpty={(d) => !d?.data}>
      {(d) => {
        const p = d!.data!;
        const pos: Column<OpenPosition>[] = [
          { key: 'acct', header: 'Account', cell: (r) => <span className="num">{r.account}</span> },
          { key: 'sym', header: 'Instrument', cell: (r) => r.symbol },
          { key: 'side', header: 'Side', cell: (r) => r.side },
          { key: 'vol', header: 'Volume', cell: (r) => na(r.volume), align: 'right' },
          { key: 'open', header: 'Opened', cell: (r) => when(r.openTime) },
          { key: 'pnl', header: 'Unrealised', cell: (r) => signed(r.pnlSoFar), align: 'right' },
          { key: 'origin', header: 'Sent by', cell: (r) => (r.origin === 'aurum' ? <Badge tone="gold">AURUM</Badge> : <Badge tone="warn">Not AURUM</Badge>) },
        ];
        return (
          <div className="flex flex-col gap-5">
            <Section title="Accounts" subtitle={p.note}>
              <DataTable
                rows={p.accounts}
                rowKey={(r) => r.account}
                dense
                empty={<EmptyState compact title="No account mirrored yet" description="Module 01 stores account snapshots once an MT5 or MetaApi account is linked." />}
                columns={[
                  { key: 'a', header: 'Account', cell: (r) => <span className="num">{r.account}</span> },
                  { key: 'e', header: 'Type', cell: (r) => <EnvBadge env={r.environment} /> },
                  { key: 'b', header: 'Balance', cell: (r) => `${na(r.balance)} ${r.currency ?? ''}`, align: 'right' },
                  { key: 'q', header: 'Equity', cell: (r) => na(r.equity), align: 'right' },
                  { key: 'u', header: 'Floating', cell: (r) => signed(r.unrealisedPnl), align: 'right' },
                  { key: 'm', header: 'Margin level', cell: (r) => pct(r.marginLevel, 0), align: 'right' },
                  { key: 't', header: 'Snapshot', cell: (r) => when(r.lastSnapshotAt) },
                ]}
              />
            </Section>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
              <MetricCard label="Open positions" value={String(p.openPositions.length)} />
              <MetricCard label="Pending orders" value={String(p.pendingOrders.length)} />
              <MetricCard label="Approved risk still open" value={na(p.aggregateOpenRisk.total)} hint={`${p.aggregateOpenRisk.positions} AURUM position(s)`} />
            </div>
            <Section title="Open positions" subtitle="Unrealised results are shown here only, never mixed with closed results.">
              <DataTable columns={pos} rows={p.openPositions} rowKey={(r) => `${r.account}:${r.positionId}`} dense empty={<EmptyState compact title="No open positions" />} />
            </Section>
            <Section title="Exposure by instrument">
              <DataTable
                rows={p.exposure}
                rowKey={(r) => `${r.account}|${r.symbol}`}
                dense
                empty={<EmptyState compact title="No exposure" />}
                columns={[
                  { key: 'a', header: 'Account', cell: (r) => <span className="num">{r.account}</span> },
                  { key: 's', header: 'Instrument', cell: (r) => r.symbol },
                  { key: 'l', header: 'Long', cell: (r) => na(r.longVolume), align: 'right' },
                  { key: 'h', header: 'Short', cell: (r) => na(r.shortVolume), align: 'right' },
                  { key: 'n', header: 'Net', cell: (r) => signed(r.netVolume), align: 'right' },
                ]}
              />
            </Section>
          </div>
        );
      }}
    </QueryState>
  );
}
