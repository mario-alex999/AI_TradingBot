import { useState } from 'react';
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { Badge } from '@/components/common/Badge';
import { Button } from '@/components/common/Button';
import { DataTable, type Column } from '@/components/common/DataTable';
import { Drawer } from '@/components/common/Drawer';
import { EmptyState } from '@/components/common/EmptyState';
import { MetricCard } from '@/components/common/MetricCard';
import { QueryState } from '@/components/common/QueryState';
import { ReasonDialog } from '@/components/orchestration/OrchBits';
import { ChartCard } from '@/components/analytics/ChartCard';
import { axisProps, gridProps, SERIES, tooltipProps } from '@/components/analytics/chartStyles';
import {
  useAcknowledgeAlert,
  useAlert,
  useAlerts,
  useErrors,
  useIncident,
  useIncidents,
  useMonitoringOverview,
  useReliability,
  useResolveAlert,
  useSuppressAlert,
  useUpdateIncident,
  useWorkflows,
} from '@/hooks/useMonitoring';
import { canServer, useAuthStore } from '@/stores/authStore';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';
import { formatDateTime } from '@/utils/format';
import type { Alert, ComponentHealth, ErrorRow, Incident, IncidentStatus, WorkflowStats } from '@/types/monitoring';
import { HealthBadge, Section, SeverityBadge } from './Shared';
import { label, na, pct } from './format';

const when = (iso: string | null | undefined) => <span className="num text-xs text-ink-muted">{iso ? formatDateTime(iso) : '—'}</span>;
const useCan = (p: string) => canServer(useAuthStore((s) => s.user), p);

// ---- system health ----------------------------------------------------------------------------------------------------------
export function HealthPanel() {
  const q = useMonitoringOverview();
  return (
    <QueryState query={q} isEmpty={(d) => !d?.data}>
      {(d) => {
        const o = d!.data!;
        const c = o.cards;
        return (
          <div className="flex flex-col gap-5">
            <section aria-label="System status" className="grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
              <MetricCard label="Overall" value={<HealthBadge status={c.overall} />} />
              <MetricCard label="Healthy" value={String(c.healthy)} hint={`${c.maintenance} in maintenance`} />
              <MetricCard label="Degraded" value={String(c.degraded)} tone={c.degraded ? 'down' : 'flat'} />
              <MetricCard label="Unavailable" value={String(c.unavailable)} tone={c.unavailable ? 'down' : 'flat'} />
              <MetricCard label="Active alerts" value={String(c.activeAlerts)} tone={c.activeAlerts ? 'down' : 'flat'} />
              <MetricCard label="Open incidents" value={String(c.activeIncidents)} tone={c.activeIncidents ? 'down' : 'flat'} />
            </section>
            <p className="text-xs text-ink-muted">
              Checked {formatDateTime(o.health.checkedAt)} · market {o.health.marketOpen ? 'open' : 'closed (price freshness is not judged)'}
              {o.health.watchdog?.at ? ` · last WF08-09 watchdog run ${formatDateTime(o.health.watchdog.at)} (${o.health.watchdog.overall ?? 'n/a'})` : ''}
            </p>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {o.health.items.map((m) => (
                <ComponentCard key={m.component} m={m} />
              ))}
            </div>
          </div>
        );
      }}
    </QueryState>
  );
}

function ComponentCard({ m }: { m: ComponentHealth }) {
  return (
    <div className="flex flex-col gap-2 rounded-lg border border-line bg-base-card p-4" data-testid={`component-${m.component}`}>
      <div className="flex items-center justify-between gap-2">
        <span className="font-medium">{m.name}</span>
        <HealthBadge status={m.status} />
      </div>
      <p className="text-xs text-ink-muted">{m.detail}</p>
      <div className="flex flex-wrap gap-x-3 text-xs text-ink-muted">
        <span>Last success: {m.lastSuccessAt ? formatDateTime(m.lastSuccessAt) : 'never'}</span>
        {m.module08Check && <span>Module 08 check: {m.module08Check.status}</span>}
      </div>
    </div>
  );
}

