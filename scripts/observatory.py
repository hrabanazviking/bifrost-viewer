"""Bifrost Observatory: unified cross-store timeline (S-019).

Roadmap slice S-019 (Phase 10 -- Observatory; roadmap sections 14,
16.3, 3.2/3.3, 5.4/5.5 and 19 S-019).

Design (mirrors the house style of scripts/job_store.py etc.):
* Self-contained, stdlib-only. State lives OUTSIDE the repo; every
  store path is resolved from that store's own env var / XDG rule,
  exactly as the owning module resolves it. No address is hardcoded.
* READ-ONLY: SQLite stores are opened with ``mode=ro`` URIs and
  JSONL / manifest / generation files are only read. A missing
  store is reported honestly (source status ``missing``), never
  created and never papered over with invented events.
* Every event carries one of the section 14 taxonomy labels:
  ``live``, ``historical``, ``scheduled``, ``estimated`` or
  ``simulated`` -- plus a textual summary (section 14.4: status is
  text first; colour/iconography is never the only channel).
  Real collectors NEVER emit ``simulated``; simulated entries can
  only arrive via ``extra_events`` and are excluded unless the
  caller explicitly asks for them.
* A malformed line or row in one store is skipped (and counted in
  that source's note); it never crashes the whole timeline.
* Expensive history (Skein generations, section 14 / 16.3) is
  opt-in only via :func:`graph_history`, and quiet mode takes
  precedence over a missing opt-in.
* Errors are :class:`ObservatoryError` with a stable ``.code``.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

TAXONOMY = ("live", "historical", "scheduled", "estimated", "simulated")


class ObservatoryError(Exception):
    """Error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# time helpers
# ---------------------------------------------------------------------------

