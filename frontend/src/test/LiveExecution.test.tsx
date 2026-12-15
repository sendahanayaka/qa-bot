import { StrictMode } from 'react'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { LiveExecutionPage } from '../pages/LiveExecutionPage'
import { App } from '../App'

class MockWebSocket {
  static CONNECTING = 0
  static OPEN = 1
  static CLOSING = 2
  static CLOSED = 3

  static instances: MockWebSocket[] = []

  url: string
  readyState = MockWebSocket.CONNECTING
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  closeCalls: Array<{ code?: number; reason?: string }> = []

  constructor(url: string) {
    this.url = url
    MockWebSocket.instances.push(this)
  }

  close(code?: number, reason?: string) {
    this.closeCalls.push({ code, reason })
    this.readyState = MockWebSocket.CLOSED
  }

  triggerOpen() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.(new Event('open'))
  }

  triggerMessage(data: unknown) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(data) }))
  }

  triggerClose() {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.(new CloseEvent('close'))
  }
}

describe('LiveExecutionPage WebSocket lifecycle', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    MockWebSocket.instances = []
    vi.stubGlobal('WebSocket', MockWebSocket)
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 404,
        json: async () => ({ detail: 'Not found yet' }),
      }),
    )
  })

  afterEach(() => {
    window.history.replaceState(null, '', '/')
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('does not close CONNECTING socket on StrictMode unmount, reconnects on drop, and stops after terminal event', () => {
    render(
      <StrictMode>
        <LiveExecutionPage runId="run_ws_test_1" onNavigate={vi.fn()} onSelectRun={vi.fn()} />
      </StrictMode>,
    )

    // StrictMode mounts -> unmounts while CONNECTING -> remounts
    expect(MockWebSocket.instances.length).toBe(2)
    const firstSocket = MockWebSocket.instances[0]
    const activeSocket = MockWebSocket.instances[1]

    // First socket was NOT closed mid-CONNECTING handshake
    expect(firstSocket.closeCalls.length).toBe(0)
    // When first socket finishes opening after unmount, it closes cleanly
    act(() => {
      firstSocket.triggerOpen()
    })
    expect(firstSocket.closeCalls.length).toBe(1)

    // Active socket opens and receives an event
    act(() => {
      activeSocket.triggerOpen()
      activeSocket.triggerMessage({
        run_id: 'run_ws_test_1',
        event_type: 'run_started',
        sequence: 1,
        message: 'Started',
        timestamp: '2026-12-03T10:00:00Z',
      })
    })
    expect(screen.getByText('Started')).toBeInTheDocument()

    // Unexpected disconnect while running -> schedules reconnect
    act(() => {
      activeSocket.triggerClose()
      vi.advanceTimersByTime(600)
    })
    expect(MockWebSocket.instances.length).toBe(3)
    const reconnected = MockWebSocket.instances[2]
    expect(new URL(reconnected.url).searchParams.get('after')).toBe('1')

    // Duplicate replayed event is deduplicated, then terminal event arrives
    act(() => {
      reconnected.triggerOpen()
      reconnected.triggerMessage({
        run_id: 'run_ws_test_1',
        event_type: 'run_started',
        sequence: 1,
        message: 'Started',
        timestamp: '2026-12-03T10:00:00Z',
      })
      reconnected.triggerMessage({
        run_id: 'run_ws_test_1',
        event_type: 'execution_finished',
        sequence: 2,
        status: 'completed',
        message: 'Completed',
        timestamp: '2026-12-03T10:00:05Z',
      })
    })
    expect(screen.getAllByText('Started').length).toBe(1)

    // Closing after terminal status must NOT reconnect
    act(() => {
      reconnected.triggerClose()
      vi.advanceTimersByTime(5000)
    })
    expect(MockWebSocket.instances.length).toBe(3)
  })

  it('opens the selected live run from the URL after a refresh', () => {
    window.history.replaceState(null, '', '/?liveRun=run_refresh_01')
    render(<App />)
    expect(within(screen.getByRole('main')).getByText('run_refresh_01')).toBeInTheDocument()
    expect(new URL(MockWebSocket.instances[0].url).pathname).toBe('/ws/runs/run_refresh_01')
  })

  it('can cancel from a pending approval and waits for the terminal event', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.endsWith('/cancel')) return { ok: true, json: async () => ({ cancelled: true }) }
      return { ok: false, status: 404, json: async () => ({}) }
    }))
    render(<LiveExecutionPage runId="run_cancel_01" onNavigate={vi.fn()} onSelectRun={vi.fn()} />)
    const socket = MockWebSocket.instances[0]
    act(() => {
      socket.triggerOpen()
      socket.triggerMessage({
        run_id: 'run_cancel_01', sequence: 1, event_type: 'approval_required',
        approval: { approval_id: 'approval_01', action: 'click', target: 'Submit', reason: 'Approval needed' },
      })
    })
    const modal = screen.getByRole('dialog')
    await act(async () => {
      fireEvent.click(within(modal).getByRole('button', { name: 'Cancel Run' }))
    })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancelling…' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'View Full Report' })).not.toBeInTheDocument()

    act(() => socket.triggerMessage({
      run_id: 'run_cancel_01', sequence: 2, event_type: 'execution_finished', status: 'cancelled',
    }))
    expect(screen.getByText('cancelled')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'View Full Report' })).toBeInTheDocument()
  })

  it('displays approval popup on approval_required, submits decision, and restores pending approval on mount', async () => {
    const fetchMock = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url.endsWith('/approval') && (!init || !init.method || init.method === 'GET')) {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            run_id: 'run_ws_appr_1',
            pending_approval: {
              approval_id: 'appr_reconn_1',
              run_id: 'run_ws_appr_1',
              action: 'click',
              target: '#send-btn, text=Send message',
              reasoning: 'Click send',
              reason: "Matched consequential operation keyword 'Send message'.",
              requested_at: '2026-12-03T10:00:00Z',
            },
          }),
        })
      }
      if (url.endsWith('/approval') && init?.method === 'POST') {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            run_id: 'run_ws_appr_1',
            approval_id: 'appr_reconn_1',
            decision: 'approve',
            approved: true,
            decided_at: '2026-12-03T10:00:02Z',
          }),
        })
      }
      return Promise.resolve({ ok: false, status: 404, json: async () => ({}) })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<LiveExecutionPage runId="run_ws_appr_1" onNavigate={vi.fn()} onSelectRun={vi.fn()} />)

    // Flush pending approval fetch
    await act(async () => {
      await Promise.resolve()
    })

    expect(screen.getByText('Approval Required')).toBeInTheDocument()
    expect(screen.getAllByText(/Send message/).length).toBeGreaterThan(0)

    const approveBtn = screen.getByRole('button', { name: /Approve/i })
    await act(async () => {
      approveBtn.click()
      await Promise.resolve()
    })

    expect(screen.queryByText('Approval Required')).not.toBeInTheDocument()
    expect(screen.getByText(/Approval submitted; resuming action/i)).toBeInTheDocument()
  })
})
