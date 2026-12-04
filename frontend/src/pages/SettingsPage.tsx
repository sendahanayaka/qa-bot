import React, { useEffect, useState } from 'react'
import { CheckCircle2, KeyRound, Save } from 'lucide-react'
import { api, setApiToken } from '../api/client'
import type { SettingsResponse } from '../types/qa'

export const SettingsPage: React.FC = () => {
  const [settings, setSettings] = useState<SettingsResponse | null>(null)
  const [tokenInput, setTokenInput] = useState('')
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = () => {
    setError(null)
    api
      .getSettings()
      .then((res) => setSettings(res))
      .catch((err) => setError(err instanceof Error ? err.message : 'Unable to load settings'))
  }

  useEffect(() => {
    load()
  }, [])

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!settings) return
    setSaved(false)
    setError(null)
    try {
      const updated = await api.updateSettings({
        browser_channel: settings.browser_channel,
        headless: settings.headless,
        default_timeout_seconds: settings.default_timeout_seconds,
        generate_html: settings.generate_html,
        generate_json: settings.generate_json,
        generate_csv: settings.generate_csv,
        openrouter_model: settings.openrouter_model,
      })
      setSettings(updated)
      setSaved(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save settings')
    }
  }

  return (
    <div className="max-w-2xl space-y-6">
      {/* Optional memory-only dashboard auth token */}
      <div className="rounded-xl bg-white border border-slate-200 p-5 shadow-xs space-y-3">
        <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
          <KeyRound className="h-4 w-4 text-indigo-600" />
          <span>Dashboard API Bearer Token (In-Memory Only)</span>
        </div>
        <p className="text-xs text-slate-500">
          If <code>QA_BOT_API_TOKEN</code> is enabled on the backend, enter it here. Tokens are kept
          only in memory and never stored in browser localStorage.
        </p>
        <div className="flex gap-2">
          <input
            type="password"
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
            placeholder="Optional API token"
            className="flex-1 rounded-lg border border-slate-300 px-3 py-1.5 text-sm"
          />
          <button
            type="button"
            onClick={() => {
              setApiToken(tokenInput)
              load()
            }}
            className="rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            Apply
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-xs text-rose-800">
          {error}
        </div>
      )}

      {settings && (
        <form
          onSubmit={handleSave}
          className="rounded-xl bg-white border border-slate-200 p-6 shadow-xs space-y-4"
        >
          <h2 className="text-base font-semibold text-slate-900">QA Bot Configuration</h2>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <div>
              <label htmlFor="cfg-browser" className="block text-xs font-medium text-slate-700 mb-1">
                Default Browser
              </label>
              <select
                id="cfg-browser"
                value={settings.browser_channel}
                onChange={(e) => setSettings({ ...settings, browser_channel: e.target.value })}
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
              >
                <option value="chrome">chrome</option>
                <option value="edge">edge</option>
                <option value="auto">auto</option>
              </select>
            </div>

            <div>
              <label htmlFor="cfg-timeout" className="block text-xs font-medium text-slate-700 mb-1">
                Execution Timeout (s)
              </label>
              <input
                id="cfg-timeout"
                type="number"
                min={5}
                max={300}
                value={settings.default_timeout_seconds}
                onChange={(e) =>
                  setSettings({ ...settings, default_timeout_seconds: Number(e.target.value) })
                }
                className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
              />
            </div>
          </div>

          <div>
            <label htmlFor="cfg-model" className="block text-xs font-medium text-slate-700 mb-1">
              OpenRouter Model
            </label>
            <input
              id="cfg-model"
              type="text"
              value={settings.openrouter_model}
              onChange={(e) => setSettings({ ...settings, openrouter_model: e.target.value })}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm font-mono"
            />
            <div className="mt-1 text-[11px] text-slate-500">
              API Key Status:{' '}
              {settings.openrouter_api_key_configured
                ? `Configured (${settings.openrouter_api_key_masked})`
                : 'Not configured (set OPENROUTER_API_KEY in backend environment)'}
            </div>
          </div>

          <div className="space-y-2 text-xs text-slate-700 pt-2">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={settings.headless}
                onChange={(e) => setSettings({ ...settings, headless: e.target.checked })}
              />
              <span>Default to headless browser execution</span>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={settings.generate_html}
                onChange={(e) => setSettings({ ...settings, generate_html: e.target.checked })}
              />
              <span>Generate HTML execution reports</span>
            </label>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={settings.generate_json}
                onChange={(e) => setSettings({ ...settings, generate_json: e.target.checked })}
              />
              <span>Generate JSON execution reports</span>
            </label>
          </div>

          {saved && (
            <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800 inline-flex items-center gap-1.5">
              <CheckCircle2 className="h-4 w-4" /> Settings saved.
            </div>
          )}

          <div className="flex justify-end">
            <button
              type="submit"
              className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-700"
            >
              <Save className="h-4 w-4" /> Save Settings
            </button>
          </div>
        </form>
      )}
    </div>
  )
}
