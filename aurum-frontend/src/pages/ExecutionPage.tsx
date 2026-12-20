import { useState } from 'react';
import { PageHeader } from '@/components/common/PageHeader';
import { Badge } from '@/components/common/Badge';
import { DataSourceBadge } from '@/components/common/DataSourceBadge';
import { Tabs } from '@/components/common/Tabs';
import { SignInRequired } from '@/pages/ApprovalsPage';
import {
  ModeBadge,
  MonitorPanel,
  OverviewPanel,
  PositionsPanel,
  ProtectionPanel,
  ReconciliationPanel,
  RequestDrawer,
} from '@/components/execution/Panels';
import { useExecOverview } from '@/hooks/useExecution';
import { useAuthStore } from '@/stores/authStore';

type Tab = 'overview' | 'monitor' | 'positions' | 'reconciliation' | 'protection';
const TABS: { id: Tab; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'monitor', label: 'Execution Monitor' },
  { id: 'positions', label: 'Positions & Orders' },
  { id: 'reconciliation', label: 'Reconciliation' },
  { id: 'protection', label: 'Protection' },
];

/**
 * Module 09 dashboard (DEMO accounts only). It shows what Module 09 did with each approved trade and lets a person stop
 * execution or settle an unknown outcome. There is deliberately no button that places an order: orders come only from
 * Module 07 approvals, re-checked by Module 06 at the moment of sending.
 */
export default function ExecutionPage() {
  const user = useAuthStore((s) => s.user);
  const [tab, setTab] = useState<Tab>('overview');
  const [open, setOpen] = useState<string | null>(null);
  const overview = useExecOverview();
  const description =
    'Sends approved trades to the DEMO account after re-checking the approval, the risk decision, the price and the account. Live trading is disabled.';

  if (user?.mode !== 'server') {
    return (
      <div className="flex flex-col gap-5">
        <PageHeader eyebrow="Trading" title="Trade Execution" description={description} />
        <SignInRequired what="Trade execution controls" />
      </div>
    );
  }
  const o = overview.data?.data;
  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        eyebrow="Trading"
        title="Trade Execution"
        description={description}
        actions={
          <div className="flex items-center gap-2">
            {o && <ModeBadge mode={o.health.mode} />}
            <Badge tone="gold">DEMO</Badge>
            <DataSourceBadge source={overview.data?.source} fetchedAt={overview.data?.fetchedAt} />
          </div>
        }
      />
      <Tabs label="Execution sections" tabs={TABS} value={tab} onChange={setTab} />
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === 'overview' && <OverviewPanel onOpen={setOpen} />}
        {tab === 'monitor' && <MonitorPanel onOpen={setOpen} />}
        {tab === 'positions' && <PositionsPanel />}
        {tab === 'reconciliation' && <ReconciliationPanel onOpen={setOpen} />}
        {tab === 'protection' && <ProtectionPanel />}
      </div>
      <RequestDrawer id={open} onClose={() => setOpen(null)} />
    </div>
  );
}
