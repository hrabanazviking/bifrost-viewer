"""Source Watchtower: revision-aware external source scanning for Bifrost.

Roadmap slice S-010 (Phase 5 -- Source Watchtower; roadmap sections
8.2, 8.4 and 19 S-010: "source revision IDs and external scan
history"; verification = repeated scans insert no duplicate ingest).

Design:
* A durable *local SQLite orchestration DB* (WAL journaling,
  ``synchronous=FULL``), mirroring job_store.py. The DB path comes
  from ``BIFROST_WATCHTOWER_DB`` when set, else
  ``$XDG_STATE_HOME/bifrost/watchtower.sqlite3`` (falling back to
  ``~/.local/state/bifrost/watchtower.sqlite3``). No address of any
  kind is hardcoded.
* Sources have stable IDs and store canonical URLs, a config JSON
  document, schedule / pause state, pagination cursors, last
  checked / succeeded timestamps and the last error. Credentials are
  stored ONLY as a ``credentials_ref`` string; registering a source
  whose config carries an actual secret-looking value is refused
  with the stable error code ``credentials_value_refused`` and the
  value is never printed or persisted.
* ``processing_stage`` separates the three section 8.2 states:
  ``checked`` (seen by a scan, not imported), ``imported`` (a local
  version exists) and ``graph_complete`` (relationship processing
  finished). The stage only ever moves forward.
* Adapters implement the section 8.2 contract: ``discover``,
  ``list_items``, ``get_metadata``, ``fetch``, ``delta_cursor``,
  ``health``, ``test``, ``dry_run``, ``schedule``, ``pause``,
  ``resume``. Four adapters ship here: local folders (stable
  relative-path IDs, sha256/size/mtime revisions, symlink-escape
  refusal, rename detection by content hash), curated URL lists
  (ETag / If-Modified-Since conditional fetch through an injectable
  fetcher seam), and hash-only bridges to the existing blog and
  GitHub collectors' state files (their content is already placed;
  the Watchtower records revisions without re-fetching bytes).
* The scan engine classifies every listed item per section 8.4:
  ``new`` (version 1), ``updated`` (hash changed -> a new version
  row linked to the same item, with a diff summary), ``unchanged``
  (no version row, no import), ``duplicate`` (content hash already
  owned by a different item/source -> attribution recorded, no
  second import) and ``failed`` (fetch error recorded, scan
  continues). Items absent from a listing become ``removed``; local
  versions are retained, never deleted. Content hashes are computed
  over *normalized* content (CRLF -> LF, trailing whitespace per
  line stripped for UTF-8 text) so formatting-only changes are not
  false new versions (section 8.4 blog-extraction rule).
* Legacy import bridges the existing collectors' state files into
  the store exactly once: blog items group into one source per blog,
  id ``blog:<prefix>`` where ``<prefix>`` is the state key's segment
  before the first ``:``; GitHub items land in the single source
  ``github-collector``, with item external_id
  ``repo:path#content_hash`` (the placement hash: the collector's
  ``hashes`` map accumulates every version ever placed for a
  repo:path, so the path alone is not an item identity).
  Re-importing adds zero items and versions.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import sqlite3
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

SCHEMA_VERSION = 1

# Processing stages (roadmap 8.2): checked != imported != graph_complete.
STAGES = ("checked", "imported", "graph_complete")
_STAGE_RANK = {name: i for i, name in enumerate(STAGES)}
ITEM_STATUSES = ("active", "removed")
COUNT_KEYS = ("new", "updated", "unchanged", "duplicate", "failed")
# Config keys that must never carry a credential *value* (refs only).
_SECRET_KEY_PARTS = ("secret", "password", "passwd", "token", "api_key",
                     "apikey", "api-key", "credential")


class WatchtowerError(Exception):
    """Error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _Unchanged:
    """Sentinel: adapter fetch proved the stored revision is current."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "UNCHANGED"


UNCHANGED = _Unchanged()


def resolve_watchtower_db_path() -> Path:
    configured = os.environ.get("BIFROST_WATCHTOWER_DB")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost" / "watchtower.sqlite3"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def normalize_content(data: bytes) -> bytes:
    """Normalize bytes for hashing (roadmap 8.4 formatting rule).

    UTF-8 text: CRLF/CR -> LF and trailing whitespace stripped per
    line, so formatting-only edits hash identically. Non-text bytes
    are hashed raw.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).encode("utf-8")


def content_hash(data: bytes) -> str:
    return hashlib.sha256(normalize_content(data)).hexdigest()


def _text_stats(data: bytes) -> dict[str, Any]:
    stats: dict[str, Any] = {"size": len(data), "lines": None}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return stats
    stats["lines"] = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
    return stats


def _check_no_secret_values(node: Any, path: str = "config") -> None:
    """Refuse config documents carrying credential values (refs only)."""
    if isinstance(node, dict):
        for key, value in node.items():
            lowered = str(key).lower()
            if (any(part in lowered for part in _SECRET_KEY_PARTS)
                    and isinstance(value, str) and value):
                raise WatchtowerError(
                    "credentials_value_refused",
                    f"{path}.{key} appears to hold a credential value; "
                    "store only a credentials_ref for this source")
            _check_no_secret_values(value, f"{path}.{key}")
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            _check_no_secret_values(value, f"{path}[{index}]")


def _diff_summary(old_hash: str | None, new_hash: str,
                  old_rev: dict | None, new_rev: dict | None) -> str:
    parts = [f"sha256 {(old_hash or 'none')[:12]}->{new_hash[:12]}"]
    old_rev = old_rev or {}
    new_rev = new_rev or {}
    if old_rev.get("size") is not None and new_rev.get("size") is not None:
        delta = new_rev["size"] - old_rev["size"]
        parts.append(f"bytes {old_rev['size']}->{new_rev['size']} ({delta:+d})")
    if old_rev.get("lines") is not None and new_rev.get("lines") is not None:
        delta = new_rev["lines"] - old_rev["lines"]
        parts.append(f"lines {old_rev['lines']}->{new_rev['lines']} ({delta:+d})")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------
