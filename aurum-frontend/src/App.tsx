import { lazy } from 'react';
import { useApplyTheme } from '@/theme/theme';
import { Navigate, Route, Routes } from 'react-router-dom';
import { AppLayout } from '@/components/layout/AppLayout';
import { RequireAuth, RequirePermission } from '@/components/layout/ProtectedRoute';
import { Toaster } from '@/components/common/Toaster';
import { useSessionBootstrap } from '@/hooks/useSession';
import { useApprovalStream } from '@/hooks/useApprovals';
import DashboardPage from '@/pages/DashboardPage';
import LoginPage from '@/pages/LoginPage';

// Secondary pages are code-split for fast first paint.
const MarketOverviewPage = lazy(() => import('@/pages/MarketOverviewPage'));
const InstrumentDetailPage = lazy(() => import('@/pages/InstrumentDetailPage'));
const ChartsPage = lazy(() => import('@/pages/ChartsPage'));
const MarketStructurePage = lazy(() => import('@/pages/MarketStructurePage'));
const InstitutionalIntelligencePage = lazy(() => import('@/pages/InstitutionalIntelligencePage'));
const COTAnalysisPage = lazy(() => import('@/pages/COTAnalysisPage'));
const TradingSessionsPage = lazy(() => import('@/pages/TradingSessionsPage'));
const MarketIntelligencePage = lazy(() => import('@/pages/MarketIntelligencePage'));
const NewsImpactPage = lazy(() => import('@/pages/NewsImpactPage'));
const AIEnginePage = lazy(() => import('@/pages/AIEnginePage'));
const AISignalsPage = lazy(() => import('@/pages/AISignalsPage'));
const TradeManagementPage = lazy(() => import('@/pages/TradeManagementPage'));
const RiskManagementPage = lazy(() => import('@/pages/RiskManagementPage'));
const BacktestingPage = lazy(() => import('@/pages/BacktestingPage'));
const PerformancePage = lazy(() => import('@/pages/PerformancePage'));
const DataCentrePage = lazy(() => import('@/pages/DataCentrePage'));
const AgentCentrePage = lazy(() => import('@/pages/AgentCentrePage'));
const NotificationsPage = lazy(() => import('@/pages/NotificationsPage'));
const OrchestrationPage = lazy(() => import('@/pages/OrchestrationPage'));
const SettingsPage = lazy(() => import('@/pages/SettingsPage'));
const NotFoundPage = lazy(() => import('@/pages/NotFoundPage'));
const ApprovalsPage = lazy(() => import('@/pages/ApprovalsPage'));
const ApprovalDetailPage = lazy(() => import('@/pages/ApprovalDetailPage'));
const ExecutionPage = lazy(() => import('@/pages/ExecutionPage'));
const TradingIntelligencePage = lazy(() => import('@/pages/TradingIntelligencePage'));
const SystemHealthPage = lazy(() => import('@/pages/SystemHealthPage'));
const ReportsPage = lazy(() => import('@/pages/ReportsPage'));

export default function App() {
  useApplyTheme();
  useSessionBootstrap();
  useApprovalStream();
  return (
    <>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          element={
            <RequireAuth>
              <AppLayout />
            </RequireAuth>
          }
        >
          <Route index element={<DashboardPage />} />
          <Route path="market" element={<MarketOverviewPage />} />
          <Route path="market/:symbol" element={<InstrumentDetailPage />} />
          <Route path="charts" element={<ChartsPage />} />
          <Route path="structure" element={<MarketStructurePage />} />
          <Route path="institutional" element={<InstitutionalIntelligencePage />} />
          <Route path="cot" element={<COTAnalysisPage />} />
          <Route path="sessions" element={<TradingSessionsPage />} />
          <Route path="intelligence" element={<MarketIntelligencePage />} />
          <Route path="news" element={<NewsImpactPage />} />
          <Route path="ai-engine" element={<RequirePermission permission="view:trading"><AIEnginePage /></RequirePermission>} />
          <Route path="signals" element={<RequirePermission permission="view:trading"><AISignalsPage /></RequirePermission>} />
          <Route path="trades" element={<RequirePermission permission="view:trading"><TradeManagementPage /></RequirePermission>} />
          <Route path="approvals" element={<RequirePermission permission="view:dashboard"><ApprovalsPage /></RequirePermission>} />
          <Route path="approvals/:id" element={<RequirePermission permission="view:dashboard"><ApprovalDetailPage /></RequirePermission>} />
          <Route path="execution" element={<RequirePermission permission="view:trading"><ExecutionPage /></RequirePermission>} />
          <Route path="risk" element={<RequirePermission permission="view:risk"><RiskManagementPage /></RequirePermission>} />
          <Route path="backtesting" element={<RequirePermission permission="view:trading"><BacktestingPage /></RequirePermission>} />
          <Route path="performance" element={<RequirePermission permission="view:trading"><PerformancePage /></RequirePermission>} />
          <Route path="insights" element={<RequirePermission permission="view:trading"><TradingIntelligencePage /></RequirePermission>} />
          <Route path="system-health" element={<RequirePermission permission="view:dashboard"><SystemHealthPage /></RequirePermission>} />
          <Route path="reports" element={<RequirePermission permission="view:dashboard"><ReportsPage /></RequirePermission>} />
          <Route path="data" element={<DataCentrePage />} />
          <Route path="agents" element={<RequirePermission permission="view:system"><AgentCentrePage /></RequirePermission>} />
          <Route path="notifications" element={<NotificationsPage />} />
          <Route path="orchestration" element={<RequirePermission permission="view:dashboard"><OrchestrationPage /></RequirePermission>} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="dashboard" element={<Navigate to="/" replace />} />
          <Route path="*" element={<NotFoundPage />} />
        </Route>
      </Routes>
      <Toaster />
    </>
  );
}
