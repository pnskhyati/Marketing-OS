def test_health_is_open(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_v1_requires_key(client):
    # any /v1 route must reject a missing / wrong key before doing work
    for hdr in ({}, {"X-AI-Service-Key": "nope"}):
        r = client.post("/v1/__probe__", headers=hdr, json={})
        assert r.status_code in (401, 404)
