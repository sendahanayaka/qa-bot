"""Comprehensive unit tests for Phase 5 Autonomous Website Scanning."""

import json
from pathlib import Path
import threading
from unittest.mock import MagicMock

from click.testing import CliRunner
import httpx
import pytest

from qa_bot.ai.models import AllowedActionType, ProposedAction, TargetSpec
from qa_bot.browser.models import ActionResult
from qa_bot.cli.main import cli
from qa_bot.config.settings import AIConfig, SafetyConfig, ScanConfig
from qa_bot.core.status import RunStatus, VerificationStatus
from qa_bot.paths.manager import AppPaths
from qa_bot.reporting.service import RunReporter
from qa_bot.scan.discovery import WebsiteScanner
from qa_bot.scan.models import (
    CandidateElement,
    CrawlScope,
    DiscoveredLink,
    DiscoveredPage,
    GeneratedTestCase,
    ScanStopReason,
    ScanTestStatus,
)
from qa_bot.scan.runner import AutonomousScanOrchestrator, ScanTestExecutor
from qa_bot.scan.test_generator import generate_deterministic_tests, generate_scan_tests
from qa_bot.scan.url_utils import is_same_origin, normalize_url, validate_crawl_target


def test_url_normalization_deduplication_and_same_origin():
    assert normalize_url("/about/", base_url="https://example.com/docs/intro") == "https://example.com/about"
    assert normalize_url("https://EXAMPLE.COM:443/path/?b=2&a=1#section") == "https://example.com/path?a=1&b=2"
    assert normalize_url("https://example.com") == "https://example.com/"
    assert normalize_url("mailto:user@example.com") is None
    assert normalize_url("javascript:void(0)") is None
    assert normalize_url("file:///C:/test.html") is None

    assert is_same_origin("https://example.com/a", "https://example.com:443/b") is True
    assert is_same_origin("http://example.com/a", "https://example.com/b") is False
    assert is_same_origin("https://sub.example.com/a", "https://example.com/b") is False


def test_crawl_scope_and_safety_guardrails():
    start = "https://example.com/"

    # Same-origin allows same origin, blocks subdomain & external
    assert validate_crawl_target("https://example.com/pricing", start, CrawlScope.SAME_ORIGIN)[0] is True
    assert validate_crawl_target("https://blog.example.com/", start, CrawlScope.SAME_ORIGIN)[0] is False
    assert validate_crawl_target("https://other.org/", start, CrawlScope.SAME_ORIGIN)[0] is False

    # Allowlist allows explicitly authorized external domain, blocks unapproved & suffix spoofing
    assert validate_crawl_target(
        "https://docs.partner.org/guide",
        start,
        CrawlScope.ALLOWLIST,
        allowed_domains=["partner.org"],
    )[0] is True
    assert validate_crawl_target(
        "https://partner.org.attacker.com/",
        start,
        CrawlScope.ALLOWLIST,
        allowed_domains=["partner.org"],
    )[0] is False
    assert validate_crawl_target(
        "https://unapproved.net/",
        start,
        CrawlScope.ALLOWLIST,
        allowed_domains=["partner.org"],
    )[0] is False

    # Localhost, private IPs, and file:// blocked even in allowlist
    for bad, dom in (
        ("http://localhost:8000/", "localhost"),
        ("http://127.0.0.1:9222/", "127.0.0.1"),
        ("http://192.168.1.50/", "192.168.1.50"),
        ("file:///etc/passwd", "example.com"),
    ):
        ok, _ = validate_crawl_target(bad, start, CrawlScope.ALLOWLIST, allowed_domains=[dom])
        assert ok is False


