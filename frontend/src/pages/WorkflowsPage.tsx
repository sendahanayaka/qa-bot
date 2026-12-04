import React, { useEffect, useState } from 'react'
import { CheckCircle2, Play, ShieldCheck } from 'lucide-react'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'
import type { WorkflowItem } from '../types/qa'

interface WorkflowsPageProps {
  onReplayed: (runId: string) => void
}

export const WorkflowsPage: React.FC<WorkflowsPageProps> = ({ onReplayed }) => {
  const [items, setItems] = useState<WorkflowItem[]>([])
  const [selected, setSelected] = useState<WorkflowItem | null>(null)
  const [paramJson, setParamJson] = useState('{}')
  const [approveConsequential, setApproveConsequential] = useState(false)
  const [allowLocal, setAllowLocal] = useState(false)
  const [validation, setValidation] = useState<{ valid: boolean; errors: string[] } | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .listWorkflows()
      .then((res) => {
        setItems(res.items)
        if (res.items.length > 0) {
          void selectWorkflow(res.items[0].workflow_id)
        }
      })
      .catch(() => {})
  }, [])

  const selectWorkflow = async (id: string) => {
    setValidation(null)
    setError(null)
    const wf = await api.getWorkflow(id)
    setSelected(wf)
    const defaults: Record<string, unknown> = {}
    Object.entries(wf.parameters || {}).forEach(([k, p]) => {
      if (p.default !== undefined && p.default !== null) defaults[k] = p.default
    })
    setParamJson(JSON.stringify(defaults, null, 2))
  }

  const parseParams = (): Record<string, unknown> | null => {
    try {
      const parsed = JSON.parse(paramJson || '{}')
      return typeof parsed === 'object' && parsed !== null ? parsed : {}
    } catch {
      setError('Parameters must be valid JSON.')
      return null
    }
  }

  const handleValidate = async () => {
    if (!selected) return
    setError(null)
    const params = parseParams()
    if (!params) return
    const res = await api.validateWorkflow(selected.workflow_id, params)
    setValidation(res)
  }

  const handleReplay = async () => {
    if (!selected) return
    setError(null)
    const params = parseParams()
    if (!params) return
    try {
      const res = await api.replayWorkflow(selected.workflow_id, {
        parameters: params,
        approve_consequential: approveConsequential,
        allow_local: allowLocal,
      })
      onReplayed(res.run_id)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Replay failed')
    }
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
      <div className="rounded-xl bg-white border border-slate-200 p-4 shadow-xs space-y-3">
        <h2 className="text-sm font-semibold text-slate-900">Saved Workflows ({items.length})</h2>
        {items.length === 0 ? (
          <div className="text-xs text-slate-400 py-8 text-center">
            No saved workflows found. Record one with <code>qa-bot workflow record</code>.
          </div>
        ) : (
          <ul className="space-y-2">
            {items.map((wf) => (
              <li key={wf.workflow_id}>
                <button
                  type="button"
                  onClick={() => void selectWorkflow(wf.workflow_id)}
                  className={`w-full text-left rounded-lg border p-3 transition-colors ${
                    selected?.workflow_id === wf.workflow_id
                      ? 'border-indigo-600 bg-indigo-50/50'
                      : 'border-slate-200 hover:bg-slate-50'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-900">{wf.name}</span>
                    <StatusBadge value={wf.target_mode} />
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-slate-500">
                    {wf.workflow_id} · v{wf.version} · {wf.step_count} steps
                  </div>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="lg:col-span-2 rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-4">
        {!selected ? (
          <div className="text-sm text-slate-400 py-12 text-center">
            Select a workflow to inspect, validate, and replay.
          </div>
        ) : (
          <>
            <div className="flex items-start justify-between gap-3">
              <div>
                <h3 className="text-base font-semibold text-slate-900">{selected.name}</h3>
                <p className="text-xs text-slate-500 mt-0.5">{selected.description || 'No description.'}</p>
              </div>
              <StatusBadge value={selected.target_mode} />
            </div>

            {selected.steps && selected.steps.length > 0 && (
              <div>
                <div className="text-xs font-semibold text-slate-700 mb-2">Workflow Steps</div>
                <div className="border border-slate-200 rounded-lg divide-y divide-slate-100 max-h-56 overflow-y-auto text-xs">
                  {selected.steps.map((s) => (
                    <div key={s.step_index} className="px-3 py-2 flex items-center justify-between gap-2">
                      <div>
                        <span className="font-mono text-slate-400 mr-2">#{s.step_index}</span>
                        <span className="font-semibold text-slate-800">{s.action}</span>
                        {s.url && <span className="ml-2 text-slate-500">{s.url}</span>}
                      </div>
                      {s.is_consequential && (
                        <span className="text-[10px] bg-amber-100 text-amber-800 px-1.5 py-0.5 rounded">
                          Consequential
                        </span>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div>
              <label htmlFor="wf-params" className="block text-xs font-medium text-slate-700 mb-1">
                Replay Parameters (JSON)
              </label>
              <textarea
                id="wf-params"
                rows={4}
                value={paramJson}
                onChange={(e) => setParamJson(e.target.value)}
                className="w-full rounded-lg border border-slate-300 p-2.5 font-mono text-xs"
              />
            </div>

            <div className="flex flex-wrap gap-4 text-xs text-slate-700">
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={approveConsequential}
                  onChange={(e) => setApproveConsequential(e.target.checked)}
                />
                <span>Approve consequential steps</span>
              </label>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={allowLocal}
                  onChange={(e) => setAllowLocal(e.target.checked)}
                />
                <span>Allow localhost targets</span>
              </label>
            </div>

            {validation && (
              <div
                className={`rounded-lg border px-3 py-2 text-xs ${
                  validation.valid
                    ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                    : 'border-rose-200 bg-rose-50 text-rose-800'
                }`}
              >
                {validation.valid ? (
                  <span className="inline-flex items-center gap-1.5">
                    <CheckCircle2 className="h-3.5 w-3.5" /> Workflow &amp; parameters are valid.
                  </span>
                ) : (
                  validation.errors.join('; ')
                )}
              </div>
            )}

            {error && (
              <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                {error}
              </div>
            )}

            <div className="flex items-center justify-end gap-2.5">
              <button
                type="button"
                onClick={() => void handleValidate()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 px-3.5 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <ShieldCheck className="h-3.5 w-3.5" /> Validate
              </button>
              <button
                type="button"
                onClick={() => void handleReplay()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-700"
              >
                <Play className="h-3.5 w-3.5" /> Replay Workflow
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
