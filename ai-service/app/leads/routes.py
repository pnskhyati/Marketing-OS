"""HTTP surface for lead classification. All routes are stateless and mounted under /v1 by app.main.

Request/response JSON uses the same camelCase keys as the Node code. `workspaceId` is accepted for
logging only: the service never reads or writes tenant data itself.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from . import classify, lifecycle, scoring
from ._js import MISSING
from .llm import JsonGenerator, ModelFailure, ModelUnavailable, default_generator

log = logging.getLogger("ai-service.leads")
router = APIRouter(prefix="/leads", tags=["leads"])


class Req(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")
    workspace_id: str | None = Field(default=None, max_length=80)


def _log(route: str, req: Req) -> None:
    log.info("leads.%s workspace=%s", route, req.workspace_id or "-")


# ------------------------------------------------------------ deterministic
class MessageReq(Req):
    message: str = ""


@router.post("/guardrail/input")
def guardrail_input(req: MessageReq) -> dict:
    _log("guardrail_input", req)
    return scoring.input_guardrail(req.message)


class ReplyReq(Req):
    reply: str = ""


@router.post("/guardrail/output")
def guardrail_output(req: ReplyReq) -> dict:
    _log("guardrail_output", req)
    return scoring.output_guardrail(req.reply)


class ScoreReq(Req):
    message: str = ""
    history: list[Any] = Field(default_factory=list)
    previous_score: Any = 0


@router.post("/score")
def score(req: ScoreReq) -> dict:
    _log("score", req)
    signals = scoring.detect_score_signals(req.message, req.history)
    return {"signals": signals, "scoring": scoring.compute_explainable_score(signals, req.previous_score)}


class SocialCommentReq(Req):
    text: Any = ""
    lead_score: Any = None
    lead_temperature: Any = None
    temperature_fallback: bool = True


@router.post("/social-comment")
def social_comment(req: SocialCommentReq) -> dict:
    _log("social_comment", req)
    sent = req.model_fields_set
    return classify.social_comment_score(
        req.text,
        req.lead_score if "lead_score" in sent else MISSING,
        req.lead_temperature if "lead_temperature" in sent else MISSING,
        req.temperature_fallback,
    )


class DecideReq(Req):
    parsed: dict[str, Any]
    message: str = ""
    history: list[Any] = Field(default_factory=list)
    previous_score: Any = 0
    retrieved_count: int = 0
    opt_out: bool = False


@router.post("/decide")
def decide(req: DecideReq) -> dict:
    _log("decide", req)
    return scoring.decide_inbound_action(
        req.parsed, req.message, req.history, req.previous_score, req.retrieved_count, req.opt_out
    )


class GrowthDecideReq(Req):
    message: str = ""
    decided: dict[str, Any]


@router.post("/growth/decide")
def growth_decide(req: GrowthDecideReq) -> dict:
    _log("growth_decide", req)
    return classify.growth_decide(req.message, req.decided)


class LifecyclePlanReq(Req):
    lead: dict[str, Any] | None = None
    now_ms: int
    last_message_at_ms: float | None = None
    brand: str = "our team"
    reason: str | None = None


@router.post("/lifecycle/plan")
def lifecycle_plan(req: LifecyclePlanReq) -> dict:
    _log("lifecycle_plan", req)
    return lifecycle.plan_lead_update(req.lead, req.now_ms, req.last_message_at_ms, req.brand, req.reason)


class QueueReq(Req):
    leads: list[dict[str, Any]] = Field(default_factory=list, max_length=2000)
    now_ms: int
    tz: str | None = None


@router.post("/lifecycle/queue")
def lifecycle_queue(req: QueueReq) -> dict:
    _log("lifecycle_queue", req)
    return {
        "queue": lifecycle.flatten_queue(req.leads, req.now_ms, req.tz),
        "summary": lifecycle.pipeline_summary(req.leads, req.now_ms, req.tz),
    }


# -------------------------------------------------------------- model-backed
def get_generator() -> JsonGenerator:
    """Dependency (overridden in tests). 503 when no model is configured."""
    try:
        return default_generator()
    except ModelUnavailable as err:
        raise HTTPException(status_code=503, detail=str(err)) from err


class ClassifyReq(Req):
    message: str
    history: list[dict[str, Any]] = Field(default_factory=list)
    visitor_name: str | None = None
    previous_score: Any = 0
    system_instruction: str
    retrieved_count: int = 0
    run_id: str = ""
    handoff_email: str = ""


@router.post("/classify")
async def classify_route(req: ClassifyReq, generator: JsonGenerator = Depends(get_generator)) -> dict:
    _log("classify", req)
    if not req.message.strip():
        raise HTTPException(status_code=422, detail="message is required")
    try:
        return await classify.classify_message(
            generator, message=req.message, history=req.history, visitor_name=req.visitor_name,
            previous_score=req.previous_score, system_instruction=req.system_instruction,
            retrieved_count=req.retrieved_count, run_id=req.run_id, handoff_email=req.handoff_email,
        )
    except ModelUnavailable as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    except ModelFailure as err:
        raise HTTPException(status_code=502, detail=str(err)) from err


class GrowthReplyReq(Req):
    message: str
    history: list[dict[str, Any]] = Field(default_factory=list)
    visitor_name: str | None = None
    channel: str = "web"
    system_instruction: str
    bot_name: str = "Ava"
    company_name: str = "Tecavy"


@router.post("/growth/reply")
async def growth_reply_route(req: GrowthReplyReq, generator: JsonGenerator = Depends(get_generator)) -> dict:
    _log("growth_reply", req)
    if not req.message.strip():
        raise HTTPException(status_code=422, detail="message is required")
    try:
        return await classify.growth_reply(
            generator, message=req.message, history=req.history, visitor_name=req.visitor_name,
            channel=req.channel, system_instruction=req.system_instruction, bot_name=req.bot_name,
            company_name=req.company_name,
        )
    except ModelUnavailable as err:
        raise HTTPException(status_code=503, detail=str(err)) from err
    except ModelFailure as err:
        raise HTTPException(status_code=502, detail=str(err)) from err
