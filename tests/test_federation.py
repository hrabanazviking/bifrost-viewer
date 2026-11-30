"""Tests for S-018 Federation (scripts/federation.py) -- ACL and denial battery."""
from __future__ import annotations
import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "sdk"))
import federation as fed  # noqa: E402

DOCS = [
 {"document_id": "doc-1", "passage_id": "p-1", "corpus": "main", "text": "The cited passage about longships.", "classification": "shared", "source": "fixture", "provenance": {"source": "fixture", "document_id": "doc-1"}},
 {"document_id": "doc-secret", "passage_id": "p-s", "corpus": "main", "text": "CANARY-SECRET-TEXT", "classification": "secret", "source": "fixture"},
 {"document_id": "doc-excluded", "passage_id": "p-x", "corpus": "main", "text": "excluded text", "classification": "shared", "source": "fixture"},
 {"document_id": "doc-other", "passage_id": "p-o", "corpus": "other", "text": "other corpus text", "classification": "shared", "source": "fixture"},
]

def _backends():
    def search(q, corpus=None, limit=20):
        return {"results": list(DOCS), "count": len(DOCS), "total": len(DOCS)}
    def get_doc(doc_id):
        return next((dict(d) for d in DOCS if d["document_id"] == doc_id), None)
    def get_passage(pid):
        return next((dict(d) for d in DOCS if d["passage_id"] == pid), None)
    return {
        "corpora": lambda: [{"id": "main"}, {"id": "other"}],
        "search": search, "search_hybrid": search,
        "documents": get_doc, "passages": get_passage,
        "entities": lambda e: [dict(DOCS[0])],
        "graph_path": lambda a, b: [dict(DOCS[0])],
        "projects": lambda action, params: {"action": action, "projects": [{"id": "proj-1"}]},
    }

@pytest.fixture()
def svc(tmp_path):
    store = fed.FederationStore(tmp_path / "fed.sqlite3")
    s = fed.FederationService(store, _backends(), max_pending=2)
    yield s
    store.close()

def _key(svc, **kw):
    kw.setdefault("permissions", ["read"])
    kw.setdefault("corpora", ["main"])
    kw.setdefault("excluded_docs", ["doc-excluded"])
    return svc.store.create_key("reader-app", **kw)

def _denied(svc, key, method, params=None):
    with pytest.raises(fed.FederationError) as e:
        svc.dispatch(key, method, params or {})
    return e.value.code

def test_readonly_retrieves_cited_passage_with_provenance(svc):
    k = _key(svc)
    out = svc.dispatch(k["api_key"], "search.hybrid", {"q": "longships"})
    assert out["api_version"] == "1"
    res = out["result"]
    assert res["count"] == 1 and res["results"][0]["passage_id"] == "p-1"
    item = res["results"][0]
    assert item["provenance"]["document_id"] == "doc-1" and item["visibility_labels"]
    assert "untrusted" in res["untrusted_data_notice"]
    p = svc.dispatch(k["api_key"], "passages.get", {"passage_id": "p-1"})["result"]
    assert p["text"].startswith("The cited passage") and p["content_trust"].startswith("untrusted")
    corpora = svc.dispatch(k["api_key"], "corpora.list")["result"]
    assert [c["id"] for c in corpora["corpora"]] == ["main"]

def test_readonly_denial_matrix(svc):
    k = _key(svc); key = k["api_key"]
    assert _denied(svc, key, "jobs.submit", {"job_id": "j1"}) == "forbidden_method"
    assert _denied(svc, key, "jobs.pause", {"job_id": "j1"}) == "forbidden_method"
    assert _denied(svc, key, "export.request", {"consent_token": "c", "scope": "s", "destination": "d"}) == "forbidden_method"
    assert _denied(svc, key, "sources.append", {"source": "blog", "text": "x"}) == "forbidden_method"
    assert _denied(svc, key, "project.list") == "forbidden_method"
    assert _denied(svc, key, "project.search", {"q": "x"}) == "forbidden_method"
    assert _denied(svc, key, "project.events") == "forbidden_method"
    assert _denied(svc, key, "search.hybrid", {"q": "x", "corpus": "other"}) == "corpus_forbidden"
    # jobs.status IS readable for a read key
    assert svc.dispatch(key, "jobs.status", {"job_id": "j1"})["result"]["job_id"] == "j1"

def test_append_key_cannot_read_or_export(svc):
    k = svc.store.create_key("appender", permissions=["append"], corpora=["main"], sources=["blog"])
    key = k["api_key"]
    out = svc.dispatch(key, "sources.append", {"source": "blog", "title": "t", "text": "hello", "idempotency_key": "idem-1"})
    assert out["result"]["status"] == "pending"
    again = svc.dispatch(key, "sources.append", {"source": "blog", "text": "hello", "idempotency_key": "idem-1"})
    assert again["result"]["deduped"] is True
    assert _denied(svc, key, "search.hybrid", {"q": "x"}) == "forbidden_method"
    assert _denied(svc, key, "export.request", {"consent_token": "c", "scope": "s", "destination": "d"}) == "forbidden_method"
    assert _denied(svc, key, "sources.append", {"source": "not-allowed", "text": "x"}) == "forbidden_scope"

