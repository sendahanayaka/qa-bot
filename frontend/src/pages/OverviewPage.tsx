import React, { useEffect, useState } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  RefreshCw,
  TrendingUp,
  XCircle,
} from 'lucide-react'
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { api } from '../api/client'
import type { OverviewResponse, PageId } from '../types/qa'
import { StatusBadge } from '../components/StatusBadge'

interface OverviewPageProps {
  onNavigate: (page: PageId) => void
  onSelectRun: (runId: string, page?: PageId) => void
  refreshSignal?: number
  onLoadingChange?: (loading: boolean) => void
}

export const OverviewPage: React.FC<OverviewPageProps> = ({
  onNavigate,
  onSelectRun,
  refreshSignal = 0,
  onLoadingChange,
}) => {
  const [data, setData] = useState<OverviewResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const load = async () => {
    setLoading(true)
    onLoadingChange?.(true)
    setError(null)
    try {
      const res = await api.getOverview()
      setData(res)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load overview metrics')
    } finally {
      setLoading(false)
      onLoadingChange?.(false)
    }
  }

  useEffect(() => {
    void load()
  }, [refreshSignal])

  if (loading && !data) {
    return (
      <div className="flex items-center justify-center h-64 text-slate-500 text-sm">
        Loading overview metrics...
      </div>
    )
  }

  if (error && !data) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 p-6 text-rose-800">
        <div className="font-semibold">Unable to load dashboard overview</div>
        <p className="text-sm mt-1">{error}</p>
        <button
          type="button"
          onClick={() => void load()}
          className="mt-3 inline-flex items-center gap-2 rounded-lg bg-rose-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-800 transition-colors"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Retry
        </button>
      </div>
    )
  }

  const overview = data || {
    total_executions: 0,
    successful_executions: 0,
    failed_executions: 0,
    success_rate_pct: 0,
    recent_executions: [],
    trends: [],
    recent_errors: [],
    recent_issues: [],
  }

  return (
    <div className="space-y-4">
      {/* KPI Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs hover:shadow-md hover:-translate-y-0.5 transition-all duration-200">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-500">
              Total Executions
            </span>
            <span className="h-8 w-8 rounded-lg bg-indigo-50 text-indigo-600 flex items-center justify-center">
              <TrendingUp className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-3 text-3xl font-bold tracking-tight text-slate-900 tabular-nums">
            {overview.total_executions}
          </div>
        </div>

        <div className="rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs hover:shadow-md hover:-translate-y-0.5 transition-all duration-200">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-500">
              Successful
            </span>
            <span className="h-8 w-8 rounded-lg bg-emerald-50 text-emerald-600 flex items-center justify-center">
              <CheckCircle2 className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-3 text-3xl font-bold tracking-tight text-emerald-700 tabular-nums">
            {overview.successful_executions}
          </div>
        </div>

        <div className="rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs hover:shadow-md hover:-translate-y-0.5 transition-all duration-200">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-500">
              Failed
            </span>
            <span className="h-8 w-8 rounded-lg bg-rose-50 text-rose-600 flex items-center justify-center">
              <XCircle className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-3 text-3xl font-bold tracking-tight text-rose-700 tabular-nums">
            {overview.failed_executions}
          </div>
        </div>

        <div className="rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs hover:shadow-md hover:-translate-y-0.5 transition-all duration-200">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium uppercase tracking-wider text-slate-500">
              Success Rate
            </span>
            <span className="h-8 w-8 rounded-lg bg-amber-50 text-amber-600 flex items-center justify-center">
              <AlertTriangle className="h-4 w-4" />
            </span>
          </div>
          <div className="mt-3 text-3xl font-bold tracking-tight text-slate-900 tabular-nums">
            {overview.success_rate_pct.toFixed(1)}%
          </div>
        </div>
      </div>

      {/* Pass/Fail Trend + Recent Detected Issues */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-sm font-semibold text-slate-900">Pass / Fail Trends</h3>
            <div className="flex items-center gap-3 text-[11px] text-slate-500">
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-emerald-500" /> Passed
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-rose-500" /> Failed
              </span>
            </div>
          </div>
          {overview.trends.length === 0 ? (
            <div className="h-64 flex items-center justify-center text-sm text-slate-400">
              No execution trend data yet. Run a test to populate trends.
            </div>
          ) : (
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={overview.trends}>
                  <defs>
                    <linearGradient id="passGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#10b981" stopOpacity={0.28} />
                      <stop offset="95%" stopColor="#10b981" stopOpacity={0.02} />
                    </linearGradient>
                    <linearGradient id="failGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#f43f5e" stopOpacity={0.26} />
                      <stop offset="95%" stopColor="#f43f5e" stopOpacity={0.02} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid strokeDasharray="3 3" stroke="#f1f5f9" />
                  <XAxis dataKey="date" tick={{ fontSize: 11, fill: '#64748b' }} axisLine={false} tickLine={false} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: '#64748b' }} axisLine={false} tickLine={false} />
                  <Tooltip
                    contentStyle={{
                      borderRadius: '0.75rem',
                      borderColor: '#e2e8f0',
                      fontSize: '12px',
                    }}
                  />
                  <Area
                    type="monotone"
                    dataKey="passed"
                    stackId="1"
                    stroke="#10b981"
                    strokeWidth={2}
                    fill="url(#passGrad)"
                    name="Passed"
                  />
                  <Area
                    type="monotone"
                    dataKey="failed"
                    stackId="1"
                    stroke="#f43f5e"
                    strokeWidth={2}
                    fill="url(#failGrad)"
                    name="Failed"
                  />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        <div className="rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs">
          <h3 className="text-sm font-semibold text-slate-900 mb-3">Recent Detected Issues</h3>
          {overview.recent_issues.length === 0 ? (
            <div className="text-sm text-slate-400 py-12 text-center">No recent issues detected.</div>
          ) : (
            <ul className="space-y-2.5">
              {overview.recent_issues.slice(0, 5).map((issue) => (
                <li
                  key={issue.issue_id}
                  className="rounded-lg border border-slate-100 bg-slate-50/70 p-3 hover:border-slate-200 hover:bg-slate-50 transition-colors"
                >
                  <div className="flex items-center justify-between gap-2">
                    <StatusBadge value={issue.severity} />
                    <button
                      type="button"
                      onClick={() => onSelectRun(issue.run_id, 'reports')}
                      className="text-[11px] font-mono text-indigo-600 hover:underline truncate"
                    >
                      {issue.run_id}
                    </button>
                  </div>
                  <div className="mt-1.5 text-xs font-medium text-slate-900 line-clamp-2">
                    {issue.title}
                  </div>
                  <div className="mt-1 text-[11px] text-slate-500">{issue.classification}</div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {/* Recent Executions + Recent Errors */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs">
          <div className="flex items-center justify-between mb-3">
            <h3 className="text-sm font-semibold text-slate-900">Recent Executions</h3>
            <button
              type="button"
              onClick={() => onNavigate('history')}
              className="text-xs font-medium text-indigo-600 hover:underline"
            >
              View all →
            </button>
          </div>
          {overview.recent_executions.length === 0 ? (
            <div className="text-sm text-slate-400 py-8 text-center">No executions recorded yet.</div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-xs text-slate-500">
                    <th className="py-2 pr-3 font-medium">Run ID</th>
                    <th className="py-2 pr-3 font-medium">Mode</th>
                    <th className="py-2 pr-3 font-medium">Target</th>
                    <th className="py-2 pr-3 font-medium">Status</th>
                    <th className="py-2 font-medium text-right">Duration</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {overview.recent_executions.map((run) => (
                    <tr key={run.run_id} className="hover:bg-slate-50/80 transition-colors">
                      <td className="py-2.5 pr-3 font-mono text-xs">
                        <button
                          type="button"
                          onClick={() => onSelectRun(run.run_id, 'reports')}
                          className="text-indigo-600 hover:underline"
                        >
                          {run.run_id}
                        </button>
                      </td>
                      <td className="py-2.5 pr-3 text-xs text-slate-600">{run.execution_mode}</td>
                      <td className="py-2.5 pr-3 text-xs text-slate-700 max-w-[200px] truncate">
                        {run.target_url || run.target_app || '-'}
                      </td>
                      <td className="py-2.5 pr-3">
                        <StatusBadge value={run.status} />
                      </td>
                      <td className="py-2.5 text-xs text-slate-500 text-right tabular-nums">
                        {run.duration_ms != null ? `${(run.duration_ms / 1000).toFixed(2)}s` : '-'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="rounded-xl bg-white border border-slate-200/90 p-5 shadow-xs">
          <h3 className="text-sm font-semibold text-slate-900 mb-3">Recent Errors</h3>
          {overview.recent_errors.length === 0 ? (
            <div className="text-sm text-slate-400 py-8 text-center">No recent errors recorded.</div>
          ) : (
            <ul className="space-y-2.5">
              {overview.recent_errors.slice(0, 6).map((err, idx) => (
                <li
                  key={`${err.run_id}-${idx}`}
                  className="rounded-lg border border-rose-100 bg-rose-50/50 p-3 text-xs hover:bg-rose-50/80 transition-colors"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-rose-800">
                      {err.error_type || 'execution_error'}
                    </span>
                    <button
                      type="button"
                      onClick={() => onSelectRun(err.run_id, 'reports')}
                      className="font-mono text-indigo-600 hover:underline"
                    >
                      {err.run_id}
                    </button>
                  </div>
                  <p className="mt-1 text-slate-700 line-clamp-2">{err.message}</p>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </div>
  )
}
