"""Exceptions for the QA Bot direct CDP browser engine."""


class BrowserError(Exception):
    """Base exception for all browser engine errors."""


class BrowserNotFoundError(BrowserError):
    """Raised when a requested Chrome or Edge executable cannot be located."""


class BrowserLaunchError(BrowserError):
    """Raised when launching or initializing the browser process fails."""


class BrowserStartupTimeoutError(BrowserLaunchError):
    """Raised when the browser does not expose its CDP endpoint within timeout."""


class CDPConnectionError(BrowserError):
    """Raised when connecting to or communicating over the CDP WebSocket fails."""


class CDPProtocolError(BrowserError):
    """Raised when CDP returns a protocol-level error or malformed response."""

    def __init__(self, message: str, code: int | None = None, method: str | None = None) -> None:
        self.code = code
        self.method = method
        super().__init__(message)


class CDPTimeoutError(BrowserError):
    """Raised when a CDP command or page observation times out."""


class ElementNotFoundError(BrowserError):
    """Raised when a target element cannot be located on the page."""


class ElementNotInteractableError(BrowserError):
    """Raised when an element is hidden, disabled, or otherwise not interactable."""
