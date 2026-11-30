"""Tests for the S-014 Google bridge endpoints in viewer.py.

The endpoints run against the same real loopback fake Google server
as tests/test_google_bridge.py (bridge reached via env-configured
base URLs). No response may ever contain a token value.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FSPEC = importlib.util.spec_from_file_location("_google_fake", REPO / "tests" / "_google_fake.py")
fake = importlib.util.module_from_spec(FSPEC)
FSPEC.loader.exec_module(fake)


@pytest.fixture()
def server():
    httpd, state, base = fake.start_server()
    yield state, base
    httpd.shutdown()


def _client(tmp_path, monkeypatch, base, secrets=True):
    from fastapi.testclient import TestClient
    import viewer
    if secrets:
        secrets_path = tmp_path / "client_secrets.json"
        secrets_path.write_text(json.dumps(fake.client_secrets_json(base)))
    else:
        secrets_path = tmp_path / "absent.json"
    monkeypatch.setenv("BIFROST_GOOGLE_CLIENT_SECRETS", str(secrets_path))
    monkeypatch.setenv("BIFROST_GOOGLE_TOKEN_STORE", str(tmp_path / "google_tokens.json"))
    monkeypatch.setenv("BIFROST_GOOGLE_DB", str(tmp_path / "google.sqlite3"))
    monkeypatch.setenv("BIFROST_GOOGLE_API_BASE", base)
    monkeypatch.setenv("BIFROST_GOOGLE_OAUTH_BASE", base)
    _cleanup(viewer)
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def _cleanup(viewer):
    with viewer._google_bridge_lock:
        if viewer._google_bridge_cache.get("bridge") is not None:
            viewer._google_bridge_cache["bridge"].store.close()
        viewer._google_bridge_cache.clear()


def _connect(client, headers):
    r = client.get("/api/google/connect", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "authorization_required"
    assert "code_challenge_method=S256" in body["authorization_url"]
    r = client.post("/api/google/callback", headers=headers,
                    json={"code": "good-code", "state": body["state"]})
    assert r.status_code == 200, r.text
    return r.json()["connection"]


def test_google_endpoints_require_token(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base)
    try:
        assert client.get("/api/google/status").status_code == 401
        assert client.get("/api/google/connect").status_code == 401
        assert client.get("/api/google/files?connection_id=x").status_code == 401
        assert client.post("/api/google/import", json={}).status_code == 401
    finally:
        _cleanup(viewer)


def test_google_not_configured_flow(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base, secrets=False)
    try:
        r = client.get("/api/google/status", headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "not_configured"
        assert "guidance" in r.json()
        r = client.get("/api/google/connect", headers=headers)
        assert r.status_code == 200 and r.json()["status"] == "not_configured"
    finally:
        _cleanup(viewer)


def test_google_full_flow(tmp_path, monkeypatch, server):
    state, base = server
    client, headers, viewer = _client(tmp_path, monkeypatch, base)
    try:
        r = client.get("/api/google/status", headers=headers)
        assert r.status_code == 200 and r.json()["status"] == "configured"
        conn = _connect(client, headers)
        cid = conn["id"]
        assert fake.ACCESS_1 not in json.dumps(conn)
        r = client.get("/api/google/status", headers=headers)
        assert r.json()["status"] == "connected"
        # Paginated browse through the API: 27 root entries over 3 pages.
        r = client.get(f"/api/google/files?connection_id={cid}&parent=root&page_size=10",
                       headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["count"] == 27
        # Dry-run downloads nothing.
        r = client.post("/api/google/import", headers=headers, json={
            "connection_id": cid, "folder_ids": ["folder-a"], "dry_run": True})
        assert r.status_code == 200, r.text
        assert r.json()["count"] == 4
        assert state["downloads"] == 0 and state["exports"] == 0
        # Real import, then re-import: zero duplicates.
        r = client.post("/api/google/import", headers=headers, json={
            "connection_id": cid, "folder_ids": ["folder-a"]})
        assert r.status_code == 200, r.text
        assert r.json()["counts"]["imported"] == 4
        assert fake.REFRESH not in r.text and fake.ACCESS_1 not in r.text
        r = client.post("/api/google/import", headers=headers, json={
            "connection_id": cid, "folder_ids": ["folder-a"]})
        assert r.json()["counts"]["unchanged"] == 4
        assert state["exports"] == 2 and state["downloads"] == 2
        # Disconnect revokes and clears.
        r = client.post("/api/google/disconnect", headers=headers,
                        json={"connection_id": cid})
        assert r.status_code == 200 and r.json()["status"] == "disconnected"
        r = client.get(f"/api/google/files?connection_id={cid}&parent=root",
                       headers=headers)
        assert r.status_code == 401 and "token_revoked" in r.text
    finally:
        _cleanup(viewer)
