"""Skein builder selector tests — VIEWER_SKEIN_BUILDER / _skein_build_argv.

The viewer spawns the skein build via the skein-kg CLI; v2 is the same
contract with the `build-v2` verb. These tests pin: (a) argv selection
from the patched SKEIN_BUILDER constant (any value other than "v2" keeps
the old path), and (b) the real spawn in viewer.skein_build passes the
selected argv with cwd == str(viewer.SKEIN_DIR). DB-free, in the H5 style.
"""
from __future__ import annotations

import subprocess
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
            "state": "done", "running": False, "progress": 0.0,
            "started_at": "2026-11-30T00:00:00", "finished_at": None,
            "stage_since": time.time(), "stage_started_at": "2026-11-30T00:00:00",
            "heartbeat_at": "2026-11-30T00:00:00", "heartbeat_epoch": time.time(),
            "stall_kills": 0, "error": None, "failure_reason": None, "log_path": None}
    base.update(fields)
    atomic_json(tmp_path / "skein_build_status.json", base)
    return base


# argv selection ----------------------------------------------------------

def test_argv_v1_selects_build(monkeypatch):
    monkeypatch.setattr(viewer, "SKEIN_BUILDER", "v1")
    assert viewer._skein_build_argv() == ["uv", "run", "skein", "build"]


def test_argv_v2_selects_build_v2(monkeypatch):
    monkeypatch.setattr(viewer, "SKEIN_BUILDER", "v2")
    assert viewer._skein_build_argv() == ["uv", "run", "skein", "build-v2"]


def test_argv_bogus_falls_back_to_build(monkeypatch):
    monkeypatch.setattr(viewer, "SKEIN_BUILDER", "bogus")
    assert viewer._skein_build_argv() == ["uv", "run", "skein", "build"]


def test_argv_empty_falls_back_to_build(monkeypatch):
    monkeypatch.setattr(viewer, "SKEIN_BUILDER", "")
    assert viewer._skein_build_argv() == ["uv", "run", "skein", "build"]


# spawn integration -------------------------------------------------------

def _drive_build(monkeypatch, skein_env, builder):
    monkeypatch.setattr(viewer, "SKEIN_BUILDER", builder)
    monkeypatch.setattr(viewer, "SKEIN_HEARTBEAT_SEC", 3600.0)  # supervisor thread parks
    _write_status(skein_env)
    proc = FakeProc(pid=31337)
    calls = []
    def fake_popen(*a, **kw):
        calls.append((a, kw))
        return proc
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    resp = viewer.skein_build(force=True)
    payload = orjson.loads(resp.body)
    assert payload["ok"] is True
    assert len(calls) == 1
    return calls[0]


def test_spawn_uses_build_v2_argv_and_skein_dir_cwd(monkeypatch, skein_env):
    args, kwargs = _drive_build(monkeypatch, skein_env, "v2")
    assert list(args[0]) == ["uv", "run", "skein", "build-v2"]
    assert kwargs["cwd"] == str(viewer.SKEIN_DIR)


def test_spawn_uses_build_argv_and_skein_dir_cwd(monkeypatch, skein_env):
    args, kwargs = _drive_build(monkeypatch, skein_env, "v1")
    assert list(args[0]) == ["uv", "run", "skein", "build"]
    assert kwargs["cwd"] == str(viewer.SKEIN_DIR)
