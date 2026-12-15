import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import App from '../App'
import { NAV_ITEMS } from '../components/Layout'

const mockOverview = {
  total_executions: 12,
  successful_executions: 10,
  failed_executions: 2,
  success_rate_pct: 83.3,
  recent_executions: [
    {
      run_id: 'browser_20261203_01',
      status: 'completed',
      execution_mode: 'task_guided',
      target_url: 'https://example.com',
      duration_ms: 2500,
      total_steps: 4,
      passed_steps: 4,
      failed_steps: 0,
      verified_steps: 4,
      uncertain_steps: 0,
      primary_engine: 'cdp_browser',
    },
  ],
  trends: [{ date: '2026-12-03', passed: 10, failed: 2, total: 12 }],
  recent_errors: [],
  recent_issues: [],
}

describe('Dashboard Layout & Overview UI', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((url: string) => {
        if (url.startsWith('/api/runs')) {
          return Promise.resolve({
            ok: true,
            json: async () => ({ items: mockOverview.recent_executions, total: 1 }),
          })
        }
        return Promise.resolve({
          ok: true,
          json: async () => mockOverview,
        })
      }),
    )
  })

  it('renders all sidebar navigation items and overview metrics', async () => {
    render(<App />)

    for (const item of NAV_ITEMS) {
      expect(screen.getAllByText(item.label).length).toBeGreaterThan(0)
    }

    await waitFor(() => {
      expect(screen.getByText('12')).toBeInTheDocument()
      expect(screen.getByText('83.3%')).toBeInTheDocument()
      expect(screen.getByText('browser_20261203_01')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Test History' }))
    expect(screen.getByText(/history/i, { selector: 'h1' })).toBeInTheDocument()
    await waitFor(() => {
      expect(screen.getByText('browser_20261203_01')).toBeInTheDocument()
    })
  })
})
