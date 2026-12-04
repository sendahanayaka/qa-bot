import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { NewTestPage } from '../pages/NewTestPage'

describe('Unified NewTestPage (Browser & Windows Desktop)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  function stubEnvAndStart() {
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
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
          json: async () => ({ run_id: 'run_started_unified', status: 'running', body: init?.body }),
        })
      }
      return Promise.resolve({ ok: true, json: async () => ({}) })
    })
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  it('validates browser URL and submits Browser Task-Guided and Autonomous Scan', async () => {
    const fetchMock = stubEnvAndStart()
    const onStarted = vi.fn()
    render(<NewTestPage onStarted={onStarted} onNavigate={vi.fn()} />)

    // Browser without URL rejected
    fireEvent.change(screen.getByLabelText('Target Website URL'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: /Start Test Execution/i }))
    expect(screen.getByRole('alert')).toHaveTextContent(/Target Website URL is required/i)

    // Valid Browser Task-Guided
    fireEvent.change(screen.getByLabelText('Target Website URL'), { target: { value: 'https://example.com' } })
    fireEvent.change(screen.getByLabelText('Natural-Language Testing Goal'), { target: { value: 'Check title' } })
    fireEvent.click(screen.getByRole('button', { name: /Start Test Execution/i }))

    await waitFor(() => {
      expect(onStarted).toHaveBeenCalledWith('run_started_unified')
    })

    // Switch to Autonomous Scan
    fireEvent.click(screen.getByRole('button', { name: /Autonomous Scan/i }))
    expect(screen.queryByLabelText('Natural-Language Testing Goal')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Start Test Execution/i }))

    await waitFor(() => {
      const scanCall = fetchMock.mock.calls.find(
        (c) => c[0] === '/api/runs/start' && String(c[1]?.body).includes('"mode":"scan"'),
      )
      expect(scanCall).toBeDefined()
    })
  })

  it('switches to Windows Desktop Testing, hides browser fields, and submits without URL', async () => {
    const fetchMock = stubEnvAndStart()
    const onStarted = vi.fn()
    render(<NewTestPage onStarted={onStarted} onNavigate={vi.fn()} />)

    fireEvent.click(screen.getByRole('button', { name: /Windows Desktop Testing/i }))

    // Browser-only fields must NOT be visible
    expect(screen.queryByLabelText('Target Website URL')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Browser Engine')).not.toBeInTheDocument()

    // Desktop fields ARE visible
    expect(screen.getByLabelText('Application / Launch Instruction')).toBeInTheDocument()
    expect(screen.getByLabelText('Desktop Automation Backend')).toBeInTheDocument()

    // Submitting without Application fails validation
    fireEvent.click(screen.getByRole('button', { name: /Start Test Execution/i }))
    expect(screen.getByRole('alert')).toHaveTextContent(/Application or launch instruction is required/i)

    // Enter Application + Goal without any URL and submit
    fireEvent.change(screen.getByLabelText('Application / Launch Instruction'), {
      target: { value: 'Open Windows Calculator' },
    })
    fireEvent.change(screen.getByLabelText('Natural-Language Testing Goal'), {
      target: { value: 'Perform 25 + 15, 12 × 8 and 100 ÷ 4, verifying each displayed result.' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Start Test Execution/i }))

    await waitFor(() => {
      expect(onStarted).toHaveBeenCalledWith('run_started_unified')
    })

    const desktopCall = fetchMock.mock.calls.find(
      (c) => c[0] === '/api/runs/start' && String(c[1]?.body).includes('"mode":"desktop"'),
    )
    expect(desktopCall).toBeDefined()
    const sent = JSON.parse(String(desktopCall?.[1]?.body))
    expect(sent.testing_type).toBe('desktop')
    expect(sent.application).toBe('Open Windows Calculator')
    expect(sent.url).toBeUndefined()
  })
})
