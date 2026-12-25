import type { ReactNode } from 'react';
import { Badge, type Tone } from '@/components/common/Badge';
import { Card, CardBody, CardHeader } from '@/components/common/Card';
import { Select } from '@/components/common/Select';
import { ENVIRONMENTS, label } from './format';
import type { AnalyticsFilters, DataStatus, Environment, HealthStatus, Sample, Severity } from '@/types/monitoring';

const ENV_TONE: Record<Environment, Tone> = { DEMO: 'gold', LIVE: 'down', SIMULATION: 'info', BACKTEST: 'info' };
const ENV_TEXT: Record<Environment, string> = { DEMO: 'Demo account', LIVE: 'Live account', SIMULATION: 'Simulated', BACKTEST: 'Backtest' };
export function EnvBadge({ env }: { env: Environment }) {
  return <Badge tone={ENV_TONE[env]}>{ENV_TEXT[env]}</Badge>;
}

const DATA_TONE: Record<DataStatus, Tone> = { VALID: 'up', INCOMPLETE: 'warn', ESTIMATED: 'info', REQUIRES_RECONCILIATION: 'warn', INVALID: 'down' };
export function DataBadge({ status }: { status: DataStatus }) {
  return <Badge tone={DATA_TONE[status] ?? 'neutral'}>{status === 'VALID' ? 'Data valid' : label(status)}</Badge>;
}

const HEALTH_TONE: Record<HealthStatus, Tone> = { HEALTHY: 'up', DEGRADED: 'warn', UNAVAILABLE: 'down', UNKNOWN: 'neutral', MAINTENANCE: 'info' };
export function HealthBadge({ status }: { status: HealthStatus }) {
  return <Badge tone={HEALTH_TONE[status] ?? 'neutral'}>{label(status)}</Badge>;
}

const SEV_TONE: Record<Severity, Tone> = { INFO: 'neutral', LOW: 'info', MEDIUM: 'gold', HIGH: 'warn', CRITICAL: 'down' };
export function SeverityBadge({ severity }: { severity: Severity }) {
  return <Badge tone={SEV_TONE[severity] ?? 'neutral'}>{label(severity)}</Badge>;
}

export function SampleNote({ sample }: { sample: Sample | undefined }) {
  if (!sample || sample.sufficient || !sample.note) return null;
  return (
    <p className="rounded-md border border-warn/40 bg-warn/5 px-3 py-2 text-xs text-ink-muted" role="note">
      {sample.note}
    </p>
  );
}

export function Notes({ notes }: { notes: string[] | undefined }) {
  if (!notes?.length) return null;
  return (
    <ul className="flex flex-col gap-1 text-xs text-ink-muted">
      {notes.map((n) => (
        <li key={n}>• {n}</li>
      ))}
    </ul>
  );
}

export function Section({ title, subtitle, actions, children }: { title: string; subtitle?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <Card>
      <CardHeader title={title} subtitle={subtitle} actions={actions} />
      <CardBody>{children}</CardBody>
    </Card>
  );
}

const PERIODS = [
  { value: '7', label: 'Last 7 days' },
  { value: '30', label: 'Last 30 days' },
  { value: '90', label: 'Last 90 days' },
  { value: '365', label: 'Last 12 months' },
];

/** Environments are never mixed: one is always selected. */
export function FilterBar({ value, onChange, environments = true }: { value: AnalyticsFilters; onChange: (f: AnalyticsFilters) => void; environments?: boolean }) {
  return (
    <div className="flex flex-wrap items-end gap-3">
      {environments && (
        <Select label="Results from" value={value.environment} options={ENVIRONMENTS} onChange={(v) => onChange({ ...value, environment: v as Environment })} />
      )}
      <Select label="Period" value={String(value.days)} options={PERIODS} onChange={(v) => onChange({ ...value, days: Number(v) })} />
      <label className="flex flex-col gap-1 text-xs text-ink-muted">
        Instrument
        <input
          className="h-9 w-28 rounded-md border border-line-control bg-base-card px-2 text-sm text-ink"
          placeholder="All"
          value={value.instrument ?? ''}
          onChange={(e) => onChange({ ...value, instrument: e.target.value.toUpperCase() || undefined })}
        />
      </label>
    </div>
  );
}
