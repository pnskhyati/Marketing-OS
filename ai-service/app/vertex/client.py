"""Gemini / Vertex AI access, ported from backend/vertexAi.js.

Every model call goes through ONE object, the *backend* (`GeminiBackend`), so tests swap it with
`set_backend(fake)` and never touch the network. The backend speaks a small neutral format:

  contents: [{"role": "user", "parts": [{"text": str} | {"inline": {"mime_type", "data_b64"}}]}] | str
  config:   plain dict, snake_case keys (system_instruction, response_schema, thinking_config, tools, ...)
  result:   {"text", "images": [{"mime_type","data_b64"}], "function_calls": [{"name","args"}], "grounding": dict|None}
"""
from __future__ import annotations

import base64
import logging
import os
from dataclasses import dataclass
from typing import Any, Protocol

from . import prompts as P
from .errors import RATE_LIMIT_RE, NotConfiguredError, UpstreamError, parse_model_json

log = logging.getLogger("ai-service.vertex")


# ------------------------------------------------------------------ settings (read from env on every call)
@dataclass(frozen=True)
class VertexEnv:
    location: str
    project: str
    gemini_api_key: str
    vertex_api_key: str
    use_gemini_api: bool
    force_vertex: bool
    text_model: str
    image_model: str


def _truthy(name: str) -> bool:
    return os.environ.get(name) == "true"


def load_env() -> VertexEnv:
    project = os.environ.get("VERTEX_PROJECT_ID") or os.environ.get("GOOGLE_CLOUD_PROJECT") or ""
    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    use_gemini = _truthy("GEMINI_USE_GEMINI_API") and not os.environ.get("GEMINI_USE_VERTEX") and not os.environ.get("VERTEX_USE_VERTEX")
    force_vertex = _truthy("GEMINI_USE_VERTEX") or _truthy("VERTEX_USE_VERTEX") or (bool(project) and not use_gemini)
    text_model = os.environ.get("VERTEX_TEXT_MODEL") or (
        "gemini-3.8-flash" if (use_gemini and gemini_key) else "gemini-3-flash-preview"
    )
    return VertexEnv(
        location=os.environ.get("VERTEX_LOCATION") or os.environ.get("GOOGLE_CLOUD_LOCATION") or "us-central1",
        project=project,
        gemini_api_key=gemini_key,
        vertex_api_key=os.environ.get("VERTEX_API_KEY", ""),
        use_gemini_api=use_gemini,
        force_vertex=force_vertex,
        text_model=text_model,
        image_model=os.environ.get("VERTEX_IMAGE_MODEL") or "gemini-2.5-flash-image",
    )


_GEMINI_API_LEGACY = {"gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash", "gemini-3.8-flash"}
_VERTEX_UNAVAILABLE = {
    "gemini-flash-latest",
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
    "gemini-2.0-flash-001",
}


def resolve_text_model(env: VertexEnv | None = None) -> str:
    env = env or load_env()
    if env.use_gemini_api and env.gemini_api_key and not env.force_vertex:
        return "gemini-3.8-flash" if env.text_model in _GEMINI_API_LEGACY else env.text_model
    # Agent Platform: gemini-2.5-* is not published in many projects; use gemini-3-flash-preview.
    return "gemini-3-flash-preview" if env.text_model in _VERTEX_UNAVAILABLE else env.text_model


def auth_hint(env: VertexEnv | None = None) -> str:
    env = env or load_env()
    if env.use_gemini_api and env.gemini_api_key:
        return "Using GEMINI_API_KEY (Google AI API, not Vertex predict)."
    if env.vertex_api_key and env.force_vertex:
        return "Using VERTEX_API_KEY (Vertex express)."
    if env.project:
        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            return "Using VERTEX_PROJECT_ID + service account file (GOOGLE_APPLICATION_CREDENTIALS)."
        return "Using VERTEX_PROJECT_ID + Application Default Credentials (gcloud auth application-default login). No JSON key required."
    return "Set VERTEX_PROJECT_ID in .env.local and run: gcloud auth application-default login"


def get_status() -> dict:
    env = load_env()
    if env.use_gemini_api and env.gemini_api_key:
        mode = "gemini-api-key"
    elif env.project:
        mode = "vertex-adc"
    elif env.vertex_api_key:
        mode = "vertex-api-key"
    else:
        mode = "unconfigured"
    return {
        "configured": bool(env.project or env.gemini_api_key or env.vertex_api_key),
        "mode": mode,
        "project": env.project or None,
        "location": env.location,
        "textModel": resolve_text_model(env),
        "imageModel": env.image_model,
        "authHint": auth_hint(env),
    }


