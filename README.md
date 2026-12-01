# QA Bot

QA Bot is a modular, AI-assisted computer automation and UI testing platform that operates native desktop applications and browser-based applications through a unified automation interface. Its primary user experience is a CLI operated through PowerShell or another terminal.

> **Status: Phase 5 (Autonomous Website Scanning) Complete**  
> Phase 5 adds bounded, same-origin-by-default website discovery, candidate flow & form detection, AI-optional test generation, safe verified test execution, and scan-enriched HTML/JSON reports via `qa-bot scan`.

---

## Hard Architectural Principles

- **No Playwright or Selenium**: Direct Chrome DevTools Protocol (CDP) over WebSocket for all browser automation.
- **Visible / Headed Execution by Default**: Browser tests and automation run headed by default so users can inspect interactions live.
- **CLI-First**: Directly operated via PowerShell or Windows terminal without requiring a web frontend or dashboard.
- **Independent of FastAPI**: The CLI operates standalone. FastAPI is reserved only for a future optional REST API phase.
- **Zero Heavy Runtime Coupling**: Does not require OpenRouter API keys, MCP servers, or a running browser for application startup or CLI inspection.
- **Safe by Design**: Configuration protects secrets, human-in-the-loop approvals gate consequential actions, and verification evidence is required before reporting success.

---

## Prerequisites

- **Operating System**: Windows 10 or Windows 11 (64-bit)
- **Python**: Version 3.11 or higher (Python 3.13 supported)
- **PowerShell**: Windows PowerShell 5.1 or PowerShell 7+

---

## Installation

### 1. Create and Activate a Virtual Environment

Open PowerShell in the project directory:

```powershell
# Create a virtual environment
python -m venv .venv

# Activate the virtual environment
.\.venv\Scripts\Activate.ps1
```

*(If script execution is disabled in PowerShell, enable it for the current process: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned`)*

### 2. Install QA Bot

Install in editable mode with development dependencies:

```powershell
# Standard installation
pip install -e .

# Or with testing dependencies
pip install -e ".[dev]"
```

After installation, the `qa-bot` command is available directly in your PowerShell terminal.

---

## Configuration

QA Bot uses a layered configuration system with strict precedence:

```
CLI Options > Environment Variables > Local Configuration File > Application Defaults
```

### Configuration Locations

QA Bot searches for a configuration file in the following order:
1. File explicitly passed via `--config <path>` CLI option or `QA_BOT_CONFIG` environment variable.
2. Local working directory: `qa_bot.toml`, `qa-bot.toml`, `.qa-bot.toml`, or `qa_bot.json`.
3. User AppData configuration: `%APPDATA%\qa-bot\config.toml` (or `~/.qa-bot/config.toml`).

### Generating a Starter Configuration

Run the following command to generate an annotated `qa_bot.toml`:

```powershell
qa-bot config init
```

### Environment Variables

All settings can be configured or overridden using `QA_BOT_*` environment variables:

| Environment Variable | Description | Default |
|---|---|---|
| `QA_BOT_LOG_LEVEL` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`) | `INFO` |
| `QA_BOT_DATA_DIR` | Custom base directory for runs, reports, and logs | `%LOCALAPPDATA%\qa-bot` |
| `QA_BOT_CONFIG` | Path to active configuration file | Auto-detected |
| `QA_BOT_BROWSER_HEADLESS` | Run browser in headless mode (`true`/`false`) | `false` (headed) |
| `QA_BOT_BROWSER_CHANNEL` | Browser channel (`chrome`, `edge`, or `auto`) | `chrome` |
| `QA_BOT_BROWSER_EXECUTABLE_PATH` | Explicit path to Chrome or Edge executable | Auto-detected |
| `QA_BOT_BROWSER_CDP_PORT` | Remote debugging port (`0` = dynamically allocate free port) | `0` |
| `QA_BOT_BROWSER_STARTUP_TIMEOUT` | Browser startup and CDP readiness timeout in seconds | `15` |
| `QA_BOT_OPENROUTER_API_KEY` | OpenRouter API key for LLM orchestrator | (None) |
| `QA_BOT_OPENROUTER_MODEL` | Default model identifier | `anthropic/claude-3.5-sonnet` |
| `QA_BOT_REQUIRE_APPROVAL` | Require approval for consequential actions (`true`/`false`) | `true` |
| `QA_BOT_MAX_STEPS` | Maximum steps per execution run | `50` |
| `QA_BOT_TIMEOUT_SECONDS` | Maximum run timeout in seconds | `600` |

