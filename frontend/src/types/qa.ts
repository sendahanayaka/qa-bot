export type PageId =
  | 'overview'
  | 'new-test'
  | 'live'
  | 'history'
  | 'screenshots'
  | 'reports'
  | 'workflows'
  | 'analytics'
  | 'environment'
  | 'settings'

export type RunStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'interrupted'
  | 'timed_out'

export type IssueSeverity = 'Critical' | 'High' | 'Medium' | 'Low' | 'Informational'

export type IssueStatus = 'Confirmed' | 'Suspected' | 'Needs Investigation' | 'Resolved'

export type IssueClassification =
  | 'Application Defect'
  | 'Test Assertion Failure'
  | 'Automation Error'
  | 'Infrastructure / Environment Error'
  | 'Warning'
  | 'AI-Suspected Issue'

export interface StepItem {
  step_id: string
  timestamp?: string | null
  action: string
  target?: string | null
  page_url?: string | null
  status: string
  verification_status: string
  verification_evidence?: string | null
  duration_ms?: number | null
  error_type?: string | null
  error_message?: string | null
  engine?: string | null
  screenshot_references: string[]
}

export interface ExecutionEventItem {
  event_id: string
  run_id: string
  timestamp: string
  event_type: string
  step_id?: string | null
  message?: string | null
  payload?: Record<string, unknown>
}

export interface ScreenshotItem {
  screenshot_id: string
  run_id: string
  step_id?: string | null
  event_id?: string | null
  label: string
  category?: string | null
  file_name: string
  image_url: string
  download_url: string
  full_page: boolean
  byte_size: number
  captured_at: string
  page_url?: string | null
  related_error?: string | null
  related_step_action?: string | null
}

export interface DetectedIssue {
  issue_id: string
  title: string
  description: string
  severity: IssueSeverity
  classification: IssueClassification
  detection_source: string
  status: IssueStatus
  run_id: string
  step_id?: string | null
  timestamp?: string | null
  evidence_screenshot_url?: string | null
  evidence_screenshot_id?: string | null
  recommendation?: string | null
  is_ai_suggestion: boolean
}

export interface VisualDiffItem {
  baseline_path?: string
  current_path?: string
  diff_path?: string | null
  baseline_url?: string | null
  current_url?: string | null
  diff_url?: string | null
  passed: boolean
  diff_percentage: number
  threshold_percentage: number
  changed_pixels?: number
  total_pixels?: number
  size_mismatch?: boolean
  notes?: string
}

export interface RunSummaryItem {
  run_id: string
  status: string
  execution_mode: string
  target_url?: string | null
  target_app?: string | null
  task_goal?: string | null
  started_at?: string | null
  ended_at?: string | null
  duration_ms?: number | null
  total_steps: number
  passed_steps: number
  failed_steps: number
  verified_steps: number
  uncertain_steps: number
  primary_engine: string
  error_summary?: string | null
}

export interface OverviewResponse {
  total_executions: number
  successful_executions: number
  failed_executions: number
  success_rate_pct: number
  recent_executions: RunSummaryItem[]
  trends: Array<{ date: string; passed: number; failed: number; total: number }>
  recent_errors: Array<{
    run_id: string
    timestamp?: string | null
    error_type?: string | null
    message: string
  }>
  recent_issues: DetectedIssue[]
}

export interface RunDetailResponse {
  run: RunSummaryItem
  steps: StepItem[]
  events: ExecutionEventItem[]
  screenshots: ScreenshotItem[]
  issues: DetectedIssue[]
  warnings: ExecutionEventItem[]
  visual_diffs: VisualDiffItem[]
  recommendations: Array<{
    title: string
    suggestion: string
    is_ai_suggestion: boolean
  }>
  has_html_report: boolean
  has_json_report: boolean
}

export interface WorkflowItem {
  workflow_id: string
  name: string
  description: string
  version: number
  target_mode: string
  step_count: number
  parameters: Record<string, { name: string; description?: string; required?: boolean; default?: unknown }>
  steps?: Array<{
    step_index: number
    engine: string
    action: string
    url?: string | null
    expected_outcome?: string
    is_consequential?: boolean
  }>
}

export interface AnalyticsResponse {
  total_runs: number
  completed_runs: number
  failed_runs: number
  interrupted_runs: number
  uncertain_runs: number
  success_rate_pct: number
  failure_rate_pct: number
  avg_duration_ms: number
  total_steps: number
  verification_coverage_pct: number
  failure_categories: Record<string, number>
  engine_usage: Record<string, number>
  trends: Array<{ date: string; passed: number; failed: number; total: number }>
  severity_distribution: Record<string, number>
  replay_analytics: {
    total_replays: number
    completed_replays: number
    replay_success_rate_pct: number
  }
}

export interface EnvironmentResponse {
  platform: string
  python_version: string
  browsers: Array<{ channel: string; executable_path?: string | null; available: boolean }>
  desktop_supported: boolean
  desktop_backend: string
  ocr_enabled: boolean
  active_executions: Array<{ run_id: string; mode: string; status: string; started_at: string }>
}

export interface PendingApprovalItem {
  approval_id: string
  run_id: string
  action: string
  target: string
  reasoning: string
  reason: string
  requested_at: string
}

export interface SettingsResponse {
  browser_channel: string
  headless: boolean
  default_timeout_seconds: number
  screenshot_auto_capture: boolean
  generate_html: boolean
  generate_json: boolean
  generate_csv: boolean
  openrouter_model: string
  openrouter_base_url: string
  openrouter_api_key_configured: boolean
  openrouter_api_key_masked?: string | null
}
