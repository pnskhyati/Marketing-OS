"""Injectable JSON generator for the lead agents.

A generator is `async (prompt, schema, system_instruction, *, thinking_level=None) -> dict`.
Tests inject a fake. The default implementation uses google-genai, imported lazily; when no model
credentials are configured it raises ModelUnavailable (HTTP 503) instead of returning anything made up.
"""
from __future__ import annotations

import json
import os
from typing import Any, Protocol

from app.config import load_settings


class ModelUnavailable(Exception):
    """No model credentials / SDK configured (maps to HTTP 503)."""


class ModelFailure(Exception):
    """The model call failed or returned unusable output (maps to HTTP 502)."""


class JsonGenerator(Protocol):
    async def __call__(
        self, prompt: str, schema: dict, system_instruction: str, *, thinking_level: str | None = None
    ) -> dict: ...


def _strip_json(raw: str) -> str:
    t = raw.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t[3:]
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


def default_generator() -> JsonGenerator:
    s = load_settings()
    if not (s.gemini_api_key or s.vertex_api_key or s.project):
        raise ModelUnavailable("No Gemini/Vertex credentials configured for the AI service")
    try:
        from google import genai  # lazy: only needed when a real model call is made
        from google.genai import types
    except ImportError as err:  # pragma: no cover - depends on environment
        raise ModelUnavailable(f"google-genai is not installed: {err}") from err

    use_gemini_api = os.environ.get("GEMINI_USE_GEMINI_API") == "true" and bool(s.gemini_api_key)
    if use_gemini_api or (s.gemini_api_key and not s.project and not s.vertex_api_key):
        client = genai.Client(api_key=s.gemini_api_key)
    elif s.project:
        client = genai.Client(vertexai=True, project=s.project, location=s.location)
    else:
        client = genai.Client(vertexai=True, api_key=s.vertex_api_key)
    model = os.environ.get("VERTEX_TEXT_MODEL", "gemini-3-flash-preview")

    async def generate(prompt: str, schema: dict, system_instruction: str, *, thinking_level: str | None = None) -> dict:
        cfg: dict[str, Any] = {
            "system_instruction": system_instruction,
            "response_mime_type": "application/json",
            "response_schema": schema,
        }
        if thinking_level:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)
        try:
            res = await client.aio.models.generate_content(
                model=model, contents=prompt, config=types.GenerateContentConfig(**cfg)
            )
            data = json.loads(_strip_json(res.text or ""))
        except Exception as err:  # noqa: BLE001 - any SDK/parse failure is an upstream failure
            raise ModelFailure(f"Model call failed: {err}") from err
        if not isinstance(data, dict):
            raise ModelFailure("Model returned JSON that is not an object")
        return data

    return generate
