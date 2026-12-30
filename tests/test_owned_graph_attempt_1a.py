"""Graph attempt 1b: narrow CPU/process fixtures without DB or inference."""
import ast
import signal
import subprocess
import sys
import threading
import types
from pathlib import Path
from unittest.mock import Mock, MagicMock

import graph_attempts as ga


def governor():
    return types.SimpleNamespace(
        record_success=lambda s, f, n: s.update(last_outcome="success"),
        record_failure=lambda s, f, r, n, key: s.update(last_outcome=r, attempts=s.get("attempts", 0)+1),
    )


def state():
    return {"fp": "old", "terminal_receipts": {}, "active_attempt": None}


def test_kernel_identity_and_actual_reap():
    s = state()
    ident = ga.reserve(s, "old")
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        ga.bind(s, ident, p.pid, ga.birth(p.pid))
        status = {**s["active_attempt"], "schema_version": ga.SCHEMA}
        assert ga.kill_owned(p, s["active_attempt"], {**status, "attempt_id": "wrong"}) == "no owned process to kill"
        assert p.poll() is None
        assert ga.kill_owned(p, {**s["active_attempt"], "pid_birth": "wrong"}, {**status, "pid_birth": "wrong"}) == "no owned process to kill"
        assert p.poll() is None
        assert ga.kill_owned(p, s["active_attempt"], status) == "reaped"
        assert p.returncode == -signal.SIGKILL and p.poll() == -signal.SIGKILL
        assert ga.receipt(s, ident, "old", "stalled", p.returncode, 0, governor())
        assert not ga.receipt(s, ident, "old", "done", 0, 0, governor())
        assert s["attempts"] == 1
        assert s["terminal_receipts"][ident]["outcome"] == "stalled"
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_old_attempt_does_not_migrate_newer_ladder():
    s = state()
    a = ga.reserve(s, "old")
    s.update(fp="new", attempts=2)
    assert ga.receipt(s, a, "old", "failed", 1, 0, governor())
    assert s["fp"] == "new" and s["attempts"] == 2


def test_restart_parks_across_fingerprints():
    s = state()
    assert ga.park_reason(s, [{"running": True, "fingerprint": "old"}])
    a = ga.reserve(s, "old")
    assert ga.park_reason(s, [])
    assert ga.receipt(s, a, "old", "uncertain", 0, 0, governor())
    assert ga.park_reason(s, [])
    assert ga.park_reason(state(), [{"running": False, "schema_version": 99}])


def test_same_second_attempt_tokens_differ():
    s = state()
    a = ga.reserve(s, "old")
    assert ga.receipt(s, a, "old", "done", 0, 0, governor())
    b = ga.reserve(s, "old")
    assert a != b


def test_unknown_state_schema_parks():
    class P:
        def read_bytes(self):
            return b'{"attempt_schema":99}'
    try:
        ga.read_state(P(), lambda: {})
    except ValueError:
        return
    raise AssertionError("unknown schema accepted")


def viewer_fixture(source, owner=True):
    # Extract actual production functions, avoiding imports of inference/DB.
    names = {"_checked_build_status", "_watchdog_check", "_maintenance_tick", "_record_graph_terminal"}
    tree = ast.parse(source)
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in body} == names
    s = state()
    ident = ga.reserve(s, "old")
    ga.bind(s, ident, 123, "test-birth")
    status = {**s["active_attempt"], "schema_version":ga.SCHEMA,
              "running": True, "stage": "compute", "started_at": "t",
              "heartbeat_at": "stale", "stall_kills": 2}
    p = Mock()
    p.pid = 123
    p.poll.return_value = None
    p.returncode = -signal.SIGKILL
    writes = []
    class File:
        def exists(self): return True
        def stat(self): return types.SimpleNamespace(st_mtime=0)
    bg = governor()
    bg.CPU_STALL_SEC = 900
    bg.CPU_MIN_ADVANCE_SEC = 20
    bg.audit = Mock()
    e = dict(ga=ga, _build_proc_lock=threading.RLock(),
             _build_proc={"proc":p if owner else None,"fp":"old","attempt_id":ident},
             time=types.SimpleNamespace(time=lambda:1000), _attempt_state=lambda:s,
             _save_attempt_state=lambda x:writes.append(("receipt", dict(x))),
             _read_build_status=lambda fp:dict(status), _build_status_path=lambda fp:File(),
             atomic_json=lambda path,x:writes.append(("status",dict(x))),
             BUILD_STALL_AFTER_SEC=600, BUILD_STAGE_CEILING_SEC=21600, bg=bg,
             _governor_log_path=lambda:None, log=Mock(), fingerprint=lambda:"new",
             _check_entity_layout=lambda:None, _graph_cache_valid=lambda fp:False)
    exec(compile(ast.Module(body=body,type_ignores=[]),"viewer.py","exec"),e)
    return e,p,writes,s,status


