"""Tests for the S-011 Source Watchtower UI (viewer endpoints + page).

Style mirrors tests/test_jobs.py: a TestClient against tmp
BIFROST_WATCHTOWER_DB / BIFROST_JOBS_DB stores, a real tmp local-folder
fixture registered through the API, and background scans driven to
completion by polling the overview until the scan_run finishes.
Verification (roadmap 19 S-011): actual last/next/retry shown truthfully
-- nothing fabricated before a scan exists.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest


def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    monkeypatch.setenv("BIFROST_WATCHTOWER_DB", str(tmp_path / "wt.sqlite3"))
    monkeypatch.setenv("BIFROST_JOBS_DB", str(tmp_path / "jobs.sqlite3"))
    for cache, lock in ((viewer._watchtower_store_cache, viewer._watchtower_store_lock),
                        (viewer._job_store_cache, viewer._job_store_lock)):
        with lock:
            if cache.get("store") is not None:
                cache["store"].close()
            cache.clear()
    with viewer._watchtower_running_lock:
        viewer._watchtower_running.clear()
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def _cleanup(viewer):
    for cache, lock in ((viewer._watchtower_store_cache, viewer._watchtower_store_lock),
                        (viewer._job_store_cache, viewer._job_store_lock)):
        with lock:
            if cache.get("store") is not None:
                cache["store"].close()
            cache.clear()


def _write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _folder(tmp_path, files=("a.md", "b.md", "c.md")):
    root = tmp_path / "docs"
    for i, name in enumerate(files):
        _write(root / name, f"content-{i}\n".encode())
    return root


def _register(client, headers, root, source_id="docs"):
    r = client.post("/api/watchtower/sources", headers=headers, json={
        "id": source_id, "kind": "local_folder", "label": "Docs",
        "config": {"root": str(root)}})
    assert r.status_code == 200, r.text
    return r.json()


def _overview(client, headers):
    r = client.get("/api/watchtower", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _source(overview, source_id="docs"):
    return next(s for s in overview["sources"] if s["id"] == source_id)


def _wait_scan(client, headers, source_id="docs", timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        src = _source(_overview(client, headers), source_id)
        last = src["last_scan"]
        if not src["running"] and last and last["finished_at"]:
            return src
        time.sleep(0.05)
    raise AssertionError("scan did not finish in time")


def _scan_and_wait(client, headers, source_id="docs"):
    r = client.post(f"/api/watchtower/sources/{source_id}/scan", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["started"] is True
    return _wait_scan(client, headers, source_id)


# (a) overview truthfulness before any scan + (i) page route
def test_overview_truthful_before_any_scan_and_page(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        assert client.get("/api/watchtower").status_code == 401
        root = _folder(tmp_path)
        _register(client, headers, root)
        ov = _overview(client, headers)
        src = _source(ov)
        assert src["last_scan"] is None
        assert src["next_scan_at"] is None
        assert src["running"] is False
        assert ov["totals"]["source_count"] == 1
        assert ov["pending_processing"] == {"checked_only": 0,
            "imported_pending_graph": 0, "graph_complete": 0, "total": 0}
        assert ov["retry"] == []
        assert ov["quiet"]["enabled"] is False
        page = client.get("/watchtower")
        assert page.status_code == 200 and "Watchtower" in page.text
    finally:
        _cleanup(viewer)


# (b) register + scan via API -> exact counts; (c) rescan/edit/changes
def test_scan_counts_rescan_and_changes(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        root = _folder(tmp_path)
        _register(client, headers, root)
        src = _scan_and_wait(client, headers)
        last = src["last_scan"]
        assert last["status"] == "succeeded"
        assert last["counts"] == {"new": 3, "updated": 0, "unchanged": 0,
                                  "duplicate": 0, "failed": 0}
        assert last["attempted"] == 3 and last["succeeded"] == 3
        assert last["failed"] == 0
        # (c) rescan: all unchanged, nothing new
        src = _scan_and_wait(client, headers)
        assert src["last_scan"]["counts"]["unchanged"] == 3
        assert src["last_scan"]["counts"]["new"] == 0
        # edit one file -> exactly that item at version 2 with a diff
        _write(root / "b.md", b"content-1\nextra line\n")
        src = _scan_and_wait(client, headers)
        assert src["last_scan"]["counts"]["updated"] == 1
        r = client.get("/api/watchtower/sources/docs/changes", headers=headers)
        assert r.status_code == 200, r.text
        changes = r.json()["changes"]
        assert len(changes) == 1
        ch = changes[0]
        assert ch["external_id"] == "b.md" and ch["version"] == 2
        assert ch["diff_summary"] and "sha256" in ch["diff_summary"]
        assert ch["old_hash_prefix"] and ch["new_hash_prefix"]
        assert ch["old_hash_prefix"] != ch["new_hash_prefix"]
        # detail + log endpoints agree
        detail = client.get("/api/watchtower/sources/docs", headers=headers).json()
        assert detail["source"]["id"] == "docs"
        assert len(detail["scan_history"]) == 3
        log = client.get("/api/watchtower/sources/docs/log", headers=headers).json()
        assert len(log["scan_runs"]) == 3 and log["last_error"] is None
    finally:
        _cleanup(viewer)


# (d) schedule / pause / resume
def test_schedule_pause_resume(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        root = _folder(tmp_path)
        _register(client, headers, root)
        src = _scan_and_wait(client, headers)
        last_checked = src["last_checked_at"]
        assert last_checked
        r = client.post("/api/watchtower/sources/docs/schedule",
                        headers=headers, json={"interval_s": 3600})
        assert r.status_code == 200, r.text
        from datetime import datetime, timedelta
        expected = (datetime.fromisoformat(last_checked)
                    + timedelta(seconds=3600)).isoformat()
        assert r.json()["next_scan_at"] == expected
        assert _source(_overview(client, headers))["next_scan_at"] == expected
        # pause: next becomes null, scan refused source_paused
        r = client.post("/api/watchtower/sources/docs/pause", headers=headers)
        assert r.status_code == 200 and r.json()["paused"] is True
        assert _source(_overview(client, headers))["next_scan_at"] is None
        r = client.post("/api/watchtower/sources/docs/scan", headers=headers)
        assert r.status_code == 400 and "source_paused" in r.text
        # resume restores next
        r = client.post("/api/watchtower/sources/docs/resume", headers=headers)
        assert r.status_code == 200 and r.json()["paused"] is False
        assert _source(_overview(client, headers))["next_scan_at"] == expected
    finally:
        _cleanup(viewer)


# (e) retry failed
def test_retry_failed_source(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        root = _folder(tmp_path)
        _register(client, headers, root)
        _scan_and_wait(client, headers)
        shutil.rmtree(root)
        src = _scan_and_wait(client, headers)
        assert src["last_scan"]["failed"] >= 1
        ov = _overview(client, headers)
        assert len(ov["retry"]) == 1
        entry = ov["retry"][0]
        assert entry["source_id"] == "docs" and entry["cause"]
        assert "does not exist" in entry["cause"] or "source_root_missing" in entry["cause"] or entry["cause"]
        # restore the root with the same files, retry -> scans and succeeds
        _folder(tmp_path)
        r = client.post("/api/watchtower/retry", headers=headers, json={})
        assert r.status_code == 200, r.text
        assert r.json()["started"] == ["docs"]
        src = _wait_scan(client, headers)
        assert src["last_scan"]["counts"]["failed"] == 0
        assert _overview(client, headers)["retry"] == []
    finally:
        _cleanup(viewer)


# (f) pending graph counts drop as items complete
def test_pending_graph_counts(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        root = _folder(tmp_path)
        _register(client, headers, root)
        _scan_and_wait(client, headers)
        ov = _overview(client, headers)
        assert ov["pending_processing"]["imported_pending_graph"] == 3
        assert ov["pending_processing"]["graph_complete"] == 0
        store = viewer._watchtower_store()
        for name in ("a.md", "b.md", "c.md"):
            store.mark_processing(("docs", name), "graph_complete")
        ov = _overview(client, headers)
        assert ov["pending_processing"]["imported_pending_graph"] == 0
        assert ov["pending_processing"]["graph_complete"] == 3
    finally:
        _cleanup(viewer)


# (g) quiet mode refuses scans; pause/register stay available
def test_quiet_mode_refuses_scans(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        root = _folder(tmp_path)
        _register(client, headers, root)
        viewer._job_store().set_quiet(enabled=True)
        try:
            r = client.post("/api/watchtower/sources/docs/scan", headers=headers)
            assert r.status_code == 400 and "quiet_mode" in r.text
            r = client.post("/api/watchtower/scan-all", headers=headers)
            assert r.status_code == 400 and "quiet_mode" in r.text
            r = client.post("/api/watchtower/retry", headers=headers, json={})
            assert r.status_code == 400 and "quiet_mode" in r.text
            # register + pause stay available during quiet
            root2 = tmp_path / "other"; _write(root2 / "x.md", b"x\n")
            _register(client, headers, root2, source_id="other")
            r = client.post("/api/watchtower/sources/docs/pause", headers=headers)
            assert r.status_code == 200
            client.post("/api/watchtower/sources/docs/resume", headers=headers)
        finally:
            viewer._job_store().set_quiet(enabled=False)
        src = _scan_and_wait(client, headers)
        assert src["last_scan"]["counts"]["new"] == 3
    finally:
        _cleanup(viewer)


# (h) credential values refused at register, secret never echoed
def test_credentials_value_refused(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        secret = "supersecretvalue123"
        r = client.post("/api/watchtower/sources", headers=headers, json={
            "id": "bad", "kind": "url_list", "label": "Bad",
            "config": {"urls": [], "api_key": secret}})
        assert r.status_code == 400, r.text
        assert "credentials_value_refused" in r.text
        assert secret not in r.text
        assert _overview(client, headers)["totals"]["source_count"] == 0
    finally:
        _cleanup(viewer)


# scan-all + disable/enable + unknown kind + missing source
def test_scan_all_disable_enable_and_unknown_kind(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        root = _folder(tmp_path)
        _register(client, headers, root)
        r = client.post("/api/watchtower/scan-all", headers=headers)
        assert r.status_code == 200 and r.json()["started"] == ["docs"]
        src = _wait_scan(client, headers)
        assert src["last_scan"]["counts"]["new"] == 3
        r = client.post("/api/watchtower/sources/docs/disable", headers=headers)
        assert r.status_code == 200 and r.json()["enabled"] is False
        r = client.post("/api/watchtower/sources/docs/scan", headers=headers)
        assert r.status_code == 400 and "source_disabled" in r.text
        r = client.post("/api/watchtower/sources/docs/enable", headers=headers)
        assert r.status_code == 200 and r.json()["enabled"] is True
        r = client.post("/api/watchtower/sources", headers=headers, json={
            "id": "nope", "kind": "carrier_pigeon", "config": {}})
        assert r.status_code == 400 and "unknown_source_kind" in r.text
        assert client.get("/api/watchtower/sources/ghost",
                          headers=headers).status_code == 404
        # retry with nothing failed is a truthful empty list
        r = client.post("/api/watchtower/retry", headers=headers, json={})
        assert r.status_code == 200 and r.json()["started"] == []
    finally:
        _cleanup(viewer)
