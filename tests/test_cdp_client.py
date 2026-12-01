"""Unit tests for the direct CDP WebSocket client (no real browser required)."""

import json
import threading
import time
from unittest.mock import MagicMock, patch

import pytest
import websocket

from qa_bot.browser.cdp_client import CDPClient, discover_targets, validate_local_ws_url
from qa_bot.browser.exceptions import (
    CDPConnectionError,
    CDPProtocolError,
    CDPTimeoutError,
)


def test_validate_local_ws_url():
    validate_local_ws_url("ws://127.0.0.1:9222/devtools/page/123")
    validate_local_ws_url("ws://localhost:9222/devtools/browser/abc")

    with pytest.raises(CDPConnectionError):
        validate_local_ws_url("ws://example.com:9222/devtools/page/123")

    with pytest.raises(CDPConnectionError):
        validate_local_ws_url("http://127.0.0.1:9222/json")


def test_cdp_connection_failure():
    client = CDPClient("ws://127.0.0.1:59999/devtools/page/nonexistent")
    with patch("qa_bot.browser.cdp_client.websocket.create_connection", side_effect=OSError("Connection refused")):
        with pytest.raises(CDPConnectionError, match="Failed to connect"):
            client.connect(timeout=1.0)


def test_cdp_command_response_matching_and_out_of_order():
    client = CDPClient("ws://127.0.0.1:9222/devtools/page/1", default_timeout=2.0)

    sent_payloads = []
    recv_queue = []
    recv_event = threading.Event()

    mock_ws = MagicMock()

    def fake_send(msg):
        sent_payloads.append(json.loads(msg))

    def fake_recv():
        while not client._closed:
            if recv_queue:
                return recv_queue.pop(0)
            recv_event.wait(timeout=0.05)
            recv_event.clear()
        raise websocket.WebSocketConnectionClosedException("closed")

    mock_ws.send.side_effect = fake_send
    mock_ws.recv.side_effect = fake_recv

    with patch("qa_bot.browser.cdp_client.websocket.create_connection", return_value=mock_ws):
        client.connect()
        try:
            results = {}

            def run_cmd(key, method):
                results[key] = client.send_command(method)

            t1 = threading.Thread(target=run_cmd, args=("a", "Page.enable"))
            t2 = threading.Thread(target=run_cmd, args=("b", "DOM.getDocument"))
            t1.start()
            t2.start()

            # Wait for both commands to be sent
            deadline = time.monotonic() + 2.0
            while len(sent_payloads) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)

            assert len(sent_payloads) == 2
            id1 = sent_payloads[0]["id"]
            id2 = sent_payloads[1]["id"]

            # Respond out-of-order: id2 first, then malformed JSON, then id1
            recv_queue.append(json.dumps({"id": id2, "result": {"root": {"nodeId": 1}}}))
            recv_queue.append("{not valid json")
            recv_queue.append(json.dumps({"id": id1, "result": {"enabled": True}}))
            recv_event.set()

            t1.join(timeout=2.0)
            t2.join(timeout=2.0)

            assert results["a"] == {"enabled": True}
            assert results["b"] == {"root": {"nodeId": 1}}
        finally:
            client.close()


def test_cdp_protocol_error_and_timeout():
    client = CDPClient("ws://127.0.0.1:9222/devtools/page/1", default_timeout=0.2)
    mock_ws = MagicMock()
    recv_queue = []

    def fake_send(msg):
        data = json.loads(msg)
        if data["method"] == "Bad.method":
            recv_queue.append(json.dumps({"id": data["id"], "error": {"code": -32601, "message": "Not found"}}))

    def fake_recv():
        if recv_queue:
            return recv_queue.pop(0)
        time.sleep(0.02)
        raise websocket.WebSocketTimeoutException()

    mock_ws.send.side_effect = fake_send
    mock_ws.recv.side_effect = fake_recv

    with patch("qa_bot.browser.cdp_client.websocket.create_connection", return_value=mock_ws):
        client.connect()
        try:
            with pytest.raises(CDPProtocolError, match="Not found"):
                client.send_command("Bad.method")

            with pytest.raises(CDPTimeoutError, match="timed out"):
                client.send_command("Slow.method", timeout=0.15)
        finally:
            client.close()


def test_cdp_async_events_and_cancellation():
    client = CDPClient("ws://127.0.0.1:9222/devtools/page/1", default_timeout=2.0)
    mock_ws = MagicMock()
    recv_queue = [
        json.dumps({"method": "Page.loadEventFired", "params": {"timestamp": 123.45}}),
    ]

    def fake_recv():
        if recv_queue:
            return recv_queue.pop(0)
        time.sleep(0.02)
        raise websocket.WebSocketTimeoutException()

    mock_ws.recv.side_effect = fake_recv

    received_callbacks = []
    client.on_event("Page.loadEventFired", lambda m, p: received_callbacks.append((m, p)))

    with patch("qa_bot.browser.cdp_client.websocket.create_connection", return_value=mock_ws):
        client.connect()
        params = client.wait_for_event("Page.loadEventFired", timeout=1.5)
        assert params == {"timestamp": 123.45}
        assert len(received_callbacks) == 1

        # Test cancellation aborts in-flight command
        def close_soon():
            time.sleep(0.05)
            client.close()

        threading.Thread(target=close_soon, daemon=True).start()
        with pytest.raises(CDPConnectionError):
            client.send_command("Page.reload", timeout=5.0)


def test_discover_targets_parses_json_list():
    fake_list = [
        {
            "id": "T1",
            "type": "page",
            "title": "Example",
            "url": "https://example.com",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/T1",
        }
    ]
    with patch("qa_bot.browser.cdp_client.fetch_cdp_json", return_value=fake_list):
        targets = discover_targets(9222)
        assert len(targets) == 1
        assert targets[0].target_id == "T1"
        assert targets[0].target_type == "page"