def _make_mock_scan_engine(pages_by_url: dict, reporter: RunReporter):
    engine = MagicMock()
    engine.reporter = reporter
    engine.run_id = reporter.run_id
    engine._last_url = None
    current_url = {"val": None}

    def fake_navigate(url, timeout=None):
        current_url["val"] = url
        engine._last_url = url
        if url not in pages_by_url:
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                error_message=f"404 Not Found: {url}",
            )
        p = pages_by_url[url]
        final_url = p.get("redirect_to", url)
        current_url["val"] = final_url
        engine._last_url = final_url
        return ActionResult(
            action="navigate",
            dispatched=True,
            executed=True,
            before_url=url,
            after_url=final_url,
            verification_status=VerificationStatus.VERIFIED,
            verification_notes="Loaded",
            data={"title": p.get("title", "")},
        )

    def fake_eval(script):
        u = current_url["val"]
        return pages_by_url.get(u, {})

    engine.navigate.side_effect = fake_navigate
    engine._evaluate.side_effect = fake_eval
    engine.capture_screenshot.return_value = ActionResult(
        action="screenshot", dispatched=True, executed=True, verification_status=VerificationStatus.VERIFIED
    )
    engine.hover.return_value = ActionResult(
        action="hover", dispatched=True, executed=True, verification_status=VerificationStatus.VERIFIED
    )
    engine.click.return_value = ActionResult(
        action="click", dispatched=True, executed=True, verification_status=VerificationStatus.VERIFIED
    )
    return engine


def test_discovery_bfs_deduplication_external_links_and_limits(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Welcome"],
            "links": [
                {"href": "/about/", "label": "About"},
                {"href": "/about#team", "label": "About Team"},  # duplicate normalized URL
                {"href": "https://external.org/out", "label": "External"},
                {"href": "/contact", "label": "Contact"},
            ],
            "candidates": [
                {"element_type": "search", "label": "Search", "selector": "#q", "visible": True, "enabled": True},
                {
                    "element_type": "form",
                    "label": "Login Form",
                    "selector": "#login",
                    "form_method": "POST",
                    "has_password": True,
                    "visible": True,
                    "enabled": True,
                },
            ],
        },
        "https://example.com/about": {
            "url": "https://example.com/about",
            "title": "About Us",
            "headings": ["About"],
            "links": [{"href": "/deep", "label": "Deep"}],
            "candidates": [],
        },
        "https://example.com/contact": {
            "url": "https://example.com/contact",
            "title": "Contact",
            "headings": ["Contact"],
            "links": [],
            "candidates": [],
        },
        "https://example.com/deep": {
            "url": "https://example.com/deep",
            "title": "Deep",
            "headings": [],
            "links": [],
            "candidates": [],
        },
    }

    eng = _make_mock_scan_engine(pages_data, rep)

    # 1. Max pages limit stops at 2
    scanner = WebsiteScanner(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=2, max_depth=3, request_pacing_ms=0),
    )
    pages, oos, stop_reason, max_depth = scanner.discover("https://example.com", CrawlScope.SAME_ORIGIN)
    assert len(pages) == 2
    assert stop_reason == ScanStopReason.MAX_PAGES_REACHED
    assert len(oos) == 1
    assert oos[0].normalized_url == "https://external.org/out"
    assert pages[0].candidate_elements[1].safety_classification == "sensitive"

    # 2. Max depth limit (depth=0 visits only root)
    scanner_d0 = WebsiteScanner(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=10, max_depth=0, request_pacing_ms=0),
    )
    pages_d0, _, stop_d0, _ = scanner_d0.discover("https://example.com", CrawlScope.SAME_ORIGIN)
    assert len(pages_d0) == 1
    assert stop_d0 == ScanStopReason.MAX_DEPTH_REACHED

    # 3. Cancellation stops immediately
    cancel_ev = threading.Event()
    cancel_ev.set()
    scanner_c = WebsiteScanner(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=10, max_depth=2, request_pacing_ms=0),
        cancel_event=cancel_ev,
    )
    pages_c, _, stop_c, _ = scanner_c.discover("https://example.com", CrawlScope.SAME_ORIGIN)
    assert len(pages_c) == 0
    assert stop_c == ScanStopReason.USER_CANCELLED


