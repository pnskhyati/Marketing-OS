"""Routes with a fake model backend. No network, no credentials."""
import json

import pytest

from app.vertex import client as C
from app.vertex.errors import UpstreamError


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.replies = []  # queue of dicts or Exceptions
        self.image_replies = []

    def push(self, reply):
        self.replies.append(reply)

    async def generate_content(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        reply = self.replies.pop(0) if self.replies else {}
        if isinstance(reply, Exception):
            raise reply
        return {"text": "", "images": [], "function_calls": [], "grounding": None, **reply}

    async def generate_images(self, *, model, prompt):
        reply = self.image_replies.pop(0) if self.image_replies else None
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture()
def fake():
    f = FakeBackend()
    C.set_backend(f)
    yield f
    C.set_backend(None)


def post(client, auth, path, body):
    return client.post(f"/v1/vertex/{path}", headers=auth, json=body)


def test_all_routes_require_the_service_key(client):
    for path in ("text", "json", "image", "campaign-plan", "copilot-chat"):
        assert client.post(f"/v1/vertex/{path}", json={}).status_code == 401
        assert client.post(f"/v1/vertex/{path}", json={}, headers={"X-AI-Service-Key": "bad"}).status_code == 401
    assert client.get("/v1/vertex/status").status_code == 401


def test_validation_errors_are_422_not_calls(client, auth, fake):
    assert post(client, auth, "text", {}).status_code == 422
    assert post(client, auth, "text", {"prompt": "x", "thinking_level": "WILD"}).status_code == 422
    assert post(client, auth, "ocr", {"data_b64": "AA==", "mime_type": "text/plain"}).status_code == 422
    assert post(client, auth, "linkedin-posts", {"post_count": 0}).status_code == 422
    assert fake.calls == []


def test_status_route(client, auth, monkeypatch):
    monkeypatch.delenv("VERTEX_PROJECT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    r = client.get("/v1/vertex/status", headers=auth)
    assert r.status_code == 200 and "textModel" in r.json()


def test_text_passes_config_and_returns_grounding(client, auth, fake):
    fake.push({"text": "hello", "grounding": {"webSearchQueries": ["q"]}})
    r = post(client, auth, "text", {"prompt": "hi", "system_instruction": "sys", "tools": [{"google_search": {}}], "thinking_level": "LOW"})
    assert r.json() == {"text": "hello", "grounding": {"webSearchQueries": ["q"]}}
    cfg = fake.calls[0]["config"]
    assert cfg["system_instruction"] == "sys" and cfg["tools"] == [{"google_search": {}}]
    assert cfg["thinking_config"] == {"thinking_level": "LOW"}


def test_json_parses_fenced_model_output_and_sets_schema(client, auth, fake):
    fake.push({"text": '```json\n{"ok": true}\n```'})
    schema = {"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}}
    r = post(client, auth, "json", {"prompt": "p", "response_schema": schema})
    assert r.json() == {"result": {"ok": True}}
    cfg = fake.calls[0]["config"]
    assert cfg["response_mime_type"] == "application/json" and cfg["response_schema"] == schema


def test_invalid_model_json_is_502_not_fabricated(client, auth, fake):
    fake.push({"text": "not json"})
    r = post(client, auth, "json", {"prompt": "p"})
    assert r.status_code == 502 and "invalid JSON" in r.json()["detail"]


def test_upstream_failure_is_502_and_rate_limit_is_429(client, auth, fake):
    fake.push(UpstreamError("boom"))
    assert post(client, auth, "json", {"prompt": "p"}).status_code == 502
    fake.push(UpstreamError("429 RESOURCE_EXHAUSTED", rate_limited=True))
    assert post(client, auth, "json", {"prompt": "p"}).status_code == 429


def test_unconfigured_real_backend_is_503_with_hint(client, auth, monkeypatch):
    for k in ("VERTEX_PROJECT_ID", "GOOGLE_CLOUD_PROJECT", "GEMINI_API_KEY", "VERTEX_API_KEY", "GEMINI_USE_GEMINI_API"):
        monkeypatch.delenv(k, raising=False)
    C.set_backend(None)  # real SdkBackend, but no credentials
    r = post(client, auth, "campaign-plan", {"brief": "b"})
    assert r.status_code == 503
    assert "Vertex AI is not configured" in r.json()["detail"] and "VERTEX_PROJECT_ID" in r.json()["detail"]


def test_topic_social_pack_normalizes_and_trims(client, auth, fake):
    posts = [
        {"platform": "X (Twitter)", "viralFormat": "thread", "whyThisFormat": "w", "content": "Slide 1: a\nSlide 2: b", "hashtags": [], "imagePrompt": "i"},
        {"platform": "LinkedIn", "viralFormat": "f", "whyThisFormat": "w", "content": "keep", "hashtags": [], "imagePrompt": "i"},
        {"platform": "Extra", "viralFormat": "f", "whyThisFormat": "w", "content": "dropped", "hashtags": [], "imagePrompt": "i"},
    ]
    fake.push({"text": json.dumps({"topicSummary": "", "nicheAudience": "", "posts": posts})})
    r = post(client, auth, "topic-social-pack", {"topic": "AI in dentistry", "platforms": ["X (Twitter)", "LinkedIn"], "voice": "VOICE-BLOCK"})
    res = r.json()["result"]
    assert [p["platform"] for p in res["posts"]] == ["X (Twitter)", "LinkedIn"]
    assert res["posts"][0]["content"] == "1/2\na\n\n2/2\nb"
    assert res["topicSummary"] == "AI in dentistry"
    call = fake.calls[0]
    assert "VOICE-BLOCK" in call["config"]["system_instruction"]
    assert "AI in dentistry" in call["contents"] and "ONE distinct post per platform" in call["contents"]


def test_content_ideas_and_social_reply_build_prompts_with_voice(client, auth, fake):
    fake.push({"text": '{"captions":["c"],"imagePrompts":[],"videoScript":"v"}'})
    r = post(client, auth, "content-ideas", {"product": "Nexora", "goal": "g", "audience": "a", "platform": "LinkedIn Post", "voice": "V"})
    assert r.json()["result"]["captions"] == ["c"]
    assert "3 complete, professional LinkedIn posts" in fake.calls[0]["contents"] and "V" in fake.calls[0]["contents"]
    fake.push({"text": '{"suggestedReply":"s","productRecommendation":{},"leadTemperature":"hot","leadScore":90,"intentSummary":"i"}'})
    r = post(client, auth, "social-reply", {"platform": "Instagram", "customerComment": "where to buy?", "voice": "V"})
    assert r.json()["result"]["leadTemperature"] == "hot"
    assert '"""where to buy?"""' in fake.calls[1]["contents"]


def test_copilot_chat_returns_chart_and_fallback_text(client, auth, fake):
    fake.push({"text": "", "function_calls": [{"name": "displayChart", "args": {"title": "Sales", "data": [{"name": "a", "value": 1}]}}]})
    r = post(client, auth, "copilot-chat", {"history": [{"role": "user", "text": "hi"}, {"role": "model", "text": "yo"}], "message": "chart it"})
    res = r.json()["result"]
    assert res["textReply"] == "Here is a chart for: Sales" and res["chartData"]["title"] == "Sales" and res["sources"] == []
    contents = fake.calls[0]["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    assert fake.calls[0]["config"]["tools"][0]["function_declarations"][0]["name"] == "displayChart"
    fake.push({"text": "plain answer"})
    res = post(client, auth, "copilot-chat", {"message": "m"}).json()["result"]
    assert res == {"textReply": "plain answer", "sources": []}


def test_linkedin_posts_slices_to_count(client, auth, fake):
    items = [{"headline": str(i), "content": "c", "hashtags": [], "imagePrompt": "p"} for i in range(5)]
    fake.push({"text": json.dumps(items)})
    r = post(client, auth, "linkedin-posts", {"source_type": "ai-guided", "data": {"brief": "B"}, "preferences": {"tone": "Pro"}, "post_count": 2})
    assert [p["headline"] for p in r.json()["result"]] == ["0", "1"]
    assert 'for: "B"' in fake.calls[0]["contents"] and '{"tone":"Pro"}' in fake.calls[0]["contents"]


def test_insights_and_product_showcase_and_campaign_plan(client, auth, fake):
    fake.push({"text": '{"summary":"s","tips":["1","2","3"]}'})
    assert post(client, auth, "insights", {"posts": [{"headline": "H", "content": "x" * 200}]}).json()["result"]["summary"] == "s"
    assert "- H: " + "x" * 80 + "..." in fake.calls[0]["contents"]
    fake.push({"text": '{"description":"d","imagePrompt":"p"}'})
    assert post(client, auth, "product-showcase", {"product_name": "Gin"}).json()["result"]["imagePrompt"] == "p"
    fake.push({"text": '{"campaignTitle":"t"}'})
    assert post(client, auth, "campaign-plan", {"brief": "launch", "voice": "VV"}).json()["result"]["campaignTitle"] == "t"
    assert 'Brief: "launch".' in fake.calls[2]["contents"] and "VV" in fake.calls[2]["contents"]


def test_geo_citation_sample_shapes_sources(client, auth, fake):
    fake.push({"text": "answer", "grounding": {"groundingChunks": [{"web": {"title": "T", "uri": "u"}}, {"web": {}}], "webSearchQueries": ["q1"]}})
    res = post(client, auth, "geo-citation-sample", {"prompt": "best dentist?"}).json()["result"]
    assert res == {"text": "answer", "sources": [{"title": "T", "uri": "u"}], "queries": ["q1"], "searched": True}
    assert fake.calls[0]["config"]["tools"] == [{"google_search": {}}]
    fake.push({"text": "no search"})
    assert post(client, auth, "geo-citation-sample", {"prompt": "x"}).json()["result"]["searched"] is False


def test_ocr_and_describe_images(client, auth, fake):
    fake.push({"text": "NO_TEXT"})
    assert post(client, auth, "ocr", {"data_b64": "AAAA", "mime_type": "application/pdf"}).json() == {"text": ""}
    assert fake.calls[0]["config"]["temperature"] == 0
    fake.push({"text": "Line 1 | a"})
    assert post(client, auth, "ocr", {"data_b64": "AAAA", "mime_type": "image/png"}).json() == {"text": "Line 1 | a"}
    fake.push({"text": '{"palette":"warm"}'})
    r = post(client, auth, "describe-images", {"images": [{"mime_type": "image/png", "data": "AAAA"}], "prompt": "p", "schema": {"type": "OBJECT"}})
    assert r.json() == {"result": {"palette": "warm"}}
    parts = fake.calls[2]["contents"][0]["parts"]
    assert parts[0] == {"inline": {"mime_type": "image/png", "data_b64": "AAAA"}} and parts[-1] == {"text": "p"}


# ---- images
def test_image_returns_data_url_and_forwards_aspect_ratio(client, auth, fake):
    fake.push({"images": [{"mime_type": "image/jpeg", "data_b64": "QUJD"}]})
    r = post(client, auth, "image", {"prompt": "a clinic", "aspect_ratio": "4:5"})
    assert r.json() == {"image_url": "data:image/jpeg;base64,QUJD"}
    assert fake.calls[0]["config"]["image_config"] == {"aspect_ratio": "4:5"}
    assert "a clinic" in fake.calls[0]["contents"][0]["parts"][-1]["text"]


def test_image_retries_without_aspect_ratio_but_not_on_rate_limit(client, auth, fake):
    fake.push(Exception("aspect ratio unsupported"))
    fake.push({"images": [{"mime_type": "image/png", "data_b64": "AA"}]})
    assert post(client, auth, "image", {"prompt": "p", "aspect_ratio": "9:16"}).json()["image_url"] == "data:image/png;base64,AA"
    assert "image_config" in fake.calls[0]["config"] and "image_config" not in fake.calls[1]["config"]


def test_image_falls_back_to_imagen_then_fails_honestly(client, auth, fake):
    fake.push({"images": []})  # model answered with no image
    fake.image_replies.append("SU1BR0VO")
    assert post(client, auth, "image", {"prompt": "p"}).json()["image_url"] == "data:image/png;base64,SU1BR0VO"
    fake.push({"images": []})
    r = post(client, auth, "image", {"prompt": "p"})  # no imagen output either
    assert r.status_code == 502 and "Failed to generate image" in r.json()["detail"]


def test_image_rate_limit_is_429(client, auth, fake):
    fake.push(Exception("429 RESOURCE_EXHAUSTED quota"))
    r = post(client, auth, "image", {"prompt": "p"})
    assert r.status_code == 429 and "rate-limited" in r.json()["detail"]


def test_styled_image_includes_style_text_and_ref_images(client, auth, fake):
    fake.push({"images": [{"mime_type": "image/png", "data_b64": "AA"}]})
    post(client, auth, "image", {"prompt": "p", "style": {"text": "warm tones", "refs": [{"mime_type": "image/png", "data": "REF="}]}})
    parts = fake.calls[0]["contents"][0]["parts"]
    assert parts[0] == {"inline": {"mime_type": "image/png", "data_b64": "REF="}}
    assert "BRAND STYLE" in parts[-1]["text"] and "warm tones" in parts[-1]["text"] and "social media post image" in parts[-1]["text"]


def test_linkedin_image_wraps_prompt(client, auth, fake):
    fake.push({"images": [{"mime_type": "image/png", "data_b64": "AA"}]})
    post(client, auth, "linkedin-image", {"image_prompt": "mindmap"})
    assert "Professional LinkedIn infographic. TYPE: mindmap." in fake.calls[0]["contents"][0]["parts"][-1]["text"]
