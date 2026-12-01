"""Autonomous Website Scanning (Phase 5) for QA Bot."""

from qa_bot.scan.discovery import WebsiteScanner
from qa_bot.scan.models import (
    CandidateElement,
    CrawlScope,
    DiscoveredLink,
    DiscoveredPage,
    GeneratedTestCase,
    ScanStopReason,
    ScanSummary,
    ScanTestResult,
    ScanTestStatus,
)
from qa_bot.scan.runner import AutonomousScanOrchestrator, ScanTestExecutor
from qa_bot.scan.test_generator import generate_deterministic_tests, generate_scan_tests
from qa_bot.scan.url_utils import is_same_origin, normalize_url, validate_crawl_target

__all__ = [
    "AutonomousScanOrchestrator",
    "CandidateElement",
    "CrawlScope",
    "DiscoveredLink",
    "DiscoveredPage",
    "GeneratedTestCase",
    "ScanStopReason",
    "ScanSummary",
    "ScanTestExecutor",
    "ScanTestResult",
    "ScanTestStatus",
    "WebsiteScanner",
    "generate_deterministic_tests",
    "generate_scan_tests",
    "is_same_origin",
    "normalize_url",
    "validate_crawl_target",
]