def test_ai_optional_and_ai_test_generation(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")

    sample_pages = [
        DiscoveredPage(
            url="https://example.com/",
            normalized_url="https://example.com/",
            title="Home",
            headings=["Welcome"],
            links=[
                DiscoveredLink(
                    url="https://example.com/about",
                    normalized_url="https://example.com/about",
                    label="About",
                    source_page="https://example.com/",
                )
            ],
            candidate_elements=[
                CandidateElement(
                    page_url="https://example.com/",
                    element_type="link",
                    label="About",
                    selector="a.about",
                    target_url="https://example.com/about",
                ),
                CandidateElement(
                    page_url="https://example.com/",
                    element_type="form",
                    label="Checkout Payment",
                    selector="#checkout",
                    safety_classification="consequential",
                ),
            ],
            visited=True,
        )
    ]

    # 1. Missing API key -> deterministic fallback, clear message
    tests_no_key, ai_ok, msg = generate_scan_tests(
        sample_pages, rep, api_key=None, model="openrouter/free", use_ai=True
    )
    assert ai_ok is False
    assert "unavailable" in msg.lower()
    assert len(tests_no_key) >= 2
    assert any(t.requires_approval for t in tests_no_key)

    # 2. Valid AI JSON response -> strictly validated tests
    mock_http = MagicMock(spec=httpx.Client)
    mock_http.post.return_value = httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {
                                "tests": [
                                    {
                                        "title": "Verify About navigation",
                                        "source_page_url": "https://example.com/",
                                        "category": "navigation",
                                        "steps": [
                                            {
                                                "action": "navigate",
                                                "reasoning": "Open About page",
                                                "url": "https://example.com/about",
                                            }
                                        ],
                                        "expected_outcome": "About loads",
                                        "safety_classification": "safe",
                                        "requires_approval": False,
                                    }
                                ]
                            }
                        )
                    }
                }
            ]
        },
    )
    tests_ai, ai_ok2, msg2 = generate_scan_tests(
        sample_pages,
        rep,
        api_key="sk-or-v1-validkey123456",
        model="openrouter/free",
        http_client=mock_http,
    )
    assert ai_ok2 is True
    assert any(t.source == "ai" and t.title == "Verify About navigation" for t in tests_ai)
    # Consequential deterministic form test preserved
    assert any(t.requires_approval for t in tests_ai)

    # 3. Invalid AI response / timeout -> falls back to deterministic cleanly
    mock_http.post.side_effect = httpx.TimeoutException("timeout")
    tests_fallback, ai_ok3, msg3 = generate_scan_tests(
        sample_pages,
        rep,
        api_key="sk-or-v1-validkey123456",
        model="openrouter/free",
        http_client=mock_http,
    )
    assert ai_ok3 is False
    assert "timed out" in msg3.lower()
    assert len(tests_fallback) >= 1


def test_scan_test_execution_approval_and_reporting(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Welcome"],
            "links": [],
            "candidates": [],
        }
    }
    eng = _make_mock_scan_engine(pages_data, rep)

    tests = [
        GeneratedTestCase(
            title="Safe heading check",
            source_page_url="https://example.com/",
            steps=[ProposedAction(action=AllowedActionType.SCREENSHOT, reasoning="Capture heading")],
        ),
        GeneratedTestCase(
            title="Submit payment form",
            source_page_url="https://example.com/",
            steps=[
                ProposedAction(
                    action=AllowedActionType.CLICK,
                    reasoning="Click pay",
                    target=TargetSpec(text="Pay Now"),
                    is_consequential=True,
                )
            ],
            safety_classification="requires_approval",
            requires_approval=True,
        ),
    ]

    executor = ScanTestExecutor(
        engine=eng,
        reporter=rep,
        start_url="https://example.com/",
        scope=CrawlScope.SAME_ORIGIN,
        safety=SafetyConfig(require_approval=True),
        scan_config=ScanConfig(),
        approval_callback=lambda tc: False,
    )
    import time
    results = executor.execute_tests(tests, started_monotonic=time.monotonic())

    assert results[0].status == ScanTestStatus.VERIFIED
    assert results[1].status == ScanTestStatus.REQUIRES_APPROVAL
    assert eng.click.call_count == 0


def test_orchestrator_generates_scan_html_and_json_reports(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home <script>alert(1)</script>",
            "headings": ["Welcome"],
            "links": [{"href": "https://external.org/x", "label": "Out"}],
            "candidates": [
                {"element_type": "button", "label": "Info", "selector": "#info", "visible": True, "enabled": True}
            ],
        }
    }
    eng = _make_mock_scan_engine(pages_data, rep)
    eng.start.side_effect = lambda initial_url="about:blank": rep.start_run(initial_url)
    eng.close.side_effect = lambda keep_open=False, run_status=None, error_summary=None: rep.finalize(
        status=run_status or RunStatus.COMPLETED, error_summary=error_summary
    )

    orch = AutonomousScanOrchestrator(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=5, max_depth=1, request_pacing_ms=0),
        safety_config=SafetyConfig(require_approval=True),
        ai_config=AIConfig(openrouter_api_key=None),
        use_ai=True,
    )
    summary = orch.run("https://example.com", scope=CrawlScope.SAME_ORIGIN)

    assert summary.status == RunStatus.COMPLETED
    assert summary.ai_available is False
    assert Path(summary.report_paths["json"]).is_file()
    assert Path(summary.report_paths["html"]).is_file()

    html_text = Path(summary.report_paths["html"]).read_text(encoding="utf-8")
    assert html_text.find("Autonomous Scan Summary") != -1
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;alert" in html_text


