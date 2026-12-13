"""Retrieval signals + grounded search. Port of analyzeQuery() and search() in backend/rag.js.

Conflict lookups need Node's stored conflicts, so `search` returns conflict=False/[] and the Node caller
fills them in from its own store (see backend/rag.js).
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from . import embeddings
from .answerable import verify_answerable
from .context import baseline_chunk
from .search import Chunk, Index, bm25, build_index, fix, public_chunk
from .tokenize import tokenize

RRF_K = 60
QUERY_EMBED_TIMEOUT_S = 4.0
MIN_COVERAGE_KEYWORD = 0.3
GRAY_SIMILARITY = 0.5
GRAY_QUESTION_SIMILARITY = 0.65
GRAY_COVERAGE = 0.15


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name) or default)


def min_similarity() -> float:
    return _f("RAG_MIN_SIMILARITY", 0.66)


def min_coverage_hybrid() -> float:
    return _f("RAG_MIN_COVERAGE", 1.01)


def min_question_similarity() -> float:
    return _f("RAG_MIN_QUESTION_SIMILARITY", 0.78)


def question_expansion_default() -> bool:
    return os.environ.get("RAG_QUESTION_EXPANSION") != "off"


def verify_default() -> bool:
    return os.environ.get("RAG_VERIFY") != "off"


@dataclass
class Analysis:
    idx: Index
    ranked: list[dict[str, float]]
    hybrid: bool
    top_similarity: float | None
    top_question_similarity: float | None
    top_coverage: float


async def analyze_query(chunks: list[Chunk], query: str, use_questions: bool | None = None) -> Analysis:
    use_questions = question_expansion_default() if use_questions is None else use_questions
    idx = build_index(chunks)
    q_tokens = list(dict.fromkeys(tokenize(query)))
    lexical = bm25(idx, q_tokens) if q_tokens and idx.chunks else []

    semantic: list[dict[str, Any]] | None = None
    top_sim: float | None = None
    top_qsim: float | None = None
    ready = idx.embedded_count > 0 and idx.embedded_count >= len(idx.chunks) * 0.5
    backend = embeddings.get_backend()
    if ready and q_tokens and backend.available():
        try:
            qv = await asyncio.wait_for(embeddings.embed_query(str(query)[:1000]), QUERY_EMBED_TIMEOUT_S)
            semantic = []
            for i, v in enumerate(idx.vectors):
                if not v:
                    continue
                sim = embeddings.cosine(qv, v)
                qsim: float | None = None
                if use_questions:
                    for q in idx.question_vectors[i]:
                        c = embeddings.cosine(qv, q["v"])
                        if qsim is None or c > qsim:
                            qsim = c
                semantic.append({"i": i, "sim": sim, "qsim": qsim})
                if top_sim is None or sim > top_sim:
                    top_sim = sim
                if qsim is not None and (top_qsim is None or qsim > top_qsim):
                    top_qsim = qsim
            semantic.sort(key=lambda r: -max(r["sim"], r["qsim"] if r["qsim"] is not None else 0))
        except Exception:  # noqa: BLE001 - keyword-only for this query
            semantic, top_sim, top_qsim = None, None, None

    if semantic is not None:
        fused: dict[int, float] = {}
        for rank, r in enumerate(lexical[:20]):
            fused[int(r["i"])] = fused.get(int(r["i"]), 0) + 1 / (RRF_K + rank + 1)
        for rank, r in enumerate(semantic[:20]):
            fused[r["i"]] = fused.get(r["i"], 0) + 1 / (RRF_K + rank + 1)
        ranked = [{"i": i, "score": s} for i, s in sorted(fused.items(), key=lambda kv: -kv[1])]
    else:
        ranked = lexical

    return Analysis(idx, ranked, semantic is not None, top_sim, top_qsim, lexical[0]["coverage"] if lexical else 0.0)


Verifier = Callable[[str, list[Chunk]], Awaitable[bool]]


async def search(
    chunks: list[Chunk],
    query: str,
    *,
    top_k: int = 5,
    min_sim: float | None = None,
    min_q_sim: float | None = None,
    use_questions: bool | None = None,
    verify: bool | None = None,
    verifier: Verifier = verify_answerable,
) -> dict[str, Any]:
    min_sim = min_similarity() if min_sim is None else min_sim
    min_q_sim = min_question_similarity() if min_q_sim is None else min_q_sim
    verify = verify_default() if verify is None else verify
    a = await analyze_query(chunks, query, use_questions)
    idx = a.idx
    empty = {
        "chunks": [], "grounded": False, "verified": False, "confidence": "low", "mode": "keyword",
        "topSimilarity": None, "topQuestionSimilarity": None, "topCoverage": 0, "conflict": False, "conflicts": [],
    }
    if not idx.chunks:
        return empty

    sim = a.top_similarity or 0
    qsim = a.top_question_similarity
    if a.hybrid:
        confident = sim >= min_sim or (qsim is not None and qsim >= min_q_sim) or a.top_coverage >= min_coverage_hybrid()
    else:
        confident = a.top_coverage >= MIN_COVERAGE_KEYWORD

    borderline = (not confident) and (
        (a.hybrid and (sim >= GRAY_SIMILARITY or (qsim is not None and qsim >= GRAY_QUESTION_SIMILARITY)))
        or a.top_coverage >= GRAY_COVERAGE
    )
    verified = False
    if borderline and verify:
        candidates = [idx.chunks[int(r["i"])] for r in a.ranked[:4]]
        try:
            verified = (await verifier(query, [public_chunk(c) for c in candidates])) is True
        except Exception:  # noqa: BLE001 - fail closed
            verified = False

    grounded = confident or verified
    if not grounded:
        confidence = "low"
    elif verified:
        confidence = "medium"
    elif (a.hybrid and sim >= 0.65) or a.top_coverage >= 0.7:
        confidence = "high"
    else:
        confidence = "medium"

    picked = [{**public_chunk(idx.chunks[int(r["i"])]), "score": fix(r["score"], 4)} for r in a.ranked[:top_k]]
    picked.sort(key=lambda c: -int("faq" in (c.get("tags") or [])))  # owner FAQs first (stable)
    base = baseline_chunk(idx)
    if base and not any(c.get("id") == base.get("id") for c in picked):
        picked.append({**public_chunk(base), "score": 0})

    return {
        "chunks": picked if grounded else ([{**public_chunk(base), "score": 0}] if base else []),
        "grounded": grounded,
        "verified": verified,
        "confidence": confidence,
        "mode": "hybrid" if a.hybrid else "keyword",
        "topSimilarity": None if a.top_similarity is None else fix(a.top_similarity, 3),
        "topQuestionSimilarity": None if qsim is None else fix(qsim, 3),
        "topCoverage": fix(a.top_coverage, 3),
        "conflict": False,
        "conflicts": [],
    }
