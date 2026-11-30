"""Tests for the S-012 Workspace UI endpoints in viewer.py."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path


def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    monkeypatch.setenv("BIFROST_WORKSPACE_DB", str(tmp_path / "workspace.sqlite3"))
    with viewer._workspace_store_lock:
        if viewer._workspace_store_cache.get("store") is not None:
            viewer._workspace_store_cache["store"].close()
        viewer._workspace_store_cache.clear()
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def _cleanup(viewer):
    with viewer._workspace_store_lock:
        if viewer._workspace_store_cache.get("store") is not None:
            viewer._workspace_store_cache["store"].close()
        viewer._workspace_store_cache.clear()


def test_workspace_endpoints_and_invariant(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        assert client.get("/api/workspace/drafts").status_code == 401
        corpus = tmp_path / "corpus.md"
        original = b"alpha\nbeta\n"
        corpus.write_bytes(original)
        os.utime(corpus, (1700000000, 1700000000))
        mtime = corpus.stat().st_mtime_ns
        r = client.post("/api/workspace/drafts", headers=headers, json={"title": "Doc", "source_file": str(corpus)})
        assert r.status_code == 200, r.text
        draft = r.json()["draft"]
        did = draft["id"]
        assert draft["source_hash"] == hashlib.sha256(original).hexdigest()
        r = client.post(f"/api/workspace/drafts/{did}/revisions", headers=headers, json={"content": "alpha\ngamma\n", "base_rev": 1})
        assert r.status_code == 200, r.text
        r = client.post(f"/api/workspace/drafts/{did}/revisions", headers=headers, json={"content": "x", "base_rev": 1})
        assert r.status_code == 409 and "revision_conflict" in r.text
        r = client.get(f"/api/workspace/drafts/{did}/diff?from_rev=1&to_rev=2", headers=headers)
        assert r.status_code == 200 and r.json()["added"] == 1 and r.json()["removed"] == 1
        r = client.get(f"/api/workspace/drafts/{did}/source-check", headers=headers)
        assert r.status_code == 200 and r.json()["unchanged"] is True
        r = client.post(f"/api/workspace/drafts/{did}/publish", headers=headers, json={})
        assert r.status_code == 403 and "publish_not_authorized" in r.text
        r = client.post(f"/api/workspace/drafts/{did}/publish", headers=headers, json={"authorized": True})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] in ("queued", "publish_payload_ready")
        assert body["payload"]["kind"] == "workspace_publish_v1"
        if body["status"] == "queued":
            assert body.get("ingest_job_id")
        r = client.get("/api/workspace/drafts", headers=headers)
        assert r.status_code == 200 and r.json()["count"] == 1
        # INVARIANT
        assert corpus.read_bytes() == original
        assert corpus.stat().st_mtime_ns == mtime
    finally:
        _cleanup(viewer)


def test_workspace_blank_draft_flow(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        r = client.post("/api/workspace/drafts", headers=headers, json={"title": "Blank", "content": "hi"})
        assert r.status_code == 200, r.text
        did = r.json()["draft"]["id"]
        r = client.get(f"/api/workspace/drafts/{did}", headers=headers)
        assert r.status_code == 200 and r.json()["draft"]["current_rev"] == 1
        assert client.get("/api/workspace/drafts/nope", headers=headers).status_code == 404
    finally:
        _cleanup(viewer)