NOT_CONFIGURED_MESSAGE = (
    "Vertex AI is not configured. Set VERTEX_PROJECT_ID in .env.local, run gcloud auth application-default login, "
    "or set VERTEX_API_KEY."
)


# ------------------------------------------------------------------ the injectable backend
class GeminiBackend(Protocol):
    async def generate_content(self, *, model: str, contents: Any, config: dict) -> dict: ...

    async def generate_images(self, *, model: str, prompt: str) -> str | None: ...


def _to_sdk_contents(contents: Any) -> Any:
    if isinstance(contents, str):
        return contents
    out = []
    for c in contents:
        parts = []
        for p in c["parts"]:
            if "inline" in p:
                parts.append({"inline_data": {"mime_type": p["inline"]["mime_type"], "data": base64.b64decode(p["inline"]["data_b64"])}})
            else:
                parts.append({"text": p["text"]})
        out.append({"role": c["role"], "parts": parts})
    return out


class SdkBackend:
    """Real google-genai backend. Built lazily so importing the module needs no credentials."""

    def __init__(self) -> None:
        self._client = None

    def _get_client(self):
        if self._client is not None:
            return self._client
        from google import genai  # imported lazily: tests never need it

        env = load_env()
        if env.use_gemini_api and env.gemini_api_key:
            self._client = genai.Client(api_key=env.gemini_api_key)
        elif env.vertex_api_key and env.force_vertex:
            kw: dict = {"vertexai": True, "api_key": env.vertex_api_key}
            if env.project:
                kw.update(project=env.project, location=env.location)
            self._client = genai.Client(**kw)
        elif env.project:
            if not os.environ.get("GOOGLE_CLOUD_PROJECT"):
                os.environ["GOOGLE_CLOUD_PROJECT"] = env.project
            if not os.environ.get("GOOGLE_CLOUD_QUOTA_PROJECT"):
                os.environ["GOOGLE_CLOUD_QUOTA_PROJECT"] = env.project
            self._client = genai.Client(vertexai=True, project=env.project, location=env.location)
        else:
            raise NotConfiguredError(NOT_CONFIGURED_MESSAGE)
        return self._client

    async def generate_content(self, *, model: str, contents: Any, config: dict) -> dict:
        client = self._get_client()
        try:
            resp = await client.aio.models.generate_content(model=model, contents=_to_sdk_contents(contents), config=config or None)
        except NotConfiguredError:
            raise
        except Exception as err:  # SDK/transport errors: surface as an upstream failure
            raise UpstreamError(str(err), rate_limited=bool(RATE_LIMIT_RE.search(str(err)))) from err
        return _normalize_response(resp)

    async def generate_images(self, *, model: str, prompt: str) -> str | None:
        client = self._get_client()
        res = await client.aio.models.generate_images(model=model, prompt=prompt, config={"number_of_images": 1})
        images = getattr(res, "generated_images", None) or []
        data = images[0].image.image_bytes if images and images[0].image else None
        return base64.b64encode(data).decode() if data else None


def _normalize_response(resp: Any) -> dict:
    cand = (getattr(resp, "candidates", None) or [None])[0]
    parts = list(getattr(getattr(cand, "content", None), "parts", None) or [])
    try:
        text = (resp.text or "").strip()
    except Exception:  # .text raises when there are no text parts
        text = ""
    if not text:
        text = next(((p.text or "") for p in parts if getattr(p, "text", None)), "").strip()
    images = []
    for p in parts:
        inline = getattr(p, "inline_data", None)
        if inline is not None and inline.data:
            images.append({"mime_type": inline.mime_type or "image/png", "data_b64": base64.b64encode(inline.data).decode()})
    calls = [{"name": c.name, "args": dict(c.args or {})} for c in (getattr(resp, "function_calls", None) or [])]
    grounding = getattr(cand, "grounding_metadata", None)
    return {
        "text": text,
        "images": images,
        "function_calls": calls,
        "grounding": grounding.model_dump(mode="json", by_alias=True, exclude_none=True) if grounding is not None else None,
    }


_backend: GeminiBackend | None = None


def get_backend() -> GeminiBackend:
    global _backend
    if _backend is None:
        _backend = SdkBackend()
    return _backend


def set_backend(backend: GeminiBackend | None) -> None:
    """Swap the model backend (tests). `None` restores the real one."""
    global _backend
    _backend = backend


