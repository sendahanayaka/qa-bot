import React, { useEffect, useState } from 'react'
import { Layout } from './components/Layout'
import { AnalyticsPage } from './pages/AnalyticsPage'
import { HistoryPage } from './pages/HistoryPage'
import { LiveExecutionPage } from './pages/LiveExecutionPage'
import { NewTestPage } from './pages/NewTestPage'
import { OverviewPage } from './pages/OverviewPage'
import { ReportsPage } from './pages/ReportsPage'
import { ScreenshotsPage } from './pages/ScreenshotsPage'
import { SettingsPage } from './pages/SettingsPage'
import type { PageId } from './types/qa'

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
      {activePage === 'new-test' && (
        <NewTestPage onStarted={handleExecutionStarted} onNavigate={setActivePage} />
      )}
      {activePage === 'live' && (
        <LiveExecutionPage
          runId={selectedRunId}
          onNavigate={setActivePage}
          onSelectRun={handleSelectRun}
        />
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
    </Layout>
  )
}

export default App
