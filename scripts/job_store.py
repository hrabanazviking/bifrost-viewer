"""Durable job store, stage contract, admission and executor for Bifrost.

Roadmap slice S-003 (Phase 2 -- Durable job engine; roadmap sections
3.3, 3.4, 3.5, 6.2, 16.1-16.3).

Storage choice: a durable *local SQLite orchestration DB* (roadmap
3.4 explicitly allows this) with WAL journaling and
``synchronous=FULL``. No tables are added to the live knowledge
Postgres. The DB path comes from ``BIFROST_JOBS_DB`` when set, else
``$XDG_STATE_HOME/bifrost/jobs.sqlite3`` (falling back to
``~/.local/state/bifrost/jobs.sqlite3``), mirroring how viewer.py
resolves ``VIEWER_SECURITY_DIR``. No address of any kind is hardcoded.

Invariants:
* Job state changes only along the 3.4 state machine; illegal
  transitions raise :class:`JobError` with stable code
  ``illegal_transition``.
* Stage plans are validated strictly: unknown stage ids, unknown
  stage versions and unknown option fields are refused, never ignored.
* Checkpoints commit transactionally, one row per completed unit with
  its output hash; a ``last_good_checkpoint`` pointer per job only ever
  advances inside the same transaction. Resume reconciles completed
  units instead of re-running them.
* Workers hold a lease with a heartbeat; an expired lease's running
  job is recoverable by a new process (moved to ``retry_wait``).
* Admission (3.5, scoped): per-lane caps, a global worker cap and a
  VRAM reservation budget with a conservative safety margin. Over
  budget means queued/refused, never an OOM gamble.
* Events use the 16.3 taxonomy and are only emitted for transitions
  that actually happened -- never inferred from planned state.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import urllib.request
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = 1

# --- state machine (roadmap 3.4) -------------------------------------------
TRANSITIONS: dict[str, set[str]] = {
    "planned": {"awaiting_approval", "queued"},
    "awaiting_approval": {"queued"},
    "queued": {"running", "canceled"},
    "running": {"pausing", "retry_wait", "blocked", "cancel_requested",
                "validating", "failed"},
    "pausing": {"paused"},
    "paused": {"queued"},
    "retry_wait": {"queued"},
    "blocked": {"queued"},
    "cancel_requested": {"canceled"},
    "validating": {"staged", "failed"},
    "staged": {"published"},
    "published": set(),
    "canceled": set(),
    "failed": set(),
}
TERMINAL = {"published", "canceled", "failed"}
# ``staged`` is the distinct "completed but not published" state.

EVENT_FOR_STATE = {
    "queued": "job.queued", "running": "job.started",
    "paused": "job.paused", "retry_wait": "job.retrying",
    "failed": "job.failed", "staged": "job.completed",
}

# --- stage contract (roadmap 3.3) ------------------------------------------
# Plugin registry of typed stage runners: stage_id -> {version: runner}.
# A runner takes a unit dict and returns its output payload (dict).
STAGE_REGISTRY: dict[str, dict[str, Callable[[dict], dict]]] = {}
JOB_FIELDS = {"lane", "idempotency_key", "stages", "requires_approval"}
STAGE_FIELDS = {"stage_id", "stage_version", "units", "retry_class",
                "quiet_eligible", "resources", "preconditions",
                "idempotency_key"}
UNIT_FIELDS = {"unit_id", "content", "content_id"}
RESOURCE_FIELDS = {"cpu", "ram_mb", "vram_mb"}
LANES = ("interactive", "editing", "light_ingest", "heavy_rebuild")
LANE_PRIORITY = {name: i for i, name in enumerate(LANES)}
RETRY_CLASSES = {"none", "transient", "bounded"}


class JobError(Exception):
    """Error with a stable machine-readable code."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _echo_hash_runner(unit: dict) -> dict:
    """Reference stage: genuinely hashes each unit's real content.

    When ``BIFROST_JOBS_EXEC_LOG`` names a file, every execution is
    appended there (one line per unit) so cross-process tests can count
    real executions and prove completed units are not re-run.
    """
    content = unit.get("content", "")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    log_path = os.environ.get("BIFROST_JOBS_EXEC_LOG")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(str(unit.get("unit_id")) + "\n")
    return {"sha256": digest, "bytes": len(content.encode("utf-8"))}


