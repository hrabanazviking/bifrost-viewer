"""Bifrost Google export/sync conflict prototype (S-015).

Roadmap slice S-015 (Phase 7 -- Google Docs/Drive bridge; roadmap
sections 10.2, 10.4, 18 Phase 7 and 19 S-015; verification = **no
silent overwrite**).

Builds on the S-014 bridge (scripts/google_bridge.py): same transport,
same token store, same SQLite state-dir pattern. This module adds:

* A durable sync mapping store (roadmap section 10.4) in the SAME
  SQLite database as the S-014 store (additive tables only):
  ``sync_mappings`` with connection_id, provider_file_id,
  folder_membership, mime_type, remote_revision, local_document_id,
  local_version_id, content_hash, direction, last_sync, result and
  conflict_state, plus ``sync_state`` (per-connection change-feed
  cursor) and ``sync_backups`` (pre-sync snapshots; backups are never
  deleted by any code path here).
* Export of a local workspace draft revision to Drive
  (files.create / files.update media uploads). Destructive overwrite
  is NEVER the default: behaviors are ``skip`` (default), ``rename``
  and ``conflict_copy`` (both create a "name (conflict YYYY-MM-DD)"
  copy instead of touching the mapped file) and ``new_revision``
  (explicit opt-in only). Every update is guarded by
  writeControl.requiredRevisionId semantics: the remote file's
  current revision is fetched first and must equal the mapping's
  stored remote_revision, and the guard is also sent with the write
  so the server itself refuses a stale write (409 -> conflict).
* Two-sided change detection: local changed = workspace current
  revision/hash differs from the mapping; remote changed = remote
  revision differs from the mapping. Both changed -> conflict_state
  ``conflict``, NEITHER side is written, and the conflict is surfaced
  for review. One side changed -> sync that direction only.
* Change-feed sync: ``changes.getStartPageToken`` cursor stored per
  connection; ``sync_changes`` consumes ``changes.list`` pages and
  advances the cursor ONLY after each page is fully applied. A 410
  Gone (expired cursor) flags a full-resync state -- never silent
  data loss, never a crash. An interrupted sync resumes from the
  last committed cursor with per-file success records.
* Auth failure (HTTP 401) during any operation marks the connection
  ``reauth_required`` and raises the stable error code
  ``reauth_required``; the S-014 connect flow recovers it.
* Errors are google_bridge.GoogleError with a stable ``.code``.
  No token or secret value is ever returned by any method here.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import google_bridge as gb
except ImportError:  # loaded by file path without the scripts dir on sys.path
    import importlib.util
    import sys
    _spec = importlib.util.spec_from_file_location(
        "google_bridge", Path(__file__).with_name("google_bridge.py"))
    gb = importlib.util.module_from_spec(_spec)
    sys.modules.setdefault("google_bridge", gb)
    _spec.loader.exec_module(gb)

GoogleError = gb.GoogleError
GoogleApiError = gb.GoogleApiError

BEHAVIORS = ("skip", "rename", "new_revision", "conflict_copy")
RESOLUTIONS = ("keep_local", "keep_remote", "keep_both")
EXPORT_MIME = "text/plain"

_SYNC_SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_mappings (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL,
    provider_file_id TEXT,
    folder_membership TEXT,
    mime_type TEXT,
    remote_revision TEXT,
    remote_revision_seen TEXT,
    remote_content_hash TEXT,
    local_document_id TEXT,
    local_version_id TEXT,
    content_hash TEXT,
    direction TEXT,
    last_sync TEXT,
    result TEXT,
    conflict_state TEXT NOT NULL DEFAULT 'in_sync',
    UNIQUE(connection_id, provider_file_id)
);
CREATE TABLE IF NOT EXISTS sync_state (
    connection_id TEXT PRIMARY KEY,
    cursor TEXT,
    full_resync_required INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS sync_backups (
    id TEXT PRIMARY KEY,
    mapping_id TEXT,
    connection_id TEXT NOT NULL,
    provider_file_id TEXT,
    local_document_id TEXT,
    kind TEXT NOT NULL,
    revision_ref TEXT,
    content_hash TEXT NOT NULL,
    content BLOB NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _remote_revision(meta: dict[str, Any]) -> str | None:
    rev = meta.get("headRevisionId")
    if rev:
        return str(rev)
    if meta.get("version") is not None:
        return str(meta["version"])
    return None


def _mapping_dict(row) -> dict[str, Any]:
    return {"id": row["id"], "connection_id": row["connection_id"],
            "provider_file_id": row["provider_file_id"],
            "folder_membership": row["folder_membership"],
            "mime_type": row["mime_type"],
            "remote_revision": row["remote_revision"],
            "remote_revision_seen": row["remote_revision_seen"],
            "remote_content_hash": row["remote_content_hash"],
            "local_document_id": row["local_document_id"],
            "local_version_id": row["local_version_id"],
            "content_hash": row["content_hash"],
            "direction": row["direction"], "last_sync": row["last_sync"],
            "result": row["result"], "conflict_state": row["conflict_state"]}


class SyncStore:
    """Sync mapping + cursor + backup store.

    Opens the SAME SQLite file as the S-014 GoogleStore (WAL,
    synchronous=FULL); its tables are additive only -- the S-014
    schema is never altered.
    """

    def __init__(self, db_path: Path | str | None = None):
        self.db_path = (Path(db_path) if db_path is not None
                        else gb.resolve_google_db_path())
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SYNC_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SyncStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # --- mappings ---------------------------------------------------------
    def get_mapping(self, mapping_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM sync_mappings WHERE id=?",
                                 (mapping_id,)).fetchone()
        if row is None:
            raise GoogleError("mapping_not_found", f"no sync mapping {mapping_id!r}")
        return _mapping_dict(row)

    def get_by_provider(self, connection_id: str,
                        provider_file_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM sync_mappings WHERE connection_id=? "
            "AND provider_file_id=?",
            (connection_id, provider_file_id)).fetchone()
        return _mapping_dict(row) if row is not None else None

    def get_by_local(self, connection_id: str,
                     local_document_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM sync_mappings WHERE connection_id=? "
            "AND local_document_id=? AND COALESCE(direction,'') != 'conflict_copy' "
            "ORDER BY last_sync DESC LIMIT 1",
            (connection_id, local_document_id)).fetchone()
        return _mapping_dict(row) if row is not None else None

    def upsert_mapping(self, connection_id: str, provider_file_id: str,
                       **fields: Any) -> dict[str, Any]:
        existing = self.get_by_provider(connection_id, provider_file_id)
        mapping_id = existing["id"] if existing else uuid.uuid4().hex
        merged: dict[str, Any] = dict(existing or {})
        merged.update(fields)
        with self._conn:
            self._conn.execute(
                "INSERT INTO sync_mappings(id, connection_id, provider_file_id, "
                "folder_membership, mime_type, remote_revision, "
                "remote_revision_seen, remote_content_hash, local_document_id, "
                "local_version_id, content_hash, direction, last_sync, result, "
                "conflict_state) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(connection_id, provider_file_id) DO UPDATE SET "
                "folder_membership=excluded.folder_membership, "
                "mime_type=excluded.mime_type, "
                "remote_revision=excluded.remote_revision, "
                "remote_revision_seen=excluded.remote_revision_seen, "
                "remote_content_hash=excluded.remote_content_hash, "
                "local_document_id=excluded.local_document_id, "
                "local_version_id=excluded.local_version_id, "
                "content_hash=excluded.content_hash, "
                "direction=excluded.direction, last_sync=excluded.last_sync, "
                "result=excluded.result, conflict_state=excluded.conflict_state",
                (mapping_id, connection_id, provider_file_id,
                 merged.get("folder_membership"), merged.get("mime_type"),
                 merged.get("remote_revision"), merged.get("remote_revision_seen"),
                 merged.get("remote_content_hash"), merged.get("local_document_id"),
                 merged.get("local_version_id"), merged.get("content_hash"),
                 merged.get("direction"), merged.get("last_sync"),
                 merged.get("result"), merged.get("conflict_state") or "in_sync"))
        return self.get_by_provider(connection_id, provider_file_id)

    def update_mapping(self, mapping_id: str, **fields: Any) -> dict[str, Any]:
        if not fields:
            return self.get_mapping(mapping_id)
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._conn:
            self._conn.execute(f"UPDATE sync_mappings SET {cols} WHERE id=?",
                               (*fields.values(), mapping_id))
        return self.get_mapping(mapping_id)

    def list_mappings(self, connection_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM sync_mappings WHERE connection_id=? "
            "ORDER BY last_sync, id", (connection_id,)).fetchall()
        return [_mapping_dict(r) for r in rows]

    def list_conflicts(self, connection_id: str | None = None) -> list[dict[str, Any]]:
        if connection_id:
            rows = self._conn.execute(
                "SELECT * FROM sync_mappings WHERE connection_id=? "
                "AND conflict_state='conflict' ORDER BY last_sync, id",
                (connection_id,)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM sync_mappings WHERE conflict_state='conflict' "
                "ORDER BY last_sync, id").fetchall()
        return [_mapping_dict(r) for r in rows]

    # --- sync cursor state --------------------------------------------------
    def get_state(self, connection_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM sync_state WHERE connection_id=?",
                                 (connection_id,)).fetchone()
        if row is None:
            return {"connection_id": connection_id, "cursor": None,
                    "full_resync_required": False, "updated_at": None}
        return {"connection_id": row["connection_id"], "cursor": row["cursor"],
                "full_resync_required": bool(row["full_resync_required"]),
                "updated_at": row["updated_at"]}

    def set_cursor(self, connection_id: str, cursor: str | None) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO sync_state(connection_id, cursor, "
                "full_resync_required, updated_at) VALUES(?,?,0,?) "
                "ON CONFLICT(connection_id) DO UPDATE SET cursor=excluded.cursor, "
                "updated_at=excluded.updated_at",
                (connection_id, cursor, _now_iso()))

    def set_full_resync(self, connection_id: str, required: bool) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO sync_state(connection_id, cursor, "
                "full_resync_required, updated_at) VALUES(?,NULL,?,?) "
                "ON CONFLICT(connection_id) DO UPDATE SET "
                "full_resync_required=excluded.full_resync_required, "
                "updated_at=excluded.updated_at",
                (connection_id, 1 if required else 0, _now_iso()))

    # --- backups (append-only; nothing here ever deletes a backup) ---------
    def add_backup(self, *, mapping_id: str | None, connection_id: str,
                   provider_file_id: str | None, local_document_id: str | None,
                   kind: str, revision_ref: str | None,
                   content: bytes) -> dict[str, Any]:
        backup_id = uuid.uuid4().hex
        digest = _sha(content)
        with self._conn:
            self._conn.execute(
                "INSERT INTO sync_backups(id, mapping_id, connection_id, "
                "provider_file_id, local_document_id, kind, revision_ref, "
                "content_hash, content, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (backup_id, mapping_id, connection_id, provider_file_id,
                 local_document_id, kind, revision_ref, digest,
                 sqlite3.Binary(content), _now_iso()))
        return {"id": backup_id, "kind": kind, "content_hash": digest,
                "revision_ref": revision_ref}

    def list_backups(self, mapping_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, kind, revision_ref, content_hash, created_at, "
            "length(content) AS size FROM sync_backups WHERE mapping_id=? "
            "ORDER BY created_at, id", (mapping_id,)).fetchall()
        return [{"id": r["id"], "kind": r["kind"],
                 "revision_ref": r["revision_ref"],
                 "content_hash": r["content_hash"], "size": r["size"],
                 "created_at": r["created_at"]} for r in rows]

    def get_backup_content(self, backup_id: str) -> bytes:
        row = self._conn.execute("SELECT content FROM sync_backups WHERE id=?",
                                 (backup_id,)).fetchone()
        if row is None:
            raise GoogleError("backup_not_found", f"no sync backup {backup_id!r}")
        return bytes(row["content"])


def _load_workspace_store():
    try:
        import workspace as ws_lib
    except ImportError:
        import importlib.util
        import sys
        spec = importlib.util.spec_from_file_location(
            "workspace", Path(__file__).with_name("workspace.py"))
        ws_lib = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("workspace", ws_lib)
        spec.loader.exec_module(ws_lib)
    return ws_lib.WorkspaceStore()


class GoogleSync:
    """Export + change-feed sync + conflict review over the S-014 bridge."""

    def __init__(self, bridge, *, workspace=None, store: SyncStore | None = None):
        self.bridge = bridge
        self.store = store if store is not None else SyncStore(bridge.store.db_path)
        self.workspace = workspace if workspace is not None else _load_workspace_store()

    # --- helpers ------------------------------------------------------------
    def _api(self, connection_id: str, fn, *args, **kwargs):
        """Run a bridge call; a 401 marks the connection reauth_required."""
        try:
            return fn(*args, **kwargs)
        except GoogleApiError as exc:
            if exc.status == 401:
                self.bridge.store.set_connection_status(connection_id, "reauth_required")
                raise GoogleError(
                    "reauth_required",
                    "Google authorization failed (401); reconnect this "
                    "connection through the connect flow to continue") from exc
            raise
        except GoogleError as exc:
            if exc.code == "token_expired":
                self.bridge.store.set_connection_status(connection_id, "reauth_required")
                raise GoogleError(
                    "reauth_required",
                    "the stored authorization expired; reconnect this "
                    "connection through the connect flow to continue") from exc
            raise

    def _local_state(self, draft_id: str):
        try:
            draft = self.workspace.get_draft(draft_id)
            revision = self.workspace.get_revision(draft_id, draft["current_rev"])
        except Exception as exc:  # WorkspaceError carries a stable .code
            code = getattr(exc, "code", "draft_not_found")
            raise GoogleError(code, str(exc)) from exc
        return draft, revision

    def _local_changed(self, mapping: dict[str, Any]) -> tuple[bool, dict | None]:
        draft_id = mapping.get("local_document_id")
        if not draft_id:
            return False, None
        try:
            _draft, revision = self._local_state(draft_id)
        except GoogleError:
            return False, None
        changed = (mapping.get("local_version_id") != str(revision["rev_no"])
                   or mapping.get("content_hash") != revision["content_hash"])
        return changed, revision

    def _backup_local(self, mapping_id, connection_id, draft_id, revision) -> None:
        self.store.add_backup(
            mapping_id=mapping_id, connection_id=connection_id,
            provider_file_id=None, local_document_id=draft_id,
            kind="local_pre_sync", revision_ref=str(revision["rev_no"]),
            content=revision["content"].encode("utf-8"))

    def _backup_remote(self, mapping, meta) -> None:
        try:
            raw, _mime = self._api(mapping["connection_id"],
                                   self.bridge.download_file,
                                   mapping["connection_id"], meta)
        except GoogleError:
            return  # best effort: native/binary snapshot may be unavailable
        self.store.add_backup(
            mapping_id=mapping["id"], connection_id=mapping["connection_id"],
            provider_file_id=mapping["provider_file_id"],
            local_document_id=mapping.get("local_document_id"),
            kind="remote_pre_sync", revision_ref=_remote_revision(meta),
            content=raw)

    def _mark_conflict(self, mapping, remote_revision_seen, result) -> dict[str, Any]:
        return self.store.update_mapping(
            mapping["id"], conflict_state="conflict",
            remote_revision_seen=remote_revision_seen, result=result,
            last_sync=_now_iso())

    def _conflict_view(self, mapping: dict[str, Any]) -> dict[str, Any]:
        view = dict(mapping)
        local = {"document_id": mapping.get("local_document_id"),
                 "synced_version_id": mapping.get("local_version_id"),
                 "synced_content_hash": mapping.get("content_hash"),
                 "current_version_id": None, "current_content_hash": None}
        if mapping.get("local_document_id"):
            try:
                _d, revision = self._local_state(mapping["local_document_id"])
                local["current_version_id"] = str(revision["rev_no"])
                local["current_content_hash"] = revision["content_hash"]
            except GoogleError:
                pass
        remote = {"file_id": mapping.get("provider_file_id"),
                  "synced_revision": mapping.get("remote_revision"),
                  "seen_revision": mapping.get("remote_revision_seen"),
                  "content_hash": mapping.get("remote_content_hash")}
        view["local"] = local
        view["remote"] = remote
        view["backups"] = self.store.list_backups(mapping["id"])
        return view

    # --- export ---------------------------------------------------------------
    def export_draft(self, connection_id: str, draft_id: str, *,
                     folder_id: str | None = None, behavior: str = "skip",
                     name: str | None = None) -> dict[str, Any]:
        if behavior not in BEHAVIORS:
            raise GoogleError("invalid_behavior",
                              f"behavior must be one of {BEHAVIORS}")
        self.bridge.store.get_connection(connection_id)  # connection_not_found
        draft, revision = self._local_state(draft_id)
        content = revision["content"].encode("utf-8")
        local_hash = revision["content_hash"]
        local_version = str(revision["rev_no"])
        title = name or draft["title"]
        mapping = self.store.get_by_local(connection_id, draft_id)

        if mapping is None or not mapping.get("provider_file_id"):
            self.store.add_backup(
                mapping_id=None, connection_id=connection_id,
                provider_file_id=None, local_document_id=draft_id,
                kind="local_pre_sync", revision_ref=local_version, content=content)
            meta = self._api(connection_id, self.bridge.create_file_upload,
                             connection_id, name=title,
                             parents=[folder_id] if folder_id else None,
                             media=content, mime_type=EXPORT_MIME)
            saved = self.store.upsert_mapping(
                connection_id, meta["id"],
                folder_membership=json.dumps(meta.get("parents") or []),
                mime_type=meta.get("mimeType") or EXPORT_MIME,
                remote_revision=_remote_revision(meta),
                remote_revision_seen=None, remote_content_hash=local_hash,
                local_document_id=draft_id, local_version_id=local_version,
                content_hash=local_hash, direction="export",
                last_sync=_now_iso(), result="created", conflict_state="in_sync")
            self._ensure_cursor(connection_id)
            return {"status": "created", "behavior": behavior, "mapping": saved,
                    "file_id": meta["id"], "title": title}

        if mapping["conflict_state"] == "conflict":
            return {"status": "conflict", "behavior": behavior,
                    "mapping": self._conflict_view(mapping)}

        fid = mapping["provider_file_id"]
        meta = self._api(connection_id, self.bridge.get_file, connection_id, fid)
        remote_rev = _remote_revision(meta)
        local_changed = (mapping.get("local_version_id") != local_version
                         or mapping.get("content_hash") != local_hash)
        remote_changed = remote_rev != mapping.get("remote_revision")
        if not local_changed and not remote_changed:
            return {"status": "unchanged", "behavior": behavior, "mapping": mapping,
                    "file_id": fid}
        if remote_changed:
            saved = self._mark_conflict(
                mapping, remote_rev,
                "conflict_both_changed" if local_changed else "conflict_remote_changed")
            return {"status": "conflict", "behavior": behavior,
                    "mapping": self._conflict_view(saved), "file_id": fid}
        # local-only change: an overwrite needs an explicit behavior.
        if behavior == "skip":
            return {"status": "skipped", "behavior": behavior, "mapping": mapping,
                    "file_id": fid,
                    "reason": "local changes not pushed: overwrite behavior is "
                              "'skip' (the default); pass new_revision, rename "
                              "or conflict_copy to write"}
        if behavior in ("rename", "conflict_copy"):
            copy_name = f"{title} (conflict {_today()})"
            self._backup_local(mapping["id"], connection_id, draft_id, revision)
            copy_meta = self._api(connection_id, self.bridge.create_file_upload,
                                  connection_id, name=copy_name,
                                  parents=[folder_id] if folder_id else None,
                                  media=content, mime_type=EXPORT_MIME)
            copy_mapping = self.store.upsert_mapping(
                connection_id, copy_meta["id"],
                folder_membership=json.dumps(copy_meta.get("parents") or []),
                mime_type=copy_meta.get("mimeType") or EXPORT_MIME,
                remote_revision=_remote_revision(copy_meta),
                remote_revision_seen=None, remote_content_hash=local_hash,
                local_document_id=draft_id, local_version_id=local_version,
                content_hash=local_hash, direction="conflict_copy",
                last_sync=_now_iso(), result=f"{behavior}_copy_created",
                conflict_state="in_sync")
            return {"status": f"{behavior}_copy_created", "behavior": behavior,
                    "mapping": mapping, "copy_mapping": copy_mapping,
                    "file_id": fid, "copy_file_id": copy_meta["id"],
                    "copy_name": copy_name}
        # behavior == "new_revision": revision-guarded update.
        self._backup_remote(mapping, meta)
        self._backup_local(mapping["id"], connection_id, draft_id, revision)
        try:
            new_meta = self._api(connection_id, self.bridge.update_file_upload,
                                 connection_id, fid, media=content,
                                 mime_type=EXPORT_MIME,
                                 required_revision_id=mapping.get("remote_revision"))
        except GoogleApiError as exc:
            if exc.status == 409:
                fresh = self._api(connection_id, self.bridge.get_file,
                                  connection_id, fid)
                saved = self._mark_conflict(mapping, _remote_revision(fresh),
                                            "conflict_revision_guard")
                return {"status": "conflict", "behavior": behavior,
                        "mapping": self._conflict_view(saved), "file_id": fid}
            raise
        saved = self.store.update_mapping(
            mapping["id"], remote_revision=_remote_revision(new_meta),
            remote_revision_seen=None, remote_content_hash=local_hash,
            local_version_id=local_version, content_hash=local_hash,
            direction="export", last_sync=_now_iso(), result="updated",
            conflict_state="in_sync")
        return {"status": "updated", "behavior": behavior, "mapping": saved,
                "file_id": fid}

    # --- change-feed sync -------------------------------------------------------
    def _ensure_cursor(self, connection_id: str) -> str | None:
        state = self.store.get_state(connection_id)
        if state["cursor"] or state["full_resync_required"]:
            return state["cursor"]
        token = self._api(connection_id, self.bridge.get_start_page_token,
                          connection_id)
        if token:
            self.store.set_cursor(connection_id, token)
        return token or None

    def sync_state(self, connection_id: str) -> dict[str, Any]:
        self.bridge.store.get_connection(connection_id)
        return self.store.get_state(connection_id)

    def sync_changes(self, connection_id: str, *,
                     page_size: int = 100) -> dict[str, Any]:
        self.bridge.store.get_connection(connection_id)
        state = self.store.get_state(connection_id)
        if state["full_resync_required"]:
            return {"status": "full_resync_required", "connection_id": connection_id,
                    "cursor": state["cursor"], "applied": [],
                    "note": "the stored change-feed cursor expired (410); a "
                            "flagged full resync is required -- nothing was "
                            "silently dropped or overwritten"}
        cursor = state["cursor"] or self._ensure_cursor(connection_id)
        if not cursor:
            return {"status": "initialized", "connection_id": connection_id,
                    "cursor": None, "applied": []}
        applied: list[dict[str, Any]] = []
        while True:
            try:
                page = self._api(connection_id, self.bridge.list_changes_page,
                                 connection_id, cursor, page_size=int(page_size))
            except GoogleApiError as exc:
                if exc.status == 410:
                    self.store.set_full_resync(connection_id, True)
                    return {"status": "full_resync_required",
                            "connection_id": connection_id, "cursor": cursor,
                            "applied": applied,
                            "note": "change-feed cursor expired (410 Gone); "
                                    "flagged for full resync, no data lost"}
                raise
            page_results: list[dict[str, Any]] = []
            try:
                for change in page.get("changes") or []:
                    page_results.append(self._apply_change(connection_id, change))
            except GoogleError as exc:
                return {"status": "interrupted", "connection_id": connection_id,
                        "cursor": cursor, "applied": applied,
                        "page_applied": page_results, "error": exc.code,
                        "note": "page not fully applied; cursor NOT advanced "
                                "past it -- rerun sync to resume"}
            applied.extend(page_results)
            next_token = page.get("nextPageToken")
            if next_token:
                cursor = next_token
                self.store.set_cursor(connection_id, cursor)
                continue
            new_cursor = page.get("newStartPageToken") or cursor
            self.store.set_cursor(connection_id, new_cursor)
            return {"status": "ok", "connection_id": connection_id,
                    "cursor": new_cursor, "applied": applied}

    def _apply_change(self, connection_id: str, change: dict[str, Any]) -> dict[str, Any]:
        fid = change.get("fileId")
        meta = change.get("file") or {}
        mapping = self.store.get_by_provider(connection_id, fid) if fid else None
        if mapping is None:
            return {"file_id": fid, "status": "untracked"}
        if change.get("removed") or meta.get("trashed"):
            self.store.update_mapping(mapping["id"], result="remote_trashed",
                                      last_sync=_now_iso())
            return {"file_id": fid, "status": "remote_trashed"}
        remote_rev = _remote_revision(meta)
        if remote_rev is None or remote_rev == mapping.get("remote_revision"):
            return {"file_id": fid, "status": "unchanged"}
        local_changed, _rev = self._local_changed(mapping)
        if mapping["conflict_state"] == "conflict":
            self.store.update_mapping(mapping["id"],
                                      remote_revision_seen=remote_rev,
                                      last_sync=_now_iso())
            return {"file_id": fid, "status": "conflict"}
        if local_changed:
            self._mark_conflict(mapping, remote_rev, "conflict_both_changed")
            return {"file_id": fid, "status": "conflict",
                    "remote_revision": remote_rev}
        raw, _mime = self._api(connection_id, self.bridge.download_file,
                               connection_id, meta)
        self.store.add_backup(
            mapping_id=mapping["id"], connection_id=connection_id,
            provider_file_id=fid,
            local_document_id=mapping.get("local_document_id"),
            kind="remote_snapshot", revision_ref=remote_rev, content=raw)
        self.store.update_mapping(
            mapping["id"], remote_revision=remote_rev, remote_revision_seen=None,
            remote_content_hash=_sha(raw), direction="import",
            last_sync=_now_iso(), result="pulled", conflict_state="in_sync")
        return {"file_id": fid, "status": "pulled", "remote_revision": remote_rev}

    # --- conflict review / resolution -------------------------------------------
    def list_conflicts(self, connection_id: str | None = None) -> list[dict[str, Any]]:
        return [self._conflict_view(m) for m in self.store.list_conflicts(connection_id)]

    def resolve_conflict(self, connection_id: str, mapping_id: str,
                         choice: str) -> dict[str, Any]:
        if choice not in RESOLUTIONS:
            raise GoogleError("invalid_choice", f"choice must be one of {RESOLUTIONS}")
        mapping = self.store.get_mapping(mapping_id)
        if mapping["connection_id"] != connection_id:
            raise GoogleError("mapping_not_found",
                              "mapping does not belong to this connection")
        if mapping["conflict_state"] != "conflict":
            raise GoogleError("not_in_conflict", "this mapping is not in conflict")
        fid = mapping["provider_file_id"]
        draft_id = mapping["local_document_id"]
        meta = self._api(connection_id, self.bridge.get_file, connection_id, fid)
        remote_rev = _remote_revision(meta)
        _draft, revision = self._local_state(draft_id)
        content = revision["content"].encode("utf-8")
        copy_file_id = None
        if choice == "keep_both":
            copy_name = f"{_draft['title']} (conflict {_today()})"
            self._backup_local(mapping["id"], connection_id, draft_id, revision)
            copy_meta = self._api(connection_id, self.bridge.create_file_upload,
                                  connection_id, name=copy_name, parents=None,
                                  media=content, mime_type=EXPORT_MIME)
            copy_file_id = copy_meta["id"]
            self.store.upsert_mapping(
                connection_id, copy_file_id,
                folder_membership=json.dumps(copy_meta.get("parents") or []),
                mime_type=copy_meta.get("mimeType") or EXPORT_MIME,
                remote_revision=_remote_revision(copy_meta),
                remote_revision_seen=None,
                remote_content_hash=revision["content_hash"],
                local_document_id=draft_id,
                local_version_id=str(revision["rev_no"]),
                content_hash=revision["content_hash"], direction="conflict_copy",
                last_sync=_now_iso(), result="resolved_keep_both_copy",
                conflict_state="in_sync")
        if choice == "keep_local":
            self._backup_remote(mapping, meta)
            self._backup_local(mapping["id"], connection_id, draft_id, revision)
            try:
                new_meta = self._api(connection_id, self.bridge.update_file_upload,
                                     connection_id, fid, media=content,
                                     mime_type=EXPORT_MIME,
                                     required_revision_id=remote_rev)
            except GoogleApiError as exc:
                if exc.status == 409:
                    fresh = self._api(connection_id, self.bridge.get_file,
                                      connection_id, fid)
                    saved = self._mark_conflict(mapping, _remote_revision(fresh),
                                                "conflict_revision_guard")
                    return {"status": "conflict", "choice": choice,
                            "mapping": self._conflict_view(saved)}
                raise
            saved = self.store.update_mapping(
                mapping["id"], remote_revision=_remote_revision(new_meta),
                remote_revision_seen=None,
                remote_content_hash=revision["content_hash"],
                local_version_id=str(revision["rev_no"]),
                content_hash=revision["content_hash"], direction="export",
                last_sync=_now_iso(), result="resolved_keep_local",
                conflict_state="in_sync")
            return {"status": "resolved", "choice": choice, "mapping": saved}
        # keep_remote (and the remote half of keep_both): pull the remote
        # content into a NEW local revision -- workspace revisions are
        # append-only, so the losing local version is never deleted.
        raw, _mime = self._api(connection_id, self.bridge.download_file,
                               connection_id, meta)
        self.store.add_backup(
            mapping_id=mapping["id"], connection_id=connection_id,
            provider_file_id=fid, local_document_id=draft_id,
            kind="remote_snapshot", revision_ref=remote_rev, content=raw)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GoogleError("remote_not_text",
                              "remote content is not UTF-8 text; keep_local or "
                              "keep_both cannot apply it to a text draft") from exc
        _d2, current = self._local_state(draft_id)
        try:
            new_revision = self.workspace.add_revision(
                draft_id, text, base_rev=current["rev_no"],
                note=f"google sync resolve: {choice}")
        except Exception as exc:
            code = getattr(exc, "code", "revision_conflict")
            raise GoogleError(code, str(exc)) from exc
        saved = self.store.update_mapping(
            mapping["id"], remote_revision=remote_rev, remote_revision_seen=None,
            remote_content_hash=_sha(raw),
            local_version_id=str(new_revision["rev_no"]),
            content_hash=new_revision["content_hash"], direction="import",
            last_sync=_now_iso(), result=f"resolved_{choice}",
            conflict_state="in_sync")
        out = {"status": "resolved", "choice": choice, "mapping": saved}
        if copy_file_id:
            out["copy_file_id"] = copy_file_id
        return out

    # --- revocation ----------------------------------------------------------------
    def revoke(self, connection_id: str) -> dict[str, Any]:
        return self.bridge.revoke(connection_id)
