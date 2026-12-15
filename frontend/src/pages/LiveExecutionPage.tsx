import React, { useEffect, useRef, useState } from 'react'
import { Check, FileText, OctagonX, RefreshCw, ShieldAlert, Wifi, WifiOff, X } from 'lucide-react'
import { api, getRunWebSocketUrl } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'
import type { PageId, PendingApprovalItem, RunDetailResponse } from '../types/qa'

interface LiveExecutionPageProps {
  runId: string | null
  onNavigate: (page: PageId) => void
  onSelectRun: (runId: string, page?: PageId) => void
}

interface LiveEvent {
  run_id: string
  event_type: string
  stage?: string
  status?: string
  message?: string
  step_id?: string | null
  progress?: number | null
  total?: number | null
  timestamp?: string
  approval?: PendingApprovalItem
  approval_id?: string
  approved?: boolean
  timed_out?: boolean
  cancelled?: boolean
  sequence?: number
}

const terminalStatuses = new Set(['completed', 'failed', 'cancelled', 'interrupted', 'timed_out'])

export const LiveExecutionPage: React.FC<LiveExecutionPageProps> = ({
  runId,
  onNavigate,
  onSelectRun,
}) => {
  const [detail, setDetail] = useState<RunDetailResponse | null>(null)
  const [events, setEvents] = useState<LiveEvent[]>([])
  const [wsConnected, setWsConnected] = useState(false)
  const [status, setStatus] = useState<string>('running')
  const [elapsedSec, setElapsedSec] = useState<number>(0)
  const [cancelling, setCancelling] = useState(false)
  const [streamUnavailable, setStreamUnavailable] = useState(false)
  const [pendingApproval, setPendingApproval] = useState<PendingApprovalItem | null>(null)
  const [submittingApproval, setSubmittingApproval] = useState(false)
  const [approvalNotice, setApprovalNotice] = useState<string | null>(null)
  const [approvalError, setApprovalError] = useState<string | null>(null)
  const retryRef = useRef<number | null>(null)
  const statusRef = useRef<string>(status)
  const resolvedApprovalIdsRef = useRef<Set<string>>(new Set())
  const detailRequest = useRef(0)
  const approvalRevision = useRef(0)

  const updateStatus = (next: string) => {
    if (terminalStatuses.has(statusRef.current) || (statusRef.current === 'cancelling' && !terminalStatuses.has(next))) return
    statusRef.current = next
    setStatus(next)
    if (next === 'cancelling' || terminalStatuses.has(next)) {
      approvalRevision.current += 1
      setPendingApproval(null)
    }
  }

  const refreshDetail = async (rid: string) => {
    const request = ++detailRequest.current
    try {
      const res = await api.getRunDetail(rid)
      if (request !== detailRequest.current) return
      setDetail(res)
      if (res.run.status) updateStatus(res.run.status)
    } catch {
      // run may not be flushed to disk yet while starting
    }
  }

  const syncPendingApproval = async (rid: string) => {
    const revision = ++approvalRevision.current
    try {
      const res = await api.getPendingApproval(rid)
      if (revision !== approvalRevision.current || statusRef.current === 'cancelling' || terminalStatuses.has(statusRef.current)) return
      if (
        res.pending_approval &&
        !resolvedApprovalIdsRef.current.has(res.pending_approval.approval_id)
      ) {
        setPendingApproval(res.pending_approval)
        setApprovalError(null)
      } else if (!res.pending_approval) {
        setPendingApproval(null)
      }
    } catch {
      // ignore transient error
    }
  }

  useEffect(() => {
    if (!runId) return
    setEvents([])
    setDetail(null)
    setPendingApproval(null)
    setApprovalNotice(null)
    setApprovalError(null)
    setStreamUnavailable(false)
    setWsConnected(false)
    resolvedApprovalIdsRef.current.clear()
    statusRef.current = 'running'
    setStatus('running')
    setElapsedSec(0)
    let active = true
    let ws: WebSocket | null = null
    let attempt = 0
    let lastSequence = 0

    const connect = () => {
      if (!active || terminalStatuses.has(statusRef.current.toLowerCase())) return
      const socket = new WebSocket(getRunWebSocketUrl(runId, lastSequence))
      ws = socket

      socket.onopen = () => {
        if (!active) {
          socket.close(1000, 'Component unmounted')
          return
        }
        setWsConnected(true)
        if (attempt > 0) {
          void refreshDetail(runId)
          void syncPendingApproval(runId)
        }
        attempt = 0
      }

      socket.onmessage = (evt) => {
        if (!active) return
        try {
          const msg = JSON.parse(evt.data) as LiveEvent
          if (msg.event_type === 'heartbeat') return
          if (msg.sequence != null) {
            if (msg.sequence <= lastSequence) return
            lastSequence = msg.sequence
          }
          setEvents((prev) => [...prev.slice(-499), msg])
          if (msg.event_type === 'event_history_gap') {
            setApprovalNotice(msg.message || 'Earlier live events are no longer retained.')
            void refreshDetail(runId)
            void syncPendingApproval(runId)
          }

          if (msg.event_type === 'approval_required' && msg.approval && !terminalStatuses.has(statusRef.current)) {
            approvalRevision.current += 1
            if (!resolvedApprovalIdsRef.current.has(msg.approval.approval_id)) {
              setPendingApproval(msg.approval)
              setApprovalError(null)
            }
          } else if (msg.event_type === 'approval_resolved') {
            approvalRevision.current += 1
            if (msg.approval_id) {
              resolvedApprovalIdsRef.current.add(msg.approval_id)
            }
            setPendingApproval((curr) =>
              curr && (!msg.approval_id || curr.approval_id === msg.approval_id) ? null : curr,
            )
            if (msg.cancelled) {
              setApprovalNotice('Pending approval closed because the run was cancelled.')
            } else if (msg.timed_out) {
              setApprovalNotice('Approval request timed out. The action was not executed.')
            } else if (msg.approved === false) {
              setApprovalNotice('Action rejected. Execution stopped before the action ran.')
            } else if (msg.approved === true) {
              setApprovalNotice('Approval granted; executing action.')
            }
          }

          if (msg.status) updateStatus(msg.status)
          if (
            msg.event_type === 'execution_finished' ||
            msg.event_type === 'run_failed' ||
            msg.event_type === 'run_cancelled' ||
            msg.event_type === 'action_verified'
          ) {
            void refreshDetail(runId)
          }
        } catch {
          // ignore malformed frames
        }
      }

      socket.onerror = () => {
        if (!active) return
        setWsConnected(false)
      }

      socket.onclose = (event) => {
        if (!active) return
        setWsConnected(false)
        if (event.code === 4404) {
          setStreamUnavailable(true)
          setPendingApproval(null)
          void refreshDetail(runId)
          return
        }
        if (terminalStatuses.has(statusRef.current.toLowerCase())) {
          return
        }
        attempt += 1
        const delay = Math.min(5000, 500 * attempt)
        retryRef.current = window.setTimeout(connect, delay)
      }
    }

    connect()
    void refreshDetail(runId)
    void syncPendingApproval(runId)

    const timer = window.setInterval(() => {
      if (!terminalStatuses.has(statusRef.current.toLowerCase())) {
        setElapsedSec((s) => s + 1)
      }
    }, 1000)

    return () => {
      active = false
      detailRequest.current += 1
      approvalRevision.current += 1
      window.clearInterval(timer)
      if (retryRef.current) window.clearTimeout(retryRef.current)
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.close(1000, 'Component unmounted')
      }
    }
  }, [runId])

  if (!runId) {
    return (
      <div className="rounded-xl bg-white border border-slate-200 p-8 text-center">
        <p className="text-sm text-slate-600">No active run selected.</p>
        <button
          type="button"
          onClick={() => onNavigate('new-test')}
          className="mt-3 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700"
        >
          Start New Test
        </button>
      </div>
    )
  }

  const latestProgress = [...events].reverse().find((e) => e.progress != null && e.total)
  const progressPct =
    latestProgress && latestProgress.total
      ? Math.min(100, Math.round(((latestProgress.progress || 0) / latestProgress.total) * 100))
      : null
  const latestShot =
    detail && detail.screenshots.length > 0
      ? detail.screenshots[detail.screenshots.length - 1]
      : null
  const warningsAndErrors = events.filter(
    (e) =>
      e.event_type.includes('failed') ||
      e.event_type.includes('warning') ||
      e.event_type.includes('error'),
  )
  const isTerminal = terminalStatuses.has(status)

  const handleCancel = async () => {
    setCancelling(true)
    try {
      const result = await api.cancelRun(runId)
      if (result.cancelled) updateStatus('cancelling')
      else void refreshDetail(runId)
    } catch (err) {
      setApprovalNotice(err instanceof Error ? err.message : 'Could not cancel the run.')
    } finally {
      setCancelling(false)
    }
  }

  const handleApprovalDecision = async (decision: 'approve' | 'deny') => {
    if (!pendingApproval || submittingApproval) return
    setSubmittingApproval(true)
    setApprovalError(null)
    try {
      const res = await api.submitApproval(runId, pendingApproval.approval_id, decision)
      resolvedApprovalIdsRef.current.add(res.approval_id)
      setPendingApproval(null)
      setApprovalNotice(
        res.approved
          ? 'Approval submitted; resuming action.'
          : 'Action denied; execution handled safely.',
      )
    } catch (err) {
      setApprovalError(err instanceof Error ? err.message : 'Failed to submit approval decision')
    } finally {
      setSubmittingApproval(false)
    }
  }

  return (
    <div className="space-y-6">
      {/* Header status bar */}
      <div className="rounded-xl bg-white border border-slate-200 p-5 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 shadow-xs">
        <div>
          <div className="flex items-center gap-2.5">
            <span className="font-mono text-sm font-semibold text-slate-900">{runId}</span>
            <StatusBadge value={status} />
            <span
              className={`inline-flex items-center gap-1 text-xs ${
                wsConnected ? 'text-emerald-600' : 'text-amber-600'
              }`}
            >
              {wsConnected ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
              {wsConnected ? 'Live WebSocket' : isTerminal ? 'Run ended' : streamUnavailable ? 'Live stream unavailable' : 'Reconnecting...'}
            </span>
          </div>
          <div className="mt-1 text-xs text-slate-500">
            Started: {detail?.run.started_at || 'Now'} · Duration:{' '}
            {detail?.run.duration_ms != null
              ? `${(detail.run.duration_ms / 1000).toFixed(2)}s`
              : `${elapsedSec}s`}
          </div>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={() => {
              void refreshDetail(runId)
              void syncPendingApproval(runId)
            }}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
          {!isTerminal && !streamUnavailable && (
            <button
              type="button"
              disabled={cancelling || status === 'cancelling'}
              onClick={() => void handleCancel()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3 py-2 text-xs font-medium text-white hover:bg-rose-700 disabled:opacity-50"
            >
              <OctagonX className="h-3.5 w-3.5" /> {status === 'cancelling' ? 'Cancelling…' : 'Cancel Run'}
            </button>
          )}
          {isTerminal && (
            <button
              type="button"
              onClick={() => onSelectRun(runId, 'reports')}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-indigo-700"
            >
              <FileText className="h-3.5 w-3.5" /> View Full Report
            </button>
          )}
        </div>
      </div>

      {approvalNotice && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-900 flex items-center justify-between">
          <span>{approvalNotice}</span>
          <button
            type="button"
            onClick={() => setApprovalNotice(null)}
            className="text-amber-700 hover:text-amber-900"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Progress & Steps */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-900">Execution Progress &amp; Event Stream</h3>
            {progressPct !== null && (
              <span className="text-xs font-medium text-indigo-700">{progressPct}%</span>
            )}
          </div>
          {progressPct !== null && (
            <div className="w-full h-2 bg-slate-100 rounded-full overflow-hidden">
              <div
                className="h-full bg-indigo-600 transition-all"
                style={{ width: `${progressPct}%` }}
              />
            </div>
          )}

          <div className="bg-slate-950 text-slate-100 rounded-lg p-3.5 font-mono text-xs h-72 overflow-y-auto space-y-1.5">
            {events.length === 0 ? (
              <div className="text-slate-400">Waiting for live events from QA Bot...</div>
            ) : (
              events.map((ev, idx) => (
                <div key={ev.sequence ?? `${ev.timestamp || idx}-${idx}`} className="flex gap-2">
                  <span className="text-slate-500 shrink-0">
                    {ev.timestamp ? ev.timestamp.slice(11, 19) : '--:--:--'}
                  </span>
                  <span className="text-indigo-400 shrink-0">[{ev.event_type}]</span>
                  <span className="text-slate-200 break-words">{ev.message}</span>
                </div>
              ))
            )}
          </div>

          {warningsAndErrors.length > 0 && (
            <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800 space-y-1">
              <div className="font-semibold">Errors &amp; Warnings</div>
              {warningsAndErrors.map((w, i) => (
                <div key={i}>
                  <span className="font-mono">[{w.event_type}]</span> {w.message}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Latest Screenshot Preview */}
        <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-3">
          <h3 className="text-sm font-semibold text-slate-900">Latest Browser Screenshot</h3>
          {latestShot ? (
            <div className="space-y-2">
              <img
                src={latestShot.image_url}
                alt={latestShot.label}
                className="w-full rounded-lg border border-slate-200 object-contain max-h-64 bg-slate-100"
              />
              <div className="text-xs text-slate-500">
                <div>Label: {latestShot.label}</div>
                <div>Step: {latestShot.step_id || '-'}</div>
              </div>
            </div>
          ) : (
            <div className="h-56 rounded-lg border border-dashed border-slate-200 flex items-center justify-center text-xs text-slate-400 text-center px-4">
              Screenshot preview appears as steps capture evidence.
            </div>
          )}

          {detail && detail.steps.length > 0 && (
            <div className="pt-2 border-t border-slate-100">
              <div className="text-xs font-semibold text-slate-700 mb-2">
                Completed Steps ({detail.steps.length})
              </div>
              <ul className="space-y-1.5 max-h-40 overflow-y-auto text-xs">
                {detail.steps.map((s) => (
                  <li key={s.step_id} className="flex items-center justify-between gap-2">
                    <span className="truncate text-slate-700">
                      {s.action} {s.target || ''}
                    </span>
                    <StatusBadge value={s.verification_status} />
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>

      {/* Interactive Consequential Action Approval Modal */}
      {pendingApproval && (() => {
        const rawTarget = pendingApproval.target || ''
        const textMatch = rawTarget.match(/text=([^,]+)/)
        const roleMatch = rawTarget.match(/role=([^,]+)/)
        const friendlyTarget = textMatch?.[1]?.trim() || rawTarget
        const hasLongSelector = rawTarget.includes('selector=')

        return (
          <div
            className="fixed inset-0 z-50 bg-slate-950/60 backdrop-blur-xs flex items-center justify-center p-4"
            role="dialog"
            aria-modal="true"
            aria-labelledby="approval-modal-title"
          >
            <div className="bg-white rounded-2xl max-w-md w-full shadow-2xl border border-slate-200/80 overflow-hidden">
              <div className="px-6 py-4 border-b border-slate-100 flex items-start gap-3">
                <div className="h-9 w-9 rounded-xl bg-amber-50 border border-amber-200 flex items-center justify-center shrink-0">
                  <ShieldAlert className="h-5 w-5 text-amber-600" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-2">
                    <h2 id="approval-modal-title" className="text-sm font-semibold text-slate-900">
                      Approval Required
                    </h2>
                    <span className="inline-flex items-center rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-indigo-700 ring-1 ring-inset ring-indigo-600/20">
                      {pendingApproval.action}
                    </span>
                  </div>
                  <p className="text-xs text-slate-500 mt-0.5">
                    Paused pending your confirmation.
                  </p>
                </div>
              </div>

              <div className="p-6 space-y-4 text-xs">
                <div className="space-y-3">
                  <div>
                    <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                      Target Element
                    </div>
                    <div className="mt-1 flex items-center gap-2">
                      <span className="text-sm font-semibold text-slate-900 break-words">
                        {friendlyTarget || '-'}
                      </span>
                      {roleMatch?.[1] && (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-600">
                          {roleMatch[1].trim()}
                        </span>
                      )}
                    </div>
                  </div>

                  <div>
                    <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                      Trigger Reason
                    </div>
                    <div className="mt-1 text-slate-700 leading-relaxed">
                      {pendingApproval.reason}
                    </div>
                  </div>

                  {pendingApproval.reasoning && (
                    <div>
                      <div className="text-[11px] font-medium uppercase tracking-wider text-slate-400">
                        Agent Intent
                      </div>
                      <div className="mt-1 text-slate-600 leading-relaxed">
                        {pendingApproval.reasoning}
                      </div>
                    </div>
                  )}

                  {hasLongSelector && (
                    <details className="rounded-lg bg-slate-50 border border-slate-200/80 px-3 py-2">
                      <summary className="cursor-pointer text-[11px] font-medium text-slate-500 hover:text-slate-700 select-none">
                        Technical selector
                      </summary>
                      <div className="mt-1.5 font-mono text-[11px] text-slate-600 break-all leading-relaxed">
                        {rawTarget}
                      </div>
                    </details>
                  )}
                </div>

                {approvalError && (
                  <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-700">
                    {approvalError}
                  </div>
                )}
              </div>

              <div className="px-6 py-3.5 bg-slate-50/80 border-t border-slate-100 flex items-center justify-end gap-2.5">
                <button
                  type="button"
                  disabled={cancelling}
                  onClick={() => void handleCancel()}
                  className="mr-auto inline-flex items-center gap-1.5 rounded-lg px-2 py-2 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                >
                  <OctagonX className="h-3.5 w-3.5" /> Cancel Run
                </button>
                <button
                  type="button"
                  disabled={submittingApproval}
                  onClick={() => void handleApprovalDecision('deny')}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-100 transition-colors disabled:opacity-50"
                >
                  <X className="h-3.5 w-3.5" />
                  {submittingApproval ? 'Submitting...' : 'Reject'}
                </button>
                <button
                  type="button"
                  disabled={submittingApproval}
                  onClick={() => void handleApprovalDecision('approve')}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-700 shadow-xs transition-colors disabled:opacity-50"
                >
                  <Check className="h-3.5 w-3.5" />
                  {submittingApproval ? 'Submitting...' : 'Approve'}
                </button>
              </div>
            </div>
          </div>
        )
      })()}
    </div>
  )
}
