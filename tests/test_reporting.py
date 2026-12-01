"""Unit and CLI tests for Phase 3 evidence, sanitization, and HTML/JSON reporting."""

import json
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
import pytest

from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.models import BoundingBox, ElementInfo
from qa_bot.cli.main import cli
from qa_bot.config.settings import BrowserConfig
from qa_bot.core.models import SCHEMA_VERSION, RunRecord, StepRecord
from qa_bot.core.run_id import generate_run_id
from qa_bot.core.status import EventType, RunStatus, StepStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.sanitizer import redact_typed_input, sanitize_dict, sanitize_text
from qa_bot.reporting.service import RunReporter


def test_run_and_step_record_serialization_and_ids(tmp_path):
    run_id = generate_run_id(prefix="browser")
    step = StepRecord(
        run_id=run_id,
        step_id="step_001",
        action="click",
        target="#submit",
        page_url="https://example.com",
        status=StepStatus.COMPLETED,
        verification_status=VerificationStatus.VERIFIED,
        verification_evidence="DOM updated",
        duration_ms=42.5,
        screenshot_references=["screenshots/step_001_click_after.png"],
    )
    record = RunRecord(
        run_id=run_id,
        status=RunStatus.COMPLETED,
        initial_url="https://example.com",
        final_url="https://example.com/done",
        browser={"channel": "chrome", "headless": False, "pid": 1234},
        steps=[step],
    )
    record.recalculate_metrics()

    raw_json = record.model_dump_json()
    parsed = json.loads(raw_json)
    assert parsed["schema_version"] == SCHEMA_VERSION
    assert parsed["run_id"] == run_id
    # ISO 8601 timestamp with timezone info
    assert "+" in parsed["started_at"] or parsed["started_at"].endswith("Z")
    assert parsed["steps"][0]["run_id"] == run_id
    assert parsed["summary_metrics"]["total_steps"] == 1
    assert parsed["summary_metrics"]["verifications"]["verified"] == 1


def test_sensitive_information_redaction():
    # String pattern redaction
    raw_str = "Auth: Bearer mySecretToken123 and key sk-or-v1-abcdef1234567890 and https://x.test?password=hunter2&ok=1"
    cleaned = sanitize_text(raw_str)
    assert "mySecretToken123" not in cleaned
    assert "abcdef1234567890" not in cleaned
    assert "hunter2" not in cleaned
    assert "[REDACTED]" in cleaned

    # Dict field-name redaction
    payload = {
        "username": "alice",
        "password": "SuperSecretPassword!",
        "api_key": "sk-1234567890abcdef123456",
        "nested": {"authorization": "Bearer xyz", "url": "https://example.com"},
    }
    sanitized = sanitize_dict(payload)
    assert sanitized["username"] == "alice"
    assert sanitized["password"] == "[REDACTED]"
    assert sanitized["api_key"] == "[REDACTED]"
    assert sanitized["nested"]["authorization"] == "[REDACTED]"

    # Typed input redaction
    redacted_pw = redact_typed_input("MyPass123!", target="#password")
    assert "MyPass123!" not in redacted_pw
    assert "REDACTED" in redacted_pw

    redacted_plain = redact_typed_input("hello@example.com", target="#email")
    assert "hello@example.com" not in redacted_plain
    assert "17 chars" in redacted_plain


def test_event_ordering_terminal_output_and_reports(tmp_path, capsys):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    reporter = RunReporter(paths=paths, emit_terminal=True)

    reporter.start_run(initial_url="https://example.com")
    reporter.record_browser_launched("chrome", pid=4321, port=9222, headless=False)

    s1 = reporter.next_step_id()
    s2 = reporter.next_step_id()
    assert s1 == "step_001"
    assert s2 == "step_002"

    # Create a real dummy PNG in screenshots dir
    shots_dir = paths.get_run_screenshots_dir(reporter.run_id, create=True)
    shot_file = shots_dir / "step_001_nav_20261130_120000_aaaaaa.png"
    shot_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    reporter.register_screenshot(shot_file, label="navigation", step_id=s1, page_url="https://example.com")

    # Include XSS payload and secret in step/warning to verify escaping & redaction
    reporter.record_step(
        StepRecord(
            run_id=reporter.run_id,
            step_id=s1,
            action="navigate",
            target="https://example.com?token=secret999",
            page_url="https://example.com",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
            verification_evidence="Loaded <script>alert('xss')</script> cleanly",
            duration_ms=120.0,
            screenshot_references=[f"screenshots/{shot_file.name}"],
        )
    )
    reporter.record_warning("Slow response <img src=x onerror=alert(1)>", step_id=s1)
    reporter.record_recovery("Retried target lookup", step_id=s2)

    report_paths = reporter.finalize(status=RunStatus.COMPLETED, final_url="https://example.com/home")

    # Check live terminal output
    captured = capsys.readouterr().out
    assert "[RUN] Starting browser run:" in captured
    assert "[BROWSER] Chrome launched successfully" in captured
    assert "[EVIDENCE] Screenshot saved:" in captured
    assert "[WARNING]" in captured
    assert "[RECOVERY]" in captured
    assert "[RUN] Completed" in captured

    # Check JSONL incremental events
    events_lines = paths.get_run_events_path(reporter.run_id).read_text(encoding="utf-8").strip().splitlines()
    assert len(events_lines) == 6
    parsed_events = [json.loads(line) for line in events_lines]
    assert parsed_events[0]["event_type"] == EventType.RUN_STARTED.value
    assert parsed_events[-1]["event_type"] == EventType.RUN_COMPLETED.value

    # Check JSON report
    json_report_path = Path(report_paths["json"])
    assert json_report_path.is_file()
    json_data = json.loads(json_report_path.read_text(encoding="utf-8"))
    assert json_data["status"] == "completed"
    assert json_data["schema_version"] == SCHEMA_VERSION
    assert "secret999" not in json.dumps(json_data)

    # Check HTML report: relative screenshot links & XSS escaping
    html_report_path = Path(report_paths["html"])
    assert html_report_path.is_file()
    html_text = html_report_path.read_text(encoding="utf-8")
    assert f"../screenshots/{shot_file.name}" in html_text
    assert "<script>alert('xss')</script>" not in html_text
    assert "&lt;script&gt;alert" in html_text
    assert "<img src=x onerror=alert(1)>" not in html_text
    assert "secret999" not in html_text