def test_metrics_reflect_executed_steps_and_exclude_discovery_events(tmp_path):
    from qa_bot.core.models import RunRecord, StepRecord
    from qa_bot.core.status import EventType, StepStatus

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")

    # Emit multiple discovery & log/warning events; none should affect verification counts
    rep.emit_event(EventType.PAGE_DISCOVERED, "Discovered home", payload={"url": "https://example.com/"})
    rep.emit_event(EventType.PAGE_DISCOVERED, "Discovered about", payload={"url": "https://example.com/about"})
    rep.emit_event(EventType.LOG_EMITTED, "Scanning...")
    rep.record_warning("Minor notice during discovery")

    # Record actual executed steps: 2 verified, 1 failed, 1 uncertain
    rep.record_step(
        StepRecord(
            run_id=rep.run_id,
            action="navigate",
            target="https://example.com/",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
        )
    )
    rep.record_step(
        StepRecord(
            run_id=rep.run_id,
            action="screenshot",
            target="page",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.VERIFIED,
        )
    )
    rep.record_step(
        StepRecord(
            run_id=rep.run_id,
            action="click",
            target="#missing",
            status=StepStatus.FAILED,
            verification_status=VerificationStatus.FAILED,
        )
    )
    rep.record_step(
        StepRecord(
            run_id=rep.run_id,
            action="hover",
            target="#menu",
            status=StepStatus.COMPLETED,
            verification_status=VerificationStatus.UNCERTAIN,
        )
    )

    rep.record.recalculate_metrics()
    m = rep.record.summary_metrics
    assert m["total_steps"] == 4
    assert m["verifications"]["verified"] == 2
    assert m["verifications"]["failed"] == 1
    assert m["verifications"]["uncertain"] == 1
    assert m["verifications"]["not_verified"] == 0


