"""Lightweight token authentication helpers for sensitive/mutating FastAPI endpoints."""

from __future__ import annotations

import hmac
import os
from typing import Optional

from fastapi import Header, HTTPException, Query, WebSocket, status


def get_configured_api_token() -> Optional[str]:
    """Return configured QA_BOT_API_TOKEN if set, else None."""
    token = os.environ.get("QA_BOT_API_TOKEN", "").strip()
    return token or None


def _tokens_match(provided: Optional[str], expected: str) -> bool:
    if not provided:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


async def require_api_auth(authorization: Optional[str] = Header(default=None)) -> None:
    """Enforce Bearer token auth when QA_BOT_API_TOKEN is configured."""
    expected = get_configured_api_token()
    if not expected:
        return

    provided: Optional[str] = None
    if authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()

    if not _tokens_match(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API bearer token.",
        )


async def verify_ws_auth(websocket: WebSocket, token: Optional[str] = Query(default=None)) -> bool:
    """Validate WebSocket token query/header when QA_BOT_API_TOKEN is configured."""
    expected = get_configured_api_token()
    if not expected:
        return True

    auth_hdr = websocket.headers.get("authorization")
    hdr_token = auth_hdr[7:].strip() if auth_hdr and auth_hdr.lower().startswith("bearer ") else None
    if _tokens_match(token or hdr_token, expected):
        return True
    await websocket.close(code=1008, reason="Unauthorized")
    return False
