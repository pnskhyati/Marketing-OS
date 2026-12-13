import pytest

from app.leads import classify
from app.leads.llm import ModelFailure, ModelUnavailable
from app.leads.routes import get_generator

PROPOSAL = {
    "reply": "Happy to help with pricing.", "intent": "PRICE_QUERY", "intentConfidence": 0.9,
    "needsHandoff": False, "handoffReason": "", "captureLead": True, "leadTemperature": "warm",
    "leadScore": 60, "scoreBand": "warm", "intentSummary": "Asked price", "nextBestAction": "x",
    "emailSubject": "", "emailBody": "", "usedDocIds": [],
}


class FakeGen:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result or dict(PROPOSAL), error, []

    async def __call__(self, prompt, schema, system_instruction, *, thinking_level=None):
        self.calls.append({"prompt": prompt, "schema": schema, "system": system_instruction, "thinking": thinking_level})
        if self.error:
            raise self.error
        return dict(self.result)


@pytest.fixture()
def with_gen(client):
    def install(gen):
        client.app.dependency_overrides[get_generator] = lambda: gen
        return gen
    yield install
    client.app.dependency_overrides.clear()


def post(client, auth, path, body):
    return client.post(f"/v1/leads{path}", headers=auth, json=body)


# ------------------------------------------------------------------ auth
@pytest.mark.parametrize("path", ["/score", "/decide", "/guardrail/input", "/lifecycle/queue", "/classify", "/growth/reply"])
def test_every_route_requires_the_service_key(client, path):
    assert client.post(f"/v1/leads{path}", json={}).status_code == 401
    assert client.post(f"/v1/leads{path}", headers={"X-AI-Service-Key": "wrong"}, json={}).status_code == 401


# ------------------------------------------------------- deterministic routes
def test_score_route_uses_camel_case_and_ignores_workspace_for_logic(client, auth):
    body = {"message": "what is the price? call me", "history": [1, 2], "previousScore": 10}
    a = post(client, auth, "/score", {**body, "workspaceId": "ws-a"}).json()
    b = post(client, auth, "/score", {**body, "workspace_id": "ws-b"}).json()
    assert a == b
    # "call me" counts as both a callback request and contact details (same as the Node rules)
    assert a["signals"] == ["asked_pricing", "requested_callback", "provided_contact", "returned_conversation"]
    assert a["scoring"]["score"] == 75 and a["scoring"]["band"] == "hot"


def test_decide_route_matches_policy_rules(client, auth):
    r = post(client, auth, "/decide", {
        "parsed": {"reply": "ok", "intent": "COMPLAINT", "intentConfidence": 0.9},
        "message": "I want a refund", "retrievedCount": 2,
    })
    d = r.json()
    assert r.status_code == 200 and d["needsHandoff"] is True and d["conversationState"] == "HUMAN_REQUIRED"
    assert d["scoringVersion"] == "tecavy-score-rules-v1"


def test_opt_out_stops_automation(client, auth):
    g = post(client, auth, "/guardrail/input", {"message": "please stop messaging me"}).json()
    assert g["optOut"] is True
    d = post(client, auth, "/decide", {"parsed": {"reply": "x"}, "message": "stop", "optOut": True}).json()
    assert d["conversationState"] == "CLOSED" and d["captureLead"] is False


def test_secrets_are_redacted_before_any_model_sees_them(client, auth):
    g = post(client, auth, "/guardrail/input", {"message": "my key sk-abcdefghijklmnopqrstuvwx ok"}).json()
    assert "sk-abc" not in g["sanitized"] and "[REDACTED]" in g["sanitized"]


def test_lifecycle_plan_route(client, auth):
    now = 1_800_000_000_000
    r = post(client, auth, "/lifecycle/plan", {
        "lead": {"id": "l1", "status": "new", "score": 80, "temperature": "hot", "author": "Jane Doe"},
        "nowMs": now, "lastMessageAtMs": None, "brand": "Acme",
    }).json()
    assert r["skip"] is False and r["patch"]["lifecycleStage"] == "qualified"
    assert r["newFollowUps"][0]["type"] == "follow_up"
    assert r["newFollowUps"][0]["draft"].startswith("Hi Jane, following up from Acme.")


def test_lifecycle_plan_skips_closed_leads(client, auth):
    r = post(client, auth, "/lifecycle/plan", {"lead": {"id": "l", "status": "closed"}, "nowMs": 1}).json()
    assert r == {"skip": True}


