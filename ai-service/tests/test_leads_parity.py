"""Parity: the Python lead logic must give exactly what the original Node code gives.

tests/fixtures/leads_parity.json is produced by running the ORIGINAL JS (policyEngine.js,
agentFramework.js, leadLifecycle.js at the main merge-base) over many inputs, with a faked clock and
several time zones. Regenerate with:  node ai-service/tests/fixtures/gen_leads_parity.cjs
"""
import json
import math
from pathlib import Path

import pytest

from app.leads import classify, lifecycle, scoring

FIX = json.loads((Path(__file__).parent / "fixtures" / "leads_parity.json").read_text(encoding="utf-8"))


def norm(v):
    """JSON round-trip, dropping None-valued keys (JS `undefined` disappears in JSON; null -> same here)."""
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [norm(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def same(actual, expected, ctx):
    assert norm(json.loads(json.dumps(actual))) == norm(expected), ctx


def test_fixture_is_substantial():
    assert len(FIX["scoring"]["decide"]) > 500
    assert len(FIX["scoring"]["growth"]) > 500
    assert len(FIX["lifecycle"]) > 50
    assert {q["tz"] for q in FIX["queues"]} >= {"UTC", "Asia/Kolkata", "America/New_York"}


@pytest.mark.parametrize("case", FIX["scoring"]["inputGuardrail"], ids=lambda c: repr(c["message"])[:40])
def test_input_guardrail(case):
    same(scoring.input_guardrail(case["message"]), case["out"], case["message"])


@pytest.mark.parametrize("case", FIX["scoring"]["outputGuardrail"], ids=lambda c: repr(c["reply"])[:40])
def test_output_guardrail(case):
    same(scoring.output_guardrail(case["reply"]), case["out"], case["reply"])


def test_signals_and_score():
    for c in FIX["scoring"]["score"]:
        signals = scoring.detect_score_signals(c["message"], c.get("history"))
        got = {"signals": signals, "scoring": scoring.compute_explainable_score(signals, c.get("previousScore"))}
        same(got, c["out"], c)


def test_decide_inbound_action():
    for c in FIX["scoring"]["decide"]:
        a = c["args"]
        got = scoring.decide_inbound_action(
            a["parsed"], a["message"], a["history"], a["previousScore"], a["retrievedCount"], a["optOut"]
        )
        same(got, c["out"], a)


def test_growth_decide():
    for c in FIX["scoring"]["growth"]:
        same(classify.growth_decide(c["message"], c["decided"]), c["out"], c)


def test_band_and_temperature():
    for c in FIX["scoring"]["bands"]:
        s = c.get("score")  # absent in the fixture when the JS input was undefined
        assert scoring.score_band_from_score(s) == c["band"], s
        assert scoring.temperature_from_score(s) == c["temperature"], s


def test_tool_authorization():
    for c in FIX["scoring"]["authorize"]:
        same(scoring.authorize_tool(c["tool"]), c["out"], c["tool"])


def test_external_policy():
    for c in FIX["scoring"]["policy"]:
        a = c["args"]
        got = scoring.evaluate_external_action_policy(
            **{
                "action": a.get("action", "send_message"),
                "opt_out": a.get("optOut", False),
                "human_approval_present": a.get("humanApprovalPresent", False),
                "confidence": a.get("confidence", 1),
                "grounding_ok": a.get("groundingOk", True),
                "output_guard_ok": a.get("outputGuardOk", True),
            }
        )
        same(got, c["out"], a)


def test_lifecycle_plans():
    for c in FIX["lifecycle"]:
        a = c["args"]
        got = lifecycle.plan_lead_update(a["lead"], a["nowMs"], a["lastMessageAtMs"], a["brand"], a["reason"])
        same(got, c["out"], a["lead"])


@pytest.mark.parametrize("q", FIX["queues"], ids=lambda q: q["tz"])
def test_queue_and_summary_per_timezone(q):
    got_queue = lifecycle.flatten_queue(q["leads"], q["nowMs"], q["tz"])
    same(got_queue, q["queue"], q["tz"])
    same(lifecycle.pipeline_summary(q["leads"], q["nowMs"], q["tz"]), q["summary"], q["tz"])


def test_iso_helpers():
    now = FIX["nowMs"]
    assert lifecycle.iso_from_ms(now) == "2026-12-15T10:20:30.456Z"
    assert lifecycle.ms_from_iso("2026-12-15T10:20:30.456Z") == now
    assert lifecycle.ms_from_iso("2026-12-15") == lifecycle.ms_from_iso("2026-12-15T00:00:00Z")
    assert math.isnan(lifecycle.ms_from_iso("not a date"))
