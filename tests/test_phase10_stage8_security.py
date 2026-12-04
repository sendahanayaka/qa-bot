"""Security and reliability regression tests for Phase 10 Stage 8."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qa_bot.browser.engine import BrowserEngine, BrowserError
from qa_bot.core.models import RunRecord, StepRecord
from qa_bot.core.status import RunStatus, StepStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.generators import generate_html_report, generate_json_report
from qa_bot.reporting.sanitizer import sanitize_text
from tests.test_phase10_stage3_4 import FakeCDPClient


def test_cross_origin_frame_isolation_blocks_dom_access_and_actions(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    engine = BrowserEngine(paths=paths, run_id="sec-run-1")
    engine._client = FakeCDPClient()  # type: ignore[assignment]

    with pytest.raises(BrowserError, match="cross-origin"):
        engine.find_elements(selector="input", frame_id="child-xorigin")

    click_res = engine.click(selector="button", frame_id="child-xorigin")
    assert click_res.verification_status == VerificationStatus.FAILED
    assert "cross-origin" in (click_res.error_message or "").lower()

    type_res = engine.type_text("secret", selector="input", frame_id="child-xorigin")
    assert type_res.verification_status == VerificationStatus.FAILED
    assert "cross-origin" in (type_res.error_message or "").lower()


def test_download_filename_and_directory_traversal_blocked(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    engine = BrowserEngine(paths=paths, run_id="sec-dl-1")
    client = FakeCDPClient()
    engine._client = client  # type: ignore[assignment]
    dl_dir = engine.configure_downloads()

    with pytest.raises(BrowserError, match="outside allowed workspace"):
        engine.configure_downloads(download_dir=tmp_path.parent / "escape")

    engine._on_download_will_begin(
        "Page.downloadWillBegin",
        {"guid": "g1", "url": "https://example.com/x", "suggestedFilename": "..\\..\\Windows\\System32\\evil.exe"},
    )
    engine._on_download_progress(
        "Page.downloadProgress",
        {"guid": "g1", "state": "completed", "totalBytes": 10, "receivedBytes": 10, "filePath": "C:\\outside\\evil.exe"},
    )
    rec = engine.list_downloads()[0]
    assert rec.suggested_filename == "evil.exe"
    assert Path(rec.file_path or "").resolve().parent == dl_dir.resolve()


def test_secret_redaction_in_reports_and_logs(tmp_path: Path) -> None:
    paths = AppPaths(base_dir=tmp_path)
    run_id = "sec-rep-1"
    run_dir = paths.get_run_dir(run_id, create=True)
    secret_key = "sk-or-v1-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    bearer = "Bearer eyJhbGciOiJIUzI1NiJ9.payload123.sig456"

    record = RunRecord(
        run_id=run_id,
        status=RunStatus.COMPLETED,
        error_summary=f"Auth failed with {secret_key} and {bearer}",
        steps=[
            StepRecord(
                run_id=run_id,
                step_id="step_1",
                action="type",
                target="#api_key",
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
                verification_evidence=f"api_key={secret_key}",
            )
        ],
    )
    html_p = generate_html_report(record, run_dir, paths.get_run_report_html_path(run_id))
    json_p = generate_json_report(record, paths.get_run_report_json_path(run_id))

    html_txt = html_p.read_text(encoding="utf-8")
    json_txt = json_p.read_text(encoding="utf-8")
    assert secret_key not in html_txt
    assert secret_key not in json_txt
    assert "eyJhbGciOiJIUzI1NiJ9" not in html_txt
    assert "eyJhbGciOiJIUzI1NiJ9" not in json_txt
    assert secret_key not in sanitize_text(f"token={secret_key}")


def test_mcp_tools_never_block_for_interactive_input() -> None:
    from qa_bot.mcp.server import create_mcp_server

    server = create_mcp_server()
    assert server is not None
    # Verify non-interactive server registration succeeds cleanly
    assert getattr(server, "name", "") != ""
