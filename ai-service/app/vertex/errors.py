"""Error types, model-JSON parsing and user-facing Vertex error hints."""
from __future__ import annotations

import json
import os
import re


class NotConfiguredError(Exception):
    """No usable Gemini/Vertex credentials. Maps to HTTP 503."""


class UpstreamError(Exception):
    """The model API failed. Maps to HTTP 502 (429 when `rate_limited`)."""

    def __init__(self, message: str, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited


class ModelJsonError(UpstreamError):
    """The model answered, but not with valid JSON."""


RATE_LIMIT_RE = re.compile(r"429|RESOURCE_EXHAUSTED|quota", re.IGNORECASE)


def strip_json_text(raw: object) -> str:
    text = str(raw or "").replace("﻿", "").strip()
    fenced = re.match(r"^```(?:json)?\s*([\s\S]*?)```$", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    return text.replace("﻿", "")


def parse_model_json(raw: object):
    text = strip_json_text(raw)
    if not text:
        raise ModelJsonError("Empty AI response")
    try:
        return json.loads(text)
    except ValueError as err:
        raise ModelJsonError(f"Model returned invalid JSON: {err}") from err


def _project() -> str:
    return os.environ.get("VERTEX_PROJECT_ID") or os.environ.get("GOOGLE_CLOUD_PROJECT") or ""


def format_vertex_error(err: object) -> str:
    """User-facing hint from Vertex / Google API errors (billing, IAM, ADC)."""
    project = _project()
    message = str(err.args[0]) if isinstance(err, BaseException) and err.args else str(err)
    raw = strip_json_text(message)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw
    inner = (parsed.get("error") or {}) if isinstance(parsed, dict) else {}
    msg = (inner.get("message") if isinstance(inner, dict) else None) or raw
    if re.search(r"billing", msg, re.I):
        m = re.search(r"project #(\S+)", msg)
        wrong = m.group(1) if m else None
        if wrong and project and wrong != project:
            hint = (
                f' Your .env.local uses VERTEX_PROJECT_ID={project}, but Google billed project "{wrong}" '
                f"(stale ADC quota). Run: gcloud auth application-default set-quota-project {project}"
            )
        else:
            hint = f' Link billing to project "{project or "your project"}" and enable aiplatform.googleapis.com.'
        return f"{msg}{hint}"
    if re.search(r"aiplatform\.endpoints\.predict|IAM_PERMISSION_DENIED", msg, re.I):
        return (
            f"{msg} If you already have Owner/Vertex AI User, complete **billing account verification** for "
            "tecavy - marketing os, then wait 15 min. Or use GEMINI_API_KEY (Google AI API) in .env.local. "
            f"IAM: https://console.cloud.google.com/iam-admin/iam?project={project or 'marketing-os-513012'}"
        )
    if re.search(r'prepayment credits|402|"code":402', msg, re.I):
        return (
            f"{msg} Open https://ai.studio/projects → link billing or add prepay credits for the API key project. "
            "Until then, generation cannot run (this is billing, not Nexora code)."
        )
    if re.search(r"no longer available|models/gemini", msg, re.I):
        return f"{msg} Set VERTEX_TEXT_MODEL=gemini-2.5-flash in .env.local and restart the backend."
    if re.search(r"Publisher model.*was not found", msg, re.I):
        return (
            f"{msg} For Agent Platform on project \"{project or 'marketing-os-513012'}\", set VERTEX_LOCATION=global "
            "and VERTEX_TEXT_MODEL=gemini-3-flash-preview in .env.local, restart the backend. "
            "See https://docs.cloud.google.com/gemini-enterprise-agent-platform/resources/locations"
        )
    return msg
