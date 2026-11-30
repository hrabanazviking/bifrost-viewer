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


# --- executor -----------------------------------------------------------------
class JobExecutor:
    """In-process executor: heartbeats, checkpoints after each unit."""
    def __init__(self, store: JobStore, admission: AdmissionController | None = None,
                 owner: str | None = None, lease_ttl_s: float = 30.0):
        self.store = store
        self.admission = admission or AdmissionController()
        self.owner = owner or f"worker-{uuid.uuid4().hex[:8]}"
        self.lease_ttl_s = lease_ttl_s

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
                    current = self.store.get_job(job_id)["state"]
                    if current != "running":
                        return {"job_id": job_id, "admitted": True,
                                "executed": executed, "state": current}
                    output = runner(unit)
                    self.store.checkpoint_unit(job_id, s_idx, unit, output)
                    self.store.heartbeat(job_id, self.lease_ttl_s)
                    executed += 1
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
