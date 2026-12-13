"""POST /v1/rag/* — stateless retrieval and knowledge-quality endpoints.

The caller (Node) sends the workspace's chunks. `workspace_id` is accepted for logging only and never
selects data. Model/credential failures are 503; nothing here fabricates a result.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import analyze, conflicts, context, gaps, search as lexical
from .answerable import verify_answerable
from .embeddings import ModelUnavailable

log = logging.getLogger("ai-service.rag")
router = APIRouter(prefix="/rag", tags=["rag"])

MAX_CHUNKS = 5000
MAX_QUERY = 4000


class ChunkIn(BaseModel):
    """A knowledge passage. Extra fields are preserved and returned. `vector` / `question_vectors` are optional inputs."""

    model_config = ConfigDict(extra="allow")
    id: str = Field(min_length=1, max_length=200)
    title: str = Field(default="", max_length=1000)
    text: str = Field(default="", max_length=200_000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    vector: list[float] | None = None
    question_vectors: list[dict[str, Any]] | None = None


class Base(BaseModel):
    workspace_id: str | None = Field(default=None, max_length=64)


class QueryReq(Base):
    query: str = Field(max_length=MAX_QUERY)
    chunks: list[ChunkIn] = Field(max_length=MAX_CHUNKS)


def _chunks(items: list[ChunkIn]) -> list[dict[str, Any]]:
    return [c.model_dump() for c in items]


def _model_errors(err: Exception) -> HTTPException:
    return HTTPException(status_code=503, detail=f"Model unavailable: {err}")


class SearchReq(QueryReq):
    top_k: int = Field(default=5, ge=1, le=50)
    min_similarity: float | None = None
    min_question_similarity: float | None = None
    use_questions: bool | None = None
    verify: bool | None = None


@router.post("/search")
async def search(req: SearchReq) -> dict[str, Any]:
    log.info("rag.search ws=%s chunks=%d", req.workspace_id, len(req.chunks))
    return await analyze.search(
        _chunks(req.chunks),
        req.query,
        top_k=req.top_k,
        min_sim=req.min_similarity,
        min_q_sim=req.min_question_similarity,
        use_questions=req.use_questions,
        verify=req.verify,
    )


class AnalyzeReq(QueryReq):
    use_questions: bool | None = None


@router.post("/analyze")
async def analyze_route(req: AnalyzeReq) -> dict[str, Any]:
    a = await analyze.analyze_query(_chunks(req.chunks), req.query, req.use_questions)
    return {
        "ranked": [{"i": int(r["i"]), "score": r["score"]} for r in a.ranked],
        "hybrid": a.hybrid,
        "topSimilarity": a.top_similarity,
        "topQuestionSimilarity": a.top_question_similarity,
        "topCoverage": a.top_coverage,
        "embeddedCount": a.idx.embedded_count,
        "questionCount": a.idx.question_count,
    }


class VerifyReq(Base):
    query: str = Field(max_length=MAX_QUERY)
    chunks: list[ChunkIn] = Field(max_length=20)


@router.post("/verify")
async def verify(req: VerifyReq) -> dict[str, bool]:
    # verify_answerable fails closed by design: a model outage yields answerable=false, not an error.
    return {"answerable": await verify_answerable(req.query, _chunks(req.chunks))}


class RetrieveReq(QueryReq):
    top_k: int = Field(default=4, ge=1, le=50)


@router.post("/retrieve")
def retrieve(req: RetrieveReq) -> dict[str, Any]:
    return {"chunks": lexical.retrieve(_chunks(req.chunks), req.query, req.top_k)}


@router.post("/retrieve-with-fallback")
def retrieve_with_fallback(req: RetrieveReq) -> dict[str, Any]:
    return {"chunks": context.retrieve_with_fallback(_chunks(req.chunks), req.query, req.top_k)}


class SimilarReq(Base):
    chunks: list[ChunkIn] = Field(max_length=MAX_CHUNKS)
    chunk: ChunkIn
    exclude_source_doc_id: str | None = None
    k: int = Field(default=3, ge=1, le=50)
    min_cosine: float = 0.8
    min_coverage: float = 0.35


@router.post("/similar")
def similar(req: SimilarReq) -> dict[str, Any]:
    ex = req.exclude_source_doc_id
    hits = lexical.similar_chunks(
        _chunks(req.chunks),
        req.chunk.model_dump(),
        exclude=(lambda c: c.get("sourceDocId") == ex) if ex else (lambda c: False),
        k=req.k,
        min_cosine=req.min_cosine,
        min_coverage=req.min_coverage,
    )
    return {"hits": hits}


class FormatReq(Base):
    chunks: list[ChunkIn] = Field(max_length=200)


@router.post("/format-context")
def format_context(req: FormatReq) -> dict[str, str]:
    return {"context": context.format_context([lexical.public_chunk(c) for c in _chunks(req.chunks)])}


# ---- knowledge gaps (pure parts) --------------------------------------------------------------------

class RedactReq(Base):
    text: str = Field(max_length=20_000)


@router.post("/gaps/redact")
def gaps_redact(req: RedactReq) -> dict[str, Any]:
    clean = gaps.redact(req.text)
    return {"text": clean, "trackable": gaps.is_trackable(clean)}


class ClusterIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    kind: str = "missing"
    question: str
    variants: list[str] = Field(default_factory=list)
    count: int = 1
    channels: dict[str, int] = Field(default_factory=dict)
    firstSeen: str = ""
    lastSeen: str = ""
    status: str = "open"


class GapMatchReq(Base):
    question: str = Field(max_length=2000)
    open_clusters: list[ClusterIn] = Field(max_length=2000)


@router.post("/gaps/match")
async def gaps_match(req: GapMatchReq) -> dict[str, Any]:
    clusters = [c.model_dump() for c in req.open_clusters]
    hit = gaps.find_lexical_match(req.question, clusters)
    how = "lexical" if hit else None
    if not hit:
        hit = await gaps.find_semantic_match(req.question, clusters)
        how = "semantic" if hit else None
    return {"cluster_id": hit["id"] if hit else None, "method": how}


class ConsolidateReq(Base):
    clusters: list[ClusterIn] = Field(max_length=2000)


@router.post("/gaps/consolidate")
async def gaps_consolidate(req: ConsolidateReq) -> dict[str, Any]:
    try:
        plan = await gaps.consolidate([c.model_dump() for c in req.clusters])
    except ModelUnavailable as err:
        raise _model_errors(err) from err
    return {"merges": [{"primary": p, "merged": m} for p, m in plan]}


# ---- conflicts ----------------------------------------------------------------------------------------

class DocMeta(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str
    title: str | None = None
    source: str | None = None
    uploadedAt: str | None = None


class DetectReq(Base):
    chunks: list[ChunkIn] = Field(max_length=MAX_CHUNKS)
    doc_id: str = Field(min_length=1, max_length=200)
    docs: list[DocMeta] = Field(default_factory=list, max_length=5000)
    known_pairs: list[str] = Field(default_factory=list, max_length=20_000)


@router.post("/conflicts/detect")
async def conflicts_detect(req: DetectReq) -> dict[str, Any]:
    try:
        return await conflicts.detect(_chunks(req.chunks), req.doc_id, [d.model_dump() for d in req.docs], req.known_pairs)
    except ModelUnavailable as err:
        raise _model_errors(err) from err
