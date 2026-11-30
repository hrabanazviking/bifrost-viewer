"""Bifrost Workspace: draft / version editing service (S-012).

Roadmap slice S-012 (Phase 6 -- document editing; roadmap sections
9.1, 9.2 and 19 S-012; verification = read-only corpus invariant).

Design (mirrors scripts/watchtower.py / job_store.py style):
* A durable *local SQLite orchestration DB* (WAL journaling,
  ``synchronous=FULL``). The DB path comes from
  ``BIFROST_WORKSPACE_DB`` when set, else
  ``$XDG_STATE_HOME/bifrost/workspace.sqlite3`` (falling back to
  ``~/.local/state/bifrost/workspace.sqlite3``). No address of any
  kind is hardcoded.
* Section 9.1 separation: reading the corpus is read-only; drafting
  happens ONLY in this workspace DB; publishing never writes the
  corpus itself -- it produces a versioned payload
  (``workspace_publish_v1``) for the Ingest contract, and only when
  explicitly authorized.
* Drafts have stable IDs, a title, a ``source_kind``
  (``corpus`` | ``file`` | ``blank``), a ``source_ref`` and the
  ``source_hash`` recorded at creation time.
* Every edit is a NEW revision row with a sequential ``rev_no``;
  old revisions are immutable -- this module deliberately exposes
  no update or delete method for revisions at all.
* Optimistic concurrency (section 9.2 expert tier): ``add_revision``
  requires the caller's ``base_rev`` to equal the current revision;
  a stale base raises the stable error code ``revision_conflict``.
* Errors are :class:`WorkspaceError` with a stable ``.code``,
  mirroring ``WatchtowerError``.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SOURCE_KINDS = ("corpus", "file", "blank")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_ref TEXT,
    source_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS revisions (
    draft_id TEXT NOT NULL REFERENCES drafts(id),
    rev_no INTEGER NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    note TEXT,
    parent_rev INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (draft_id, rev_no)
);
"""


