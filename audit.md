# QA Bot Application Audit

**Project:** `qa-bot` (`v0.1.0`)  
**Description:** A modular, AI-assisted computer automation and UI testing platform for **Browser (CDP)** and **Windows Desktop (UI Automation & Win32)** testing, exposed via CLI, Python SDK, MCP Server, and a React + FastAPI Web Dashboard.

---

## 1. Tech Stack & Tools Used

### Backend (Python `>=3.11`)
Defined in `pyproject.toml`:

| Tool / Library | Purpose |
| :--- | :--- |
| **Click** (`>=8.1.0`) | CLI command framework (`qa-bot` entry point) |
| **Pydantic** (`>=2.0.0`) | Strict schema validation for configs, SDK models, AI actions, and reports |
| **httpx** (`>=0.27.0`) | HTTP client for OpenRouter AI API calls and browser/CDP HTTP discovery |
| **websocket-client** (`>=1.6.0`) | Synchronous Chrome DevTools Protocol (CDP) WebSocket communication |
| **pywinauto** (`>=0.6.8`, `win32`) | Windows desktop UI Automation (`uia`) and Win32 Classic (`win32`) control inspection & interaction |
| **Pillow** (`>=10.0.0`) | Screenshot capture, image handling, and visual evidence |
| **pytesseract** (`>=0.3.10`) | OCR text extraction fallback (`OCRProvider`) when semantic UIA controls are absent |
| **mcp** (`>=1.2.0`) | Model Context Protocol stdio server (`qa-bot-mcp`) |
| **FastAPI** (`>=0.110.0`, `[web]`) | REST API and WebSocket backend for the web dashboard |
| **uvicorn[standard]** (`>=0.27.0`, `[web]`) | ASGI server hosting the FastAPI app and static frontend |
| **python-dotenv** (`>=1.0.0`) | `.env` environment variable loading |
| **pytest** (`>=7.0.0`, `[dev]`) | Unit and integration test runner (`browser_integration`, `windows_integration` markers) |
| **Hatchling** | Python package build backend |

### Frontend (`frontend/package.json`)
| Tool / Library | Purpose |
| :--- | :--- |
| **React** (`^18.3.1`) & **React DOM** | Single-page web dashboard UI |
| **TypeScript** (`~5.6.2`) | Static type checking (`tsc -b`) |
| **Vite** (`^6.0.5`) | Frontend dev server and production bundler |
| **Tailwind CSS** (`^4.0.0` via `@tailwindcss/vite`) | Utility-first styling |
| **Lucide React** (`^0.468.0`) | UI icons |
| **Recharts** (`^2.15.0`) | Execution pass/fail trend charts and analytics visualizations |
| **Vitest** (`^2.1.8`), **Testing Library**, **jsdom** | Frontend unit & component testing |

### OS & External Integrations
- **OpenRouter AI API** (`src/qa_bot/ai/provider.py`): LLM-driven planning and reasoning for browser and desktop task agents.
- **Chrome / Edge via CDP** (`src/qa_bot/browser/`): Local browser discovery, launch, and DevTools automation.
- **Windows PowerShell `Get-StartApps` & `explorer.exe shell:AppsFolder`** (`src/qa_bot/sdk/client.py`): Dynamic discovery and launch of installed Start Menu and UWP/Store apps without hardcoded paths.
- **Win32 `SendInput` (`KEYEVENTF_UNICODE`)** (`src/qa_bot/desktop/engine.py`): Unicode text input for Windows desktop controls.

---

## 2. Core Features & Modules

### A. Browser Automation (`src/qa_bot/browser/`)
- **Browser Discovery & Launcher** (`discovery.py`, `launcher.py`): Detects installed Chrome/Edge channels and launches/attaches to CDP debugging ports.
- **CDP Client & Engine** (`cdp_client.py`, `engine.py`): Executes navigation, DOM inspection, element clicking, typing, key presses, scrolling, screenshots, console/network capture, and state verification.
- **AI Browser Task Agent** (`src/qa_bot/ai/agent.py`): Bounded `Observe -> Plan -> Act -> Verify` loop for natural-language browser testing goals (`task_guided` mode).

