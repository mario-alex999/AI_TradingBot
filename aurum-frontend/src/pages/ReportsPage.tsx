import { useState } from 'react';
import { Download } from 'lucide-react';
import { PageHeader } from '@/components/common/PageHeader';
import { Badge } from '@/components/common/Badge';
import { Button } from '@/components/common/Button';
import { DataTable, type Column } from '@/components/common/DataTable';
import { Drawer } from '@/components/common/Drawer';
import { EmptyState } from '@/components/common/EmptyState';
import { QueryState } from '@/components/common/QueryState';
import { Select } from '@/components/common/Select';
import { SignInRequired } from '@/pages/ApprovalsPage';
import { DataBadge, EnvBadge, Section } from '@/components/monitoring/Shared';
import { ENVIRONMENTS, label } from '@/components/monitoring/format';
import { useGenerateReport, useReport, useReports } from '@/hooks/useMonitoring';
import { downloadReportCsv } from '@/services/monitoringService';
import { canServer, useAuthStore } from '@/stores/authStore';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';
import { formatDateTime } from '@/utils/format';
import { REPORT_KINDS, type ReportHead } from '@/types/monitoring';

/** Module 10 reports: frozen at generation time, so a later data correction never silently changes a past report. */
export default function ReportsPage() {
  const user = useAuthStore((s) => s.user);
  const q = useReports();
  const gen = useGenerateReport();
  const [kind, setKind] = useState('weekly');
  const [env, setEnv] = useState('DEMO');
  const [open, setOpen] = useState<string | null>(null);
  const can = canServer(user, 'monitoring:respond');
  const description = 'Daily reports are written automatically after each day closes (Africa/Lagos time). Each report keeps the figures it had when it was made.';
  if (user?.mode !== 'server') {
    return (
      <div className="flex flex-col gap-5">
        <PageHeader eyebrow="Intelligence Centre" title="Reports" description={description} />
        <SignInRequired what="Reports" />
      </div>
    );
  }
  const cols: Column<ReportHead>[] = [
    { key: 'at', header: 'Generated', cell: (r) => <span className="num text-xs">{formatDateTime(r.generatedAt)}</span>, sortValue: (r) => r.generatedAt },
    { key: 'title', header: 'Report', cell: (r) => r.title },
    { key: 'env', header: 'Environment', cell: (r) => <EnvBadge env={r.environment} /> },
    { key: 'q', header: 'Data', cell: (r) => <DataBadge status={r.dataStatus} /> },
    { key: 'by', header: 'By', cell: (r) => (r.scheduled ? <Badge>Scheduled</Badge> : r.generatedBy) },
  ];
  return (
    <div className="flex flex-col gap-5">
      <PageHeader eyebrow="Intelligence Centre" title="Reports" description={description} />
      {can && (
        <Section title="New report" subtitle="Covers the last complete period of the chosen kind.">
          <div className="flex flex-wrap items-end gap-3">
            <Select label="Kind" value={kind} options={REPORT_KINDS.map((k) => ({ value: k, label: label(k) }))} onChange={setKind} />
            <Select label="Results from" value={env} options={ENVIRONMENTS} onChange={setEnv} />
            <Button
              loading={gen.isPending}
              onClick={() =>
                gen.mutate(
                  { kind, environment: env },
                  {
                    onSuccess: (r) => {
                      toast({ tone: 'success', title: 'Report generated', description: r.title });
                      setOpen(r.reportId);
                    },
                    onError: (e) => toast({ tone: 'error', title: 'Could not generate', description: describeError(e).description }),
                  },
                )
              }
            >
              Generate
            </Button>
          </div>
        </Section>
      )}
      <Section title="Reports">
        <QueryState query={q} isEmpty={(d) => !d?.data}>
          {(d) => (
            <DataTable columns={cols} rows={d!.data!.items} rowKey={(r) => r.reportId} onRowClick={(r) => setOpen(r.reportId)} rowLabel={(r) => `Open ${r.title}`} dense
              initialSort={{ key: 'at', dir: 'desc' }} empty={<EmptyState compact title="No reports yet" description="The first daily report is written after the first full day of monitoring." />} />
          )}
        </QueryState>
      </Section>
      <ReportDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}

function ReportDrawer({ id, onClose }: { id: string | null; onClose: () => void }) {
  const q = useReport(id);
  const r = q.data?.data;
  const summary = (r?.content?.summary ?? null) as Record<string, unknown> | null;
  return (
    <Drawer open={!!id} title={r?.title ?? 'Report'} subtitle={r ? `${formatDateTime(r.periodStart)} – ${formatDateTime(r.periodEnd)} · ${r.timezone}` : undefined} onClose={onClose} width="w-[min(94vw,560px)]">
      {r && (
        <div className="flex flex-col gap-4 text-sm">
          <div className="flex flex-wrap items-center gap-2">
            <EnvBadge env={r.environment} />
            <DataBadge status={r.dataStatus} />
            <Button
              size="sm"
              variant="secondary"
              icon={<Download className="h-4 w-4" aria-hidden />}
              onClick={() => downloadReportCsv(r.reportId).catch((e) => toast({ tone: 'error', title: 'Download failed', description: describeError(e).description }))}
            >
              Download CSV
            </Button>
          </div>
          {summary && (
            <dl className="grid grid-cols-2 gap-2">
              {Object.entries(summary).map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="text-ink-muted">{label(k.replace(/([A-Z])/g, '_$1'))}</dt>
                  <dd className="num">{v == null ? 'N/A' : String(v)}</dd>
                </div>
              ))}
            </dl>
          )}
          <p className="text-xs text-ink-muted">Calculation {r.calculationVersion}. PDF and Excel export are not available yet; the CSV opens in Excel.</p>
        </div>
      )}
    </Drawer>
  );
}
