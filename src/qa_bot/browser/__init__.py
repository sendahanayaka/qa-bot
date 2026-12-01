"""Direct CDP-over-WebSocket browser automation engine for QA Bot."""

from qa_bot.browser.cdp_client import CDPClient, discover_targets
from qa_bot.browser.discovery import BrowserExecutable, detect_installed_browsers, resolve_browser_executable
from qa_bot.browser.engine import BrowserEngine
from qa_bot.browser.exceptions import (
    BrowserError,
    BrowserLaunchError,
    BrowserNotFoundError,
    BrowserStartupTimeoutError,
    CDPConnectionError,
    CDPProtocolError,
    CDPTimeoutError,
    ElementNotFoundError,
    ElementNotInteractableError,
)
from qa_bot.browser.launcher import BrowserLaunchOptions, BrowserProcessManager, BrowserSessionInfo
from qa_bot.browser.models import (
    ActionResult,
    BoundingBox,
    BrowserTarget,
    DOMSnapshot,
    ElementInfo,
    ScreenshotResult,
)

__all__ = [
    "ActionResult",
    "BoundingBox",
    "BrowserEngine",
    "BrowserError",
    "BrowserExecutable",
    "BrowserLaunchError",
    "BrowserLaunchOptions",
    "BrowserNotFoundError",
    "BrowserProcessManager",
    "BrowserSessionInfo",
    "BrowserStartupTimeoutError",
    "BrowserTarget",
    "CDPClient",
    "CDPConnectionError",
    "CDPProtocolError",
    "CDPTimeoutError",
    "DOMSnapshot",
    "ElementInfo",
    "ElementNotFoundError",
    "ElementNotInteractableError",
    "ScreenshotResult",
    "detect_installed_browsers",
    "discover_targets",
    "resolve_browser_executable",
]