def _now_dt(now: Any = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        return now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(float(now), tz=timezone.utc)


def _iso_from_epoch(ts: Any) -> str | None:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _norm_iso(value: Any) -> str | None:
    """Normalize an ISO text / epoch value to an aware ISO string."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return _iso_from_epoch(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def _parse_dt(value: Any) -> datetime | None:
    iso = _norm_iso(value)
    if iso is None:
        return None
    try:
        return datetime.fromisoformat(iso)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# path resolution (mirrors each owning module; env read at call time)
# ---------------------------------------------------------------------------

def _xdg_state() -> Path:
    return Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))


def resolve_jobs_db_path() -> Path:
    c = os.environ.get("BIFROST_JOBS_DB")
    return Path(c).expanduser() if c else _xdg_state() / "bifrost" / "jobs.sqlite3"


def resolve_watchtower_db_path() -> Path:
    c = os.environ.get("BIFROST_WATCHTOWER_DB")
    return Path(c).expanduser() if c else _xdg_state() / "bifrost" / "watchtower.sqlite3"


def resolve_longhouse_db_path() -> Path:
    c = os.environ.get("BIFROST_LONGHOUSE_DB")
    return Path(c).expanduser() if c else _xdg_state() / "bifrost" / "longhouse.sqlite3"


def resolve_federation_db_path() -> Path:
    c = os.environ.get("BIFROST_FEDERATION_DB")
    return Path(c).expanduser() if c else _xdg_state() / "bifrost" / "federation.sqlite3"


def resolve_provider_audit_path() -> Path:
    c = os.environ.get("BIFROST_PROVIDER_AUDIT")
    if c:
        return Path(c).expanduser()
    state = os.environ.get("BIFROST_PROVIDER_STATE")
    base = Path(state).expanduser() if state else _xdg_state() / "bifrost"
    return base / "provider_audit.jsonl"


def resolve_secret_audit_path() -> Path:
    c = os.environ.get("BIFROST_SECRET_AUDIT")
    if c:
        return Path(c).expanduser()
    refs = os.environ.get("BIFROST_SECRET_REFS")
    base = (Path(refs).expanduser() if refs
            else _xdg_state() / "bifrost" / "secret-refs.json")
    return base.parent / "secret-audit.jsonl"


def resolve_backup_root() -> Path:
    c = os.environ.get("BIFROST_BACKUP_ROOT")
    return Path(c).expanduser() if c else Path.home() / "ai"


def resolve_generations_root(explicit: Any = None) -> Path | None:
    """Locate a Skein generations store root, only if it exists.

    The root is the GenerationStore directory holding
    ``generations/*.json`` + ``current.json``. Candidates are
    checked for existence only -- a root is never invented.
    """
    if explicit is not None:
        return Path(explicit).expanduser()
    c = os.environ.get("BIFROST_GENERATIONS_ROOT")
    if c:
        return Path(c).expanduser()
    candidates = [
        Path.home() / "ai" / "skein-generations",
        Path.home() / "ai" / "skein-kg",
        Path(__file__).resolve().parent.parent.parent / "skein-generations",
        Path(__file__).resolve().parent.parent / "skein-generations",
    ]
    for cand in candidates:
        if (cand / "generations").is_dir():
            return cand
    return None


def _generations_dir(root: Path) -> Path | None:
    if (root / "generations").is_dir():
        return root / "generations"
    if root.is_dir() and any(root.glob("*.json")):
        return root
    return None


# ---------------------------------------------------------------------------
# event construction
# ---------------------------------------------------------------------------

def _event_id(source_store: str, raw_id: Any, type_: str, ts_iso: str) -> str:
    digest = hashlib.sha256(
        f"{source_store}|{raw_id}|{type_}|{ts_iso}".encode("utf-8")).hexdigest()
    return "obs-" + digest[:24]


def _make_event(source_store: str, raw_id: Any, type_: str, taxonomy: str,
                ts_iso: str, summary: str, detail: dict | None = None) -> dict:
    return {
        "event_id": _event_id(source_store, raw_id, type_, ts_iso),
        "source_store": source_store,
        "type": type_,
        "taxonomy": taxonomy if taxonomy in TAXONOMY else "historical",
        "timestamp": ts_iso,
        "summary": summary,
        "detail": dict(detail or {}),
    }


def _ro_connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _read_jsonl(path: Path) -> tuple[list[dict], int]:
    """Return (records, malformed_count); never raises on bad lines."""
    records, bad = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if not isinstance(rec, dict):
            bad += 1
            continue
        records.append(rec)
    return records, bad


# ---------------------------------------------------------------------------
# collectors -- each returns (events, status, note)
# ---------------------------------------------------------------------------

def _collect_jobs(path: Path, now_dt: datetime) -> tuple[list[dict], str, str]:
    events: list[dict] = []
    conn = _ro_connect(path)
    try:
        tables = _tables(conn)
        if "events" in tables:
            for row in conn.execute(
                    "SELECT event_id, job_id, type, detail, created_at "
                    "FROM events ORDER BY seq DESC LIMIT 1000"):
                ts = _iso_from_epoch(row["created_at"])
                if ts is None:
                    continue
                events.append(_make_event(
                    "jobs", row["event_id"], row["type"] or "job.event",
                    "historical", ts,
                    f"Job {row['job_id']}: {row['type']}"
                    + (f" ({row['detail']})" if row["detail"] else ""),
                    {"job_id": row["job_id"], "detail": row["detail"]}))
        if "jobs" in tables:
            for row in conn.execute(
                    "SELECT job_id, state, lane, created_at, updated_at FROM jobs"):
                state = row["state"]
                ts = _iso_from_epoch(row["updated_at"]) or _iso_from_epoch(row["created_at"])
                if ts is None:
                    continue
                if state == "running":
                    events.append(_make_event(
                        "jobs", f"{row['job_id']}:live", "job.live", "live", ts,
                        f"Job {row['job_id']} is running now (lane {row['lane']})",
                        {"job_id": row["job_id"], "state": state, "lane": row["lane"]}))
                elif state in ("queued", "planned", "awaiting_approval"):
                    events.append(_make_event(
                        "jobs", f"{row['job_id']}:scheduled", "job.scheduled",
                        "scheduled", ts,
                        f"Job {row['job_id']} is {state} (lane {row['lane']})",
                        {"job_id": row["job_id"], "state": state, "lane": row["lane"]}))
    finally:
        conn.close()
    return events, ("ok" if events else "empty"), ""


def _collect_watchtower(path: Path, now_dt: datetime) -> tuple[list[dict], str, str]:
    events: list[dict] = []
    conn = _ro_connect(path)
    try:
        tables = _tables(conn)
        if "scan_runs" in tables:
            for row in conn.execute(
                    "SELECT id, source_id, trigger, started_at, finished_at, "
                    "status, error FROM scan_runs ORDER BY id DESC LIMIT 1000"):
                ts = _norm_iso(row["finished_at"]) or _norm_iso(row["started_at"])
                if ts is None:
                    continue
                tax = "live" if row["status"] == "running" else "historical"
                events.append(_make_event(
                    "watchtower", f"scan:{row['id']}", "source.scan", tax, ts,
                    f"Watchtower scan of {row['source_id']} {row['status']} "
                    f"(trigger {row['trigger']})",
                    {"source_id": row["source_id"], "status": row["status"],
                     "trigger": row["trigger"], "error": row["error"]}))
        if "sources" in tables:
            for row in conn.execute(
                    "SELECT id, label, next_scan_at FROM sources"):
                nxt = _parse_dt(row["next_scan_at"])
                if nxt is not None and nxt > now_dt:
                    events.append(_make_event(
                        "watchtower", f"source:{row['id']}:next", "source.scan.scheduled",
                        "scheduled", nxt.isoformat(),
                        f"Watchtower source {row['id']} is scheduled to scan "
                        f"at {row['next_scan_at']}",
                        {"source_id": row["id"], "next_scan_at": row["next_scan_at"]}))
    finally:
        conn.close()
    return events, ("ok" if events else "empty"), ""


def _collect_provider_audit(path: Path, now_dt: datetime) -> tuple[list[dict], str, str]:
    records, bad = _read_jsonl(path)
    events = []
    for idx, rec in enumerate(records):
        ts = _norm_iso(rec.get("ts"))
        if ts is None:
            continue
        raw_id = rec.get("request_id") or rec.get("id") or f"line:{idx}:{rec.get('ts')}"
        bits = [str(rec[k]) for k in ("provider", "model") if rec.get(k)]
        outcome = rec.get("outcome") or rec.get("status") or rec.get("event") or "attempt"
        events.append(_make_event(
            "provider_audit", raw_id, "provider.audit", "historical", ts,
            "Provider call " + (" ".join(bits) + " " if bits else "") + str(outcome),
            {k: rec.get(k) for k in ("provider", "model", "job_id", "request_id",
                                      "outcome", "status") if k in rec}))
    note = f"skipped {bad} malformed line(s)" if bad else ""
    return events, ("ok" if events else "empty"), note


def _collect_secret_audit(path: Path, now_dt: datetime) -> tuple[list[dict], str, str]:
    records, bad = _read_jsonl(path)
    events = []
    for idx, rec in enumerate(records):
        ts = _norm_iso(rec.get("timestamp") or rec.get("ts"))
        if ts is None:
            continue
        cap = rec.get("capability_id") or rec.get("capability") or "unknown"
        raw_id = f"{cap}:{ts}:{rec.get('actor')}:{idx}"
        events.append(_make_event(
            "secret_audit", raw_id, "secret.audit", "historical", ts,
            f"Secret capability {cap} used by {rec.get('actor') or 'unknown actor'}: "
            f"{rec.get('outcome') or 'recorded'}",
            {k: rec.get(k) for k in ("capability_id", "capability", "actor",
                                      "outcome", "detail") if k in rec}))
    note = f"skipped {bad} malformed line(s)" if bad else ""
    return events, ("ok" if events else "empty"), note


def _collect_federation(path: Path, now_dt: datetime) -> tuple[list[dict], str, str]:
    events: list[dict] = []
    conn = _ro_connect(path)
    try:
        tables = _tables(conn)
        if "fed_audit" in tables:
            for row in conn.execute(
                    "SELECT id, key_id, actor, method, outcome, code, created_at "
                    "FROM fed_audit ORDER BY id DESC LIMIT 1000"):
                ts = _norm_iso(row["created_at"])
                if ts is None:
                    continue
                events.append(_make_event(
                    "federation", f"audit:{row['id']}", "federation.audit",
                    "historical", ts,
                    f"Federation {row['method'] or 'call'} by "
                    f"{row['actor'] or 'unknown actor'}: {row['outcome']}",
                    {"key_id": row["key_id"], "actor": row["actor"],
                     "method": row["method"], "outcome": row["outcome"],
                     "code": row["code"]}))
        if "fed_events" in tables:
            for row in conn.execute(
                    "SELECT seq, event_id, kind, created_at FROM fed_events "
                    "ORDER BY seq DESC LIMIT 1000"):
                ts = _norm_iso(row["created_at"])
                if ts is None:
                    continue
                events.append(_make_event(
                    "federation", row["event_id"] or f"seq:{row['seq']}",
                    "federation.event", "historical", ts,
                    f"Federation event {row['kind']}",
                    {"kind": row["kind"], "seq": row["seq"]}))
    finally:
        conn.close()
    return events, ("ok" if events else "empty"), ""


def _collect_longhouse(path: Path, now_dt: datetime) -> tuple[list[dict], str, str]:
    events: list[dict] = []
    conn = _ro_connect(path)
    try:
        tables = _tables(conn)
        if "lh_status_events" in tables:
            for row in conn.execute(
                    "SELECT id, entity_kind, entity_id, project_id, actor, "
                    "timestamp, source FROM lh_status_events "
                    "ORDER BY timestamp DESC LIMIT 1000"):
                ts = _norm_iso(row["timestamp"])
                if ts is None:
                    continue
                events.append(_make_event(
                    "longhouse", row["id"], "longhouse.status", "historical", ts,
                    f"Longhouse {row['entity_kind']} {row['entity_id']} status "
                    f"event by {row['actor'] or 'unknown actor'}",
                    {"entity_kind": row["entity_kind"], "entity_id": row["entity_id"],
                     "project_id": row["project_id"], "actor": row["actor"],
                     "source": row["source"]}))
        if "lh_milestones" in tables:
            for row in conn.execute(
                    "SELECT id, project_id, title, due_at, status FROM lh_milestones"):
                due = _parse_dt(row["due_at"])
                if due is not None and due > now_dt and row["status"] != "completed":
                    events.append(_make_event(
                        "longhouse", f"milestone:{row['id']}", "longhouse.milestone.due",
                        "scheduled", due.isoformat(),
                        f"Longhouse milestone '{row['title']}' is due at "
                        f"{row['due_at']} (status {row['status']})",
                        {"milestone_id": row["id"], "project_id": row["project_id"],
                         "title": row["title"], "status": row["status"]}))
    finally:
        conn.close()
    return events, ("ok" if events else "empty"), ""


def _collect_backups(root: Path, now_dt: datetime) -> tuple[list[dict], str, str]:
    if not root.is_dir():
        return [], "missing", f"backup root {root} does not exist"
    events, bad = [], 0
    vault_dirs = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and (child / "MANIFEST.json").is_file():
            vault_dirs.append(child)
    for vault in vault_dirs:
        try:
            manifest = json.loads((vault / "MANIFEST.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bad += 1
            continue
        ts = _norm_iso(manifest.get("created_at"))
        if ts is None:
            bad += 1
            continue
        artifacts = manifest.get("artifacts") or []
        events.append(_make_event(
            "backups", vault.name, "backup.created", "historical", ts,
            f"Backup vault {vault.name} created "
            f"(scope {manifest.get('scope') or 'unknown'}, "
            f"{len(artifacts)} artifact(s))",
            {"vault": vault.name, "scope": manifest.get("scope"),
             "artifacts": len(artifacts), "facts": manifest.get("facts") or {}}))
    note = f"skipped {bad} malformed manifest(s)" if bad else ""
    return events, ("ok" if events else "empty"), note


def _generation_records(root: Path) -> list[dict]:
    gen_dir = _generations_dir(root)
    if gen_dir is None:
        return []
    records = []
    for path in sorted(gen_dir.glob("*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("id"):
            records.append(rec)
    return records


def _collect_generations(root: Path | None, now_dt: datetime) -> tuple[list[dict], str, str]:
    if root is None:
        return [], "missing", "no generations store found on disk"
    if not root.is_dir():
        return [], "missing", f"generations root {root} does not exist"
    if _generations_dir(root) is None:
        return [], "missing", f"no generations directory under {root}"
    events = []
    for rec in _generation_records(root):
        detail = {"generation_id": rec.get("id"), "status": rec.get("status"),
                  "parent": rec.get("parent"), "validated": rec.get("validated"),
                  "snapshot_hash": rec.get("snapshot_hash")}
        created = _norm_iso(rec.get("created_at"))
        if created:
            events.append(_make_event(
                "generations", f"{rec['id']}:staged", "graph.staged",
                "historical", created,
                f"Graph generation {rec['id']} staged "
                f"(status {rec.get('status') or 'unknown'})", detail))
        published = _norm_iso(rec.get("published_at"))
        if published:
            events.append(_make_event(
                "generations", f"{rec['id']}:published", "graph.published",
                "historical", published,
                f"Graph generation {rec['id']} published", detail))
    return events, ("ok" if events else "empty"), ""


# ---------------------------------------------------------------------------
# unified timeline
# ---------------------------------------------------------------------------

def _run_collector(name: str, path: Path | None,
                     fn: Callable) -> tuple[list[dict], dict]:
    if path is None:
        return [], {"source_store": name, "status": "missing", "count": 0,
                    "note": "store not found on disk"}
    if isinstance(path, Path) and not path.exists() and name != "backups":
        return [], {"source_store": name, "status": "missing", "count": 0,
                    "note": f"{path} does not exist"}
    try:
        events, status, note = fn(path)
    except Exception as exc:  # one bad store never sinks the timeline
        return [], {"source_store": name, "status": "error", "count": 0,
                    "note": f"{type(exc).__name__}: {exc}"[:200]}
    return events, {"source_store": name, "status": status,
                    "count": len(events), "note": note or ""}


def collect_timeline(*, jobs_db: Any = None, watchtower_db: Any = None,
                     longhouse_db: Any = None, federation_db: Any = None,
                     provider_audit_path: Any = None,
                     secret_audit_path: Any = None, backup_root: Any = None,
                     generations_root: Any = None, limit: int = 200,
                     taxonomy: str | None = None,
                     include_simulated: bool = False,
                     extra_events: Iterable[dict] = (), now: Any = None) -> dict:
    """Collect a unified, read-only timeline across every store.

    Each store path may be overridden (tests); otherwise the owning
    module's env/XDG resolution is used. Missing stores report
    status ``missing`` with count 0 -- no events are invented.
    """
    if taxonomy is not None and taxonomy not in TAXONOMY:
        raise ObservatoryError("unknown_taxonomy",
                               f"unknown taxonomy label: {taxonomy!r}")
    now_dt = _now_dt(now)
    jobs_p = Path(jobs_db).expanduser() if jobs_db is not None else resolve_jobs_db_path()
    wt_p = Path(watchtower_db).expanduser() if watchtower_db is not None else resolve_watchtower_db_path()
    lh_p = Path(longhouse_db).expanduser() if longhouse_db is not None else resolve_longhouse_db_path()
    fed_p = Path(federation_db).expanduser() if federation_db is not None else resolve_federation_db_path()
    prov_p = Path(provider_audit_path).expanduser() if provider_audit_path is not None else resolve_provider_audit_path()
    sec_p = Path(secret_audit_path).expanduser() if secret_audit_path is not None else resolve_secret_audit_path()
    bak_p = Path(backup_root).expanduser() if backup_root is not None else resolve_backup_root()
    gen_root = resolve_generations_root(generations_root)

    all_events: list[dict] = []
    sources: list[dict] = []
    for name, path, fn in (
            ("jobs", jobs_p, lambda p: _collect_jobs(p, now_dt)),
            ("watchtower", wt_p, lambda p: _collect_watchtower(p, now_dt)),
            ("provider_audit", prov_p, lambda p: _collect_provider_audit(p, now_dt)),
            ("secret_audit", sec_p, lambda p: _collect_secret_audit(p, now_dt)),
            ("federation", fed_p, lambda p: _collect_federation(p, now_dt)),
            ("longhouse", lh_p, lambda p: _collect_longhouse(p, now_dt)),
            ("backups", bak_p, lambda p: _collect_backups(p, now_dt)),
            ("generations", gen_root, lambda p: _collect_generations(p, now_dt))):
        events, info = _run_collector(name, path, fn)
        all_events.extend(events)
        sources.append(info)

    extra = list(extra_events or ())
    if extra:
        kept, sim_count = [], 0
        for idx, entry in enumerate(extra):
            if not isinstance(entry, dict):
                continue
            forced_sim = bool(entry.get("simulated")) or entry.get("taxonomy") == "simulated"
            tax = "simulated" if forced_sim else (entry.get("taxonomy") or "historical")
            if tax not in TAXONOMY:
                tax = "historical"
            ts = _norm_iso(entry.get("timestamp")) or now_dt.isoformat()
            ev = _make_event(str(entry.get("source_store") or "extra"),
                             entry.get("id") or entry.get("event_id") or f"extra:{idx}",
                             str(entry.get("type") or "extra.event"), tax, ts,
                             str(entry.get("summary") or "Extra event"),
                             entry.get("detail") if isinstance(entry.get("detail"), dict) else {})
            if tax == "simulated":
                sim_count += 1
                if not include_simulated:
                    continue
            kept.append(ev)
        all_events.extend(kept)
        sources.append({"source_store": "extra", "status": "ok" if kept else "empty",
                        "count": len(kept),
                        "note": (f"{sim_count} simulated entr(ies) "
                                 + ("included" if include_simulated else "excluded"))
                        if sim_count else ""})

    # Simulated events from real collectors do not exist by
    # construction; belt-and-braces: drop any simulated not asked for.
    if not include_simulated:
        all_events = [e for e in all_events if e["taxonomy"] != "simulated"]
    if taxonomy is not None:
        all_events = [e for e in all_events if e["taxonomy"] == taxonomy]

    seen: set[str] = set()
    deduped: list[dict] = []
    for ev in all_events:
        if ev["event_id"] in seen:
            continue
        seen.add(ev["event_id"])
        deduped.append(ev)
    deduped.sort(key=lambda e: _parse_dt(e["timestamp"]) or datetime.min.replace(tzinfo=timezone.utc),
                 reverse=True)
    limit = max(1, int(limit))
    trimmed = deduped[:limit]
    counts = {label: 0 for label in TAXONOMY}
    for ev in trimmed:
        counts[ev["taxonomy"]] += 1
    return {"events": trimmed, "sources": sources,
            "generated_at": now_dt.isoformat(), "taxonomy_counts": counts}


# ---------------------------------------------------------------------------
# cache (stale-on-error)
# ---------------------------------------------------------------------------

class TimelineCache:
    """TTL cache; on builder failure serves the last good payload
    flagged stale instead of failing the dashboard."""

    def __init__(self, ttl_s: float = 30.0):
        self.ttl_s = float(ttl_s)
        self._payload: dict | None = None
        self._built_at: float = 0.0

    def get(self, builder: Callable[[], dict]) -> tuple[dict, bool]:
        now_mono = time.monotonic()
        if self._payload is not None and (now_mono - self._built_at) < self.ttl_s:
            return self._payload, False
        try:
            payload = builder()
        except Exception:
            if self._payload is not None:
                return self._payload, True
            raise
        self._payload = payload
        self._built_at = now_mono
        return payload, False

    def clear(self) -> None:
        self._payload = None
        self._built_at = 0.0


_CACHE = TimelineCache(ttl_s=30)


def cached_timeline(**kwargs: Any) -> tuple[dict, bool]:
    """Module-level cached timeline: returns (payload, stale)."""
    return _CACHE.get(lambda: collect_timeline(**kwargs))


# ---------------------------------------------------------------------------
# quiet mode + expensive graph history (opt-in)
# ---------------------------------------------------------------------------

def _jobs_quiet_active(jobs_p: Path, now: Any = None) -> bool:
    """Read quiet_state read-only; mirrors JobStore._quiet_active."""
    if not jobs_p.exists():
        return False
    try:
        conn = _ro_connect(jobs_p)
        try:
            if "quiet_state" not in _tables(conn):
                return False
            row = conn.execute("SELECT * FROM quiet_state WHERE id=1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    if row is None or not row["enabled"]:
        return False
    start, end = row["window_start"], row["window_end"]
    if not start or not end:
        return True
    cur = datetime.fromtimestamp(
        _now_dt(now).timestamp()).strftime("%H:%M")
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end


def graph_history(*, opt_in: bool = False, generations_root: Any = None,
                  jobs_db: Any = None, now: Any = None) -> dict:
    """Expensive Skein generation history -- opt-in only.

    Refusals: quiet mode (when the jobs store says quiet is active)
    takes precedence over the opt-in refusal, so the caller learns
    the real reason history is being withheld.
    """
    jobs_p = Path(jobs_db).expanduser() if jobs_db is not None else resolve_jobs_db_path()
    if not opt_in:
        if _jobs_quiet_active(jobs_p, now=now):
            raise ObservatoryError(
                "quiet_mode",
                "quiet mode is active; graph history is withheld until "
                "quiet ends or the owner opts in explicitly")
        raise ObservatoryError(
            "opt_in_required",
            "graph history is expensive; pass opt_in=True to load it")
    root = resolve_generations_root(generations_root)
    if root is None or not root.is_dir() or _generations_dir(root) is None:
        return {"generations": [], "count": 0, "taxonomy": "historical",
                "current": None, "note": "generations store missing on disk"}
    metas = []
    for rec in _generation_records(root):
        metas.append({"id": rec.get("id"), "parent": rec.get("parent"),
                      "status": rec.get("status"),
                      "created_at": rec.get("created_at"),
                      "published_at": rec.get("published_at"),
                      "validated": rec.get("validated"),
                      "snapshot_hash": rec.get("snapshot_hash"),
                      "taxonomy": "historical"})
    metas.sort(key=lambda m: _parse_dt(m.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc))
    current = None
    pointer = root / "current.json"
    if pointer.is_file():
        try:
            current = json.loads(pointer.read_text(encoding="utf-8")).get("generation_id")
        except (OSError, ValueError):
            current = None
    return {"generations": metas, "count": len(metas),
            "taxonomy": "historical", "current": current, "note": ""}


# ---------------------------------------------------------------------------
# declarative DAG builder (roadmap 3.2/3.3)
# ---------------------------------------------------------------------------

DAG_FIELDS = {"name", "version", "stages"}
STAGE_NODE_FIELDS = {"id", "stage_id", "stage_version", "depends_on", "options"}
OPTION_FIELDS = {"retry_class", "quiet_eligible", "resources", "preconditions"}
RESOURCE_FIELDS = {"cpu", "ram_mb", "vram_mb"}
RETRY_CLASSES = {"none", "transient", "bounded"}


def _default_registry() -> dict:
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "job_store", Path(__file__).resolve().parent / "job_store.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.STAGE_REGISTRY


def validate_dag(defn: Any, registry: dict | None = None) -> dict:
    """Validate a declarative DAG strictly; return it normalized
    with stages in topological order. Nothing is executed."""
    if not isinstance(defn, dict):
        raise ObservatoryError("invalid_dag", "DAG definition must be an object")
    unknown = set(defn) - DAG_FIELDS
    if unknown:
        raise ObservatoryError("unknown_field", f"unknown DAG field(s): {sorted(unknown)}")
    name = defn.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ObservatoryError("invalid_dag", "DAG needs a non-empty name")
    version = str(defn.get("version") or "1")
    stages = defn.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ObservatoryError("empty_stages", "DAG needs a non-empty stages list")
    reg = registry if registry is not None else _default_registry()
    nodes: dict[str, dict] = {}
    order_in: list[str] = []
    for idx, node in enumerate(stages):
        if not isinstance(node, dict):
            raise ObservatoryError("invalid_dag", f"stage {idx} must be an object")
        unknown = set(node) - STAGE_NODE_FIELDS
        if unknown:
            raise ObservatoryError("unknown_field",
                                   f"unknown stage field(s): {sorted(unknown)}")
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id.strip():
            raise ObservatoryError("invalid_dag", f"stage {idx} needs a non-empty id")
        if node_id in nodes:
            raise ObservatoryError("duplicate_node", f"duplicate stage node id: {node_id!r}")
        stage_id = node.get("stage_id")
        stage_version = str(node.get("stage_version") or "")
        if stage_id not in reg or stage_version not in reg.get(stage_id, {}):
            raise ObservatoryError(
                "unknown_stage_version",
                f"unknown stage/version: {stage_id!r} v{stage_version!r}")
        depends = node.get("depends_on") or []
        if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
            raise ObservatoryError("invalid_dag",
                                   f"stage {node_id}: depends_on must be a list of ids")
        if node_id in depends:
            raise ObservatoryError("dependency_cycle",
                                   f"stage {node_id} depends on itself")
        options = node.get("options") or {}
        if not isinstance(options, dict):
            raise ObservatoryError("invalid_dag", f"stage {node_id}: options must be an object")
        unknown_opt = set(options) - OPTION_FIELDS
        if unknown_opt:
            raise ObservatoryError("unknown_field",
                                   f"unknown option field(s): {sorted(unknown_opt)}")
        retry_class = options.get("retry_class", "bounded")
        if retry_class not in RETRY_CLASSES:
            raise ObservatoryError("invalid_retry_class",
                                   f"bad retry_class: {retry_class!r}")
        resources = options.get("resources") or {}
        if not isinstance(resources, dict) or set(resources) - RESOURCE_FIELDS:
            raise ObservatoryError("unknown_field", "unknown resource field(s)")
        try:
            res = {"cpu": float(resources.get("cpu", 1)),
                   "ram_mb": int(resources.get("ram_mb", 256)),
                   "vram_mb": int(resources.get("vram_mb", 0))}
        except (TypeError, ValueError):
            raise ObservatoryError("invalid_dag",
                                   f"stage {node_id}: resource values must be numeric") from None
        preconditions = options.get("preconditions") or []
        if not isinstance(preconditions, list):
            raise ObservatoryError("invalid_dag",
                                   f"stage {node_id}: preconditions must be a list")
        nodes[node_id] = {
            "id": node_id, "stage_id": stage_id, "stage_version": stage_version,
            "depends_on": list(depends),
            "options": {"retry_class": retry_class,
                        "quiet_eligible": bool(options.get("quiet_eligible", True)),
                        "resources": res, "preconditions": list(preconditions)}}
        order_in.append(node_id)
    for node_id, node in nodes.items():
        for dep in node["depends_on"]:
            if dep not in nodes:
                raise ObservatoryError(
                    "unknown_dependency",
                    f"stage {node_id} depends on unknown node {dep!r}")
    # Kahn topological sort, stable in declaration order.
    indegree = {nid: len(n["depends_on"]) for nid, n in nodes.items()}
    dependents: dict[str, list[str]] = {nid: [] for nid in nodes}
    for nid, node in nodes.items():
        for dep in node["depends_on"]:
            dependents[dep].append(nid)
    ready = [nid for nid in order_in if indegree[nid] == 0]
    topo: list[str] = []
    while ready:
        nid = ready.pop(0)
        topo.append(nid)
        for child in dependents[nid]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    if len(topo) != len(nodes):
        raise ObservatoryError("dependency_cycle", "stage dependencies contain a cycle")
    return {"name": name, "version": version,
            "stages": [nodes[nid] for nid in topo]}


def dry_run_plan(defn: Any, registry: dict | None = None) -> dict:
    """Pure dry run: validate + order + estimate. Executes nothing."""
    norm = validate_dag(defn, registry=registry)
    est = {"cpu": 0.0, "ram_mb": 0, "vram_mb": 0}
    for stage in norm["stages"]:
        res = stage["options"]["resources"]
        est["cpu"] += res["cpu"]
        est["ram_mb"] += res["ram_mb"]
        est["vram_mb"] += res["vram_mb"]
    return {"name": norm["name"], "version": norm["version"],
            "order": [s["id"] for s in norm["stages"]],
            "stages": norm["stages"], "stage_count": len(norm["stages"]),
            "estimated": est, "executes": False,
            "note": "dry run only -- the plan was validated and ordered; "
                    "nothing was executed"}


# ---------------------------------------------------------------------------
# quality modes (roadmap 5.5)
# ---------------------------------------------------------------------------

QUALITY_PROFILES_VERSION = "1"
QUALITY_PROFILES: dict[str, dict] = {
    "fast": {"name": "fast", "version": QUALITY_PROFILES_VERSION,
             "model_calls_per_document": 1, "coverage": "headings-and-lead",
             "section_passes": 1, "claim_attribution": False,
             "entity_resolution": "exact-match",
             "description": "Single quick pass for triage; no claim attribution."},
    "balanced": {"name": "balanced", "version": QUALITY_PROFILES_VERSION,
                 "model_calls_per_document": 3, "coverage": "full-document",
                 "section_passes": 2, "claim_attribution": True,
                 "entity_resolution": "normalized",
                 "description": "Default depth: full coverage with claim attribution."},
    "deep": {"name": "deep", "version": QUALITY_PROFILES_VERSION,
             "model_calls_per_document": 6, "coverage": "full-plus-cross-references",
             "section_passes": 3, "claim_attribution": True,
             "entity_resolution": "resolved",
             "description": "Deep pass with cross-reference checks and resolved entities."},
    "research": {"name": "research", "version": QUALITY_PROFILES_VERSION,
                 "model_calls_per_document": 12, "coverage": "exhaustive",
                 "section_passes": 4, "claim_attribution": True,
                 "entity_resolution": "resolved-and-corroborated",
                 "description": "Research grade: exhaustive coverage, corroborated entities."},
}


def resolve_quality_profile(name: str, version: str | None = None,
                            document_id: Any = None,
                            override: Any = None) -> dict:
    """Resolve a quality profile deterministically.

    ``override`` (a profile name, or ``{"profile": name}``) applies
    per-document; the returned record IS the recorded override --
    it carries the document id, whether an override was applied and
    when it was recorded. Pure function: no DB is touched.
    """
    if version is not None and str(version) != QUALITY_PROFILES_VERSION:
        raise ObservatoryError(
            "unknown_quality_profile",
            f"unknown quality profiles version: {version!r}")
    effective = name
    applied = False
    if override is not None:
        if isinstance(override, str):
            effective = override
        elif isinstance(override, dict):
            effective = override.get("profile") or override.get("name") or name
        else:
            raise ObservatoryError("unknown_quality_profile",
                                   "override must be a profile name or {profile: name}")
        applied = effective != name
    profile = QUALITY_PROFILES.get(str(effective))
    if profile is None:
        raise ObservatoryError("unknown_quality_profile",
                               f"unknown quality profile: {effective!r}")
    return {**profile, "document_id": document_id,
            "override_applied": applied,
            "recorded_at": datetime.now(timezone.utc).isoformat()}


# ---------------------------------------------------------------------------
# claims (roadmap 5.4)
# ---------------------------------------------------------------------------

SKEIN_EDGE_HONESTY = ("Existing Skein edges are heuristic candidate "
                      "relationships, not verified facts.")
CLAIM_FIELDS = {"proposition", "polarity", "timestamp", "attribution",
                "tags", "provenance"}
POLARITIES = {"asserted", "denied", "suspected", "quoted"}
TAGS = {"quotation", "denial", "suspicion"}


def validate_claim(claim: Any) -> dict:
    """Validate a claim strictly and label it honestly.

    A validated claim is still only an *unverified candidate* --
    validation checks shape, never truth (section 5.4).
    """
    if not isinstance(claim, dict):
        raise ObservatoryError("invalid_claim", "claim must be an object")
    unknown = set(claim) - CLAIM_FIELDS
    if unknown:
        raise ObservatoryError("unknown_field",
                               f"unknown claim field(s): {sorted(unknown)}")
    proposition = claim.get("proposition")
    if not isinstance(proposition, str) or not proposition.strip():
        raise ObservatoryError("invalid_claim", "proposition must be a non-empty string")
    polarity = claim.get("polarity")
    if polarity not in POLARITIES:
        raise ObservatoryError("invalid_polarity",
                               f"polarity must be one of {sorted(POLARITIES)}")
    timestamp = claim.get("timestamp")
    if timestamp is None or (isinstance(timestamp, str) and not timestamp.strip()):
        raise ObservatoryError("invalid_claim", "timestamp is required")
    attribution = claim.get("attribution")
    if attribution is None or (isinstance(attribution, str) and not attribution.strip()):
        raise ObservatoryError("invalid_claim", "attribution is required")
    tags = claim.get("tags") or []
    if isinstance(tags, (str, bytes)) or not isinstance(tags, (list, tuple, set)):
        raise ObservatoryError("invalid_tags", "tags must be a list")
    bad_tags = set(tags) - TAGS
    if bad_tags:
        raise ObservatoryError("invalid_tags",
                               f"unknown claim tag(s): {sorted(bad_tags)}")
    provenance = claim.get("provenance")
    if (not isinstance(provenance, dict)
            or not str(provenance.get("source_id") or "").strip()):
        raise ObservatoryError(
            "invalid_provenance",
            "provenance must be an object with at least a source_id")
    return {"proposition": proposition, "polarity": polarity,
            "timestamp": timestamp, "attribution": attribution,
            "tags": sorted(set(tags)), "provenance": dict(provenance),
            "verification_status": "unverified_candidate",
            "honesty": SKEIN_EDGE_HONESTY}