### B. Autonomous Web Scan (`src/qa_bot/scan/`)
- **Site Discovery & Crawler** (`discovery.py`, `runner.py`, `url_utils.py`): Crawls target websites within configurable `max_pages` and `max_depth` limits (with optional `allow_local` flag).
- **Test Case & Issue Generation** (`test_generator.py`, `models.py`): Automatically detects broken links, console/network errors, and UI/page issues, generating structured scan summaries.

### C. Windows Desktop Automation (`src/qa_bot/desktop/`)
- **Dual Backend Support** (`engine.py`): Supports both **Windows UI Automation (`uia`)** and **Win32 Classic (`win32`)** via `pywinauto`.
- **Dynamic App Resolution & Launch** (`src/qa_bot/sdk/client.py`):
  1. Attaches to matching already-open windows (`select_window`).
  2. Checks `PATH` executables (`shutil.which`) for direct non-shell launch.
  3. Falls back to `Get-StartApps` + `explorer.exe shell:AppsFolder\<AppID>` for UWP/Start Menu applications.
- **Desktop Task Agent** (`agent.py`): Bounded `Observe -> Plan -> Act -> Verify` loop (`inspect_window` at `max_depth=7`, `_resolve_single_control` up to `max_depth=10`) supporting `click`, `double_click`, `type`, `key`, `scroll`, `focus_window`, `screenshot`, `wait`, and `finish`.
- **OCR & Guarded Coordinate Fallback** (`ocr.py`, `coordinates.py`, `platform.py`): Uses `pytesseract` and screen/window-bounded coordinate checks (`GuardedCoordinateExecutor`) when semantic UIA controls are unavailable.

### D. Hybrid Engine Router (`src/qa_bot/router/hybrid_router.py`)
- Selects the safest, highest-evidence execution path per action across **CDP Browser**, **Windows UIA**, **OCR Vision**, and **Guarded Coordinates**, logging routing decisions as structured run events.

### E. Reporting, History & Analytics (`src/qa_bot/reporting/`, `src/qa_bot/history/`, `src/qa_bot/web/issues.py`)
- **Run Reporter** (`service.py`, `generators.py`, `visual.py`): Persists `run.json`, `events.jsonl`, screenshots, and generates **HTML**, **JSON**, and **CSV** reports.
- **Sensitive Data Sanitization** (`sanitizer.py`): Redacts secrets, tokens, and raw typed input from persisted step records and logs.
- **History & Trends** (`db.py`, `analytics.py`): Indexes historical runs, computes pass/fail trends, compares runs (`/api/runs/compare`), and classifies detected issues (`issues.py`).

### F. Reusable Workflows Engine (`src/qa_bot/workflows/`)
- **Recorder, Store & Replayer** (`recorder.py`, `store.py`, `replayer.py`): Records, validates, stores, and replays parameterized automation workflows via CLI (`qa-bot workflow`), SDK (`replay_workflow`), MCP (`qa_bot_replay_workflow`), and backend API (`/api/workflows`).

---

## 3. Application Interfaces

### 1. CLI (`qa-bot` -> `src/qa_bot/cli/main.py`)
Root flags: `--config`, `--log-level`, `--data-dir`.  
Command groups:
- `browser` — Browser discovery and CDP automation commands
- `desktop` — Windows desktop inspection and task execution
- `run` — Unified task execution
- `scan` — Autonomous website scanning
- `test` — Test execution commands
- `workflow` — Record, validate, and replay workflows
- `history` — View and compare past runs
- `reports` — Inspect and export run reports
- `config` — View/manage configuration
- `web` — Start the FastAPI + React dashboard (`qa-bot web serve`)
- `mcp` — Start the MCP server

