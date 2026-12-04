"""Real browser integration tests using installed Chrome or Edge via direct CDP.

Run with: pytest -m browser_integration -v
Skip in browserless CI with: pytest -m "not browser_integration"
"""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

import pytest

from qa_bot.browser.discovery import detect_installed_browsers
from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.launcher import is_process_running
from qa_bot.config.settings import BrowserConfig
from qa_bot.core.status import RunStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter

TEST_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>QA Bot CDP Test Page</title>
  <style>
    body { font-family: sans-serif; margin: 20px; }
    #hover-box {
      width: 160px; height: 40px; background: #eee; border: 1px solid #999;
      display: flex; align-items: center; justify-content: center; margin: 12px 0;
    }
    #hover-box:hover { background: #cce5ff; }
    .spacer { height: 1400px; background: linear-gradient(#fafafa, #e0e0e0); margin-top: 20px; }
  </style>
</head>
<body>
  <h1 id="page-title">QA Bot Test Harness</h1>

  <form id="test-form" onsubmit="event.preventDefault(); handleSubmit();">
    <label for="email-input">Email</label>
    <input id="email-input" name="email" type="text" placeholder="Enter email" />
    <button id="submit-btn" type="submit">Submit Form</button>
  </form>

  <div id="controls" style="margin-top: 12px;">
    <button id="disabled-btn" disabled>Disabled Action</button>
    <button id="hidden-btn" style="display: none;">Hidden Action</button>
    <button id="noop-btn" type="button">No-Op Button</button>
  </div>

  <div id="hover-box" role="region" aria-label="Hover Target">Hover Over Me</div>
  <div id="status-output" aria-live="polite">Idle</div>

  <div class="spacer">Scrollable Content</div>
  <div id="bottom-marker">Bottom Reached</div>

  <script>
    function handleSubmit() {
      const val = document.getElementById('email-input').value;
      document.getElementById('status-output').textContent = 'Submitted: ' + val;
    }
    const hoverBox = document.getElementById('hover-box');
    hoverBox.addEventListener('mouseenter', function() {
      hoverBox.setAttribute('data-hovered', 'true');
      document.getElementById('status-output').textContent = 'Hovered';
    });
    document.addEventListener('keydown', function(e) {
      if (e.key === 'Escape') {
        document.getElementById('status-output').textContent = 'Escaped';
      }
    });
  </script>
</body>
</html>
"""


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass


@pytest.fixture(scope="module")
def local_test_server(tmp_path_factory):
    site_dir = tmp_path_factory.mktemp("test_site")
    (site_dir / "index.html").write_text(TEST_HTML, encoding="utf-8")
    handler = partial(_QuietHandler, directory=str(site_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}/index.html"
    server.shutdown()
    server.server_close()


@pytest.mark.browser_integration
def test_real_browser_cdp_end_to_end(tmp_path, local_test_server):
    browsers = detect_installed_browsers()
    if not browsers:
        pytest.skip("Neither Google Chrome nor Microsoft Edge is installed.")

    paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
    paths.ensure_directories()

    # Launch headed by default using first detected browser
    cfg = BrowserConfig(channel=browsers[0].channel, headless=False, cdp_port=0, startup_timeout_seconds=20)
    engine = BrowserEngine(paths=paths, config=cfg)

    session_info = engine.start()
    pid = session_info.pid
    assert is_process_running(pid)

    try:
        # 1. Target discovery
        targets = engine.list_targets()
        assert any(t.target_type == "page" for t in targets)

        # 2. Navigation & page load observation
        nav_res = engine.navigate(local_test_server)
        assert nav_res.verification_status == VerificationStatus.VERIFIED
        assert "QA Bot CDP Test Page" in nav_res.data.get("title", "")

        # 3. DOM inspection & element lookup
        snapshot = engine.get_dom_snapshot()
        assert snapshot.title == "QA Bot CDP Test Page"
        assert len(snapshot.elements) >= 4

        by_text = engine.find_elements(text="Submit Form")
        assert len(by_text) == 1
        assert by_text[0].role == "button"
        assert by_text[0].visible is True
        assert by_text[0].enabled is True

        # 4. Visibility & enabled-state safety checks
        disabled_res = engine.click(selector="#disabled-btn")
        assert disabled_res.verification_status == VerificationStatus.FAILED

        hidden_res = engine.click(selector="#hidden-btn")
        assert hidden_res.verification_status == VerificationStatus.FAILED

        # 5. Type into input and verify read-back value
        type_res = engine.type_text("qa@example.com", selector="#email-input")
        assert type_res.verification_status == VerificationStatus.VERIFIED
        assert type_res.data["observed_value"] == "qa@example.com"

        # 6. Click submit and verify DOM updated
        click_res = engine.click(text="Submit Form")
        assert click_res.verification_status == VerificationStatus.VERIFIED
        status_el = engine.find_elements(selector="#status-output")
        assert status_el and "Submitted: qa@example.com" in status_el[0].text

        # 7. No-op click returns UNCERTAIN (not falsely claimed as verified outcome)
        noop_res = engine.click(selector="#noop-btn")
        assert noop_res.verification_status == VerificationStatus.UNCERTAIN

        # 8. Hover
        hover_res = engine.hover(selector="#hover-box")
        assert hover_res.verification_status == VerificationStatus.VERIFIED
        hovered_el = engine.find_elements(selector="#hover-box")
        assert hovered_el and hovered_el[0].attributes.get("data-hovered") == "true"

        # 9. Keyboard input (Escape updates #status-output)
        key_res = engine.press_key("Escape")
        assert key_res.verification_status == VerificationStatus.VERIFIED
        status_after_esc = engine.find_elements(selector="#status-output")
        assert status_after_esc and status_after_esc[0].text == "Escaped"

        # 10. Scrolling
        scroll_res = engine.scroll(direction="down", amount=500)
        assert scroll_res.verification_status == VerificationStatus.VERIFIED
        into_view_res = engine.scroll(direction="into_view", selector="#bottom-marker")
        assert into_view_res.verification_status == VerificationStatus.VERIFIED

        # 11. Viewport and full-page screenshots saved in run directory
        vp_shot = engine.capture_screenshot(label="viewport", full_page=False)
        assert vp_shot.verification_status == VerificationStatus.VERIFIED
        assert Path(vp_shot.evidence[0].file_path).is_file()

        fp_shot = engine.capture_screenshot(label="fullpage", full_page=True)
        assert fp_shot.verification_status == VerificationStatus.VERIFIED
        assert Path(fp_shot.evidence[0].file_path).is_file()
    finally:
        # 12. Graceful cleanup
        engine.close(keep_open=False)

    assert not is_process_running(pid)


@pytest.mark.browser_integration
def test_real_browser_reporting_pipeline(tmp_path, local_test_server):
    """Verify full Phase 3 reporting pipeline with a real headed browser and local HTML server."""
    import json

    browsers = detect_installed_browsers()
    if not browsers:
        pytest.skip("Neither Google Chrome nor Microsoft Edge is installed.")

    paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
    paths.ensure_directories()

    reporter = RunReporter(paths=paths, emit_terminal=False)
    cfg = BrowserConfig(channel=browsers[0].channel, headless=False, cdp_port=0, startup_timeout_seconds=20)
    engine = BrowserEngine(paths=paths, config=cfg, run_id=reporter.run_id, reporter=reporter, auto_screenshots=True)

    engine.start(initial_url=local_test_server)
    try:
        type_res = engine.type_text("secret_value_123", selector="#email-input")
        assert type_res.verification_status == VerificationStatus.VERIFIED

        click_res = engine.click(text="Submit Form")
        assert click_res.verification_status == VerificationStatus.VERIFIED
    finally:
        engine.close(keep_open=False, run_status=RunStatus.COMPLETED)

    run_dir = paths.get_run_dir(reporter.run_id)
    run_json = paths.get_run_json_path(reporter.run_id)
    events_jsonl = paths.get_run_events_path(reporter.run_id)
    report_html = paths.get_run_report_html_path(reporter.run_id)
    report_json = paths.get_run_report_json_path(reporter.run_id)

    assert run_json.is_file()
    assert events_jsonl.is_file()
    assert report_html.is_file()
    assert report_json.is_file()

    report_data = json.loads(report_json.read_text(encoding="utf-8"))
    assert report_data["status"] == "completed"
    assert len(report_data["steps"]) == 3  # navigate, type, click
    # Automatic screenshots: navigation, type before/after, click before/after, final_state
    assert len(report_data["screenshots"]) >= 4
    for shot in report_data["screenshots"]:
        assert (run_dir / shot["file_path"]).is_file()

    # Raw typed input must not appear in persisted artifacts
    html_content = report_html.read_text(encoding="utf-8")
    assert "secret_value_123" not in html_content
    assert "secret_value_123" not in run_json.read_text(encoding="utf-8")
    assert "../screenshots/" in html_content


@pytest.mark.browser_integration
def test_real_browser_task_guided_agent_session_reuse(tmp_path, local_test_server):
    """Verify TaskGuidedAgent executes navigation, screenshot, and click on the same browser session."""
    import json
    from qa_bot.ai.agent import TaskGuidedAgent
    from qa_bot.ai.models import AllowedActionType, ProposedAction, TargetSpec
    from qa_bot.ai.provider import AIProvider
    from qa_bot.config.settings import SafetyConfig

    class _ScriptedGuidedProvider(AIProvider):
        def __init__(self):
            self.step = 0

        def propose_next_action(self, observation, goal, history, cancel_event=None):
            self.step += 1
            if self.step == 1:
                return ProposedAction(
                    action=AllowedActionType.SCREENSHOT,
                    reasoning="Capture a visual snapshot of the page",
                )
            if self.step == 2:
                return ProposedAction(
                    action=AllowedActionType.TYPE,
                    reasoning="Enter email address",
                    target=TargetSpec(selector="#email-input"),
                    input_text="guided@example.com",
                )
            if self.step == 3:
                return ProposedAction(
                    action=AllowedActionType.CLICK,
                    reasoning="Submit the form",
                    target=TargetSpec(text="Submit Form"),
                )
            return ProposedAction(
                action=AllowedActionType.FINISH,
                reasoning="Form submitted and verified",
                goal_completed=True,
                completion_summary="Task-guided actions succeeded on single session.",
            )

    browsers = detect_installed_browsers()
    if not browsers:
        pytest.skip("Neither Google Chrome nor Microsoft Edge is installed.")

    paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
    paths.ensure_directories()
    reporter = RunReporter(paths=paths, emit_terminal=False)
    cfg = BrowserConfig(channel=browsers[0].channel, headless=False, cdp_port=0, startup_timeout_seconds=20)
    engine = BrowserEngine(paths=paths, config=cfg, run_id=reporter.run_id, reporter=reporter)

    agent = TaskGuidedAgent(
        engine=engine,
        provider=_ScriptedGuidedProvider(),
        safety=SafetyConfig(max_steps_per_run=10, require_approval=False),
        reporter=reporter,
        allow_local=True,
    )
    res = agent.run(url=local_test_server, goal="Take screenshot and submit form")

    assert res.status == RunStatus.COMPLETED
    assert res.goal_verified is True
    assert res.steps_executed == 3
    assert engine.session_info is None
    assert not (paths.data_dir / "browser_session.json").exists()

    report_data = json.loads(Path(res.report_paths["json"]).read_text(encoding="utf-8"))
    actions = [s["action"] for s in report_data["steps"]]
    assert actions == ["navigate", "screenshot", "type", "click"]


@pytest.mark.browser_integration
def test_real_browser_autonomous_scan_end_to_end(tmp_path):
    """Run real headed Chrome Autonomous Scan against a multi-page local HTML site."""
    import json
    from qa_bot.config.settings import AIConfig, SafetyConfig, ScanConfig
    from qa_bot.scan.models import CrawlScope, ScanStopReason, ScanTestStatus
    from qa_bot.scan.runner import AutonomousScanOrchestrator

    site_dir = tmp_path / "scan_site"
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "index.html").write_text(
        """<!DOCTYPE html><html><head><title>Scan Home</title></head><body>
        <h1>Welcome Home</h1>
        <nav><a href="/about.html">About Us</a> | <a href="https://external-unapproved.example/out">External</a></nav>
        <input type="search" id="site-search" placeholder="Search docs" />
        <form id="login-form" method="POST" action="/login">
          <input type="password" name="password" />
          <button type="submit">Log In</button>
        </form>
        </body></html>""",
        encoding="utf-8",
    )
    (site_dir / "about.html").write_text(
        """<!DOCTYPE html><html><head><title>About Us</title></head><body>
        <h1>About Our Platform</h1>
        <a href="/index.html">Back Home</a>
        <button id="info-btn" type="button">More Info</button>
        </body></html>""",
        encoding="utf-8",
    )

    handler = partial(_QuietHandler, directory=str(site_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    start_url = f"http://127.0.0.1:{port}/index.html"

    try:
        browsers = detect_installed_browsers()
        if not browsers:
            pytest.skip("Neither Google Chrome nor Microsoft Edge is installed.")

        paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
        paths.ensure_directories()
        reporter = RunReporter(paths=paths, emit_terminal=False)
        cfg = BrowserConfig(channel=browsers[0].channel, headless=False, cdp_port=0, startup_timeout_seconds=20)
        engine = BrowserEngine(paths=paths, config=cfg, run_id=reporter.run_id, reporter=reporter)

        orch = AutonomousScanOrchestrator(
            engine=engine,
            reporter=reporter,
            scan_config=ScanConfig(max_pages=5, max_depth=2, request_pacing_ms=0, max_tests=6),
            safety_config=SafetyConfig(require_approval=True),
            ai_config=AIConfig(openrouter_api_key=None),
            approval_callback=lambda tc: False,
            allow_local=True,
            use_ai=False,
        )
        summary = orch.run(url=start_url, scope=CrawlScope.SAME_ORIGIN)

        assert summary.status == RunStatus.COMPLETED
        assert summary.stop_reason == ScanStopReason.COMPLETED_DISCOVERY
        assert summary.reached["pages_visited"] == 2
        assert len(summary.out_of_scope_links) == 1
        assert "external-unapproved.example" in summary.out_of_scope_links[0].url
        assert any(r.status == ScanTestStatus.VERIFIED for r in summary.test_results)
        assert any(r.status == ScanTestStatus.REQUIRES_APPROVAL for r in summary.test_results)

        html_path = Path(summary.report_paths["html"])
        json_path = Path(summary.report_paths["json"])
        assert html_path.is_file()
        assert json_path.is_file()
        assert "Autonomous Scan Summary" in html_path.read_text(encoding="utf-8")
        assert "../screenshots/" in html_path.read_text(encoding="utf-8")
        json_data = json.loads(json_path.read_text(encoding="utf-8"))
        assert json_data["scan_data"]["reached"]["pages_visited"] == 2
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.browser_integration
def test_real_browser_recoverable_navigation_timeout(tmp_path):
    """Verify headed Chrome recovers from a slow/timed-out local page and navigates to a healthy page."""
    import json
    from http.server import BaseHTTPRequestHandler
    from qa_bot.config.settings import AIConfig, SafetyConfig, ScanConfig
    from qa_bot.scan.models import CrawlScope, ScanStopReason
    from qa_bot.scan.runner import AutonomousScanOrchestrator

    class _SlowAndFastHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            pass

        def do_GET(self):  # noqa: N802
            if self.path == "/slow.html":
                # Commit the navigation, then block the renderer main thread past the 3s timeout
                body = (
                    b"<!DOCTYPE html><html><head><title>Slow</title></head><body>"
                    b"<script>const t=Date.now();while(Date.now()-t<11500){}</script>"
                    b"<h1>Slow Page</h1></body></html>"
                )
            elif self.path == "/fast.html":
                body = (
                    b"<!DOCTYPE html><html><head><title>Fast Recovery</title></head>"
                    b"<body><h1>Fast Recovery Page</h1></body></html>"
                )
            else:
                body = (
                    b"<!DOCTYPE html><html><head><title>Recovery Home</title></head>"
                    b"<body><h1>Home</h1><nav>"
                    b"<a href='/slow.html'>Slow Page</a> | "
                    b"<a href='/fast.html'>Fast Page</a>"
                    b"</nav></body></html>"
                )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowAndFastHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    start_url = f"http://127.0.0.1:{port}/index.html"

    try:
        browsers = detect_installed_browsers()
        if not browsers:
            pytest.skip("Neither Google Chrome nor Microsoft Edge is installed.")

        paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
        paths.ensure_directories()
        reporter = RunReporter(paths=paths, emit_terminal=False)
        cfg = BrowserConfig(
            channel=browsers[0].channel,
            headless=False,
            cdp_port=0,
            startup_timeout_seconds=20,
            default_timeout_seconds=10,
        )
        engine = BrowserEngine(paths=paths, config=cfg, run_id=reporter.run_id, reporter=reporter)

        orch = AutonomousScanOrchestrator(
            engine=engine,
            reporter=reporter,
            scan_config=ScanConfig(
                max_pages=5,
                max_depth=2,
                navigation_timeout_seconds=3,
                timeout_seconds=60,
                request_pacing_ms=0,
                max_tests=4,
            ),
            safety_config=SafetyConfig(require_approval=True),
            ai_config=AIConfig(openrouter_api_key=None),
            allow_local=True,
            use_ai=False,
            execute_tests=False,
        )
        summary = orch.run(url=start_url, scope=CrawlScope.SAME_ORIGIN)

        assert summary.status == RunStatus.COMPLETED
        assert summary.stop_reason == ScanStopReason.COMPLETED_DISCOVERY

        by_url = {p.normalized_url: p for p in summary.discovered_pages}
        slow_url = f"http://127.0.0.1:{port}/slow.html"
        fast_url = f"http://127.0.0.1:{port}/fast.html"
        assert start_url in by_url and by_url[start_url].visited is True
        assert slow_url in by_url and by_url[slow_url].visited is False
        assert by_url[slow_url].error is not None
        assert fast_url in by_url and by_url[fast_url].visited is True

        # Timed-out page must be recorded as failed in step history, never verified
        slow_steps = [s for s in reporter.record.steps if s.target == slow_url]
        assert slow_steps and slow_steps[0].verification_status == VerificationStatus.FAILED

        # Browser cleaned up and reports generated
        assert engine._client is None
        assert Path(summary.report_paths["json"]).is_file()
        assert Path(summary.report_paths["html"]).is_file()
        json_data = json.loads(Path(summary.report_paths["json"]).read_text(encoding="utf-8"))
        assert json_data["status"] == "completed"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.browser_integration
def test_real_browser_unrecoverable_session_failure_and_cleanup(tmp_path):
    """Simulate a terminated Chrome/CDP session mid-scan and verify bounded recovery, no test execution, and cleanup."""
    import json
    from qa_bot.config.settings import AIConfig, SafetyConfig, ScanConfig
    from qa_bot.scan.models import CrawlScope, ScanStopReason, ScanTestStatus
    from qa_bot.scan.runner import AutonomousScanOrchestrator

    site_dir = tmp_path / "fatal_site"
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "index.html").write_text(
        """<!DOCTYPE html><html><head><title>Fatal Home</title></head><body>
        <h1>Home</h1>
        <nav><a href="/page2.html">Page 2</a> | <a href="/page3.html">Page 3</a></nav>
        </body></html>""",
        encoding="utf-8",
    )
    (site_dir / "page2.html").write_text("<html><body><h1>Page 2</h1></body></html>", encoding="utf-8")
    (site_dir / "page3.html").write_text("<html><body><h1>Page 3</h1></body></html>", encoding="utf-8")

    handler = partial(_QuietHandler, directory=str(site_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    start_url = f"http://127.0.0.1:{port}/index.html"

    try:
        browsers = detect_installed_browsers()
        if not browsers:
            pytest.skip("Neither Google Chrome nor Microsoft Edge is installed.")

        paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
        paths.ensure_directories()
        reporter = RunReporter(paths=paths, emit_terminal=False)
        cfg = BrowserConfig(channel=browsers[0].channel, headless=False, cdp_port=0, startup_timeout_seconds=20)
        engine = BrowserEngine(paths=paths, config=cfg, run_id=reporter.run_id, reporter=reporter)

        orig_navigate = engine.navigate
        pid_holder = {"pid": None}

        def kill_browser_on_page2(url, timeout=None):
            if pid_holder["pid"] is None and engine.session_info:
                pid_holder["pid"] = engine.session_info.pid
            if url.endswith("/page2.html"):
                # Simulate abrupt renderer/browser termination before navigating to page 2
                engine._process_manager.terminate()
                if engine._client is not None:
                    engine._client.close()
            return orig_navigate(url, timeout=timeout)

        engine.navigate = kill_browser_on_page2  # type: ignore[method-assign]

        orch = AutonomousScanOrchestrator(
            engine=engine,
            reporter=reporter,
            scan_config=ScanConfig(max_pages=5, max_depth=2, request_pacing_ms=0, max_tests=5),
            safety_config=SafetyConfig(require_approval=True),
            ai_config=AIConfig(openrouter_api_key=None),
            allow_local=True,
            use_ai=False,
            execute_tests=True,
        )
        summary = orch.run(url=start_url, scope=CrawlScope.SAME_ORIGIN)

        assert summary.status == RunStatus.FAILED
        assert summary.stop_reason == ScanStopReason.FATAL_ERROR
        assert summary.reached["pages_visited"] == 1
        assert not any(p.normalized_url.endswith("/page3.html") for p in summary.discovered_pages)

        # Generated tests must NOT execute after fatal browser/CDP failure
        assert summary.reached["tests_executed"] == 0
        assert all(tr.status == ScanTestStatus.NOT_EXECUTED for tr in summary.test_results)

        # Browser process terminated, no pending CDP client, reports & earlier screenshots preserved
        if pid_holder["pid"] is not None:
            assert not is_process_running(pid_holder["pid"])
        assert engine._client is None

        run_dir = paths.get_run_dir(reporter.run_id)
        html_path = Path(summary.report_paths["html"])
        json_path = Path(summary.report_paths["json"])
        assert html_path.is_file()
        assert json_path.is_file()
        assert len(reporter.record.screenshots) >= 1
        assert (run_dir / reporter.record.screenshots[0].file_path).is_file()

        json_data = json.loads(json_path.read_text(encoding="utf-8"))
        assert json_data["status"] == "failed"
        assert any(e["event_type"] == "page_discovered" for e in json_data["events"])
        assert any(e["event_type"] == "run_failed" for e in json_data["events"])
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.browser_integration
def test_real_browser_frames_downloads_and_visual_diff(tmp_path):
    """Verify real-browser iframe inspection/interaction, download monitoring, and visual diff."""
    from qa_bot.reporting.visual import compare_screenshots, save_baseline

    browsers = detect_installed_browsers()
    if not browsers:
        pytest.skip("Neither Google Chrome nor Microsoft Edge is installed.")

    site_dir = tmp_path / "site_frames_dl"
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "sample.txt").write_text("QA Bot download payload\n", encoding="utf-8")
    (site_dir / "frame.html").write_text(
        """<!DOCTYPE html><html><body>
        <input id="frame-input" type="text" placeholder="Frame input" />
        <button id="frame-btn" type="button"
          onclick="document.getElementById('frame-status').textContent = 'Applied: ' + document.getElementById('frame-input').value;">
          Apply Frame
        </button>
        <div id="frame-status">waiting</div>
        </body></html>""",
        encoding="utf-8",
    )
    (site_dir / "parent.html").write_text(
        """<!DOCTYPE html><html><body style="margin:20px;font-family:sans-serif;">
        <h2>Parent Page</h2>
        <iframe id="child-frame" name="child_frame" src="/frame.html" width="420" height="200"></iframe>
        <div style="margin-top:16px;">
          <a id="dl-link" href="/sample.txt" download="hello-qa.txt">Download Sample</a>
        </div>
        </body></html>""",
        encoding="utf-8",
    )

    handler = partial(_QuietHandler, directory=str(site_dir))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        paths = AppPaths(base_dir=tmp_path / "qa_data", config_dir=tmp_path / "qa_cfg")
        paths.ensure_directories()
        reporter = RunReporter(paths=paths, emit_terminal=False)
        cfg = BrowserConfig(channel=browsers[0].channel, headless=False, cdp_port=0, startup_timeout_seconds=20)
        engine = BrowserEngine(paths=paths, config=cfg, run_id=reporter.run_id, reporter=reporter)

        engine.start(initial_url=f"http://127.0.0.1:{port}/parent.html")
        try:
            frames = engine.list_frames()
            child = next((f for f in frames if not f.is_main_frame and "frame.html" in f.url), None)
            assert child is not None
            assert child.is_cross_origin is False

            snap = engine.inspect_frame(child.frame_id)
            assert any(el.selector == "#frame-input" for el in snap.elements)

            shot_before = engine.capture_screenshot(label="before_frame_edit")
            type_res = engine.type_text("hello iframe", selector="#frame-input", frame_id=child.frame_id)
            assert type_res.verification_status == VerificationStatus.VERIFIED

            click_res = engine.click(selector="#frame-btn", frame_id=child.frame_id)
            assert click_res.verification_status == VerificationStatus.VERIFIED

            status_els = engine.find_elements(selector="#frame-status", frame_id=child.frame_id)
            assert status_els and "Applied: hello iframe" in status_els[0].text

            shot_after = engine.capture_screenshot(label="after_frame_edit")
            baseline = save_baseline(Path(shot_before.data["file_path"]), paths.base_dir / "baselines" / "frame.png")
            vdiff = compare_screenshots(
                baseline,
                Path(shot_after.data["file_path"]),
                diff_output_path=paths.get_run_screenshots_dir(reporter.run_id) / "frame_diff.png",
                threshold_percentage=100.0,
            )
            assert vdiff.diff_percentage > 0.0

            # Trigger file download and verify it lands inside run's downloads dir
            engine.click(selector="#dl-link")
            dl = engine.wait_for_download(timeout=10.0)
            assert dl is not None
            assert dl.status == "completed"
            assert dl.file_path is not None
            assert Path(dl.file_path).parent == paths.get_run_downloads_dir(reporter.run_id).resolve()
        finally:
            engine.close(keep_open=False, run_status=RunStatus.COMPLETED)

        html_text = paths.get_run_report_html_path(reporter.run_id).read_text(encoding="utf-8")
        assert "Browser Downloads" in html_text
    finally:
        server.shutdown()
        server.server_close()