def test_append_queue_bounded(svc):
    k = svc.store.create_key("app2", permissions=["append"], sources=["blog"])
    for i in range(2):
        svc.dispatch(k["api_key"], "sources.append", {"source": "blog", "text": f"x{i}"})
    assert _denied(svc, k["api_key"], "sources.append", {"source": "blog", "text": "overflow"}) == "queue_full"

def test_export_consent_flow(svc):
    k = svc.store.create_key("exporter", permissions=["export"], corpora=["main"])
    key = k["api_key"]
    assert _denied(svc, key, "export.request", {"scope": "main/docs", "destination": "local"}) == "consent_required"
    assert _denied(svc, key, "export.request", {"consent_token": "owner-yes", "scope": "bulk", "destination": "local"}) == "export_denied"
    out = svc.dispatch(key, "export.request", {"consent_token": "owner-yes", "scope": "main/docs", "destination": "local", "corpus": "main", "quantity": 3})
    assert out["result"]["status"] == "recorded"
    ex = svc.list_exports(); assert len(ex) == 1 and "owner-yes" not in str(ex)

def test_revoked_and_rotated(svc):
    k = _key(svc)
    svc.store.revoke_key(k["key_id"])
    assert _denied(svc, k["api_key"], "brain.health") == "key_revoked"
    k2 = _key(svc); old = k2["api_key"]
    rot = svc.store.rotate_key(k2["key_id"])
    assert _denied(svc, old, "brain.health") == "unauthorized"
    assert svc.dispatch(rot["api_key"], "brain.health")["result"]["status"] == "ok"

def test_expired_and_not_yet_valid(svc):
    k = svc.store.create_key("old", permissions=["read"], expires_at="2000-01-01T00:00:00+00:00")
    assert _denied(svc, k["api_key"], "brain.health") == "key_expired"
    k2 = svc.store.create_key("future", permissions=["read"], not_before="2999-01-01T00:00:00+00:00")
    assert _denied(svc, k2["api_key"], "brain.health") == "key_expired"

def test_quota_exceeded(svc):
    k = svc.store.create_key("limited", permissions=["read"], corpora=["main"], max_requests=2, window_seconds=3600)
    svc.dispatch(k["api_key"], "brain.health"); svc.dispatch(k["api_key"], "brain.health")
    assert _denied(svc, k["api_key"], "brain.health") == "quota_exceeded"

def test_private_and_excluded_invisible_in_results_and_counts(svc):
    k = _key(svc)
    res = svc.dispatch(k["api_key"], "search.hybrid", {"q": "x"})["result"]
    ids = [r["document_id"] for r in res["results"]]
    assert ids == ["doc-1"] and res["count"] == 1  # secret, excluded, other-corpus all gone, count recomputed
    assert _denied(svc, k["api_key"], "documents.get", {"document_id": "doc-secret"}) == "forbidden_scope"
    assert _denied(svc, k["api_key"], "documents.get", {"document_id": "doc-excluded"}) == "forbidden_scope"

def test_audit_has_no_excerpt_or_key_material(svc, tmp_path):
    k = _key(svc)
    svc.dispatch(k["api_key"], "search.hybrid", {"q": "longships"})
    _denied(svc, k["api_key"], "export.request", {})
    audit = svc.store.list_audit()
    blob = str(audit)
    assert "longships" not in blob and "cited passage" not in blob and k["api_key"] not in blob
    assert {a["outcome"] for a in audit} == {"allowed", "denied"}
    raw_db = (tmp_path / "fed.sqlite3").read_bytes()
    assert k["api_key"].encode() not in raw_db  # only the hash is stored

def test_changes_cursor_replay_and_invalid(svc):
    k = _key(svc)
    svc.store.record_event("doc.updated", {"document_id": "doc-1"})
    first = svc.dispatch(k["api_key"], "changes.subscribe", {})["result"]
    assert first["count"] >= 1 and first["next_cursor"]
    svc.store.record_event("doc.updated", {"document_id": "doc-2"})
    replay = svc.dispatch(k["api_key"], "changes.subscribe", {"cursor": first["next_cursor"]})["result"]
    assert replay["count"] == 1 and replay["events"][0]["payload"]["document_id"] == "doc-2"
    assert _denied(svc, k["api_key"], "changes.subscribe", {"cursor": "ev999.deadbeef"}) == "cursor_invalid"
    tampered = first["next_cursor"][:-2] + "zz"
    assert _denied(svc, k["api_key"], "changes.subscribe", {"cursor": tampered}) == "cursor_invalid"

