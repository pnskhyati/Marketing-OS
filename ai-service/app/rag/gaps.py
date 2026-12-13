"""Knowledge-gap logic (pure parts). Port of backend/knowledge/gaps.js.

Storage, queues, timers and retention stay in Node: this module only decides things.
Customer text is redacted before anything is stored by the caller.
"""
from __future__ import annotations

import re
import secrets
import time
from typing import Any

from . import embeddings
from .tokenize import tokenize

MAX_VARIANTS = 5
JACCARD_MATCH = 0.5
SEMANTIC_MATCH = 0.7
SEMANTIC_CANDIDATES = 15
CONSOLIDATE_MAX_CLUSTERS = 40

_GREETING = re.compile(
    r"^(hi|hello|hey|hii+|thanks?|thank you|ok(ay)?|cool|great|nice|bye|good (morning|evening|afternoon)|yes|no|sure)\b[\s!.?]*$",
    re.I,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LINK = re.compile(r"https?://\S+", re.I)
_PHONE = re.compile(r"(\+?\d[\s().-]?){7,}")
_WS = re.compile(r"\s+")

Cluster = dict[str, Any]


def redact(text: object) -> str:
    """Remove personal data a customer may have typed into a question before it is stored."""
    s = "" if text is None else str(text)
    s = _EMAIL.sub("[email]", s)
    s = _LINK.sub("[link]", s)
    s = _PHONE.sub("[phone]", s)
    return _WS.sub(" ", s).strip()[:300]


def is_trackable(text: object) -> bool:
    """Worth tracking? Skip greetings, thanks and one-word replies."""
    t = ("" if text is None else str(text)).strip()
    if not t or _GREETING.match(t):
        return False
    return "?" in t or len(tokenize(t)) >= 2


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = sum(1 for x in a if x in b)
    return inter / (len(a) + len(b) - inter)


def find_lexical_match(question: str, open_clusters: list[Cluster]) -> Cluster | None:
    tokens = set(tokenize(question))
    for c in open_clusters:
        if jaccard(tokens, set(tokenize(c["question"]))) >= JACCARD_MATCH:
            return c
    return None


async def find_semantic_match(question: str, open_clusters: list[Cluster]) -> Cluster | None:
    """Best-effort: embedding similarity against the most-asked open clusters. None if embeddings are unavailable."""
    backend = embeddings.get_backend()
    if not backend.available():
        return None
    try:
        cands = sorted(open_clusters, key=lambda c: -c["count"])[:SEMANTIC_CANDIDATES]
        if not cands:
            return None
        vecs = await backend.embed([question] + [c["question"] for c in cands], "SEMANTIC_SIMILARITY")
        qv = vecs[0]
        best: tuple[Cluster, float] | None = None
        for c, v in zip(cands, vecs[1:]):
            sim = embeddings.cosine(qv, v)
            if sim >= SEMANTIC_MATCH and (best is None or sim > best[1]):
                best = (c, sim)
        return best[0] if best else None
    except Exception:  # noqa: BLE001 - semantic grouping is best-effort
        return None


def merge_clusters(primary: Cluster, others: list[Cluster]) -> Cluster:
    """Merge `others` into `primary` (counts, channels, wording variants, timestamps). Mutates and returns primary."""
    for o in others:
        primary["count"] += o["count"]
        for ch, n in o["channels"].items():
            primary["channels"][ch] = primary["channels"].get(ch, 0) + n
        for v in [o["question"], *o["variants"]]:
            if v != primary["question"] and v not in primary["variants"] and len(primary["variants"]) < MAX_VARIANTS:
                primary["variants"].append(v)
        if o["firstSeen"] < primary["firstSeen"]:
            primary["firstSeen"] = o["firstSeen"]
        if o["lastSeen"] > primary["lastSeen"]:
            primary["lastSeen"] = o["lastSeen"]
    return primary


def new_cluster(question: str, kind: str, channel: str, detail: str, now_iso: str) -> Cluster:
    return {
        "id": f"gap-{_b36(int(time.time() * 1000))}-{secrets.token_hex(3)}",
        "kind": kind,
        "question": question,
        "variants": [],
        "detail": detail[:300],
        "count": 1,
        "firstSeen": now_iso,
        "lastSeen": now_iso,
        "channels": {channel: 1},
        "status": "open",
    }


def add_to_cluster(cluster: Cluster, question: str, channel: str, detail: str, now_iso: str) -> Cluster:
    cluster["count"] += 1
    cluster["lastSeen"] = now_iso
    cluster["channels"][channel] = cluster["channels"].get(channel, 0) + 1
    if question not in cluster["variants"] and len(cluster["variants"]) < MAX_VARIANTS and question != cluster["question"]:
        cluster["variants"].append(question)
    if detail and not cluster.get("detail"):
        cluster["detail"] = detail[:300]
    return cluster


def _b36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while n:
        n, r = divmod(n, 36)
        out = digits[r] + out
    return out or "0"


# --- model pass ---------------------------------------------------------------------------------------

CONSOLIDATE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"groups": {"type": "ARRAY", "items": {"type": "ARRAY", "items": {"type": "INTEGER"}}}},
    "required": ["groups"],
}
CONSOLIDATE_SYSTEM = "You group duplicate customer questions conservatively."


def sort_open(clusters: list[Cluster]) -> list[Cluster]:
    """Most-asked first, then most recent (ISO-8601 strings sort chronologically)."""
    return sorted(sorted(clusters, key=lambda c: c["lastSeen"], reverse=True), key=lambda c: -c["count"])


def consolidation_prompt(open_clusters: list[Cluster]) -> str:
    lines = []
    for i, c in enumerate(open_clusters):
        also = f" (also: {' / '.join(c['variants'][:2])})" if c["variants"] else ""
        lines.append(f"[{i}] {c['question']}{also}")
    return (
        "These are customer questions a business could not answer. Group the ones that ask for THE SAME THING, "
        "meaning one single written answer would fully resolve every question in the group (different wording, same need).\n\n"
        'Do NOT group questions that merely share a topic but need different answers (for example "do you accept Apple Pay" '
        'and "do you offer EMI" are different answers).\n\n'
        "Return only groups with 2 or more members, as lists of the numbers. Each number may appear in at most one group. "
        "If nothing should be merged, return an empty list.\n\n" + "\n".join(lines)
    )


def plan_merges(open_clusters: list[Cluster], groups: Any) -> list[tuple[str, list[str]]]:
    """Turn the model's groups into [(primary_id, [merged_away_ids])]. Ignores bad or overlapping indexes."""
    used: set[int] = set()
    plan: list[tuple[str, list[str]]] = []
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, list):
            continue
        idxs = [i for i in dict.fromkeys(group) if isinstance(i, int) and 0 <= i < len(open_clusters) and i not in used]
        if len(idxs) < 2:
            continue
        used.update(idxs)
        members = sorted((open_clusters[i] for i in idxs), key=lambda c: -c["count"])
        plan.append((members[0]["id"], [m["id"] for m in members[1:]]))
    return plan


async def consolidate(clusters: list[Cluster]) -> list[tuple[str, list[str]]]:
    """Ask the model which open 'missing' clusters are the same question. Raises on model failure."""
    open_ = sort_open([c for c in clusters if c["status"] == "open" and c["kind"] == "missing"])[:CONSOLIDATE_MAX_CLUSTERS]
    if len(open_) < 2:
        return []
    out = await embeddings.get_backend().generate_json(consolidation_prompt(open_), CONSOLIDATE_SCHEMA, CONSOLIDATE_SYSTEM)
    return plan_merges(open_, out.get("groups") if isinstance(out, dict) else None)