---

## Application Paths

QA Bot manages application data cleanly in standard Windows directories:

| Component | Default Path |
|---|---|
| **Base Data Directory** | `%LOCALAPPDATA%\qa-bot` |
| **Config Directory** | `%APPDATA%\qa-bot` |
| **Execution Runs** | `%LOCALAPPDATA%\qa-bot\runs` |
| **Reports** | `%LOCALAPPDATA%\qa-bot\reports` |
| **Screenshots** | `%LOCALAPPDATA%\qa-bot\screenshots` |
| **Application Logs** | `%LOCALAPPDATA%\qa-bot\logs\qa-bot.log` |
| **Data / Storage** | `%LOCALAPPDATA%\qa-bot\data` |

To inspect your resolved paths, run:

```powershell
qa-bot config paths
```

---

## CLI Usage and Command Reference

### Global Options

```powershell
# Display help and available command groups
qa-bot --help

# Display version
qa-bot --version

# Run with custom configuration file
qa-bot --config .\custom_config.toml [COMMAND]

# Override log level
qa-bot --log-level DEBUG [COMMAND]

# Override data directory
qa-bot --data-dir D:\QA_Data [COMMAND]
```

### 1. `qa-bot config`
Inspect and manage configuration and paths.

```powershell
# Show active configuration and source of each setting
qa-bot config show

# Show centralized application paths and directory existence
qa-bot config paths

# Create starter configuration file in current directory
qa-bot config init

# Overwrite existing configuration file
qa-bot config init --force
```

### 2. `qa-bot scan`
Autonomous Scan: bounded website discovery, candidate flow detection, AI-optional test generation, and safe verified test execution.

```powershell
# View scan options
qa-bot scan --help

# Basic same-origin scan (headed Chrome, default limits: max-pages=10, max-depth=2, timeout=180s)
qa-bot scan --url https://example.com

# Bounded scan with custom limits and scope
qa-bot scan --url https://example.com --max-pages 20 --max-depth 3 --timeout 180 --scope same-origin

# Discovery-only or deterministic (no AI) scan
qa-bot scan --url https://example.com --no-ai --discover-only
```

### 3. `qa-bot test`
Task-Guided Testing: AI-assisted Observe → Plan → Act → Verify browser testing using OpenRouter and direct CDP.

```powershell
# Configure OpenRouter in project-root .env (copy from .env.example)
Copy-Item .env.example .env

# Run AI-assisted task-guided testing
qa-bot test guided --url https://example.com --goal "Check whether the contact link works"

# Override model and step limit
qa-bot test guided --url https://example.com --goal "Verify pricing page loads" --model anthropic/claude-3.5-sonnet --max-steps 10
```

### 4. `qa-bot run`
Workflow Replay: execute recorded workflows or automation templates (Phase 5).

```powershell
# View run options
qa-bot run --help

# Replay recorded workflow
qa-bot run --workflow .\workflows\checkout.json
```

### 5. `qa-bot browser`
Direct CDP browser automation and DOM inspection for **Google Chrome** and **Microsoft Edge** (visible/headed by default).

```powershell
# Open a URL (keeps browser open by default for subsequent commands)
qa-bot browser open --url https://example.com

# Open with Microsoft Edge or an explicit executable
qa-bot browser open --url https://example.com --browser edge

# Inspect the current page DOM and interactive elements
qa-bot browser inspect

# Click an element by visible text, CSS selector, or role
qa-bot browser click --text "More information"
qa-bot browser click --selector "#submit-btn"

# Type into an editable field (verifies read-back value)
qa-bot browser type --selector "#email" --text "test@example.com"

# Send keyboard input
qa-bot browser key Enter
qa-bot browser key Ctrl+A

# Hover and scroll
qa-bot browser hover --selector "#menu"
qa-bot browser scroll --direction down --amount 500
qa-bot browser scroll --direction into_view --selector "#footer"

# Capture viewport or full-page screenshot (saved under %LOCALAPPDATA%\qa-bot\runs\<run_id>\screenshots\)
qa-bot browser screenshot
qa-bot browser screenshot --full-page --label homepage

# Gracefully close the QA Bot-managed browser session
qa-bot browser close
```