def test_consistent_metrics_across_scan_cli_reports_show_json_and_html(tmp_path, monkeypatch):
    from qa_bot.core.models import StepRecord
    from qa_bot.core.status import EventType, StepStatus

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Welcome"],
            "links": [],
            "candidates": [
                {"element_type": "button", "label": "Inspect", "selector": "#inspect", "visible": True, "enabled": True},
            ],
        }
    }
    eng = _make_mock_scan_engine(pages_data, rep)
    eng.start.side_effect = lambda initial_url="about:blank": rep.start_run(initial_url)
    eng.close.side_effect = lambda keep_open=False, run_status=None, error_summary=None: rep.finalize(
        status=run_status or RunStatus.COMPLETED, error_summary=error_summary
    )

    orig_nav = eng.navigate.side_effect

    # Record explicit steps on navigate/screenshot/hover so step metrics are deterministic
    def nav_with_step(url, timeout=None):
        res = orig_nav(url, timeout=timeout)
        rep.record_step(
            StepRecord(
                run_id=rep.run_id,
                action="navigate",
                target=url,
                page_url=url,
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
            )
        )
        return res

    def shot_with_step(*args, **kwargs):
        label = str(kwargs.get("label") or (args[0] if args else "shot"))
        rep.record_step(
            StepRecord(
                run_id=rep.run_id,
                action="screenshot",
                target=label,
                page_url=eng._last_url,
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
            )
        )
        return ActionResult(
            action="screenshot",
            dispatched=True,
            executed=True,
            verification_status=VerificationStatus.VERIFIED,
            verification_notes="Captured",
        )

    def hover_with_step(**kwargs):
        rep.record_step(
            StepRecord(
                run_id=rep.run_id,
                action="hover",
                target=kwargs.get("selector"),
                page_url=eng._last_url,
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.UNCERTAIN,
            )
        )
        return ActionResult(
            action="hover",
            dispatched=True,
            executed=True,
            verification_status=VerificationStatus.UNCERTAIN,
            verification_notes="No visible change",
        )

    eng.navigate.side_effect = nav_with_step
    eng.capture_screenshot.side_effect = shot_with_step
    eng.hover.side_effect = hover_with_step

    monkeypatch.setattr("qa_bot.cli.scan.RunReporter", lambda **kwargs: rep)
    monkeypatch.setattr("qa_bot.cli.scan.BrowserEngine", lambda **kwargs: eng)

    runner = CliRunner()
    scan_res = runner.invoke(
        cli,
        ["--data-dir", str(paths.base_dir), "scan", "--url", "https://example.com", "--no-ai"],
    )
    assert scan_res.exit_code == 0, scan_res.output
    assert "Tests: 2 proposed | 2 executed (1 verified, 0 failed, 1 uncertain) | 0 requiring approval" in scan_res.output
    assert "Steps: 3 executed | 2 verified | 0 failed | 1 uncertain" in scan_res.output

    # JSON report must match
    json_data = json.loads(paths.get_run_report_json_path(rep.run_id).read_text(encoding="utf-8"))
    assert json_data["summary_metrics"]["total_steps"] == 3
    assert json_data["summary_metrics"]["verifications"]["verified"] == 2
    assert json_data["summary_metrics"]["verifications"]["failed"] == 0
    assert json_data["summary_metrics"]["verifications"]["uncertain"] == 1
    assert json_data["scan_data"]["reached"]["tests_proposed"] == 2
    assert json_data["scan_data"]["reached"]["tests_executed"] == 2
    assert json_data["scan_data"]["reached"]["tests_verified"] == 1
    assert json_data["scan_data"]["reached"]["tests_failed"] == 0
    assert json_data["scan_data"]["reached"]["tests_uncertain"] == 1

    # HTML report must match
    html_text = paths.get_run_report_html_path(rep.run_id).read_text(encoding="utf-8")
    assert "2 proposed | 2 executed (1 verified, 0 failed, 1 uncertain) | 0 requiring approval" in html_text

    # `qa-bot reports show` must match
    show_res = runner.invoke(cli, ["--data-dir", str(paths.base_dir), "reports", "show", rep.run_id])
    assert show_res.exit_code == 0, show_res.output
    assert "Steps:       3 executed | 2 verified | 0 failed | 1 uncertain" in show_res.output
    assert "2 proposed | 2 executed (1 verified, 0 failed, 1 uncertain) | 0 requiring approval" in show_res.output


def test_candidate_deduplication_and_cookie_consent_classification(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Welcome"],
            "links": [
                {"href": "/about", "label": "About"},
                {"href": "/about", "label": "About Us"},
            ],
            "candidates": [
                # Duplicate nav link in header and footer
                {
                    "element_type": "link",
                    "label": "About",
                    "selector": "header nav a.about-link",
                    "target_url": "/about",
                    "visible": True,
                    "enabled": True,
                },
                {
                    "element_type": "link",
                    "label": "About",
                    "selector": "footer a.about-link",
                    "target_url": "/about",
                    "visible": True,
                    "enabled": True,
                },
                # Duplicate button
                {
                    "element_type": "button",
                    "label": "Menu",
                    "selector": "header button.menu",
                    "visible": True,
                    "enabled": True,
                },
                {
                    "element_type": "button",
                    "label": "Menu",
                    "selector": "div.mobile button.menu",
                    "visible": True,
                    "enabled": True,
                },
                # Cookie consent controls
                {
                    "element_type": "button",
                    "label": "Accept All Cookies",
                    "selector": "#onetrust-accept-btn-handler",
                    "in_cookie_banner": True,
                    "visible": True,
                    "enabled": True,
                },
                {
                    "element_type": "link",
                    "label": "Cookie Preferences",
                    "selector": "#cookie-prefs",
                    "target_url": "/cookie-settings",
                    "visible": True,
                    "enabled": True,
                },
            ],
        }
    }
    eng = _make_mock_scan_engine(pages_data, rep)
    scanner = WebsiteScanner(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=1, max_depth=0, request_pacing_ms=0),
    )
    pages, _, _, _ = scanner.discover("https://example.com/", scope=CrawlScope.SAME_ORIGIN)
    assert len(pages) == 1
    cands = pages[0].candidate_elements

    # Repeated /about link and Menu button deduplicated, keeping first selector & source page
    about_cands = [c for c in cands if c.element_type == "link" and c.target_url == "https://example.com/about"]
    assert len(about_cands) == 1
    assert about_cands[0].selector == "header nav a.about-link"
    assert about_cands[0].page_url == "https://example.com/"

    menu_cands = [c for c in cands if c.element_type == "button" and c.label == "Menu"]
    assert len(menu_cands) == 1
    assert menu_cands[0].selector == "header button.menu"

    # Cookie consent controls classified separately and excluded from ordinary deterministic tests
    cookie_cands = [c for c in cands if c.safety_classification == "cookie_consent"]
    assert len(cookie_cands) == 2

    tests = generate_deterministic_tests(pages, max_tests=10)
    titles = " | ".join(t.title for t in tests)
    assert "Accept All Cookies" not in titles
    assert "Cookie Preferences" not in titles


