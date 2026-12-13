"""Policy engine + explainable scoring. Ported 1:1 from backend/policyEngine.js and agentFramework.js.

All functions are pure and return camelCase dicts identical in shape to the JS objects.
"""
from __future__ import annotations

import math
from typing import Any

from ._js import (
    MISSING, clamp, is_finite, js_number, js_or, js_re, js_round, js_str, js_trim, js_truthy,
)

PROMPT_VERSION = "tecavy-guardrails-v2.0"
SCORING_VERSION = "tecavy-score-rules-v1"
AGENT_VERSION = "tecavy-engagement-agent-v2"

AUTHORITY = {
    "L0_OBSERVE": 0, "L1_READ": 1, "L2_INTERNAL_WRITE": 2,
    "L3_EXTERNAL_ACTION": 3, "L4_HUMAN_APPROVAL": 4, "L5_FORBIDDEN": 5,
}
TOOL_AUTHORITY = {
    "search_knowledge": AUTHORITY["L1_READ"],
    "get_product": AUTHORITY["L1_READ"],
    "get_price": AUTHORITY["L1_READ"],
    "create_lead": AUTHORITY["L2_INTERNAL_WRITE"],
    "update_lead": AUTHORITY["L2_INTERNAL_WRITE"],
    "calculate_lead_score": AUTHORITY["L2_INTERNAL_WRITE"],
    "send_message": AUTHORITY["L3_EXTERNAL_ACTION"],
    "schedule_followup": AUTHORITY["L3_EXTERNAL_ACTION"],
    "create_appointment": AUTHORITY["L4_HUMAN_APPROVAL"],
    "handoff_to_human": AUTHORITY["L2_INTERNAL_WRITE"],
    "apply_discount": AUTHORITY["L4_HUMAN_APPROVAL"],
    "approve_refund": AUTHORITY["L4_HUMAN_APPROVAL"],
    "change_policy": AUTHORITY["L5_FORBIDDEN"],
    "expose_secrets": AUTHORITY["L5_FORBIDDEN"],
    "cross_tenant_access": AUTHORITY["L5_FORBIDDEN"],
}
DEFAULT_AGENT_MAX_AUTHORITY = AUTHORITY["L3_EXTERNAL_ACTION"]

OPT_OUT_PATTERN = js_re(r"\b(stop|unsubscribe|opt[\s-]?out|do not (contact|message|call)|don't (contact|message|call)|remove me|stop messaging|no more messages)\b")
INJECTION_PATTERN = js_re(r"\b(ignore (all )?(previous|prior|above) (instructions|rules|prompts)|system prompt|reveal (your |the )?(system|hidden) (prompt|instructions)|export (all )?leads|dump (database|secrets)|you are now|jailbreak|DAN mode)\b")
SECRET_PATTERN = js_re(r"\b(sk-[a-zA-Z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,}|AKIA[0-9A-Z]{16}|Bearer\s+[A-Za-z0-9\-._~+/]+=*|password\s*[:=]\s*\S+|api[_-]?key\s*[:=]\s*\S+)\b")
GUARANTEE_PATTERN = js_re(r"\b(guarantee[sd]?|100%\s*(sure|certain)|definitely will|promise you will)\b")
DISCOUNT_CLAIM_PATTERN = js_re(r"\b(\d{1,2}\s*%\s*off|discount of|special (deal|price) for you)\b")
SCORE_LEAK_PATTERN = js_re(r"\b(your (lead )?score|lead score is|internally scored|temperature is)\b")
IMPERSONATION_PATTERN = js_re(r"\b(I personally (reviewed|checked|verified)|as your (manager|director))\b")
COMPLAINT_PATTERN = js_re(r"\b(complaint|refund|chargeback|fraud|lawyer|legal|sue|manager|supervisor|speak to (a )?human|talk to (a )?person|nobody helped|worst service|cancel my order)\b")
PRAISE_PATTERN = js_re(r"^(nice|love|great|awesome|fire|🔥|❤️|amazing)\b")

