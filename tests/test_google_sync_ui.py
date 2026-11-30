"""Tests for the S-015 Google sync endpoints in viewer.py.

Endpoints run against the same real loopback fake Google server as
tests/test_google_sync.py, with the workspace DB in a tmp dir. The
headline proof at this surface: a both-sides change lists as a
conflict with both sides' hashes/revisions, resolving keep_both
leaves both contents retrievable, and no response ever contains a
token value.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fake = _load("_google_fake", REPO / "tests" / "_google_fake.py")
ws = _load("workspace", REPO / "scripts" / "workspace.py")


@pytest.fixture()
def server():
    httpd, state, base = fake.start_server()
    yield state, base
    httpd.shutdown()


def _cleanup(viewer):
    with viewer._google_bridge_lock:
        if viewer._google_sync_cache.get("sync") is not None:
            viewer._google_sync_cache["sync"].store.close()
        viewer._google_sync_cache.clear()
        if viewer._google_bridge_cache.get("bridge") is not None:
            viewer._google_bridge_cache["bridge"].store.close()
        viewer._google_bridge_cache.clear()
    with viewer._workspace_store_lock:
        if viewer._workspace_store_cache.get("store") is not None:
            viewer._workspace_store_cache["store"].close()
        viewer._workspace_store_cache.clear()


def _client(tmp_path, monkeypatch, base):
    from fastapi.testclient import TestClient
    import viewer
    secrets_path = tmp_path / "client_secrets.json"
    secrets_path.write_text(json.dumps(fake.client_secrets_json(base)))
    monkeypatch.setenv("BIFROST_GOOGLE_CLIENT_SECRETS", str(secrets_path))
    monkeypatch.setenv("BIFROST_GOOGLE_TOKEN_STORE", str(tmp_path / "google_tokens.json"))
    monkeypatch.setenv("BIFROST_GOOGLE_DB", str(tmp_path / "google.sqlite3"))
    monkeypatch.setenv("BIFROST_WORKSPACE_DB", str(tmp_path / "workspace.sqlite3"))
    monkeypatch.setenv("BIFROST_GOOGLE_API_BASE", base)
    monkeypatch.setenv("BIFROST_GOOGLE_OAUTH_BASE", base)
    _cleanup(viewer)
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def _connect(client, headers):
    r = client.get("/api/google/connect", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    r = client.post("/api/google/callback", headers=headers,
                    json={"code": "good-code", "state": body["state"]})
    assert r.status_code == 200, r.text
    return r.json()["connection"]


def _draft(tmp_path, title="UI Sync Doc", content="ui v1"):
    store = ws.WorkspaceStore(tmp_path / "workspace.sqlite3")
    try:
        return store.create_draft(title, content)
    finally:
        store.close()


def _edit_local(tmp_path, draft_id, content, base_rev):
    store = ws.WorkspaceStore(tmp_path / "workspace.sqlite3")
    try:
        return store.add_revision(draft_id, content, base_rev=base_rev)
    finally:
        store.close()


def test_sync_endpoints_require_token(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base)
    try:
        assert client.post("/api/google/export", json={}).status_code == 401
        assert client.post("/api/google/sync", json={}).status_code == 401
        assert client.get("/api/google/conflicts").status_code == 401
        assert client.post("/api/google/revoke", json={}).status_code == 401
        assert client.post("/api/google/conflicts/x/resolve", json={}).status_code == 401
    finally:
        _cleanup(viewer)


def test_export_then_reexport_unchanged_via_api(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base)
    try:
        conn = _connect(client, headers)
        draft = _draft(tmp_path)
        r = client.post("/api/google/export", headers=headers, json={
            "connection_id": conn["id"], "draft_id": draft["id"],
            "folder_id": "folder-a"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "created"
        fid = r.json()["file_id"]
        assert state["contents"][fid] == b"ui v1"
        writes_before = len(state["writes"])
        r = client.post("/api/google/export", headers=headers, json={
            "connection_id": conn["id"], "draft_id": draft["id"]})
        assert r.json()["status"] == "unchanged"
        assert len(state["writes"]) == writes_before
        r = client.get("/api/google/conflicts", headers=headers,
                       params={"connection_id": conn["id"]})
        assert r.status_code == 200 and r.json()["count"] == 0
        for secret in (fake.ACCESS_1, fake.REFRESH, fake.CLIENT_SECRET):
            assert secret not in r.text
    finally:
        _cleanup(viewer)


def test_conflict_list_and_resolve_keep_both_via_api(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base)
    try:
        conn = _connect(client, headers)
        cid = conn["id"]
        draft = _draft(tmp_path)
        r = client.post("/api/google/export", headers=headers, json={
            "connection_id": cid, "draft_id": draft["id"]})
        fid = r.json()["file_id"]
        _edit_local(tmp_path, draft["id"], "ui local v2", base_rev=1)
        fake.record_remote_edit(state, fid, b"ui remote v2")
        r = client.post("/api/google/export", headers=headers, json={
            "connection_id": cid, "draft_id": draft["id"], "behavior": "new_revision"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "conflict"
        assert [w for w in state["writes"] if w["op"] == "update"] == []
        r = client.get("/api/google/conflicts", headers=headers,
                       params={"connection_id": cid})
        assert r.json()["count"] == 1
        view = r.json()["conflicts"][0]
        import hashlib
        assert view["local"]["current_content_hash"] == hashlib.sha256(b"ui local v2").hexdigest()
        assert view["remote"]["seen_revision"] == state["files"][fid]["headRevisionId"]
        assert view["remote"]["synced_revision"] != view["remote"]["seen_revision"]
        r = client.post(f"/api/google/conflicts/{view['id']}/resolve",
                        headers=headers,
                        json={"connection_id": cid, "choice": "keep_both"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "resolved"
        copy_id = r.json()["copy_file_id"]
        assert state["contents"][copy_id] == b"ui local v2"   # both sides retrievable
        assert state["contents"][fid] == b"ui remote v2"
        r = client.get("/api/google/conflicts", headers=headers,
                       params={"connection_id": cid})
        assert r.json()["count"] == 0
    finally:
        _cleanup(viewer)


def test_sync_endpoint_pulls_remote_change(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base)
    try:
        conn = _connect(client, headers)
        cid = conn["id"]
        draft = _draft(tmp_path)
        r = client.post("/api/google/export", headers=headers, json={
            "connection_id": cid, "draft_id": draft["id"]})
        fid = r.json()["file_id"]
        fake.record_remote_edit(state, fid, b"ui remote edit")
        r = client.post("/api/google/sync", headers=headers,
                        json={"connection_id": cid})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "ok"
        pulled = [a for a in r.json()["applied"] if a["file_id"] == fid]
        assert pulled and pulled[-1]["status"] == "pulled"
        assert fake.ACCESS_1 not in r.text and fake.REFRESH not in r.text
    finally:
        _cleanup(viewer)


def test_revoke_endpoint_deletes_token_and_marks_revoked(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base)
    try:
        conn = _connect(client, headers)
        cid = conn["id"]
        r = client.post("/api/google/revoke", headers=headers,
                        json={"connection_id": cid})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "revoked" and r.json()["revoked"] is True
        assert state["revokes"] == 1
        on_disk = json.loads((tmp_path / "google_tokens.json").read_text())
        assert cid not in on_disk
        r = client.get("/api/google/status", headers=headers)
        statuses = {c["id"]: c["status"] for c in r.json()["connections"]}
        assert statuses[cid] == "revoked"
        assert fake.ACCESS_1 not in r.text and fake.REFRESH not in r.text
    finally:
        _cleanup(viewer)
