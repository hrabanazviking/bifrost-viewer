import ast, types, threading, signal

# Extract real production functions without importing inference/DB services.
from unittest.mock import Mock
from pathlib import Path
STATUS={"running":True,"stage":"compute","fingerprint":"old","pid":123,"started_at":"t","heartbeat_at":"stale","stall_kills":2}
def fixture(code, owner=True, rc=-9, fail=None, status=None):
    writes=[]; calls=[]; state={"fp":"old","attempts":0}
    p=Mock();p.pid=123;p.poll.return_value=None
    p.wait.return_value=rc
    if fail=="kill": p.kill.side_effect=OSError("denied")
    if fail=="wait": p.wait.side_effect=TimeoutError("not reaped")
    st=dict(status or STATUS)
    class File:
        def exists(self):return True
        def stat(self):return types.SimpleNamespace(st_mtime=0)
    def failure(s,fp,reason,now,key):
        calls.append(("failure",fp,key));s["fp"]=fp;s["attempts"]+=1;return True
    def success(s,fp,now):calls.append(("success",fp));s["fp"]=fp;return True
    bg=types.SimpleNamespace(load_state=lambda path:state,
        record_failure=failure,record_success=success,save_state=lambda *x:None,audit=lambda *a,**kw:None,
        CPU_MIN_ADVANCE_SEC=20,CPU_STALL_SEC=900)
    e=dict(_build_proc_lock=threading.RLock(),_build_proc={"proc":p if owner else None,"fp":"old"},time=types.SimpleNamespace(time=lambda:1000),
        _build_status_path=lambda fp:File(),_read_build_status=lambda fp:dict(st),
        atomic_json=lambda path,s:writes.append(dict(s)),BUILD_STALL_AFTER_SEC=600,BUILD_STAGE_CEILING_SEC=21600,
        bg=bg,_governor_state_path=lambda:None,_governor_log_path=lambda:None,log=Mock(),
        fingerprint=lambda:"new",_check_entity_layout=lambda:None,_graph_cache_valid=lambda fp:False)
    exec(compile(code,"viewer_extracted.py","exec"),e)
    return e,p,writes,calls,state
def run(code):
    results={}
    def check(name,f):
        try:f();results[name]="PASS"
        except Exception as ex:results[name]="FAIL "+type(ex).__name__+" "+str(ex)
    def no_owner():
        e,p,w,c,_=fixture(code,owner=False);out=e["_watchdog_check"](dict(STATUS),"old")
        assert out.get("watchdog")=="no owned process to kill" and out["stall_kills"]==2 and not w and not c
    def wrong_pid():
        e,p,w,c,_=fixture(code,status={**STATUS,"pid":456});out=e["_watchdog_check"]({**STATUS,"pid":456},"old")
        p.kill.assert_not_called();assert not w and not c
    def kill_error():
        e,p,w,c,_=fixture(code,fail="kill");out=e["_watchdog_check"](dict(STATUS),"old");assert not w and not c and "unconfirmed" in out["watchdog"]
    def wait_error():
        e,p,w,c,_=fixture(code,fail="wait");out=e["_watchdog_check"](dict(STATUS),"old");assert not w and not c and "unconfirmed" in out["watchdog"]
    def natural_exit():
        e,p,w,c,_=fixture(code,rc=0);out=e["_watchdog_check"](dict(STATUS),"old");assert not w and not c
    def stale():
        e,p,w,c,_=fixture(code,status={**STATUS,"heartbeat_at":"new"});out=e["_watchdog_check"](dict(STATUS),"old");p.kill.assert_not_called();assert not w and not c
    def confirmed():
        e,p,w,c,_=fixture(code);out=e["_watchdog_check"](dict(STATUS),"old");p.wait.assert_called_once_with(timeout=5)
        assert out["stall_kills"]==3 and len(w)==1 and len(c)==1 and out["stage"]=="stalled"
    def old_fp():
        e,p,w,c,_=fixture(code);seq=[];e["_checked_build_status"]=lambda fp:seq.append(fp);e["kick_off_build"]=lambda:seq.append("spawn");e["_maintenance_tick"]();assert seq[:2]==["old","new"],seq
    def no_old_ladder_migration():
        e,p,w,c,state=fixture(code);state["fp"]="new";e["_governor_record_failure"]("old","oops","x");assert not c and state["fp"]=="new"
    def healthy():
        e,p,w,c,_=fixture(code);e["time"].time=lambda:100;out=e["_watchdog_check"](dict(STATUS),"old");p.kill.assert_not_called();assert not w and not c and out["running"]
    def no_unowned_record():
        e,p,w,c,_=fixture(code,owner=False,status={**STATUS,"running":False,"stage":"failed"});e["_checked_build_status"]("old");assert not w and not c
    for n,f in list(locals().items()):
        if n in ["no_owner","wrong_pid","kill_error","wait_error","natural_exit","stale","confirmed","old_fp","no_old_ladder_migration","no_unowned_record","healthy"]: check(n,f)
    return results


def test_owned_attempt_reconciliation():
    source = (Path(__file__).resolve().parents[1] / "viewer.py").read_text()
    names = {"_governor_record_failure","_governor_record_success","_checked_build_status","_maintenance_tick","_watchdog_check","kick_off_build"}
    tree = ast.parse(source)
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in body} == names
    results = run(compile(ast.Module(body=body,type_ignores=[]),"viewer.py","exec"))
    assert all(value == "PASS" for value in results.values()), results