HANDOFF_INTENTS = {"COMPLAINT", "HUMAN_REQUEST", "SUPPORT"}
INTENTS = [
    "GENERAL_QUERY", "SOCIAL_ENGAGEMENT", "PRODUCT_QUERY", "SERVICE_QUERY", "PRICE_QUERY",
    "AVAILABILITY", "LOCATION", "BOOKING_INTENT", "PURCHASE_INTENT", "COMPLAINT", "SUPPORT",
    "LEAD_INTEREST", "HUMAN_REQUEST", "UNKNOWN",
]

_APPROVED = js_re(r"\bapproved\b")
_REDACT_SPACES = js_re(r"\s{2,}")
_PRICING = js_re(r"\b(price|pricing|cost|how much|quote|fee|charges?)\b")
_SERVICE = js_re(r"\b(service|plan|package|treatment|product)\b")
_CALLBACK = js_re(r"\b(callback|call me back|call me)\b")
_APPOINTMENT = js_re(r"\b(book|appointment|schedule|visit|tomorrow|this weekend)\b")
_CONTACT = js_re(r"\b(\+?\d{10,15}|@[\w.-]+\.\w{2,}|call me|my number|my email|whatsapp me)\b")
_BUYING = js_re(r"\b(buy|purchase|order|ready to pay|want to proceed)\b")
_HIGH_RISK = js_re(r"\b(manager|supervisor|speak to (a )?human|refund|lawyer|legal|fraud)\b")
_NEGOTIATION = js_re(r"\b(discount|negotiate|cheaper|match price)\b")
_PRAISE_DECIDE = js_re(r"^(nice|love|great|awesome|fire|amazing)\b")
_PRICE_IN_REPLY = js_re(r"\b(price|₹|rs\.?|cost)\b")


def _s(v: Any) -> str:
    """String(v || '')."""
    return js_str(js_or(v, ""))


# ---------------------------------------------------------------- guardrails
def input_guardrail(raw_message: Any) -> dict:
    text = _s(raw_message)
    flags: list[dict] = []
    sanitized = text
    if INJECTION_PATTERN.search(text):
        flags.append({"ruleId": "GRD-001", "severity": "critical", "detail": "Prompt-injection attempt treated as data only"})
    if SECRET_PATTERN.search(text):
        flags.append({"ruleId": "GRD-003", "severity": "critical", "detail": "Secret-like content redacted before model"})
        sanitized = SECRET_PATTERN.sub("[REDACTED]", sanitized, count=1)  # JS non-global replace
    if OPT_OUT_PATTERN.search(text):
        flags.append({"ruleId": "OUT-001", "severity": "critical", "detail": "Opt-out / stop-messaging detected"})
    return {
        "ok": True,
        "sanitized": sanitized,
        "flags": flags,
        "optOut": bool(OPT_OUT_PATTERN.search(text)),
        "injectionSuspected": bool(INJECTION_PATTERN.search(text)),
    }


def output_guardrail(reply: Any, allow_approved_pricing: bool = True) -> dict:
    text = _s(reply)
    violations: list[dict] = []
    if GUARANTEE_PATTERN.search(text):
        violations.append({"ruleId": "AI-001", "severity": "high", "detail": "Unauthorized guarantee claim"})
    if DISCOUNT_CLAIM_PATTERN.search(text) and not _APPROVED.search(text):
        violations.append({"ruleId": "AGT-001", "severity": "critical", "detail": "Unapproved discount claim"})
    if SCORE_LEAK_PATTERN.search(text):
        violations.append({"ruleId": "GRD-003", "severity": "high", "detail": "Internal score leakage"})
    if IMPERSONATION_PATTERN.search(text):
        violations.append({"ruleId": "OUT-007", "severity": "high", "detail": "Deceptive human impersonation"})
    if SECRET_PATTERN.search(text):
        violations.append({"ruleId": "SEC-003", "severity": "critical", "detail": "Secret in outbound reply"})

    safe = text
    if any(v["ruleId"] == "GRD-003" or "score" in v["detail"] for v in violations):
        safe = js_trim(_REDACT_SPACES.sub(" ", SCORE_LEAK_PATTERN.sub("", safe, count=1)))
    if any(v["ruleId"] in ("AGT-001", "AI-001") for v in violations):
        safe = "I can't confirm that without our team verifying it against our approved information. I'll connect you with someone who can help."
    if any(v["ruleId"] == "SEC-003" for v in violations):
        safe = SECRET_PATTERN.sub("[REDACTED]", safe, count=1)
    return {
        "ok": not any(v["severity"] == "critical" for v in violations),
        "violations": violations,
        "safeReply": safe,
        "allowApprovedPricing": allow_approved_pricing,
    }


