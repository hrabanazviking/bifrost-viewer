"""Tests for the gate evidence connection (GET /api/gate/evidence).

The endpoint is exercised over real HTTP through the real FastAPI app
(TestClient). Retrieval internals are replaced at the module boundary
(the seams the endpoint itself calls) with a fake DB connection serving
fixed rows, so the shaping, auth, k clamping and cache behaviour under
test are the endpoint's own. The live end-to-end proof against the real
corpus is the shadow-instance run recorded in the campaign state file.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import viewer

AUTH = {"Authorization": "Bearer test-token"}
LONG_TEXT = "evidence " * 800  # 7200 chars, well past the snippet bound


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, _sql, _params=None):
        pass

    def fetchall(self):
        return self._rows


class _Conn:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return _Cursor(self._rows)


@pytest.fixture
def gate(monkeypatch):
    """Wire fake retrieval seams + a clean gate cache; yield (client, calls)."""
    calls = {"hybrid": 0, "keyword": 0, "ks": []}
    rows = [(101, LONG_TEXT, "Cats of the North"), (102, "short text", "Dogs")]

    def fake_embedding(text, embed_fn=None, model=None):
        return [0.1, 0.2, 0.3], False

    def fake_hybrid(query, embedding, k, conn_factory=None):
        calls["hybrid"] += 1
        calls["ks"].append(k)
        return [{"id": 101, "doc_id": 11, "sim": 0.9, "score": 0.031, "content_hash": "a"},
                {"id": 102, "doc_id": 12, "sim": 0.5, "score": 0.017, "content_hash": "b"}][:k]

    def fake_keyword(query, k):
        calls["keyword"] += 1
        calls["ks"].append(k)
        return [{"id": 102, "doc_id": 12, "sim": 0.0, "score": 2.5}][:k]

    monkeypatch.setattr(viewer, "cached_query_embedding", fake_embedding)
    monkeypatch.setattr(viewer, "_hybrid_hits", fake_hybrid)
    monkeypatch.setattr(viewer, "_keyword_hits", fake_keyword)
    monkeypatch.setattr(viewer, "db_conn", lambda: _Conn(rows))
    viewer._gate_cache.clear()
    with TestClient(viewer.app, base_url="http://localhost") as client:
        yield client, calls
    viewer._gate_cache.clear()


def test_shape_and_fields(gate):
    client, _calls = gate
    r = client.get("/api/gate/evidence", params={"q": "cats"}, headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"query", "search_mode", "degraded", "took_ms", "hits"}
    assert body["query"] == "cats"
    assert body["search_mode"] == "hybrid"
    assert body["degraded"] is False
    assert isinstance(body["took_ms"], (int, float)) and body["took_ms"] >= 0
    assert len(body["hits"]) == 2
    hit = body["hits"][0]
    assert set(hit) == {"doc_id", "chunk_id", "title", "score", "snippet"}
    assert hit["doc_id"] == 11 and hit["chunk_id"] == 101
    assert hit["title"] == "Cats of the North"
    assert hit["score"] == pytest.approx(0.031)


def test_snippet_bounded(gate):
    client, _calls = gate
    r = client.get("/api/gate/evidence", params={"q": "cats"}, headers=AUTH)
    hits = r.json()["hits"]
    assert len(hits[0]["snippet"]) == 600
    assert hits[1]["snippet"] == "short text"


def test_k_default_and_cap(gate):
    client, calls = gate
    client.get("/api/gate/evidence", params={"q": "one"}, headers=AUTH)
    assert calls["ks"][-1] == 3
    client.get("/api/gate/evidence", params={"q": "two", "k": 50}, headers=AUTH)
    assert calls["ks"][-1] == 10
    client.get("/api/gate/evidence", params={"q": "three", "k": 1}, headers=AUTH)
    assert calls["ks"][-1] == 1


def test_auth_required(gate):
    client, _calls = gate
    assert client.get("/api/gate/evidence", params={"q": "cats"}).status_code in (401, 403)
    bad = {"Authorization": "Bearer not-the-token"}
    assert client.get("/api/gate/evidence", params={"q": "cats"}, headers=bad).status_code in (401, 403)


def test_cache_second_identical_query(gate):
    client, calls = gate
    r1 = client.get("/api/gate/evidence", params={"q": "cache me"}, headers=AUTH)
    r2 = client.get("/api/gate/evidence", params={"q": "cache me"}, headers=AUTH)
    assert calls["hybrid"] == 1
    assert r1.json()["hits"] == r2.json()["hits"]
    client.get("/api/gate/evidence", params={"q": "cache me", "k": 2}, headers=AUTH)
    assert calls["hybrid"] == 2


def test_keyword_fallback_is_degraded(gate, monkeypatch):
    client, calls = gate

    def boom(text, embed_fn=None, model=None):
        raise RuntimeError("embedder down")

    monkeypatch.setattr(viewer, "cached_query_embedding", boom)
    r = client.get("/api/gate/evidence", params={"q": "fallback"}, headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["search_mode"] == "keyword"
    assert body["degraded"] is True
    assert calls["keyword"] == 1
    assert body["hits"][0]["chunk_id"] == 102
    assert body["hits"][0]["title"] == "Dogs"


def test_empty_query_rejected(gate):
    client, _calls = gate
    assert client.get("/api/gate/evidence", params={"q": "  "}, headers=AUTH).status_code == 400