def test_viewer_ownership_contract():
    from unittest.mock import patch
    source = (Path(__file__).resolve().parents[1] / "viewer.py").read_text()
    e,p,w,s,st = viewer_fixture(source)
    # Stale token must never signal, even if process PID matches.
    with patch.object(ga,"kill_owned") as kill:
        out=e["_watchdog_check"]({**st,"attempt_id":"wrong"},"old")
        kill.assert_not_called()
    assert not w and out["watchdog"] == "no owned process to kill"
    # Unconfirmed kill is not a durable failure.
    with patch.object(ga,"kill_owned",return_value="termination unconfirmed; no kill recorded"):
        out=e["_watchdog_check"](dict(st),"old")
    assert not w and out["stall_kills"] == 2
    # Exact confirmed outcome persists one receipt and increments ladder once.
    with patch.object(ga,"kill_owned",return_value="reaped"):
        out=e["_watchdog_check"](dict(st),"old")
    assert out["stall_kills"] == 3 and s["attempts"] == 1
    assert len(s["terminal_receipts"]) == 1
    e,p,w,s,st=viewer_fixture(source)
    p.poll.return_value=0
    st["schema_version"]=99
    out=e["_checked_build_status"]("old")
    assert s["attempt_parked"] and out["watchdog"] == "uncertain terminal status; parked"
    e,p,w,s,st=viewer_fixture(source)
    seq=[]
    e["_checked_build_status"]=lambda fp:seq.append(fp)
    e["kick_off_build"]=lambda:seq.append("spawn")
    e["_maintenance_tick"]()
    assert seq[:2]==["old","new"]


def test_spawn_reservation_precedes_popen():
    from unittest.mock import patch
    import datetime
    import os
    import copy
    source=(Path(__file__).resolve().parents[1] / "viewer.py").read_text()
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=="kick_off_build")
    s=state()
    s.update(fp=None,attempts=0,parked=False,next_retry_at=0)
    saved=[]
    disk={}
    bg=governor()
    bg.observe_fingerprint=lambda state,fp,now: state.update(fp=fp) or True
    bg.decision=lambda *a,**kw:(True,"ready",0)
    bg.pace_profile=lambda *a:{"attempt":0,"threads":1,"nice":10}
    bg.sample_resources=lambda:{}
    bg.record_spawn=lambda state,fp,now:state.update(fp=fp,ever_spawned=True)
    bg.audit=Mock()
    proc=Mock()
    proc.pid=123
    proc.poll.return_value=None
    e=dict(ga=ga,bg=bg,_build_proc_lock=threading.RLock(),
           _build_proc={"proc":None,"fp":None},fingerprint=lambda:"old",
           _reconcile_graph_startup=lambda:True,_graph_cache_valid=lambda fp:False,
           _read_build_status=lambda fp:{},_attempt_state=lambda:s,
           _save_attempt_state=lambda state:saved.append(copy.deepcopy(state)),
           _build_status_path=lambda fp:"status",atomic_json=lambda path,x:disk.update(x),
           _governor_log_path=lambda:None,time=types.SimpleNamespace(time=lambda:1000,time_ns=lambda:1000),
           datetime=datetime,os=os,sys=sys,PROJECT=Path("."),LOG_DIR=MagicMock(),BUILD_RETRY_DELAY=1,
           log=Mock())
    exec(compile(ast.Module(body=[node],type_ignores=[]),"viewer.py","exec"),e)
    def popen(*args,**kw):
        active=saved[-1]["active_attempt"]
        assert active["pid"] is None
        assert disk["attempt_id"]==active["attempt_id"]==kw["env"]["BIFROST_BUILD_ATTEMPT_ID"]
        return proc
    with patch.object(subprocess,"Popen",side_effect=popen),patch.object(ga,"birth",return_value="test-birth"):
        assert e["kick_off_build"]()
    assert saved[-1]["active_attempt"]["pid_birth"]=="test-birth"
    # If durable reservation cannot be written, there must be no Popen call.
    e["_build_proc"]={"proc":None,"fp":None}
    s.clear();s.update(state())
    def fail_write(state):
        raise OSError("durability")
    e["_save_attempt_state"]=fail_write
    with patch.object(subprocess,"Popen") as spawn:
        try:e["kick_off_build"]()
        except OSError:pass
        else:raise AssertionError("write failure swallowed")
        spawn.assert_not_called()