def test_discovery_prioritizes_primary_nav_over_policy_pages_within_scope(tmp_path):
    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Home"],
            "links": [
                {"href": "/cookie-policy", "label": "Cookie Policy", "in_footer_or_banner": True},
                {"href": "/privacy-policy", "label": "Privacy Policy", "in_footer_or_banner": True},
                {"href": "/pricing", "label": "Pricing", "in_primary_nav": True},
                {"href": "/docs", "label": "Documentation", "in_primary_nav": True},
                {"href": "https://outside.org/partner", "label": "External", "in_primary_nav": True},
            ],
            "candidates": [],
        },
        "https://example.com/pricing": {
            "url": "https://example.com/pricing",
            "title": "Pricing",
            "headings": ["Pricing"],
            "links": [],
            "candidates": [],
        },
        "https://example.com/docs": {
            "url": "https://example.com/docs",
            "title": "Docs",
            "headings": ["Docs"],
            "links": [],
            "candidates": [],
        },
        "https://example.com/cookie-policy": {
            "url": "https://example.com/cookie-policy",
            "title": "Cookie Policy",
            "headings": ["Cookies"],
            "links": [],
            "candidates": [],
        },
        "https://example.com/privacy-policy": {
            "url": "https://example.com/privacy-policy",
            "title": "Privacy Policy",
            "headings": ["Privacy"],
            "links": [],
            "candidates": [],
        },
    }
    eng = _make_mock_scan_engine(pages_data, rep)
    scanner = WebsiteScanner(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=3, max_depth=1, request_pacing_ms=0),
    )
    pages, oos, stop_reason, _ = scanner.discover("https://example.com/", scope=CrawlScope.SAME_ORIGIN)

    assert stop_reason == ScanStopReason.MAX_PAGES_REACHED
    visited_urls = [p.normalized_url for p in pages]
    assert visited_urls == [
        "https://example.com/",
        "https://example.com/pricing",
        "https://example.com/docs",
    ]
    assert any(l.url == "https://outside.org/partner" for l in oos)


