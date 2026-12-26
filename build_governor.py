"""Adaptive pacing + supervision for Bifrost graph builds (docs/bugs/0023).

Volmarr's order of 2026-12-26: graph builds must never overwhelm
purplelongship, must restart intelligently (slower each retry, bounded,
then parked until the next real trigger), and must adapt to the machine's
momentary resources -- yielding to everything else on the box, using
spare capacity only when the machine is calm.

Everything here is plain local heuristics on purpose: no model calls, no
network, no external service, no Muse inference. The pipeline runs fully
unattended for days at a time -- pacing, retry, parking and recovery all
decide on this machine, and every decision lands in a durable audit log
(logs/build_governor.log) that a human can read after the fact. If a
resource sample cannot be read, callers degrade to the slowest pace:
in doubt, go slower and quieter. Search and viewer availability always
outrank graph freshness.
"""
from __future__ import annotations

import datetime
import json
import os
import pickle
import shutil
import threading
from pathlib import Path

from runtime_support import atomic_json

# --- knobs (env-overridable, per house config convention) -----------------
DEBOUNCE_SEC = float(os.environ.get("VIEWER_BUILD_DEBOUNCE_SEC", "180"))
MAX_ATTEMPTS = int(os.environ.get("VIEWER_BUILD_MAX_ATTEMPTS", "4"))
RETRY_BASE_SEC = float(os.environ.get("VIEWER_BUILD_RETRY_BASE_SEC", "300"))
RETRY_MULTIPLIER = float(os.environ.get("VIEWER_BUILD_RETRY_MULTIPLIER", "3"))
THREADS_MAX = int(os.environ.get("VIEWER_BUILD_THREADS_MAX", "4"))
YIELD_LOAD_RATIO = float(os.environ.get("VIEWER_BUILD_YIELD_LOAD_RATIO", "0.85"))
YIELD_MEM_FRAC = float(os.environ.get("VIEWER_BUILD_YIELD_MEM_FRAC", "0.15"))
HARD_MEM_FRAC = float(os.environ.get("VIEWER_BUILD_HARD_MEM_FRAC", "0.03"))
YIELD_POLL_SEC = float(os.environ.get("VIEWER_BUILD_YIELD_POLL_SEC", "20"))
YIELD_MAX_SEC = float(os.environ.get("VIEWER_BUILD_YIELD_MAX_SEC", "1800"))
CPU_STALL_SEC = float(os.environ.get("VIEWER_BUILD_CPU_STALL_SEC", "900"))
CPU_MIN_ADVANCE_SEC = float(os.environ.get("VIEWER_BUILD_CPU_MIN_ADVANCE_SEC", "20"))

THREAD_ENV_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                   "NUMBA_NUM_THREADS", "NUMEXPR_NUM_THREADS")


# --- resource sampling ------------------------------------------------------

def sample_resources(loadavg_text=None, meminfo_text=None, cores=None):
    """Snapshot of machine pressure from /proc. Never raises: unreadable
    samples come back as None fields and callers treat that as 'busy'."""
    if cores is None:
        cores = os.cpu_count() or 4
    load1 = None
    if loadavg_text is None:
        try:
            loadavg_text = Path("/proc/loadavg").read_text()
        except OSError:
            loadavg_text = None
    if loadavg_text:
        try:
            load1 = float(loadavg_text.split()[0])
        except (ValueError, IndexError):
            load1 = None
    mem_avail = mem_total = None
    if meminfo_text is None:
        try:
            meminfo_text = Path("/proc/meminfo").read_text()
        except OSError:
            meminfo_text = None
    if meminfo_text:
        for line in meminfo_text.splitlines():
            if line.startswith("MemAvailable:"):
                try:
                    mem_avail = int(line.split()[1])
                except (ValueError, IndexError):
                    pass
            elif line.startswith("MemTotal:"):
                try:
                    mem_total = int(line.split()[1])
                except (ValueError, IndexError):
                    pass
    return {
        "cores": cores,
        "load1": load1,
        "load_ratio": (load1 / cores) if (load1 is not None and cores) else None,
        "mem_available_kb": mem_avail,
        "mem_total_kb": mem_total,
        "mem_frac": (mem_avail / mem_total) if (mem_avail and mem_total) else None,
    }


def machine_calm(resources):
    """True when the machine has room for heavy work, False when it is
    under pressure, None when pressure cannot be determined."""
    ratio, frac = resources.get("load_ratio"), resources.get("mem_frac")
    if ratio is None and frac is None:
        return None
    if ratio is not None and ratio > YIELD_LOAD_RATIO:
        return False
    if frac is not None and frac < YIELD_MEM_FRAC:
        return False
    return True


# --- pace ladder --------------------------------------------------------------