def test_child_status_rejects_another_attempt():
    import os
    import json
    from unittest.mock import patch
    source=(Path(__file__).resolve().parents[1] / "graph_builder.py").read_text()
    node=next(n for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name=="write_status")
    base={"schema_version":ga.SCHEMA,"attempt_id":"id","running":True}
    writes=[]
    class P:
        def exists(self):return True
        def read_bytes(self):return json.dumps(base).encode()
    e=dict(_status_lock=threading.Lock(),status_path=lambda fp:P(),orjson=json,
           os=os,_ga=ga,atomic_json=lambda path,x:writes.append(dict(x)))
    exec(compile(ast.Module(body=[node],type_ignores=[]),"graph_builder.py","exec"),e)
    with patch.dict(os.environ,{"BIFROST_BUILD_ATTEMPT_ID":"id"}),patch.object(ga,"birth",return_value="test-birth"):
        e["write_status"]("old",stage="working")
    assert writes[0]["attempt_id"]=="id" and writes[0]["pid_birth"]=="test-birth"
    assert writes[0]["fingerprint"]=="old" and writes[0]["pid"]==os.getpid()
    with patch.dict(os.environ,{"BIFROST_BUILD_ATTEMPT_ID":"other"}):
        try:e["write_status"]("old",stage="done")
        except RuntimeError:pass
        else:raise AssertionError("unowned status write accepted")
    assert len(writes)==1