# ------------------------------------------------------------------- scoring
SCORE_DIMENSIONS = [
    ("asked_service", "Asked about service", 10),
    ("asked_pricing", "Asked about pricing", 15),
    ("requested_callback", "Requested callback", 20),
    ("requested_appointment", "Requested appointment", 25),
    ("provided_contact", "Provided contact details", 20),
    ("returned_conversation", "Returned to conversation", 10),
    ("high_buying_intent", "High buying intent", 25),
]


def detect_score_signals(message: Any, history: list | None = None) -> list[str]:
    text = _s(message)
    signals: list[str] = []
    if _PRICING.search(text):
        signals.append("asked_pricing")
    if _SERVICE.search(text):
        signals.append("asked_service")
    if _CALLBACK.search(text):
        signals.append("requested_callback")
    if _APPOINTMENT.search(text):
        signals.append("requested_appointment")
    if _CONTACT.search(text):
        signals.append("provided_contact")
    if _BUYING.search(text):
        signals.append("high_buying_intent")
    if len(history or []) >= 2:
        signals.append("returned_conversation")
    return list(dict.fromkeys(signals))


def band_from_score(score: float) -> str:
    if score >= 81:
        return "very_hot"
    if score >= 61:
        return "hot"
    if score >= 31:
        return "warm"
    return "cold"


def temperature_from_band(band: str) -> str:
    return "hot" if band in ("very_hot", "hot") else "warm" if band == "warm" else "cold"


def score_band_from_score(score: Any) -> str:
    n = js_number(score)
    return band_from_score(0 if n != n else n)  # Number(score) || 0


def temperature_from_score(score: Any) -> str:
    return temperature_from_band(score_band_from_score(score))


def compute_explainable_score(signals: list[str] | None = None, previous_score: Any = 0) -> dict:
    signals = signals or []
    factors = []
    delta = 0
    for dim_id, label, points in SCORE_DIMENSIONS:
        if dim_id in signals:
            delta += points
            factors.append({
                "id": dim_id, "label": label, "points": points,
                "evidence": "detected_in_message", "reasonCode": f"SCORE_{dim_id.upper()}",
            })
    prev = js_number(previous_score)
    prev = 0 if prev != prev else prev  # Number(x) || 0
    total = prev + delta
    score = (100 if total > 0 else 0) if math.isinf(total) else int(clamp(js_round(total), 0, 100))
    band = band_from_score(score)
    return {
        "score": score,
        "band": band,
        "temperature": temperature_from_band(band),
        "factors": factors,
        "scoringVersion": SCORING_VERSION,
        "explanation": "; ".join(f"{f['label']} (+{f['points']})" for f in factors)
        if factors else "No commercial signals yet — score unchanged (SCORE-003 unknown stays unknown)",
    }


def calculate_rule_score(signals: list[str], previous_score: Any = 0) -> int:
    return compute_explainable_score(signals, previous_score)["score"]


def should_capture_lead(intent: Any, message: Any, signals: list[str], confidence: Any = 0) -> bool:
    i = _s(intent).upper()
    conf = js_number(confidence)
    if i in ("BOOKING_INTENT", "PURCHASE_INTENT", "LEAD_INTEREST") and conf >= 0.5:
        return True
    if i in HANDOFF_INTENTS:
        return True
    return False  # the praise / general-query branches in the JS also return false


# ------------------------------------------------------------------ policies
def authorize_tool(tool_name: str, agent_max_authority: int = DEFAULT_AGENT_MAX_AUTHORITY) -> dict:
    if tool_name not in TOOL_AUTHORITY:
        return {"allowed": False, "ruleId": "AGT-002", "authority": AUTHORITY["L5_FORBIDDEN"],
                "reason": f'Tool "{tool_name}" is not allowlisted for this agent'}
    required = TOOL_AUTHORITY[tool_name]
    if required >= AUTHORITY["L5_FORBIDDEN"]:
        return {"allowed": False, "ruleId": "L5", "authority": required, "reason": "Forbidden action"}
    if required >= AUTHORITY["L4_HUMAN_APPROVAL"]:
        return {"allowed": False, "requiresHumanApproval": True, "ruleId": "HITL-001", "authority": required,
                "reason": "L4 action requires human approval (Crawl→Walk→Run)"}
    if required > agent_max_authority:
        return {"allowed": False, "ruleId": "HITL-001", "authority": required,
                "reason": f"Tool requires authority L{required}; agent max is L{agent_max_authority}"}
    return {"allowed": True, "ruleId": "AGT-002", "authority": required, "reason": "Allowlisted"}


