"""Tests for the S-003 durable job store (scripts/job_store.py).

Headline proof: restart resilience. A job is created and partially run
in one Python subprocess against a temp jobs DB; that process exits;
a fresh subprocess (and the viewer's own test client) must report the
record and its completed units truthfully, recover the expired lease,
and resume to completion without re-executing completed units (unit
executions are counted through the runner's exec log).
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "job_store", REPO / "scripts" / "job_store.py")
js = importlib.util.module_from_spec(SPEC)
sys.modules["job_store"] = js
SPEC.loader.exec_module(js)


def plan(units=5, **over):
    base = {"lane": "light_ingest", "stages": [{
        "stage_id": "echo-hash", "stage_version": "1",
        "resources": {"cpu": 1, "ram_mb": 128, "vram_mb": 0},
        "units": [{"unit_id": f"u{i}", "content": f"record-{i}"}
                  for i in range(units)]}]}
    base.update(over)
    return base


@pytest.fixture()
def store(tmp_path):
    s = js.JobStore(tmp_path / "jobs.sqlite3")
    yield s
    s.close()


# --- state machine -----------------------------------------------------------
def test_state_machine_legal_chain(store):
    job = store.create_job(plan())
    assert job["state"] == "queued"  # planned -> queued on create
    store.transition(job["job_id"], "running")
    store.transition(job["job_id"], "pausing")
    store.transition(job["job_id"], "paused")
    store.transition(job["job_id"], "queued")
    store.transition(job["job_id"], "running")
    store.transition(job["job_id"], "validating")
    staged = store.transition(job["job_id"], "staged")
    assert staged["state"] == "staged"  # completed, not published
    assert store.transition(job["job_id"], "published")["state"] == "published"


def test_state_machine_illegal_rejected_with_stable_code(store):
    job = store.create_job(plan())
    with pytest.raises(js.JobError) as exc:
        store.transition(job["job_id"], "published")
    assert exc.value.code == "illegal_transition"
    with pytest.raises(js.JobError):
        store.transition(job["job_id"], "paused")


def test_blocked_retry_and_cancel_paths_are_distinct(store):
    j1 = store.create_job(plan())
    store.transition(j1["job_id"], "running")
    assert store.transition(j1["job_id"], "blocked")["state"] == "blocked"
    store.transition(j1["job_id"], "queued")
    store.transition(j1["job_id"], "running")
    assert store.transition(j1["job_id"], "retry_wait")["state"] == "retry_wait"
    j2 = store.create_job(plan())
    store.transition(j2["job_id"], "running")
    store.transition(j2["job_id"], "cancel_requested")
    assert store.transition(j2["job_id"], "canceled")["state"] == "canceled"


def test_approval_gate(store):
    job = store.create_job(plan(requires_approval=True))
    assert job["state"] == "awaiting_approval"
    assert store.transition(job["job_id"], "queued")["state"] == "queued"


# --- contract validation -------------------------------------------------------
def test_unknown_stage_and_version_refused(store):
    bad = plan(); bad["stages"][0]["stage_id"] = "nope"
    with pytest.raises(js.JobError) as e1:
        store.create_job(bad)
    assert e1.value.code == "unknown_stage_version"
    bad2 = plan(); bad2["stages"][0]["stage_version"] = "99"
    with pytest.raises(js.JobError) as e2:
        store.create_job(bad2)
    assert e2.value.code == "unknown_stage_version"


def test_unknown_fields_refused_at_every_level(store):
    with pytest.raises(js.JobError) as e:
        store.create_job(plan(surprise=1))
    assert e.value.code == "unknown_field"
    bad = plan(); bad["stages"][0]["surprise"] = 1
    with pytest.raises(js.JobError):
        store.create_job(bad)
    bad2 = plan(); bad2["stages"][0]["units"][0]["surprise"] = 1
    with pytest.raises(js.JobError):
        store.create_job(bad2)
    bad3 = plan(); bad3["stages"][0]["units"][0]["content_id"] = "sha256:deadbeef"
    with pytest.raises(js.JobError) as e3:
        store.create_job(bad3)
    assert e3.value.code == "content_id_mismatch"


# --- idempotency ----------------------------------------------------------------
def test_idempotent_create(store):
    a = store.create_job(plan(), idempotency_key="key-1")
    b = store.create_job(plan(), idempotency_key="key-1")
    assert a["job_id"] == b["job_id"]
    assert store.list_jobs()["total"] == 1


# --- checkpoints / resume --------------------------------------------------------
def test_checkpoint_resume_does_not_rerun(store, tmp_path, monkeypatch):
    log = tmp_path / "exec.log"
    monkeypatch.setenv("BIFROST_JOBS_EXEC_LOG", str(log))
    job = store.create_job(plan(5))
    ex = js.JobExecutor(store)
    r1 = ex.run_job(job["job_id"], max_units=2)
    assert r1["partial"] and r1["executed"] == 2
    mid = store.get_job(job["job_id"])
    assert mid["progress"] == {"completed": 2, "total": 5}
    assert mid["checkpoint"]["last_good_checkpoint"] == 2
    assert len(mid["checkpoint"]["completed_units"]) == 2
    assert all(u["output_hash"].startswith("sha256:")
               for u in mid["checkpoint"]["completed_units"])
    # Simulate the crashed worker: expire its lease, recover, resume.
    store.heartbeat(job["job_id"], ttl_s=-1)
    assert store.recover_expired_leases() == [job["job_id"]]
    assert store.get_job(job["job_id"])["state"] == "retry_wait"
    r2 = js.JobExecutor(store).run_job(job["job_id"])
    assert r2["state"] == "staged" and r2["executed"] == 3
    lines = log.read_text().splitlines()
    assert len(lines) == 5 and len(set(lines)) == 5  # nothing re-run
    types = [e["type"] for e in store.list_events(job["job_id"])]
    assert "job.queued" in types and "job.started" in types
    assert "job.retrying" in types and "job.completed" in types
    assert types.count("stage.checkpointed") == 5


def test_lease_expiry_recovery(store):
    job = store.create_job(plan())
    store.transition(job["job_id"], "running")
    store.acquire_lease(job["job_id"], "worker-a", ttl_s=-1)
    assert store.recover_expired_leases() == [job["job_id"]]
    assert store.get_job(job["job_id"])["state"] == "retry_wait"
    live = store.create_job(plan())
    store.transition(live["job_id"], "running")
    store.acquire_lease(live["job_id"], "worker-b", ttl_s=600)
    assert store.recover_expired_leases() == []  # live lease untouched


# --- admission --------------------------------------------------------------------
def test_admission_refuses_over_vram_and_worker_budget(store):
    running = store.create_job(plan())
    store.transition(running["job_id"], "running")
    store.set_vram_reservation(running["job_id"], 5000)
    adm = js.AdmissionController(global_workers=5, vram_total_mb=6144,
                                 vram_safety_margin_mb=512)
    heavy = plan(lane="heavy_rebuild"); heavy["stages"][0]["resources"]["vram_mb"] = 1000
    ok, reason = adm.check(store, js.validate_plan(heavy))
    assert not ok and reason == "vram_budget"  # 5000+1000 > 6144-512
    capped = js.AdmissionController(global_workers=1)
    ok2, reason2 = capped.check(store, js.validate_plan(plan()))
    assert not ok2 and reason2 == "global_worker_cap"
    # Executor reports refusal truthfully and leaves the job queued.
    queued = store.create_job(heavy)
    result = js.JobExecutor(store, admission=adm).run_job(queued["job_id"])
    assert result["admitted"] is False and result["reason"] == "vram_budget"
    assert store.get_job(queued["job_id"])["state"] == "queued"


def test_executor_end_to_end_and_publish(store, tmp_path, monkeypatch):
    monkeypatch.setenv("BIFROST_JOBS_EXEC_LOG", str(tmp_path / "e.log"))
    job = store.create_job(plan(3))
    ex = js.JobExecutor(store)
    assert ex.run_job(job["job_id"])["state"] == "staged"
    assert ex.publish(job["job_id"])["state"] == "published"


# --- viewer endpoints --------------------------------------------------------------
def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    monkeypatch.setenv("BIFROST_JOBS_DB", str(tmp_path / "api-jobs.sqlite3"))
    with viewer._job_store_lock:
        if viewer._job_store_cache.get("store") is not None:
            viewer._job_store_cache["store"].close()
        viewer._job_store_cache.clear()
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def test_api_create_get_stages_events(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        assert client.get("/api/jobs").status_code == 401
        created = client.post("/api/jobs", headers=headers,
                              json={**plan(3), "idempotency_key": "api-1"})
        assert created.status_code == 200, created.text
        job = created.json()
        assert job["state"] == "queued"
        assert job["progress"] == {"completed": 0, "total": 3}
        again = client.post("/api/jobs", headers=headers,
                            json={**plan(3), "idempotency_key": "api-1"})
        assert again.json()["job_id"] == job["job_id"]
        listed = client.get("/api/jobs?limit=10&offset=0", headers=headers).json()
        assert listed["total"] == 1
        got = client.get(f"/api/jobs/{job['job_id']}", headers=headers)
        assert got.status_code == 200 and got.json()["job_id"] == job["job_id"]
        stages = client.get(f"/api/jobs/{job['job_id']}/stages", headers=headers).json()
        assert stages["stages"][0]["stage_id"] == "echo-hash"
        assert stages["stages"][0]["progress"] == {"completed": 0, "total": 3}
        events = client.get(f"/api/jobs/{job['job_id']}/events", headers=headers).json()
        assert [e["type"] for e in events["events"]] == ["job.queued"]
        bad = client.post("/api/jobs", headers=headers, json=plan(surprise=1))
        assert bad.status_code == 400 and "unknown_field" in bad.text
        assert client.get("/api/jobs/job-nope", headers=headers).status_code == 404
        assert client.get("/jobs").status_code == 200
    finally:
        with viewer._job_store_lock:
            if viewer._job_store_cache.get("store") is not None:
                viewer._job_store_cache["store"].close()
            viewer._job_store_cache.clear()


# --- headline: restart resilience across processes ----------------------------------
_CHILD = r'''
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("job_store", os.environ["JS_PATH"])
js = importlib.util.module_from_spec(spec); spec.loader.exec_module(js)
store = js.JobStore(os.environ["BIFROST_JOBS_DB"])
phase = sys.argv[1]
if phase == "create":
    plan = {"lane": "light_ingest", "stages": [{"stage_id": "echo-hash",
      "stage_version": "1", "resources": {"vram_mb": 0},
      "units": [{"unit_id": f"u{i}", "content": f"record-{i}"} for i in range(5)]}]}
    job = store.create_job(plan, idempotency_key="restart-1")
    ex = js.JobExecutor(store, lease_ttl_s=0.2)
    result = ex.run_job(job["job_id"], max_units=2)
    print(json.dumps({"job_id": job["job_id"], "result": result}))
else:
    job_id = sys.argv[2]
    recovered = store.recover_expired_leases()
    job = store.get_job(job_id)
    result = js.JobExecutor(store).run_job(job_id)
    print(json.dumps({"recovered": recovered, "before_state": job["state"],
                      "before_progress": job["progress"], "result": result,
                      "after": store.get_job(job_id)}))
'''


def test_restart_resilience_across_processes(tmp_path, monkeypatch):
    db = tmp_path / "restart-jobs.sqlite3"
    log = tmp_path / "exec.log"
    env = {**__import__("os").environ, "BIFROST_JOBS_DB": str(db),
           "BIFROST_JOBS_EXEC_LOG": str(log),
           "JS_PATH": str(REPO / "scripts" / "job_store.py")}
    p1 = subprocess.run([sys.executable, "-c", _CHILD, "create"],
                        capture_output=True, text=True, env=env, timeout=120)
    assert p1.returncode == 0, p1.stderr
    first = json.loads(p1.stdout.strip().splitlines()[-1])
    job_id = first["job_id"]
    assert first["result"]["partial"] and first["result"]["executed"] == 2
    time.sleep(0.5)  # lease (0.2 s) expires while no process is alive
    p2 = subprocess.run([sys.executable, "-c", _CHILD, "resume", job_id],
                        capture_output=True, text=True, env=env, timeout=120)
    assert p2.returncode == 0, p2.stderr
    second = json.loads(p2.stdout.strip().splitlines()[-1])
    # The record survived the restart, truthfully mid-flight.
    assert second["before_progress"] == {"completed": 2, "total": 5}
    assert second["recovered"] == [job_id]
    assert second["result"]["executed"] == 3  # only the missing units ran
    assert second["after"]["state"] == "staged"
    assert second["after"]["checkpoint"]["last_good_checkpoint"] == 5
    lines = log.read_text().splitlines()
    assert len(lines) == 5 and len(set(lines)) == 5
    # And the viewer endpoint, in a third process state, agrees.
    client, headers, viewer = _client(tmp_path, monkeypatch)
    monkeypatch.setenv("BIFROST_JOBS_DB", str(db))
    try:
        with viewer._job_store_lock:
            if viewer._job_store_cache.get("store") is not None:
                viewer._job_store_cache["store"].close()
            viewer._job_store_cache.clear()
        got = client.get(f"/api/jobs/{job_id}", headers=headers)
        assert got.status_code == 200, got.text
        body = got.json()
        assert body["state"] == "staged"
        assert body["progress"] == {"completed": 5, "total": 5}
        assert len(body["checkpoint"]["completed_units"]) == 5
    finally:
        with viewer._job_store_lock:
            if viewer._job_store_cache.get("store") is not None:
                viewer._job_store_cache["store"].close()
            viewer._job_store_cache.clear()
