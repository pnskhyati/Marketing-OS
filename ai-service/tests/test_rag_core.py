"""Deterministic RAG logic, ported from backend/knowledge/*.test.js expectations. No network, no credentials."""
import math

import pytest

from app.rag import analyze, conflicts, context, gaps, search as lex
from app.rag.answerable import clear_cache
from app.rag.embeddings import ModelUnavailable, clear_query_cache, cosine, set_backend
from app.rag.tokenize import tokenize

CHUNKS = [
    {"id": "company-facts", "title": "Company facts", "text": "SmileCare Dental, Mon-Sat 9am-7pm, call +91 20 5555 0100.", "tags": ["facts"]},
    {"id": "faq-1", "title": "How much does teeth whitening cost?", "text": "Q: How much does teeth whitening cost?\nA: Whitening is 6,500 rupees per session.", "tags": ["faq"]},
    {"id": "faq-2", "title": "Do you treat children?", "text": "Q: Do you treat children?\nA: Yes, our pediatric consult is 500 rupees.", "tags": ["faq"]},
    {"id": "doc-1", "title": "Services", "text": "Root canal treatment (RCT) starts at 4,500 rupees. We offer dental implants and crowns. Parking is available behind the clinic.", "tags": []},
]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setenv("RAG_VERIFY", "off")
    set_backend(None)
    clear_query_cache()
    clear_cache()
    yield
    set_backend(None)


# ---- tokenize ----------------------------------------------------------------------------------------

def test_tokenize_drops_stopwords_and_stems_plurals():
    t = tokenize("What are the prices for cleanings?")
    assert "the" not in t and "what" not in t
    assert "price" in t and "cleaning" in t


def test_tokenize_matches_js_rules():
    assert tokenize("Parties studied dogs, glass") == ["party", "studi", "dog", "glass"]
    assert tokenize("₹500 or $20!") == ["₹500", "$20"]
    assert tokenize(None) == [] and tokenize("") == []


# ---- search ------------------------------------------------------------------------------------------

async def test_search_finds_right_chunk_and_grounded():
    hit = await analyze.search(CHUNKS, "how much is whitening")
    assert hit["grounded"] is True
    assert hit["chunks"][0]["id"] == "faq-1"
    assert hit["mode"] == "keyword"
    rct = await analyze.search(CHUNKS, "root canal price")
    assert rct["grounded"] and any("Root canal" in c["text"] for c in rct["chunks"])


async def test_search_not_grounded_for_unrelated_question():
    miss = await analyze.search(CHUNKS, "do you sell motorcycle insurance in Berlin")
    assert miss["grounded"] is False and miss["confidence"] == "low"
    assert [c["id"] for c in miss["chunks"]] == ["company-facts"]  # only the baseline chunk


async def test_search_empty_knowledge_base():
    r = await analyze.search([], "anything")
    assert r["grounded"] is False and r["chunks"] == []


async def test_faq_chunks_sorted_first_and_baseline_appended():
    r = await analyze.search(CHUNKS, "whitening cost root canal")
    ids = [c["id"] for c in r["chunks"]]
    assert ids[0] == "faq-1"
    assert "company-facts" in ids
    assert all("vector" not in c for c in r["chunks"])


DOC = {"id": "p", "title": "Prices", "tags": [], "text": "Teeth cleaning costs 800 rupees. Whitening costs 6000 rupees. Root canal treatment costs 5000 rupees. Parking is behind the clinic. We are open Monday to Saturday."}


