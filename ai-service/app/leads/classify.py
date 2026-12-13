"""Growth-agent decisions and the model-backed classification step.

Deterministic part (ported from backend/leadGrowthAgent.js): blend the rules score with the model's
proposal and decide capture / handoff. Model part: an injectable async generator (see llm.py), so
nothing here fabricates a classification when the model is unavailable.
"""
from __future__ import annotations

from typing import Any

from ._js import MISSING, clamp, is_finite, js_number, js_or, js_re, js_round, js_str, js_trim, js_truthy
from .llm import JsonGenerator
from .scoring import (
    HANDOFF_INTENTS, INTENTS, PRAISE_PATTERN, band_from_score, calculate_rule_score, decide_inbound_action,
    detect_score_signals, input_guardrail, score_band_from_score, should_capture_lead, temperature_from_band,
    temperature_from_score,
)

def social_comment_score(
    text: Any, llm_score: Any = MISSING, llm_temperature: Any = MISSING, temperature_fallback: bool = True
) -> dict:
    """Blend rules and model score for a public comment/mention (Facebook, Instagram, X).

    Mirrors scoreComment() in facebook.js / instagram.js / x.js. When the model gave no usable score:
    Facebook/Instagram fall back by temperature (hot 85, cold 25, else 55); X always uses 55
    (`temperature_fallback=False`).
    """
    signals = detect_score_signals(text)
    is_praise = bool(PRAISE_PATTERN.search(js_trim(js_str(text))))
    intent = "SOCIAL_ENGAGEMENT" if is_praise else "GENERAL_QUERY"
    raw_temp = ""
    if llm_temperature is not MISSING and js_truthy(llm_temperature):
        raw_temp = js_str(llm_temperature).lower() if temperature_fallback else llm_temperature
    temp = raw_temp if raw_temp in ("hot", "warm", "cold") else "warm"
    n = js_number(llm_score)
    if is_finite(n):
        model_score = int(clamp(js_round(n), 0, 100))
    elif temperature_fallback:
        model_score = 85 if temp == "hot" else 25 if temp == "cold" else 55
    else:
        model_score = 55
    score = js_round(calculate_rule_score(signals) * 0.5 + model_score * 0.5)
    return {
        "intent": intent,
        "score": score,
        "scoreBand": score_band_from_score(score),
        "temperature": temperature_from_score(score),
        "captureLead": should_capture_lead(intent, text, signals, 0.9 if is_praise else 0.5),
    }


_GROWTH_HANDOFF = js_re(r"\b(complaint|refund|lawyer|speak to (a )?human|talk to (a )?person)\b")


def growth_decide(message: Any, decided: dict) -> dict:
    """Final growth-agent decision from the model's proposal (`decided`) and the raw user message.

    Mirrors the post-model block of leadGrowthAgent.chat().
    """
    signals = detect_score_signals(message)  # JS calls detectSignals(message) with no history
    rule_score = calculate_rule_score(signals)
    llm_n = js_number(decided.get("leadScore", MISSING))
    llm_score = int(clamp(js_round(llm_n), 0, 100)) if is_finite(llm_n) else 40
    score = js_round(rule_score * 0.35 + llm_score * 0.65)
    band = band_from_score(score)
    temperature = temperature_from_band(band)

    conf = decided.get("intentConfidence", MISSING)
    capture = (
        js_truthy(decided.get("captureLead"))
        or should_capture_lead(
            decided.get("intent"), message, signals, 0 if conf is MISSING else conf
        )
        or score >= 45
    )
    intent_str = js_str(js_or(decided.get("intent"), ""))
    needs_handoff = (
        js_truthy(decided.get("needsHandoff"))
        or intent_str in HANDOFF_INTENTS
        or bool(_GROWTH_HANDOFF.search(js_str(message)))
    )
    return {
        "signals": signals,
        "ruleScore": rule_score,
        "leadScore": score,
        "leadTemperature": temperature,
        "scoreBand": band,
        "captureLead": capture,
        "needsHandoff": needs_handoff,
        "conversationState": "HUMAN_REQUIRED" if needs_handoff else "AI_ACTIVE",
    }


# ---------------------------------------------------------------- model step
def response_schema() -> dict:
    """The structured-output schema the engagement agent asks the model for (agentFramework.buildResponseSchema)."""
    s = {"type": "STRING"}
    return {
        "type": "OBJECT",
        "properties": {
            "reply": s,
            "intent": {"type": "STRING", "enum": INTENTS},
            "intentConfidence": {"type": "NUMBER"},
            "needsHandoff": {"type": "BOOLEAN"},
            "handoffReason": s,
            "captureLead": {"type": "BOOLEAN"},
            "leadTemperature": {"type": "STRING", "enum": ["hot", "warm", "cold"]},
            "leadScore": {"type": "NUMBER"},
            "scoreBand": {"type": "STRING", "enum": ["cold", "warm", "hot", "very_hot"]},
            "intentSummary": s,
            "nextBestAction": s,
            "emailSubject": s,
            "emailBody": s,
            "usedDocIds": {"type": "ARRAY", "items": s},
        },
        "required": [
            "reply", "intent", "intentConfidence", "needsHandoff", "handoffReason", "captureLead",
            "leadTemperature", "leadScore", "scoreBand", "intentSummary", "nextBestAction",
            "emailSubject", "emailBody", "usedDocIds",
        ],
    }


