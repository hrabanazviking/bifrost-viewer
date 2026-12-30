"""docs/bugs/0023: adaptive graph-build governor -- ladder, state machine,
checkpoints, build_graph resume, and the watchdog CPU-progress tier."""
import time

import numpy as np
import pytest

import build_governor as bg
import viewer
from runtime_support import atomic_json


# --- resource sampling -------------------------------------------------------

def test_sample_resources_parses_proc_text():
    res = bg.sample_resources(
        loadavg_text="8.0 4.0 2.0 1/100 123",
        meminfo_text="MemTotal:       16000000 kB\nMemAvailable:    4000000 kB\n",
        cores=16)
    assert res["load_ratio"] == 0.5
    assert res["mem_frac"] == 0.25
    assert bg.machine_calm(res) is True


def test_sample_resources_unreadable_degrades_to_unknown():
    res = bg.sample_resources(loadavg_text="", meminfo_text="", cores=4)
    assert res["load_ratio"] is None and res["mem_frac"] is None
    assert bg.machine_calm(res) is None


def test_machine_calm_thresholds():
    busy = {"load_ratio": 0.95, "mem_frac": 0.5}
    lowmem = {"load_ratio": 0.1, "mem_frac": 0.05}
    assert bg.machine_calm(busy) is False
    assert bg.machine_calm(lowmem) is False


# --- pace ladder ---------------------------------------------------------------

def test_pace_ladder_slows_each_retry():
    calm = {"cores": 16, "load_ratio": 0.1}
    p0, p1, p2, p3 = (bg.pace_profile(a, calm) for a in range(4))
    assert (p0["threads"], p1["threads"], p2["threads"], p3["threads"]) == (4, 2, 1, 1)
    assert (p0["nice"], p1["nice"], p2["nice"], p3["nice"]) == (10, 13, 16, 19)


def test_pace_profile_halves_threads_on_busy_machine():
    busy = {"cores": 16, "load_ratio": 0.9}
    assert bg.pace_profile(0, busy)["threads"] == 2


def test_retry_delay_escalates():
    assert bg.retry_delay(1) == bg.RETRY_BASE_SEC
    assert bg.retry_delay(2) == bg.RETRY_BASE_SEC * bg.RETRY_MULTIPLIER
    assert bg.retry_delay(3) == bg.RETRY_BASE_SEC * bg.RETRY_MULTIPLIER ** 2


# --- governor state machine ------------------------------------------------------

def test_governor_retry_wait_then_slower_attempt(tmp_path):
    path = tmp_path / "gov.json"
    st = bg.load_state(path)
    assert bg.decision(st, "fp1", now=1000.0) == (True, "new-fingerprint", 0)
    bg.record_spawn(st, "fp1", 1000.0)
    assert bg.record_failure(st, "fp1", "boom", 1010.0, key="k1") is True
    assert bg.record_failure(st, "fp1", "boom", 1011.0, key="k1") is False  # deduped
    allowed, reason, attempt = bg.decision(st, "fp1", now=1020.0)
    assert (allowed, reason) == (False, "retry-wait")
    allowed, reason, attempt = bg.decision(st, "fp1", now=1010.0 + bg.retry_delay(1) + 1)
    assert allowed and attempt == 1


def test_governor_parks_at_bound_and_rearms_on_new_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setattr(bg, "MAX_ATTEMPTS", 2)
    st = bg.load_state(tmp_path / "gov.json")
    bg.record_spawn(st, "fp1", 0.0)
    bg.record_failure(st, "fp1", "x", 1.0, key="a")
    bg.record_failure(st, "fp1", "x", 2.0, key="b")
    assert st["parked"] is True
    assert bg.decision(st, "fp1", now=10 ** 9)[0] is False
    assert bg.decision(st, "fp1", now=10 ** 9, force=True)[0] is True
    bg.observe_fingerprint(st, "fp2", 10 ** 9)
    assert st["parked"] is False and st["attempts"] == 0
    # re-armed, but the burst debounce still applies before the build starts
    assert bg.decision(st, "fp2", now=10 ** 9)[1] == "debounce"
    assert bg.decision(st, "fp2", now=10 ** 9 + bg.DEBOUNCE_SEC + 1)[0] is True


