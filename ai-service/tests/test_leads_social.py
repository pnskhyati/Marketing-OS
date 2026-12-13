"""Social comment scoring: Python must match backend/socialScoring.js (the original JS rules)."""
import json
import os
import shutil
import subprocess

import pytest

from app.leads import classify

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
TEXTS = [
    "", "nice post", "Love this! 🔥", "great", "How much does this cost? I want a quote",
    "Can I book a demo this week?", "refund please, this is a complaint", "what are your hours",
    "I'd like to buy 20 units, send pricing", "awesome product how do i order", "   amazing   ",
    "call me on 9876543210", "lol", "NICE", "where can I sign up and pay?",
]
SCORES = [None, 0, 12.5, 49.5, 50, 101, -5, "80", "abc", 85, 33.3]
TEMPS = [None, "hot", "warm", "cold", "HOT", "Cold", "lava", ""]

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _node_results(cases):
    script = (
        "const {scoreSocialCommentJS}=require('./socialScoring');"
        "const cases=JSON.parse(require('fs').readFileSync(0,'utf8'));"
        "console.log(JSON.stringify(cases.map(c=>{const s={};"
        "if('leadScore' in c)s.leadScore=c.leadScore;if('leadTemperature' in c)s.leadTemperature=c.leadTemperature;"
        "return scoreSocialCommentJS(c.text,s,{temperatureFallback:c.fallback});})));"
    )
    out = subprocess.run([shutil.which("node"), "-e", script], input=json.dumps(cases), cwd=BACKEND, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def _cases():
    cases = []
    for t in TEXTS:
        for sc in SCORES:
            for fb in (True, False):
                c = {"text": t, "fallback": fb}
                if sc is not None:
                    c["leadScore"] = sc
                cases.append(c)
    for t in TEXTS[:6]:
        for tp in TEMPS:
            for fb in (True, False):
                c = {"text": t, "fallback": fb}
                if tp is not None:
                    c["leadTemperature"] = tp
                cases.append(c)
    return cases


def test_matches_original_js_everywhere():
    cases = _cases()
    expected = _node_results(cases)
    assert len(cases) > 400
    for c, want in zip(cases, expected):
        from app.leads._js import MISSING
        got = classify.social_comment_score(
            c["text"], c.get("leadScore", MISSING), c.get("leadTemperature", MISSING), c["fallback"]
        )
        assert got == want, c


def test_route_requires_key_and_scores(client, auth):
    body = {"text": "How much for a demo?", "leadScore": 70, "temperatureFallback": True}
    assert client.post("/v1/leads/social-comment", json=body).status_code == 401
    r = client.post("/v1/leads/social-comment", json=body, headers=auth)
    assert r.status_code == 200
    data = r.json()
    assert set(data) == {"intent", "score", "scoreBand", "temperature", "captureLead"}
    assert 0 <= data["score"] <= 100


def test_route_distinguishes_missing_from_null(client, auth):
    # JS: Number(undefined)=NaN -> fallback 55 ; Number(null)=0 -> model score 0
    missing = client.post("/v1/leads/social-comment", json={"text": "hi"}, headers=auth).json()
    null = client.post("/v1/leads/social-comment", json={"text": "hi", "leadScore": None}, headers=auth).json()
    assert missing["score"] != null["score"]
