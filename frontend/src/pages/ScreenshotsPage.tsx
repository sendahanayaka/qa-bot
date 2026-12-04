import React, { useEffect, useState } from 'react'
import { Download, ExternalLink, FileText, Search, X } from 'lucide-react'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'
import type { PageId, ScreenshotItem } from '../types/qa'

interface ScreenshotsPageProps {
  initialRunId?: string | null
  onSelectRun: (runId: string, page?: PageId) => void
}

export const ScreenshotsPage: React.FC<ScreenshotsPageProps> = ({ initialRunId, onSelectRun }) => {
  const [items, setItems] = useState<ScreenshotItem[]>([])
  const [runFilter, setRunFilter] = useState(initialRunId || '')
  const [categoryFilter, setCategoryFilter] = useState('')
  const [dateFilter, setDateFilter] = useState('')
  const [search, setSearch] = useState('')
  const [loading, setLoading] = useState(false)
  const [selected, setSelected] = useState<ScreenshotItem | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      const res = await api.listScreenshots({
        run_id: runFilter.trim() || undefined,
        category: categoryFilter || undefined,
        date: dateFilter || undefined,
        search: search.trim() || undefined,
      })
      setItems(res.items)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [categoryFilter, dateFilter])

  return (
    <div className="space-y-6">
      {/* Search & Filters */}
      <div className="rounded-xl bg-white border border-slate-200 p-4 flex flex-wrap items-center gap-3 shadow-xs">
        <div className="relative flex-1 min-w-[200px]">
          <Search className="h-4 w-4 text-slate-400 absolute left-3 top-2.5" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && void load()}
            placeholder="Search screenshot label, URL, or error..."
            className="w-full rounded-lg border border-slate-300 pl-9 pr-3 py-1.5 text-sm"
          />
        </div>
        <input
          type="text"
          value={runFilter}
          onChange={(e) => setRunFilter(e.target.value)}
          placeholder="Run ID..."
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono w-44"
        />
        <select
          aria-label="Filter by screenshot category"
          value={categoryFilter}
          onChange={(e) => setCategoryFilter(e.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm bg-white"
        >
          <option value="">All Categories</option>
          <option value="initial">Initial</option>
          <option value="step">Step</option>
          <option value="failure">Failure</option>
          <option value="final">Final</option>
          <option value="baseline">Baseline</option>
          <option value="visual_diff">Visual Diff</option>
        </select>
        <input
          type="date"
          aria-label="Filter by date"
          value={dateFilter}
          onChange={(e) => setDateFilter(e.target.value)}
          className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
        />
        <button
          type="button"
          onClick={() => void load()}
          className="rounded-lg bg-slate-900 px-3.5 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
        >
          Filter
        </button>
      </div>

      {/* Gallery Grid */}
      {loading && items.length === 0 ? (
        <div className="rounded-xl bg-white border border-slate-200 p-10 text-center text-sm text-slate-400">
          Loading screenshots...
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-xl bg-white border border-slate-200 p-10 text-center text-sm text-slate-400">
          No screenshots match the current filters.
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
          {items.map((shot) => (
            <div
              key={`${shot.run_id}-${shot.screenshot_id}`}
              className="rounded-xl bg-white border border-slate-200 overflow-hidden shadow-xs flex flex-col"
            >
              <button
                type="button"
                onClick={() => setSelected(shot)}
                className="block w-full h-44 bg-slate-100 overflow-hidden hover:opacity-90 transition-opacity"
              >
                <img
                  src={shot.image_url}
                  alt={shot.label}
                  loading="lazy"
                  className="w-full h-full object-cover"
                />
              </button>
              <div className="p-3.5 space-y-2 flex-1 flex flex-col justify-between">
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-900 truncate">
                      {shot.label}
                    </span>
                    {shot.category && <StatusBadge value={shot.category} />}
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-indigo-600 truncate">
                    {shot.run_id}
                  </div>
                  <div className="text-[11px] text-slate-500">
                    {shot.step_id ? `Step: ${shot.step_id} · ` : ''}
                    {shot.captured_at ? shot.captured_at.slice(0, 19).replace('T', ' ') : '-'}
                  </div>
                  {shot.related_error && (
                    <div className="mt-1.5 text-[11px] text-rose-700 bg-rose-50 rounded px-2 py-1 line-clamp-2">
                      {shot.related_error}
                    </div>
                  )}
                </div>

                <div className="pt-2 border-t border-slate-100 flex items-center justify-between text-xs">
                  <button
                    type="button"
                    onClick={() => setSelected(shot)}
                    className="text-indigo-600 hover:underline font-medium"
                  >
                    Inspect
                  </button>
                  <div className="flex items-center gap-2">
                    <a
                      href={shot.download_url}
                      download={shot.file_name}
                      className="text-slate-600 hover:text-slate-900"
                      title="Download screenshot"
                    >
                      <Download className="h-3.5 w-3.5" />
                    </a>
                    <button
                      type="button"
                      onClick={() => onSelectRun(shot.run_id, 'reports')}
                      className="text-slate-600 hover:text-slate-900"
                      title="Open run report"
                    >
                      <FileText className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* Evidence Viewer Modal */}
      {selected && (
        <div className="fixed inset-0 z-50 bg-slate-950/75 flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl max-w-4xl w-full max-h-[90vh] overflow-y-auto shadow-xl">
            <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
              <div>
                <div className="text-sm font-semibold text-slate-900">{selected.label}</div>
                <div className="text-xs font-mono text-slate-500">{selected.run_id}</div>
              </div>
              <button
                type="button"
                aria-label="Close evidence viewer"
                onClick={() => setSelected(null)}
                className="p-1.5 rounded-lg text-slate-500 hover:bg-slate-100"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="p-5 space-y-4">
              <div className="bg-slate-950 rounded-xl p-2 flex items-center justify-center">
                <img
                  src={selected.image_url}
                  alt={selected.label}
                  className="max-h-[55vh] object-contain rounded"
                />
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs bg-slate-50 rounded-lg p-3.5 border border-slate-200">
                <div>
                  <div className="text-slate-400">Run ID</div>
                  <div className="font-mono text-slate-800 truncate">{selected.run_id}</div>
                </div>
                <div>
                  <div className="text-slate-400">Related Step</div>
                  <div className="font-mono text-slate-800">{selected.step_id || '-'}</div>
                </div>
                <div>
                  <div className="text-slate-400">Category</div>
                  <div className="text-slate-800">{selected.category || 'Uncategorized'}</div>
                </div>
                <div>
                  <div className="text-slate-400">Captured At</div>
                  <div className="text-slate-800">
                    {selected.captured_at ? selected.captured_at.slice(0, 19).replace('T', ' ') : '-'}
                  </div>
                </div>
              </div>

              {selected.related_error && (
                <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
                  <span className="font-semibold">Related Error: </span>
                  {selected.related_error}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-end gap-2.5">
                <a
                  href={selected.image_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  <ExternalLink className="h-3.5 w-3.5" /> Open Full Image
                </a>
                <a
                  href={selected.download_url}
                  download={selected.file_name}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  <Download className="h-3.5 w-3.5" /> Download PNG
                </a>
                <button
                  type="button"
                  onClick={() => {
                    const rid = selected.run_id
                    setSelected(null)
                    onSelectRun(rid, 'reports')
                  }}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-700"
                >
                  <FileText className="h-3.5 w-3.5" /> Open Execution Report
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
