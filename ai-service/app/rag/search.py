"""Lexical index (BM25) and passage similarity. Port of buildIndex/bm25/retrieve/similarChunks in backend/rag.js.

Pure Python floats and the same operation order as the JS so rankings match the Node implementation.
"""
from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any, Callable

from .embeddings import cosine
from .tokenize import tokenize

BM25_K1 = 1.5
BM25_B = 0.75

Chunk = dict[str, Any]


def hash_text(text: object) -> str:
    return hashlib.sha1(str(text).encode("utf-8")).hexdigest()[:16]


def fix(x: float, digits: int) -> float:
    """Number(x.toFixed(digits))."""
    return float(f"{x:.{digits}f}")


@dataclass
class Index:
    chunks: list[Chunk]
    tf: list[dict[str, int]]
    lengths: list[int]
    df: dict[str, int]
    avgdl: float
    vectors: list[list[float] | None]
    question_vectors: list[list[dict[str, Any]]]
    embedded_count: int = 0
    question_count: int = 0


def public_chunk(c: Chunk) -> Chunk:
    """Chunk as the caller sent it, minus the vector payloads (they are inputs, not output)."""
    return {k: v for k, v in c.items() if k not in ("vector", "question_vectors")}


def build_index(chunks: list[Chunk]) -> Index:
    tf: list[dict[str, int]] = []
    lengths: list[int] = []
    df: dict[str, int] = {}
    for c in chunks:
        tags = " ".join(c.get("tags") or [])
        tokens = tokenize(f"{c.get('title', '')} {c.get('title', '')} {tags} {c.get('text', '')}")
        counts: dict[str, int] = {}
        for t in tokens:
            counts[t] = counts.get(t, 0) + 1
        tf.append(counts)
        lengths.append(len(tokens))
        for t in counts:
            df[t] = df.get(t, 0) + 1
    avgdl = (sum(lengths) / (len(lengths) or 1)) or 1
    vectors = [c.get("vector") or None for c in chunks]
    qvecs = [list(c.get("question_vectors") or []) if vectors[i] else [] for i, c in enumerate(chunks)]
    return Index(
        chunks=chunks,
        tf=tf,
        lengths=lengths,
        df=df,
        avgdl=avgdl,
        vectors=vectors,
        question_vectors=qvecs,
        embedded_count=sum(1 for v in vectors if v),
        question_count=sum(len(q) for q in qvecs),
    )


def bm25(idx: Index, q_tokens: list[str]) -> list[dict[str, float]]:
    n_docs = len(idx.chunks)

    def idf(n: float) -> float:
        return math.log(1 + (n_docs - n + 0.5) / (n + 0.5))

    # Coverage is weighted by term rarity (see rag.js): unseen question words count as strong misses.
    weights = [idf(idx.df.get(q, 0)) for q in q_tokens]
    total_weight = sum(weights) or 1
    scores: list[dict[str, float]] = []
    for i in range(n_docs):
        score = 0.0
        matched = 0.0
        for qi, q in enumerate(q_tokens):
            f = idx.tf[i].get(q)
            if not f:
                continue
            matched += weights[qi]
            n = idx.df[q]
            score += (idf(n) * f * (BM25_K1 + 1)) / (f + BM25_K1 * (1 - BM25_B + (BM25_B * idx.lengths[i]) / idx.avgdl))
        if score > 0:
            if "faq" in (idx.chunks[i].get("tags") or []):
                score *= 1.15  # owner-authored FAQs are the most trusted answers
            scores.append({"i": i, "score": score, "coverage": matched / total_weight})
    return sorted(scores, key=lambda r: -r["score"])


def retrieve(chunks: list[Chunk], query: str, top_k: int = 4) -> list[Chunk]:
    """Keyword-only retrieval."""
    idx = build_index(chunks)
    q_tokens = list(dict.fromkeys(tokenize(query)))
    if not q_tokens:
        return []
    return [public_chunk(idx.chunks[int(r["i"])]) for r in bm25(idx, q_tokens)[:top_k]]


_DIGITS = re.compile(r"^\d+$")


def similar_chunks(
    chunks: list[Chunk],
    chunk: Chunk,
    *,
    exclude: Callable[[Chunk], bool] = lambda c: False,
    k: int = 3,
    min_cosine: float = 0.8,
    min_coverage: float = 0.35,
) -> list[dict[str, Any]]:
    """Passages overlapping strongly with `chunk` (same topic). Keyword match on the rarest words + embeddings."""
    idx = build_index(chunks)
    self_i = next((i for i, c in enumerate(idx.chunks) if c.get("id") == chunk.get("id")), -1)
    n_docs = len(idx.chunks)

    def idf(t: str) -> float:
        d = idx.df.get(t, 0)
        return math.log(1 + (n_docs - d + 0.5) / (d + 0.5))

    rare = sorted(dict.fromkeys(tokenize(chunk.get("text", ""))), key=lambda t: -idf(t))[:40]

    def topical(text: str) -> set[str]:
        return {t for t in tokenize(text) if not _DIGITS.match(t)}

    mine = topical(chunk.get("text", ""))

    def containment(other: Chunk) -> tuple[int, float]:
        theirs = topical(other.get("text", ""))
        inter = sum(1 for t in mine if t in theirs)
        return inter, inter / (min(len(mine), len(theirs)) or 1)

    found: dict[int, dict[str, Any]] = {}
    if rare:
        for r in bm25(idx, rare)[:8]:
            i = int(r["i"])
            if i == self_i or exclude(idx.chunks[i]):
                continue
            inter, ratio = containment(idx.chunks[i])
            if r["coverage"] < min_coverage and not (inter >= 3 and ratio >= 0.6):
                continue
            found[i] = {"chunk": public_chunk(idx.chunks[i]), "score": r["score"], "cosine": None}
    self_vec = idx.vectors[self_i] if self_i >= 0 else None
    if self_vec:
        for i, v in enumerate(idx.vectors):
            if not v or i == self_i or exclude(idx.chunks[i]):
                continue
            cs = cosine(self_vec, v)
            if cs >= min_cosine:
                prev = found.get(i) or {"chunk": public_chunk(idx.chunks[i]), "score": 0.0}
                found[i] = {**prev, "cosine": cs}
    ordered = sorted(
        found.values(),
        key=lambda h: (-(h["cosine"] if h["cosine"] is not None else 0), -h["score"]),
    )
    return ordered[:k]