// ---- workflows and errors ---------------------------------------------------------------------------------------------------
export function WorkflowsPanel() {
  const q = useWorkflows();
  const e = useErrors();
  const cols: Column<WorkflowStats>[] = [
    { key: 'name', header: 'Workflow', cell: (r) => <span>{r.name} {r.core && <Badge tone="gold">core</Badge>}</span>, sortValue: (r) => r.name },
    { key: 'state', header: 'State', cell: (r) => label(r.state) },
    { key: 'runs', header: 'Runs', cell: (r) => r.executions, sortValue: (r) => r.executions, align: 'right' },
    { key: 'failed', header: 'Failed', cell: (r) => r.failed, sortValue: (r) => r.failed, align: 'right' },
    { key: 'rate', header: 'Failure rate', cell: (r) => (r.failureRate == null ? 'N/A' : pct(r.failureRate * 100)), sortValue: (r) => r.failureRate, align: 'right' },
    { key: 'dur', header: 'Avg duration', cell: (r) => na(r.averageDurationSeconds, 1, ' s'), align: 'right' },
    { key: 'ok', header: 'Last success', cell: (r) => when(r.lastSuccessAt) },
    { key: 'err', header: 'Top error', cell: (r) => <span className="text-xs text-ink-muted">{r.errors[0]?.error ?? '—'}</span> },
  ];
  const errCols: Column<ErrorRow>[] = [
    { key: 'at', header: 'When', cell: (r) => when(r.at), sortValue: (r) => r.at },
    { key: 'm', header: 'Module', cell: (r) => label(r.module) },
    { key: 's', header: 'Severity', cell: (r) => <Badge tone={r.severity !== 'WARNING' ? 'down' : 'warn'}>{label(r.severity)}</Badge> },
    { key: 'c', header: 'Code', cell: (r) => <span className="num text-xs">{r.code ?? '—'}</span> },
    { key: 'msg', header: 'Message', cell: (r) => <span className="text-xs">{r.message}</span> },
    { key: 'ref', header: 'Reference', cell: (r) => <span className="num text-xs text-ink-muted">{r.correlationId ?? r.ref ?? '—'}</span> },
  ];
  return (
    <div className="flex flex-col gap-5">
      <Section title="Workflow reliability" subtitle="Module 08 executions over the last 7 days">
        <QueryState query={q} isEmpty={(d) => !d?.data}>
          {(d) => <DataTable columns={cols} rows={d!.data!.items} rowKey={(r) => r.workflowId} dense empty={<EmptyState compact title="No workflows registered" />} />}
        </QueryState>
      </Section>
      <QueryState query={e} isEmpty={(d) => !d?.data}>
        {(d) => (
          <>
            <ChartCard title="Errors per day" empty={d!.data!.trend.length === 0} emptyTitle="No errors in the last 7 days" height={180}>
              <ResponsiveContainer>
                <BarChart data={d!.data!.trend}>
                  <CartesianGrid {...gridProps} />
                  <XAxis dataKey="day" {...axisProps} />
                  <YAxis {...axisProps} width={32} allowDecimals={false} />
                  <Tooltip {...tooltipProps} />
                  <Bar dataKey="errors" fill={SERIES.down} fillOpacity={0.7} />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>
            <Section title="Error log" subtitle="Failures recorded by Modules 01, 02, 07, 08 and 09, with their correlation ids">
              <DataTable columns={errCols} rows={d!.data!.items} rowKey={(r) => `${r.module}|${r.at}|${r.ref}|${r.code}`} dense initialSort={{ key: 'at', dir: 'desc' }}
                empty={<EmptyState compact title="No errors recorded" />} />
            </Section>
          </>
        )}
      </QueryState>
    </div>
  );
}