def test_governor_debounce_coalesces_bursts(tmp_path):
    st = bg.load_state(tmp_path / "gov.json")
    bg.record_spawn(st, "fp1", 1000.0)
    bg.record_success(st, "fp1", 1100.0)
    bg.observe_fingerprint(st, "fp2", 1200.0)  # ingest burst moves the fp
    allowed, reason, _ = bg.decision(st, "fp2", now=1200.0 + bg.DEBOUNCE_SEC - 1)
    assert (allowed, reason) == (False, "debounce")
    allowed, _, _ = bg.decision(st, "fp2", now=1200.0 + bg.DEBOUNCE_SEC + 1)
    assert allowed


def test_governor_first_build_never_debounced(tmp_path):
    st = bg.load_state(tmp_path / "gov.json")
    bg.observe_fingerprint(st, "fp1", 500.0)
    assert bg.decision(st, "fp1", now=500.0)[0] is True


def test_governor_state_roundtrip(tmp_path):
    path = tmp_path / "gov.json"
    st = bg.load_state(path)
    bg.record_spawn(st, "fp1", 42.0)
    bg.save_state(path, st)
    again = bg.load_state(path)
    assert again["fp"] == "fp1" and again["ever_spawned"] is True


# --- checkpoints -------------------------------------------------------------------

def test_checkpoints_roundtrip_and_resume_guard(tmp_path):
    ck = bg.Checkpoints(tmp_path, "fpX")
    arr = np.arange(12, dtype=np.float32).reshape(4, 3)
    ck.save_array("umap_coords", arr)
    got = ck.load_array("umap_coords", 4)
    assert got is not None and np.array_equal(got, arr)
    assert ck.load_array("umap_coords", 5) is None  # wrong corpus size: ignore
    ck.save_pickle("term_sets", [{"a"}, {"b"}, {"c"}, {"d"}])
    assert ck.load_pickle("term_sets", 4) == [{"a"}, {"b"}, {"c"}, {"d"}]
    assert ck.load_pickle("term_sets", 3) is None
    ck.clear()
    assert ck.load_array("umap_coords", 4) is None


# --- build_graph checkpoint resume ---------------------------------------------------

def _fake_rows(n=6, dim=4):
    rng = np.random.default_rng(7)
    return [(i + 1, 1, 0, f"text {i}", rng.normal(size=dim).tolist(),
             "doc", "md", "test") for i in range(n)]


def test_build_graph_resumes_from_checkpoints(monkeypatch, tmp_path):
    calls = {"umap": 0, "cluster": 0, "terms": 0}
    monkeypatch.setattr(viewer, "_load_chunk_rows", lambda: _fake_rows())

    def fake_umap(emb, n):
        calls["umap"] += 1
        return np.zeros((n, 3), dtype=np.float32)

    def fake_cluster(unit, n, step):
        calls["cluster"] += 1
        return np.zeros(n, dtype=int)

    def fake_terms(texts):
        calls["terms"] += 1
        return [set() for _ in texts]

    monkeypatch.setattr(viewer, "_project_umap_3d", fake_umap)
    monkeypatch.setattr(viewer, "_cluster_chunks", fake_cluster)
    monkeypatch.setattr(viewer, "_compute_term_sets", fake_terms)
    monkeypatch.setattr(viewer, "_build_top_k_edges", lambda *a: [])
    monkeypatch.setattr(viewer, "_build_chunk_payload", lambda *a: {"level": "chunk"})
    monkeypatch.setattr(viewer, "_build_document_payload", lambda *a: {"level": "doc"})
    paced = []
    ck = bg.Checkpoints(tmp_path, "fpT")
    out = viewer.build_graph("fpT", pace=lambda s, f: paced.append(s), ckpt=ck)
    assert out == {"chunk": {"level": "chunk"}, "document": {"level": "doc"}}
    assert calls == {"umap": 1, "cluster": 1, "terms": 1}
    assert paced  # the yield gate was consulted before heavy stages
    out2 = viewer.build_graph("fpT", ckpt=ck)  # second run: all resumed
    assert out2 == out
    assert calls == {"umap": 1, "cluster": 1, "terms": 1}


# --- watchdog CPU-progress tier ---------------------------------------------------------

