"""Embedding / JSON-generation backend with a swappable implementation.

Everything degrades the way backend/knowledge/embeddings.js does: when embeddings are unavailable the
retriever uses BM25 only. Tests inject a fake backend with `set_backend`.
"""
from __future__ import annotations

import asyncio
import math
import os
import re
import time
from collections import OrderedDict
from typing import Any, Protocol

from ..config import load_settings

EMBEDDING_MODEL = os.environ.get("VERTEX_EMBEDDING_MODEL", "text-embedding-005")
BATCH_SIZE = 16
MAX_INPUT_CHARS = 6000
FAILURES_TO_TRIP = 3
COOLDOWN_S = 60.0
QUERY_CACHE_MAX = 300
_TRANSIENT = re.compile(r"429|RESOURCE_EXHAUSTED|503|UNAVAILABLE|DEADLINE_EXCEEDED|ECONNRESET|ETIMEDOUT|fetch failed", re.I)


class ModelUnavailable(RuntimeError):
    """Credentials missing or the model refused/failed. Routes map this to 503 (never a fake result)."""


class Backend(Protocol):
    def available(self) -> bool: ...
    async def embed(self, texts: list[str], task_type: str) -> list[list[float]]: ...
    async def generate_json(self, prompt: str, schema: dict[str, Any], system: str) -> Any: ...


def cosine(a: list[float], b: list[float]) -> float:
    dot = na = nb = 0.0
    for i in range(min(len(a), len(b))):
        dot += a[i] * b[i]
        na += a[i] * a[i]
        nb += b[i] * b[i]
    return dot / math.sqrt(na * nb) if na and nb else 0.0


class GenAIBackend:
    """Default backend: google-genai against Vertex (project) or the Gemini API key, from env settings."""

    def __init__(self) -> None:
        self._client: Any = None
        self._unavailable_until = 0.0
        self._failures = 0
        self.last_error: str | None = None

    def available(self) -> bool:
        if os.environ.get("RAG_DISABLE_EMBEDDINGS") == "true":
            return False
        return time.monotonic() >= self._unavailable_until

    def _get_client(self) -> Any:
        if self._client:
            return self._client
        s = load_settings()
        try:
            from google import genai

            if s.project:
                self._client = genai.Client(vertexai=True, project=s.project, location=s.location)
            elif s.vertex_api_key or s.gemini_api_key:
                self._client = genai.Client(api_key=s.vertex_api_key or s.gemini_api_key)
            else:
                raise ModelUnavailable("No Vertex project or Gemini API key configured")
        except ModelUnavailable as err:
            self.last_error = str(err)
            self._unavailable_until = time.monotonic() + 300
            raise
        return self._client

    def _failure(self, err: Exception) -> None:
        self.last_error = str(err)
        self._failures += 1
        if self._failures >= FAILURES_TO_TRIP:
            self._unavailable_until = time.monotonic() + COOLDOWN_S

    async def _retry(self, fn, delays=(1.5, 4.0, 10.0)):
        for attempt in range(len(delays) + 1):
            try:
                return await asyncio.to_thread(fn)
            except Exception as err:  # noqa: BLE001
                if attempt >= len(delays) or not _TRANSIENT.search(str(err)):
                    raise
                await asyncio.sleep(delays[attempt])

    async def embed(self, texts: list[str], task_type: str) -> list[list[float]]:
        if not texts:
            return []
        if not self.available():
            raise ModelUnavailable(self.last_error or "Embeddings temporarily unavailable")
        client = self._get_client()
        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH_SIZE):
            batch = [str(t)[:MAX_INPUT_CHARS] for t in texts[i : i + BATCH_SIZE]]
            try:
                res = await self._retry(
                    lambda b=batch: client.models.embed_content(model=EMBEDDING_MODEL, contents=b, config={"task_type": task_type})
                )
                vectors = [list(e.values) for e in (res.embeddings or [])]
                if len(vectors) != len(batch):
                    raise RuntimeError("Embedding response size mismatch")
                out.extend(vectors)
            except Exception as err:  # noqa: BLE001
                self._failure(err)
                raise ModelUnavailable(str(err)) from err
        self._failures = 0
        self.last_error = None
        return out

    async def generate_json(self, prompt: str, schema: dict[str, Any], system: str) -> Any:
        import json

        client = self._get_client()
        model = os.environ.get("VERTEX_TEXT_MODEL", "gemini-3-flash-preview")
        try:
            res = await self._retry(
                lambda: client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config={"system_instruction": system, "response_mime_type": "application/json", "response_schema": schema},
                )
            )
            return json.loads(res.text)
        except Exception as err:  # noqa: BLE001
            raise ModelUnavailable(str(err)) from err


_backend: Backend | None = None


def get_backend() -> Backend:
    global _backend
    if _backend is None:
        _backend = GenAIBackend()
    return _backend


def set_backend(b: Backend | None) -> None:
    """Swap the backend (tests, alternative providers). None restores the default."""
    global _backend
    _backend = b


_query_cache: "OrderedDict[str, list[float]]" = OrderedDict()


async def embed_query(text: str) -> list[float]:
    key = str(text).strip().lower()
    if key in _query_cache:
        _query_cache.move_to_end(key)
        return _query_cache[key]
    [vec] = await get_backend().embed([text], "RETRIEVAL_QUERY")
    _query_cache[key] = vec
    if len(_query_cache) > QUERY_CACHE_MAX:
        _query_cache.popitem(last=False)
    return vec


def clear_query_cache() -> None:
    _query_cache.clear()