export function ReliabilityPanel() {
  const q = useReliability(30);
  return (
    <Section title="Availability over 30 days" subtitle="From Module 10's own health checks; time before the first check is not counted">
      <QueryState query={q} isEmpty={(d) => !d?.data}>
        {(d) => (
          <div className="flex flex-col gap-3">
            <DataTable
              rows={d!.data!.items}
              rowKey={(r) => r.component}
              dense
              columns={[
                { key: 'n', header: 'Component', cell: (r) => r.name },
                { key: 'o', header: 'Observed', cell: (r) => na(r.observedHours, 1, ' h'), align: 'right' },
                { key: 'a', header: 'Availability', cell: (r) => pct(r.availabilityPct, 2), align: 'right' },
                { key: 't', header: 'Target', cell: (r) => pct(r.targetPct, 1), align: 'right' },
                {
                  key: 'm',
                  header: 'Meets target',
                  cell: (r) => (r.meetsTarget == null ? 'N/A' : r.meetsTarget ? <Badge tone="up">Yes</Badge> : <Badge tone="down">No</Badge>),
                },
                { key: 'x', header: 'Outages', cell: (r) => r.outages, align: 'right' },
                { key: 'b', header: 'Error budget used', cell: (r) => pct(r.errorBudgetUsedPct, 0), align: 'right' },
              ]}
            />
            <p className="text-xs text-ink-muted">{d!.data!.note}</p>
          </div>
        )}
      </QueryState>
    </Section>
  );
}

// ---- alerts -----------------------------------------------------------------------------------------------------------------
export function AlertsPanel() {
  const [showResolved, setShowResolved] = useState(false);
  const [open, setOpen] = useState<number | null>(null);
  const q = useAlerts(showResolved ? undefined : ['OPEN', 'ACKNOWLEDGED', 'SUPPRESSED']);
  const cols: Column<Alert>[] = [
    { key: 'sev', header: 'Severity', cell: (r) => <SeverityBadge severity={r.severity} /> },
    { key: 'title', header: 'Alert', cell: (r) => r.title },
    { key: 'cat', header: 'Type', cell: (r) => label(r.category) },
    { key: 'status', header: 'Status', cell: (r) => label(r.status) },
    { key: 'n', header: 'Seen', cell: (r) => `${r.occurrences}×`, align: 'right' },
    { key: 'last', header: 'Last seen', cell: (r) => when(r.lastSeenAt) },
  ];
  return (
    <Section
      title="Alerts"
      subtitle="Alerts report conditions only. They never place, change or close a trade."
      actions={
        <label className="flex items-center gap-2 text-xs text-ink-muted">
          <input type="checkbox" checked={showResolved} onChange={(e) => setShowResolved(e.target.checked)} /> Show resolved
        </label>
      }
    >
      <QueryState query={q} isEmpty={(d) => !d?.data}>
        {(d) => (
          <DataTable columns={cols} rows={d!.data!.items} rowKey={(r) => String(r.id)} onRowClick={(r) => setOpen(r.id)} rowLabel={(r) => `Open alert ${r.title}`} dense
            empty={<EmptyState compact title="No active alerts" description="Module 10 checks every few minutes and opens an alert when a rule is breached." />} />
        )}
      </QueryState>
      <AlertDrawer id={open} onClose={() => setOpen(null)} />
    </Section>
  );
}

