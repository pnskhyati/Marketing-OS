"""Environment-driven settings. Read once, never from request data."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _env(*names: str, default: str = "") -> str:
    for n in names:
        v = os.environ.get(n)
        if v:
            return v
    return default


@dataclass(frozen=True)
class Settings:
    service_key: str
    env: str
    project: str
    location: str
    gemini_api_key: str
    vertex_api_key: str


def load_settings() -> Settings:
    return Settings(
        service_key=os.environ.get("AI_SERVICE_KEY", ""),
        env=os.environ.get("AI_SERVICE_ENV", "development"),
        project=_env("VERTEX_PROJECT_ID", "GOOGLE_CLOUD_PROJECT"),
        location=_env("VERTEX_LOCATION", "GOOGLE_CLOUD_LOCATION", default="us-central1"),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", ""),
        vertex_api_key=os.environ.get("VERTEX_API_KEY", ""),
    )
