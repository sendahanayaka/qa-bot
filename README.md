# QA Bot

QA Bot is a modular, AI-assisted computer automation and UI testing platform for Windows (operated primarily through PowerShell) that automates web browsers via **direct Chrome DevTools Protocol (CDP)** and native Windows desktop applications via **Windows UI Automation**, unified under a **Hybrid Engine Router**, **SQLite Run History**, **Workflow Recording & Replay**, **Python SDK**, and **MCP Server**.

> **Status: Phases 1–9 Complete**
> - **Phases 1–3**: CLI foundation, direct CDP browser engine (headed by default), evidence/screenshot/HTML/JSON reporting.
> - **Phases 4–5**: AI-assisted Task-Guided Testing (`qa-bot test guided`) & Autonomous Website Scanning (`qa-bot scan`).
> - **Phase 6**: Windows Desktop UI Automation (`qa-bot desktop`), optional Tesseract OCR, guarded coordinate fallback, and Hybrid Engine Router.
> - **Phase 7**: Persistent SQLite Run History, Workflow Recording & Safe Semantic Replay, and Historical Analytics (`qa-bot history`, `qa-bot workflow`, `qa-bot run`).
> - **Phase 8**: Typed Python SDK (`qa_bot.sdk.QABotClient`) and Official Python MCP Server (`qa-bot-mcp` / `qa-bot mcp serve`).
> - **Phase 9**: Hardening, bounded semantic recovery, JS dialog handling, cleanup-failure recording, and 14 evaluation scenarios.

---

## Architecture Overview

- **No Playwright or Selenium**: Direct Chrome DevTools Protocol (CDP) over WebSocket (`websocket-client`).
- **Headed by Default**: Browser automation launches visible Chrome/Edge by default (`--headless` optional).
- **CLI-First**: Operated standalone from PowerShell with zero frontend or FastAPI dependency.
- **Hybrid Engine Router**: Prioritizes `CDP_BROWSER` (web DOM) → `WINDOWS_DESKTOP` (semantic UIA) → `VISION_FALLBACK` (optional OCR → guarded coordinates only when semantic targeting is unavailable).
- **Shared Core Services**: CLI, Python SDK, and MCP server all invoke the same underlying engines, agents, guardrails, history database, and reporting pipeline.

---

## Prerequisites & Installation (Windows PowerShell)

- **OS**: Windows 10 or Windows 11 (64-bit)
- **Python**: 3.11+ (3.13 supported)
- **Browser**: Google Chrome or Microsoft Edge installed locally
- **Optional OCR**: Tesseract-OCR binary (`winget install UB-Mannheim.TesseractOCR`) — semantic Windows UIA works without OCR.

```powershell
# 1. Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install QA Bot in editable mode (with dev/test tools)
pip install -e ".[dev]"

# 3. Verify installation
qa-bot --help
```

---

## Configuration & OpenRouter Setup

Precedence: `CLI Options > Environment Variables > Local Config File > Defaults`.

Create a `.env` file in the project root (see `.env.example`) or set PowerShell environment variables:

```powershell
$env:OPENROUTER_API_KEY = "sk-or-v1-..."
$env:QA_BOT_OPENROUTER_MODEL = "openrouter/free"
```

Common `QA_BOT_*` environment variables:
- `QA_BOT_DATA_DIR`: Base data directory (default: `%LOCALAPPDATA%\qa-bot`)
- `QA_BOT_LOG_LEVEL`: `DEBUG | INFO | WARNING | ERROR | CRITICAL`
- `QA_BOT_BROWSER_HEADLESS`: `true` or `false` (default `false`, headed)
- `QA_BOT_BROWSER_CHANNEL`: `chrome`, `edge`, or `auto`
- `QA_BOT_REQUIRE_APPROVAL`: `true` or `false` (default `true`)

---

## Autonomous Scan vs. Task-Guided Testing

| Feature | Autonomous Scan (`qa-bot scan`) | Task-Guided Testing (`qa-bot test guided`) |
|---|---|---|
| **Purpose** | Bounded website discovery + candidate test generation + safe test execution | Goal-driven Observe → Plan → Act → Verify on a specific user prompt |
| **AI Required?** | Optional (`--no-ai` uses deterministic test generation) | Yes (requires `OPENROUTER_API_KEY`) |
| **Scope Control** | `--scope same-origin` (default) or `--scope allowlist --allow-domain ...` | Restricted to initial domain unless `--allow-domain` is passed |
| **Limits** | `--max-pages`, `--max-depth`, `--timeout` | `--max-steps`, `--timeout` |

### PowerShell Examples: Autonomous Scan

```powershell
# Deterministic scan (no AI key needed)
qa-bot scan --url https://example.com --max-pages 5 --max-depth 2 --scope same-origin --no-ai

# AI-assisted scan with explicit cross-domain allowlist
qa-bot scan --url https://example.com --max-pages 5 --allow-domain www.iana.org
```

### PowerShell Examples: Task-Guided Testing

