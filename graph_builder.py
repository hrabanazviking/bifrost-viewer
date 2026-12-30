"""Standalone graph-build subprocess.

Runs in its own Python interpreter so its UMAP/HDBSCAN/numpy work cannot
GIL-block the FastAPI request handlers in the main viewer process.

Usage (called by viewer.py via subprocess.Popen):
    uv run graph_builder.py <fingerprint>

Writes two files under .cache/:
    graph_<fp>.json          — the actual graph payload (chunk + document levels)
    build_status_<fp>.json   — live status, polled by /api/graph/build-status
"""
from __future__ import annotations

import datetime
import logging
import os
import sys
import threading
import time
import traceback
from pathlib import Path

import orjson

PROJECT = Path(__file__).parent.resolve()
sys.path.insert(0, str(PROJECT))

# docs/bugs/0023: cap the BLAS/numba thread pools BEFORE numpy/umap load
# (they arrive via the viewer import below). The viewer passes the
# governor's pace profile as BIFROST_BUILD_* env; a standalone run derives
# the gentle attempt-0 profile locally. An operator-set variable wins.
import build_governor as _bg  # noqa: E402
import graph_attempts as _ga  # noqa: E402


def _apply_thread_profile() -> int:
    threads = os.environ.get("BIFROST_BUILD_THREADS")
    if not threads:
        threads = str(_bg.pace_profile(0, _bg.sample_resources())["threads"])
    for var in _bg.THREAD_ENV_VARS:
        if var not in os.environ:
            os.environ[var] = threads
    return int(threads)


_BUILD_THREADS = _apply_thread_profile()
_GOVERNOR_LOG = Path(os.environ.get("VIEWER_LOG_DIR", str(PROJECT / "logs"))) / "build_governor.log"

# Import shared build logic from the viewer module
from viewer import build_graph, cache_path, CACHE_DIR  # noqa: E402
from runtime_support import atomic_json, publish_graph  # noqa: E402

# docs/bugs/0011: structured logging via `logging` module — never `print()`.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname).1s] graph_builder: %(message)s",
)
log = logging.getLogger("graph_builder")


def status_path(fp: str) -> Path:
    return CACHE_DIR / f"build_status_{fp}.json"


# docs/bugs/0021: the stall watchdog (docs/bugs/0017) reads this file's
# mtime as the builder's only sign of life, but a stage like the UMAP
# projection over ~119k chunks runs silent far longer than the 600 s
# threshold — the watchdog killed healthy builds and the recovery loop
# respawned them forever. The builder now heartbeats: a daemon thread
# rewrites the status file every HEARTBEAT_SEC, and every stage change
# records stage_since so the watchdog can tell "alive in a long stage"
# from "wedged in a stage" (stage ceiling) and "dead" (no heartbeat).
HEARTBEAT_SEC = 20.0
_status_lock = threading.Lock()
_stage_state: dict = {"name": None, "since": 0.0, "cpu_start": 0.0}
_yield_state: dict = {"yielding": False}


def _cpu_seconds() -> float:
    """This process's user+system CPU time -- the watchdog's tier-3 proof
    that a long stage is working, not wedged (docs/bugs/0023)."""
    try:
        import resource
        ru = resource.getrusage(resource.RUSAGE_SELF)
        return ru.ru_utime + ru.ru_stime
    except Exception:
        return 0.0


def write_status(fp: str, **fields) -> None:
    """Atomically write the status JSON so the polling endpoint never sees a
    half-written file. Serialized under a lock: the heartbeat thread and
    the progress callback write concurrently."""
    with _status_lock:
        existing: dict = {}
        p = status_path(fp)
        if p.exists():
            try:
                existing = orjson.loads(p.read_bytes())
            except Exception:
                existing = {}
        if not isinstance(existing, dict):
            existing = {}
        ident = os.environ.get("BIFROST_BUILD_ATTEMPT_ID")
        if ident and not fp.startswith("entity_"):
            # Only this reserved child may update its attempt status.
            if existing.get("attempt_id") != ident or existing.get("schema_version") != _ga.SCHEMA:
                raise RuntimeError("graph attempt reservation changed or missing")
            identity = _ga.birth(os.getpid())
            if not identity:
                raise RuntimeError("graph process birth unavailable")
            fields.update(schema_version=_ga.SCHEMA, attempt_id=ident,
                          fingerprint=fp, pid=os.getpid(), pid_birth=identity)
        existing.update(fields)
        atomic_json(p, existing)