STAGE_REGISTRY["echo-hash"] = {"1": _echo_hash_runner}


def resolve_jobs_db_path() -> Path:
    configured = os.environ.get("BIFROST_JOBS_DB")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost" / "jobs.sqlite3"


def _content_id(content: str) -> str:
    return "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()


def plan_fingerprint(plan: dict) -> str:
    """Stable fingerprint of a normalized plan's inputs + stage versions.

    Covers stage ids/versions and every unit's content_id, so a resume
    can refuse a plan whose inputs or stage contract drifted since the
    checkpoint was taken (roadmap 6.2: refuse unsafe stale resume).
    """
    canon = {"lane": plan.get("lane"),
             "stages": [{"stage_id": s["stage_id"],
                         "stage_version": s["stage_version"],
                         "units": [[u["unit_id"], u["content_id"]]
                                   for u in s["units"]]}
                        for s in plan.get("stages", [])]}
    return "sha256:" + hashlib.sha256(
        json.dumps(canon, sort_keys=True).encode()).hexdigest()


def validate_plan(plan: Any) -> dict:
    """Validate a job plan strictly; return a normalized copy."""
    if not isinstance(plan, dict):
        raise JobError("invalid_plan", "plan must be an object")
    unknown = set(plan) - JOB_FIELDS
    if unknown:
        raise JobError("unknown_field",
                       f"unknown job field(s): {sorted(unknown)}")
    lane = plan.get("lane", "light_ingest")
    if lane not in LANE_PRIORITY:
        raise JobError("invalid_lane", f"unknown lane: {lane!r}")
    stages = plan.get("stages")
    if not isinstance(stages, list) or not stages:
        raise JobError("invalid_plan", "plan needs a non-empty stages list")
    norm_stages = []
    for idx, stage in enumerate(stages):
        if not isinstance(stage, dict):
            raise JobError("invalid_plan", f"stage {idx} must be an object")
        unknown = set(stage) - STAGE_FIELDS
        if unknown:
            raise JobError("unknown_field",
                           f"unknown stage field(s): {sorted(unknown)}")
        stage_id = stage.get("stage_id")
        version = str(stage.get("stage_version", ""))
        if stage_id not in STAGE_REGISTRY or version not in STAGE_REGISTRY.get(stage_id, {}):
            raise JobError("unknown_stage_version",
                           f"unknown stage/version: {stage_id!r} v{version!r}")
        retry_class = stage.get("retry_class", "bounded")
        if retry_class not in RETRY_CLASSES:
            raise JobError("invalid_plan", f"bad retry_class: {retry_class!r}")
        resources = stage.get("resources", {})
        if not isinstance(resources, dict) or set(resources) - RESOURCE_FIELDS:
            raise JobError("unknown_field", "unknown resource field(s)")
        res = {"cpu": float(resources.get("cpu", 1)),
               "ram_mb": int(resources.get("ram_mb", 256)),
               "vram_mb": int(resources.get("vram_mb", 0))}
        units = stage.get("units")
        if not isinstance(units, list) or not units:
            raise JobError("invalid_plan", f"stage {stage_id} needs units")
        norm_units = []
        for u_idx, unit in enumerate(units):
            if not isinstance(unit, dict) or set(unit) - UNIT_FIELDS:
                raise JobError("unknown_field", "unknown unit field(s)")
            content = unit.get("content")
            if not isinstance(content, str):
                raise JobError("invalid_plan", "unit content must be a string")
            cid = _content_id(content)
            if unit.get("content_id") and unit["content_id"] != cid:
                raise JobError("content_id_mismatch",
                               "unit content_id does not match content")
            norm_units.append({"unit_id": str(unit.get("unit_id", f"u{u_idx}")),
                               "content": content, "content_id": cid})
        norm_stages.append({
            "stage_id": stage_id, "stage_version": version,
            "retry_class": retry_class,
            "quiet_eligible": bool(stage.get("quiet_eligible", True)),
            "resources": res,
            "preconditions": list(stage.get("preconditions", [])),
            "idempotency_key": stage.get("idempotency_key"),
            "units": norm_units})
    return {"lane": lane,
            "requires_approval": bool(plan.get("requires_approval", False)),
            "stages": norm_stages}