def test_single_page_navigation_timeout_recovers_and_discovers_next_page(tmp_path):
    from qa_bot.core.models import StepRecord
    from qa_bot.core.status import FailureCategory, StepStatus

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Home"],
            "links": [
                {"href": "/slow", "label": "Slow Page", "in_primary_nav": True},
                {"href": "/fast", "label": "Fast Page", "in_primary_nav": True},
            ],
            "candidates": [],
        },
        "https://example.com/fast": {
            "url": "https://example.com/fast",
            "title": "Fast",
            "headings": ["Fast"],
            "links": [],
            "candidates": [],
        },
    }
    eng = _make_mock_scan_engine(pages_data, rep)
    orig_nav = eng.navigate.side_effect

    def nav_with_slow_timeout(url, timeout=None):
        if url == "https://example.com/slow":
            rep.record_step(
                StepRecord(
                    run_id=rep.run_id,
                    action="navigate",
                    target=url,
                    page_url=url,
                    status=StepStatus.FAILED,
                    verification_status=VerificationStatus.FAILED,
                    error_message="CDP command 'Page.navigate' timed out after 20.0s.",
                )
            )
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="Navigation command timed out.",
                error_message="CDP command 'Page.navigate' timed out after 20.0s.",
                failure_category=FailureCategory.NAVIGATION_ERROR,
            )
        res = orig_nav(url, timeout=timeout)
        rep.record_step(
            StepRecord(
                run_id=rep.run_id,
                action="navigate",
                target=url,
                page_url=url,
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
            )
        )
        return res

    eng.navigate.side_effect = nav_with_slow_timeout
    eng.recover_session.return_value = True

    scanner = WebsiteScanner(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=5, max_depth=1, request_pacing_ms=0),
    )
    pages, _, stop_reason, _ = scanner.discover("https://example.com/", scope=CrawlScope.SAME_ORIGIN)

    assert stop_reason == ScanStopReason.COMPLETED_DISCOVERY
    assert len(pages) == 3
    assert [p.normalized_url for p in pages] == [
        "https://example.com/",
        "https://example.com/slow",
        "https://example.com/fast",
    ]
    assert pages[0].visited is True
    assert pages[1].visited is False
    assert "timed out" in (pages[1].error or "").lower()
    assert pages[2].visited is True
    assert eng.recover_session.call_count == 1
    rep.record.recalculate_metrics()
    assert rep.record.summary_metrics["total_steps"] == 3
    assert rep.record.summary_metrics["verifications"]["verified"] == 2
    assert rep.record.summary_metrics["verifications"]["failed"] == 1


def test_unrecoverable_cdp_failure_aborts_scan_skips_tests_and_preserves_reports(tmp_path):
    from qa_bot.core.models import StepRecord
    from qa_bot.core.status import FailureCategory, StepStatus

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)

    # Create a pre-existing screenshot file to verify preservation
    shot_file = paths.get_run_screenshots_dir(rep.run_id) / "step_001_nav.png"
    shot_file.parent.mkdir(parents=True, exist_ok=True)
    shot_file.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Home"],
            "links": [
                {"href": "/broken", "label": "Broken", "in_primary_nav": True},
                {"href": "/never-visited", "label": "Never", "in_primary_nav": True},
            ],
            "candidates": [],
        }
    }
    eng = _make_mock_scan_engine(pages_data, rep)
    orig_nav = eng.navigate.side_effect

    def nav_with_fatal(url, timeout=None):
        if url == "https://example.com/broken":
            eng.is_connected = False
            rep.record_step(
                StepRecord(
                    run_id=rep.run_id,
                    action="navigate",
                    target=url,
                    page_url=url,
                    status=StepStatus.FAILED,
                    verification_status=VerificationStatus.FAILED,
                    error_message="CDP WebSocket connection closed.",
                )
            )
            return ActionResult(
                action="navigate",
                dispatched=True,
                executed=False,
                verification_status=VerificationStatus.FAILED,
                verification_notes="CDP connection lost during navigation.",
                error_message="CDP WebSocket connection closed.",
                failure_category=FailureCategory.BROWSER_ENGINE_FAILURE,
            )
        res = orig_nav(url, timeout=timeout)
        rep.register_screenshot(shot_file, label="navigation", step_id="step_001", page_url=url)
        rep.record_step(
            StepRecord(
                run_id=rep.run_id,
                action="navigate",
                target=url,
                page_url=url,
                status=StepStatus.COMPLETED,
                verification_status=VerificationStatus.VERIFIED,
            )
        )
        return res

    eng.is_connected = True
    eng.navigate.side_effect = nav_with_fatal
    eng.recover_session.return_value = False
    eng.start.side_effect = lambda initial_url="about:blank": rep.start_run(initial_url)
    eng.close.side_effect = lambda keep_open=False, run_status=None, error_summary=None: rep.finalize(
        status=run_status or RunStatus.COMPLETED, error_summary=error_summary
    )

    orch = AutonomousScanOrchestrator(
        engine=eng,
        reporter=rep,
        scan_config=ScanConfig(max_pages=5, max_depth=1, request_pacing_ms=0),
        safety_config=SafetyConfig(require_approval=True),
        ai_config=AIConfig(openrouter_api_key=None),
        use_ai=False,
        execute_tests=True,
    )
    summary = orch.run("https://example.com/", scope=CrawlScope.SAME_ORIGIN)

    assert summary.status == RunStatus.FAILED
    assert summary.stop_reason == ScanStopReason.FATAL_ERROR
    # /never-visited was not attempted after fatal CDP failure
    assert [p.normalized_url for p in summary.discovered_pages] == [
        "https://example.com/",
        "https://example.com/broken",
    ]
    assert summary.reached["pages_visited"] == 1
    # Generated tests must NOT be executed after fatal browser failure
    assert summary.reached["tests_executed"] == 0
    assert all(tr.status == ScanTestStatus.NOT_EXECUTED for tr in summary.test_results)
    # Reports and screenshots preserved
    assert Path(summary.report_paths["json"]).is_file()
    assert Path(summary.report_paths["html"]).is_file()
    assert len(rep.record.screenshots) == 1
    assert eng.close.called


