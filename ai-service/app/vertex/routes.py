"""POST /v1/vertex/* — HTTP surface of the Gemini/Vertex generators.

The company voice is resolved by the Node backend (it owns workspace state) and sent as `voice`.
`workspace_id` is accepted for logging only. Failures are real HTTP errors, never invented content:
503 = not configured, 429 = rate limited, 502 = upstream/model failure.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import client as C
from .errors import NotConfiguredError, UpstreamError, format_vertex_error

log = logging.getLogger("ai-service.vertex")
router = APIRouter(prefix="/vertex", tags=["vertex"])


class Base(BaseModel):
    workspace_id: str | None = None  # logging only


class WithVoice(Base):
    voice: str = ""


async def _run(name: str, workspace_id: str | None, coro_factory):
    try:
        return await coro_factory()
    except NotConfiguredError as err:
        raise HTTPException(503, f"{err} {C.auth_hint()}") from err
    except UpstreamError as err:
        log.warning("vertex %s failed (ws=%s): %s", name, workspace_id, err)
        raise HTTPException(429 if err.rate_limited else 502, format_vertex_error(err)) from err


# ------------------------------------------------------------------ status
@router.get("/status")
async def status() -> dict:
    return C.get_status()


# ------------------------------------------------------------------ raw model access
class TextRequest(Base):
    prompt: str
    system_instruction: str | None = None
    response_schema: dict | None = None
    tools: list[dict] | None = None
    thinking_level: str | None = Field(default=None, pattern="^(MINIMAL|LOW|MEDIUM|HIGH)$")


@router.post("/text")
async def text(req: TextRequest) -> dict:
    res = await _run(
        "text",
        req.workspace_id,
        lambda: C.generate_text(
            req.prompt,
            system_instruction=req.system_instruction,
            response_schema=req.response_schema,
            tools=req.tools,
            thinking_level=req.thinking_level,
        ),
    )
    return {"text": res["text"], "grounding": res.get("grounding")}


class JsonRequest(Base):
    prompt: str
    response_schema: dict | None = None
    system_instruction: str | None = None
    thinking_level: str | None = Field(default=None, pattern="^(MINIMAL|LOW|MEDIUM|HIGH)$")


@router.post("/json")
async def json_(req: JsonRequest) -> dict:
    result = await _run(
        "json",
        req.workspace_id,
        lambda: C.generate_json(req.prompt, req.response_schema, req.system_instruction, thinking_level=req.thinking_level),
    )
    return {"result": result}


class ImageStyle(BaseModel):
    text: str = ""
    refs: list[dict[str, str]] = []  # [{mime_type, data}]


class ImageRequest(Base):
    prompt: str
    style: ImageStyle | None = None
    aspect_ratio: str | None = None


@router.post("/image")
async def image(req: ImageRequest) -> dict:
    style = req.style.model_dump() if req.style else None
    url = await _run("image", req.workspace_id, lambda: C.generate_image(req.prompt, style, req.aspect_ratio))
    return {"image_url": url}


class ImageIn(BaseModel):
    mime_type: str
    data: str  # base64


class DescribeImagesRequest(Base):
    images: list[ImageIn]
    prompt: str
    schema_: dict = Field(alias="schema")


@router.post("/describe-images")
async def describe_images(req: DescribeImagesRequest) -> dict:
    result = await _run(
        "describe-images",
        req.workspace_id,
        lambda: C.describe_images_json(images=[i.model_dump() for i in req.images], prompt=req.prompt, schema=req.schema_),
    )
    return {"result": result}


class OcrRequest(Base):
    data_b64: str
    mime_type: str = Field(pattern="^(application/pdf|image/png|image/jpeg|image/webp)$")


@router.post("/ocr")
async def ocr(req: OcrRequest) -> dict:
    return {"text": await _run("ocr", req.workspace_id, lambda: C.ocr_document(data_b64=req.data_b64, mime_type=req.mime_type))}


# ------------------------------------------------------------------ prompt-based generators
class ContentIdeasRequest(WithVoice):
    product: str | None = None
    goal: str | None = None
    audience: str | None = None
    platform: str | None = None


@router.post("/content-ideas")
async def content_ideas(req: ContentIdeasRequest) -> dict:
    details = req.model_dump(include={"product", "goal", "audience", "platform"})
    return {"result": await _run("content-ideas", req.workspace_id, lambda: C.generate_content_ideas(details, req.voice))}


class TopicSocialPackRequest(WithVoice):
    topic: str = ""
    product: str | None = None
    audience: str | None = None
    platforms: list[str] | None = None
    post_count: int | None = None
    format_hint: str | None = None


@router.post("/topic-social-pack")
async def topic_social_pack(req: TopicSocialPackRequest) -> dict:
    result = await _run(
        "topic-social-pack",
        req.workspace_id,
        lambda: C.generate_topic_social_pack(
            topic=req.topic,
            product=req.product or "",
            audience=req.audience or "",
            platforms=req.platforms,
            post_count=req.post_count,
            format_hint=req.format_hint or "",
            voice=req.voice,
        ),
    )
    return {"result": result}


class SocialReplyRequest(WithVoice):
    platform: str | None = None
    customerComment: str = ""


@router.post("/social-reply")
async def social_reply(req: SocialReplyRequest) -> dict:
    details = {"platform": req.platform, "customerComment": req.customerComment}
    return {"result": await _run("social-reply", req.workspace_id, lambda: C.generate_social_reply(details, req.voice))}


class ProductShowcaseRequest(Base):
    product_name: str


@router.post("/product-showcase")
async def product_showcase(req: ProductShowcaseRequest) -> dict:
    return {"result": await _run("product-showcase", req.workspace_id, lambda: C.generate_product_showcase(req.product_name))}


class CampaignPlanRequest(WithVoice):
    brief: str = ""


@router.post("/campaign-plan")
async def campaign_plan(req: CampaignPlanRequest) -> dict:
    return {"result": await _run("campaign-plan", req.workspace_id, lambda: C.generate_campaign_plan(req.brief, req.voice))}


class HistoryMessage(BaseModel):
    role: str
    text: str


class CopilotRequest(WithVoice):
    history: list[HistoryMessage] = []
    message: str


@router.post("/copilot-chat")
async def copilot_chat(req: CopilotRequest) -> dict:
    history = [m.model_dump() for m in req.history]
    return {"result": await _run("copilot-chat", req.workspace_id, lambda: C.chat_with_copilot(history, req.message, req.voice))}


class LinkedInPostsRequest(WithVoice):
    source_type: str = "ai-guided"
    data: dict[str, Any] | None = None
    preferences: dict[str, Any] | None = None
    post_count: int = Field(default=3, ge=1, le=20)


@router.post("/linkedin-posts")
async def linkedin_posts(req: LinkedInPostsRequest) -> dict:
    result = await _run(
        "linkedin-posts",
        req.workspace_id,
        lambda: C.generate_linkedin_posts(
            source_type=req.source_type, data=req.data, preferences=req.preferences, post_count=req.post_count, voice=req.voice
        ),
    )
    return {"result": result}


class LinkedInImageRequest(Base):
    image_prompt: str


@router.post("/linkedin-image")
async def linkedin_image(req: LinkedInImageRequest) -> dict:
    return {"image_url": await _run("linkedin-image", req.workspace_id, lambda: C.generate_linkedin_image(req.image_prompt))}


class InsightsRequest(Base):
    posts: list[dict[str, Any]] = []


@router.post("/insights")
async def insights(req: InsightsRequest) -> dict:
    return {"result": await _run("insights", req.workspace_id, lambda: C.generate_insights(req.posts))}


class GeoRequest(Base):
    prompt: str


@router.post("/geo-citation-sample")
async def geo_citation_sample(req: GeoRequest) -> dict:
    return {"result": await _run("geo", req.workspace_id, lambda: C.run_geo_citation_sample(req.prompt))}
