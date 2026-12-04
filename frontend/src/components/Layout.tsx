import React, { useState } from 'react'
import {
  Activity,
  BarChart3,
  Bot,
  Camera,
  FileWarning,
  GitBranch,
  History,
  LayoutDashboard,
  Menu,
  Monitor,
  PlayCircle,
  RefreshCw,
  Settings,
  X,
} from 'lucide-react'
import type { PageId } from '../types/qa'

interface NavItem {
  id: PageId
  label: string
  icon: React.ComponentType<{ className?: string }>
}

export const NAV_ITEMS: NavItem[] = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'new-test', label: 'New Test', icon: PlayCircle },
  { id: 'live', label: 'Live Execution', icon: Activity },
  { id: 'history', label: 'Test History', icon: History },
  { id: 'screenshots', label: 'Screenshots & Evidence', icon: Camera },
  { id: 'reports', label: 'Reports & Bug Analysis', icon: FileWarning },
  { id: 'workflows', label: 'Workflows', icon: GitBranch },
  { id: 'analytics', label: 'Analytics', icon: BarChart3 },
  { id: 'environment', label: 'Browser & Desktop', icon: Monitor },
  { id: 'settings', label: 'Settings', icon: Settings },
]

interface LayoutProps {
  activePage: PageId
  onNavigate: (page: PageId) => void
  activeRunId?: string | null
  onRefreshOverview?: () => void
  overviewRefreshing?: boolean
  children: React.ReactNode
}

export const Layout: React.FC<LayoutProps> = ({
  activePage,
  onNavigate,
  activeRunId,
  onRefreshOverview,
  overviewRefreshing = false,
  children,
}) => {
  const [mobileOpen, setMobileOpen] = useState(false)
  const currentNav = NAV_ITEMS.find((n) => n.id === activePage) || NAV_ITEMS[0]

  const handleSelect = (id: PageId) => {
    onNavigate(id)
    setMobileOpen(false)
  }

  return (
    <div className="min-h-screen flex bg-slate-50 text-slate-900">
      {/* Mobile backdrop */}
      {mobileOpen && (
        <div
          className="fixed inset-0 z-30 bg-slate-950/60 lg:hidden"
          onClick={() => setMobileOpen(false)}
        />
      )}

      {/* Dark SaaS Sidebar */}
      <aside
        className={`fixed inset-y-0 left-0 z-40 w-60 bg-slate-950 text-slate-200 flex flex-col border-r border-slate-800 transition-transform duration-200 lg:static lg:translate-x-0 ${
          mobileOpen ? 'translate-x-0' : '-translate-x-full'
        }`}
      >
        <div className="h-16 px-5 flex items-center justify-between border-b border-slate-800">
          <div className="flex items-center gap-2.5">
            <div className="h-8 w-8 rounded-lg bg-indigo-600 flex items-center justify-center text-white shadow-sm">
              <Bot className="h-5 w-5" />
            </div>
            <div>
              <div className="text-sm font-semibold text-white tracking-tight">QA Bot</div>
              <div className="text-[11px] text-slate-400">Test Platform</div>
            </div>
          </div>
          <button
            type="button"
            aria-label="Close sidebar"
            className="lg:hidden text-slate-400 hover:text-white"
            onClick={() => setMobileOpen(false)}
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <nav className="flex-1 px-3 py-4 space-y-1 overflow-y-auto" aria-label="Main navigation">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon
            const active = item.id === activePage
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => handleSelect(item.id)}
                className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium transition-colors text-left ${
                  active
                    ? 'bg-indigo-600 text-white shadow-sm'
                    : 'text-slate-300 hover:bg-slate-900 hover:text-white'
                }`}
              >
                <Icon className="h-4 w-4 shrink-0" />
                <span className="truncate">{item.label}</span>
              </button>
            )
          })}
        </nav>

        <div className="p-4 border-t border-slate-800 text-xs text-slate-400">
          {activeRunId ? (
            <button
              type="button"
              onClick={() => handleSelect('live')}
              className="w-full text-left rounded-lg bg-slate-900 border border-slate-800 px-3 py-2 hover:border-indigo-500/50 transition-all duration-150"
            >
              <div className="flex items-center gap-2 text-indigo-400 font-medium">
                <span className="h-2 w-2 rounded-full bg-indigo-400 animate-pulse" />
                Active Run
              </div>
              <div className="mt-1 font-mono text-[11px] text-slate-300 truncate">{activeRunId}</div>
            </button>
          ) : (
            <div className="text-[11px] text-slate-500">v0.1.0</div>
          )}
        </div>
      </aside>

      {/* Main Content */}
      <div className="flex-1 flex flex-col min-w-0">
        <header className="min-h-16 py-2.5 bg-gradient-to-r from-slate-950 via-indigo-950 to-indigo-800 border-b border-indigo-900/60 px-4 sm:px-5 flex items-center justify-between sticky top-0 z-20 text-white shadow-md">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              aria-label="Open sidebar"
              className="lg:hidden p-2 rounded-lg text-slate-300 hover:bg-slate-800 hover:text-white transition-colors"
              onClick={() => setMobileOpen(true)}
            >
              <Menu className="h-5 w-5" />
            </button>
            <div className="min-w-0">
              <h1 className="text-base sm:text-lg font-semibold tracking-tight text-white">
                {currentNav.label}
              </h1>
              {activePage === 'overview' && (
                <p className="text-xs text-slate-300/90 truncate">
                  Real-time execution summary across browser and desktop runs.
                </p>
              )}
            </div>
          </div>
          <div className="flex items-center gap-2.5 shrink-0">
            {activePage === 'overview' && onRefreshOverview && (
              <button
                type="button"
                disabled={overviewRefreshing}
                onClick={onRefreshOverview}
                className="inline-flex items-center gap-1.5 rounded-lg bg-white/10 border border-white/15 px-3 py-2 text-xs font-medium text-white hover:bg-white/20 transition-colors disabled:opacity-60"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${overviewRefreshing ? 'animate-spin' : ''}`} />
                <span>{overviewRefreshing ? 'Refreshing...' : 'Refresh'}</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => handleSelect('new-test')}
              className="inline-flex items-center gap-2 rounded-lg bg-gradient-to-r from-indigo-500 to-indigo-600 px-3.5 py-2 text-sm font-medium text-white hover:from-indigo-400 hover:to-indigo-500 transition-all duration-150 shadow-sm ring-1 ring-indigo-400/30"
            >
              <PlayCircle className="h-4 w-4" />
              <span>New Test</span>
            </button>
          </div>
        </header>

        <main className="flex-1 p-4 sm:p-5 max-w-[1440px] w-full mx-auto">{children}</main>
      </div>
    </div>
  )
}