### 6. `qa-bot reports`
Inspect and access execution reports and evidence.

```powershell
# View reports options
qa-bot reports --help

# List recent execution runs
qa-bot reports list

# Show details for a specific run ID
qa-bot reports show run_20261130_112042_a1b2c3d4

# Show local artifact and report paths for a run
qa-bot reports path run_20261130_112042_a1b2c3d4

# Open HTML report in default Windows browser
qa-bot reports open run_20261130_112042_a1b2c3d4
```

---

## Evidence, Artifacts, Retention & Sanitization

### Run Directory Structure
By default, all run evidence is stored locally under `%LOCALAPPDATA%\qa-bot\runs\<run_id>\`:

```
%LOCALAPPDATA%\qa-bot\runs\<run_id>\
├── run.json                  # Atomically updated run record (schema_version, steps, metrics)
├── events.jsonl              # Append-only structured event stream (flushed per event)
├── screenshots\              # Automatic & manual PNG captures
│   ├── step_001_navigation_*.png
│   ├── step_002_click_before_*.png
│   ├── step_002_click_after_*.png
│   └── ..._final_state_*.png
└── reports\
    ├── report.html           # Self-contained HTML report (relative ../screenshots/ links)
    └── report.json           # Versioned machine-readable JSON report
```

### Retention Behavior
- Historical run directories, screenshots, event logs, and reports are **retained indefinitely** on local disk until manually deleted. QA Bot never silently deletes past execution evidence.

### Interrupted & Failed Runs
- Events are flushed incrementally to `events.jsonl` and `run.json` is atomically updated after each step/screenshot.
- If a run fails, times out, or is interrupted with `Ctrl+C`, `RunReporter` finalizes the run with `FAILED` or `INTERRUPTED` status and generates the best possible partial HTML/JSON report from the preserved evidence.

### Sensitive Information Protection
- Field-name-based and pattern-based sanitization (`qa_bot.reporting.sanitizer`) redacts passwords, API keys (`sk-or-v1-...`, `sk-...`), tokens (`Bearer ...`, `ghp_...`), authorization headers, and credential query parameters before writing to logs, `events.jsonl`, `run.json`, `report.json`, or `report.html`.
- Raw typed text from `type_text` is never persisted in step records (only a redacted character-count summary is recorded).
- All dynamic values rendered in `report.html` are HTML-escaped.

---

## Browser Engine Architecture (Direct CDP)

QA Bot implements its own browser automation layer without Playwright or Selenium:

1. **Discovery (`qa_bot.browser.discovery`)**: Locates installed Google Chrome and Microsoft Edge binaries via Windows Registry (`App Paths`), `PATH`, and standard Windows installation folders, or uses a configured `--executable-path`.
2. **Lifecycle & Isolation (`qa_bot.browser.launcher`)**: Launches the browser in visible/headed mode using a dedicated QA Bot user-data profile (`%LOCALAPPDATA%\qa-bot\data\browser_profile_<channel>`), dynamically allocates a free local CDP port on `127.0.0.1`, polls `/json/version`, persists active session metadata for multi-command CLI workflows, and cleans up only its own PID on `close` or `Ctrl+C` without touching unrelated browser windows.
3. **Direct WebSocket CDP Client (`qa_bot.browser.cdp_client`)**: Connects strictly to local `ws://127.0.0.1` / `ws://localhost` debugging endpoints using `websocket-client`, matches command IDs across threads, buffers and dispatches asynchronous CDP events (`Page.loadEventFired`), and enforces timeouts and cancellation.
4. **Browser Engine & Action Verification (`qa_bot.browser.engine`)**: Wraps `Page`, `DOM`, `Runtime`, `Input`, and `Browser` CDP commands behind a reusable `BrowserEngine` API. Every action returns a structured `ActionResult` distinguishing dispatched, executed, and verified/uncertain/failed states based on observable DOM, URL, value read-back, or screenshot evidence.