def test_reconnect_new_instance_resumes_via_cursor(svc, tmp_path):
    k = _key(svc)
    svc.store.record_event("doc.updated", {"document_id": "doc-1"})
    cur = svc.dispatch(k["api_key"], "changes.subscribe", {})["result"]["next_cursor"]
    svc.store.record_event("doc.updated", {"document_id": "doc-9"})
    # disconnect/reconnect: brand-new store+service over the same DB file
    store2 = fed.FederationStore(tmp_path / "fed.sqlite3")
    svc2 = fed.FederationService(store2, _backends())
    try:
        out = svc2.dispatch(k["api_key"], "changes.subscribe", {"cursor": cur})["result"]
        assert out["count"] == 1 and out["events"][0]["payload"]["document_id"] == "doc-9"
    finally: store2.close()

def test_operator_jobs_and_project_read_are_distinct(svc):
    op = svc.store.create_key("operator", permissions=["graph-admin"])
    assert svc.dispatch(op["api_key"], "jobs.submit", {"job_id": "j9"})["result"]["status"] == "submitted"
    assert _denied(svc, op["api_key"], "project.list") == "forbidden_method"  # graph-admin != project-read
    pr = svc.store.create_key("proj", permissions=["project-read"])
    assert svc.dispatch(pr["api_key"], "project.list")["result"]["projects"][0]["id"] == "proj-1"
    assert _denied(svc, pr["api_key"], "search.hybrid", {"q": "x"}) == "forbidden_method"

def test_unknown_key_and_method_scope(svc):
    assert _denied(svc, "bfk_not-a-real-key", "brain.health") == "unauthorized"
    k = svc.store.create_key("scoped", permissions=["read"], methods=["brain.health"])
    assert _denied(svc, k["api_key"], "search.hybrid", {"q": "x"}) == "forbidden_method"

def test_sdk_and_openapi(tmp_path):
    import bifrost_sdk as sdkmod
    store = fed.FederationStore(tmp_path / "fed2.sqlite3")
    svc = fed.FederationService(store, _backends())
    k = svc.store.create_key("sdk-app", permissions=["read"], corpora=["main"], excluded_docs=["doc-excluded"])
    def exchange(method, url, headers, body):
        import json as _j
        payload = _j.loads(body)
        try:
            out = svc.dispatch(headers["X-Federation-Key"], payload["method"], payload.get("params"))
            return 200, _j.dumps(out).encode()
        except fed.FederationError as e:
            return 403, _j.dumps({"error": {"code": e.code, "message": e.message}}).encode()
    client = sdkmod.BifrostSDK("http://localhost", k["api_key"], exchange=exchange)
    assert client.health()["status"] == "ok"
    assert client.search_hybrid("longships")["count"] == 1
    with pytest.raises(sdkmod.SDKError) as e: client.jobs_submit(job_id="x")
    assert e.value.code == "forbidden_method"
    doc = fed.openapi_document(); assert doc["openapi"].startswith("3.") and "/call" in doc["paths"]
    store.close()

def test_viewer_federation_endpoints(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    monkeypatch.setenv("BIFROST_FEDERATION_DB", str(tmp_path / "fed-ui.sqlite3"))
    viewer._federation_backends.clear(); viewer._federation_backends.update(_backends())
    with viewer._federation_lock:
        svc = viewer._federation_cache.get("service")
        if svc is not None: svc.store.close()
        viewer._federation_cache.clear(); viewer._federation_cache["module"] = fed
    try:
        client = TestClient(viewer.app, base_url="http://localhost")
        assert client.get("/api/federation/v1/openapi.json").json()["info"]["version"] == "1"
        # no key -> 401; owner token is NOT a federation key -> 401
        assert client.post("/api/federation/v1/call", json={"method": "brain.health"}).status_code == 401
        owner = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
        assert client.post("/api/federation/v1/call", headers=owner, json={"method": "brain.health"}).status_code == 401
        key = viewer._federation_service().store.create_key("ui-app", permissions=["read"], corpora=["main"], excluded_docs=["doc-excluded"])
        h = {"X-Federation-Key": key["api_key"]}
        r = client.post("/api/federation/v1/call", headers=h, json={"method": "search.hybrid", "params": {"q": "longships"}})
        assert r.status_code == 200, r.text
        assert r.json()["result"]["count"] == 1
        r = client.post("/api/federation/v1/call", headers=h, json={"method": "jobs.submit", "params": {"job_id": "j"}})
        assert r.status_code == 403 and "forbidden_method" in r.text
    finally:
        with viewer._federation_lock:
            svc = viewer._federation_cache.get("service")
            if svc is not None: svc.store.close()
            viewer._federation_cache.clear()
        viewer._federation_backends.clear()