def test_runtime_evaluate_timeout_in_discovery_and_engine_navigate_and_cleanup(tmp_path):
    from qa_bot.browser.cdp_client import CDPClient
    from qa_bot.browser.engine import BrowserEngine
    from qa_bot.browser.exceptions import CDPTimeoutError
    from qa_bot.config.settings import BrowserConfig

    paths = AppPaths(base_dir=tmp_path / "qa_data")
    paths.ensure_directories()
    rep = RunReporter(paths=paths, emit_terminal=False)
    rep.start_run("https://example.com/")

    # 1. Verify BrowserEngine._navigate_impl handles Runtime.evaluate timeout in before_state cleanly
    #    and close() skips final_state screenshot on RunStatus.FAILED while terminating process & finalizing.
    engine = BrowserEngine(paths=paths, config=BrowserConfig(default_timeout_seconds=1.0), reporter=rep)
    mock_client = MagicMock(spec=CDPClient)
    mock_client.is_connected = True

    def fake_send(method, params=None, timeout=None):
        if method == "Runtime.evaluate":
            raise CDPTimeoutError("CDP command 'Runtime.evaluate' timed out.")
        if method == "Page.navigate":
            raise CDPTimeoutError("CDP command 'Page.navigate' timed out after 1.0s.")
        return {}

    mock_client.send_command.side_effect = fake_send
    engine._client = mock_client
    engine._process_manager = MagicMock()

    res = engine.navigate("https://example.com/slow", timeout=1.0)
    assert res.verification_status == VerificationStatus.FAILED
    assert "timed out" in (res.error_message or "").lower()
    # Best-effort Page.stopLoading was issued after Page.navigate timeout
    sent_methods = [call.args[0] for call in mock_client.send_command.call_args_list]
    assert "Page.stopLoading" in sent_methods

    # Verify close() does NOT attempt final_state screenshot when FAILED/unhealthy, closes client, terminates process, and finalizes
    engine.capture_screenshot = MagicMock()
    engine.close(keep_open=False, run_status=RunStatus.FAILED, error_summary="Timed out")
    assert engine.capture_screenshot.call_count == 0
    assert mock_client.close.call_count == 1
    assert engine._process_manager.terminate.call_count == 1
    assert rep.record.status == RunStatus.FAILED
    assert Path(rep.record.report_paths["json"]).is_file()
    assert Path(rep.record.report_paths["html"]).is_file()

    # 2. Verify WebsiteScanner.discover handles Runtime.evaluate timeout during DOM extraction
    rep2 = RunReporter(paths=paths, emit_terminal=False)
    pages_data = {
        "https://example.com/": {
            "url": "https://example.com/",
            "title": "Home",
            "headings": ["Home"],
            "links": [],
            "candidates": [],
        }
    }
    eng2 = _make_mock_scan_engine(pages_data, rep2)
    eng2._evaluate.side_effect = CDPTimeoutError("CDP command 'Runtime.evaluate' timed out after 30.0s.")
    eng2.recover_session.return_value = False
    scanner = WebsiteScanner(
        engine=eng2,
        reporter=rep2,
        scan_config=ScanConfig(max_pages=3, max_depth=1, request_pacing_ms=0),
    )
    pages, _, stop_reason, _ = scanner.discover("https://example.com/", scope=CrawlScope.SAME_ORIGIN)
    assert stop_reason == ScanStopReason.FATAL_ERROR
    assert len(pages) == 1
    assert "DOM inspection failed" in (pages[0].error or "")