---

## Running Automated Tests

```powershell
# Run unit tests only (no installed browser required)
pytest -m "not browser_integration" -v

# Run real Chrome/Edge CDP integration tests (launches a visible local browser)
pytest -m browser_integration -v

# Run the full test suite
pytest -v
```

---

## Current Limitations & Deferred Scope

The following capabilities belong to later phases and are intentionally **not** implemented in Phase 3:
- **AI Agent Orchestrator & OpenRouter Planning**
- **Autonomous Website Scanning & Task-Guided AI Planning**
- **Windows Native Desktop UI Automation, OCR, and Computer Vision**
- **Workflow Recording & Replay**
- **Visual Regression Analytics**
- **Python SDK, REST API (FastAPI), and MCP Server**

---

## Project Structure

```
QA-bot/
├── src/
│   └── qa_bot/
│       ├── __init__.py           # Package version and metadata
│       ├── __main__.py           # python -m qa_bot entry point
│       ├── browser/              # Direct CDP-over-WebSocket browser engine
│       │   ├── __init__.py
│       │   ├── cdp_client.py     # Low-level WebSocket CDP transport & events
│       │   ├── discovery.py      # Chrome/Edge installation detection
│       │   ├── engine.py         # Reusable BrowserEngine & action verification
│       │   ├── exceptions.py     # Typed browser & CDP exceptions
│       │   ├── launcher.py       # Process lifecycle, port allocation, session store
│       │   └── models.py         # BrowserTarget, ElementInfo, ActionResult, etc.
│       ├── cli/                  # CLI commands and Click groups
│       │   ├── __init__.py
│       │   ├── browser.py        # qa-bot browser (open, inspect, click, type, etc.)
│       │   ├── config.py         # qa-bot config (show, paths, init)
│       │   ├── main.py           # Root CLI router and context builder
│       │   ├── reports.py        # qa-bot reports (list, show, open)
│       │   ├── run.py            # qa-bot run (workflow replay skeleton)
│       │   ├── scan.py           # qa-bot scan (autonomous scan skeleton)
│       │   └── test.py           # qa-bot test (task-guided testing skeleton)
│       ├── core/                 # Typed domain models and status values
│       │   ├── __init__.py
│       │   ├── models.py         # RunMetadata, StepResult, RunResult, ExecutionEvent
│       │   ├── run_id.py         # Filesystem-safe, time-sortable run ID generator
│       │   └── status.py         # RunStatus, StepStatus, VerificationStatus, etc.
│       ├── config/               # Layered configuration loading and validation
│       │   ├── __init__.py
│       │   ├── loader.py         # Precedence resolution (CLI > Env > File > Default)
│       │   └── settings.py       # Pydantic configuration schemas
│       ├── paths/                # Centralized Windows path management
│       │   ├── __init__.py
│       │   └── manager.py        # AppPaths (runs, reports, screenshots, logs)
│       ├── logging/              # Structured logging infrastructure
│       │   ├── __init__.py
│       │   └── setup.py          # Console and file logger configuration
│       └── utils/                # General formatting and URL validation
│           ├── __init__.py
│           └── formatting.py     # Table rendering and URL validation
├── tests/                        # Automated unit and integration tests
│   ├── test_browser_integration.py # Real Chrome/Edge CDP integration tests
│   ├── test_browser_unit.py      # Browser discovery, launch, and verification unit tests
│   ├── test_cdp_client.py        # WebSocket CDP client unit tests
│   ├── test_cli.py               # CLI command availability, options, errors
│   ├── test_config.py            # Configuration loading and precedence
│   ├── test_logging.py           # Structured logging and file output
│   ├── test_models.py            # Model serialization and run ID generation
│   └── test_paths.py             # Application paths and directory creation
├── pyproject.toml                # Packaging specification and console entry point
├── qa_bot.example.toml           # Annotated template configuration file
├── QA_Bot_Proposal.md            # Comprehensive project architecture specification
└── README.md                     # Project documentation
```