_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    canonical_url TEXT,
    config_json TEXT NOT NULL DEFAULT '{}',
    credentials_ref TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    paused INTEGER NOT NULL DEFAULT 0,
    schedule_interval_s REAL,
    cursor_json TEXT,
    last_checked_at TEXT,
    last_succeeded_at TEXT,
    last_error TEXT,
    next_scan_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL REFERENCES sources(id),
    external_id TEXT NOT NULL,
    canonical_url TEXT,
    title TEXT,
    current_version INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    revision_json TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    processing_stage TEXT NOT NULL DEFAULT 'checked',
    duplicate_of TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    UNIQUE(source_id, external_id));
CREATE TABLE IF NOT EXISTS item_versions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES source_items(id),
    version INTEGER NOT NULL,
    content_hash TEXT,
    revision_json TEXT,
    diff_summary TEXT,
    scan_id INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE(item_id, version));
CREATE TABLE IF NOT EXISTS scan_runs(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    trigger TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    counts_json TEXT NOT NULL DEFAULT '{}',
    error TEXT);
"""

_SOURCE_COLS = ("id", "kind", "label", "canonical_url", "config_json",
                "credentials_ref", "enabled", "paused",
                "schedule_interval_s", "cursor_json", "last_checked_at",
                "last_succeeded_at", "last_error", "next_scan_at",
                "created_at", "updated_at")
_ITEM_COLS = ("id", "source_id", "external_id", "canonical_url", "title",
              "current_version", "content_hash", "revision_json", "status",
              "processing_stage", "duplicate_of", "first_seen_at",
              "last_seen_at")


def _source_dict(row: sqlite3.Row) -> dict[str, Any]:
    out = {key: row[key] for key in _SOURCE_COLS}
    out["config"] = json.loads(out.pop("config_json") or "{}")
    cursor = out.pop("cursor_json")
    out["cursor"] = json.loads(cursor) if cursor else None
    out["enabled"] = bool(out["enabled"])
    out["paused"] = bool(out["paused"])
    return out


def _item_dict(row: sqlite3.Row) -> dict[str, Any]:
    out = {key: row[key] for key in _ITEM_COLS}
    revision = out.pop("revision_json")
    out["revision"] = json.loads(revision) if revision else None
    return out


class WatchtowerStore:
    """SQLite (WAL, synchronous=FULL) store for sources, items, versions."""

    def __init__(self, db_path: Path | str | None = None):
        self.db_path = (Path(db_path) if db_path is not None
                        else resolve_watchtower_db_path())
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the viewer (S-011) serves this store
        # from request threads and closes it from others; sqlite serializes
        # shared-connection access itself (threadsafety 3).
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "WatchtowerStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # --- sources ------------------------------------------------------
    def register_source(self, source_id: str, kind: str, *,
                        label: str = "", canonical_url: str | None = None,
                        config: dict | None = None,
                        credentials_ref: str | None = None,
                        enabled: bool = True,
                        schedule_interval_s: float | None = None
                        ) -> dict[str, Any]:
        config = dict(config or {})
        _check_no_secret_values(config)
        now = _now_iso()
        existing = self._conn.execute(
            "SELECT id FROM sources WHERE id=?", (source_id,)).fetchone()
        if existing:
            self._conn.execute(
                "UPDATE sources SET kind=?, label=?, canonical_url=?, "
                "config_json=?, credentials_ref=?, enabled=?, "
                "schedule_interval_s=?, updated_at=? WHERE id=?",
                (kind, label, canonical_url, json.dumps(config),
                 credentials_ref, 1 if enabled else 0, schedule_interval_s,
                 now, source_id))
        else:
            self._conn.execute(
                "INSERT INTO sources(id, kind, label, canonical_url, "
                "config_json, credentials_ref, enabled, paused, "
                "schedule_interval_s, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,0,?,?,?)",
                (source_id, kind, label, canonical_url, json.dumps(config),
                 credentials_ref, 1 if enabled else 0, schedule_interval_s,
                 now, now))
        self._conn.commit()
        return self.get_source(source_id)

    def get_source(self, source_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        if row is None:
            raise WatchtowerError("source_not_found",
                                  f"no source registered as {source_id!r}")
        return _source_dict(row)

    def find_source(self, source_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
        return _source_dict(row) if row is not None else None

    def list_sources(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM sources ORDER BY id").fetchall()
        return [_source_dict(row) for row in rows]

    def _next_scan_from(self, source: dict[str, Any],
                        base: datetime | None) -> str | None:
        interval = source.get("schedule_interval_s")
        if not interval:
            return None
        start = base or _parse_iso(source.get("last_checked_at")) or _now()
        return (start + timedelta(seconds=float(interval))).isoformat()

    def pause_source(self, source_id: str) -> dict[str, Any]:
        self.get_source(source_id)
        self._conn.execute(
            "UPDATE sources SET paused=1, next_scan_at=NULL, updated_at=? "
            "WHERE id=?", (_now_iso(), source_id))
        self._conn.commit()
        return self.get_source(source_id)

    def resume_source(self, source_id: str) -> dict[str, Any]:
        source = self.get_source(source_id)
        nxt = self._next_scan_from(source, None)
        self._conn.execute(
            "UPDATE sources SET paused=0, next_scan_at=?, updated_at=? "
            "WHERE id=?", (nxt, _now_iso(), source_id))
        self._conn.commit()
        return self.get_source(source_id)

    def set_schedule(self, source_id: str,
                     interval_s: float | None) -> dict[str, Any]:
        source = self.get_source(source_id)
        base = _parse_iso(source.get("last_checked_at")) or _now()
        nxt = None
        if interval_s:
            nxt = (base + timedelta(seconds=float(interval_s))).isoformat()
        self._conn.execute(
            "UPDATE sources SET schedule_interval_s=?, next_scan_at=?, "
            "updated_at=? WHERE id=?",
            (interval_s, nxt, _now_iso(), source_id))
        self._conn.commit()
        return self.get_source(source_id)

    def _finish_source_scan(self, source_id: str, *, checked_at: str,
                            succeeded: bool, error: str | None,
                            cursor: Any) -> None:
        source = self.get_source(source_id)
        fields = ["last_checked_at=?", "updated_at=?"]
        values: list[Any] = [checked_at, checked_at]
        if succeeded:
            fields.append("last_succeeded_at=?")
            values.append(checked_at)
            fields.append("last_error=NULL")
        elif error is not None:
            fields.append("last_error=?")
            values.append(error)
        if cursor is not None:
            fields.append("cursor_json=?")
            values.append(json.dumps(cursor))
        nxt = self._next_scan_from(source, _parse_iso(checked_at))
        fields.append("next_scan_at=?")
        values.append(nxt)
        values.append(source_id)
        self._conn.execute(
            f"UPDATE sources SET {', '.join(fields)} WHERE id=?", values)
        self._conn.commit()

    # --- items --------------------------------------------------------
    def get_item(self, source_id: str,
                 external_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM source_items WHERE source_id=? AND external_id=?",
            (source_id, external_id)).fetchone()
        return _item_dict(row) if row is not None else None

    def get_item_by_id(self, item_id: int) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM source_items WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise WatchtowerError("item_not_found", f"no item id {item_id}")
        return _item_dict(row)

    def list_items(self, source_id: str,
                   status: str | None = None) -> list[dict[str, Any]]:
        if status is None:
            rows = self._conn.execute(
                "SELECT * FROM source_items WHERE source_id=? "
                "ORDER BY external_id", (source_id,)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM source_items WHERE source_id=? AND status=? "
                "ORDER BY external_id", (source_id, status)).fetchall()
        return [_item_dict(row) for row in rows]

    def find_item_by_hash(self, source_id: str,
                          content_hash: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM source_items WHERE source_id=? AND "
            "content_hash=? AND status='active' AND duplicate_of IS NULL "
            "ORDER BY id LIMIT 1", (source_id, content_hash)).fetchone()
        return _item_dict(row) if row is not None else None

    def find_any_item_by_hash(self, content_hash: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM source_items WHERE content_hash=? AND "
            "status='active' AND duplicate_of IS NULL AND "
            "current_version>0 ORDER BY id LIMIT 1",
            (content_hash,)).fetchone()
        return _item_dict(row) if row is not None else None

    def insert_item(self, source_id: str, external_id: str, *,
                    canonical_url: str | None = None,
                    title: str | None = None,
                    content_hash: str | None = None,
                    revision: dict | None = None,
                    processing_stage: str = "checked",
                    duplicate_of: str | None = None) -> dict[str, Any]:
        now = _now_iso()
        cur = self._conn.execute(
            "INSERT INTO source_items(source_id, external_id, "
            "canonical_url, title, current_version, content_hash, "
            "revision_json, status, processing_stage, duplicate_of, "
            "first_seen_at, last_seen_at) VALUES(?,?,?,?,0,?,?,"
            "'active',?,?,?,?)",
            (source_id, external_id, canonical_url, title, content_hash,
             json.dumps(revision) if revision is not None else None,
             processing_stage, duplicate_of, now, now))
        self._conn.commit()
        return self.get_item_by_id(int(cur.lastrowid))

    def update_item(self, item_id: int, **fields: Any) -> dict[str, Any]:
        allowed = {"external_id", "canonical_url", "title",
                   "current_version", "content_hash", "status",
                   "processing_stage", "duplicate_of", "last_seen_at"}
        sets, values = [], []
        for key, value in fields.items():
            if key == "revision":
                sets.append("revision_json=?")
                values.append(json.dumps(value) if value is not None else None)
            elif key in allowed:
                sets.append(f"{key}=?")
                values.append(value)
            else:
                raise WatchtowerError("unknown_item_field",
                                      f"cannot update item field {key!r}")
        if sets:
            values.append(item_id)
            self._conn.execute(
                f"UPDATE source_items SET {', '.join(sets)} WHERE id=?",
                values)
            self._conn.commit()
        return self.get_item_by_id(item_id)

    def add_version(self, item_id: int, version: int, *,
                    content_hash: str | None,
                    revision: dict | None = None,
                    diff_summary: str | None = None,
                    scan_id: int | None = None) -> None:
        self._conn.execute(
            "INSERT INTO item_versions(item_id, version, content_hash, "
            "revision_json, diff_summary, scan_id, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (item_id, version, content_hash,
             json.dumps(revision) if revision is not None else None,
             diff_summary, scan_id, _now_iso()))
        self._conn.commit()

    def list_versions(self, item_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM item_versions WHERE item_id=? ORDER BY version",
            (item_id,)).fetchall()
        out = []
        for row in rows:
            entry = dict(row)
            revision = entry.pop("revision_json")
            entry["revision"] = json.loads(revision) if revision else None
            out.append(entry)
        return out

    def item_count(self, source_id: str | None = None) -> int:
        if source_id is None:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM source_items").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM source_items WHERE source_id=?",
                (source_id,)).fetchone()
        return int(row["n"])

    def version_count(self, source_id: str | None = None) -> int:
        if source_id is None:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM item_versions").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM item_versions v JOIN "
                "source_items i ON i.id=v.item_id WHERE i.source_id=?",
                (source_id,)).fetchone()
        return int(row["n"])

    # --- processing stages (Phase 5 exit gate feed) --------------------
    def mark_processing(self, item_ref: Any, stage: str) -> dict[str, Any]:
        if stage not in _STAGE_RANK:
            raise WatchtowerError(
                "unknown_stage",
                f"processing stage must be one of {', '.join(STAGES)}")
        if isinstance(item_ref, int):
            item = self.get_item_by_id(item_ref)
        elif isinstance(item_ref, (tuple, list)) and len(item_ref) == 2:
            found = self.get_item(str(item_ref[0]), str(item_ref[1]))
            if found is None:
                raise WatchtowerError(
                    "item_not_found",
                    f"no item {item_ref[0]!r}:{item_ref[1]!r}")
            item = found
        else:
            raise WatchtowerError(
                "bad_item_ref",
                "item_ref must be an item id or (source_id, external_id)")
        current = item["processing_stage"]
        if _STAGE_RANK[stage] < _STAGE_RANK[current]:
            raise WatchtowerError(
                "stage_regression",
                f"processing stage only moves forward: {current} -> {stage} "
                "refused")
        if stage != current:
            item = self.update_item(item["id"], processing_stage=stage)
        return item

    def pending_processing(self, source_id: str | None = None
                           ) -> dict[str, int]:
        sql = ("SELECT processing_stage AS stage, COUNT(*) AS n FROM "
               "source_items WHERE status='active'")
        params: list[Any] = []
        if source_id is not None:
            sql += " AND source_id=?"
            params.append(source_id)
        sql += " GROUP BY processing_stage"
        counts = {"checked_only": 0, "imported_pending_graph": 0,
                  "graph_complete": 0}
        total = 0
        for row in self._conn.execute(sql, params).fetchall():
            total += int(row["n"])
            if row["stage"] == "checked":
                counts["checked_only"] += int(row["n"])
            elif row["stage"] == "imported":
                counts["imported_pending_graph"] += int(row["n"])
            elif row["stage"] == "graph_complete":
                counts["graph_complete"] += int(row["n"])
        counts["total"] = total
        return counts

    # --- scan runs ------------------------------------------------------
    def start_scan(self, source_id: str, trigger: str) -> int:
        cur = self._conn.execute(
            "INSERT INTO scan_runs(source_id, trigger, started_at, status) "
            "VALUES(?,?,?,'running')", (source_id, trigger, _now_iso()))
        self._conn.commit()
        return int(cur.lastrowid)

    def finish_scan(self, scan_id: int, status: str, counts: dict,
                    error: str | None = None) -> None:
        self._conn.execute(
            "UPDATE scan_runs SET finished_at=?, status=?, counts_json=?, "
            "error=? WHERE id=?",
            (_now_iso(), status, json.dumps(counts), error, scan_id))
        self._conn.commit()

    def list_scans(self, source_id: str | None = None) -> list[dict[str, Any]]:
        if source_id is None:
            rows = self._conn.execute(
                "SELECT * FROM scan_runs ORDER BY id").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM scan_runs WHERE source_id=? ORDER BY id",
                (source_id,)).fetchall()
        out = []
        for row in rows:
            entry = dict(row)
            entry["counts"] = json.loads(entry.pop("counts_json") or "{}")
            out.append(entry)
        return out


# ---------------------------------------------------------------------------
# Adapters (roadmap 8.2 contract)
# ---------------------------------------------------------------------------
class SourceAdapter(Protocol):
    """The section 8.2 source connector contract.

    ``list_items`` returns entry dicts with ``external_id`` plus
    optional ``canonical_url``, ``title`` and ``revision`` (a dict;
    hash-only adapters put the recorded hash under ``content_hash``).
    ``fetch`` returns content bytes, ``None`` for hash-only items
    (content already placed by another collector), or the
    :data:`UNCHANGED` sentinel when a conditional request proves the
    stored revision is still current.
    """

    kind: str

    def discover(self) -> dict[str, Any]: ...
    def list_items(self) -> list[dict[str, Any]]: ...
    def get_metadata(self, external_id: str) -> dict[str, Any]: ...
    def fetch(self, item: dict[str, Any]) -> bytes | None | _Unchanged: ...
    def delta_cursor(self) -> dict[str, Any] | None: ...
    def health(self) -> dict[str, Any]: ...
    def test(self) -> dict[str, Any]: ...
    def dry_run(self) -> dict[str, Any]: ...
    def schedule(self) -> dict[str, Any] | None: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...


class _BaseAdapter:
    kind = "base"

    def __init__(self) -> None:
        self._paused = False
        self._stored_revisions: dict[str, dict[str, Any]] = {}
        self._fresh_revisions: dict[str, dict[str, Any]] = {}

    # Engine seam: hand the adapter the revisions already in the store
    # (conditional requests) and read back revisions learned by fetch.
    def set_stored_revisions(self, revisions: dict[str, dict]) -> None:
        self._stored_revisions = dict(revisions)

    def last_revision(self, external_id: str) -> dict[str, Any] | None:
        return self._fresh_revisions.get(external_id)

    def discover(self) -> dict[str, Any]:
        return {"kind": self.kind, "items": len(self.list_items())}

    def get_metadata(self, external_id: str) -> dict[str, Any]:
        for entry in self.list_items():
            if entry["external_id"] == external_id:
                return entry
        raise WatchtowerError("item_not_found",
                              f"{external_id!r} not listed by {self.kind}")

    def delta_cursor(self) -> dict[str, Any] | None:
        return None

    def health(self) -> dict[str, Any]:
        return {"ok": True, "kind": self.kind, "paused": self._paused}

    def test(self) -> dict[str, Any]:
        items = self.list_items()
        return {"ok": True, "kind": self.kind, "items": len(items)}

    def dry_run(self) -> dict[str, Any]:
        return {"kind": self.kind, "items": len(self.list_items())}

    def schedule(self) -> dict[str, Any] | None:
        return None

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False


class LocalFolderAdapter(_BaseAdapter):
    """Owner-selected local folder (roadmap 8.3).

    Stable external_id = path relative to the root. Revision =
    {sha256 of the raw bytes, size, mtime}. Symlinks resolving outside
    the root are refused (never listed, fetch raises). Rename handling
    lives in the scan engine: a new path whose content hash matches a
    vanished item in the same source is treated as a move.
    """

    kind = "local_folder"

    def __init__(self, root: str | Path, recursive: bool = True,
                 excludes: Any = ()):
        super().__init__()
        self.root = Path(root).expanduser().resolve()
        self.recursive = bool(recursive)
        self.excludes = tuple(excludes or ())

    def _excluded(self, rel: str, name: str) -> bool:
        return any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat)
                   for pat in self.excludes)

    def _paths(self) -> list[Path]:
        if not self.root.is_dir():
            raise WatchtowerError("source_root_missing",
                                  f"folder {self.root} does not exist")
        walker = self.root.rglob("*") if self.recursive else self.root.glob("*")
        found = []
        for path in walker:
            if not path.is_file():
                continue
            rel = path.relative_to(self.root).as_posix()
            if self._excluded(rel, path.name):
                continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(self.root):
                continue  # symlink escape: never listed
            found.append(path)
        return sorted(found, key=lambda p: p.relative_to(self.root).as_posix())

    def _revision_for(self, path: Path) -> dict[str, Any]:
        data = path.read_bytes()
        stat = path.stat()
        return {"sha256": hashlib.sha256(data).hexdigest(),
                "size": stat.st_size, "mtime": stat.st_mtime}

    def list_items(self) -> list[dict[str, Any]]:
        items = []
        for path in self._paths():
            rel = path.relative_to(self.root).as_posix()
            items.append({"external_id": rel, "title": path.name,
                          "revision": self._revision_for(path)})
        return items

    def fetch(self, item: dict[str, Any]) -> bytes:
        path = self.root / item["external_id"]
        resolved = path.resolve()
        if not resolved.is_relative_to(self.root):
            raise WatchtowerError(
                "symlink_escape",
                f"{item['external_id']!r} resolves outside the source root")
        return resolved.read_bytes()

    def delta_cursor(self) -> dict[str, Any] | None:
        paths = self._paths()
        if not paths:
            return {"files": 0, "max_mtime": None}
        return {"files": len(paths),
                "max_mtime": max(p.stat().st_mtime for p in paths)}

    def health(self) -> dict[str, Any]:
        return {"ok": self.root.is_dir(), "kind": self.kind,
                "root": str(self.root), "paused": self._paused}


Fetcher = Callable[[str, dict], tuple]


def _urllib_fetcher(url: str, headers: dict) -> tuple:
    """Default real HTTP fetcher for UrlListAdapter (stdlib only)."""
    request = urllib.request.Request(url, headers=dict(headers))
    try:
        with urllib.request.urlopen(request) as response:
            return (response.status, dict(response.headers.items()),
                    response.read())
    except urllib.error.HTTPError as err:  # 304 arrives as an HTTPError
        if err.code == 304:
            return 304, dict(err.headers.items() if err.headers else []), b""
        raise


class UrlListAdapter(_BaseAdapter):
    """Curated public URL list with HTTP cache validation (8.3/8.4).

    ``fetcher(url, headers) -> (status, headers, body)`` is the
    injectable network seam. Stored ETag / Last-Modified revisions are
    sent back as If-None-Match / If-Modified-Since; a 304, or a 200
    whose ETag still matches, yields UNCHANGED and the body is never
    treated as new content.
    """

    kind = "url_list"

    def __init__(self, urls: Any, fetcher: Fetcher | None = None):
        super().__init__()
        self.urls = [str(u) for u in urls]
        self.fetcher: Fetcher = fetcher or _urllib_fetcher

    def list_items(self) -> list[dict[str, Any]]:
        return [{"external_id": url, "canonical_url": url,
                 "revision": dict(self._stored_revisions.get(url, {}))}
                for url in self.urls]

    def fetch(self, item: dict[str, Any]) -> bytes | _Unchanged:
        url = item["external_id"]
        stored = self._stored_revisions.get(url, {})
        headers: dict[str, str] = {}
        if stored.get("etag"):
            headers["If-None-Match"] = str(stored["etag"])
        if stored.get("last_modified"):
            headers["If-Modified-Since"] = str(stored["last_modified"])
        status, resp_headers, body = self.fetcher(url, headers)
        resp_headers = {str(k).lower(): v for k, v in dict(resp_headers).items()}
        etag = resp_headers.get("etag")
        last_modified = resp_headers.get("last-modified")
        if status == 304:
            return UNCHANGED
        if status != 200:
            raise WatchtowerError("fetch_failed",
                                  f"HTTP {status} for {url}")
        if etag and stored.get("etag") and etag == stored["etag"]:
            return UNCHANGED
        revision: dict[str, Any] = {}
        if etag:
            revision["etag"] = etag
        if last_modified:
            revision["last_modified"] = last_modified
        if revision:
            self._fresh_revisions[url] = revision
        return body

    def delta_cursor(self) -> dict[str, Any] | None:
        return {"urls": len(self.urls)}


def _load_json_file(path: str | Path) -> dict[str, Any]:
    target = Path(path).expanduser()
    if not target.is_file():
        raise WatchtowerError("state_file_missing",
                              f"collector state file {target} not found")
    with open(target, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise WatchtowerError("state_file_invalid",
                              f"collector state file {target} is not an object")
    return data


class BlogCollectorAdapter(_BaseAdapter):
    """Bridge to the existing blog collector (hash-only, 8.1 preserve).

    Reads the collector's own state.json shape
    ``{items: {key: {file, hash, link, modified, placed_at, title}}}``
    and its reconcile report. Content is already placed by the
    collector, so ``fetch`` returns None and the recorded hash is the
    revision. ``prefix`` optionally restricts the listing to one blog
    (the state key segment before the first ``:``).
    """

    kind = "blog_collector"

    def __init__(self, state_path: str | Path,
                 report_path: str | Path | None = None,
                 prefix: str | None = None):
        super().__init__()
        self.state_path = Path(state_path).expanduser()
        self.report_path = (Path(report_path).expanduser()
                            if report_path else None)
        self.prefix = prefix

    def _state(self) -> dict[str, Any]:
        return _load_json_file(self.state_path)

    def list_items(self) -> list[dict[str, Any]]:
        items = self._state().get("items", {})
        out = []
        for key in sorted(items):
            if self.prefix and not key.startswith(self.prefix + ":"):
                continue
            record = items[key] or {}
            out.append({
                "external_id": key,
                "canonical_url": record.get("link"),
                "title": record.get("title"),
                "revision": {"content_hash": record.get("hash"),
                             "modified": record.get("modified"),
                             "file": record.get("file"),
                             "placed_at": record.get("placed_at")}})
        return out

    def fetch(self, item: dict[str, Any]) -> None:
        return None  # hash-only: the collector already placed the content

    def delta_cursor(self) -> dict[str, Any] | None:
        state = self._state()
        return {"updated": state.get("updated"),
                "items": len(state.get("items", {}))}

    def health(self) -> dict[str, Any]:
        ok = self.state_path.is_file()
        report = None
        if self.report_path and self.report_path.is_file():
            try:
                report = _load_json_file(self.report_path)
            except WatchtowerError:
                report = None
        return {"ok": ok, "kind": self.kind, "paused": self._paused,
                "report_present": report is not None,
                "report_total_placed": (report or {}).get("total_placed")}


def _github_external_id(repo: str, path: str, content_hash: str) -> str:
    """GitHub collector item identity: the placement, not the path.

    The collector's state accumulates every content hash ever placed
    for a repo:path, so ``repo:path`` alone collides across versions.
    Including the full content hash makes each recorded placement a
    unique, immutable item.
    """
    return f"{repo}:{path}#{content_hash}"


class GitHubCollectorAdapter(_BaseAdapter):
    """Bridge to the existing GitHub collector (hash-only, 8.1).

    Reads its state.json shape ``{hashes|brain_hashes: {sha256:
    {path, repo, ...}}, repos: {name: {sha, swept_at, ...}}}``.
    external_id = ``repo:path#content_hash`` (see
    ``_github_external_id``); the revision carries the recorded
    content hash plus the repo head SHA / sweep time from the repos
    map when present. Content is already placed by the collector, so
    ``fetch`` returns None.
    """

    kind = "github_collector"

    def __init__(self, state_path: str | Path,
                 report_path: str | Path | None = None):
        super().__init__()
        self.state_path = Path(state_path).expanduser()
        self.report_path = (Path(report_path).expanduser()
                            if report_path else None)

    def _state(self) -> dict[str, Any]:
        return _load_json_file(self.state_path)

    def _records(self, state: dict[str, Any]) -> dict[str, dict]:
        merged: dict[str, dict] = {}
        for key in ("brain_hashes", "hashes"):
            for sha, record in (state.get(key) or {}).items():
                merged.setdefault(sha, record or {})
        return merged

    def list_items(self) -> list[dict[str, Any]]:
        state = self._state()
        repos = state.get("repos", {}) or {}
        records = self._records(state)
        out = []
        for sha in sorted(records):
            record = records[sha]
            repo = record.get("repo") or ""
            path = record.get("path") or ""
            head = repos.get(repo, {}) or {}
            out.append({
                "external_id": _github_external_id(repo, path, sha),
                "title": f"{repo}:{path}" if repo or path else None,
                "revision": {"content_hash": sha,
                             "repo": repo, "path": path,
                             "file": record.get("file"),
                             "placed_at": record.get("placed_at"),
                             "seen_at": record.get("seen_at"),
                             "repo_head_sha": head.get("sha"),
                             "repo_swept_at": head.get("swept_at")}})
        return out

    def fetch(self, item: dict[str, Any]) -> None:
        return None  # hash-only: the collector already placed the content

    def delta_cursor(self) -> dict[str, Any] | None:
        state = self._state()
        return {"updated": state.get("updated"),
                "repos": len(state.get("repos", {}) or {}),
                "items": len(self._records(state))}

    def health(self) -> dict[str, Any]:
        return {"ok": self.state_path.is_file(), "kind": self.kind,
                "paused": self._paused}


# ---------------------------------------------------------------------------
# Scan engine (roadmap 8.4 duplicate / revision policy)
# ---------------------------------------------------------------------------
def build_adapter(source: dict[str, Any]) -> SourceAdapter:
    """Construct an adapter from a registered source's config."""
    config = source.get("config") or {}
    kind = source["kind"]
    if kind == "local_folder":
        return LocalFolderAdapter(config.get("root", ""),
                                  recursive=config.get("recursive", True),
                                  excludes=config.get("excludes", ()))
    if kind == "url_list":
        return UrlListAdapter(config.get("urls", ()))
    if kind == "blog_collector":
        return BlogCollectorAdapter(config.get("state_path", ""),
                                    config.get("report_path"),
                                    prefix=config.get("prefix"))
    if kind == "github_collector":
        return GitHubCollectorAdapter(config.get("state_path", ""),
                                      config.get("report_path"))
    raise WatchtowerError("unknown_source_kind",
                          f"no adapter factory for kind {kind!r}")