def _heartbeat(fp: str, stop: threading.Event) -> None:
    """Rewrite the status file every HEARTBEAT_SEC so its mtime keeps
    proving liveness while a long stage computes in silence. Also carries
    the process CPU time and a resource sample (docs/bugs/0023) so the
    watchdog can tell a slow-but-working stage from a wedged one."""
    while not stop.wait(HEARTBEAT_SEC):
        try:
            res = _bg.sample_resources()
            write_status(fp,
                         heartbeat_at=datetime.datetime.now().isoformat(),
                         stage_since=_stage_state["since"],
                         stage_cpu_start=_stage_state.get("cpu_start"),
                         cpu_seconds=_cpu_seconds(),
                         yielding=_yield_state["yielding"],
                         load_ratio=res.get("load_ratio"),
                         mem_frac=res.get("mem_frac"))
        except Exception:
            pass


def main() -> int:
    if len(sys.argv) not in (2, 3):
        log.error("usage: graph_builder.py <fingerprint>")
        return 2
    fp = sys.argv[1]
    entity = len(sys.argv) == 3 and sys.argv[2] == "entity"
    source_fp = fp
    if entity:
        fp = "entity_" + fp

    # Be nice to the rest of the system — graph build is not interactive.
    # docs/bugs/0023: the governor ladder sets the level (10 at gentlest,
    # +3 per retry, up to 19); IO goes idle-class, best-effort.
    try:
        os.nice(int(os.environ.get("BIFROST_BUILD_NICE", "10")))
    except Exception:
        pass
    try:
        import ctypes
        ctypes.CDLL(None, use_errno=True).syscall(252, 1, 0, (3 << 13) | 0)
    except Exception:
        pass

    _stage_state.update({"name": "queued", "since": time.time(),
                         "cpu_start": _cpu_seconds()})
    _bg.audit(_GOVERNOR_LOG, "builder-start", fp=fp,
              attempt=os.environ.get("BIFROST_BUILD_ATTEMPT", "?"),
              threads=_BUILD_THREADS,
              nice=os.environ.get("BIFROST_BUILD_NICE", "?"))
    write_status(fp, running=True, stage="queued", progress=0.0,
                 started_at=datetime.datetime.now().isoformat(),
                 stage_since=_stage_state["since"],
                 heartbeat_at=datetime.datetime.now().isoformat(),
                 finished_at=None, error=None, pid=os.getpid())
    _stop_heartbeat = threading.Event()
    _hb = threading.Thread(target=_heartbeat, args=(fp, _stop_heartbeat),
                           daemon=True, name="status-heartbeat")
    _hb.start()

    def progress(stage: str, frac: float) -> None:
        if stage != _stage_state["name"]:
            _stage_state.update({"name": stage, "since": time.time(),
                                 "cpu_start": _cpu_seconds()})
        write_status(fp, stage=stage, progress=float(frac),
                     stage_since=_stage_state["since"],
                     stage_cpu_start=_stage_state.get("cpu_start"),
                     cpu_seconds=_cpu_seconds())

    ckpt = None if entity else _bg.Checkpoints(CACHE_DIR, source_fp)
    pace = _make_pace(fp, progress)
    try:
        target, g = _compute_graph(source_fp, entity, progress, pace=pace, ckpt=ckpt)
        publish_graph(target, g, "skein_graph_" if entity else "graph_")
        if ckpt:
            ckpt.clear()

        write_status(fp, running=False, stage="done", progress=1.0,
                     finished_at=datetime.datetime.now().isoformat(),
                     error=None, stall_kills=0)
        log.info("graph build complete · fp=%s · cache=%s", fp, target.name)
        _bg.audit(_GOVERNOR_LOG, "builder-done", fp=fp, cache=target.name)
        return 0
    except Exception as e:
        tb = traceback.format_exc()
        write_status(fp, running=False, stage="failed", progress=0.0,
                     finished_at=datetime.datetime.now().isoformat(),
                     error=str(e))
        log.error("graph build FAILED · fp=%s\n%s", fp, tb)
        _bg.audit(_GOVERNOR_LOG, "builder-failed", fp=fp, error=str(e))
        return 1
    finally:
        _stop_heartbeat.set()
        from viewer import close_pool
        close_pool()


