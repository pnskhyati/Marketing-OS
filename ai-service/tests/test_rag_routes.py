"""HTTP contract for /v1/rag/*: auth, validation, stateless behaviour, honest model failures."""
import pytest

from app.rag.embeddings import ModelUnavailable, set_backend
from tests.test_rag_core import CHUNKS, FakeBackend


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("RAG_VERIFY", "off")
    set_backend(None)
    yield
    set_backend(None)


ROUTES = ["search", "analyze", "verify", "retrieve", "retrieve-with-fallback", "similar", "format-context",
          "gaps/redact", "gaps/match", "gaps/consolidate", "conflicts/detect"]


@pytest.mark.parametrize("route", ROUTES)
def test_every_route_requires_the_service_key(client, route):
    assert client.post(f"/v1/rag/{route}", json={}).status_code == 401
    assert client.post(f"/v1/rag/{route}", json={}, headers={"X-AI-Service-Key": "wrong"}).status_code == 401


def test_search_route(client, auth):
    r = client.post("/v1/rag/search", headers=auth, json={"query": "how much is whitening", "chunks": CHUNKS, "workspace_id": "ws-1"})
    assert r.status_code == 200
    body = r.json()
    assert body["grounded"] is True and body["chunks"][0]["id"] == "faq-1" and body["mode"] == "keyword"
    assert body["conflict"] is False and body["conflicts"] == []


def test_search_preserves_extra_chunk_fields_and_strips_vectors(client, auth):
    chunks = [{**CHUNKS[3], "sourceDocId": "d1", "vector": [0.1, 0.2]}]
    r = client.post("/v1/rag/search", headers=auth, json={"query": "root canal treatment", "chunks": chunks})
    c = r.json()["chunks"][0]
    assert c["sourceDocId"] == "d1" and "vector" not in c


def test_validation(client, auth):
    assert client.post("/v1/rag/search", headers=auth, json={"query": "x"}).status_code == 422
    assert client.post("/v1/rag/search", headers=auth, json={"chunks": []}).status_code == 422
    assert client.post("/v1/rag/search", headers=auth, json={"query": "x", "chunks": [{"title": "no id"}]}).status_code == 422
    assert client.post("/v1/rag/search", headers=auth, json={"query": "x", "chunks": [], "top_k": 0}).status_code == 422
    assert client.post("/v1/rag/search", headers=auth, json={"query": "q" * 5000, "chunks": []}).status_code == 422


def test_stateless_between_requests(client, auth):
    a = client.post("/v1/rag/search", headers=auth, json={"query": "whitening", "chunks": CHUNKS}).json()
    b = client.post("/v1/rag/search", headers=auth, json={"query": "whitening", "chunks": [CHUNKS[2]]}).json()
    assert a["grounded"] and not b["grounded"]


def test_retrieve_family(client, auth):
    r = client.post("/v1/rag/retrieve", headers=auth, json={"query": "whitening", "chunks": CHUNKS, "top_k": 2}).json()
    assert r["chunks"][0]["id"] == "faq-1"
    r = client.post("/v1/rag/retrieve-with-fallback", headers=auth, json={"query": "zzzz", "chunks": CHUNKS}).json()
    assert [c["id"] for c in r["chunks"]] == ["company-facts"]
    r = client.post("/v1/rag/format-context", headers=auth, json={"chunks": CHUNKS[1:2]}).json()
    assert r["context"].startswith("[Doc 1 | id=faq-1]")


def test_analyze_and_similar(client, auth):
    r = client.post("/v1/rag/analyze", headers=auth, json={"query": "whitening", "chunks": CHUNKS}).json()
    assert r["hybrid"] is False and r["ranked"][0]["i"] == 1 and r["topCoverage"] > 0
    a = {"id": "a", "title": "t", "text": "Teeth whitening costs 6000 rupees per session at our clinic.", "sourceDocId": "d1"}
    b = {"id": "b", "title": "t", "text": "Teeth whitening costs 7500 rupees per session at our clinic.", "sourceDocId": "d2"}
    r = client.post("/v1/rag/similar", headers=auth, json={"chunks": [a, b], "chunk": a, "exclude_source_doc_id": "d1"}).json()
    assert [h["chunk"]["id"] for h in r["hits"]] == ["b"]


def test_verify_fails_closed_without_model(client, auth):
    class Down(FakeBackend):
        async def generate_json(self, *a):
            raise ModelUnavailable("no creds")

    set_backend(Down())
    r = client.post("/v1/rag/verify", headers=auth, json={"query": "q", "chunks": CHUNKS[:1]})
    assert r.status_code == 200 and r.json() == {"answerable": False}


def test_gaps_routes(client, auth):
    r = client.post("/v1/rag/gaps/redact", headers=auth, json={"text": "mail bob@example.com price of dentures"}).json()
    assert r["text"] == "mail [email] price of dentures" and r["trackable"] is True
    assert client.post("/v1/rag/gaps/redact", headers=auth, json={"text": "thanks!"}).json()["trackable"] is False
    open_ = [{"id": "g1", "question": "do you offer EMI financing", "count": 1}]
    r = client.post("/v1/rag/gaps/match", headers=auth, json={"question": "EMI financing options?", "open_clusters": open_}).json()
    assert r == {"cluster_id": "g1", "method": "lexical"}


def test_consolidate_503_when_model_down(client, auth):
    class Down(FakeBackend):
        async def generate_json(self, *a):
            raise ModelUnavailable("no creds")

    set_backend(Down())
    cl = [{"id": "a", "question": "q1", "count": 1, "firstSeen": "x", "lastSeen": "x"},
          {"id": "b", "question": "q2", "count": 1, "firstSeen": "x", "lastSeen": "x"}]
    r = client.post("/v1/rag/gaps/consolidate", headers=auth, json={"clusters": cl})
    assert r.status_code == 503 and "unavailable" in r.json()["detail"].lower()


def test_conflicts_route_503_not_fake_result(client, auth):
    class Down(FakeBackend):
        async def generate_json(self, *a):
            raise ModelUnavailable("no creds")

    set_backend(Down())
    chunks = [
        {"id": "old", "title": "P", "text": "Teeth whitening costs 6000 rupees per session at our clinic.", "sourceDocId": "o"},
        {"id": "new", "title": "P", "text": "Teeth whitening costs 7500 rupees per session at our clinic.", "sourceDocId": "n"},
    ]
    r = client.post("/v1/rag/conflicts/detect", headers=auth, json={"chunks": chunks, "doc_id": "n"})
    assert r.status_code == 503


def test_conflicts_route_ok(client, auth):
    class B(FakeBackend):
        async def generate_json(self, *a):
            return {"conflicts": [{"pair": 0, "topic": "Price", "statementA": "7500", "statementB": "6000", "confidence": "high"}]}

    set_backend(B())
    chunks = [
        {"id": "old", "title": "P", "text": "Teeth whitening costs 6000 rupees per session at our clinic.", "sourceDocId": "o"},
        {"id": "new", "title": "P", "text": "Teeth whitening costs 7500 rupees per session at our clinic.", "sourceDocId": "n"},
    ]
    r = client.post("/v1/rag/conflicts/detect", headers=auth, json={"chunks": chunks, "doc_id": "n", "docs": [{"id": "o", "title": "Old"}]}).json()
    assert r["found"] == 1 and r["conflicts"][0]["status"] == "open"
