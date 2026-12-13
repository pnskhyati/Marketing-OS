"""Pure helpers: JSON stripping/parsing, hashtag + slide normalization, model resolution, error formatting."""
import pytest

from app.vertex import prompts as P
from app.vertex.client import auth_hint, get_status, load_env, resolve_text_model
from app.vertex.errors import ModelJsonError, format_vertex_error, parse_model_json, strip_json_text


# ---- JSON
def test_strip_json_text_removes_fences_and_bom():
    assert strip_json_text('﻿```json\n{"a":1}\n```') == '{"a":1}'
    assert strip_json_text('```\n[1]\n```') == "[1]"
    assert strip_json_text(None) == ""


def test_parse_model_json_ok_and_errors():
    assert parse_model_json('```json\n{"a": [1, 2]}\n```') == {"a": [1, 2]}
    with pytest.raises(ModelJsonError, match="Empty AI response"):
        parse_model_json("   ")
    with pytest.raises(ModelJsonError, match="invalid JSON"):
        parse_model_json("{nope")


# ---- hashtags / slides
def test_strip_trailing_hashtag_block():
    assert P.strip_trailing_hashtag_block("Body text\n\n#one #two_x #Café") == "Body text"
    assert P.strip_trailing_hashtag_block("Body #inline stays") == "Body #inline stays"


def test_x_slide_labels_become_a_thread_within_280_chars():
    raw = "Slide 1: First point\nSlide 2: " + ("long " * 80) + "\n\n#tag"
    out = P.normalize_topic_social_post_content("X (Twitter)", raw)
    blocks = out.split("\n\n")
    assert blocks[0] == "1/2\nFirst point"
    assert blocks[1].startswith("2/2\n")
    assert len(blocks[1].replace("\n", " ")) <= 280 + 1
    assert blocks[1].endswith("…")
    assert "Slide" not in out and "#tag" not in out


def test_instagram_slide_labels_become_caption_and_cards():
    raw = "Slide 1: Hook line\nSlide 2: Second\nSlide 3: Third"
    out = P.normalize_topic_social_post_content("Instagram", raw)
    assert out.startswith("Caption:\nHook line\n\nSwipe for more — save if useful.\n\nCards:\n1. Hook line\n2. Second\n3. Third")


def test_other_platforms_and_empty_untouched():
    assert P.normalize_topic_social_post_content("LinkedIn", "Slide 1: keep") == "Slide 1: keep"
    assert P.normalize_topic_social_post_content("X", "") == ""
    assert P.normalize_topic_social_post_content("Instagram", "plain caption") == "plain caption"


# ---- model resolution
def _clear(monkeypatch):
    for k in (
        "VERTEX_PROJECT_ID", "GOOGLE_CLOUD_PROJECT", "GEMINI_API_KEY", "VERTEX_API_KEY", "VERTEX_TEXT_MODEL",
        "GEMINI_USE_GEMINI_API", "GEMINI_USE_VERTEX", "VERTEX_USE_VERTEX", "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        monkeypatch.delenv(k, raising=False)


def test_unconfigured_status(monkeypatch):
    _clear(monkeypatch)
    s = get_status()
    assert s["configured"] is False and s["mode"] == "unconfigured" and s["project"] is None
    assert "gcloud auth application-default login" in s["authHint"]


def test_vertex_project_maps_retired_models(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("VERTEX_PROJECT_ID", "proj-1")
    monkeypatch.setenv("VERTEX_TEXT_MODEL", "gemini-2.5-flash")
    assert resolve_text_model() == "gemini-3-flash-preview"
    assert get_status()["mode"] == "vertex-adc"
    monkeypatch.setenv("VERTEX_TEXT_MODEL", "gemini-custom")
    assert resolve_text_model() == "gemini-custom"


def test_gemini_api_key_mode_maps_legacy_and_defaults(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("GEMINI_USE_GEMINI_API", "true")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert load_env().text_model == "gemini-3.8-flash"
    assert get_status()["mode"] == "gemini-api-key"
    monkeypatch.setenv("VERTEX_TEXT_MODEL", "gemini-2.0-flash")
    assert resolve_text_model() == "gemini-3.8-flash"
    assert "GEMINI_API_KEY" in auth_hint()


# ---- error formatting
def test_format_vertex_error_billing_with_wrong_project(monkeypatch):
    monkeypatch.setenv("VERTEX_PROJECT_ID", "mine")
    msg = '{"error":{"message":"Billing disabled for project #other-123"}}'
    out = format_vertex_error(Exception(msg))
    assert "billed project \"other-123\"" in out and "set-quota-project mine" in out


def test_format_vertex_error_variants_and_plain_text(monkeypatch):
    monkeypatch.setenv("VERTEX_PROJECT_ID", "mine")
    assert "VERTEX_LOCATION=global" in format_vertex_error(Exception('{"error":{"message":"Publisher model x was not found"}}'))
    assert "IAM:" in format_vertex_error(Exception('{"error":{"message":"IAM_PERMISSION_DENIED"}}'))
    assert "prepay credits" in format_vertex_error(Exception('{"error":{"message":"prepayment credits depleted"}}'))
    assert "VERTEX_TEXT_MODEL=gemini-2.5-flash" in format_vertex_error(Exception('{"error":{"message":"models/gemini-x no longer available"}}'))
    assert format_vertex_error(Exception("just text")) == "just text"
    assert format_vertex_error(Exception('{"error":{"message":"plain"}}')) == "plain"