class WorkspaceError(Exception):
    """Error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def resolve_workspace_db_path() -> Path:
    configured = os.environ.get("BIFROST_WORKSPACE_DB")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost" / "workspace.sqlite3"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _draft_dict(row) -> dict[str, Any]:
    return {"id": row["id"], "title": row["title"],
            "source_kind": row["source_kind"],
            "source_ref": row["source_ref"],
            "source_hash": row["source_hash"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"]}


def _revision_dict(row) -> dict[str, Any]:
    return {"draft_id": row["draft_id"], "rev_no": row["rev_no"],
            "content": row["content"], "content_hash": row["content_hash"],
            "note": row["note"], "parent_rev": row["parent_rev"],
            "created_at": row["created_at"]}


class WorkspaceStore:
    """SQLite (WAL, synchronous=FULL) store for drafts + revisions."""

    def __init__(self, db_path: Path | str | None = None):
        self.db_path = (Path(db_path) if db_path is not None
                        else resolve_workspace_db_path())
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "WorkspaceStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # --- drafts ---------------------------------------------------------
    def create_draft(self, title: str, content: str = "", *,
                     source_kind: str = "blank", source_ref: str | None = None,
                     source_hash: str | None = None) -> dict[str, Any]:
        if source_kind not in SOURCE_KINDS:
            raise WorkspaceError("invalid_source_kind",
                                 f"source_kind must be one of {SOURCE_KINDS}")
        if not str(title or "").strip():
            raise WorkspaceError("missing_title", "a draft needs a title")
        draft_id = uuid.uuid4().hex
        now = _now_iso()
        content = content or ""
        with self._conn:
            self._conn.execute(
                "INSERT INTO drafts(id, title, source_kind, source_ref, "
                "source_hash, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                (draft_id, title, source_kind, source_ref, source_hash, now, now))
            self._conn.execute(
                "INSERT INTO revisions(draft_id, rev_no, content, content_hash, "
                "note, parent_rev, created_at) VALUES(?,1,?,?,?,NULL,?)",
                (draft_id, content, _hash_text(content), "initial revision", now))
        return self.get_draft(draft_id)

    def create_draft_from_file(self, path: Path | str, *,
                               title: str | None = None) -> dict[str, Any]:
        file_path = Path(path).expanduser()
        try:
            if file_path.resolve() == self.db_path.resolve():
                raise WorkspaceError("source_is_workspace_db",
                                     "a draft cannot be created from the workspace DB itself")
        except OSError:
            pass
        if not file_path.is_file():
            raise WorkspaceError("source_file_not_found", f"no such file: {file_path}")
        raw = file_path.read_bytes()  # read-only: never writes to the file
        source_hash = hashlib.sha256(raw).hexdigest()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError("source_not_text",
                                 f"file is not UTF-8 text: {file_path}") from exc
        return self.create_draft(title or file_path.name, text,
                                 source_kind="file", source_ref=str(file_path),
                                 source_hash=source_hash)

    def get_draft(self, draft_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM drafts WHERE id=?", (draft_id,)).fetchone()
        if row is None:
            raise WorkspaceError("draft_not_found", f"no draft {draft_id!r}")
        draft = _draft_dict(row)
        draft["current_rev"] = self._current_rev(draft_id)
        return draft

    def list_drafts(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM drafts ORDER BY created_at, id").fetchall()
        out = []
        for row in rows:
            draft = _draft_dict(row)
            draft["current_rev"] = self._current_rev(draft["id"])
            out.append(draft)
        return out

    # --- revisions (append-only; no update/delete by design) ------------
    def _current_rev(self, draft_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(rev_no), 0) FROM revisions WHERE draft_id=?",
            (draft_id,)).fetchone()
        return int(row[0])

    def add_revision(self, draft_id: str, content: str, base_rev: int, *,
                     note: str | None = None) -> dict[str, Any]:
        self.get_draft(draft_id)  # raises draft_not_found
        current = self._current_rev(draft_id)
        if int(base_rev) != current:
            raise WorkspaceError(
                "revision_conflict",
                f"base_rev {base_rev} != current revision {current}; reload and retry")
        new_rev = current + 1
        now = _now_iso()
        content = content or ""
        with self._conn:
            self._conn.execute(
                "INSERT INTO revisions(draft_id, rev_no, content, content_hash, "
                "note, parent_rev, created_at) VALUES(?,?,?,?,?,?,?)",
                (draft_id, new_rev, content, _hash_text(content), note, current, now))
            self._conn.execute("UPDATE drafts SET updated_at=? WHERE id=?", (now, draft_id))
        return self.get_revision(draft_id, new_rev)

    def get_revision(self, draft_id: str, rev_no: int) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM revisions WHERE draft_id=? AND rev_no=?",
            (draft_id, int(rev_no))).fetchone()
        if row is None:
            raise WorkspaceError("revision_not_found",
                                 f"draft {draft_id!r} has no revision {rev_no}")
        return _revision_dict(row)

    def list_revisions(self, draft_id: str) -> list[dict[str, Any]]:
        self.get_draft(draft_id)
        rows = self._conn.execute(
            "SELECT * FROM revisions WHERE draft_id=? ORDER BY rev_no",
            (draft_id,)).fetchall()
        return [_revision_dict(r) for r in rows]

    # --- diff / source verification / publish ---------------------------
    def diff(self, draft_id: str, from_rev: int, to_rev: int) -> dict[str, Any]:
        old = self.get_revision(draft_id, from_rev)
        new = self.get_revision(draft_id, to_rev)
        old_lines = old["content"].splitlines()
        new_lines = new["content"].splitlines()
        unified = list(difflib.unified_diff(
            old_lines, new_lines, fromfile=f"rev{from_rev}", tofile=f"rev{to_rev}",
            lineterm=""))
        added = sum(1 for ln in unified if ln.startswith("+") and not ln.startswith("+++"))
        removed = sum(1 for ln in unified if ln.startswith("-") and not ln.startswith("---"))
        return {"draft_id": draft_id, "from_rev": int(from_rev), "to_rev": int(to_rev),
                "diff": "\n".join(unified), "unified_diff": "\n".join(unified),
                "added": added, "removed": removed,
                "stats": {"added": added, "removed": removed,
                          "added_lines": added, "removed_lines": removed}}

    def verify_source_hash(self, draft_id: str, current_hash: str | None) -> bool:
        draft = self.get_draft(draft_id)
        if not draft.get("source_hash") or not current_hash:
            return False
        return bool(draft["source_hash"] == current_hash)

    def verify_source_unchanged(self, draft_id: str, current_hash: str | None = None) -> bool:
        draft = self.get_draft(draft_id)
        if draft["source_kind"] == "file":
            file_path = Path(draft["source_ref"] or "")
            if not file_path.is_file():
                return False
            actual = hashlib.sha256(file_path.read_bytes()).hexdigest()
            return bool(draft.get("source_hash") == actual)
        if current_hash is not None:
            return self.verify_source_hash(draft_id, current_hash)
        raise WorkspaceError("source_check_unavailable",
                             "corpus drafts need a caller-supplied current hash")

    def publish_payload(self, draft_id: str, rev: int | None = None, *,
                        authorized: bool = False) -> dict[str, Any]:
        if not authorized:
            raise WorkspaceError("publish_not_authorized",
                                 "publishing requires explicit owner authorization")
        draft = self.get_draft(draft_id)
        rev_no = int(rev) if rev is not None else draft["current_rev"]
        revision = self.get_revision(draft_id, rev_no)
        return {"kind": "workspace_publish_v1", "title": draft["title"],
                "text": revision["content"], "source_draft_id": draft_id,
                "source_rev": rev_no, "content_hash": revision["content_hash"]}
