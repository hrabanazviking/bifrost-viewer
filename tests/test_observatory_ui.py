"""Tests for the S-019 Observatory UI endpoints in viewer.py."""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))


def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    import job_store as js
    monkeypatch.setenv("BIFROST_JOBS_DB", str(tmp_path / "jobs.sqlite3"))
    monkeypatch.setenv("BIFROST_WATCHTOWER_DB", str(tmp_path / "wt.sqlite3"))
    monkeypatch.setenv("BIFROST_LONGHOUSE_DB", str(tmp_path / "lh.sqlite3"))
    monkeypatch.setenv("BIFROST_FEDERATION_DB", str(tmp_path / "fed.sqlite3"))
    monkeypatch.setenv("BIFROST_PROVIDER_STATE", str(tmp_path / "prov"))
    monkeypatch.setenv("BIFROST_SECRET_REFS", str(tmp_path / "secret-refs.json"))
    monkeypatch.setenv("BIFROST_BACKUP_ROOT", str(tmp_path / "backups"))
    monkeypatch.setenv("BIFROST_GENERATIONS_ROOT", str(tmp_path / "gens"))
    store = js.JobStore(tmp_path / "jobs.sqlite3")
    store.create_job({"lane": "light_ingest", "stages": [{
        "stage_id": "echo-hash", "stage_version": "1",
        "units": [{"unit_id": "u0", "content": "hello"}]}]})
    store.close()
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers


def test_observatory_endpoints(tmp_path, monkeypatch):
    client, headers = _client(tmp_path, monkeypatch)
    assert client.get("/api/observatory").status_code == 401
    assert client.get("/api/observatory/timeline").status_code == 401
    r = client.get("/api/observatory", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sources"] and body["taxonomy_counts"] and body["generated_at"]
    r = client.get("/api/observatory/timeline", headers=headers)
    assert r.status_code == 200, r.text
    events = r.json()["events"]
    job_events = [e for e in events if e["source_store"] == "jobs"]
    assert job_events and all(e["taxonomy"] in
                              ("live", "historical", "scheduled", "estimated", "simulated")
                              for e in job_events)
    assert any(e["type"] == "job.queued" and e["taxonomy"] == "historical"
               for e in job_events)
    assert not any(e["taxonomy"] == "simulated" for e in events)
    r = client.get("/api/observatory/quality-profiles", headers=headers)
    assert r.status_code == 200
    names = {p["name"] for p in r.json()["profiles"].values()}
    assert names == {"fast", "balanced", "deep", "research"}
    r = client.get("/api/observatory/graph-history", headers=headers)
    assert r.status_code == 403 and "opt_in_required" in r.text
    r = client.get("/api/observatory/graph-history?opt_in=1", headers=headers)
    assert r.status_code == 200 and r.json()["generations"] == []


def test_observatory_dag_dry_run_endpoint(tmp_path, monkeypatch):
    client, headers = _client(tmp_path, monkeypatch)
    dag = {"name": "d", "version": "1", "stages": [
        {"id": "a", "stage_id": "echo-hash", "stage_version": "1"}]}
    r = client.post("/api/observatory/dag/dry-run", headers=headers, json=dag)
    assert r.status_code == 200, r.text
    assert r.json()["executes"] is False and r.json()["order"] == ["a"]
    bad = {"name": "d", "version": "1", "stages": [
        {"id": "a", "stage_id": "echo-hash", "stage_version": "1", "depends_on": ["a"]}]}
    r = client.post("/api/observatory/dag/dry-run", headers=headers, json=bad)
    assert r.status_code == 400 and "dependency_cycle" in r.text
    assert client.post("/api/observatory/dag/dry-run", json=dag).status_code == 401


def test_observatory_page(tmp_path, monkeypatch):
    client, headers = _client(tmp_path, monkeypatch)
    page = client.get("/observatory")
    assert page.status_code == 200 and "Observatory" in page.text
    for label in ("live", "historical", "scheduled", "estimated", "simulated"):
        assert label in page.text
    assert "prefers-reduced-motion" in page.text
    assert "stale" in page.text
