"""Prompt-context helpers. Port of formatContext/baselineChunk/retrieveWithFallback in backend/rag.js."""
from __future__ import annotations

from .search import Chunk, Index, build_index, public_chunk, retrieve


def baseline_chunk(idx: Index) -> Chunk | None:
    for wanted in ("company-facts", "company-voice-profile"):
        for c in idx.chunks:
            if c.get("id") == wanted:
                return c
    return None


def format_context(chunks: list[Chunk]) -> str:
    if not chunks:
        return "No matching knowledge documents were retrieved."
    return "\n\n".join(f"[Doc {i + 1} | id={c.get('id')}] {c.get('title')}\n{c.get('text')}" for i, c in enumerate(chunks))


def retrieve_with_fallback(chunks: list[Chunk], query: str, top_k: int = 4) -> list[Chunk]:
    hits = retrieve(chunks, query, top_k)
    if hits:
        return hits
    idx = build_index(chunks)
    base = baseline_chunk(idx)
    if base:
        return [public_chunk(base)]
    return [public_chunk(c) for c in idx.chunks[:top_k]]