def pace_profile(attempt, resources=None):
    """The slower-each-retry ladder. Attempt 0 is already gentle (at most a
    quarter of the cores); every retry halves the threads and raises the
    nice level. A busy machine halves the threads again at spawn time."""
    resources = resources or {}
    cores = resources.get("cores") or os.cpu_count() or 4
    base = max(1, min(THREADS_MAX, cores // 4))
    threads = max(1, base >> min(max(int(attempt), 0), 3))
    ratio = resources.get("load_ratio")
    if ratio is not None and ratio >= 0.7:
        threads = max(1, threads // 2)
    return {
        "attempt": int(attempt),
        "threads": threads,
        "nice": min(19, 10 + 3 * max(int(attempt), 0)),
        "cores": cores,
        "load_ratio": ratio,
    }


def retry_delay(attempts):
    """Wait before the attempt that follows `attempts` consecutive failures."""
    return RETRY_BASE_SEC * (RETRY_MULTIPLIER ** max(0, int(attempts) - 1))


# --- governor state (persisted; survives viewer restarts) -------------------

def default_state():
    return {"fp": None, "fp_first_seen": 0.0, "attempts": 0,
            "next_retry_at": 0.0, "parked": False, "ever_spawned": False,
            "last_spawn_at": 0.0, "last_outcome": None,
            "counted_keys": [], "noted_supersede_fp": None,
            "last_decision": None}


def load_state(path):
    try:
        data = json.loads(Path(path).read_bytes())
        if isinstance(data, dict):
            return {**default_state(), **data}
    except Exception:
        pass
    return default_state()


def save_state(path, state):
    try:
        atomic_json(Path(path), state)
    except Exception:
        pass


def observe_fingerprint(state, fp, now):
    """A new fingerprint is a new trigger: the attempt ladder resets and a
    parked build re-arms. Returns True when the state changed."""
    if state.get("fp") == fp:
        return False
    state.update(fp=fp, fp_first_seen=float(now), attempts=0,
                 next_retry_at=0.0, parked=False, counted_keys=[],
                 noted_supersede_fp=None)
    return True


def decision(state, fp, now, force=False):
    """(allowed, reason, attempt) for starting a build of `fp` now.
    Deny reasons: parked (ladder exhausted; re-arms on fingerprint change
    or a forced build), retry-wait (adaptive backoff), debounce (the
    fingerprint is still settling after an ingest burst, so one build
    covers the whole burst instead of one build per document)."""
    if force:
        return True, "forced", 0
    if state.get("fp") != fp:
        return True, "new-fingerprint", 0
    attempts = int(state.get("attempts") or 0)
    if state.get("parked"):
        return False, "parked", attempts
    if now < float(state.get("next_retry_at") or 0):
        return False, "retry-wait", attempts
    if (state.get("ever_spawned") and attempts == 0
            and now - float(state.get("fp_first_seen") or now) < DEBOUNCE_SEC):
        return False, "debounce", 0
    return True, "ready", attempts


def record_spawn(state, fp, now):
    observe_fingerprint(state, fp, now)
    state.update(ever_spawned=True, last_spawn_at=float(now),
                 last_outcome="spawned")


def record_failure(state, fp, reason, now, key):
    """Count one failure of the current build (deduped by `key`, so repeat
    status polls never double-count). Applies the ladder: a slower retry
    after an escalating wait, or park once MAX_ATTEMPTS is reached."""
    observe_fingerprint(state, fp, now)
    counted = state.setdefault("counted_keys", [])
    if key in counted:
        return False
    counted.append(key)
    del counted[:-8]
    state["attempts"] = int(state.get("attempts") or 0) + 1
    state["last_outcome"] = f"failed: {reason}"
    if state["attempts"] >= MAX_ATTEMPTS:
        state.update(parked=True, next_retry_at=0.0)
    else:
        state["next_retry_at"] = float(now) + retry_delay(state["attempts"])
    return True


def record_success(state, fp, now):
    observe_fingerprint(state, fp, now)
    if (state.get("attempts") or state.get("parked")
            or state.get("next_retry_at")
            or state.get("last_outcome") != "success"):
        state.update(attempts=0, parked=False, next_retry_at=0.0,
                     last_outcome="success")
        return True
    return False


# --- durable audit log ---------------------------------------------------------

_audit_lock = threading.Lock()


def audit(log_path, event, **fields):
    """Append one human-readable line to the durable audit log so a whole
    unattended week of pacing decisions can be reviewed after the fact.
    Never raises."""
    try:
        parts = [datetime.datetime.now().isoformat(timespec="seconds"), event]
        for k, v in fields.items():
            parts.append(f"{k}={v}")
        line = " \u00b7 ".join(parts) + "\n"
        with _audit_lock:
            p = Path(log_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a") as fh:
                fh.write(line)
    except Exception:
        pass


# --- stage checkpoints -----------------------------------------------------------

class Checkpoints:
    """Per-fingerprint stage checkpoints under .cache/ckpt_<fp>/. A killed
    build resumes after its last saved stage instead of starting over."""

    def __init__(self, cache_dir, fp):
        self.dir = Path(cache_dir) / f"ckpt_{fp}"

    def _atomic(self, path, write):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        write(tmp)
        tmp.replace(path)

    def load_array(self, name, n):
        try:
            import numpy as np
            a = np.load(self.dir / f"{name}.npy")
            return a if a.shape and a.shape[0] == n else None
        except Exception:
            return None

    def save_array(self, name, arr):
        def write(t):
            import numpy as np
            with t.open("wb") as fh:
                np.save(fh, arr)
        try:
            self._atomic(self.dir / f"{name}.npy", write)
        except Exception:
            pass

    def load_pickle(self, name, n):
        try:
            with (self.dir / f"{name}.pkl").open("rb") as fh:
                obj = pickle.load(fh)
            return obj if len(obj) == n else None
        except Exception:
            return None

    def save_pickle(self, name, obj):
        def write(t):
            with t.open("wb") as fh:
                pickle.dump(obj, fh, protocol=4)
        try:
            self._atomic(self.dir / f"{name}.pkl", write)
        except Exception:
            pass

    def clear(self):
        shutil.rmtree(self.dir, ignore_errors=True)
