# QA Bot Phase 8: Python SDK and MCP Server Guide

## 1. Architecture Overview

Phase 8 exposes QA Bot's shared core services (Browser CDP, Windows UIA Desktop, Hybrid Router, Autonomous Scan, Workflow Replay, SQLite Run History, and Sanitized Reporting) through two thin interfaces:

1. **Python SDK (`qa_bot.sdk`)**: `QABotClient` with typed Pydantic request/response models (`ScanRequest`, `TaskRequest`, `WorkflowReplayRequest`, `RunExecutionResponse`, `RunInspectionResponse`, `ReportResponse`) and optional `SDKProgressEvent` callbacks. Independent of MCP.
2. **Python MCP Server (`qa_bot.mcp.server`)**: Built with the official Python MCP SDK (`mcp.server.mcpserver.MCPServer`, `mcp>=2.0.0`). Exposes 5 narrowly scoped tools that delegate directly to `QABotClient` and forward progress via MCP `Context.report_progress`.

An independent FastAPI/REST server is **not** included because `QABotClient` (Python) and `qa-bot-mcp` (MCP clients/IDEs) cover programmatic and agentic integrations without duplicating services.

## 2. Python SDK Usage Examples

```python
from qa_bot.sdk import QABotClient, ScanRequest, TaskRequest, WorkflowReplayRequest

client = QABotClient()

# 1. Autonomous Scan with progress callback
scan_res = client.scan(
    ScanRequest(url="https://example.com", max_pages=5, max_depth=1, use_ai=False),
    progress_callback=lambda evt: print(f"[{evt.stage}] {evt.message}"),
)
print(scan_res.run_id, scan_res.status, scan_res.verifications)

# 2. Browser Task
task_res = client.execute_task(
    TaskRequest(
        mode="browser",
        url="https://example.com",
        goal="Verify the main heading is visible",
        max_steps=6,
    )
)

# 3. Inspect Run & Retrieve Report
inspection = client.inspect_run(scan_res.run_id)
report = client.get_report(scan_res.run_id, report_format="json")

# 4. Replay Saved Workflow
replay_res = client.replay_workflow(
    WorkflowReplayRequest(workflow_id="example_check", params={"base_url": "https://example.com"})
)
```

## 3. MCP Server Setup and Startup

### Installation
```powershell
pip install -e .
```

### Starting and Stopping the MCP Server
- **Stdio transport (recommended for MCP clients)**:
  ```powershell
  qa-bot-mcp
  # or via CLI:
  qa-bot mcp serve --transport stdio
  ```
- **Stopping**: Close stdin / terminate the process (`Ctrl+C`).

### MCP Client Configuration Example
```json
{
  "mcpServers": {
    "qa-bot": {
      "command": "E:\\Spil Labs\\QA-bot\\.venv\\Scripts\\qa-bot-mcp.exe",
      "args": []
    }
  }
}
```

## 4. Available MCP Tools

1. **`qa_bot_scan`**: Start an approved bounded scan (`url`, `max_pages`, `max_depth`, `timeout_seconds`, `scope`, `allowed_domains`, `allow_local`, `use_ai`, `execute_tests`, `max_tests`, `headless`).
2. **`qa_bot_execute_task`**: Execute a bounded browser or Windows desktop task (`goal`, `mode`, `url`, `window_title`, `window_handle`, `max_steps`, `timeout_seconds`, `allowed_domains`, `allow_local`, `headless`).
3. **`qa_bot_inspect_run`**: Inspect an existing run by `run_id` (status, steps, verifications, failure categories, retries, engine usage, report/evidence references).
4. **`qa_bot_get_report`**: Retrieve a sanitized report (`report_format`: `"json"`, `"html"`, or `"run"`) for a valid `run_id`.
5. **`qa_bot_replay_workflow`**: Validate and replay a saved workflow (`workflow_id`, `params`, `allowed_domains`, `allow_local`, `headless`, `timeout_seconds`).

## 5. Progress Reporting

When an MCP client provides a `progressToken` in `Context`, QA Bot bridges `RunReporter` events (`initialization`, `discovery`, `execution`, `verification`, `recovery`, `completion`) to `ctx.report_progress(progress, total, message)`.

## 6. Security Limitations and Guardrails

- No arbitrary shell/PowerShell/Python execution is exposed.
- No unrestricted filesystem reads: `qa_bot_get_report` validates `run_id` via `AppPaths.resolve_run_dir_safe()` and restricts `report_format` to `json`, `html`, or `run`.
- URLs are validated with `validate_safe_url()` / `validate_crawl_target()` (`file://`, localhost, and unapproved external domains blocked by default).
- Consequential actions in non-interactive MCP calls are **denied by default** (`approve_consequential=False` is enforced by the MCP adapter).
- API keys, passwords, and tokens are redacted before persistence and return.

## 7. Troubleshooting

- **`OpenRouter API key is missing`**: Set `OPENROUTER_API_KEY` in `.env` or environment variables before calling `qa_bot_execute_task` (or pass `use_ai=False` for deterministic `qa_bot_scan`).
- **`Run '...' not found`**: Verify the `run_id` exists in `qa-bot history list` and uses the same `--data-dir` / `QA_BOT_DATA_DIR`.
- **Windows desktop tools fail in locked sessions**: Run the MCP server inside an unlocked interactive Windows user session.