def test_failed_interrupted_and_partial_report_recovery(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()

    # 1. Failed run
    r_fail = RunReporter(paths=paths, emit_terminal=False)
    r_fail.start_run(initial_url="https://fail.test")
    fail_reports = r_fail.finalize(status=RunStatus.FAILED, error_summary="Browser crashed")
    fail_data = json.loads(Path(fail_reports["json"]).read_text(encoding="utf-8"))
    assert fail_data["status"] == RunStatus.FAILED.value
    assert fail_data["error_summary"] == "Browser crashed"

    # 2. Interrupted run + partial recovery via RunReporter.resume()
    r_int = RunReporter(paths=paths, emit_terminal=False)
    run_id = r_int.run_id
    r_int.start_run(initial_url="https://int.test")
    r_int.record_step(
        StepRecord(
            run_id=run_id,
            step_id="step_001",
            action="click",
            target="#btn",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
        )
    )
    # Simulate process crash/interrupt before finalize, then recover via resume()
    recovered = RunReporter.resume(run_id, paths=paths, emit_terminal=False)
    int_reports = recovered.finalize(status=RunStatus.INTERRUPTED, error_summary="Ctrl+C interrupt")
    int_data = json.loads(Path(int_reports["json"]).read_text(encoding="utf-8"))
    assert int_data["status"] == RunStatus.INTERRUPTED.value
    assert len(int_data["steps"]) == 1
    assert Path(int_reports["html"]).is_file()


def test_engine_type_text_never_persists_raw_input_in_step_records(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    reporter = RunReporter(paths=paths, emit_terminal=False)
    reporter.start_run()

    engine = BrowserEngine(paths=paths, config=BrowserConfig(), reporter=reporter, auto_screenshots=False)
    engine._client = type("MockClient", (), {"is_connected": True, "send_command": lambda *a, **kw: {}})()
    input_el = ElementInfo(
        tag="input",
        visible=True,
        enabled=True,
        editable=True,
        selector="#password",
        bounding_box=BoundingBox(x=10, y=10, width=100, height=30),
    )

    with patch.object(engine, "find_elements", return_value=[input_el]), \
         patch.object(engine, "_scroll_element_into_view_and_refresh", return_value=input_el), \
         patch.object(engine, "_get_page_state", return_value={"url": "https://login.test"}), \
         patch.object(engine, "_evaluate", side_effect=[None, "TopSecretPass!"]):
        res = engine.type_text("TopSecretPass!", selector="#password")
        assert res.verification_status == VerificationStatus.VERIFIED

    reporter.finalize(status=RunStatus.COMPLETED)
    run_json_text = paths.get_run_json_path(reporter.run_id).read_text(encoding="utf-8")
    events_text = paths.get_run_events_path(reporter.run_id).read_text(encoding="utf-8")
    assert "TopSecretPass!" not in run_json_text
    assert "TopSecretPass!" not in events_text


def test_reports_cli_commands_and_path_traversal_protection(tmp_path):
    data_dir = tmp_path / "qa_data"
    paths = AppPaths(base_dir=data_dir)
    paths.ensure_directories()

    reporter = RunReporter(paths=paths, emit_terminal=False)
    reporter.start_run(initial_url="https://example.com")
    reporter.record_step(
        StepRecord(
            run_id=reporter.run_id,
            step_id="step_001",
            action="navigate",
            target="https://example.com",
            page_url="https://example.com",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
            verification_evidence="Loaded cleanly",
            duration_ms=100.0,
        )
    )
    reporter.finalize(status=RunStatus.COMPLETED, final_url="https://example.com")

    runner = CliRunner()

    # 1. list
    res_list = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "list"])
    assert res_list.exit_code == 0
    assert reporter.run_id in res_list.output
    assert "completed" in res_list.output

    # 2. show
    res_show = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "show", reporter.run_id])
    assert res_show.exit_code == 0
    assert "COMPLETED" in res_show.output
    assert "navigate" in res_show.output

    # 3. path
    res_path = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "path", reporter.run_id])
    assert res_path.exit_code == 0
    assert "report.html" in res_path.output
    assert "report.json" in res_path.output

    # 4. open (mock OS launcher)
    with patch("qa_bot.cli.reports.os.startfile", create=True) as mock_start, \
         patch("qa_bot.cli.reports.webbrowser.open") as mock_wb:
        res_open = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "open", reporter.run_id])
        assert res_open.exit_code == 0
        assert "Opening HTML report" in res_open.output
        assert mock_start.called or mock_wb.called

    # 5. Path traversal protection
    for bad_id in ("../../etc/passwd", "..\\..\\Windows", "../other", "a/b"):
        with pytest.raises(ValueError):
            paths.resolve_run_dir_safe(bad_id)
        res_bad = runner.invoke(cli, ["--data-dir", str(data_dir), "reports", "show", bad_id])
        assert res_bad.exit_code != 0
        assert "Invalid run ID" in res_bad.output