def build_transcript(history: list[dict] | None, latest_user: str | None) -> str:
    lines = []
    for m in history or []:
        role = "Customer" if m.get("role") == "user" else "Agent"
        lines.append(f"{role}: {m.get('text')}")
    if latest_user:
        lines.append(f"Customer: {latest_user}")
    return "\n".join(lines)


async def classify_message(
    generator: JsonGenerator,
    *,
    message: str,
    history: list[dict] | None = None,
    visitor_name: str | None = None,
    previous_score: Any = 0,
    system_instruction: str,
    retrieved_count: int = 0,
    run_id: str = "",
    handoff_email: str = "",
) -> dict:
    """Classify intent via the model, then let the deterministic policy decide.

    `system_instruction` is assembled by the caller (it contains tenant knowledge, voice and
    guardrail text). Raises ModelUnavailable / ModelFailure from the generator — never invents a result.
    """
    guard = input_guardrail(message)
    user_message = guard["sanitized"]
    prompt = (
        f"Visitor: {visitor_name or 'Guest'}\n"
        f"Handoff inbox: {handoff_email or '(not configured)'}\n"
        f"Run: {run_id}\n\n"
        f"Conversation:\n{build_transcript(history, user_message)}\n\n"
        f'Latest message: """{user_message}"""\n\n'
        "Return JSON proposal only. Policy will authorize."
    )
    parsed = await generator(prompt, response_schema(), system_instruction, thinking_level="LOW")
    decided = decide_inbound_action(
        parsed=parsed, message=user_message, history=history, previous_score=previous_score,
        retrieved_count=retrieved_count, opt_out=guard["optOut"],
    )
    return {"input": guard, "proposal": parsed, "decision": decided}


GROWTH_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "reply": {"type": "STRING"},
        "intent": {"type": "STRING"},
        "intentConfidence": {"type": "NUMBER"},
        "captureLead": {"type": "BOOLEAN"},
        "leadTemperature": {"type": "STRING", "enum": ["hot", "warm", "cold"]},
        "leadScore": {"type": "NUMBER"},
        "scoreBand": {"type": "STRING", "enum": ["cold", "warm", "hot", "very_hot"]},
        "intentSummary": {"type": "STRING"},
        "nextBestAction": {"type": "STRING"},
        "askedFor": {"type": "ARRAY", "items": {"type": "STRING"}},
        "missingFields": {"type": "ARRAY", "items": {"type": "STRING"}},
        "ctaUsed": {"type": "STRING"},
        "needsHandoff": {"type": "BOOLEAN"},
        "handoffReason": {"type": "STRING"},
    },
    "required": [
        "reply", "intent", "intentConfidence", "captureLead", "leadTemperature", "leadScore",
        "scoreBand", "intentSummary", "nextBestAction", "askedFor", "missingFields", "ctaUsed",
        "needsHandoff", "handoffReason",
    ],
}


async def growth_reply(
    generator: JsonGenerator,
    *,
    message: str,
    history: list[dict] | None = None,
    visitor_name: str | None = None,
    channel: str = "web",
    system_instruction: str,
    bot_name: str = "Ava",
    company_name: str = "Tecavy",
) -> dict:
    """Growth agent turn: model proposes, deterministic rules own the final score/handoff."""
    guard = input_guardrail(message)
    user_message = guard["sanitized"]
    history_block = "\n".join(
        f"{'Prospect' if m.get('role') == 'user' else 'Agent'}: {m.get('text')}" for m in (history or [])[-10:]
    )
    prompt = (
        f"Conversation so far:\n{history_block or '(new chat)'}\n\n"
        f"Prospect: {user_message}\n\n"
        f"Respond as {bot_name}. Maximize lead progress this turn."
    )
    decided = await generator(prompt, GROWTH_SCHEMA, system_instruction, thinking_level="LOW")
    final = growth_decide(user_message, decided)
    reply = js_str(js_or(decided.get("reply"), "")).strip() or (
        f"Happy to help — what's the main thing you need from {company_name}?"
    )
    conf = js_number(decided.get("intentConfidence", MISSING))
    return {
        "input": guard,
        "reply": reply,
        "intent": js_or(decided.get("intent"), "LEAD_INTEREST"),
        "intentConfidence": conf if is_finite(conf) and conf != 0 else 0.5,
        "intentSummary": js_or(decided.get("intentSummary"), "Lead growth conversation"),
        "nextBestAction": js_or(decided.get("nextBestAction"), "Ask for contact + preferred time"),
        "askedFor": js_or(decided.get("askedFor"), []),
        "missingFields": js_or(decided.get("missingFields"), []),
        "ctaUsed": js_or(decided.get("ctaUsed"), ""),
        "handoffReason": js_or(decided.get("handoffReason"), ""),
        "agent": "lead_growth",
        **final,
    }
