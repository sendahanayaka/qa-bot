import React, { useEffect, useState } from 'react'
import { Chrome, Monitor, RefreshCw } from 'lucide-react'
import { api } from '../api/client'
import { StatusBadge } from '../components/StatusBadge'
import type { EnvironmentResponse } from '../types/qa'

export const EnvironmentPage: React.FC = () => {
  const [env, setEnv] = useState<EnvironmentResponse | null>(null)
  const [loading, setLoading] = useState(true)

  const load = () => {
    setLoading(true)
    api
      .getEnvironment()
      .then((res) => setEnv(res))
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    load()
  }, [])

  if (loading && !env) {
    return <div className="text-sm text-slate-500 py-10 text-center">Loading environment status...</div>
  }

  return (
    <div className="space-y-6">
      <div className="flex justify-end">
        <button
          type="button"
          onClick={load}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </button>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
            <Chrome className="h-4 w-4 text-indigo-600" />
            <span>Browser Engines (Direct CDP)</span>
          </div>
          {env?.browsers.length ? (
            <ul className="space-y-2 text-xs">
              {env.browsers.map((b) => (
                <li
                  key={b.channel}
                  className="flex items-center justify-between rounded-lg border border-slate-100 bg-slate-50 px-3 py-2"
                >
                  <span className="font-semibold capitalize">{b.channel}</span>
                  <StatusBadge value={b.available ? 'completed' : 'failed'} />
                </li>
              ))}
            </ul>
          ) : (
            <div className="text-xs text-slate-400">No Chromium browsers detected.</div>
          )}
        </div>

        <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
            <Monitor className="h-4 w-4 text-indigo-600" />
            <span>Windows Desktop &amp; Runtime</span>
          </div>
          <dl className="grid grid-cols-2 gap-2 text-xs">
            <dt className="text-slate-500">Platform</dt>
            <dd className="font-mono text-slate-800">{env?.platform}</dd>
            <dt className="text-slate-500">Python</dt>
            <dd className="font-mono text-slate-800">{env?.python_version}</dd>
            <dt className="text-slate-500">Windows UIA</dt>
            <dd>{env?.desktop_supported ? 'Available' : 'Unavailable'}</dd>
            <dt className="text-slate-500">Desktop Backend</dt>
            <dd className="font-mono">{env?.desktop_backend}</dd>
            <dt className="text-slate-500">OCR Fallback</dt>
            <dd>{env?.ocr_enabled ? 'Enabled' : 'Disabled'}</dd>
          </dl>
        </div>
      </div>

      <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-3">
        <h3 className="text-sm font-semibold text-slate-900">
          Active Executions ({env?.active_executions.length || 0})
        </h3>
        {!env?.active_executions.length ? (
          <div className="text-xs text-slate-400">No executions currently running.</div>
        ) : (
          <ul className="space-y-2 text-xs">
            {env.active_executions.map((ex) => (
              <li
                key={ex.run_id}
                className="flex items-center justify-between rounded-lg border border-slate-100 px-3 py-2"
              >
                <span className="font-mono">{ex.run_id}</span>
                <span className="text-slate-500">{ex.mode}</span>
                <StatusBadge value={ex.status} />
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}
