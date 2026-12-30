import { useMemo, useState } from 'react';
import { LineChart, Play, ShieldAlert, Sparkles } from 'lucide-react';
import { Button } from '@/components/common/Button';
import { useAdminGate, useRunAnalysis } from '@/hooks/useDecision';
import { PageHeader } from '@/components/common/PageHeader';
import { Card } from '@/components/common/Card';
import { Select } from '@/components/common/Select';
import { DataSourceBadge } from '@/components/common/DataSourceBadge';
import { EmptyState } from '@/components/common/EmptyState';
import { QueryState } from '@/components/common/QueryState';
import { Badge } from '@/components/common/Badge';
import { SignalCard } from '@/components/signals/SignalCard';
import { SignalDrawer } from '@/components/signals/SignalDrawer';
import { OUTCOME, outcomeState, SIGNAL_STATUS } from '@/config/signals';
import { useSignals } from '@/hooks/queries';
import { DEFAULT_INSTRUMENTS, TIMEFRAMES } from '@/config/instruments';
import { demoProfile } from '@/mocks/market';
import type { ReviewAction } from '@/types/decision';
import type { OutcomeState, SignalStatus, TradeSignal } from '@/types/trading';
import { isRecommended, scoreboard, type ScoreScope } from '@/utils/signalScore';
import { winRangeLabel } from '@/utils/winRange';