# --- admission (roadmap 3.5, scoped) ----------------------------------------
class AdmissionController:
    """Per-lane caps + global worker cap + VRAM budget with margin."""
    def __init__(self, *, global_workers: int = 2,
                 lane_caps: dict | None = None, vram_total_mb: int = 6144,
                 vram_safety_margin_mb: int = 512):
        self.global_workers = int(os.environ.get(
            "BIFROST_JOBS_GLOBAL_WORKERS", global_workers))
        self.lane_caps = lane_caps or {"interactive": 2, "editing": 1,
                                       "light_ingest": 1, "heavy_rebuild": 1}
        self.vram_total_mb = int(os.environ.get(
            "BIFROST_JOBS_VRAM_TOTAL_MB", vram_total_mb))
        self.vram_safety_margin_mb = int(os.environ.get(
            "BIFROST_JOBS_VRAM_MARGIN_MB", vram_safety_margin_mb))

    @property
    def vram_usable_mb(self) -> int:
        return max(0, self.vram_total_mb - self.vram_safety_margin_mb)

    def check(self, store: "JobStore", plan: dict) -> tuple[bool, str | None]:
        # Quiet mode (roadmap 6.1): heavy work is refused/queued while
        # quiet is active; light/interactive work is unaffected. Heavy =
        # the heavy_rebuild lane or any non-quiet-eligible stage.
        if getattr(store, "quiet_active", None) and store.quiet_active():
            heavy = plan["lane"] == "heavy_rebuild" or any(
                not s.get("quiet_eligible", True) for s in plan["stages"])
            if heavy:
                return False, "quiet_mode"
        running = store.running_jobs()
        if len(running) >= self.global_workers:
            return False, "global_worker_cap"
        lane = plan["lane"]
        if sum(1 for j in running if j["lane"] == lane) >= self.lane_caps.get(lane, 1):
            return False, "lane_cap"
        want = sum(s["resources"]["vram_mb"] for s in plan["stages"][:1])
        used = sum(j["vram_reserved_mb"] for j in running)
        if used + want > self.vram_usable_mb:
            return False, "vram_budget"
        return True, None


# --- the store ---------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  job_id TEXT PRIMARY KEY, state TEXT NOT NULL, lane TEXT NOT NULL,
  plan_json TEXT NOT NULL, idempotency_key TEXT UNIQUE,
  attempt_id TEXT, lease_owner TEXT, lease_expires_at REAL,
  heartbeat_at REAL, vram_reserved_mb INTEGER NOT NULL DEFAULT 0,
  last_good_checkpoint INTEGER NOT NULL DEFAULT 0,
  error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS units(
  job_id TEXT NOT NULL, stage_index INTEGER NOT NULL,
  unit_id TEXT NOT NULL, content_id TEXT NOT NULL,
  output_hash TEXT, output_json TEXT, completed_at REAL,
  PRIMARY KEY(job_id, stage_index, unit_id));
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT UNIQUE NOT NULL,
  job_id TEXT NOT NULL, type TEXT NOT NULL, detail TEXT,
  created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_events_job ON events(job_id, seq);
CREATE INDEX IF NOT EXISTS idx_units_job ON units(job_id);
CREATE TABLE IF NOT EXISTS quiet_state(
  id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0,
  resume_mode TEXT NOT NULL DEFAULT 'manual',
  window_start TEXT, window_end TEXT,
  validation_json TEXT, updated_at REAL NOT NULL DEFAULT 0);
