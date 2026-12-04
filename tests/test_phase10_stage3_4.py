"""Unit tests for Phase 10 Stages 3 & 4: Browser Frame Support and Download Monitoring."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from qa_bot.browser.cdp_client import CDPProtocolError
from qa_bot.browser.engine import BrowserEngine, BrowserError
from qa_bot.core.models import FailureCategory, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter


class FakeCDPClient:
    """Minimal fake CDP client for testing BrowserEngine frames and downloads."""

    def __init__(self) -> None:
        self.commands: List[tuple[str, Dict[str, Any]]] = []
        self.handlers: Dict[str, List[Callable[[str, Dict[str, Any]], None]]] = {}
        self.frame_tree: Dict[str, Any] = {
            "frame": {
                "id": "main-1",
                "name": "",
                "url": "https://example.com/",
                "securityOrigin": "https://example.com",
            },
            "childFrames": [
                {
                    "frame": {
                        "id": "child-same",
                        "parentId": "main-1",
                        "name": "inner_form",
                        "url": "https://example.com/form",
                        "securityOrigin": "https://example.com",
                    },
                    "childFrames": [],
                },
                {
                    "frame": {
                        "id": "child-xorigin",
                        "parentId": "main-1",
                        "name": "ad_frame",
                        "url": "https://thirdparty.example.org/embed",
                        "securityOrigin": "https://thirdparty.example.org",
                    },
                    "childFrames": [],
                },
            ],
        }
        self.eval_responses: List[Any] = []
        self.next_context_id = 42
        self.is_connected = True

    def on_event(self, method: str, callback: Callable[[str, Dict[str, Any]], None]) -> None:
        self.handlers.setdefault(method, []).append(callback)

    def emit(self, method: str, params: Dict[str, Any]) -> None:
        for cb in self.handlers.get(method, []):
            cb(method, params)

    def send_command(
        self, method: str, params: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None
    ) -> Dict[str, Any]:
        p = params or {}
        self.commands.append((method, p))

        if method == "Page.getFrameTree":
            return {"frameTree": self.frame_tree}
        if method == "Page.createIsolatedWorld":
            if p.get("frameId") == "detached-frame":
                raise CDPProtocolError("No frame for given id found", method=method)
            return {"executionContextId": self.next_context_id}
        if method == "DOM.getFrameOwner":
            return {"backendNodeId": 101}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "obj-iframe-1"}}
        if method == "Runtime.callFunctionOn":
            return {"result": {"value": {"x": 20.0, "y": 100.0}}}
        if method == "Page.navigate":
            new_url = p.get("url", "")
            for child in self.frame_tree["childFrames"]:
                if child["frame"]["id"] == p.get("frameId"):
                    child["frame"]["url"] = new_url
            return {"frameId": p.get("frameId")}
        if method == "Runtime.evaluate":
            if self.eval_responses:
                val = self.eval_responses.pop(0)
                return {"result": {"value": val}}
            return {"result": {"value": {}}}
        return {}


def _make_engine(tmp_path: Path) -> tuple[BrowserEngine, FakeCDPClient, RunReporter]:
    paths = AppPaths(base_dir=tmp_path)
    reporter = RunReporter(paths=paths, run_id="run-stage34", emit_terminal=False)
    engine = BrowserEngine(paths=paths, run_id="run-stage34", reporter=reporter)
    client = FakeCDPClient()
    engine._client = client  # type: ignore[assignment]
    client.on_event("Page.downloadWillBegin", engine._on_download_will_begin)
    client.on_event("Page.downloadProgress", engine._on_download_progress)
    return engine, client, reporter


def test_list_frames_identifies_main_same_origin_and_cross_origin(tmp_path: Path) -> None:
    engine, _client, _rep = _make_engine(tmp_path)
    frames = engine.list_frames()

    assert len(frames) == 3
    main, same, xorigin = frames
    assert main.frame_id == "main-1"
    assert main.is_main_frame is True
    assert main.is_cross_origin is False
    assert main.accessible is True

    assert same.frame_id == "child-same"
    assert same.parent_frame_id == "main-1"
    assert same.is_cross_origin is False
    assert same.accessible is True

    assert xorigin.frame_id == "child-xorigin"
    assert xorigin.is_cross_origin is True
    assert xorigin.accessible is False


def test_inspect_frame_handles_same_origin_cross_origin_and_missing(tmp_path: Path) -> None:
    engine, client, _rep = _make_engine(tmp_path)
    client.eval_responses.append(
        {
            "url": "https://example.com/form",
            "title": "Inner Form",
            "ready_state": "complete",
            "text_preview": "Submit",
            "elements": [
                {
                    "tag": "button",
                    "selector": "#submit-btn",
                    "text": "Submit",
                    "visible": True,
                    "enabled": True,
                    "frame_id": "child-same",
                    "bounding_box": {"x": 10, "y": 15, "width": 80, "height": 30},
                }
            ],
        }
    )

    snap = engine.inspect_frame("child-same")
    assert snap.url == "https://example.com/form"
    assert len(snap.elements) == 1
    assert snap.elements[0].frame_id == "child-same"

    with pytest.raises(BrowserError, match="cross-origin"):
        engine.inspect_frame("child-xorigin")

    with pytest.raises(BrowserError, match="not found or has detached"):
        engine.inspect_frame("missing-frame")


def test_click_and_type_inside_same_origin_frame_with_offset(tmp_path: Path) -> None:
    engine, client, _rep = _make_engine(tmp_path)

    # Click sequence:
    # 1. find_elements in frame
    # 2. _scroll_element_into_view_and_refresh in frame
    # 3. _get_page_state (before)
    # 4. frame_sig (before)
    # 5. _get_page_state (after)
    # 6. frame_sig (after)
    client.eval_responses = [
        {
            "elements": [
                {
                    "tag": "button",
                    "selector": "#inner-btn",
                    "text": "Save",
                    "visible": True,
                    "enabled": True,
                    "bounding_box": {"x": 10, "y": 20, "width": 40, "height": 20},
                }
            ]
        },
        {
            "tag": "button",
            "selector": "#inner-btn",
            "text": "Save",
            "visible": True,
            "enabled": True,
            "bounding_box": {"x": 10, "y": 20, "width": 40, "height": 20},
        },
        {"url": "https://example.com/", "htmlLength": 100, "domHash": 1, "activeTag": "body"},
        "50:BODY",
        {"url": "https://example.com/", "htmlLength": 100, "domHash": 1, "activeTag": "body"},
        "85:BUTTON",
    ]
    res = engine.click(selector="#inner-btn", frame_id="child-same")
    assert res.verification_status == VerificationStatus.VERIFIED
    mouse_moves = [p for m, p in client.commands if m == "Input.dispatchMouseEvent" and p["type"] == "mousePressed"]
    assert len(mouse_moves) == 1
    # center_x = 10 + 20 = 30; + offset 20 = 50; center_y = 20 + 10 = 30; + offset 100 = 130
    assert mouse_moves[0]["x"] == 50.0
    assert mouse_moves[0]["y"] == 130.0

    # Type sequence:
    # 1. find_elements in frame
    # 2. _scroll_element_into_view_and_refresh in frame
    # 3. _get_page_state (before)
    # 4. clear_first in frame
    # 5. read-back value in frame
    # 6. _get_page_state (after)
    client.eval_responses = [
        {
            "elements": [
                {
                    "tag": "input",
                    "selector": "#inner-input",
                    "visible": True,
                    "enabled": True,
                    "editable": True,
                    "bounding_box": {"x": 5, "y": 5, "width": 100, "height": 20},
                }
            ]
        },
        {
            "tag": "input",
            "selector": "#inner-input",
            "visible": True,
            "enabled": True,
            "editable": True,
            "bounding_box": {"x": 5, "y": 5, "width": 100, "height": 20},
        },
        {"url": "https://example.com/", "htmlLength": 100, "domHash": 1},
        None,
        "hello frame",
        {"url": "https://example.com/", "htmlLength": 100, "domHash": 1},
    ]
    type_res = engine.type_text("hello frame", selector="#inner-input", frame_id="child-same")
    assert type_res.verification_status == VerificationStatus.VERIFIED
    assert type_res.data["observed_value"] == "hello frame"


def test_navigate_frame_handles_success_missing_and_unsafe_scheme(tmp_path: Path) -> None:
    engine, _client, _rep = _make_engine(tmp_path)

    blocked = engine.navigate_frame("child-same", "javascript:alert(1)")
    assert blocked.verification_status == VerificationStatus.FAILED
    assert blocked.failure_category == FailureCategory.NAVIGATION_ERROR

    missing = engine.navigate_frame("no-such-frame", "https://example.com/next")
    assert missing.verification_status == VerificationStatus.FAILED
    assert missing.failure_category == FailureCategory.TARGET_NOT_FOUND

    ok = engine.navigate_frame("child-same", "https://example.com/next")
    assert ok.verification_status == VerificationStatus.VERIFIED
    assert ok.after_url == "https://example.com/next"


def test_configure_downloads_restricts_directory_traversal(tmp_path: Path) -> None:
    engine, client, _rep = _make_engine(tmp_path)

    dl_dir = engine.configure_downloads()
    assert dl_dir == (tmp_path / "runs" / "run-stage34" / "downloads").resolve()
    assert dl_dir.exists()
    assert any(m == "Browser.setDownloadBehavior" for m, _ in client.commands)

    outside_dir = tmp_path.parent / "outside-evil-dir"
    with pytest.raises(BrowserError, match="outside allowed workspace"):
        engine.configure_downloads(download_dir=outside_dir)


def test_download_lifecycle_completed_duplicate_sanitized_canceled_and_failed(tmp_path: Path) -> None:
    engine, client, reporter = _make_engine(tmp_path)
    dl_dir = engine.configure_downloads()

    # 1. Completed download with path traversal in suggestedFilename
    client.emit(
        "Page.downloadWillBegin",
        {"guid": "dl-1", "url": "https://example.com/report.pdf", "suggestedFilename": "../../report.pdf"},
    )
    client.emit(
        "Page.downloadProgress",
        {"guid": "dl-1", "state": "completed", "totalBytes": 1024, "receivedBytes": 1024},
    )

    # 2. Duplicate filename
    client.emit(
        "Page.downloadWillBegin",
        {"guid": "dl-2", "url": "https://example.com/report.pdf?v=2", "suggestedFilename": "report.pdf"},
    )
    client.emit(
        "Page.downloadProgress",
        {"guid": "dl-2", "state": "completed", "totalBytes": 2048, "receivedBytes": 2048},
    )

    # 3. Canceled download
    client.emit(
        "Page.downloadWillBegin",
        {"guid": "dl-3", "url": "https://example.com/big.zip", "suggestedFilename": "big.zip"},
    )
    client.emit(
        "Page.downloadProgress",
        {"guid": "dl-3", "state": "canceled", "totalBytes": 5000, "receivedBytes": 500},
    )

    # 4. Interrupted/failed download
    client.emit(
        "Page.downloadWillBegin",
        {"guid": "dl-4", "url": "https://example.com/broken.bin", "suggestedFilename": "broken.bin"},
    )
    client.emit(
        "Page.downloadProgress",
        {"guid": "dl-4", "state": "interrupted", "totalBytes": 1000, "receivedBytes": 100, "errorMessage": "Network lost"},
    )

    downloads = {d.guid: d for d in engine.list_downloads()}
    assert downloads["dl-1"].status == "completed"
    assert downloads["dl-1"].suggested_filename == "report.pdf"
    assert downloads["dl-1"].final_filename == "report.pdf"
    assert Path(downloads["dl-1"].file_path or "").parent == dl_dir

    assert downloads["dl-2"].status == "completed"
    assert downloads["dl-2"].final_filename == "report (1).pdf"

    assert downloads["dl-3"].status == "canceled"
    assert downloads["dl-4"].status == "failed"
    assert "Network lost" in (downloads["dl-4"].error_message or "")

    waited = engine.wait_for_download(timeout=1.0, guid="dl-1")
    assert waited is not None and waited.status == "completed"

    assert len(reporter.record.model_extra.get("downloads", [])) == 4
