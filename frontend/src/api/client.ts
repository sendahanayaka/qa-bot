import type {
  AnalyticsResponse,
  DetectedIssue,
  EnvironmentResponse,
  OverviewResponse,
  PendingApprovalItem,
  RunDetailResponse,
  RunSummaryItem,
  ScreenshotItem,
  SettingsResponse,
  WorkflowItem,
} from '../types/qa'

let apiToken: string | null = null

export function setApiToken(token: string | null): void {
  apiToken = token ? token.trim() : null
}

function buildHeaders(extra?: Record<string, string>): HeadersInit {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...extra,
  }
  if (apiToken) {
    headers['Authorization'] = `Bearer ${apiToken}`
  }
  return headers
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    cache: 'no-store',
    ...init,
    headers: buildHeaders((init?.headers as Record<string, string>) || undefined),
  })
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const data = await res.json()
      if (data?.detail) detail = String(data.detail)
    } catch {
      // ignore non-json error bodies
    }
    throw new Error(detail)
  }
  return (await res.json()) as T
}

export const api = {
  getOverview: () => request<OverviewResponse>('/api/overview'),

  startTask: (payload: {
    testing_type?: 'browser' | 'desktop'
    mode: 'guided' | 'scan' | 'desktop'
    url?: string
    goal?: string
    application?: string
    browser_channel?: string
    headless?: boolean
    desktop_backend?: 'uia' | 'win32'
    ocr_enabled?: boolean
    max_pages?: number
    max_depth?: number
    max_steps?: number
    timeout_seconds?: number
    allow_local?: boolean
    use_ai?: boolean
    approve_consequential?: boolean
  }) =>
    request<{ run_id: string; status: string }>('/api/runs/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  cancelRun: (runId: string) =>
    request<{ run_id: string; cancelled: boolean }>(`/api/runs/${encodeURIComponent(runId)}/cancel`, {
      method: 'POST',
    }),

  getPendingApproval: (runId: string) =>
    request<{ run_id: string; pending_approval: PendingApprovalItem | null }>(
      `/api/runs/${encodeURIComponent(runId)}/approval`,
    ),

  submitApproval: (runId: string, approvalId: string, decision: 'approve' | 'deny') =>
    request<{
      run_id: string
      approval_id: string
      decision: string
      approved: boolean
      decided_at: string
    }>(`/api/runs/${encodeURIComponent(runId)}/approval`, {
      method: 'POST',
      body: JSON.stringify({ approval_id: approvalId, decision }),
    }),

  listRuns: (params?: { search?: string; status?: string; mode?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams()
    if (params?.search) qs.set('search', params.search)
    if (params?.status) qs.set('status', params.status)
    if (params?.mode) qs.set('mode', params.mode)
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.offset !== undefined) qs.set('offset', String(params.offset))
    return request<{ total: number; items: RunSummaryItem[] }>(`/api/runs?${qs.toString()}`)
  },

  getRunDetail: (runId: string) => request<RunDetailResponse>(`/api/runs/${encodeURIComponent(runId)}`),

  compareRuns: (runA: string, runB: string) =>
    request<Record<string, unknown>>(
      `/api/runs/compare?run_a=${encodeURIComponent(runA)}&run_b=${encodeURIComponent(runB)}`,
    ),

  listScreenshots: (params?: { run_id?: string; category?: string; date?: string; search?: string }) => {
    const qs = new URLSearchParams()
    if (params?.run_id) qs.set('run_id', params.run_id)
    if (params?.category) qs.set('category', params.category)
    if (params?.date) qs.set('date', params.date)
    if (params?.search) qs.set('search', params.search)
    return request<{ items: ScreenshotItem[] }>(`/api/screenshots?${qs.toString()}`)
  },

  getRunIssues: (runId: string) =>
    request<{ items: DetectedIssue[] }>(`/api/runs/${encodeURIComponent(runId)}/issues`),

  listWorkflows: () => request<{ items: WorkflowItem[] }>('/api/workflows'),

  getWorkflow: (id: string) => request<WorkflowItem>(`/api/workflows/${encodeURIComponent(id)}`),

  validateWorkflow: (id: string, parameters?: Record<string, unknown>) =>
    request<{ valid: boolean; errors: string[] }>(`/api/workflows/${encodeURIComponent(id)}/validate`, {
      method: 'POST',
      body: JSON.stringify({ parameters: parameters || {} }),
    }),

  replayWorkflow: (id: string, payload: { parameters?: Record<string, unknown>; approve_consequential?: boolean; allow_local?: boolean }) =>
    request<{ run_id: string; status: string }>(`/api/workflows/${encodeURIComponent(id)}/replay`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getAnalytics: (params?: { status?: string; mode?: string; engine?: string }) => {
    const qs = new URLSearchParams()
    if (params?.status) qs.set('status', params.status)
    if (params?.mode) qs.set('mode', params.mode)
    if (params?.engine) qs.set('engine', params.engine)
    return request<AnalyticsResponse>(`/api/analytics?${qs.toString()}`)
  },

  getEnvironment: () => request<EnvironmentResponse>('/api/environment'),

  getSettings: () => request<SettingsResponse>('/api/settings'),

  updateSettings: (payload: Partial<SettingsResponse>) =>
    request<SettingsResponse>('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
}

export function getRunWebSocketUrl(runId: string, after = 0): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const url = new URL(`${proto}//${window.location.host}/ws/runs/${encodeURIComponent(runId)}`)
  if (apiToken) url.searchParams.set('token', apiToken)
  if (after > 0) url.searchParams.set('after', String(after))
  return url.href
}
