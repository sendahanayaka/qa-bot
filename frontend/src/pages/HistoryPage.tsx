import React, { useEffect, useState } from 'react'
import { ArrowLeftRight, Search } from 'lucide-react'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'
import type { PageId, RunSummaryItem } from '../types/qa'

interface HistoryPageProps {
  onSelectRun: (runId: string, page?: PageId) => void
}

export const HistoryPage: React.FC<HistoryPageProps> = ({ onSelectRun }) => {
  const [items, setItems] = useState<RunSummaryItem[]>([])
  const [total, setTotal] = useState(0)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [modeFilter, setModeFilter] = useState('')
  const [page, setPage] = useState(0)
  const pageSize = 12
  const [loading, setLoading] = useState(false)

  const [compareA, setCompareA] = useState<string>('')
  const [compareB, setCompareB] = useState<string>('')
  const [compareResult, setCompareResult] = useState<Record<string, unknown> | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      const res = await api.listRuns({
        search: search || undefined,
        status: statusFilter || undefined,
        mode: modeFilter || undefined,
        limit: pageSize,
        offset: page * pageSize,
      })
      setItems(res.items || [])
      setTotal(res.total || 0)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [page, statusFilter, modeFilter])

  const handleCompare = async () => {
    if (!compareA || !compareB || compareA === compareB) return
    const res = await api.compareRuns(compareA, compareB)
    setCompareResult(res)
  }

  const totalPages = Math.max(1, Math.ceil(total / pageSize))

  return (
    <div className="space-y-6">
      {/* Filters */}
      <div className="rounded-xl bg-white border border-slate-200 p-4 flex flex-wrap items-center gap-3 shadow-xs">
        <div className="relative flex-1 min-w-[220px]">
          <Search className="h-4 w-4 text-slate-400 absolute left-3 top-2.5" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && void load()}
            placeholder="Search by run ID, URL, or goal..."
            className="w-full rounded-lg border border-slate-300 pl-9 pr-3 py-1.5 text-sm"
          />
        </div>
        <select
          aria-label="Filter by status"
          value={statusFilter}
          onChange={(e) => {
            setPage(0)
            setStatusFilter(e.target.value)
          }}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm bg-white"
        >
          <option value="">All Statuses</option>
          <option value="completed">Completed</option>
          <option value="failed">Failed</option>
          <option value="cancelled">Cancelled</option>
          <option value="interrupted">Interrupted</option>
        </select>
        <select
          aria-label="Filter by mode"
          value={modeFilter}
          onChange={(e) => {
            setPage(0)
            setModeFilter(e.target.value)
          }}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm bg-white"
        >
          <option value="">All Modes</option>
          <option value="task_guided">Task Guided</option>
          <option value="autonomous_scan">Autonomous Scan</option>
          <option value="workflow_replay">Workflow Replay</option>
          <option value="desktop_task">Desktop Task</option>
        </select>
        <button
          type="button"
          onClick={() => {
            setPage(0)
            void load()
          }}
          className="rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
        >
          Search
        </button>
      </div>

      {/* Comparison bar */}
      <div className="rounded-xl bg-white border border-slate-200 p-4 flex flex-wrap items-center gap-3 text-xs shadow-xs">
        <ArrowLeftRight className="h-4 w-4 text-indigo-600" />
        <span className="font-semibold text-slate-700">Compare Runs:</span>
        <input
          type="text"
          placeholder="Run A ID"
          value={compareA}
          onChange={(e) => setCompareA(e.target.value)}
          className="rounded-md border border-slate-300 px-2.5 py-1 font-mono"
        />
        <input
          type="text"
          placeholder="Run B ID"
          value={compareB}
          onChange={(e) => setCompareB(e.target.value)}
          className="rounded-md border border-slate-300 px-2.5 py-1 font-mono"
        />
        <button
          type="button"
          onClick={() => void handleCompare()}
          disabled={!compareA || !compareB}
          className="rounded-md bg-indigo-600 px-3 py-1 font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
        >
          Compare
        </button>
        {compareResult && (
          <pre className="w-full mt-2 bg-slate-950 text-slate-100 rounded-lg p-3 overflow-x-auto text-[11px]">
            {JSON.stringify(compareResult, null, 2)}
          </pre>
        )}
      </div>

      {/* Runs Table */}
      <div className="rounded-xl bg-white border border-slate-200 overflow-hidden shadow-xs">
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="bg-slate-50 border-b border-slate-200 text-xs text-slate-500">
              <tr>
                <th className="py-3 px-4 font-medium">Run ID</th>
                <th className="py-3 px-4 font-medium">Date</th>
                <th className="py-3 px-4 font-medium">Mode</th>
                <th className="py-3 px-4 font-medium">Target</th>
                <th className="py-3 px-4 font-medium">Engine</th>
                <th className="py-3 px-4 font-medium">Status</th>
                <th className="py-3 px-4 font-medium text-right">Duration</th>
                <th className="py-3 px-4 font-medium text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {loading && items.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-8 text-center text-slate-400">
                    Loading SQLite run history...
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td colSpan={8} className="py-8 text-center text-slate-400">
                    No matching runs found in SQLite history.
                  </td>
                </tr>
              ) : (
                items.map((r) => (
                  <tr key={r.run_id} className="hover:bg-slate-50">
                    <td className="py-3 px-4 font-mono text-xs text-indigo-600">
                      <button
                        type="button"
                        onClick={() => onSelectRun(r.run_id, 'reports')}
                        className="hover:underline"
                      >
                        {r.run_id}
                      </button>
                    </td>
                    <td className="py-3 px-4 text-xs text-slate-500">
                      {r.started_at ? r.started_at.slice(0, 19).replace('T', ' ') : '-'}
                    </td>
                    <td className="py-3 px-4 text-xs text-slate-700">{r.execution_mode}</td>
                    <td className="py-3 px-4 text-xs text-slate-700 max-w-[220px] truncate">
                      {r.target_url || r.target_app || '-'}
                    </td>
                    <td className="py-3 px-4 text-xs text-slate-600">{r.primary_engine}</td>
                    <td className="py-3 px-4">
                      <StatusBadge value={r.status} />
                    </td>
                    <td className="py-3 px-4 text-xs text-slate-500 text-right">
                      {r.duration_ms != null ? `${(r.duration_ms / 1000).toFixed(2)}s` : '-'}
                    </td>
                    <td className="py-3 px-4 text-right space-x-2 text-xs">
                      <button
                        type="button"
                        onClick={() => setCompareA(compareA ? compareA : r.run_id)}
                        onDoubleClick={() => setCompareB(r.run_id)}
                        className="text-slate-500 hover:text-slate-900"
                        title="Click to set Run A, double-click for Run B"
                      >
                        Select
                      </button>
                      <button
                        type="button"
                        onClick={() => onSelectRun(r.run_id, 'reports')}
                        className="text-indigo-600 hover:underline font-medium"
                      >
                        Report
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {/* Pagination */}
        <div className="px-4 py-3 border-t border-slate-200 flex items-center justify-between text-xs text-slate-500">
          <span>
            Showing {items.length} of {total} runs
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={page === 0}
              onClick={() => setPage((p) => Math.max(0, p - 1))}
              className="rounded border border-slate-300 px-2.5 py-1 disabled:opacity-40"
            >
              Previous
            </button>
            <span>
              Page {page + 1} / {totalPages}
            </span>
            <button
              type="button"
              disabled={page + 1 >= totalPages}
              onClick={() => setPage((p) => p + 1)}
              className="rounded border border-slate-300 px-2.5 py-1 disabled:opacity-40"
            >
              Next
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