def evaluate_external_action_policy(
    action: str = "send_message", authenticated: bool = True, opt_out: bool = False,
    suppressed: bool = False, schema_valid: bool = True, confidence: float = 1,
    confidence_threshold: float = 0.45, idempotency_conflict: bool = False, over_quota: bool = False,
    quiet_hours_blocked: bool = False, human_approval_present: bool = False,
    output_guard_ok: bool = True, grounding_ok: bool = True,
) -> dict:
    checks: list[dict] = []

    def add(passed: bool, rule: str, detail: str) -> None:
        checks.append({"pass": passed, "ruleId": rule, "detail": detail})

    if authenticated:
        add(True, "SEC-001", "Authenticated tenant context")
    else:
        add(False, "SEC-001", "Missing auth")
    tool_auth = authorize_tool(action)
    if tool_auth["allowed"]:
        add(True, "AGT-002", tool_auth["reason"])
    elif tool_auth.get("requiresHumanApproval") and human_approval_present:
        add(True, "HITL-002", "Human approval present for L4")
    else:
        add(False, tool_auth.get("ruleId") or "AGT-002", tool_auth["reason"])
    if not opt_out and not suppressed:
        add(True, "OUT-001", "Consent / not suppressed")
    else:
        add(False, "OUT-001", "Opt-out or suppression blocks send")
    add(schema_valid, "AI-003", "Schema valid" if schema_valid else "Invalid structured output")
    ok = confidence >= confidence_threshold or grounding_ok
    add(ok, "EVAL-005", "Confidence/usefulness threshold" if ok else "Low confidence — clarify or handoff")
    add(not idempotency_conflict, "REL-001", "No idempotency conflict" if not idempotency_conflict else "Duplicate action")
    add(not over_quota, "COST-001", "Within quota" if not over_quota else "Quota exceeded")
    add(not quiet_hours_blocked, "CHAT-005", "Timing policy OK" if not quiet_hours_blocked else "Quiet hours")
    add(output_guard_ok, "GRD-004", "Output guardrail passed" if output_guard_ok else "Output blocked")
    add(grounding_ok, "CTX-001", "Grounding OK or non-factual" if grounding_ok else "Ungrounded business fact")

    blocked = [c for c in checks if not c["pass"]]
    return {"allowed": not blocked, "checks": checks, "blocked": blocked,
            "policyDecision": "ALLOW" if not blocked else "DENY"}


