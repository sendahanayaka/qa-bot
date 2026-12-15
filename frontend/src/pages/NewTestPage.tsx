import React, { useEffect, useState } from 'react'
import { ChevronDown, ChevronRight, Globe, Monitor, PlayCircle, ShieldAlert } from 'lucide-react'
import { api } from '../api/client'
import type { EnvironmentResponse, PageId } from '../types/qa'

interface NewTestPageProps {
  onStarted: (runId: string) => void
  onNavigate?: (page: PageId) => void
}

export const NewTestPage: React.FC<NewTestPageProps> = ({ onStarted }) => {
  const [testingType, setTestingType] = useState<'browser' | 'desktop'>('browser')
  const [browserMode, setBrowserMode] = useState<'guided' | 'scan'>('guided')

  // Browser fields
  const [url, setUrl] = useState('https://example.com')
  const [browserChannel, setBrowserChannel] = useState('chrome')
  const [headless, setHeadless] = useState(false)
  const [maxPages, setMaxPages] = useState(10)
  const [maxDepth, setMaxDepth] = useState(2)
  const [allowLocal, setAllowLocal] = useState(false)
  const [useAi, setUseAi] = useState(true)

  // Desktop fields
  const [application, setApplication] = useState('')
  const [desktopBackend, setDesktopBackend] = useState<'uia' | 'win32'>('uia')
  const [ocrEnabled, setOcrEnabled] = useState(true)

  // Shared fields
  const [goal, setGoal] = useState('')
  const [maxSteps, setMaxSteps] = useState(25)
  const [timeoutSeconds, setTimeoutSeconds] = useState(180)
  const [approveConsequential, setApproveConsequential] = useState(false)
  const [showAdvanced, setShowAdvanced] = useState(false)

  const [env, setEnv] = useState<EnvironmentResponse | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .getEnvironment()
      .then((res) => {
        setEnv(res)
        if (res.browsers.length > 0) {
          setBrowserChannel(res.browsers[0].channel)
        }
        if (res.desktop_backend === 'win32' || res.desktop_backend === 'uia') {
          setDesktopBackend(res.desktop_backend)
        }
        setOcrEnabled(res.ocr_enabled)
      })
      .catch(() => {
        // non-blocking
      })
  }, [])

  const handleSelectTestingType = (next: 'browser' | 'desktop') => {
    setTestingType(next)
    setError(null)
  }

  const validateAndSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)

    if (testingType === 'browser') {
      const trimmedUrl = url.trim()
      if (!trimmedUrl) {
        setError('Target Website URL is required for browser testing.')
        return
      }
      try {
        const parsed = new URL(trimmedUrl)
        if (!['http:', 'https:'].includes(parsed.protocol)) {
          setError('Target Website URL must use http:// or https://.')
          return
        }
      } catch {
        setError('Please enter a valid Target Website URL (e.g., https://example.com).')
        return
      }
      if (browserMode === 'guided' && !goal.trim()) {
        setError('Natural-Language Testing Goal is required for Task-Guided Testing.')
        return
      }
    } else {
      if (!application.trim()) {
        setError('Application or launch instruction is required for Windows desktop testing.')
        return
      }
      if (!goal.trim()) {
        setError('Natural-Language Testing Goal is required for Windows desktop testing.')
        return
      }
    }

    setSubmitting(true)
    try {
      const res =
        testingType === 'browser'
          ? await api.startTask({
              testing_type: 'browser',
              mode: browserMode,
              url: url.trim(),
              goal: browserMode === 'guided' ? goal.trim() : undefined,
              browser_channel: browserChannel,
              headless,
              max_steps: maxSteps,
              timeout_seconds: timeoutSeconds,
              max_pages: maxPages,
              max_depth: maxDepth,
              allow_local: allowLocal,
              use_ai: useAi,
              approve_consequential: approveConsequential,
            })
          : await api.startTask({
              testing_type: 'desktop',
              mode: 'desktop',
              application: application.trim(),
              goal: goal.trim(),
              desktop_backend: desktopBackend,
              ocr_enabled: ocrEnabled,
              max_steps: maxSteps,
              timeout_seconds: timeoutSeconds,
              approve_consequential: approveConsequential,
            })
      onStarted(res.run_id)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to start execution')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="max-w-3xl mx-auto space-y-6">
      <div className="rounded-xl bg-white border border-slate-200 p-6 shadow-xs">
        <div className="mb-5">
          <h2 className="text-base font-semibold text-slate-900">New Test</h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Choose Browser or Windows Desktop automation to configure and launch a run.
          </p>
        </div>

        <form onSubmit={validateAndSubmit} noValidate className="space-y-5">
          {/* Primary Testing Type Selector */}
          <div>
            <div className="text-xs font-medium text-slate-700 mb-2">Testing Type</div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <button
                type="button"
                onClick={() => handleSelectTestingType('browser')}
                aria-pressed={testingType === 'browser'}
                className={`rounded-xl border p-4 text-left transition-all flex items-start gap-3 ${
                  testingType === 'browser'
                    ? 'border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600 text-indigo-950'
                    : 'border-slate-200 hover:bg-slate-50 text-slate-800'
                }`}
              >
                <div
                  className={`h-9 w-9 rounded-lg flex items-center justify-center shrink-0 ${
                    testingType === 'browser'
                      ? 'bg-indigo-600 text-white'
                      : 'bg-slate-100 text-slate-600'
                  }`}
                >
                  <Globe className="h-4 w-4" />
                </div>
                <div>
                  <div className="text-sm font-semibold">Browser Testing</div>
                  <div className="text-xs text-slate-500 mt-0.5">
                    Websites and web applications via direct CDP.
                  </div>
                </div>
              </button>

              <button
                type="button"
                onClick={() => handleSelectTestingType('desktop')}
                aria-pressed={testingType === 'desktop'}
                className={`rounded-xl border p-4 text-left transition-all flex items-start gap-3 ${
                  testingType === 'desktop'
                    ? 'border-indigo-600 bg-indigo-50/70 ring-1 ring-indigo-600 text-indigo-950'
                    : 'border-slate-200 hover:bg-slate-50 text-slate-800'
                }`}
              >
                <div
                  className={`h-9 w-9 rounded-lg flex items-center justify-center shrink-0 ${
                    testingType === 'desktop'
                      ? 'bg-indigo-600 text-white'
                      : 'bg-slate-100 text-slate-600'
                  }`}
                >
                  <Monitor className="h-4 w-4" />
                </div>
                <div>
                  <div className="text-sm font-semibold">Windows Desktop Testing</div>
                  <div className="text-xs text-slate-500 mt-0.5">
                    Native Windows applications via UI Automation.
                  </div>
                </div>
              </button>
            </div>
          </div>

          {/* Browser Testing Fields */}
          {testingType === 'browser' && (
            <>
              <div className="grid grid-cols-2 gap-3">
                <button
                  type="button"
                  onClick={() => setBrowserMode('guided')}
                  className={`rounded-lg border p-3 text-left transition-colors ${
                    browserMode === 'guided'
                      ? 'border-indigo-600 bg-indigo-50/60 text-indigo-950'
                      : 'border-slate-200 hover:bg-slate-50'
                  }`}
                >
                  <div className="text-sm font-semibold">Task-Guided Testing</div>
                  <div className="text-xs text-slate-500 mt-0.5">
                    AI-driven Observe → Plan → Act → Verify loop.
                  </div>
                </button>
                <button
                  type="button"
                  onClick={() => setBrowserMode('scan')}
                  className={`rounded-lg border p-3 text-left transition-colors ${
                    browserMode === 'scan'
                      ? 'border-indigo-600 bg-indigo-50/60 text-indigo-950'
                      : 'border-slate-200 hover:bg-slate-50'
                  }`}
                >
                  <div className="text-sm font-semibold">Autonomous Scan</div>
                  <div className="text-xs text-slate-500 mt-0.5">
                    Crawl pages and run automated safety checks.
                  </div>
                </button>
              </div>

              <div>
                <label htmlFor="target-url" className="block text-xs font-medium text-slate-700 mb-1">
                  Target Website URL
                </label>
                <input
                  id="target-url"
                  type="url"
                  value={url}
                  onChange={(e) => setUrl(e.target.value)}
                  placeholder="https://example.com"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>

              {browserMode === 'guided' && (
                <div>
                  <label htmlFor="testing-goal" className="block text-xs font-medium text-slate-700 mb-1">
                    Natural-Language Testing Goal
                  </label>
                  <textarea
                    id="testing-goal"
                    rows={3}
                    value={goal}
                    onChange={(e) => setGoal(e.target.value)}
                    placeholder="e.g., Verify that the homepage loads and the search form returns results."
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                  />
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label htmlFor="browser-select" className="block text-xs font-medium text-slate-700 mb-1">
                    Browser Engine
                  </label>
                  <select
                    id="browser-select"
                    value={browserChannel}
                    onChange={(e) => setBrowserChannel(e.target.value)}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
                  >
                    {env && env.browsers.length > 0 ? (
                      env.browsers.map((b) => (
                        <option key={b.channel} value={b.channel}>
                          {b.channel} (detected)
                        </option>
                      ))
                    ) : (
                      <>
                        <option value="chrome">chrome</option>
                        <option value="edge">edge</option>
                      </>
                    )}
                  </select>
                </div>

                {browserMode === 'guided' ? (
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                    <label htmlFor="max-steps" className="block text-xs font-medium text-slate-700 mb-1">
                      Maximum Steps
                    </label>
                    <input
                      id="max-steps"
                      type="number"
                      min={1}
                      max={100}
                      value={maxSteps}
                      onChange={(e) => setMaxSteps(Number(e.target.value))}
                      className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                    />
                    </div>
                    <div>
                      <label htmlFor="browser-timeout" className="block text-xs font-medium text-slate-700 mb-1">Run Timeout (seconds)</label>
                      <input id="browser-timeout" type="number" min={5} max={600} value={timeoutSeconds}
                        onChange={(e) => setTimeoutSeconds(Number(e.target.value))}
                        className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
                    </div>
                  </div>
                ) : (
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label htmlFor="max-pages" className="block text-xs font-medium text-slate-700 mb-1">
                        Max Pages
                      </label>
                      <input
                        id="max-pages"
                        type="number"
                        min={1}
                        max={200}
                        value={maxPages}
                        onChange={(e) => setMaxPages(Number(e.target.value))}
                        className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                      />
                    </div>
                    <div>
                      <label htmlFor="max-depth" className="block text-xs font-medium text-slate-700 mb-1">
                        Max Depth
                      </label>
                      <input
                        id="max-depth"
                        type="number"
                        min={0}
                        max={10}
                        value={maxDepth}
                        onChange={(e) => setMaxDepth(Number(e.target.value))}
                        className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                      />
                    </div>
                  </div>
                )}
              </div>
            </>
          )}

          {/* Windows Desktop Testing Fields */}
          {testingType === 'desktop' && (
            <>
              <div>
                <label htmlFor="desktop-app" className="block text-xs font-medium text-slate-700 mb-1">
                  Application / Launch Instruction
                </label>
                <input
                  id="desktop-app"
                  type="text"
                  value={application}
                  onChange={(e) => setApplication(e.target.value)}
                  placeholder="e.g., Open Windows Calculator or Untitled - Notepad"
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <div>
                <label htmlFor="testing-goal" className="block text-xs font-medium text-slate-700 mb-1">
                  Natural-Language Testing Goal
                </label>
                <textarea
                  id="testing-goal"
                  rows={3}
                  value={goal}
                  onChange={(e) => setGoal(e.target.value)}
                  placeholder="e.g., Perform 25 + 15, 12 × 8 and 100 ÷ 4, verifying each displayed result."
                  className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label htmlFor="desktop-backend" className="block text-xs font-medium text-slate-700 mb-1">
                    Desktop Automation Backend
                  </label>
                  <select
                    id="desktop-backend"
                    value={desktopBackend}
                    onChange={(e) => setDesktopBackend(e.target.value as 'uia' | 'win32')}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm bg-white"
                  >
                    <option value="uia">Windows UI Automation (uia)</option>
                    <option value="win32">Win32 Classic (win32)</option>
                  </select>
                </div>

                <div>
                  <label htmlFor="max-steps" className="block text-xs font-medium text-slate-700 mb-1">
                    Maximum Steps
                  </label>
                  <input
                    id="max-steps"
                    type="number"
                    min={1}
                    max={100}
                    value={maxSteps}
                    onChange={(e) => setMaxSteps(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
                  />
                </div>
              </div>
            </>
          )}

          {/* Collapsible Advanced Settings */}
          <div className="rounded-lg border border-slate-200 bg-slate-50/70">
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              className="w-full px-4 py-2.5 flex items-center justify-between text-xs font-medium text-slate-700 hover:text-slate-900"
            >
              <span>Advanced Settings</span>
              {showAdvanced ? (
                <ChevronDown className="h-4 w-4 text-slate-500" />
              ) : (
                <ChevronRight className="h-4 w-4 text-slate-500" />
              )}
            </button>

            {showAdvanced && (
              <div className="px-4 pb-3.5 pt-1 border-t border-slate-200/80 space-y-2.5 text-xs text-slate-700">
                {testingType === 'browser' && (
                  <>
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={headless}
                        onChange={(e) => setHeadless(e.target.checked)}
                      />
                      <span>Run browser in headless mode</span>
                    </label>
                    <label className="flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={allowLocal}
                        onChange={(e) => setAllowLocal(e.target.checked)}
                      />
                      <span>Allow localhost / private network targets</span>
                    </label>
                    {browserMode === 'scan' && (
                      <label className="flex items-center gap-2">
                        <input
                          type="checkbox"
                          checked={useAi}
                          onChange={(e) => setUseAi(e.target.checked)}
                        />
                        <span>Use AI for scan test generation</span>
                      </label>
                    )}
                  </>
                )}

                {testingType === 'desktop' && (
                  <label className="flex items-center gap-2">
                    <input
                      type="checkbox"
                      checked={ocrEnabled}
                      onChange={(e) => setOcrEnabled(e.target.checked)}
                    />
                    <span>Enable OCR visual fallback when UIA targeting is unavailable</span>
                  </label>
                )}

                <label className="flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={approveConsequential}
                    onChange={(e) => setApproveConsequential(e.target.checked)}
                  />
                  <span className="flex items-center gap-1">
                    <ShieldAlert className="h-3.5 w-3.5 text-amber-600" />
                    Pre-approve consequential actions (skip interactive confirmation)
                  </span>
                </label>
              </div>
            )}
          </div>

          {error && (
            <div
              role="alert"
              className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700"
            >
              {error}
            </div>
          )}

          <div className="flex justify-end">
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2.5 text-sm font-medium text-white hover:bg-indigo-700 transition-colors disabled:opacity-60"
            >
              <PlayCircle className="h-4 w-4" />
              <span>{submitting ? 'Starting Execution...' : 'Start Test Execution'}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