export default function AISignalsPage() {
  const q = useSignals();
  const [instrument, setInstrument] = useState('');
  const [direction, setDirection] = useState('');
  const [timeframe, setTimeframe] = useState('');
  const [status, setStatus] = useState('');
  const [result, setResult] = useState('');
  const [open, setOpen] = useState<{ signal: TradeSignal; action: ReviewAction | null } | null>(null);
  const [analyse, setAnalyse] = useState(DEFAULT_INSTRUMENTS[0]?.symbol ?? 'EURUSD');
  const gate = useAdminGate();
  const run = useRunAnalysis();

  const filtered = useMemo(
    () =>
      (q.data?.data ?? []).filter(
        (s) =>
          (!instrument || s.instrument === instrument) &&
          (!direction || s.direction === direction) &&
          (!timeframe || s.timeframe === timeframe) &&
          (!status || s.status === status) &&
          (!result || outcomeState(s.outcome) === result),
      ),
    [q.data, instrument, direction, timeframe, status, result],
  );
  const [scope, setScope] = useState<ScoreScope>('recommended');
  const tally = useMemo(() => scoreboard(q.data?.data ?? [], scope), [q.data, scope]);
  // Recorded separately, so a losing grade band is visible on its own instead of hiding in one total.
  const bands = useMemo(() => {
    const all = q.data?.data ?? [];
    return { rec: scoreboard(all, 'recommended'), research: scoreboard(all.filter((s) => !isRecommended(s)), 'all') };
  }, [q.data]);

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        eyebrow="Trading"
        title="AI Signals"
        description="Trade candidates proposed by the strategy engine for human review. AURUM AI never executes trades automatically."
        actions={<DataSourceBadge source={q.data?.source} fetchedAt={q.data?.fetchedAt} />}
      />
      <div className="flex gap-2 rounded-card border border-warn/30 bg-warn-faint px-4 py-3 text-xs text-ink-muted">
        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-warn" aria-hidden />
        <p>
          A confidence score reflects the model's internal agreement across evidence. It is <strong className="text-ink">not</strong> a guaranteed probability of
          success. Every candidate requires human approval and backend risk checks. Approving records your decision. AURUM AI does not place trades.
        </p>
      </div>
      <Card className="flex flex-wrap items-end justify-between gap-3 p-3">
        <div className="flex flex-wrap items-end gap-3">
          <Select label="Analyse instrument" value={analyse} onChange={setAnalyse} options={DEFAULT_INSTRUMENTS.map((i) => ({ value: i.symbol, label: i.symbol }))} />
          <Button
            variant="primary"
            icon={<Play className="h-4 w-4" aria-hidden />}
            loading={run.isPending}
            disabled={!gate.allowed}
            disabledReason={gate.reason}
            onClick={() => run.mutate(analyse)}
            title="Runs the decision engine on stored data (and the AI reviewer when it is enabled). New candidates appear below."
          >
            Run analysis
          </Button>
        </div>
        <p className="flex max-w-md items-center gap-1.5 text-xs text-ink-muted">
          <LineChart className="h-4 w-4 shrink-0 text-gold" aria-hidden />
          Open a candidate to see its chart analysis: entry zone, target and stop boxes, and the market structure behind it.
        </p>
      </Card>
      {(q.data?.data.length ?? 0) > 0 && (
        <Card role="region" className="flex flex-wrap items-center gap-x-5 gap-y-2 p-3 text-xs" aria-label="Signal results">
          <div className="flex items-center gap-2">
            <span className="eyebrow">Results</span>
            <div className="inline-flex rounded-full border border-line-control p-0.5" role="group" aria-label="Which signals to count">
              {(
                [
                  ['recommended', 'Recommended setups'],
                  ['all', 'All candidates'],
                ] as [ScoreScope, string][]
              ).map(([k, label]) => (
                <button
                  key={k}
                  type="button"
                  aria-pressed={scope === k}
                  className={scope === k ? 'rounded-full bg-gold-faint px-2.5 py-0.5 text-ink' : 'rounded-full px-2.5 py-0.5 text-ink-muted hover:text-ink'}
                  onClick={() => setScope(k)}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          {(['take_profit', 'stop_loss', 'running', 'waiting', 'not_triggered'] as OutcomeState[]).map((k) => (
            <button
              key={k}
              type="button"
              className="inline-flex items-center gap-1.5 rounded-full hover:underline"
              aria-pressed={result === k}
              onClick={() => setResult(result === k ? '' : k)}
            >
              <Badge tone={OUTCOME[k].tone}>{OUTCOME[k].label}</Badge>
              <span className="num text-ink">{tally.counts[k] ?? 0}</span>
            </button>
          ))}
          <span className="ml-auto text-ink-muted">
            Win rate{' '}
            <span className="num text-ink">{tally.winRate == null ? '—' : `${tally.winRate}%`}</span>{' '}
            {tally.winRate != null && (
              <span className="text-neutral" data-testid="win-range" title="95% range for the true win rate, given how few ideas there are">
                (likely {winRangeLabel(tally.winRate, tally.wins + tally.losses)}){' '}
              </span>
            )}
            <span className="text-neutral">
              ({tally.wins} TP / {tally.losses} SL, <span className="num">{tally.totalR > 0 ? '+' : ''}{tally.totalR}R</span>, hypothetical)
            </span>
            <span className="block text-2xs text-neutral" data-testid="band-split">
              Recommended A/B: {bands.rec.ideas} ideas, {bands.rec.winRate == null ? '—' : `${bands.rec.winRate}% (${winRangeLabel(bands.rec.winRate, bands.rec.wins + bands.rec.losses)})`} win,{' '}
              <span className="num">{bands.rec.totalR > 0 ? '+' : ''}{bands.rec.totalR}R</span> · Research C/D and rejected:{' '}
              {bands.research.ideas} ideas, {bands.research.winRate == null ? '—' : `${bands.research.winRate}% (${winRangeLabel(bands.research.winRate, bands.research.wins + bands.research.losses)})`} win,{' '}
              <span className="num">{bands.research.totalR > 0 ? '+' : ''}{bands.research.totalR}R</span>
            </span>
            <span className="block text-2xs text-neutral" data-testid="score-basis">
              {tally.ideas} {tally.ideas === 1 ? 'idea' : 'ideas'} from {tally.signals} {tally.signals === 1 ? 'signal' : 'signals'}
              {scope === 'recommended' ? ' · grade A/B, not rejected by a safety check or the AI reviewer' : ' · every candidate, research included'} · each idea counted once
            </span>
          </span>
        </Card>
      )}
      <Card className="grid gap-3 p-3 sm:grid-cols-2 xl:grid-cols-5">
        <Select label="Instrument" value={instrument} onChange={setInstrument} options={[{ value: '', label: 'All' }, ...DEFAULT_INSTRUMENTS.map((i) => ({ value: i.symbol, label: i.symbol }))]} />
        <Select label="Direction" value={direction} onChange={setDirection} options={[{ value: '', label: 'All' }, { value: 'long', label: 'Long' }, { value: 'short', label: 'Short' }]} />
        <Select label="Timeframe" value={timeframe} onChange={setTimeframe} options={[{ value: '', label: 'All' }, ...TIMEFRAMES.map((t) => ({ value: t, label: t }))]} />
        <Select
          label="Status"
          value={status}
          onChange={setStatus}
          options={[{ value: '', label: 'All' }, ...(Object.keys(SIGNAL_STATUS) as SignalStatus[]).map((s) => ({ value: s, label: SIGNAL_STATUS[s].label }))]}
        />
        <Select
          label="Result"
          value={result}
          onChange={setResult}
          options={[{ value: '', label: 'All' }, ...(Object.keys(OUTCOME) as OutcomeState[]).map((s) => ({ value: s, label: OUTCOME[s].label }))]}
        />
      </Card>
      <QueryState
        query={q}
        isEmpty={() => filtered.length === 0}
        empty={
          <Card>
            <EmptyState
              icon={<Sparkles className="h-5 w-5" aria-hidden />}
              title={(q.data?.data.length ?? 0) === 0 ? 'No trade candidates yet' : 'No signals match your filters'}
              description={
                (q.data?.data.length ?? 0) === 0 ? (
                  <>
                    Signals will appear here once the Python strategy engine publishes candidates to <span className="num">GET /analysis/signals</span>. AURUM AI
                    does not generate placeholder signals.
                  </>
                ) : undefined
              }
              action={
                <div className="flex flex-wrap justify-center gap-1.5">
                  {(Object.keys(SIGNAL_STATUS) as SignalStatus[]).map((s) => (
                    <Badge key={s} tone={SIGNAL_STATUS[s].tone}>
                      {SIGNAL_STATUS[s].label}
                    </Badge>
                  ))}
                </div>
              }
            />
          </Card>
        }
      >
        {() => (
          <div className="grid gap-4 md:grid-cols-2 2xl:grid-cols-3">
            {filtered.map((s) => (
              <SignalCard key={s.id} s={s} digits={demoProfile(s.instrument).digits} onOpen={(action) => setOpen({ signal: s, action })} />
            ))}
          </div>
        )}
      </QueryState>
      <SignalDrawer id={open?.signal.id ?? null} digits={open ? demoProfile(open.signal.instrument).digits : undefined} action={open?.action} onClose={() => setOpen(null)} />
    </div>
  );
}
