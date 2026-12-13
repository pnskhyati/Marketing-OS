"""Shared-secret auth between the Node backend and this service."""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException

from .config import load_settings


def require_service_key(x_ai_service_key: str | None = Header(default=None)) -> None:
    expected = load_settings().service_key
    if not expected:
        raise HTTPException(status_code=503, detail="AI service key is not configured")
    if not x_ai_service_key or not hmac.compare_digest(x_ai_service_key, expected):
        raise HTTPException(status_code=401, detail="Invalid service key")
