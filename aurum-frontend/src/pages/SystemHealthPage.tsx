import { useState } from 'react';
import { PageHeader } from '@/components/common/PageHeader';
import { Tabs } from '@/components/common/Tabs';
import { Button } from '@/components/common/Button';
import { SignInRequired } from '@/pages/ApprovalsPage';
import { AlertsPanel, HealthPanel, IncidentsPanel, ReliabilityPanel, WorkflowsPanel } from '@/components/monitoring/OpsPanels';
import { useRunMonitoring } from '@/hooks/useMonitoring';
import { canServer, useAuthStore } from '@/stores/authStore';
import { toast } from '@/stores/toastStore';
import { describeError } from '@/utils/errors';

type Tab = 'health' | 'alerts' | 'incidents' | 'workflows' | 'reliability';
const TABS: { id: Tab; label: string }[] = [
  { id: 'health', label: 'Module health' },
  { id: 'alerts', label: 'Alerts' },
  { id: 'incidents', label: 'Incidents' },
  { id: 'workflows', label: 'Workflows & errors' },
  { id: 'reliability', label: 'Reliability' },
];

/**
 * Module 10 Engine B: functional health of Modules 01-09 and n8n, alerts, incidents, workflow reliability and the error
 * index. Alerts only report: nothing here stops, starts or changes trading (the kill switch stays in Trade Execution).
 */
export default function SystemHealthPage({ initialTab = 'health' }: { initialTab?: Tab }) {
  const user = useAuthStore((s) => s.user);
  const [tab, setTab] = useState<Tab>(initialTab);
  const run = useRunMonitoring();
  const canRun = canServer(user, 'orchestration:operate');
  const description = 'Whether each AURUM module is doing its job, checked every few minutes from its own records, with alerts and incidents.';
  if (user?.mode !== 'server') {
    return (
      <div className="flex flex-col gap-5">
        <PageHeader eyebrow="Intelligence Centre" title="System Health" description={description} />
        <SignInRequired what="System health and alerts" />
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        eyebrow="Intelligence Centre"
        title="System Health"
        description={description}
        actions={
          canRun && (
            <Button
              size="sm"
              variant="secondary"
              loading={run.isPending}
              onClick={() =>
                run.mutate(undefined, {
                  onSuccess: () => toast({ tone: 'success', title: 'Checks finished' }),
                  onError: (e) => toast({ tone: 'error', title: 'Could not run the checks', description: describeError(e).description }),
                })
              }
            >
              Check now
            </Button>
          )
        }
      />
      <Tabs label="System health sections" tabs={TABS} value={tab} onChange={setTab} />
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === 'health' && <HealthPanel />}
        {tab === 'alerts' && <AlertsPanel />}
        {tab === 'incidents' && <IncidentsPanel />}
        {tab === 'workflows' && <WorkflowsPanel />}
        {tab === 'reliability' && <ReliabilityPanel />}
      </div>
    </div>
  );
}
