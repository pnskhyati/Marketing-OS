"""Parity: the Python port must rank and score exactly like backend/rag.js on the same chunks.

Runs the real Node implementation (workspace chunk loading patched to the fixture) and compares.
Skipped when node or the backend dependencies are unavailable.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.rag import analyze, search as lex
from app.rag.tokenize import tokenize
from tests.test_rag_core import CHUNKS

BACKEND = Path(__file__).resolve().parents[2] / "backend"

EXTRA = [
    {"id": "doc-2", "title": "Hours and location", "text": "We are open Monday to Saturday, 9am to 7pm. Closed on Sundays and public holidays. Find us on MG Road near the metro station.", "tags": []},
    {"id": "faq-3", "title": "Do you accept insurance?", "text": "Q: Do you accept insurance?\nA: Yes, we accept most major insurance plans and can file claims for you.", "tags": ["faq"]},
]
ALL = CHUNKS + EXTRA
QUERIES = [
    "how much is whitening", "root canal price", "do you treat kids", "are you open on sunday", "where is the clinic",
    "insurance claims", "do you sell motorcycle insurance in Berlin", "parking", "what are the prices for cleanings", "the and of",
]

SCRIPT = r"""
process.env.RAG_VERIFY = 'off';
const chunks = JSON.parse(process.argv[1]);
const queries = JSON.parse(process.argv[2]);
const ck = require('./companyKnowledge');
ck.getCompanyChunks = () => chunks;
const rag = require('./rag');
(async () => {
  const out = { tokens: {}, search: {}, retrieve: {}, ctx: rag.formatContext(chunks.slice(0, 2)) };
  for (const q of queries) {
    out.tokens[q] = rag.tokenize(q);
    const s = await rag.search(q, { ws: 'default' });
    out.search[q] = { ids: s.chunks.map((c) => c.id), scores: s.chunks.map((c) => c.score), grounded: s.grounded, confidence: s.confidence, mode: s.mode, topCoverage: s.topCoverage };
    out.retrieve[q] = rag.retrieveWithFallback(q, { ws: 'default', topK: 3 }).map((c) => c.id);
  }
  console.log(JSON.stringify(out));
})();
"""


@pytest.fixture(scope="module")
def js():
    if not shutil.which("node") or not (BACKEND / "node_modules").exists():
        pytest.skip("node or backend dependencies not available")
    r = subprocess.run(["node", "-e", SCRIPT, json.dumps(ALL), json.dumps(QUERIES)], cwd=BACKEND, capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        pytest.skip(f"could not run rag.js: {r.stderr[:200]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("q", QUERIES)
async def test_search_matches_js(js, q, monkeypatch):
    monkeypatch.setenv("RAG_VERIFY", "off")
    expect = js["search"][q]
    got = await analyze.search(ALL, q)
    assert [c["id"] for c in got["chunks"]] == expect["ids"]
    assert [c["score"] for c in got["chunks"]] == expect["scores"]
    assert (got["grounded"], got["confidence"], got["mode"], got["topCoverage"]) == (
        expect["grounded"], expect["confidence"], expect["mode"], expect["topCoverage"],
    )


@pytest.mark.parametrize("q", QUERIES)
def test_tokenize_and_retrieve_match_js(js, q):
    assert tokenize(q) == js["tokens"][q]
    from app.rag import context

    assert [c["id"] for c in context.retrieve_with_fallback(ALL, q, 3)] == js["retrieve"][q]


def test_format_context_matches_js(js):
    from app.rag import context

    assert context.format_context(ALL[:2]) == js["ctx"]
    assert lex  # module import sanity