def test_pidfd_ctypes_fallback_reaps(monkeypatch):
    # Force the ctypes road even on interpreters that offer pidfd helpers:
    # the fallback itself must reap, not merely exist. (The deployed venv,
    # uv CPython 3.13.13, has neither helper, so this is its only road.)
    import os as _os
    monkeypatch.delattr(_os, "pidfd_open", raising=False)
    monkeypatch.delattr(signal, "pidfd_send_signal", raising=False)
    s = state()
    ident = ga.reserve(s, "old")
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        ga.bind(s, ident, p.pid, ga.birth(p.pid))
        status = {**s["active_attempt"], "schema_version": ga.SCHEMA}
        assert ga.kill_owned(p, s["active_attempt"], status) == "reaped"
        assert p.returncode == -signal.SIGKILL
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_pidfd_unavailable_fails_closed(monkeypatch):
    # No pidfd at all -> no kill and no kill receipt; the child is left alone.
    monkeypatch.setattr(ga, "_pidfd_open", Mock(side_effect=OSError("no pidfd")))
    s = state()
    ident = ga.reserve(s, "old")
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        ga.bind(s, ident, p.pid, ga.birth(p.pid))
        status = {**s["active_attempt"], "schema_version": ga.SCHEMA}
        assert ga.kill_owned(p, s["active_attempt"], status) == "termination unconfirmed; no kill recorded"
        assert p.poll() is None
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_spawn_survives_unreadable_birth():
    # Birth unreadable at bind time must not raise out of kick_off_build:
    # the reservation is durable, the child is spawned, and reconciliation
    # adopts the child-reported birth later. (Before the fix, ga.bind's
    # RuntimeError escaped and the unbound attempt parked all admission.)
    from unittest.mock import patch
    import datetime
    import os
    import copy
    source = (Path(__file__).resolve().parents[1] / "viewer.py").read_text()
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "kick_off_build")
    s = state()
    s.update(fp=None, attempts=0, parked=False, next_retry_at=0)
    saved = []
    disk = {}
    bg = governor()
    bg.observe_fingerprint = lambda state, fp, now: state.update(fp=fp) or True
    bg.decision = lambda *a, **kw: (True, "ready", 0)
    bg.pace_profile = lambda *a: {"attempt": 0, "threads": 1, "nice": 10}
    bg.sample_resources = lambda: {}
    bg.record_spawn = lambda state, fp, now: state.update(fp=fp, ever_spawned=True)
    bg.audit = Mock()
    proc = Mock()
    proc.pid = 123
    proc.poll.return_value = None
    e = dict(ga=ga, bg=bg, _build_proc_lock=threading.RLock(),
             _build_proc={"proc": None, "fp": None}, fingerprint=lambda: "old",
             _reconcile_graph_startup=lambda: True, _graph_cache_valid=lambda fp: False,
             _read_build_status=lambda fp: {}, _attempt_state=lambda: s,
             _save_attempt_state=lambda state: saved.append(copy.deepcopy(state)),
             _build_status_path=lambda fp: "status", atomic_json=lambda path, x: disk.update(x),
             _governor_log_path=lambda: None, time=types.SimpleNamespace(time=lambda: 1000, time_ns=lambda: 1000),
             datetime=datetime, os=os, sys=sys, PROJECT=Path("."), LOG_DIR=MagicMock(), BUILD_RETRY_DELAY=1,
             log=Mock())
    exec(compile(ast.Module(body=[node], type_ignores=[]), "viewer.py", "exec"), e)
    with patch.object(subprocess, "Popen", return_value=proc), patch.object(ga, "birth", return_value=None):
        assert e["kick_off_build"]()
    assert saved[-1]["active_attempt"]["pid_birth"] is None
    assert saved[-1]["active_attempt"]["attempt_id"]


def test_deferred_bind_adopts_child_reported_birth():
    # An attempt whose spawn-time bind was deferred reconciles from the
    # reserved child's own status instead of parking as "uncertain".
    source = (Path(__file__).resolve().parents[1] / "viewer.py").read_text()
    names = {"_checked_build_status", "_watchdog_check", "_record_graph_terminal"}
    body = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in body} == names
    s = state()
    ident = ga.reserve(s, "old")  # pid/pid_birth stay None: bind never landed
    p = Mock()
    p.pid = 123
    p.poll.return_value = 0
    p.returncode = 0
    status = {"schema_version": ga.SCHEMA, "attempt_id": ident, "fingerprint": "old",
              "pid": 123, "pid_birth": "test-birth", "running": False, "stage": "done"}
    bg = governor()
    bg.audit = Mock()
    writes = []
    e = dict(ga=ga, _build_proc_lock=threading.RLock(),
             _build_proc={"proc": p, "fp": "old", "attempt_id": ident},
             time=types.SimpleNamespace(time=lambda: 1000), _attempt_state=lambda: s,
             _save_attempt_state=lambda x: writes.append(dict(x)),
             _read_build_status=lambda fp: dict(status), _build_status_path=lambda fp: None,
             atomic_json=lambda path, x: None, bg=bg, _governor_log_path=lambda: None,
             log=Mock(), BUILD_STALL_AFTER_SEC=600, BUILD_STAGE_CEILING_SEC=21600)
    exec(compile(ast.Module(body=body, type_ignores=[]), "viewer.py", "exec"), e)
    e["_checked_build_status"]("old")
    assert s["terminal_receipts"][ident]["outcome"] == "done"
    assert s.get("attempt_parked") is None
    assert s["active_attempt"] is None