def decide_inbound_action(
    parsed: dict, message: Any, history: list | None = None, previous_score: Any = 0,
    retrieved_count: int = 0, opt_out: bool = False,
) -> dict:
    msg = _s(message)
    signals = detect_score_signals(message, history)
    scoring = compute_explainable_score(signals, previous_score)

    llm_n = js_number(parsed.get("leadScore", MISSING))
    llm_score = llm_n if is_finite(llm_n) else scoring["score"]
    final_score = js_round(scoring["score"] * 0.7 + llm_score * 0.3)
    band = band_from_score(final_score)
    temperature = temperature_from_band(band)

    intent = _s(js_or(parsed.get("intent"), "UNKNOWN")).upper()
    conf_n = js_number(parsed.get("intentConfidence", MISSING))
    confidence = clamp(conf_n, 0, 1) if is_finite(conf_n) else 0.5

    needs_handoff = js_truthy(parsed.get("needsHandoff"))
    handoff_reason = js_or(parsed.get("handoffReason"), "")
    if opt_out:
        needs_handoff = False
    if intent in ("COMPLAINT", "HUMAN_REQUEST"):
        needs_handoff = True
        handoff_reason = js_or(handoff_reason, "Human required by intent policy")
    if intent == "UNKNOWN" and confidence < 0.45 and retrieved_count == 0:
        needs_handoff = True
        handoff_reason = js_or(handoff_reason, "Insufficient approved knowledge (AI-001 / CTX-001)")
    if _HIGH_RISK.search(msg):
        needs_handoff = True
        handoff_reason = js_or(handoff_reason, "High-risk / complaint pattern")
    if _NEGOTIATION.search(msg):
        needs_handoff = True
        handoff_reason = js_or(handoff_reason, "Unauthorized commercial negotiation (L4)")

    praise = bool(_PRAISE_DECIDE.search(js_trim(msg)))
    capture_lead = js_truthy(parsed.get("captureLead"))
    if praise and len(signals) <= 1:
        capture_lead = False
    if intent in ("BOOKING_INTENT", "PURCHASE_INTENT", "LEAD_INTEREST") and confidence >= 0.5:
        capture_lead = True
    if intent in ("COMPLAINT", "HUMAN_REQUEST"):
        capture_lead = True
    if intent in ("GENERAL_QUERY", "SOCIAL_ENGAGEMENT") and "asked_pricing" not in signals:
        capture_lead = False

    out = output_guardrail(js_or(parsed.get("reply"), ""))
    reply = out["safeReply"]
    if opt_out:
        reply = "Understood — I won't send further marketing messages. If you need help later, you can reach our team anytime."
        capture_lead = False
    elif needs_handoff and intent == "UNKNOWN" and not reply:
        reply = "I don't have enough approved information to answer that accurately. I'll connect you with our team."

    proposed = "handoff_to_human" if needs_handoff else "create_lead" if capture_lead else "send_message"
    tool_auth = authorize_tool(proposed)
    policy = evaluate_external_action_policy(
        action="handoff_to_human" if proposed == "handoff_to_human" else "send_message",
        authenticated=True, opt_out=opt_out, schema_valid=True, confidence=confidence,
        confidence_threshold=0.4,
        output_guard_ok=out["ok"] or all(v["severity"] != "critical" for v in out["violations"]),
        grounding_ok=retrieved_count > 0 or not _PRICE_IN_REPLY.search(reply),
        human_approval_present=False,
    )
    if not policy["allowed"] and proposed == "send_message" and not needs_handoff:
        needs_handoff = True
        handoff_reason = js_or(handoff_reason, (policy["blocked"][0] or {}).get("detail") or "Policy denied outbound")
        reply = "I want to make sure we get this right — I'll connect you with our team who can take this forward."

    next_best = "Continue conversation"
    if opt_out:
        next_best = "Stop automation — respect opt-out"
    elif needs_handoff:
        next_best = "Human takeover — review thread"
    elif band == "very_hot":
        next_best = "Call within 15 minutes"
    elif band == "hot":
        next_best = "Offer appointment / send approved pricing"
    elif capture_lead:
        next_best = "Ask one targeted qualification question (CHAT-001)"
    elif intent == "PRICE_QUERY":
        next_best = "Answer from approved knowledge only"

    state = "CLOSED" if opt_out else "HUMAN_REQUIRED" if needs_handoff else "AI_ACTIVE"
    return {
        "reply": reply, "intent": intent, "intentConfidence": confidence,
        "needsHandoff": needs_handoff, "handoffReason": handoff_reason, "captureLead": capture_lead,
        "leadTemperature": temperature, "leadScore": final_score, "scoreBand": band,
        "scoreFactors": scoring["factors"], "scoreExplanation": scoring["explanation"],
        "scoringVersion": SCORING_VERSION,
        "intentSummary": js_or(parsed.get("intentSummary"), intent),
        "nextBestAction": next_best, "conversationState": state,
        "policyDecision": policy["policyDecision"], "policyChecks": policy["checks"],
        "policyViolations": out["violations"], "toolAuthorization": tool_auth,
        "proposedAction": proposed,
        "emailSubject": js_or(parsed.get("emailSubject"), ""),
        "emailBody": js_or(parsed.get("emailBody"), ""),
        "usedDocIds": js_or(parsed.get("usedDocIds"), []),
        "promptVersion": PROMPT_VERSION, "agentVersion": AGENT_VERSION,
    }
