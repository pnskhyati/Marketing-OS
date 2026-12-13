"""Conflicting-knowledge detection (pure parts + the model judge). Port of backend/knowledge/conflicts.js.

Persistence (conflict store, suppressed chunk ids, resolve/unsuppress, open-for-chunks) stays in Node.
`detect` returns the new conflict records; Node saves them.
"""
from __future__ import annotations

import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any

from . import embeddings
from .gaps import _b36
from .search import Chunk, public_chunk, similar_chunks

MAX_PAIRS_PER_CHECK = 15
MAX_NEW_CHUNKS_CHECKED = 40
EXCERPT_CHARS = 320

JUDGE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "conflicts": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "pair": {"type": "INTEGER"},
                    "topic": {"type": "STRING"},
                    "statementA": {"type": "STRING"},
                    "statementB": {"type": "STRING"},
                    "confidence": {"type": "STRING"},
                },
                "required": ["pair", "topic", "statementA", "statementB", "confidence"],
            },
        }
    },
    "required": ["conflicts"],
}
JUDGE_SYSTEM = "You are a strict fact-checker. Only flag clear contradictions."


def pair_key(a: str, b: str) -> str:
    return "||".join(sorted([a, b]))


def is_faq(chunk: Chunk) -> bool:
    return "faq" in (chunk.get("tags") or [])


def describe(chunk: Chunk, docs: dict[str, dict[str, Any]]) -> dict[str, Any]:
    doc = docs.get(chunk["sourceDocId"]) if chunk.get("sourceDocId") else None
    if is_faq(chunk):
        source = "faq"
    elif doc and doc.get("source") == "website":
        source = "website"
    else:
        source = "document"
    return {
        "chunkId": chunk["id"],
        "docId": chunk.get("sourceDocId") or None,
        "source": source,
        "title": f"FAQ: {chunk.get('title')}" if is_faq(chunk) else ((doc or {}).get("title") or chunk.get("title")),
        "uploadedAt": (doc or {}).get("uploadedAt"),
        "excerpt": re.sub(r"\s+", " ", chunk.get("text", ""))[:EXCERPT_CHARS],
    }


def judge_prompt(pairs: list[dict[str, Chunk]]) -> str:
    body = "\n\n".join(
        f"### Pair {i}\nSource A ({p['a'].get('title')}):\n{p['a'].get('text')}\n\nSource B ({p['b'].get('title')}):\n{p['b'].get('text')}"
        for i, p in enumerate(pairs)
    )
    return (
        "Each pair below has two passages from one business's approved knowledge. "
        "Decide, per pair, whether they CONTRADICT each other.\n\n"
        "A contradiction means: the same specific thing (a price, a duration, opening hours, a policy, availability, "
        "a phone number, an address) is stated with DIFFERENT values in the two passages, so a customer could be told "
        "two different answers.\n\n"
        "NOT a contradiction: different wording of the same fact; one passage having more detail; passages about "
        "different things; a price range that contains the other price; information that is merely missing from one side.\n\n"
        'Return only real contradictions with confidence "high". If unsure, leave the pair out.\n\n' + body
    )


async def judge_pairs(pairs: list[dict[str, Chunk]]) -> list[dict[str, Any]]:
    out = await embeddings.get_backend().generate_json(judge_prompt(pairs), JUDGE_SCHEMA, JUDGE_SYSTEM)
    items = out.get("conflicts") if isinstance(out, dict) else None
    return [
        c
        for c in (items or [])
        if isinstance(c, dict) and c.get("confidence") == "high" and isinstance(c.get("pair"), int) and 0 <= c["pair"] < len(pairs)
    ]


def candidate_pairs(chunks: list[Chunk], doc_id: str, known_pairs: set[str], docs: dict[str, dict[str, Any]]) -> list[dict[str, Chunk]]:
    """Strongest same-topic pairs between the new document's chunks and everything else, titled for the judge."""
    by_id = {c["id"]: c for c in chunks}
    fresh = [c for c in chunks if c.get("sourceDocId") == doc_id][:MAX_NEW_CHUNKS_CHECKED]
    pairs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for chunk in fresh:
        for hit in similar_chunks(chunks, chunk, exclude=lambda c: c.get("sourceDocId") == doc_id, k=3):
            other = by_id.get(hit["chunk"]["id"])
            if not other:
                continue
            key = pair_key(chunk["id"], other["id"])
            if key in seen or key in known_pairs:
                continue
            seen.add(key)
            strength = hit["cosine"] if hit["cosine"] is not None else hit["score"]
            pairs.append({"a": chunk, "b": other, "strength": strength})
    pairs.sort(key=lambda p: -p["strength"])

    def titled(c: Chunk) -> Chunk:
        title = f"FAQ: {c.get('title')}" if is_faq(c) else (docs.get(c.get("sourceDocId") or "", {}).get("title") or c.get("title"))
        return {**public_chunk(c), "title": title}

    return [{"a": titled(p["a"]), "b": titled(p["b"])} for p in pairs[:MAX_PAIRS_PER_CHECK]]


def build_records(candidates: list[dict[str, Chunk]], verdicts: list[dict[str, Any]], docs: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    created = []
    for v in verdicts:
        c = candidates[v["pair"]]
        da, db = describe(c["a"], docs), describe(c["b"], docs)
        # The owner's own FAQ is authoritative over a document: no human decision needed.
        faq_wins = (da["source"] == "faq") != (db["source"] == "faq")
        created.append(
            {
                "id": f"cf-{_b36(int(time.time() * 1000))}-{secrets.token_hex(3)}",
                "topic": str(v.get("topic") or "Conflicting information")[:120],
                "statementA": str(v.get("statementA") or "")[:200],
                "statementB": str(v.get("statementB") or "")[:200],
                "a": da,
                "b": db,
                "status": "resolved" if faq_wins else "open",
                "resolution": "faq_wins" if faq_wins else None,
                "detectedAt": now,
                "resolvedAt": now if faq_wins else None,
            }
        )
    return created


async def detect(chunks: list[Chunk], doc_id: str, docs: list[dict[str, Any]], known_pairs: list[str]) -> dict[str, Any]:
    """Compare a newly added document against everything else. Raises ModelUnavailable if the judge fails."""
    docs_by_id = {d["id"]: d for d in docs}
    candidates = candidate_pairs(chunks, doc_id, set(known_pairs), docs_by_id)
    if not candidates:
        return {"checked": 0, "found": 0, "conflicts": []}
    verdicts = await judge_pairs(candidates)
    records = build_records(candidates, verdicts, docs_by_id)
    return {"checked": len(candidates), "found": sum(1 for r in records if r["status"] == "open"), "conflicts": records}
