"""LLM answerability check for borderline retrievals. Port of verifyAnswerable() in backend/rag.js.

Fails closed: any error or timeout means "not answerable".
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Any

from .embeddings import get_backend
from .search import Chunk, hash_text

VERIFY_TIMEOUT_S = 8.0
VERIFY_CACHE_MAX = 300
_cache: "OrderedDict[str, bool]" = OrderedDict()

SCHEMA = {
    "type": "OBJECT",
    "properties": {"answerable": {"type": "BOOLEAN"}, "passage": {"type": "INTEGER"}},
    "required": ["answerable"],
}
SYSTEM = "You are a strict checker. Say answerable only when the passages explicitly contain the answer."


def build_prompt(query: str, chunks: list[Chunk]) -> str:
    passages = "\n\n".join(f"[{i}] {c.get('title')}\n{str(c.get('text', ''))[:900]}" for i, c in enumerate(chunks))
    return (
        f'Customer question: "{str(query)[:300]}"\n\n'
        f"Approved passages:\n{passages}\n\n"
        "Does one of the passages DIRECTLY state the information needed to answer this question? "
        "A passage that only mentions the same topic, or from which the answer would have to be guessed, does NOT count. "
        "If it says the thing is not offered, that counts as answering."
    )


async def verify_answerable(query: str, chunks: list[Chunk]) -> bool:
    key = hash_text(f"{query.lower()}|{','.join(str(c.get('id')) for c in chunks)}")
    if key in _cache:
        return _cache[key]
    verdict = False
    try:
        out: Any = await asyncio.wait_for(get_backend().generate_json(build_prompt(query, chunks), SCHEMA, SYSTEM), VERIFY_TIMEOUT_S)
        verdict = isinstance(out, dict) and out.get("answerable") is True
    except Exception:  # noqa: BLE001 - fail closed
        verdict = False
    _cache[key] = verdict
    if len(_cache) > VERIFY_CACHE_MAX:
        _cache.popitem(last=False)
    return verdict


def clear_cache() -> None:
    _cache.clear()
