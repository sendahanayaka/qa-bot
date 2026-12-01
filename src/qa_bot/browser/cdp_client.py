"""Direct Chrome DevTools Protocol (CDP) WebSocket client.

Handles low-level WebSocket transport, command ID matching, timeouts,
asynchronous event buffering/dispatch, and clean cancellation.
"""

from collections import deque
from dataclasses import dataclass, field
import itertools
import json
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional
from urllib.parse import urlparse

import websocket

from qa_bot.browser.exceptions import (
    CDPConnectionError,
    CDPProtocolError,
    CDPTimeoutError,
)
from qa_bot.browser.launcher import fetch_cdp_json
from qa_bot.browser.models import BrowserTarget
from qa_bot.logging.setup import get_logger

logger = get_logger("browser.cdp")

EventCallback = Callable[[str, Dict[str, Any]], None]


def validate_local_ws_url(ws_url: str) -> None:
    """Ensure CDP WebSocket connections are strictly local (localhost / 127.0.0.1)."""
    parsed = urlparse(ws_url)
    if parsed.scheme not in ("ws", "wss"):
        raise CDPConnectionError(f"Invalid WebSocket URL scheme: {ws_url}")
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise CDPConnectionError(
            f"Refusing non-local CDP WebSocket connection to '{parsed.hostname}'. "
            "Only local debugging endpoints are permitted."
        )


def discover_targets(port: int, timeout: float = 2.0) -> List[BrowserTarget]:
    """Query the local CDP /json/list endpoint to discover open tabs and targets."""
    raw_list = fetch_cdp_json(port, endpoint="/json/list", timeout=timeout)
    if not isinstance(raw_list, list):
        raise CDPProtocolError("Expected list from CDP /json/list endpoint.")

    targets: List[BrowserTarget] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        targets.append(
            BrowserTarget(
                target_id=str(item.get("id", "")),
                target_type=str(item.get("type", "unknown")),
                title=str(item.get("title", "")),
                url=str(item.get("url", "")),
                ws_url=item.get("webSocketDebuggerUrl"),
            )
        )
    return targets


@dataclass
class _PendingCommand:
    event: threading.Event = field(default_factory=threading.Event)
    response: Optional[Dict[str, Any]] = None
    error: Optional[Exception] = None