# ------------------------------------------------------------------ core calls
def _text_config(*, system_instruction=None, response_schema=None, tools=None, thinking_level=None) -> dict:
    cfg: dict = {}
    if thinking_level:
        cfg["thinking_config"] = {"thinking_level": thinking_level}
    if system_instruction:
        cfg["system_instruction"] = system_instruction
    if response_schema:
        cfg["response_mime_type"] = "application/json"
        cfg["response_schema"] = response_schema
    if tools:
        cfg["tools"] = tools
    return cfg


async def generate_text(prompt: str, *, system_instruction=None, response_schema=None, tools=None, thinking_level=None) -> dict:
    """Returns the normalized response (`text`, `grounding`, ...)."""
    return await get_backend().generate_content(
        model=resolve_text_model(),
        contents=prompt,
        config=_text_config(
            system_instruction=system_instruction, response_schema=response_schema, tools=tools, thinking_level=thinking_level
        ),
    )


async def generate_json(prompt: str, response_schema=None, system_instruction=None, *, thinking_level=None):
    res = await generate_text(
        prompt, system_instruction=system_instruction, response_schema=response_schema, thinking_level=thinking_level
    )
    return parse_model_json(res["text"])


async def ocr_document(*, data_b64: str, mime_type: str, timeout_ms: int | None = None) -> str:
    """Transcribe a scanned PDF / image. Returns "" when the model reports NO_TEXT."""
    timeout = timeout_ms or int(os.environ.get("OCR_TIMEOUT_MS") or 60_000)
    res = await get_backend().generate_content(
        model=resolve_text_model(),
        contents=[{"role": "user", "parts": [{"inline": {"mime_type": mime_type, "data_b64": data_b64}}, {"text": P.OCR_PROMPT}]}],
        config={"temperature": 0, "http_options": {"timeout": timeout}},
    )
    text = res["text"].strip()
    return "" if text == "NO_TEXT" else text


async def describe_images_json(*, images: list[dict], prompt: str, schema: dict):
    parts = [{"inline": {"mime_type": i["mime_type"], "data_b64": i["data"]}} for i in images] + [{"text": prompt}]
    res = await get_backend().generate_content(
        model=resolve_text_model(),
        contents=[{"role": "user", "parts": parts}],
        config={"temperature": 0.2, "response_mime_type": "application/json", "response_schema": schema, "http_options": {"timeout": 90_000}},
    )
    return parse_model_json(res["text"])


async def generate_image(prompt: str, style: dict | None = None, aspect_ratio: str | None = None) -> str:
    """Returns a data URL. Falls back to Imagen. A rate limit stays recognisable (UpstreamError.rate_limited)."""
    backend = get_backend()
    env = load_env()
    full_prompt = P.build_image_prompt(prompt, style)
    ref_parts = [{"inline": {"mime_type": r["mime_type"], "data_b64": r["data"]}} for r in ((style or {}).get("refs") or [])]
    contents = [{"role": "user", "parts": [*ref_parts, {"text": full_prompt}]}]

    async def request(extra: dict | None = None) -> dict:
        return await backend.generate_content(
            model=env.image_model,
            contents=contents,
            config={"response_modalities": ["IMAGE", "TEXT"], **(extra or {})},
        )

    primary: Exception | None = None
    try:
        if aspect_ratio:
            # The shape matters (Instagram rejects tall images), but never lose an image over it.
            try:
                resp = await request({"image_config": {"aspect_ratio": aspect_ratio}})
            except Exception as err:
                if RATE_LIMIT_RE.search(str(err)):
                    raise
                log.warning("aspect ratio not accepted, retrying without it: %s", str(err)[:120])
                resp = await request()
        else:
            resp = await request()
        if resp["images"]:
            img = resp["images"][0]
            return f"data:{img['mime_type'] or 'image/png'};base64,{img['data_b64']}"
        log.warning("Image model returned no image parts")
    except NotConfiguredError:
        raise
    except Exception as err:
        primary = err
        log.warning("Image model generateContent failed, trying Imagen: %s", err)

    for model in [m for m in (os.environ.get("VERTEX_IMAGEN_MODEL"), "imagen-4.0-generate-001", "imagen-3.0-generate-002") if m]:
        try:
            b64 = await backend.generate_images(model=model, prompt=full_prompt)
            if b64:
                return f"data:image/png;base64,{b64}"
        except NotConfiguredError:
            raise
        except Exception as err:
            log.error("Imagen (%s) failed: %s", model, err)

    if primary is not None and RATE_LIMIT_RE.search(str(primary)):
        raise UpstreamError(
            f"Image generation is rate-limited right now (RESOURCE_EXHAUSTED): {str(primary)[:160]}", rate_limited=True
        )
    raise UpstreamError("Failed to generate image via Vertex AI")