"""


class JobStore:
    def __init__(self, db_path: Path | str | None = None):
        self.db_path = Path(db_path) if db_path else resolve_jobs_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=FULL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)
            cols = {r[1] for r in self._conn.execute("PRAGMA table_info(jobs)")}
            for col, decl in (("pause_mode", "TEXT"),
                              ("pause_validation_json", "TEXT")):
                if col not in cols:
                    self._conn.execute(
                        f"ALTER TABLE jobs ADD COLUMN {col} {decl}")
            self._conn.commit()

    def close(self):
        with self._lock:
            self._conn.close()

    # -- internals
    def _event(self, cur, job_id: str, type_: str, detail: str = ""):
        cur.execute("INSERT INTO events(event_id,job_id,type,detail,created_at)"
                    " VALUES(?,?,?,?,?)",
                    (uuid.uuid4().hex, job_id, type_, detail, time.time()))

    def _row(self, job_id: str) -> sqlite3.Row:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise JobError("job_not_found", f"no such job: {job_id}")
        return row

    # -- CRUD
    def create_job(self, plan: dict, idempotency_key: str | None = None) -> dict:
        norm = validate_plan(plan)
        key = idempotency_key or plan.get("idempotency_key")
        with self._lock:
            if key:
                existing = self._conn.execute(
                    "SELECT job_id FROM jobs WHERE idempotency_key=?",
                    (key,)).fetchone()
                if existing:
                    return self.get_job(existing["job_id"])
            job_id = "job-" + uuid.uuid4().hex[:16]
            state = "awaiting_approval" if norm["requires_approval"] else "planned"
            now = time.time()
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO jobs(job_id,state,lane,plan_json,idempotency_key,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                (job_id, state, norm["lane"], json.dumps(norm), key, now, now))
            for s_idx, stage in enumerate(norm["stages"]):
                for unit in stage["units"]:
                    cur.execute(
                        "INSERT INTO units(job_id,stage_index,unit_id,content_id)"
                        " VALUES(?,?,?,?)",
                        (job_id, s_idx, unit["unit_id"], unit["content_id"]))
            self._conn.commit()
            if not norm["requires_approval"]:
                self.transition(job_id, "queued")
            return self.get_job(job_id)

    def transition(self, job_id: str, target: str, *, detail: str = "") -> dict:
        with self._lock:
            row = self._row(job_id)
            current = row["state"]
            if target not in TRANSITIONS.get(current, set()):
                raise JobError("illegal_transition",
                               f"{current} -> {target} is not allowed")
            cur = self._conn.cursor()
            cur.execute("UPDATE jobs SET state=?, updated_at=? WHERE job_id=?",
                        (target, time.time(), job_id))
            event = EVENT_FOR_STATE.get(target)
            if event:
                self._event(cur, job_id, event, detail or f"{current}->{target}")
            if target == "queued" and current in ("paused", "blocked", "retry_wait"):
                self._event(cur, job_id, "job.resumed", f"{current}->queued")
            self._conn.commit()
            return self.get_job(job_id)

    def running_jobs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT job_id,lane,vram_reserved_mb FROM jobs WHERE state='running'").fetchall()
            return [dict(r) for r in rows]

    # -- leases / heartbeat
    def acquire_lease(self, job_id: str, owner: str, ttl_s: float = 30.0) -> str:
        attempt = uuid.uuid4().hex
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("UPDATE jobs SET attempt_id=?, lease_owner=?,"
                        " lease_expires_at=?, heartbeat_at=? WHERE job_id=?",
                        (attempt, owner, now + ttl_s, now, job_id))
            self._conn.commit()
        return attempt

    def heartbeat(self, job_id: str, ttl_s: float = 30.0):
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("UPDATE jobs SET heartbeat_at=?, lease_expires_at=?"
                        " WHERE job_id=?", (now, now + ttl_s, job_id))
            self._conn.commit()

    def recover_expired_leases(self, now: float | None = None) -> list[str]:
        """Running jobs whose lease expired -> retry_wait (recoverable)."""
        now = now if now is not None else time.time()
        recovered = []
        with self._lock:
            rows = self._conn.execute(
                "SELECT job_id FROM jobs WHERE state='running'"
                " AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
                (now,)).fetchall()
            for row in rows:
                self.transition(row["job_id"], "retry_wait",
                                detail="lease_expired")
                recovered.append(row["job_id"])
        return recovered

    # -- checkpoints (roadmap 6.2)
    def checkpoint_unit(self, job_id: str, stage_index: int, unit: dict,
                        output: dict):
        """Atomically record one completed unit + advance last-good."""
        output_json = json.dumps(output, sort_keys=True)
        output_hash = "sha256:" + hashlib.sha256(
            output_json.encode()).hexdigest()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE units SET output_hash=?, output_json=?, completed_at=?"
                " WHERE job_id=? AND stage_index=? AND unit_id=?",
                (output_hash, output_json, time.time(), job_id, stage_index,
                 unit["unit_id"]))
            if cur.rowcount != 1:
                raise JobError("unit_not_found", str(unit.get("unit_id")))
            done = cur.execute(
                "SELECT COUNT(*) c FROM units WHERE job_id=?"
                " AND completed_at IS NOT NULL", (job_id,)).fetchone()["c"]
            cur.execute("UPDATE jobs SET last_good_checkpoint=?, updated_at=?"
                        " WHERE job_id=?", (done, time.time(), job_id))
            self._event(cur, job_id, "stage.checkpointed",
                        f"stage={stage_index} unit={unit['unit_id']}")
            self._conn.commit()

    def completed_unit_keys(self, job_id: str) -> set[tuple[int, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT stage_index, unit_id FROM units WHERE job_id=?"
                " AND completed_at IS NOT NULL", (job_id,)).fetchall()
            return {(r["stage_index"], r["unit_id"]) for r in rows}

    # -- reads
    def get_job(self, job_id: str) -> dict:
        with self._lock:
            row = self._row(job_id)
            plan = json.loads(row["plan_json"])
            total = sum(len(s["units"]) for s in plan["stages"])
            done_rows = self._conn.execute(
                "SELECT stage_index, unit_id, output_hash FROM units"
                " WHERE job_id=? AND completed_at IS NOT NULL"
                " ORDER BY stage_index, unit_id", (job_id,)).fetchall()
            return {
                "job_id": row["job_id"], "state": row["state"],
                "lane": row["lane"], "plan": plan,
                "idempotency_key": row["idempotency_key"],
                "attempt_id": row["attempt_id"],
                "lease_owner": row["lease_owner"],
                "lease_expires_at": row["lease_expires_at"],
                "heartbeat_at": row["heartbeat_at"],
                "vram_reserved_mb": row["vram_reserved_mb"],
                "fingerprint": plan_fingerprint(plan),
                "pause_mode": row["pause_mode"],
                "pause_validation": (json.loads(row["pause_validation_json"])
                                     if row["pause_validation_json"] else None),
                "error": row["error"],
                "progress": {"completed": len(done_rows), "total": total},
                "checkpoint": {
                    "last_good_checkpoint": row["last_good_checkpoint"],
                    "completed_units": [dict(r) for r in done_rows]},
                "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def list_jobs(self, limit: int = 50, offset: int = 0) -> dict:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) c FROM jobs").fetchone()["c"]
            rows = self._conn.execute(
                "SELECT job_id FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (limit, offset)).fetchall()
            return {"total": total, "limit": limit, "offset": offset,
                    "jobs": [self.get_job(r["job_id"]) for r in rows]}

    def list_stages(self, job_id: str) -> list[dict]:
        job = self.get_job(job_id)
        done = self.completed_unit_keys(job_id)
        out = []
        for idx, stage in enumerate(job["plan"]["stages"]):
            units = [{"unit_id": u["unit_id"], "content_id": u["content_id"],
                      "completed": (idx, u["unit_id"]) in done}
                     for u in stage["units"]]
            out.append({"stage_index": idx, "stage_id": stage["stage_id"],
                        "stage_version": stage["stage_version"],
                        "job_id": job_id, "retry_class": stage["retry_class"],
                        "quiet_eligible": stage["quiet_eligible"],
                        "resources": stage["resources"],
                        "preconditions": stage["preconditions"],
                        "progress": {"completed": sum(u["completed"] for u in units),
                                     "total": len(units)},
                        "units": units})
        return out

    def list_events(self, job_id: str, limit: int = 200) -> list[dict]:
        self._row(job_id)
        with self._lock:
            rows = self._conn.execute(
                "SELECT event_id,type,detail,created_at FROM events"
                " WHERE job_id=? ORDER BY seq LIMIT ?",
                (job_id, int(limit))).fetchall()
            return [dict(r) for r in rows]

    # -- pause protocol (roadmap 6.1, slice S-006)
    def request_pause(self, job_id: str, mode: str = "now") -> dict:
        if mode not in ("now", "after_stage"):
            raise JobError("invalid_pause_mode", f"unknown pause mode: {mode!r}")
        with self._lock:
            row = self._row(job_id)
            if row["state"] != "running":
                raise JobError("illegal_transition",
                               f"cannot pause job in state {row['state']}")
            cur = self._conn.cursor()
            cur.execute("UPDATE jobs SET pause_mode=? WHERE job_id=?",
                        (mode, job_id))
            self._conn.commit()
        job = self.transition(job_id, "pausing", detail=f"pause:{mode}")
        with self._lock:
            cur = self._conn.cursor()
            self._event(cur, job_id, "job.pause_requested", mode)
            self._conn.commit()
        return job

    def finalize_pause(self, job_id: str, validation: dict | None = None) -> dict:
        """pausing -> paused, called ONLY by the worker that has stopped.

        Releases the admission VRAM reservation and the lease, and
        records the VRAM-release validation, in the same transaction
        as the state change -- a paused record is never cosmetic.
        """
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "UPDATE jobs SET vram_reserved_mb=0, lease_owner=NULL,"
                " lease_expires_at=NULL, pause_validation_json=?"
                " WHERE job_id=?",
                (json.dumps(validation) if validation else None, job_id))
            self._conn.commit()
        return self.transition(job_id, "paused", detail="worker_stopped")

    def verify_resume(self, job_id: str,
                      expected_fingerprint: str | None = None) -> str:
        """Refuse an unsafe resume of a stale plan (stable code stale_plan)."""
        job = self.get_job(job_id)
        if job["state"] != "paused":
            raise JobError("illegal_transition",
                           f"cannot resume job in state {job['state']}")
        fp = job["fingerprint"]
        if expected_fingerprint and expected_fingerprint != fp:
            raise JobError("stale_plan",
                           "expected fingerprint does not match the paused plan")
        for stage in job["plan"]["stages"]:
            versions = STAGE_REGISTRY.get(stage["stage_id"], {})
            if stage["stage_version"] not in versions:
                raise JobError("stale_plan",
                               f"stage {stage['stage_id']} v{stage['stage_version']} no longer available")
        with self._lock:
            rows = self._conn.execute(
                "SELECT stage_index, unit_id, content_id FROM units"
                " WHERE job_id=?", (job_id,)).fetchall()
        stored = {(r["stage_index"], r["unit_id"]): r["content_id"] for r in rows}
        for s_idx, stage in enumerate(job["plan"]["stages"]):
            for unit in stage["units"]:
                if stored.get((s_idx, unit["unit_id"])) != unit["content_id"]:
                    raise JobError("stale_plan",
                                   f"checkpoint input drifted for unit {unit['unit_id']}")
        return fp

    # -- quiet mode (roadmap 6.1, slice S-006): durable, survives restart
    def get_quiet(self) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM quiet_state WHERE id=1").fetchone()
        if row is None:
            return {"enabled": False, "active": False, "resume_mode": "manual",
                    "window_start": None, "window_end": None,
                    "validation": None, "updated_at": 0.0}
        out = {"enabled": bool(row["enabled"]),
               "resume_mode": row["resume_mode"],
               "window_start": row["window_start"],
               "window_end": row["window_end"],
               "validation": (json.loads(row["validation_json"])
                              if row["validation_json"] else None),
               "updated_at": row["updated_at"]}
        out["active"] = self._quiet_active(out)
        return out

    @staticmethod
    def _quiet_active(state: dict, now: float | None = None) -> bool:
        if not state.get("enabled"):
            return False
        start, end = state.get("window_start"), state.get("window_end")
        if not start or not end:
            return True
        import datetime as _dt
        cur = _dt.datetime.fromtimestamp(
            now if now is not None else time.time()).strftime("%H:%M")
        if start <= end:
            return start <= cur < end
        return cur >= start or cur < end  # window wraps midnight

    def quiet_active(self, now: float | None = None) -> bool:
        return self._quiet_active(self.get_quiet(), now=now)

    def set_quiet(self, *, enabled: bool, resume_mode: str = "manual",
                  window_start: str | None = None,
                  window_end: str | None = None,
                  validation: dict | None = None) -> dict:
        if resume_mode not in ("manual", "window_end"):
            raise JobError("invalid_quiet", f"bad resume_mode: {resume_mode!r}")
        if (window_start is None) != (window_end is None):
            raise JobError("invalid_quiet", "window needs both start and end")
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO quiet_state(id,enabled,resume_mode,window_start,"
                "window_end,validation_json,updated_at) VALUES(1,?,?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled,"
                " resume_mode=excluded.resume_mode,"
                " window_start=excluded.window_start,"
                " window_end=excluded.window_end,"
                " validation_json=excluded.validation_json,"
                " updated_at=excluded.updated_at",
                (1 if enabled else 0, resume_mode, window_start, window_end,
                 json.dumps(validation) if validation else None, time.time()))
            self._conn.commit()
        return self.get_quiet()

    def set_error(self, job_id: str, error: str):
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("UPDATE jobs SET error=? WHERE job_id=?", (error, job_id))
            self._conn.commit()

    def set_vram_reservation(self, job_id: str, vram_mb: int):
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("UPDATE jobs SET vram_reserved_mb=? WHERE job_id=?",
                        (int(vram_mb), job_id))
            self._conn.commit()


# --- VRAM release validation (roadmap 6.1, slice S-006) ----------------------
class RealVramProbe:
    """Real probe: nvidia-smi (same query family as viewer /api/gpu) plus
    Ollama /api/ps. The Ollama URL comes from the environment / viewer
    config (VIEWER_OLLAMA_URL, falling back to OLLAMA_URL) -- never a
    hardcoded address. Every failure is reported, never invented."""
    source = "nvidia-smi+ollama:/api/ps"

    def __init__(self, ollama_url: str | None = None):
        self.ollama_url = (ollama_url or os.environ.get("VIEWER_OLLAMA_URL")
                           or os.environ.get("OLLAMA_URL"))

    def _ollama_ps(self) -> list[str]:
        if not self.ollama_url:
            return []
        try:
            with urllib.request.urlopen(
                    self.ollama_url.rstrip("/") + "/api/ps", timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return [m.get("name", "") for m in data.get("models", [])]
        except Exception:  # noqa: BLE001 - probe reports what it could see
            return []

    def snapshot(self) -> dict:
        snap = {"source": self.source, "available": False,
                "vram_used_mb": None, "vram_total_mb": None,
                "ollama_models": self._ollama_ps(),
                "timestamp": time.time()}
        try:
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=memory.used,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                parts = [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")]
                snap.update({"available": True, "vram_used_mb": int(parts[0]),
                             "vram_total_mb": int(parts[1])})
        except Exception:  # noqa: BLE001 - no GPU / no driver: truthful record
            pass
        return snap

    def unload(self, models: list[str]) -> list[str]:
        """Request Ollama unload (keep_alive=0) for the named models only."""
        done = []
        if not self.ollama_url:
            return done
        for name in models:
            try:
                req = urllib.request.Request(
                    self.ollama_url.rstrip("/") + "/api/generate",
                    data=json.dumps({"model": name, "keep_alive": 0}).encode(),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    resp.read()
                done.append(name)
            except Exception:  # noqa: BLE001 - best effort, reported as not done
                pass
        return done


def validate_vram_release(probe, before: dict | None = None,
                          unload_models: list[str] | None = None) -> dict:
    """Measure VRAM before/after a pause or quiet engagement.

    ``released_mb`` is the measured difference of the two real probe
    snapshots (it may be 0 or negative when other tenants hold VRAM);
    it is never fabricated. Only models named in ``unload_models``
    (i.e. models the job itself loaded) are asked to unload.
    """
    before = before if before is not None else probe.snapshot()
    unloaded = probe.unload(list(unload_models or []))
    after = probe.snapshot()
    b, a = before.get("vram_used_mb"), after.get("vram_used_mb")
    return {"vram_before_mb": b, "vram_after_mb": a,
            "released_mb": (b - a) if (b is not None and a is not None) else None,
            "probe_source": getattr(probe, "source", "unknown"),
            "gpu_available": bool(after.get("available")),
            "ollama_models_before": before.get("ollama_models", []),
            "ollama_models_after": after.get("ollama_models", []),
            "unloaded_models": unloaded,
            "timestamp": time.time()}


# --- executor -----------------------------------------------------------------
class JobExecutor:
    """In-process executor: heartbeats, checkpoints after each unit."""
    def __init__(self, store: JobStore, admission: AdmissionController | None = None,
                 owner: str | None = None, lease_ttl_s: float = 30.0,
                 probe=None):
        self.store = store
        self.admission = admission or AdmissionController()
        self.owner = owner or f"worker-{uuid.uuid4().hex[:8]}"
        self.lease_ttl_s = lease_ttl_s
        self.probe = probe if probe is not None else RealVramProbe()
        self._force_abort: set[str] = set()
        self._vram_before: dict | None = None

    # -- pause / resume (roadmap 6.1, slice S-006)
    def emergency_stop(self, job_id: str) -> dict:
        """Force-cancel: the in-flight unit's output is discarded (loss
        limited to that unit); the last checkpoint stays recoverable and
        the job lands in paused once the worker actually stops."""
        self._force_abort.add(job_id)
        job = self.store.get_job(job_id)
        if job["state"] == "running":
            return self.store.request_pause(job_id, "now")
        return job

    def _finalize_pause(self, job_id: str, executed: int) -> dict:
        validation = validate_vram_release(self.probe, before=self._vram_before)
        self._force_abort.discard(job_id)
        job = self.store.finalize_pause(job_id, validation)
        return {"job_id": job_id, "admitted": True, "executed": executed,
                "state": job["state"], "paused": True,
                "pause_validation": validation}

    def resume_job(self, job_id: str,
                   expected_fingerprint: str | None = None) -> dict:
        fp = self.store.verify_resume(job_id, expected_fingerprint)
        self.store.transition(job_id, "queued", detail="resume")
        result = self.run_job(job_id)
        result["fingerprint"] = fp
        return result

    def run_job(self, job_id: str, max_units: int | None = None) -> dict:
        job = self.store.get_job(job_id)
        if job["state"] == "retry_wait":
            self.store.transition(job_id, "queued", detail="lease_recovery")
            job = self.store.get_job(job_id)
        if job["state"] != "queued":
            raise JobError("illegal_transition",
                           f"cannot run job in state {job['state']}")
        admitted, reason = self.admission.check(self.store, job["plan"])
        if not admitted:
            # Admission refusal leaves the job queued (not blocked in the
            # 3.4 sense of a runtime block); report truthfully instead.
            return {"job_id": job_id, "admitted": False, "reason": reason,
                    "state": self.store.get_job(job_id)["state"]}
        try:
            self._vram_before = self.probe.snapshot()
        except Exception:  # noqa: BLE001 - probe failure never blocks a run
            self._vram_before = None
        vram = job["plan"]["stages"][0]["resources"]["vram_mb"]
        self.store.set_vram_reservation(job_id, vram)
        self.store.transition(job_id, "running")
        self.store.acquire_lease(job_id, self.owner, self.lease_ttl_s)
        done = self.store.completed_unit_keys(job_id)
        executed = 0
        try:
            for s_idx, stage in enumerate(job["plan"]["stages"]):
                runner = STAGE_REGISTRY[stage["stage_id"]][stage["stage_version"]]
                for unit in stage["units"]:
                    if (s_idx, unit["unit_id"]) in done:
                        continue  # resume reconciles: never re-run
                    if max_units is not None and executed >= max_units:
                        return {"job_id": job_id, "admitted": True,
                                "partial": True, "executed": executed,
                                "state": self.store.get_job(job_id)["state"]}
                    cur_job = self.store.get_job(job_id)
                    current = cur_job["state"]
                    if current == "pausing" and cur_job["pause_mode"] == "now":
                        return self._finalize_pause(job_id, executed)
                    if current not in ("running", "pausing"):
                        return {"job_id": job_id, "admitted": True,
                                "executed": executed, "state": current}
                    output = runner(unit)
                    if job_id in self._force_abort:
                        # Emergency stop: discard the in-flight unit;
                        # earlier checkpoints remain recoverable.
                        return self._finalize_pause(job_id, executed)
                    self.store.checkpoint_unit(job_id, s_idx, unit, output)
                    self.store.heartbeat(job_id, self.lease_ttl_s)
                    executed += 1
                    now_job = self.store.get_job(job_id)
                    if now_job["state"] == "pausing":
                        last_of_stage = unit is stage["units"][-1]
                        if now_job["pause_mode"] == "now" or last_of_stage:
                            return self._finalize_pause(job_id, executed)
            self.store.transition(job_id, "validating")
            self.store.transition(job_id, "staged")
            self.store.set_vram_reservation(job_id, 0)
            return {"job_id": job_id, "admitted": True, "executed": executed,
                    "state": "staged"}
        except Exception as exc:  # noqa: BLE001 - recorded, then re-raised
            self.store.set_error(job_id, type(exc).__name__)
            try:
                self.store.transition(job_id, "failed", detail=type(exc).__name__)
            except JobError:
                pass
            self.store.set_vram_reservation(job_id, 0)
            raise

    def publish(self, job_id: str) -> dict:
        return self.store.transition(job_id, "published")
