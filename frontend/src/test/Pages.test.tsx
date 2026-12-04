import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { NewTestPage } from '../pages/NewTestPage'
import { ReportsPage } from '../pages/ReportsPage'
import { ScreenshotsPage } from '../pages/ScreenshotsPage'
import { SettingsPage } from '../pages/SettingsPage'
import { WorkflowsPage } from '../pages/WorkflowsPage'

describe('Dashboard Feature Pages', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('NewTestPage submits guided test and triggers onStarted', async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/environment') {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            platform: 'win32',
            python_version: '3.13.15',
            browsers: [{ channel: 'chrome', available: true }],
            desktop_supported: true,
            desktop_backend: 'uia',
            ocr_enabled: true,
            active_executions: [],
          }),
        })
      }
      if (url === '/api/runs/start') {
        return Promise.resolve({
          ok: true,
          json: async () => ({ run_id: 'browser_started_01', status: 'running' }),
        })
      }
      return Promise.resolve({ ok: true, json: async () => ({}) })
    })
    vi.stubGlobal('fetch', fetchMock)

    const onStarted = vi.fn()
    render(<NewTestPage onStarted={onStarted} onNavigate={vi.fn()} />)

    fireEvent.change(screen.getByLabelText('Natural-Language Testing Goal'), {
      target: { value: 'Verify login page' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Start Test Execution/i }))

    await waitFor(() => {
      expect(onStarted).toHaveBeenCalledWith('browser_started_01')
    })
  })

  it('ScreenshotsPage renders gallery and opens evidence viewer modal', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          items: [
            {
              screenshot_id: 'shot_1',
              run_id: 'run_abc',
              step_id: 'step_02',
              label: 'failure_step_02',
              category: 'failure',
              file_name: 'fail.png',
              image_url: '/api/screenshots/run_abc/fail.png',
              download_url: '/api/screenshots/run_abc/fail.png?download=1',
              full_page: false,
              byte_size: 1200,
              captured_at: '2026-12-03T10:00:00Z',
              related_error: 'Element not found',
            },
          ],
        }),
      }),
    )

    render(<ScreenshotsPage onSelectRun={vi.fn()} />)
    await waitFor(() => {
      expect(screen.getByText('failure_step_02')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Inspect' }))
    expect(screen.getByText('Open Execution Report')).toBeInTheDocument()
  })

  it('ReportsPage displays summary, issues, failed steps, and visual diffs', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((url: string) => {
        if (url.startsWith('/api/runs?')) {
          return Promise.resolve({
            ok: true,
            json: async () => ({ total: 1, items: [{ run_id: 'run_rep_1', status: 'failed' }] }),
          })
        }
        return Promise.resolve({
          ok: true,
          json: async () => ({
            run: {
              run_id: 'run_rep_1',
              status: 'failed',
              execution_mode: 'task_guided',
              target_url: 'https://example.com',
              duration_ms: 1500,
              total_steps: 2,
              passed_steps: 1,
              failed_steps: 1,
              verified_steps: 1,
              uncertain_steps: 0,
              primary_engine: 'cdp_browser',
            },
            steps: [
              {
                step_id: 'step_002',
                action: 'click',
                target: '#missing',
                status: 'failed',
                verification_status: 'failed',
                error_type: 'target_not_found',
                error_message: 'Missing element',
                screenshot_references: [],
              },
            ],
            events: [],
            screenshots: [],
            issues: [
              {
                issue_id: 'iss_1',
                title: 'Step 2 (click): target_not_found',
                description: 'Missing element',
                severity: 'Medium',
                classification: 'Automation Error',
                detection_source: 'Automation failures',
                status: 'Needs Investigation',
                run_id: 'run_rep_1',
                step_id: 'step_002',
                is_ai_suggestion: false,
              },
            ],
            warnings: [],
            visual_diffs: [
              {
                passed: false,
                diff_percentage: 5.2,
                threshold_percentage: 1.0,
                notes: 'Visual diff detected',
              },
            ],
            recommendations: [],
            has_html_report: true,
            has_json_report: true,
          }),
        })
      }),
    )

    render(<ReportsPage runId="run_rep_1" onSelectRun={vi.fn()} />)
    await waitFor(() => {
      expect(screen.getByText('Automation Error')).toBeInTheDocument()
      expect(screen.getByText(/Diff: 5.2%/)).toBeInTheDocument()
    })
  })

  it('WorkflowsPage validates workflows and SettingsPage masks API key', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((url: string) => {
        if (url === '/api/workflows') {
          return Promise.resolve({
            ok: true,
            json: async () => ({
              items: [
                {
                  workflow_id: 'wf_1',
                  name: 'Login Flow',
                  description: 'Test login',
                  version: 1,
                  target_mode: 'browser',
                  step_count: 1,
                  parameters: {},
                },
              ],
            }),
          })
        }
        if (url === '/api/workflows/wf_1') {
          return Promise.resolve({
            ok: true,
            json: async () => ({
              workflow_id: 'wf_1',
              name: 'Login Flow',
              description: 'Test login',
              version: 1,
              target_mode: 'browser',
              step_count: 1,
              parameters: {},
              steps: [{ step_index: 1, engine: 'cdp_browser', action: 'navigate', url: 'https://example.com' }],
            }),
          })
        }
        if (url === '/api/workflows/wf_1/validate') {
          return Promise.resolve({ ok: true, json: async () => ({ valid: true, errors: [] }) })
        }
        if (url === '/api/settings') {
          return Promise.resolve({
            ok: true,
            json: async () => ({
              browser_channel: 'chrome',
              headless: false,
              default_timeout_seconds: 30,
              screenshot_auto_capture: true,
              generate_html: true,
              generate_json: true,
              generate_csv: false,
              openrouter_model: 'anthropic/claude-3.5-sonnet',
              openrouter_base_url: 'https://openrouter.ai/api/v1',
              openrouter_api_key_configured: true,
              openrouter_api_key_masked: '***7890',
            }),
          })
        }
        return Promise.resolve({ ok: true, json: async () => ({}) })
      }),
    )

    render(<WorkflowsPage onReplayed={vi.fn()} />)
    await waitFor(() => {
      expect(screen.getByText('Login Flow')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByRole('button', { name: /Validate/i }))
    await waitFor(() => {
      expect(screen.getByText(/Workflow & parameters are valid/i)).toBeInTheDocument()
    })

    render(<SettingsPage />)
    await waitFor(() => {
      expect(screen.getByText(/Configured \(\*\*\*7890\)/)).toBeInTheDocument()
    })
  })
})