class ScanEngine:
    """Runs scans and legacy imports against a WatchtowerStore."""

    def __init__(self, store: WatchtowerStore):
        self.store = store
        self._adapters: dict[str, SourceAdapter] = {}

    def register_adapter(self, source_id: str,
                         adapter: SourceAdapter) -> None:
        self._adapters[source_id] = adapter

    def adapter_for(self, source: dict[str, Any]) -> SourceAdapter:
        return self._adapters.get(source["id"]) or build_adapter(source)

    # --- per-item classification ---------------------------------------
    def _resolve_hash(self, entry: dict[str, Any], content: Any
                      ) -> tuple[str | None, dict[str, Any], bytes | None]:
        """Return (content_hash, revision, raw_bytes_or_None)."""
        revision = dict(entry.get("revision") or {})
        if content is None:
            recorded = (revision.get("content_hash")
                        or revision.get("sha256") or revision.get("hash"))
            return recorded, revision, None
        digest = content_hash(content)
        revision.update(_text_stats(content))
        return digest, revision, content

    def _classify_dry(self, source_id: str, listed: list[dict],
                      adapter: SourceAdapter) -> tuple[dict, str | None]:
        counts = {key: 0 for key in COUNT_KEYS}
        first_error: str | None = None
        seen = {entry["external_id"] for entry in listed}
        for entry in listed:
            ext = entry["external_id"]
            item = self.store.get_item(source_id, ext)
            try:
                content = adapter.fetch(entry)
            except Exception as err:  # noqa: BLE001 - recorded, scan goes on
                counts["failed"] += 1
                first_error = first_error or str(err)
                continue
            if content is UNCHANGED:
                counts["unchanged"] += 1
                continue
            digest, _rev, _raw = self._resolve_hash(entry, content)
            if digest is None:
                counts["failed"] += 1
                first_error = first_error or f"no content hash for {ext!r}"
                continue
            if item is not None:
                counts["unchanged" if item["content_hash"] == digest
                       else "updated"] += 1
                continue
            renamed = self.store.find_item_by_hash(source_id, digest)
            if renamed is not None and renamed["external_id"] not in seen:
                counts["unchanged"] += 1
                continue
            if self.store.find_any_item_by_hash(digest) is not None:
                counts["duplicate"] += 1
                continue
            counts["new"] += 1
        return counts, first_error

    # --- scans -----------------------------------------------------------
    def scan(self, source_id: str, trigger: str = "manual") -> dict[str, Any]:
        source = self.store.get_source(source_id)
        if not source["enabled"]:
            raise WatchtowerError("source_disabled",
                                  f"source {source_id!r} is disabled")
        if source["paused"]:
            raise WatchtowerError("source_paused",
                                  f"source {source_id!r} is paused")
        adapter = self.adapter_for(source)
        stored = {}
        for item in self.store.list_items(source_id):
            if item["revision"]:
                stored[item["external_id"]] = item["revision"]
        bind = getattr(adapter, "set_stored_revisions", None)
        if bind is not None:
            bind(stored)
        scan_id = self.store.start_scan(source_id, trigger)
        counts = {key: 0 for key in COUNT_KEYS}
        first_error: str | None = None
        status = "succeeded"
        try:
            listed = adapter.list_items()
        except Exception as err:  # noqa: BLE001 - recorded on the run + source
            counts["failed"] += 1
            first_error = str(err)
            status = "failed"
            listed = None
        if listed is not None:
            seen = {entry["external_id"] for entry in listed}
            for entry in listed:
                ext = entry["external_id"]
                item = self.store.get_item(source_id, ext)
                try:
                    content = adapter.fetch(entry)
                except Exception as err:  # noqa: BLE001
                    counts["failed"] += 1
                    first_error = first_error or str(err)
                    continue
                if content is UNCHANGED:
                    counts["unchanged"] += 1
                    if item is not None:
                        self.store.update_item(item["id"],
                                               last_seen_at=_now_iso(),
                                               status="active")
                    continue
                digest, revision, _raw = self._resolve_hash(entry, content)
                fresh = None
                last_rev = getattr(adapter, "last_revision", None)
                if last_rev is not None:
                    fresh = last_rev(ext)
                if fresh:
                    revision.update(fresh)
                if digest is None:
                    counts["failed"] += 1
                    first_error = (first_error
                                   or f"no content hash for {ext!r}")
                    continue
                if item is None:
                    renamed = self.store.find_item_by_hash(source_id, digest)
                    if (renamed is not None
                            and renamed["external_id"] not in seen):
                        # A move, not a new document: same item, new path,
                        # no new version, no duplicate import (8.3/8.4).
                        self.store.update_item(
                            renamed["id"], external_id=ext,
                            canonical_url=entry.get("canonical_url"),
                            title=entry.get("title"), revision=revision,
                            last_seen_at=_now_iso(), status="active")
                        counts["unchanged"] += 1
                        continue
                    owner = self.store.find_any_item_by_hash(digest)
                    if owner is not None:
                        note = dict(revision)
                        note["duplicate_note"] = (
                            "content already imported as "
                            f"{owner['source_id']}:{owner['external_id']} "
                            f"version {owner['current_version']}; "
                            "not imported again (8.4)")
                        self.store.insert_item(
                            source_id, ext,
                            canonical_url=entry.get("canonical_url"),
                            title=entry.get("title"), content_hash=digest,
                            revision=note, processing_stage="checked",
                            duplicate_of=(f"{owner['source_id']}:"
                                          f"{owner['external_id']}"))
                        counts["duplicate"] += 1
                        continue
                    item = self.store.insert_item(
                        source_id, ext,
                        canonical_url=entry.get("canonical_url"),
                        title=entry.get("title"), content_hash=digest,
                        revision=revision, processing_stage="imported")
                    self.store.add_version(item["id"], 1,
                                           content_hash=digest,
                                           revision=revision,
                                           scan_id=scan_id)
                    self.store.update_item(item["id"], current_version=1)
                    counts["new"] += 1
                    continue
                # Existing item seen again.
                if item["content_hash"] == digest:
                    counts["unchanged"] += 1
                    self.store.update_item(item["id"], revision=revision,
                                           last_seen_at=_now_iso(),
                                           status="active")
                    continue
                versions = self.store.list_versions(item["id"])
                old_rev = versions[-1]["revision"] if versions else None
                new_version = item["current_version"] + 1
                summary = _diff_summary(item["content_hash"], digest,
                                        old_rev, revision)
                self.store.add_version(item["id"], new_version,
                                       content_hash=digest,
                                       revision=revision,
                                       diff_summary=summary,
                                       scan_id=scan_id)
                self.store.update_item(
                    item["id"], current_version=new_version,
                    content_hash=digest, revision=revision,
                    processing_stage="imported", status="active",
                    last_seen_at=_now_iso())
                counts["updated"] += 1
            # Anything stored but no longer listed is removed upstream;
            # local versions are retained, never deleted (8.4).
            for stored_item in self.store.list_items(source_id,
                                                     status="active"):
                if stored_item["external_id"] not in seen:
                    self.store.update_item(stored_item["id"],
                                           status="removed")
        if counts["failed"]:
            status = "partial" if status == "succeeded" else status
        self.store.finish_scan(scan_id, status, counts, first_error)
        cursor = None
        try:
            cursor = adapter.delta_cursor()
        except Exception:  # noqa: BLE001 - cursor is best-effort bookkeeping
            cursor = None
        self.store._finish_source_scan(
            source_id, checked_at=_now_iso(),
            succeeded=(counts["failed"] == 0 and status != "failed"),
            error=first_error, cursor=cursor)
        return {"scan_id": scan_id, "source_id": source_id,
                "status": status, "counts": counts, "error": first_error}

    def dry_run(self, source_id: str) -> dict[str, Any]:
        """Classify a scan without writing any item/version change."""
        source = self.store.get_source(source_id)
        if not source["enabled"]:
            raise WatchtowerError("source_disabled",
                                  f"source {source_id!r} is disabled")
        if source["paused"]:
            raise WatchtowerError("source_paused",
                                  f"source {source_id!r} is paused")
        adapter = self.adapter_for(source)
        stored = {}
        for item in self.store.list_items(source_id):
            if item["revision"]:
                stored[item["external_id"]] = item["revision"]
        bind = getattr(adapter, "set_stored_revisions", None)
        if bind is not None:
            bind(stored)
        scan_id = self.store.start_scan(source_id, "dry_run")
        try:
            listed = adapter.list_items()
            counts, first_error = self._classify_dry(source_id, listed,
                                                     adapter)
            status = "succeeded" if counts["failed"] == 0 else "partial"
        except Exception as err:  # noqa: BLE001
            counts = {key: 0 for key in COUNT_KEYS}
            counts["failed"] = 1
            first_error = str(err)
            status = "failed"
        self.store.finish_scan(scan_id, status, counts, first_error)
        return {"scan_id": scan_id, "source_id": source_id,
                "status": status, "counts": counts, "error": first_error,
                "dry_run": True}

    # --- legacy collector import (idempotent) ---------------------------
    def _import_entries(self, source_id: str,
                        entries: list[dict[str, Any]]) -> dict[str, int]:
        added = skipped = 0
        for entry in entries:
            ext = entry["external_id"]
            if self.store.get_item(source_id, ext) is not None:
                skipped += 1
                continue
            revision = dict(entry.get("revision") or {})
            digest = (revision.get("content_hash")
                      or revision.get("sha256") or revision.get("hash"))
            item = self.store.insert_item(
                source_id, ext, canonical_url=entry.get("canonical_url"),
                title=entry.get("title"), content_hash=digest,
                revision=revision, processing_stage="imported")
            self.store.add_version(item["id"], 1, content_hash=digest,
                                   revision=revision)
            self.store.update_item(item["id"], current_version=1)
            added += 1
        return {"items_added": added, "versions_added": added,
                "items_skipped": skipped}

    def import_blog_state(self, path: str | Path) -> dict[str, Any]:
        """Import the blog collector's state.json (idempotent).

        Source-id scheme: one source per blog, id ``blog:<prefix>``
        where ``<prefix>`` is the state key segment before the first
        ``:`` (e.g. ``blog:bookofshadows``).
        """
        state_path = Path(path).expanduser()
        adapter = BlogCollectorAdapter(state_path)
        entries = adapter.list_items()
        report_path = state_path.parent / "reconcile-report.json"
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            prefix = entry["external_id"].split(":", 1)[0]
            groups.setdefault(prefix, []).append(entry)
        totals = {"sources": 0, "items_added": 0, "versions_added": 0,
                  "items_skipped": 0}
        for prefix in sorted(groups):
            source_id = f"blog:{prefix}"
            if self.store.find_source(source_id) is None:
                self.store.register_source(
                    source_id, "blog_collector", label=f"Blog {prefix}",
                    config={"state_path": str(state_path),
                            "report_path": (str(report_path)
                                            if report_path.is_file()
                                            else None),
                            "prefix": prefix})
            result = self._import_entries(source_id, groups[prefix])
            totals["sources"] += 1
            for key in ("items_added", "versions_added", "items_skipped"):
                totals[key] += result[key]
        return totals

    def import_github_state(self, path: str | Path) -> dict[str, Any]:
        """Import the GitHub collector's state.json (idempotent).

        Source-id scheme: the single stable source ``github-collector``.
        Item external_id scheme: ``repo:path#content_hash`` (the
        placement hash), matching GitHubCollectorAdapter.list_items
        exactly, so import and scan agree.
        """
        state_path = Path(path).expanduser()
        adapter = GitHubCollectorAdapter(state_path)
        entries = adapter.list_items()
        report_path = state_path.parent / "last-report.json"
        source_id = "github-collector"
        if self.store.find_source(source_id) is None:
            self.store.register_source(
                source_id, "github_collector", label="GitHub collector",
                config={"state_path": str(state_path),
                        "report_path": (str(report_path)
                                        if report_path.is_file() else None)})
        result = self._import_entries(source_id, entries)
        return {"sources": 1, **result}


# ---------------------------------------------------------------------------
# CLI (mirrors scripts/inventory.py style; JSON on stdout)
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="watchtower",
        description="Bifrost Source Watchtower (roadmap S-010)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list-sources", help="list registered sources")
    sub.add_parser("pending", help="pending graph-processing counts")
    blog = sub.add_parser("import-blog", help="import blog state.json")
    blog.add_argument("path")
    github = sub.add_parser("import-github",
                            help="import GitHub collector state.json")
    github.add_argument("path")
    args = parser.parse_args(argv)

    store = WatchtowerStore()
    try:
        engine = ScanEngine(store)
        if args.command == "list-sources":
            payload: Any = store.list_sources()
        elif args.command == "pending":
            payload = store.pending_processing()
        elif args.command == "import-blog":
            payload = engine.import_blog_state(args.path)
        elif args.command == "import-github":
            payload = engine.import_github_state(args.path)
        else:  # pragma: no cover - argparse enforces the set
            parser.error(f"unknown command {args.command}")
    finally:
        store.close()
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
