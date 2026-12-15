import React, { Suspense, lazy, useEffect, useState } from 'react'
import { Layout } from './components/Layout'
import { LiveExecutionPage } from './pages/LiveExecutionPage'
import { OverviewPage } from './pages/OverviewPage'
import type { PageId } from './types/qa'

const NewTestPage = lazy(() => import('./pages/NewTestPage').then((m) => ({ default: m.NewTestPage })))
const HistoryPage = lazy(() => import('./pages/HistoryPage').then((m) => ({ default: m.HistoryPage })))
const ScreenshotsPage = lazy(() => import('./pages/ScreenshotsPage').then((m) => ({ default: m.ScreenshotsPage })))
const ReportsPage = lazy(() => import('./pages/ReportsPage').then((m) => ({ default: m.ReportsPage })))
const AnalyticsPage = lazy(() => import('./pages/AnalyticsPage').then((m) => ({ default: m.AnalyticsPage })))
const SettingsPage = lazy(() => import('./pages/SettingsPage').then((m) => ({ default: m.SettingsPage })))

export const App: React.FC = () => {
  const [selectedRunId, setSelectedRunId] = useState(() => new URLSearchParams(window.location.search).get('liveRun'))
  const [activePage, setActivePage] = useState<PageId>(() => selectedRunId ? 'live' : 'overview')
  const [overviewRefresh, setOverviewRefresh] = useState(0)
  const [overviewLoading, setOverviewLoading] = useState(false)

  useEffect(() => {
    const url = new URL(window.location.href)
    if (activePage === 'live' && selectedRunId) url.searchParams.set('liveRun', selectedRunId)
    else url.searchParams.delete('liveRun')
    if (url.href !== window.location.href) window.history.replaceState(window.history.state, '', url)
  }, [activePage, selectedRunId])

  const handleSelectRun = (runId: string, targetPage: PageId = 'reports') => {
    setSelectedRunId(runId)
    setActivePage(targetPage)
  }

  const handleExecutionStarted = (runId: string) => {
    setSelectedRunId(runId)
    setActivePage('live')
  }

  return (
    <Layout
      activePage={activePage}
      onNavigate={setActivePage}
      activeRunId={selectedRunId}
      onRefreshOverview={() => setOverviewRefresh((n) => n + 1)}
      overviewRefreshing={overviewLoading}
    >
      {activePage === 'overview' && (
        <OverviewPage
          onNavigate={setActivePage}
          onSelectRun={handleSelectRun}
          refreshSignal={overviewRefresh}
          onLoadingChange={setOverviewLoading}
        />
      )}
      {activePage === 'live' && (
        <LiveExecutionPage
          runId={selectedRunId}
          onNavigate={setActivePage}
          onSelectRun={handleSelectRun}
        />
      )}
      <Suspense fallback={<div className="p-6 text-sm text-slate-500">Loading page...</div>}>
        {activePage === 'new-test' && (
          <NewTestPage onStarted={handleExecutionStarted} onNavigate={setActivePage} />
        )}
        {activePage === 'history' && <HistoryPage onSelectRun={handleSelectRun} />}
        {activePage === 'screenshots' && (
          <ScreenshotsPage initialRunId={selectedRunId} onSelectRun={handleSelectRun} />
        )}
        {activePage === 'reports' && (
          <ReportsPage runId={selectedRunId} onSelectRun={handleSelectRun} />
        )}
        {activePage === 'analytics' && <AnalyticsPage />}
        {activePage === 'settings' && <SettingsPage />}
      </Suspense>
    </Layout>
  )
}

export default App