async def test_borderline_consults_checker_clear_cases_do_not():
    calls = 0

    async def yes(q, c):
        nonlocal calls
        calls += 1
        return True

    async def no(q, c):
        nonlocal calls
        calls += 1
        return False

    async def boom(q, c):
        raise RuntimeError("boom")

    clear = await analyze.search([DOC], "teeth cleaning costs", verify=True, verifier=yes)
    assert clear["grounded"] and not clear["verified"] and calls == 0
    miss = await analyze.search([DOC], "what is the weather in Berlin", verify=True, verifier=yes)
    assert not miss["grounded"] and calls == 0

    q = None
    for cand in ["is there a student discount on teeth cleaning", "do you offer teeth cleaning for children on sunday", "can I pay for root canal in instalments", "does whitening hurt"]:
        if 0.15 <= (await analyze.analyze_query([DOC], cand)).top_coverage < 0.3:
            q = cand
            break
    assert q, "test needs a borderline question"
    ok = await analyze.search([DOC], q, verify=True, verifier=yes)
    assert calls == 1 and ok["grounded"] and ok["verified"] and ok["confidence"] == "medium"
    refused = await analyze.search([DOC], q, verify=True, verifier=no)
    assert not refused["grounded"] and not refused["verified"]
    off = await analyze.search([DOC], q, verify=False, verifier=yes)
    assert not off["grounded"]
    crashed = await analyze.search([DOC], q, verify=True, verifier=boom)
    assert not crashed["grounded"], "a checker failure must never grant an answer"


class FakeBackend:
    """Embeds by keyword buckets so cosine is predictable."""

    def __init__(self, up=True):
        self.up = up
        self.embed_calls = 0
        self.verdict = {"answerable": True}

    def available(self):
        return self.up

    async def embed(self, texts, task_type):
        if not self.up:
            raise ModelUnavailable("down")
        self.embed_calls += 1
        return [self._v(t) for t in texts]

    @staticmethod
    def _v(t):
        t = t.lower()
        return [1.0 if "braces" in t or "orthodont" in t else 0.0, 1.0 if "parking" in t else 0.0, 0.1]

    async def generate_json(self, prompt, schema, system):
        return self.verdict


async def test_hybrid_uses_vectors_and_finds_semantic_match():
    set_backend(FakeBackend())
    fb = FakeBackend()
    chunks = [
        {"id": "o", "title": "Orthodontics", "text": "We straighten teeth with aligners.", "tags": [], "vector": fb._v("orthodontics")},
        {"id": "p", "title": "Parking", "text": "Parking is behind the clinic.", "tags": [], "vector": fb._v("parking")},
    ]
    r = await analyze.search(chunks, "do you do braces")
    assert r["mode"] == "hybrid" and r["grounded"] is True
    assert r["chunks"][0]["id"] == "o"
    assert r["topSimilarity"] > 0.9


async def test_embedding_outage_falls_back_to_keyword():
    set_backend(FakeBackend(up=False))
    chunks = [{**CHUNKS[3], "vector": [1.0, 0.0, 0.1]}]
    r = await analyze.search(chunks, "root canal treatment")
    assert r["mode"] == "keyword" and r["grounded"]


def test_cosine():
    assert cosine([1, 0], [1, 0]) == 1
    assert cosine([1, 0], [0, 1]) == 0
    assert cosine([0, 0], [1, 1]) == 0
    assert math.isclose(cosine([1, 1], [1, 0]), 1 / math.sqrt(2))


# ---- retrieve / context -----------------------------------------------------------------------------

def test_retrieve_and_fallback():
    assert [c["id"] for c in lex.retrieve(CHUNKS, "whitening", 4)][0] == "faq-1"
    assert lex.retrieve(CHUNKS, "the and of") == []
    assert [c["id"] for c in context.retrieve_with_fallback(CHUNKS, "zzzz qqqq")] == ["company-facts"]
    no_base = [c for c in CHUNKS if c["id"] != "company-facts"]
    assert len(context.retrieve_with_fallback(no_base, "zzzz qqqq", 2)) == 2


def test_format_context():
    assert context.format_context([]) == "No matching knowledge documents were retrieved."
    out = context.format_context(CHUNKS[1:3])
    assert out.startswith("[Doc 1 | id=faq-1] How much does teeth whitening cost?\n")
    assert "\n\n[Doc 2 | id=faq-2]" in out


def test_similar_chunks_finds_same_topic_not_unrelated():
    a = {"id": "a", "title": "Old prices", "text": "Teeth whitening costs 6000 rupees per session at our clinic.", "tags": []}
    b = {"id": "b", "title": "New prices", "text": "Teeth whitening costs 7500 rupees per session at our clinic.", "tags": []}
    c = {"id": "c", "title": "Parking", "text": "Parking is available behind the building near the entrance.", "tags": []}
    hits = lex.similar_chunks([a, b, c], a)
    assert [h["chunk"]["id"] for h in hits] == ["b"]
    assert lex.similar_chunks([a, b, c], a, exclude=lambda x: x["id"] == "b") == []


