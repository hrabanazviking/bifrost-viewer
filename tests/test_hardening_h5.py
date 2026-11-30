"""H5 tests — Skein live build supervision (docs/hardening/PLAN.md H5).

DB-free: the supervision layer is file- and pid-based; fake procs stand
in for the `uv run skein build` subprocess. Mirrors the graph
supervision shapes in tests/test_resilience.py. Cases:
  (i)   wedged build — heartbeat frozen + stage stale -> watchdog
        declares it, stall_kills increments, subprocess killed;
  (ii)  healthy long silent stage — heartbeat fresh, stage age beyond
        the ceiling -> NOT killed (the docs/bugs/0021 regression shape);
  (iii) viewer restart mid-build — a fresh supervisor reattaches by
        status file + live pid; a dead pid -> failed, process-gone;
  (iv)  loop guard — stall_kills at the bound -> spawn refused, reason
        surfaced; a forced build resets the count and spawns;
  (v)   clean failure does NOT increment stall_kills; success resets it.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

import orjson
import pytest

import viewer
from runtime_support import atomic_json


class FakeProc:
    def __init__(self, pid=424_242, rc=None):
        self.pid = pid
        self._rc = rc
        self.killed = False
    def poll(self):
        return self._rc
    def kill(self):
        self.killed = True
        self._rc = -9
    def terminate(self):
        self.killed = True


@pytest.fixture
def skein_env(monkeypatch, tmp_path):
    monkeypatch.setattr(viewer, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(viewer, "LOG_DIR", tmp_path)
    monkeypatch.setattr(viewer, "_skein_build_proc",
                        {"proc": None, "started_at": None, "log_path": None, "build_id": None})
    monkeypatch.setattr(viewer, "_skein_monitor",
                        {"build_id": None, "stop": None, "thread": None})
    return tmp_path


def _write_status(tmp_path, **fields):
    base = {"build_id": "skein-test", "pid": None, "stage": "build",
            "state": "running", "running": True, "progress": 0.0,
            "started_at": "2026-11-30T00:00:00", "finished_at": None,
            "stage_since": time.time(), "stage_started_at": "2026-11-30T00:00:00",
            "heartbeat_at": "2026-11-30T00:00:00", "heartbeat_epoch": time.time(),
            "stall_kills": 0, "error": None, "failure_reason": None, "log_path": None}
    base.update(fields)
    atomic_json(tmp_path / "skein_build_status.json", base)
    return base


def _age_file(tmp_path, seconds):
    path = tmp_path / "skein_build_status.json"
    old = time.time() - seconds
    os.utime(path, (old, old))


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


# (i) wedged build ------------------------------------------------------

def test_wedged_build_watchdog_kills_and_counts(monkeypatch, skein_env):
    monkeypatch.setattr(viewer, "SKEIN_STALL_AFTER_SEC", 600)
    monkeypatch.setattr(viewer, "SKEIN_STAGE_CEILING_SEC", 3600)
    proc = FakeProc()
    viewer._skein_build_proc.update({"proc": proc, "build_id": "skein-test"})
    _write_status(skein_env, pid=proc.pid, stall_kills=1,
                  stage_since=time.time() - 7200)  # stage also beyond ceiling
    _age_file(skein_env, 900)  # heartbeat frozen 900 s > 600 s threshold
    st = viewer._skein_watchdog_check()
    assert proc.killed is True
    assert st["running"] is False
    assert st["state"] == "killed"
    assert st["stage"] == "stalled"
    assert st["stall_kills"] == 2
    assert "stuck" in st["error"]  # tier-2 wording: stage ceiling + dead heartbeat
    # persisted: a fresh read agrees
    assert viewer._read_skein_status()["stall_kills"] == 2


def test_dead_heartbeat_within_stage_ceiling_still_kills(monkeypatch, skein_env):
    monkeypatch.setattr(viewer, "SKEIN_STALL_AFTER_SEC", 600)
    monkeypatch.setattr(viewer, "SKEIN_STAGE_CEILING_SEC", 3600)
    proc = FakeProc()
    viewer._skein_build_proc.update({"proc": proc, "build_id": "skein-test"})
    _write_status(skein_env, pid=proc.pid, stage_since=time.time() - 60)
    _age_file(skein_env, 900)
    st = viewer._skein_watchdog_check()
    assert proc.killed is True
    assert st["stall_kills"] == 1
    assert "no heartbeat" in st["error"]  # tier-1 wording


# (ii) healthy long silent stage — the 0021 regression shape ------------

def test_healthy_long_stage_with_live_heartbeat_never_killed(monkeypatch, skein_env):
    monkeypatch.setattr(viewer, "SKEIN_STALL_AFTER_SEC", 600)
    monkeypatch.setattr(viewer, "SKEIN_STAGE_CEILING_SEC", 3600)
    proc = FakeProc()
    viewer._skein_build_proc.update({"proc": proc, "build_id": "skein-test"})
    # stage has run 2 h (beyond the 3600 s ceiling) but heartbeat is fresh
    _write_status(skein_env, pid=proc.pid, stage_since=time.time() - 7200)
    st = viewer._skein_watchdog_check()
    assert proc.killed is False
    assert st["running"] is True
    assert st["state"] == "running"
    assert st["stall_kills"] == 0
    assert st["stage_age_seconds"] >= 7000  # age is reported, not punished


# (iii) viewer restart mid-build ----------------------------------------

def test_restart_reattaches_to_live_pid(monkeypatch, skein_env):
    monkeypatch.setattr(viewer, "SKEIN_HEARTBEAT_SEC", 3600.0)  # thread parks
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        _write_status(skein_env, pid=sleeper.pid)
        # fresh supervisor: no in-memory handle (fixture default)
        assert viewer._skein_build_proc["proc"] is None
        st = viewer._skein_recover()
        assert st["running"] is True
        handle = viewer._skein_build_proc["proc"]
        assert handle is not None and handle.pid == sleeper.pid
        assert handle.poll() is None  # supervised again, still running
    finally:
        sleeper.kill()
        sleeper.wait()


def test_restart_with_dead_pid_marks_failed_process_gone(monkeypatch, skein_env):
    _write_status(skein_env, pid=_dead_pid(), stall_kills=1)
    st = viewer._skein_recover()
    assert st["running"] is False
    assert st["state"] == "failed"
    assert st["failure_reason"] == "process-gone"
    assert "viewer-restart" in st["error"]
    assert st["stall_kills"] == 1  # a restart casualty is not a stall kill


# (iv) loop guard ---------------------------------------------------------

def test_loop_guard_refuses_respawn_and_surfaces_reason(monkeypatch, skein_env):
    monkeypatch.setattr(viewer, "SKEIN_MAX_STALL_KILLS", 2)
    _write_status(skein_env, running=False, state="killed", stage="stalled",
                  stall_kills=2)
    calls = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: calls.append((a, kw)))
    resp = viewer.skein_build()
    payload = orjson.loads(resp.body)
    assert calls == []  # nothing spawned
    assert payload["ok"] is False
    assert payload["reason"] == "loop-guard"
    assert payload["stall_kills"] == 2
    assert "loop-guard" in payload["error"]
    assert payload["build_state"]["stage"] == "loop-guard"


def test_forced_build_resets_loop_guard_and_spawns(monkeypatch, skein_env):
    monkeypatch.setattr(viewer, "SKEIN_MAX_STALL_KILLS", 2)
    monkeypatch.setattr(viewer, "SKEIN_HEARTBEAT_SEC", 3600.0)
    _write_status(skein_env, running=False, state="killed", stage="stalled",
                  stall_kills=2)
    proc = FakeProc(pid=31337)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: proc)
    resp = viewer.skein_build(force=True)
    payload = orjson.loads(resp.body)
    assert payload["ok"] is True
    assert payload["pid"] == 31337
    st = viewer._read_skein_status()
    assert st["running"] is True and st["stall_kills"] == 0
    assert st["pid"] == 31337 and st["build_id"] == payload["build_id"]


# (v) clean failure / success accounting ---------------------------------

def test_clean_failure_does_not_increment_stall_kills(monkeypatch, skein_env):
    _write_status(skein_env, stall_kills=1)
    viewer._skein_finalize("skein-test", 3)
    st = viewer._read_skein_status()
    assert st["running"] is False and st["state"] == "failed"
    assert st["stall_kills"] == 1
    assert st["failure_reason"] == "exit-code"


def test_success_resets_stall_kills(monkeypatch, skein_env):
    _write_status(skein_env, stall_kills=1)
    viewer._skein_finalize("skein-test", 0)
    st = viewer._read_skein_status()
    assert st["state"] == "done" and st["stall_kills"] == 0


def test_supervisor_thread_heartbeats_and_finalizes(monkeypatch, skein_env):
    monkeypatch.setattr(viewer, "SKEIN_HEARTBEAT_SEC", 0.05)
    _write_status(skein_env, heartbeat_epoch=None)
    proc = FakeProc(pid=os.getpid(), rc=None)
    viewer._skein_start_supervision("skein-test", proc)
    deadline = time.time() + 5
    st = viewer._read_skein_status()
    while time.time() < deadline and not st.get("heartbeat_epoch"):
        time.sleep(0.05)
        st = viewer._read_skein_status()
    assert st["heartbeat_epoch"]  # monitor heartbeat landed, stage untouched
    proc._rc = 0
    deadline = time.time() + 5
    while time.time() < deadline and st["running"]:
        time.sleep(0.05)
        st = viewer._read_skein_status()
    assert st["state"] == "done" and st["stall_kills"] == 0


# (vi) owned-build exit race: an endpoint poll between the child's exit
# and the supervisor thread's finalize must record the TRUE terminal
# state, never the restart-orphan failure.

def test_owned_build_that_just_exited_finalizes_done(monkeypatch, skein_env):
    _write_status(skein_env, pid=424_242)
    viewer._skein_build_proc.update({"proc": FakeProc(rc=0), "build_id": "skein-test"})
    st = viewer._skein_recover()
    assert st["running"] is False
    assert st["state"] == "done"
    assert st["failure_reason"] is None
    assert st["error"] is None
    assert st["stall_kills"] == 0


def test_owned_build_that_failed_finalizes_with_exit_code(monkeypatch, skein_env):
    _write_status(skein_env, pid=424_242, stall_kills=1)
    viewer._skein_build_proc.update({"proc": FakeProc(rc=3), "build_id": "skein-test"})
    st = viewer._skein_recover()
    assert st["running"] is False
    assert st["state"] == "failed"
    assert st["failure_reason"] == "exit-code"
    assert "code 3" in st["error"]
    assert st["stall_kills"] == 1  # a clean failure is not a stall kill
