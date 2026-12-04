import React, { useEffect, useState } from 'react'
import { ChevronDown, ChevronRight, Download, ExternalLink, Sparkles } from 'lucide-react'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'
import type { PageId, RunDetailResponse, RunSummaryItem } from '../types/qa'

interface ReportsPageProps {
  runId: string | null
  onSelectRun: (runId: string, page?: PageId) => void
}

export const ReportsPage: React.FC<ReportsPageProps> = ({ runId, onSelectRun }) => {
  const [runsList, setRunsList] = useState<RunSummaryItem[]>([])
  const [activeRunId, setActiveRunId] = useState<string>(runId || '')
  const [detail, setDetail] = useState<RunDetailResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [expandedErrors, setExpandedErrors] = useState<Record<string, boolean>>({})

  useEffect(() => {
    api.listRuns({ limit: 30 }).then((res) => {
      setRunsList(res.items)
      if (!runId && res.items.length > 0) {
        setActiveRunId(res.items[0].run_id)
      }
    }).catch(() => {})
  }, [])

  useEffect(() => {
    if (runId) setActiveRunId(runId)
  }, [runId])

  useEffect(() => {
    if (!activeRunId) return
    setLoading(true)
    setError(null)
    api
      .getRunDetail(activeRunId)
      .then((res) => setDetail(res))
      .catch((err) => setError(err instanceof Error ? err.message : 'Failed to load run report'))
      .finally(() => setLoading(false))
  }, [activeRunId])

  const failedSteps = (detail?.steps || []).filter(
    (s) => s.status === 'failed' || s.verification_status === 'failed' || s.verification_status === 'uncertain',
  )

  return (
    <div className="space-y-6">
      {/* Run Selector & Export Bar */}
      <div className="rounded-xl bg-white border border-slate-200 p-4 flex flex-wrap items-center justify-between gap-3 shadow-xs">
        <div className="flex items-center gap-3">
          <label htmlFor="report-run-select" className="text-xs font-semibold text-slate-600">
            Execution Run:
          </label>
          <select
            id="report-run-select"
            value={activeRunId}
            onChange={(e) => {
              setActiveRunId(e.target.value)
              onSelectRun(e.target.value, 'reports')
            }}
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-mono bg-white"
          >
            {runsList.length === 0 && activeRunId && (
              <option value={activeRunId}>{activeRunId}</option>
            )}
            {runsList.map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {r.run_id} ({r.status})
              </option>
            ))}
          </select>
        </div>

        {detail && (
          <div className="flex flex-wrap items-center gap-2">
            {detail.has_html_report && (
              <>
                <a
                  href={`/api/runs/${encodeURIComponent(detail.run.run_id)}/report/html`}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  <ExternalLink className="h-3.5 w-3.5" /> View HTML Report
                </a>
                <a
                  href={`/api/runs/${encodeURIComponent(detail.run.run_id)}/report/html`}
                  download={`${detail.run.run_id}_report.html`}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  <Download className="h-3.5 w-3.5" /> HTML
                </a>
              </>
            )}
            {detail.has_json_report && (
              <a
                href={`/api/runs/${encodeURIComponent(detail.run.run_id)}/report/json`}
                download={`${detail.run.run_id}_report.json`}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <Download className="h-3.5 w-3.5" /> JSON
              </a>
            )}
          </div>
        )}
      </div>

      {loading && (
        <div className="rounded-xl bg-white border border-slate-200 p-8 text-center text-sm text-slate-400">
          Loading structured report &amp; bug analysis...
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-800">
          {error}
        </div>
      )}

      {detail && (
        <>
          {/* A. Test Summary */}
          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-semibold text-slate-900">Execution Summary</h2>
                <div className="text-xs text-slate-500 mt-0.5">
                  {detail.run.target_url || detail.run.target_app || '-'} ·{' '}
                  {detail.run.execution_mode} · {detail.run.primary_engine}
                </div>
              </div>
              <StatusBadge value={detail.run.status} />
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
              <div className="rounded-lg bg-slate-50 p-3 border border-slate-100">
                <div className="text-[11px] text-slate-500">Total Steps</div>
                <div className="text-lg font-bold text-slate-900">{detail.run.total_steps}</div>
              </div>
              <div className="rounded-lg bg-emerald-50 p-3 border border-emerald-100">
                <div className="text-[11px] text-emerald-700">Passed / Verified</div>
                <div className="text-lg font-bold text-emerald-800">{detail.run.passed_steps}</div>
              </div>
              <div className="rounded-lg bg-rose-50 p-3 border border-rose-100">
                <div className="text-[11px] text-rose-700">Failed Steps</div>
                <div className="text-lg font-bold text-rose-800">{detail.run.failed_steps}</div>
              </div>
              <div className="rounded-lg bg-amber-50 p-3 border border-amber-100">
                <div className="text-[11px] text-amber-700">Uncertain</div>
                <div className="text-lg font-bold text-amber-800">{detail.run.uncertain_steps}</div>
              </div>
              <div className="rounded-lg bg-slate-50 p-3 border border-slate-100">
                <div className="text-[11px] text-slate-500">Duration</div>
                <div className="text-lg font-bold text-slate-900">
                  {detail.run.duration_ms != null
                    ? `${(detail.run.duration_ms / 1000).toFixed(2)}s`
                    : '-'}
                </div>
              </div>
            </div>
          </div>

          {/* Bugs and Detected Issues */}
          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-3">
            <h2 className="text-base font-semibold text-slate-900">
              Detected Issues ({detail.issues.length})
            </h2>
            {detail.issues.length === 0 ? (
              <div className="text-sm text-slate-400 py-4">
                No issues or warnings detected in this execution.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 text-slate-500">
                    <tr>
                      <th className="py-2 pr-3 font-medium">Issue</th>
                      <th className="py-2 pr-3 font-medium">Classification</th>
                      <th className="py-2 pr-3 font-medium">Severity</th>
                      <th className="py-2 pr-3 font-medium">Source</th>
                      <th className="py-2 pr-3 font-medium">Status</th>
                      <th className="py-2 pr-3 font-medium">Step</th>
                      <th className="py-2 font-medium">Evidence</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {detail.issues.map((issue) => (
                      <tr key={issue.issue_id} className="align-top">
                        <td className="py-3 pr-3 max-w-xs">
                          <div className="font-semibold text-slate-900">{issue.title}</div>
                          <div className="text-slate-600 mt-0.5">{issue.description}</div>
                        </td>
                        <td className="py-3 pr-3 whitespace-nowrap text-slate-700">
                          {issue.classification}
                        </td>
                        <td className="py-3 pr-3">
                          <StatusBadge value={issue.severity} />
                        </td>
                        <td className="py-3 pr-3 text-slate-600">{issue.detection_source}</td>
                        <td className="py-3 pr-3">
                          <StatusBadge value={issue.status} />
                        </td>
                        <td className="py-3 pr-3 font-mono text-slate-600">
                          {issue.step_id || '-'}
                        </td>
                        <td className="py-3">
                          {issue.evidence_screenshot_url ? (
                            <a
                              href={issue.evidence_screenshot_url}
                              target="_blank"
                              rel="noreferrer"
                              className="text-indigo-600 hover:underline"
                            >
                              View PNG
                            </a>
                          ) : (
                            '-'
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* Failed Steps & Error Logs */}
          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-3">
            <h2 className="text-base font-semibold text-slate-900">
              Failed Steps ({failedSteps.length})
            </h2>
            {failedSteps.length === 0 ? (
              <div className="text-sm text-slate-400 py-4">No failed or uncertain steps.</div>
            ) : (
              <div className="space-y-2.5">
                {failedSteps.map((s) => {
                  const open = !!expandedErrors[s.step_id]
                  return (
                    <div
                      key={s.step_id}
                      className="rounded-lg border border-rose-200 bg-rose-50/40 p-3.5 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedErrors((prev) => ({ ...prev, [s.step_id]: !open }))
                            }
                            className="text-slate-600 hover:text-slate-900"
                          >
                            {open ? (
                              <ChevronDown className="h-4 w-4" />
                            ) : (
                              <ChevronRight className="h-4 w-4" />
                            )}
                          </button>
                          <span className="font-mono font-semibold text-slate-900">{s.step_id}</span>
                          <span className="font-semibold">{s.action}</span>
                          <span className="font-mono text-slate-600">{s.target || ''}</span>
                        </div>
                        <div className="flex items-center gap-2">
                          <StatusBadge value={s.verification_status} />
                          <span className="text-slate-500">
                            {s.timestamp ? s.timestamp.slice(0, 19).replace('T', ' ') : ''}
                          </span>
                        </div>
                      </div>
                      <div className="mt-2 text-rose-800">
                        {s.error_type ? `[${s.error_type}] ` : ''}
                        {s.error_message || s.verification_evidence || 'No error message recorded.'}
                      </div>
                      {open && (
                        <div className="mt-2 pt-2 border-t border-rose-200/70 space-y-1 text-slate-700">
                          <div>Page URL: {s.page_url || '-'}</div>
                          <div>Evidence: {s.verification_evidence || '-'}</div>
                          {s.screenshot_references?.length > 0 && (
                            <div className="flex gap-2">
                              {s.screenshot_references.map((ref) => {
                                const fname = ref.replace(/\\/g, '/').split('/').pop() || ''
                                return (
                                  <a
                                    key={ref}
                                    href={`/api/screenshots/${encodeURIComponent(detail.run.run_id)}/${encodeURIComponent(fname)}`}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="text-indigo-600 hover:underline"
                                  >
                                    Screenshot: {fname}
                                  </a>
                                )
                              })}
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            )}
          </div>

          {/* Warnings */}
          <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-2">
            <h2 className="text-base font-semibold text-slate-900">
              Warnings ({detail.warnings.length})
            </h2>
            {detail.warnings.length === 0 ? (
              <div className="text-sm text-slate-400">No non-fatal warnings recorded.</div>
            ) : (
              <ul className="space-y-1.5 text-xs">
                {detail.warnings.map((w) => (
                  <li
                    key={w.event_id}
                    className="rounded-md bg-amber-50 border border-amber-200 px-3 py-2 text-amber-900"
                  >
                    <span className="font-mono text-amber-700 mr-2">
                      {w.timestamp.slice(11, 19)}
                    </span>
                    {w.message}
                  </li>
                ))}
              </ul>
            )}
          </div>

          {/* Visual Regression */}
          {detail.visual_diffs.length > 0 && (
            <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-4">
              <h2 className="text-base font-semibold text-slate-900">
                Visual Regression
              </h2>
              {detail.visual_diffs.map((vd, idx) => (
                <div key={idx} className="rounded-lg border border-slate-200 p-4 space-y-3">
                  <div className="flex items-center justify-between text-xs">
                    <div className="font-semibold">
                      Diff: {vd.diff_percentage}% (Threshold: {vd.threshold_percentage}%)
                    </div>
                    <StatusBadge value={vd.passed ? 'passed' : 'failed'} />
                  </div>
                  {vd.notes && <p className="text-xs text-slate-600">{vd.notes}</p>}
                  <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                    {vd.baseline_url && (
                      <div>
                        <div className="text-[11px] font-medium text-slate-500 mb-1">Baseline</div>
                        <img src={vd.baseline_url} alt="Baseline" className="rounded border w-full" />
                      </div>
                    )}
                    {vd.current_url && (
                      <div>
                        <div className="text-[11px] font-medium text-slate-500 mb-1">Current</div>
                        <img src={vd.current_url} alt="Current" className="rounded border w-full" />
                      </div>
                    )}
                    {vd.diff_url && (
                      <div>
                        <div className="text-[11px] font-medium text-slate-500 mb-1">Diff Image</div>
                        <img src={vd.diff_url} alt="Diff" className="rounded border w-full" />
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}

          {/* Recommendations */}
          {detail.recommendations.length > 0 && (
            <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-2.5">
              <h2 className="text-base font-semibold text-slate-900">Recommendations</h2>
              {detail.recommendations.map((rec, idx) => (
                <div
                  key={idx}
                  className="rounded-lg border border-indigo-100 bg-indigo-50/50 p-3 text-xs"
                >
                  <div className="flex items-center gap-2 font-semibold text-indigo-950">
                    {rec.is_ai_suggestion && <Sparkles className="h-3.5 w-3.5 text-indigo-600" />}
                    <span>{rec.title}</span>
                    {rec.is_ai_suggestion && (
                      <span className="text-[10px] uppercase tracking-wider bg-indigo-100 text-indigo-700 px-1.5 py-0.5 rounded">
                        AI Suggestion
                      </span>
                    )}
                  </div>
                  <p className="mt-1 text-slate-700">{rec.suggestion}</p>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}