# ---- gaps (port of feedback.test.js pure checks) ------------------------------------------------------

def test_redact_removes_personal_data():
    r = gaps.redact("call me on +91 98765 43210 or mail bob@example.com see https://x.io/a")
    assert "98765" not in r and "bob@example.com" not in r and "x.io" not in r
    assert "[phone]" in r and "[email]" in r and "[link]" in r
    assert len(gaps.redact("x" * 1000)) == 300


def test_is_trackable():
    for t in ["hi", "Thanks!", "ok", "good morning", ""]:
        assert gaps.is_trackable(t) is False, t
    for t in ["do you offer EMI financing", "wheelchair access?", "price of dentures"]:
        assert gaps.is_trackable(t) is True, t


def _cl(id, q, count=1, last="2026-01-01T00:00:00Z", first="2026-01-01T00:00:00Z", variants=None, ch=None):
    return {"id": id, "kind": "missing", "question": q, "variants": variants or [], "count": count,
            "channels": ch or {"chat": count}, "firstSeen": first, "lastSeen": last, "status": "open"}


def test_lexical_match_and_cluster_updates():
    open_ = [_cl("g1", "do you offer EMI financing")]
    assert gaps.find_lexical_match("EMI financing options?", open_)["id"] == "g1"
    assert gaps.find_lexical_match("where is parking", open_) is None
    c = gaps.add_to_cluster(open_[0], "emi financing available", "whatsapp", "d", "2026-02-02T00:00:00Z")
    assert c["count"] == 2 and c["channels"] == {"chat": 1, "whatsapp": 1} and c["detail"] == "d"
    assert c["variants"] == ["emi financing available"] and c["lastSeen"] == "2026-02-02T00:00:00Z"


def test_merge_clusters_and_sort():
    p = _cl("a", "q1", 3, first="2026-03-01T00:00:00Z", last="2026-03-05T00:00:00Z", ch={"chat": 3})
    o = _cl("b", "q2", 2, first="2026-01-01T00:00:00Z", last="2026-04-01T00:00:00Z", variants=["q3"], ch={"chat": 1, "x": 1})
    gaps.merge_clusters(p, [o])
    assert p["count"] == 5 and p["channels"] == {"chat": 4, "x": 1}
    assert p["variants"] == ["q2", "q3"]
    assert p["firstSeen"] == "2026-01-01T00:00:00Z" and p["lastSeen"] == "2026-04-01T00:00:00Z"
    ordered = gaps.sort_open([_cl("1", "a", 1, last="2026-05-01T00:00:00Z"), _cl("2", "b", 2), _cl("3", "c", 1, last="2026-06-01T00:00:00Z")])
    assert [c["id"] for c in ordered] == ["2", "3", "1"]


def test_plan_merges_is_conservative():
    cl = [_cl("a", "x", 5), _cl("b", "y", 2), _cl("c", "z", 1)]
    assert gaps.plan_merges(cl, [[0, 1], [1, 2], [2], [9, 0], "bad"]) == [("a", ["b"])]
    assert gaps.plan_merges(cl, "nope") == []


async def test_consolidate_uses_model_and_needs_two():
    class B(FakeBackend):
        async def generate_json(self, p, s, sys):
            return {"groups": [[0, 1]]}

    set_backend(B())
    assert await gaps.consolidate([_cl("a", "q", 1)]) == []
    assert await gaps.consolidate([_cl("a", "q", 1), _cl("b", "r", 4)]) == [("b", ["a"])]


async def test_semantic_match_best_effort():
    class B(FakeBackend):
        async def embed(self, texts, tt):
            return [[1.0, 0.0], [0.99, 0.1], [0.0, 1.0]][: len(texts)]

    set_backend(B())
    open_ = [_cl("a", "q1", 3), _cl("b", "q2", 1)]
    assert (await gaps.find_semantic_match("new question", open_))["id"] == "a"
    set_backend(FakeBackend(up=False))
    assert await gaps.find_semantic_match("new question", open_) is None