function AlertDrawer({ id, onClose }: { id: number | null; onClose: () => void }) {
  const q = useAlert(id);
  const can = useCan('monitoring:respond');
  const ack = useAcknowledgeAlert();
  const resolve = useResolveAlert();
  const suppress = useSuppressAlert();
  const [dialog, setDialog] = useState<'resolve' | 'suppress' | null>(null);
  const a = q.data?.data;
  const done = (msg: string) => () => {
    toast({ tone: 'success', title: msg });
    setDialog(null);
  };
  const fail = (e: unknown) => toast({ tone: 'error', title: 'Could not save', description: describeError(e).description });
  return (
    <Drawer open={id != null} title={a?.title ?? 'Alert'} subtitle={a ? `${label(a.ruleId)} · ${a.subject}` : undefined} onClose={onClose} width="w-[min(94vw,520px)]">
      {a && (
        <div className="flex flex-col gap-4 text-sm">
          <div className="flex flex-wrap gap-2">
            <SeverityBadge severity={a.severity} />
            <Badge>{label(a.status)}</Badge>
            {a.incidentId && <Badge tone="down">Incident</Badge>}
          </div>
          <p>{a.detail}</p>
          <dl className="grid grid-cols-2 gap-2 text-xs text-ink-muted">
            <dt>First seen</dt>
            <dd>{formatDateTime(a.firstSeenAt)}</dd>
            <dt>Last seen</dt>
            <dd>{formatDateTime(a.lastSeenAt)}</dd>
            <dt>Acknowledged</dt>
            <dd>{a.acknowledgedBy ? `${a.acknowledgedBy}, ${formatDateTime(a.acknowledgedAt)}` : '—'}</dd>
            <dt>Resolution</dt>
            <dd>{a.resolution ?? '—'}</dd>
          </dl>
          {can && a.status !== 'RESOLVED' && (
            <div className="flex flex-wrap gap-2">
              {a.status === 'OPEN' && (
                <Button size="sm" loading={ack.isPending} onClick={() => ack.mutate({ id: a.id }, { onSuccess: done('Alert acknowledged'), onError: fail })}>
                  Acknowledge
                </Button>
              )}
              <Button size="sm" variant="secondary" onClick={() => setDialog('suppress')}>
                Suppress 1 hour
              </Button>
              <Button size="sm" variant="secondary" onClick={() => setDialog('resolve')}>
                Resolve
              </Button>
            </div>
          )}
          <section aria-label="Alert history">
            <h3 className="eyebrow mb-2">History</h3>
            <ol className="flex flex-col gap-1 text-xs">
              {(q.data?.data?.events ?? []).map((e, i) => (
                <li key={i}>
                  <span className="num text-ink-muted">{formatDateTime(e.at)}</span> {label(e.action)} by {e.actor}
                  {e.note ? `: ${e.note}` : ''}
                </li>
              ))}
            </ol>
          </section>
          <ReasonDialog
            open={dialog === 'resolve'}
            title="Resolve alert"
            description="Say what was done. If the condition is still present, Module 10 raises the alert again."
            confirmLabel="Resolve"
            pending={resolve.isPending}
            error={resolve.error}
            onClose={() => setDialog(null)}
            onSubmit={(note) => resolve.mutate({ id: a.id, note }, { onSuccess: done('Alert resolved'), onError: fail })}
          />
          <ReasonDialog
            open={dialog === 'suppress'}
            title="Suppress alert for 1 hour"
            description="The alert keeps updating but sends no notification until the hour is over."
            confirmLabel="Suppress"
            pending={suppress.isPending}
            error={suppress.error}
            onClose={() => setDialog(null)}
            onSubmit={(note) => suppress.mutate({ id: a.id, minutes: 60, note }, { onSuccess: done('Alert suppressed'), onError: fail })}
          />
        </div>
      )}
    </Drawer>
  );
}

// ---- incidents --------------------------------------------------------------------------------------------------------------
const NEXT: Record<IncidentStatus, IncidentStatus[]> = {
  OPEN: ['ACKNOWLEDGED', 'INVESTIGATING', 'MITIGATING', 'RESOLVED'],
  ACKNOWLEDGED: ['INVESTIGATING', 'MITIGATING', 'RESOLVED'],
  INVESTIGATING: ['MITIGATING', 'RESOLVED'],
  MITIGATING: ['INVESTIGATING', 'RESOLVED'],
  RESOLVED: ['CLOSED', 'INVESTIGATING'],
  CLOSED: [],
};