def _make_pace(fp: str, progress):
    """Cooperative yield gate (docs/bugs/0023): before each heavy stage,
    wait -- in heartbeated, status-visible sleeps -- until the machine is
    calm. Other work on the box always wins. After YIELD_MAX_SEC the build
    proceeds at its (already throttled) pace rather than never, unless
    memory is critically low, where waiting is the only safe choice."""
    def pace(next_stage: str, frac: float) -> None:
        waited = 0.0
        while True:
            res = _bg.sample_resources()
            calm = _bg.machine_calm(res)
            mem_frac = res.get("mem_frac")
            hard_low = mem_frac is not None and mem_frac < _bg.HARD_MEM_FRAC
            if calm is True or calm is None:
                break
            if not hard_low and waited >= _bg.YIELD_MAX_SEC:
                break
            if not _yield_state["yielding"]:
                _yield_state["yielding"] = True
                log.info("yielding before %s · load_ratio=%s mem_frac=%s",
                         next_stage, res.get("load_ratio"), mem_frac)
                _bg.audit(_GOVERNOR_LOG, "yield-start", fp=fp, stage=next_stage,
                          load_ratio=res.get("load_ratio"), mem_frac=mem_frac)
            progress(f"yielding · waiting for a calmer machine (before {next_stage})",
                     max(0.0, frac - 0.01))
            time.sleep(_bg.YIELD_POLL_SEC)
            waited += _bg.YIELD_POLL_SEC
        if _yield_state["yielding"]:
            _yield_state["yielding"] = False
            write_status(fp, yielding=False)
            _bg.audit(_GOVERNOR_LOG, "yield-end", fp=fp, stage=next_stage,
                      waited_sec=waited)
            log.info("yield over after %.0fs · proceeding to %s", waited, next_stage)
    return pace


def _compute_graph(source_fp: str, entity: bool, progress, pace=None, ckpt=None) -> tuple[Path, dict]:
    if entity:
        from viewer import _build_skein_graph, db_conn, _skein_fingerprint
        target = CACHE_DIR / f"skein_graph_{source_fp}.json"
        progress("projecting entities", 0.1)
        graph = _build_skein_graph(source_fp)
        with db_conn() as conn, conn.cursor() as cur:
            if (_skein_fingerprint(cur) or "noversion") != source_fp:
                raise RuntimeError("entity graph changed during layout; retry its new fingerprint")
    else:
        from viewer import fingerprint
        target = cache_path(source_fp)
        graph = build_graph(source_fp, progress=progress, pace=pace, ckpt=ckpt)
        if fingerprint() != source_fp:
            # docs/bugs/0023: publish anyway. The graph faithfully covers
            # the corpus as loaded at build start; throwing away hours of
            # finished work because one document landed mid-build is what
            # kept the graph permanently stale. The viewer debounces ONE
            # follow-up build for the newer fingerprint.
            log.warning("corpus changed during build · publishing graph "
                        "for fp=%s anyway (docs/bugs/0023)", source_fp)
            _bg.audit(_GOVERNOR_LOG, "publish-drifted", fp=source_fp)
    return target, graph


if __name__ == "__main__":
    sys.exit(main())