# ---- conflicts -----------------------------------------------------------------------------------------

def test_pair_key_describe_and_faq_wins():
    assert conflicts.pair_key("b", "a") == "a||b"
    docs = {"d1": {"id": "d1", "title": "Price list 2023", "source": "website", "uploadedAt": "2023-01-01"}}
    faq = {"id": "faq-1", "title": "Whitening price", "text": "A  b\n c", "tags": ["faq"]}
    doc = {"id": "c1", "title": "x", "text": "t", "tags": [], "sourceDocId": "d1"}
    assert conflicts.describe(faq, docs)["title"] == "FAQ: Whitening price"
    assert conflicts.describe(faq, docs)["excerpt"] == "A b c"
    d = conflicts.describe(doc, docs)
    assert d["source"] == "website" and d["title"] == "Price list 2023" and d["docId"] == "d1"
    recs = conflicts.build_records(
        [{"a": faq, "b": doc}, {"a": doc, "b": {**doc, "id": "c2"}}],
        [{"pair": 0, "topic": "Price"}, {"pair": 1, "topic": "Hours", "statementA": "9", "statementB": "10"}],
        docs,
    )
    assert recs[0]["status"] == "resolved" and recs[0]["resolution"] == "faq_wins" and recs[0]["resolvedAt"]
    assert recs[1]["status"] == "open" and recs[1]["resolution"] is None and recs[1]["resolvedAt"] is None
    assert recs[1]["id"].startswith("cf-") and recs[1]["topic"] == "Hours"


async def test_detect_finds_conflict_between_new_doc_and_existing(monkeypatch):
    chunks = [
        {"id": "old", "title": "Pricing", "text": "Teeth whitening costs 6000 rupees per session at our clinic.", "tags": [], "sourceDocId": "d-old"},
        {"id": "new", "title": "Pricing", "text": "Teeth whitening costs 7500 rupees per session at our clinic.", "tags": [], "sourceDocId": "d-new"},
        {"id": "park", "title": "Parking", "text": "Parking is available behind the building near the entrance.", "tags": [], "sourceDocId": "d-old"},
    ]
    docs = [{"id": "d-old", "title": "Old", "source": "document"}, {"id": "d-new", "title": "New", "source": "document"}]
    seen = {}

    class B(FakeBackend):
        async def generate_json(self, prompt, schema, system):
            seen["prompt"] = prompt
            return {"conflicts": [{"pair": 0, "topic": "Whitening price", "statementA": "7500", "statementB": "6000", "confidence": "high"},
                                  {"pair": 0, "topic": "low", "statementA": "", "statementB": "", "confidence": "low"},
                                  {"pair": 5, "topic": "bad", "statementA": "", "statementB": "", "confidence": "high"}]}

    set_backend(B())
    out = await conflicts.detect(chunks, "d-new", docs, [])
    assert out["checked"] == 1 and out["found"] == 1 and len(out["conflicts"]) == 1
    assert "6000" in seen["prompt"] and "7500" in seen["prompt"]
    assert out["conflicts"][0]["a"]["chunkId"] == "new"
    # a pair Node already knows about is not re-judged
    again = await conflicts.detect(chunks, "d-new", docs, ["new||old"])
    assert again == {"checked": 0, "found": 0, "conflicts": []}


async def test_detect_surfaces_model_failure():
    class B(FakeBackend):
        async def generate_json(self, *a):
            raise ModelUnavailable("no creds")

    set_backend(B())
    chunks = [
        {"id": "old", "title": "P", "text": "Teeth whitening costs 6000 rupees per session at our clinic.", "tags": [], "sourceDocId": "o"},
        {"id": "new", "title": "P", "text": "Teeth whitening costs 7500 rupees per session at our clinic.", "tags": [], "sourceDocId": "n"},
    ]
    with pytest.raises(ModelUnavailable):
        await conflicts.detect(chunks, "n", [], [])
