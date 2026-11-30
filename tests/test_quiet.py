"""Tests for S-006: pause/resume protocol, quiet mode, VRAM validation.

Proof style follows test_jobs.py: real threads, a real slow stage
runner, execution counting, and store reopen across "processes"
(a fresh JobStore on the same DB file). The VRAM probe is faked for
deterministic numbers and also exercised for real on this machine.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "job_store", REPO / "scripts" / "job_store.py")
js = importlib.util.module_from_spec(SPEC)
sys.modules["job_store"] = js
SPEC.loader.exec_module(js)

COUNTS: dict[str, int] = {}


def _slow_runner(unit):
    time.sleep(0.25)
    COUNTS[unit["unit_id"]] = COUNTS.get(unit["unit_id"], 0) + 1
    return {"echo": unit["unit_id"]}


js.STAGE_REGISTRY["slow-echo"] = {"1": _slow_runner}


class FakeProbe:
    source = "fake-probe"

    def __init__(self):
        self.used = 1000

    def snapshot(self):
        return {"source": self.source, "available": True,
                "vram_used_mb": self.used, "vram_total_mb": 6144,
                "ollama_models": ["m1"], "timestamp": time.time()}

    def unload(self, models):
        if models:
            self.used = 200
        return list(models)


def plan(units=6, stages=1, **over):
    stage_list = []
    for s in range(stages):
        stage_list.append({
            "stage_id": "slow-echo", "stage_version": "1",
            "resources": {"cpu": 1, "ram_mb": 128, "vram_mb": 100},
            "units": [{"unit_id": f"s{s}u{i}", "content": f"r-{s}-{i}"}
                      for i in range(units)]})
    base = {"lane": "light_ingest", "stages": stage_list}
    base.update(over)
    return base


@pytest.fixture()
def store(tmp_path):
    s = js.JobStore(tmp_path / "jobs.sqlite3")
    yield s
    s.close()


def _run_async(store, job_id, probe=None):
    ex = js.JobExecutor(store, probe=probe or FakeProbe())
    box = {}
    th = threading.Thread(target=lambda: box.update(
        result=ex.run_job(job_id)), daemon=True)
    th.start()
    return ex, th, box


def _wait_completed(store, job_id, n, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if store.get_job(job_id)["progress"]["completed"] >= n:
            return True
        time.sleep(0.02)
    return False


# --- cooperative pause -------------------------------------------------------
def test_pause_now_stops_worker_releases_reservation(store):
    COUNTS.clear()
    job = store.create_job(plan(6))
    ex, th, box = _run_async(store, job["job_id"])
    assert _wait_completed(store, job["job_id"], 1)
    store.request_pause(job["job_id"], "now")
    th.join(timeout=10)
    assert not th.is_alive(), "worker thread must actually stop"
    paused = store.get_job(job["job_id"])
    assert paused["state"] == "paused"
    assert paused["vram_reserved_mb"] == 0  # reservation released
    assert store.running_jobs() == []
    assert 1 <= paused["progress"]["completed"] < 6
    assert paused["checkpoint"]["last_good_checkpoint"] == paused["progress"]["completed"]
    assert box["result"]["paused"] is True
    val = paused["pause_validation"]
    assert val["vram_before_mb"] == 1000 and val["probe_source"] == "fake-probe"
    types = [e["type"] for e in store.list_events(job["job_id"])]
    assert "job.pause_requested" in types and "job.paused" in types


def test_pause_after_stage_finishes_stage_then_pauses(store):
    COUNTS.clear()
    job = store.create_job(plan(units=2, stages=2))
    ex, th, box = _run_async(store, job["job_id"])
    assert _wait_completed(store, job["job_id"], 1)
    store.request_pause(job["job_id"], "after_stage")
    th.join(timeout=10)
    paused = store.get_job(job["job_id"])
    assert paused["state"] == "paused"
    assert paused["progress"]["completed"] == 2  # whole first stage, no more
    stages = store.list_stages(job["job_id"])
    assert stages[0]["progress"] == {"completed": 2, "total": 2}
    assert stages[1]["progress"] == {"completed": 0, "total": 2}


def test_emergency_stop_discards_inflight_unit_keeps_checkpoint(store):
    COUNTS.clear()
    job = store.create_job(plan(6))
    ex, th, box = _run_async(store, job["job_id"])
    assert _wait_completed(store, job["job_id"], 2)
    time.sleep(0.1)  # a unit is now in flight
    ex.emergency_stop(job["job_id"])
    th.join(timeout=10)
    paused = store.get_job(job["job_id"])
    assert paused["state"] == "paused"
    done = paused["progress"]["completed"]
    assert done >= 2
    # The in-flight unit executed but was NOT checkpointed: total runner
    # executions exceed checkpointed units by exactly that one unit.
    assert sum(COUNTS.values()) == done + 1
    # Resume recovers from the last checkpoint and completes.
    result = js.JobExecutor(store, probe=FakeProbe()).resume_job(job["job_id"])
    assert result["state"] == "staged"
    assert store.get_job(job["job_id"])["progress"] == {"completed": 6, "total": 6}


def test_resume_after_pause_does_not_rerun_units(store):
    COUNTS.clear()
    job = store.create_job(plan(4))
    ex, th, box = _run_async(store, job["job_id"])
    assert _wait_completed(store, job["job_id"], 2)
    store.request_pause(job["job_id"], "now")
    th.join(timeout=10)
    done = store.get_job(job["job_id"])["progress"]["completed"]
    result = js.JobExecutor(store, probe=FakeProbe()).resume_job(job["job_id"])
    assert result["state"] == "staged" and result["executed"] == 4 - done
    assert all(v == 1 for v in COUNTS.values()) and len(COUNTS) == 4


# --- stale resume --------------------------------------------------------------
def _paused_job(store):
    job = store.create_job(plan(3))
    store.transition(job["job_id"], "running")
    store.transition(job["job_id"], "pausing")
    store.finalize_pause(job["job_id"], {"released_mb": 0})
    return job


def test_stale_fingerprint_resume_refused(store):
    job = _paused_job(store)
    ex = js.JobExecutor(store, probe=FakeProbe())
    with pytest.raises(js.JobError) as exc:
        ex.resume_job(job["job_id"], expected_fingerprint="sha256:deadbeef")
    assert exc.value.code == "stale_plan"
    assert store.get_job(job["job_id"])["state"] == "paused"
    ok = ex.resume_job(job["job_id"],
                       expected_fingerprint=store.get_job(job["job_id"])["fingerprint"])
    assert ok["state"] == "staged"


def test_checkpoint_drift_resume_refused(store, tmp_path):
    job = _paused_job(store)
    import sqlite3
    conn = sqlite3.connect(str(tmp_path / "jobs.sqlite3"))
    conn.execute("UPDATE units SET content_id='sha256:tampered'"
                 " WHERE job_id=? AND unit_id='s0u0'", (job["job_id"],))
    conn.commit(); conn.close()
    with pytest.raises(js.JobError) as exc:
        js.JobExecutor(store, probe=FakeProbe()).resume_job(job["job_id"])
    assert exc.value.code == "stale_plan"


# --- quiet mode ------------------------------------------------------------------
def test_quiet_blocks_heavy_not_light_and_persists(tmp_path):
    db = tmp_path / "q.sqlite3"
    s1 = js.JobStore(db)
    s1.set_quiet(enabled=True, resume_mode="manual")
    adm = js.AdmissionController(global_workers=5)
    heavy = plan(2, lane="heavy_rebuild")
    ok, reason = adm.check(s1, js.validate_plan(heavy))
    assert not ok and reason == "quiet_mode"
    notquiet = plan(2); notquiet["stages"][0]["quiet_eligible"] = False
    ok2, reason2 = adm.check(s1, js.validate_plan(notquiet))
    assert not ok2 and reason2 == "quiet_mode"
    light = plan(2)
    ok3, _ = adm.check(s1, js.validate_plan(light))
    assert ok3
    job = s1.create_job(plan(2))
    res = js.JobExecutor(s1, probe=FakeProbe()).run_job(job["job_id"])
    assert res["state"] == "staged"  # light work still runs while quiet
    heavy_job = s1.create_job(heavy)
    refused = js.JobExecutor(s1, probe=FakeProbe()).run_job(heavy_job["job_id"])
    assert refused["admitted"] is False and refused["reason"] == "quiet_mode"
    assert s1.get_job(heavy_job["job_id"])["state"] == "queued"
    s1.close()
    s2 = js.JobStore(db)  # fresh process state: quiet survives reopen
    try:
        assert s2.get_quiet()["enabled"] is True
        assert s2.quiet_active() is True
        s2.set_quiet(enabled=False)
        assert s2.quiet_active() is False
    finally:
        s2.close()


def test_quiet_window_and_resume_modes(store):
    st = store.set_quiet(enabled=True, resume_mode="window_end",
                         window_start="00:00", window_end="23:59")
    assert st["active"] is True and st["resume_mode"] == "window_end"
    st2 = store.set_quiet(enabled=True, resume_mode="manual",
                          window_start="03:00", window_end="03:01")
    # active depends on the wall clock; the stored choice must round-trip
    assert st2["window_start"] == "03:00" and st2["resume_mode"] == "manual"
    with pytest.raises(js.JobError):
        store.set_quiet(enabled=True, resume_mode="whenever")


# --- VRAM validation ----------------------------------------------------------------
def test_vram_validation_fake_probe_records_measured_release():
    probe = FakeProbe()
    val = js.validate_vram_release(probe, unload_models=["m1"])
    assert val == {"vram_before_mb": 1000, "vram_after_mb": 200,
                   "released_mb": 800, "probe_source": "fake-probe",
                   "gpu_available": True, "ollama_models_before": ["m1"],
                   "ollama_models_after": ["m1"], "unloaded_models": ["m1"],
                   "timestamp": val["timestamp"]}
    assert isinstance(val["timestamp"], float)


def test_vram_validation_real_probe_truthful_on_this_machine():
    probe = js.RealVramProbe()
    snap = probe.snapshot()
    assert snap["source"] == "nvidia-smi+ollama:/api/ps"
    assert isinstance(snap["ollama_models"], list)
    if snap["available"]:
        assert isinstance(snap["vram_used_mb"], int)
        assert snap["vram_total_mb"] >= snap["vram_used_mb"]
    val = js.validate_vram_release(probe)
    assert val["probe_source"] == snap["source"]
    if val["vram_before_mb"] is not None:
        assert val["released_mb"] == val["vram_before_mb"] - val["vram_after_mb"]
    else:
        assert val["released_mb"] is None  # never fabricated


# --- shutdown / restart proof ---------------------------------------------------------
def test_paused_job_survives_store_reopen_and_resumes(tmp_path):
    COUNTS.clear()
    db = tmp_path / "restart.sqlite3"
    s1 = js.JobStore(db)
    s1.set_quiet(enabled=True, resume_mode="manual")
    job = s1.create_job(plan(4))
    ex, th, box = _run_async(s1, job["job_id"])
    assert _wait_completed(s1, job["job_id"], 1)
    s1.request_pause(job["job_id"], "now")
    th.join(timeout=10)
    done = s1.get_job(job["job_id"])["progress"]["completed"]
    s1.close()  # "process" gone
    s2 = js.JobStore(db)
    try:
        truth = s2.get_job(job["job_id"])
        assert truth["state"] == "paused"
        assert truth["progress"]["completed"] == done
        assert truth["pause_validation"]["probe_source"] == "fake-probe"
        assert s2.quiet_active() is True  # quiet persists too
        s2.set_quiet(enabled=False)
        result = js.JobExecutor(s2, probe=FakeProbe()).resume_job(job["job_id"])
        assert result["state"] == "staged" and result["executed"] == 4 - done
        assert all(v == 1 for v in COUNTS.values())
    finally:
        s2.close()


# --- viewer endpoints --------------------------------------------------------------------
def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    monkeypatch.setenv("BIFROST_JOBS_DB", str(tmp_path / "api.sqlite3"))
    with viewer._job_store_lock:
        if viewer._job_store_cache.get("store") is not None:
            viewer._job_store_cache["store"].close()
        viewer._job_store_cache.clear()
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def _close(viewer):
    with viewer._job_store_lock:
        if viewer._job_store_cache.get("store") is not None:
            viewer._job_store_cache["store"].close()
        viewer._job_store_cache.clear()


def test_api_quiet_pause_resume(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        assert client.get("/api/quiet").status_code == 401
        q = client.post("/api/quiet", headers=headers,
                        json={"enabled": True, "resume_mode": "manual"})
        assert q.status_code == 200, q.text
        assert q.json()["active"] is True
        # engaging quiet ran the REAL probe on this machine
        assert q.json()["validation"]["probe_source"] == "nvidia-smi+ollama:/api/ps"
        assert client.get("/api/quiet", headers=headers).json()["enabled"] is True
        # read endpoints stay available while quiet
        assert client.get("/api/jobs", headers=headers).status_code == 200
        echo = {"lane": "light_ingest", "stages": [{
            "stage_id": "echo-hash", "stage_version": "1",
            "resources": {"vram_mb": 0},
            "units": [{"unit_id": "u0", "content": "x"}]}]}
        job = client.post("/api/jobs", headers=headers, json=echo).json()
        # pause of a non-running job is refused truthfully
        bad = client.post(f"/api/jobs/{job['job_id']}/pause",
                          headers=headers, json={"mode": "now"})
        assert bad.status_code == 400 and "illegal_transition" in bad.text
        # resume of a non-paused job likewise; stale fingerprint on paused job
        bad2 = client.post(f"/api/jobs/{job['job_id']}/resume",
                           headers=headers, json={})
        assert bad2.status_code == 400
        off = client.post("/api/quiet", headers=headers, json={"enabled": False})
        assert off.json()["active"] is False
    finally:
        _close(viewer)