# ------------------------------------------------------------------ generators (voice is supplied by the caller)
async def generate_content_ideas(details: dict, voice: str = ""):
    return await generate_json(P.build_content_ideas_prompt(details, voice), P.CONTENT_GENERATION_SCHEMA)


async def generate_topic_social_pack(
    *, topic="", product="", audience="", platforms=None, post_count=None, format_hint="", voice=""
) -> dict:
    platform_list = list(platforms) if platforms else list(P.DEFAULT_PLATFORMS)
    try:
        wanted = int(post_count or 0)
    except (TypeError, ValueError):
        wanted = 0
    count = min(max(wanted or len(platform_list), 1), 8)
    multi = len(platform_list) > 1
    prompt = P.build_topic_pack_prompt(topic, product, audience, format_hint, platform_list, count)
    parsed = await generate_json(prompt, P.TOPIC_SOCIAL_PACK_SCHEMA, P.topic_pack_system(voice))
    raw_posts = parsed.get("posts") if isinstance(parsed, dict) and isinstance(parsed.get("posts"), list) else []
    posts = [
        {**post, "content": P.normalize_topic_social_post_content(post.get("platform"), post.get("content"))}
        for post in raw_posts[: len(platform_list) if multi else count]
    ]
    parsed = parsed if isinstance(parsed, dict) else {}
    return {
        "topicSummary": parsed.get("topicSummary") or str(topic or "")[:120],
        "nicheAudience": parsed.get("nicheAudience") or audience or "",
        "posts": posts,
    }


async def generate_social_reply(details: dict, voice: str = ""):
    return await generate_json(
        P.build_social_reply_prompt(details.get("platform"), details.get("customerComment"), voice), P.SOCIAL_REPLY_SCHEMA
    )


async def generate_product_showcase(product_name: str):
    return await generate_json(P.build_product_showcase_prompt(product_name), P.PRODUCT_SHOWCASE_SCHEMA)


async def generate_campaign_plan(brief: str, voice: str = ""):
    return await generate_json(P.build_campaign_plan_prompt(brief, voice), P.CAMPAIGN_PLAN_SCHEMA)


async def chat_with_copilot(history: list[dict] | None, new_message: str, voice: str = "") -> dict:
    contents = [{"role": m["role"], "parts": [{"text": m["text"]}]} for m in (history or [])]
    contents.append({"role": "user", "parts": [{"text": new_message}]})
    res = await get_backend().generate_content(
        model=resolve_text_model(),
        contents=contents,
        config={
            "system_instruction": P.copilot_system(voice),
            "tools": [{"function_declarations": [P.DISPLAY_CHART_DECLARATION]}],
        },
    )
    text_reply = res["text"] or ""
    chart_data = None
    calls = res.get("function_calls") or []
    if calls and calls[0]["name"] == "displayChart":
        chart_data = calls[0]["args"]
        if not text_reply:
            text_reply = f"Here is a chart for: {(chart_data or {}).get('title') or 'comparison'}"
    out = {"textReply": text_reply, "sources": []}
    if chart_data is not None:
        out["chartData"] = chart_data
    return out


async def generate_linkedin_posts(
    *, source_type="ai-guided", data=None, preferences=None, post_count=3, voice=""
) -> list:
    prompt = P.build_linkedin_prompt(source_type, data, preferences, post_count)
    parsed = await generate_json(prompt, P.LINKEDIN_POST_SCHEMA, P.linkedin_system(voice))
    return (parsed if isinstance(parsed, list) else [])[:post_count]


async def generate_linkedin_image(image_prompt: str) -> str:
    return await generate_image(P.linkedin_image_prompt(image_prompt))


async def generate_insights(posts: list[dict] | None):
    return await generate_json(P.build_insights_prompt(posts), P.INSIGHTS_SCHEMA)


async def run_geo_citation_sample(user_prompt: str) -> dict:
    res = await generate_text(str(user_prompt or "").strip(), system_instruction=P.GEO_SYSTEM, tools=[{"google_search": {}}])
    meta = res.get("grounding") or {}
    sources = [
        {"title": str((c.get("web") or {}).get("title") or ""), "uri": str((c.get("web") or {}).get("uri") or "")}
        for c in (meta.get("groundingChunks") or [])
    ]
    sources = [s for s in sources if s["title"] or s["uri"]]
    queries = meta.get("webSearchQueries") or []
    return {"text": str(res.get("text") or ""), "sources": sources, "queries": queries, "searched": bool(sources or queries)}