export function IncidentsPanel() {
  const q = useIncidents();
  const [open, setOpen] = useState<string | null>(null);
  const cols: Column<Incident>[] = [
    { key: 'sev', header: 'Severity', cell: (r) => <SeverityBadge severity={r.severity} /> },
    { key: 't', header: 'Incident', cell: (r) => r.title },
    { key: 'c', header: 'Category', cell: (r) => label(r.category) },
    { key: 's', header: 'Status', cell: (r) => label(r.status) },
    { key: 'o', header: 'Opened', cell: (r) => when(r.openedAt), sortValue: (r) => r.openedAt },
    { key: 'd', header: 'Duration', cell: (r) => na(r.durationMinutes, 0, ' min'), align: 'right' },
  ];
  return (
    <Section title="Incidents" subtitle="A critical alert opens an incident automatically; people move it to resolved and closed.">
      <QueryState query={q} isEmpty={(d) => !d?.data}>
        {(d) => (
          <DataTable columns={cols} rows={d!.data!.items} rowKey={(r) => r.incidentId} onRowClick={(r) => setOpen(r.incidentId)} rowLabel={(r) => `Open incident ${r.title}`} dense
            initialSort={{ key: 'o', dir: 'desc' }} empty={<EmptyState compact title="No incidents" />} />
        )}
      </QueryState>
      <IncidentDrawer id={open} onClose={() => setOpen(null)} />
    </Section>
  );
}

function IncidentDrawer({ id, onClose }: { id: string | null; onClose: () => void }) {
  const q = useIncident(id);
  const can = useCan('monitoring:respond');
  const update = useUpdateIncident();
  const [to, setTo] = useState<IncidentStatus | null>(null);
  const i = q.data?.data;
  return (
    <Drawer open={!!id} title={i?.title ?? 'Incident'} subtitle={i ? `${label(i.category)} · detected by ${i.detectedBy}` : undefined} onClose={onClose} width="w-[min(94vw,560px)]">
      {i && (
        <div className="flex flex-col gap-4 text-sm">
          <div className="flex flex-wrap gap-2">
            <SeverityBadge severity={i.severity} />
            <Badge>{label(i.status)}</Badge>
          </div>
          {i.summary && <p>{i.summary}</p>}
          {can && NEXT[i.status].length > 0 && (
            <div className="flex flex-wrap gap-2">
              {NEXT[i.status].map((s) => (
                <Button key={s} size="sm" variant="secondary" onClick={() => setTo(s)}>
                  Mark {label(s).toLowerCase()}
                </Button>
              ))}
            </div>
          )}
          <section aria-label="Incident timeline">
            <h3 className="eyebrow mb-2">Timeline</h3>
            <ol className="flex flex-col gap-1 text-xs">
              {i.timeline.map((e, n) => (
                <li key={n}>
                  <span className="num text-ink-muted">{formatDateTime(e.at)}</span> {e.toStatus ? `→ ${label(e.toStatus)}` : label(e.kind)} by {e.actor}
                  {e.note ? `: ${e.note}` : ''}
                </li>
              ))}
            </ol>
          </section>
          <section aria-label="Post-incident report">
            <h3 className="eyebrow mb-2">Post-incident report</h3>
            <pre className="whitespace-pre-wrap rounded-md bg-base-raised p-3 text-xs">{i.report}</pre>
          </section>
          <ReasonDialog
            open={to != null}
            title={`Mark incident ${to ? label(to).toLowerCase() : ''}`}
            description={to === 'RESOLVED' ? 'Describe how it was resolved. This becomes the resolution notes of the report.' : 'Add a note for the timeline.'}
            confirmLabel="Save"
            pending={update.isPending}
            error={update.error}
            onClose={() => setTo(null)}
            onSubmit={(note) =>
              update.mutate(
                { id: i.incidentId, body: to === 'RESOLVED' ? { status: to, note, resolutionNotes: note } : { status: to ?? undefined, note } },
                {
                  onSuccess: () => {
                    toast({ tone: 'success', title: 'Incident updated' });
                    setTo(null);
                  },
                  onError: (e) => toast({ tone: 'error', title: 'Could not save', description: describeError(e).description }),
                },
              )
            }
          />
        </div>
      )}
    </Drawer>
  );
}