class CDPClient:
    """Thread-safe direct CDP client over WebSocket."""

    def __init__(self, ws_url: str, default_timeout: float = 30.0) -> None:
        validate_local_ws_url(ws_url)
        self.ws_url = ws_url
        self.default_timeout = default_timeout

        self._ws: Optional[websocket.WebSocket] = None
        self._id_counter = itertools.count(1)
        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._pending: Dict[int, _PendingCommand] = {}
        self._event_buffer: Deque[Dict[str, Any]] = deque(maxlen=500)
        self._event_callbacks: Dict[str, List[EventCallback]] = {}
        self._event_condition = threading.Condition()

        self._reader_thread: Optional[threading.Thread] = None
        self._closed = False
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected and not self._closed

    def connect(self, timeout: float = 10.0) -> None:
        """Open the WebSocket connection and start the background receiver thread."""
        if self._connected:
            return
        try:
            self._ws = websocket.create_connection(
                self.ws_url,
                timeout=timeout,
                enable_multithread=True,
            )
            # Use a short recv timeout so the reader thread can check _closed cleanly
            self._ws.settimeout(0.5)
        except Exception as exc:
            raise CDPConnectionError(f"Failed to connect to CDP WebSocket '{self.ws_url}': {exc}") from exc

        self._closed = False
        self._connected = True
        self._reader_thread = threading.Thread(
            target=self._receive_loop,
            name="qa-bot-cdp-reader",
            daemon=True,
        )
        self._reader_thread.start()
        logger.debug("Connected to CDP WebSocket: %s", self.ws_url)

    def send_command(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Send a CDP command and wait for its matching response."""
        if not self.is_connected or self._ws is None:
            raise CDPConnectionError("CDP client is not connected.")

        cmd_id = next(self._id_counter)
        pending = _PendingCommand()
        with self._state_lock:
            self._pending[cmd_id] = pending

        payload = {
            "id": cmd_id,
            "method": method,
            "params": params or {},
        }

        try:
            raw_msg = json.dumps(payload)
            with self._send_lock:
                self._ws.send(raw_msg)
        except Exception as exc:
            with self._state_lock:
                self._pending.pop(cmd_id, None)
            raise CDPConnectionError(f"Failed to send CDP command '{method}': {exc}") from exc

        effective_timeout = self.default_timeout if timeout is None else timeout
        if effective_timeout <= 0:
            with self._state_lock:
                self._pending.pop(cmd_id, None)
            raise CDPTimeoutError(
                f"CDP command '{method}' (id={cmd_id}) timed out after {effective_timeout}s."
            )

        try:
            signaled = pending.event.wait(timeout=effective_timeout)
            if not signaled:
                raise CDPTimeoutError(
                    f"CDP command '{method}' (id={cmd_id}) timed out after {effective_timeout}s."
                )
        finally:
            with self._state_lock:
                self._pending.pop(cmd_id, None)

        if pending.error is not None:
            raise pending.error

        response = pending.response or {}
        if "error" in response:
            err_obj = response["error"]
            code = err_obj.get("code") if isinstance(err_obj, dict) else None
            msg = err_obj.get("message", str(err_obj)) if isinstance(err_obj, dict) else str(err_obj)
            raise CDPProtocolError(f"CDP error in '{method}': {msg}", code=code, method=method)

        result = response.get("result")
        return result if isinstance(result, dict) else {}

    def on_event(self, method: str, callback: EventCallback) -> None:
        """Register a callback for a specific CDP event method (e.g. 'Page.loadEventFired')."""
        with self._state_lock:
            self._event_callbacks.setdefault(method, []).append(callback)

    def clear_events(self) -> None:
        """Clear buffered asynchronous events."""
        with self._event_condition:
            self._event_buffer.clear()

    def wait_for_event(
        self,
        method: str,
        timeout: float = 10.0,
        predicate: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> Dict[str, Any]:
        """Wait for a matching asynchronous CDP event from the buffer or incoming stream."""
        deadline = time.monotonic() + timeout
        with self._event_condition:
            while True:
                for idx, evt in enumerate(self._event_buffer):
                    if evt.get("method") == method:
                        params = evt.get("params") or {}
                        if predicate is None or predicate(params):
                            del self._event_buffer[idx]
                            return params

                if self._closed or not self._connected:
                    raise CDPConnectionError(f"CDP connection closed while waiting for event '{method}'.")

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CDPTimeoutError(f"Timed out after {timeout}s waiting for CDP event '{method}'.")

                self._event_condition.wait(timeout=min(remaining, 0.25))

    def _receive_loop(self) -> None:
        """Background thread reading JSON frames from the WebSocket."""
        while not self._closed and self._ws is not None:
            try:
                raw = self._ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except (websocket.WebSocketConnectionClosedException, OSError) as exc:
                if not self._closed:
                    logger.debug("CDP WebSocket disconnected: %s", exc)
                    self._abort_pending(CDPConnectionError(f"CDP WebSocket connection closed: {exc}"))
                break
            except Exception as exc:
                if not self._closed:
                    self._abort_pending(CDPConnectionError(f"Unexpected WebSocket error: {exc}"))
                break

            if not raw:
                continue

            try:
                message = json.loads(raw)
            except json.JSONDecodeError as exc:
                logger.warning("Received malformed JSON from CDP: %s", exc)
                continue

            if not isinstance(message, dict):
                logger.warning("Received non-object JSON message from CDP: %r", message)
                continue

            if "id" in message:
                cmd_id = message["id"]
                with self._state_lock:
                    pending = self._pending.pop(cmd_id, None)
                if pending is not None:
                    pending.response = message
                    pending.event.set()
            elif "method" in message:
                method = str(message["method"])
                params = message.get("params") or {}
                with self._event_condition:
                    self._event_buffer.append({"method": method, "params": params})
                    self._event_condition.notify_all()
                callbacks = list(self._event_callbacks.get(method, []))
                for cb in callbacks:
                    try:
                        cb(method, params)
                    except Exception as exc:
                        logger.warning("Error in CDP event callback for '%s': %s", method, exc)

        self._connected = False
        with self._event_condition:
            self._event_condition.notify_all()

    def _abort_pending(self, error: Exception) -> None:
        """Fail all in-flight commands immediately on disconnect or cancellation."""
        with self._state_lock:
            pending_items = list(self._pending.values())
            self._pending.clear()
        for pending in pending_items:
            pending.error = error
            pending.event.set()

    def close(self) -> None:
        """Close the WebSocket connection, abort pending commands, and stop reader thread."""
        self._closed = True
        self._connected = False
        self._abort_pending(CDPConnectionError("CDP client closed."))
        with self._event_condition:
            self._event_condition.notify_all()

        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None

        if self._reader_thread is not None and self._reader_thread.is_alive():
            if threading.current_thread() is not self._reader_thread:
                self._reader_thread.join(timeout=2.0)
        self._reader_thread = None

    def __enter__(self) -> "CDPClient":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