def test_queue_route_buckets(client, auth):
    now = 1_800_000_000_000
    lead = {"id": "l", "followUps": [{"id": "f", "status": "pending", "type": "follow_up", "dueAt": "2020-01-01T00:00:00.000Z", "title": "t", "owner": "ai"}]}
    r = post(client, auth, "/lifecycle/queue", {"leads": [lead], "nowMs": now, "tz": "UTC"}).json()
    assert r["queue"][0]["status"] == "overdue"
    assert r["summary"]["overdueFollowUps"] == 1


def test_validation_errors_are_422_not_500(client, auth):
    assert post(client, auth, "/decide", {"message": "x"}).status_code == 422
    assert post(client, auth, "/lifecycle/queue", {"leads": []}).status_code == 422


# ------------------------------------------------------------- model routes
def test_classify_uses_generator_then_policy_decides(client, auth, with_gen):
    gen = with_gen(FakeGen())
    r = post(client, auth, "/classify", {"message": "How much is it?", "systemInstruction": "SYS", "retrievedCount": 2, "runId": "run-1"})
    assert r.status_code == 200
    body = r.json()
    assert body["proposal"]["intent"] == "PRICE_QUERY"
    assert body["decision"]["leadScore"] == 29  # round-half-up(15*0.7 + 60*0.3 = 28.5): rules own 70% of the score, JS Math.round semantics
    assert gen.calls[0]["system"] == "SYS" and gen.calls[0]["thinking"] == "LOW"
    assert '"""How much is it?"""' in gen.calls[0]["prompt"] and "Run: run-1" in gen.calls[0]["prompt"]


def test_classify_sends_the_redacted_message_to_the_model(client, auth, with_gen):
    gen = with_gen(FakeGen())
    post(client, auth, "/classify", {"message": "key sk-abcdefghijklmnopqrstuvwx price?", "systemInstruction": "S"})
    assert "sk-abc" not in gen.calls[0]["prompt"]


def test_classify_never_invents_a_result_when_model_is_down(client, auth, with_gen):
    with_gen(FakeGen(error=ModelFailure("boom")))
    r = post(client, auth, "/classify", {"message": "hi", "systemInstruction": "S"})
    assert r.status_code == 502 and "boom" in r.json()["detail"]
    assert "decision" not in r.json()


def test_classify_without_credentials_is_503(client, auth, monkeypatch):
    for k in ("GEMINI_API_KEY", "VERTEX_API_KEY", "VERTEX_PROJECT_ID", "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.delenv(k, raising=False)
    r = post(client, auth, "/classify", {"message": "hi", "systemInstruction": "S"})
    assert r.status_code == 503


def test_classify_rejects_empty_message(client, auth, with_gen):
    with_gen(FakeGen())
    assert post(client, auth, "/classify", {"message": "  ", "systemInstruction": "S"}).status_code == 422


def test_growth_reply_blends_score_and_decides_handoff(client, auth, with_gen):
    gen = with_gen(FakeGen({"reply": " Sure! ", "intent": "LEAD_INTEREST", "intentConfidence": 0.8, "leadScore": 80, "needsHandoff": False}))
    r = post(client, auth, "/growth/reply", {"message": "I want a refund please", "systemInstruction": "S", "botName": "Ava"}).json()
    assert r["needsHandoff"] is True and r["conversationState"] == "HUMAN_REQUIRED"
    assert r["reply"] == "Sure!" and r["agent"] == "lead_growth"
    assert r["leadScore"] == 52
    assert "Respond as Ava" in gen.calls[0]["prompt"]


def test_growth_reply_model_unavailable_is_503(client, auth, with_gen):
    with_gen(FakeGen(error=ModelUnavailable("no model")))
    assert post(client, auth, "/growth/reply", {"message": "hi", "systemInstruction": "S"}).status_code == 503


def test_response_schema_lists_all_intents():
    s = classify.response_schema()
    assert "UNKNOWN" in s["properties"]["intent"]["enum"] and "intent" in s["required"]


def test_default_generator_is_unavailable_without_credentials(monkeypatch):
    from app.leads.llm import default_generator
    for k in ("GEMINI_API_KEY", "VERTEX_API_KEY", "VERTEX_PROJECT_ID", "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ModelUnavailable):
        default_generator()