```powershell
# Headed Chrome goal verification
qa-bot test guided --url https://example.com --goal "Check whether the heading is visible and inspect the page"

# Allow explicit cross-domain navigation
qa-bot test guided --url https://example.com --goal "Click Learn more and inspect the destination page" --allow-domain www.iana.org

# Headless run
qa-bot test guided --url https://example.com --goal "Verify page title" --headless
```

---

## Windows Desktop Automation

Run in an **unlocked interactive Windows session**:

```powershell
# List visible windows
qa-bot desktop windows

# Read-only accessibility inspection
qa-bot desktop inspect --window-title "Untitled - Notepad"

# Capture window screenshot
qa-bot desktop screenshot --window-title "Untitled - Notepad" --window-only

# Bounded desktop task
qa-bot desktop test --goal "Type Hello QA Bot into the text editor" --window-title "Untitled - Notepad"
```

---

## Persistent History, Workflows & Analytics

```powershell
# View SQLite run history, inspect, compare, and compute analytics
qa-bot history list
qa-bot history show <RUN_ID>
qa-bot history compare <RUN_ID_1> <RUN_ID_2>
qa-bot history analytics
qa-bot history backup

# Record, inspect, validate, and replay workflows
qa-bot workflow record --from-run <RUN_ID> --name "Example Check" --id example_check
qa-bot workflow list
qa-bot workflow show example_check
qa-bot workflow validate example_check
qa-bot workflow replay example_check
```

---

## Local Data Paths

Default base directory on Windows: `%LOCALAPPDATA%\qa-bot\` (override with `--data-dir`):
- `runs/<run_id>/`: `run.json`, `events.jsonl`, `screenshots/*.png`, `reports/report.json`, `reports/report.html`
- `history/qa_bot_history.sqlite3`: Persistent SQLite database (schema-versioned, no screenshot BLOBs)
- `workflows/*.json`: Saved workflow templates
- `backups/*.sqlite3`: Online SQLite backups
- `logs/qa-bot.log`: Application log file

---

## Safety Controls & Approvals

- **URL & Network Guardrails**: Blocks `file://`, `localhost`/`127.0.0.1`, private/link-local IPs (`10.x`, `192.168.x`, `169.254.x`), and unapproved cross-domain redirects by default.
- **Consequential Action Gates**: Forms, deletes, submissions, and purchases require explicit interactive approval (`y/N`) unless `--yes` is passed; consequential actions are never auto-retried.
- **No Arbitrary Code Execution**: Neither AI agents nor MCP tools can execute arbitrary Python, PowerShell, or shell commands.
- **Secret Redaction**: Passwords, API keys, and tokens are redacted from terminal output, logs, reports, SQLite history, workflows, SDK responses, and MCP outputs.

---

## Python SDK

```python
from qa_bot.sdk import QABotClient, ScanRequest, TaskRequest

client = QABotClient()
scan_res = client.scan(ScanRequest(url="https://example.com", max_pages=3, use_ai=False))
print(scan_res.run_id, scan_res.status, scan_res.verifications)

inspection = client.inspect_run(scan_res.run_id)
report = client.get_report(scan_res.run_id, report_format="json")
```

---

## MCP Server

Start the MCP server (logs go to `stderr`; `stdout` is reserved for MCP JSON-RPC):

```powershell
qa-bot-mcp
# or:
qa-bot mcp serve --transport stdio
```

Exposed tools:
- `qa_bot_scan`
- `qa_bot_execute_task`
- `qa_bot_inspect_run`
- `qa_bot_get_report`
- `qa_bot_replay_workflow`

See [docs/PHASE8_SDK_AND_MCP.md](docs/PHASE8_SDK_AND_MCP.md) for MCP client JSON configuration, [docs/OCR_SETUP.md](docs/OCR_SETUP.md) for Tesseract setup, and [docs/STORAGE_AND_WORKFLOWS.md](docs/STORAGE_AND_WORKFLOWS.md) for SQLite/workflow schemas.

---

## Testing

```powershell
# Unit & evaluation tests (no browser/Windows desktop required)
.\.venv\Scripts\pytest -m "not browser_integration and not windows_integration" -v

# Real headed Chrome CDP integration tests
.\.venv\Scripts\pytest -m browser_integration -v

# Real Windows UI Automation integration tests (unlocked desktop required)
.\.venv\Scripts\pytest -m windows_integration -v
```

---

## Known Limitations & Troubleshooting

- **Locked Windows Desktop**: `mouse.scroll`, `mouse.click`, and `ImageGrab.grab` are blocked by Windows security when the session is locked (`"There is no active desktop required for moving mouse cursor!"` / `"screen grab failed"`). Run desktop/integration commands in an unlocked interactive session.
- **Tesseract Binary**: OCR fallback requires `tesseract.exe` installed separately; semantic Windows UIA works without it.
- **Non-Interactive MCP Approvals**: MCP tool calls set `approve_consequential=False` and refuse unapproved consequential actions.