@pytest.fixture
def watchdog_env(monkeypatch, tmp_path):
    monkeypatch.setattr(viewer, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(viewer, "LOG_DIR", tmp_path)
    monkeypatch.setattr(viewer, "_build_proc",
                        {"proc": None, "fp": None, "started_at": None, "log_path": None})
    monkeypatch.setattr(viewer, "_graph_owner_lease", lambda: True)
    return tmp_path


def _status(tmp_path, fp, **fields):
    st = {"running": True, "stage": "UMAP projection", "fingerprint": fp,
          "started_at": "t0", "stall_kills": 0, **fields}
    atomic_json(viewer._build_status_path(fp), st)
    return st


def test_watchdog_does_not_claim_unowned_cpu_frozen_stage(watchdog_env):
    now = time.time()
    st = _status(watchdog_env, "fpW", stage_since=now - 2000,
                 cpu_seconds=100.0, stage_cpu_start=95.0)
    out = viewer._watchdog_check(dict(st), "fpW")
    assert out["running"] is True and out["stall_kills"] == 0
    assert out["watchdog"] == "no owned process to kill"
    assert viewer._read_build_status("fpW")["stall_kills"] == 0


def test_watchdog_kills_and_reaps_owned_cpu_frozen_stage(watchdog_env):
    from unittest.mock import Mock
    import signal

    proc = Mock()
    proc.pid = 123
    proc.poll.return_value = None
    proc.wait.return_value = -signal.SIGKILL
    from unittest.mock import patch
    state = viewer._attempt_state()
    ident = viewer.ga.reserve(state, "fpW")
    viewer.ga.bind(state, ident, 123, "test-birth")
    viewer._build_proc.update(proc=proc, fp="fpW", attempt_id=ident)
    bg.record_spawn(state, "fpW", time.time())
    viewer._save_attempt_state(state)
    proc.returncode = -signal.SIGKILL
    st = _status(watchdog_env, "fpW", schema_version=viewer.ga.SCHEMA,
                 attempt_id=ident, pid_birth="test-birth", pid=123, stage_since=time.time() - 2000,
                 cpu_seconds=100.0, stage_cpu_start=95.0)
    with patch.object(viewer.ga, "kill_owned", return_value="reaped") as kill:
        out = viewer._watchdog_check(dict(st), "fpW")
    kill.assert_called_once()
    assert out["running"] is False and out["stage"] == "stalled"
    assert out["stall_kills"] == 1
    assert bg.load_state(viewer._governor_state_path())["attempts"] == 1


def test_watchdog_spares_cpu_busy_stage(watchdog_env):
    now = time.time()
    st = _status(watchdog_env, "fpW", stage_since=now - 2000,
                 cpu_seconds=900.0, stage_cpu_start=95.0)
    out = viewer._watchdog_check(dict(st), "fpW")
    assert out["running"] is True


def test_watchdog_spares_yielding_builder(watchdog_env):
    now = time.time()
    st = _status(watchdog_env, "fpW", stage_since=now - 2000, yielding=True,
                 cpu_seconds=100.0, stage_cpu_start=95.0)
    out = viewer._watchdog_check(dict(st), "fpW")
    assert out["running"] is True


# --- kick_off_build governor gate ----------------------------------------------------------

def test_kick_off_refused_when_parked(monkeypatch, tmp_path):
    import subprocess
    monkeypatch.setattr(viewer, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(viewer, "LOG_DIR", tmp_path)
    monkeypatch.setattr(viewer, "fingerprint", lambda: "fpP")
    monkeypatch.setattr(viewer, "_build_proc", {"proc": None, "fp": None})
    monkeypatch.setattr(viewer, "_graph_owner_lease", lambda: True)
    monkeypatch.setattr(viewer.ga, "birth", lambda pid: "test-birth")
    monkeypatch.setattr(viewer, "_cache_validity", {})
    st = bg.load_state(viewer._governor_state_path())
    bg.observe_fingerprint(st, "fpP", time.time())
    st.update(parked=True, attempts=bg.MAX_ATTEMPTS, ever_spawned=True)
    bg.save_state(viewer._governor_state_path(), st)
    assert viewer.kick_off_build() is False
    proc = type("P", (), {"pid": 1, "poll": lambda self: None})()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    assert viewer.kick_off_build(force=True) is True  # a human hand re-arms
