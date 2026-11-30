"""Tests for the S-016 Longhouse UI endpoints in viewer.py."""
from __future__ import annotations

import subprocess
from pathlib import Path


def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    monkeypatch.setenv("BIFROST_LONGHOUSE_DB", str(tmp_path / "longhouse.sqlite3"))
    with viewer._longhouse_store_lock:
        if viewer._longhouse_store_cache.get("store") is not None:
            viewer._longhouse_store_cache["store"].close()
        viewer._longhouse_store_cache.clear()
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def _cleanup(viewer):
    with viewer._longhouse_store_lock:
        if viewer._longhouse_store_cache.get("store") is not None:
            viewer._longhouse_store_cache["store"].close()
        viewer._longhouse_store_cache.clear()


def test_longhouse_endpoints_flow(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        assert client.get("/api/longhouse").status_code == 401
        r = client.post("/api/longhouse/projects", headers=headers,
                        json={"name": "Viewer Proj", "actor": "owner"})
        assert r.status_code == 200, r.text
        pid = r.json()["project"]["id"]
        r = client.post(f"/api/longhouse/projects/{pid}/status", headers=headers,
                        json={"status": "completed", "actor": "owner"})
        assert r.status_code == 409 and "exit_criterion_required" in r.text
        r = client.post(f"/api/longhouse/projects/{pid}/status", headers=headers,
                        json={"status": "active", "actor": "owner", "evidence": "go",
                              "job_id": "job-7"})
        assert r.status_code == 200, r.text
        ev = r.json()["project"]["event"]
        assert ev["correlation_id"] == "job-7" and ev["before"] == {"status": "queued"}
        r = client.post(f"/api/longhouse/projects/{pid}/tasks", headers=headers,
                        json={"title": "wire it"})
        assert r.status_code == 200, r.text
        tid = r.json()["task"]["id"]
        r = client.post(f"/api/longhouse/tasks/{tid}/status", headers=headers,
                        json={"status": "active", "actor": "agent-1", "provisional": True})
        assert r.status_code == 200 and r.json()["task"]["event"]["provisional"] is True
        r = client.post("/api/longhouse/ideas", headers=headers, json={"title": "Moon base"})
        assert r.status_code == 200 and r.json()["idea"]["launches_session"] is False
        r = client.post(f"/api/longhouse/projects/{pid}/documents", headers=headers,
                        json={"document_id": "doc-42", "title": "Spec"})
        assert r.status_code == 200, r.text
        r = client.get("/api/longhouse/search?q=wire", headers=headers)
        assert r.status_code == 200 and r.json()["tasks"][0]["id"] == tid
        r = client.get(f"/api/longhouse/projects/{pid}", headers=headers)
        body = r.json()
        assert body["project"]["id"] == pid and len(body["timeline"]) >= 2
        assert body["documents"][0]["document_id"] == "doc-42"
        r = client.get("/api/longhouse", headers=headers)
        assert r.status_code == 200 and r.json()["counts"]["projects"] == 1
        assert client.get("/api/longhouse/projects/nope", headers=headers).status_code == 404
        page = client.get("/longhouse")
        assert page.status_code == 200 and "Project Longhouse" in page.text
    finally:
        _cleanup(viewer)


def test_longhouse_local_sync_endpoint(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        repo = tmp_path / "repo"; repo.mkdir()
        def git(*a):
            subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True)
        git("init", "-b", "main"); git("config", "user.email", "t@example.invalid")
        git("config", "user.name", "T")
        (repo / "a.txt").write_text("hi\n"); git("add", "."); git("commit", "-m", "one")
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()
        r = client.post("/api/longhouse/projects", headers=headers, json={"name": "Sync Proj"})
        pid = r.json()["project"]["id"]
        r = client.post(f"/api/longhouse/projects/{pid}/repositories", headers=headers,
                        json={"name": "fixture", "local_path": str(repo)})
        assert r.status_code == 200, r.text
        rid = r.json()["repository"]["id"]
        r = client.post(f"/api/longhouse/repositories/{rid}/sync-local", headers=headers, json={})
        assert r.status_code == 200, r.text
        assert r.json()["repository"]["last_commit_sha"] == head
        r = client.post(f"/api/longhouse/repositories/{rid}/sync-local", headers=headers, json={})
        assert r.json()["repository"]["sync"]["deduped"] is True
    finally:
        _cleanup(viewer)