### 2. Python SDK (`QABotClient` -> `src/qa_bot/sdk/client.py`)
- `scan(...)` — Run autonomous website scan
- `execute_task(...)` — Run browser (`task_guided`) or Windows desktop automation
- `replay_workflow(...)` — Replay a saved workflow
- `inspect_run(run_id)` — Fetch run record and artifacts
- `get_report(run_id, report_format)` — Retrieve generated JSON/HTML/CSV reports

### 3. MCP Server (`qa-bot-mcp` -> `src/qa_bot/mcp/server.py`)
Exposed MCP tools:
- `qa_bot_scan`
- `qa_bot_execute_task`
- `qa_bot_inspect_run`
- `qa_bot_get_report`
- `qa_bot_replay_workflow`

### 4. Web API & WebSocket (`src/qa_bot/web/routes.py`, `manager.py`, `auth.py`)
- **Overview & Analytics:** `GET /api/overview`, `GET /api/analytics`, `GET /api/environment`
- **Execution Lifecycle:** `POST /api/runs/start`, `POST /api/runs/{run_id}/cancel`, `GET/POST /api/runs/{run_id}/approval`, `WS /ws/runs/{run_id}`
- **Runs, Issues & Evidence:** `GET /api/runs`, `GET /api/runs/compare`, `GET /api/runs/{run_id}`, `GET /api/runs/{run_id}/issues`, `GET /api/runs/{run_id}/report/{fmt}`, `GET /api/screenshots`, `GET /api/screenshots/{run_id}/{filename}`
- **Workflows:** `GET /api/workflows`, `GET /api/workflows/{workflow_id}`, `POST /api/workflows/{workflow_id}/validate`, `POST /api/workflows/{workflow_id}/replay`
- **Settings:** `GET /api/settings`, `PUT /api/settings`
- **Optional Auth:** Bearer token protection via `QA_BOT_API_TOKEN` (`require_api_auth`).

### 5. Web Dashboard (`frontend/src/`)
Active navigation pages in `Layout.tsx` and `App.tsx`:
- **Overview** (`OverviewPage.tsx`) — Execution metrics, pass/fail trends, recent issues/executions, and quick refresh
- **New Test** (`NewTestPage.tsx`) — Unified configuration form for **Browser Testing** (Task-Guided & Autonomous Scan) and **Windows Desktop Testing** (`uia` / `win32`), with conditional validation and collapsible advanced settings
- **Live Execution** (`LiveExecutionPage.tsx`) — Real-time WebSocket event stream, step status, and interactive consequential-action approval modal
- **Test History** (`HistoryPage.tsx`) — Historical run table and run comparison
- **Screenshots & Evidence** (`ScreenshotsPage.tsx`) — Captured screenshot gallery per run
- **Reports & Bug Analysis** (`ReportsPage.tsx`) — Detailed step results, issue classification, and report viewer/downloads
- **Analytics** (`AnalyticsPage.tsx`) — Aggregated execution analytics charts
- **Settings** (`SettingsPage.tsx`) — Browser channel, timeout, report format, and OpenRouter model configuration

---

## 4. Security & Safety Controls

- **Prompt-Injection Guardrails** (`src/qa_bot/ai/guardrails.py`): Wraps observed DOM and desktop content in `<untrusted_...>` tags, scans for injection patterns, and restricts agents to strict allowlisted UI actions (no arbitrary shell/code execution).
- **Consequential-Action Approval** (`SafetyConfig`, `ExecutionManager`, `LiveExecutionPage`): Actions matching destructive/state-changing patterns (`delete`, `submit`, `send`, `pay`, `save as`, `overwrite`, etc.) require explicit user approval before execution.
- **Coordinate Safety** (`GuardedCoordinateExecutor`): Rejects stale screenshots, off-screen/out-of-window coordinates, and unverified foreground windows.
- **App Allowlisting & Local Scan Guard** (`safety.allowed_apps`, `allow_local`): Optional application allowlist for desktop launches and opt-in flag for scanning local/private URLs.
- **Log & Report Redaction** (`sanitizer.py`): Prevents API keys, bearer tokens, and raw typed input from being persisted in reports or logs.
