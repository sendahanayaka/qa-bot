# QA Bot Local Storage, History Database, and Workflow Format (Phase 7)

## Local Data Layout

By default on Windows, QA Bot stores local artifacts under `%LOCALAPPDATA%\qa-bot\` (or `--data-dir <PATH>`):

- `history/` — Persistent SQLite execution history (`qa_bot_history.sqlite3`).
- `workflows/` — Saved JSON workflow definitions and versioned templates (`<workflow_id>.json`).
- `runs/` — Per-run directories (`runs/<run_id>/`) containing `run.json`, `events.jsonl`, `reports/report.json`, `reports/report.html`, and `screenshots/*.png`.
- `backups/` — Optional SQLite database backups (`qa_bot_history_<timestamp>.sqlite3`).
- `logs/` — Rotating application log files (`qa-bot.log`).

## SQLite Database Schema & Migrations

`HistoryStore` (`src/qa_bot/history/db.py`) manages `qa_bot_history.sqlite3` with explicit sequential migrations tracked in `schema_migrations`:
- **v1**: Creates `runs`, `steps`, `evidence`, `approvals`, `events` with foreign keys (`ON DELETE CASCADE`) and indexes on `run_id` and `started_at`.
- **v2**: Adds `execution_mode`, `workflow_id`, and `retries_count` on `runs` and `retries` on `steps` via `ALTER TABLE`, preserving all existing historical rows.

Screenshots are **never** stored as SQLite BLOBs; `evidence.file_path` stores the run-relative local file path referencing `runs/<run_id>/screenshots/...`.

## Workflow File Format (`schema_version = "1.0"`)

Workflows are stored as UTF-8 JSON files in `workflows/<workflow_id>.json`:

```json
{
  "schema_version": "1.0",
  "workflow_id": "example_nav_check",
  "name": "Example Navigation Check",
  "description": "Verify heading and navigation on target site",
  "version": 1,
  "target_mode": "browser",
  "created_at": "2026-12-01T00:00:00Z",
  "updated_at": "2026-12-01T00:00:00Z",
  "parameters": {
    "base_url": {
      "type": "string",
      "required": true,
      "description": "Starting HTTP/HTTPS URL"
    }
  },
  "steps": [
    {
      "step_index": 1,
      "engine": "cdp_browser",
      "action": "navigate",
      "url": "{{base_url}}",
      "expected_outcome": "Page loads cleanly"
    }
  ]
}
```

## Backup, Retention, and Sensitive Data Handling

- **Backups**: Use `qa-bot history backup` (uses `sqlite3.Connection.backup()` for consistent online snapshots into `backups/`). Restore by copying a backup file over `history/qa_bot_history.sqlite3` while no run is active.
- **Retention**: Old run directories under `runs/` and old backups under `backups/` can be pruned independently; SQLite stores compact metadata and relative paths.
- **Sensitive Data**: API keys, passwords, tokens, and secrets are redacted before persistence via `qa_bot.reporting.sanitizer` (`sanitize_text`, `sanitize_dict`, `is_sensitive_key`, `redact_typed_input`). Raw typed secrets are never recorded in workflows, SQLite steps, or analytics.
