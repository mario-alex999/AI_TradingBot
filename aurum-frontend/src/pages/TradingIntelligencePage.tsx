import { useState } from 'react';
import { PageHeader } from '@/components/common/PageHeader';
import { Tabs } from '@/components/common/Tabs';
import { SignInRequired } from '@/pages/ApprovalsPage';
import { FilterBar } from '@/components/monitoring/Shared';
import {
  AiPanel,
  AttributionPanel,
  ExecutionPanel,
  OverviewPanel,
  PerformancePanel,
  PortfolioPanel,
  TradesPanel,
} from '@/components/monitoring/TradingPanels';
import { useAuthStore } from '@/stores/authStore';
import type { AnalyticsFilters } from '@/types/monitoring';

type Tab = 'overview' | 'performance' | 'attribution' | 'trades' | 'ai' | 'execution' | 'portfolio';
const TABS: { id: Tab; label: string }[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'performance', label: 'Performance' },
  { id: 'attribution', label: 'Strategy & instrument' },
  { id: 'trades', label: 'Trades' },
  { id: 'ai', label: 'AI intelligence' },
  { id: 'execution', label: 'Execution quality' },
  { id: 'portfolio', label: 'Portfolio' },
];

/**
 * Module 10 Engine A. Every figure is computed by the backend from broker-confirmed records (closed positions, account
 * snapshots) traced back to the Module 07 approval; nothing here can trade or change a setting. Analytics are kept apart
 * from strategy changes: no result on this page is fed back into Modules 03-06 automatically.
 */
export default function TradingIntelligencePage() {
  const user = useAuthStore((s) => s.user);
  const [tab, setTab] = useState<Tab>('overview');
  const [f, setF] = useState<AnalyticsFilters>({ environment: 'DEMO', days: 90 });
  const description = 'Results of the trades AURUM sent, from broker-confirmed records. Small samples are labelled, and figures that cannot be computed show N/A.';
  if (user?.mode !== 'server') {
    return (
      <div className="flex flex-col gap-5">
        <PageHeader eyebrow="Intelligence Centre" title="Trading Intelligence" description={description} />
        <SignInRequired what="Trading results" />
      </div>
    );
  }
  const filters = tab === 'execution' || tab === 'portfolio' ? null : <FilterBar value={f} onChange={setF} />;
  return (
    <div className="flex flex-col gap-5">
      <PageHeader eyebrow="Intelligence Centre" title="Trading Intelligence" description={description} />
      <Tabs label="Trading intelligence sections" tabs={TABS} value={tab} onChange={setTab} />
      {filters}
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`}>
        {tab === 'overview' && <OverviewPanel f={f} />}
        {tab === 'performance' && <PerformancePanel f={f} />}
        {tab === 'attribution' && <AttributionPanel f={f} />}
        {tab === 'trades' && <TradesPanel f={f} />}
        {tab === 'ai' && <AiPanel f={f} />}
        {tab === 'execution' && <ExecutionPanel days={30} />}
        {tab === 'portfolio' && <PortfolioPanel />}
      </div>
    </div>
  );
}
