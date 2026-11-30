"""Bifrost Project Longhouse: project registry / adapter (S-016).

Roadmap slice S-016 (Phase 8 -- Project Longhouse; roadmap sections
11.1-11.6 and 19 S-016; verification = "No standalone app").

Design (mirrors scripts/workspace.py / watchtower.py style):
* A durable *local SQLite orchestration DB* (WAL journaling,
  ``synchronous=FULL``) in separate namespaced tables (``lh_*``).
  The DB path comes from ``BIFROST_LONGHOUSE_DB`` when set, else
  ``$XDG_STATE_HOME/bifrost/longhouse.sqlite3``. No address of any
  kind is hardcoded; the GitHub API base is env config
  (``BIFROST_GITHUB_API_BASE``).
* The registry is NOT the knowledge corpus: project documents link
  to the corpus by stable document IDs only (``lh_doc_links``), so
  editing a task never touches the corpus and can never trigger a
  Skein full rebuild.
* Project statuses (section 11.3): active / queued / parked /
  blocked / completed / archived, each change timestamped with a
  source of truth and recorded as a status event (section 11.5):
  actor, timestamp, source, before/after, evidence,
  correlation/job_id. Agent-reported status is provisional until
  corroborated. "Completed" requires a defined exit criterion.
* Only a chosen small number of projects may be active at once
  (``BIFROST_LONGHOUSE_MAX_ACTIVE``, default 3).
* GitHub integration (section 11.4) is READ-ONLY: repos, metadata,
  branches, commits, issues, PRs and workflow status via GET only.
  No key is embedded or stored; a token, when present, is read from
  the ``GITHUB_TOKEN`` env var at call time only. Snapshots dedupe
  by event key / revision. The local adapter shells out to git with
  read-only subcommands only -- it never writes to a repository.
* The idea vault (section 11.3) stores backlog ideas; creating an
  idea NEVER launches a coding session (``launches_session`` is
  always False and no launch path exists in this module).
* Errors are :class:`LonghouseError` with a stable ``.code``.

Deferred beyond this slice (noted per the phase brief): kanban /
dependency-web / timeline *rendering* beyond the plain dashboard
page, GitHub write actions (issue/PR creation -- roadmap says
"later, owner-confirmed"), webhook ingestion (polling snapshots
with dedupe cover the revision record here), and Samtal bridging
(section 11.6 optional; it would use the knowledge APIs, Phase 9).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

SCHEMA_VERSION = 1
PROJECT_STATUSES = ("active", "queued", "parked", "blocked", "completed", "archived")
TASK_STATUSES = ("queued", "active", "blocked", "completed", "archived")
DEFAULT_MAX_ACTIVE = 3

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lh_projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL UNIQUE,
    description TEXT, status TEXT NOT NULL, exit_criterion TEXT,
    source_of_truth TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    status_changed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_repositories (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES lh_projects(id),
    name TEXT NOT NULL, local_path TEXT, remote_url TEXT, default_branch TEXT,
    last_commit_sha TEXT, last_commit_at TEXT, last_synced_at TEXT,
    metadata_json TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_workstreams (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES lh_projects(id),
    name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_milestones (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES lh_projects(id),
    title TEXT NOT NULL, due_at TEXT, status TEXT NOT NULL DEFAULT 'queued',
    created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_tasks (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES lh_projects(id),
    workstream_id TEXT, milestone_id TEXT, title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued', exit_criterion TEXT, assignee TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_dependencies (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, from_task_id TEXT NOT NULL,
    to_task_id TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'blocks',
    created_at TEXT NOT NULL DEFAULT '', UNIQUE(from_task_id, to_task_id, kind));
CREATE TABLE IF NOT EXISTS lh_risks (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES lh_projects(id),
    title TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'medium',
    status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_decisions (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES lh_projects(id),
    title TEXT NOT NULL, decision TEXT, actor TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_agent_assignments (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, task_id TEXT,
    agent_name TEXT NOT NULL, role TEXT, status TEXT NOT NULL DEFAULT 'assigned',
    provisional INTEGER NOT NULL DEFAULT 1, observed_at TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_machines (
    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, notes TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_workspaces (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, machine_id TEXT,
    path TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_checkpoints (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, label TEXT NOT NULL,
    state_json TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_artifacts (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL,
    title TEXT NOT NULL, ref TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_status_events (
    id TEXT PRIMARY KEY, entity_kind TEXT NOT NULL, entity_id TEXT NOT NULL,
    project_id TEXT, actor TEXT, timestamp TEXT NOT NULL, source TEXT,
    before_json TEXT, after_json TEXT, evidence TEXT, correlation_id TEXT,
    provisional INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS lh_ideas (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, detail TEXT,
    status TEXT NOT NULL DEFAULT 'backlog', project_id TEXT,
    launches_session INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lh_doc_links (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, document_id TEXT NOT NULL,
    title TEXT, ref TEXT, created_at TEXT NOT NULL,
    UNIQUE(project_id, document_id));
CREATE TABLE IF NOT EXISTS lh_gh_snapshots (
    id TEXT PRIMARY KEY, repository_id TEXT NOT NULL, event_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL, revision TEXT, payload_json TEXT, fetched_at TEXT NOT NULL);
"""


class LonghouseError(Exception):
    """Error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def resolve_longhouse_db_path() -> Path:
    configured = os.environ.get("BIFROST_LONGHOUSE_DB")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost" / "longhouse.sqlite3"


def max_active_projects() -> int:
    try:
        return max(1, int(os.environ.get("BIFROST_LONGHOUSE_MAX_ACTIVE", DEFAULT_MAX_ACTIVE)))
    except ValueError:
        return DEFAULT_MAX_ACTIVE


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify(name: str) -> str:
    out = "".join(c.lower() if c.isalnum() else "-" for c in name).strip("-")
    while "--" in out:
        out = out.replace("--", "-")
    return out or uuid.uuid4().hex[:8]


def _row_dict(row) -> dict[str, Any]:
    return {k: row[k] for k in row.keys()}


class LonghouseStore:
    """SQLite (WAL, synchronous=FULL) store for the project registry."""

    def __init__(self, db_path: Path | str | None = None):
        self.db_path = (Path(db_path) if db_path is not None
                        else resolve_longhouse_db_path())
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

    def __enter__(self) -> "LonghouseStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # --- status events (section 11.5) -----------------------------------
    def _record_event(self, entity_kind: str, entity_id: str, *,
                      project_id: str | None, actor: str | None, source: str | None,
                      before: Any, after: Any, evidence: str | None,
                      correlation_id: str | None, provisional: bool = False) -> dict[str, Any]:
        event_id = uuid.uuid4().hex
        now = _now_iso()
        self._conn.execute(
            "INSERT INTO lh_status_events(id, entity_kind, entity_id, project_id, actor,"
            " timestamp, source, before_json, after_json, evidence, correlation_id, provisional)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, entity_kind, entity_id, project_id, actor, now, source,
             json.dumps(before) if before is not None else None,
             json.dumps(after) if after is not None else None,
             evidence, correlation_id, 1 if provisional else 0))
        return self._get_event(event_id)

    def _get_event(self, event_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM lh_status_events WHERE id=?", (event_id,)).fetchone()
        if row is None:
            raise LonghouseError("event_not_found", f"no status event {event_id!r}")
        ev = _row_dict(row)
        ev["provisional"] = bool(ev["provisional"])
        ev["before"] = json.loads(ev.pop("before_json")) if ev.get("before_json") else None
        ev["after"] = json.loads(ev.pop("after_json")) if ev.get("after_json") else None
        return ev

    def list_events(self, *, project_id: str | None = None,
                    entity_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT id FROM lh_status_events"
        clauses, args = [], []
        if project_id is not None:
            clauses.append("project_id=?"); args.append(project_id)
        if entity_id is not None:
            clauses.append("entity_id=?"); args.append(entity_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY timestamp, id"
        return [self._get_event(r[0]) for r in self._conn.execute(sql, args).fetchall()]

    def corroborate_event(self, event_id: str, *, evidence: str) -> dict[str, Any]:
        """Mark an agent-reported (provisional) event corroborated, e.g.
        by a local Git/CI observation; the corroborating evidence is
        appended to the event record."""
        ev = self._get_event(event_id)
        merged = ((ev.get("evidence") or "") + " | corroborated: " + evidence).strip(" |")
        with self._conn:
            self._conn.execute(
                "UPDATE lh_status_events SET provisional=0, evidence=? WHERE id=?",
                (merged, event_id))
        return self._get_event(event_id)

    # --- projects ---------------------------------------------------------
    def _active_count(self) -> int:
        return int(self._conn.execute(
            "SELECT COUNT(*) FROM lh_projects WHERE status='active'").fetchone()[0])

    def _check_active_cap(self, *, moving_to_active: bool) -> None:
        if moving_to_active and self._active_count() >= max_active_projects():
            raise LonghouseError(
                "active_limit_reached",
                f"at most {max_active_projects()} projects may be active at once "
                "(BIFROST_LONGHOUSE_MAX_ACTIVE); park or complete one first")

    def create_project(self, name: str, *, description: str | None = None,
                       status: str = "queued", exit_criterion: str | None = None,
                       source_of_truth: str | None = None, actor: str | None = None,
                       source: str | None = None) -> dict[str, Any]:
        if not str(name or "").strip():
            raise LonghouseError("missing_name", "a project needs a name")
        if status not in PROJECT_STATUSES:
            raise LonghouseError("invalid_status", f"status must be one of {PROJECT_STATUSES}")
        if status == "completed" and not exit_criterion:
            raise LonghouseError("exit_criterion_required",
                                 "'completed' requires a defined exit criterion (section 11.5)")
        self._check_active_cap(moving_to_active=(status == "active"))
        project_id = uuid.uuid4().hex
        slug = _slugify(name)
        clash = self._conn.execute(
            "SELECT COUNT(*) FROM lh_projects WHERE slug=?", (slug,)).fetchone()[0]
        if clash:
            slug = f"{slug}-{project_id[:6]}"
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "INSERT INTO lh_projects(id, name, slug, description, status, exit_criterion,"
                " source_of_truth, created_at, updated_at, status_changed_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (project_id, name, slug, description, status, exit_criterion,
                 source_of_truth, now, now, now))
            self._record_event("project", project_id, project_id=project_id, actor=actor,
                               source=source or "longhouse", before=None,
                               after={"status": status}, evidence="project created",
                               correlation_id=None)
        return self.get_project(project_id)

    def get_project(self, project_id: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM lh_projects WHERE id=? OR slug=?", (project_id, project_id)).fetchone()
        if row is None:
            raise LonghouseError("project_not_found", f"no project {project_id!r}")
        return _row_dict(row)

    def list_projects(self, *, status: str | None = None) -> list[dict[str, Any]]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM lh_projects WHERE status=? ORDER BY created_at, id",
                (status,)).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM lh_projects ORDER BY created_at, id").fetchall()
        return [_row_dict(r) for r in rows]

    def set_project_status(self, project_id: str, status: str, *, actor: str | None = None,
                           source: str | None = None, evidence: str | None = None,
                           correlation_id: str | None = None,
                           exit_criterion: str | None = None,
                           provisional: bool = False) -> dict[str, Any]:
        project = self.get_project(project_id)
        if status not in PROJECT_STATUSES:
            raise LonghouseError("invalid_status", f"status must be one of {PROJECT_STATUSES}")
        criterion = exit_criterion if exit_criterion is not None else project.get("exit_criterion")
        if status == "completed" and not criterion:
            raise LonghouseError("exit_criterion_required",
                                 "'completed' requires a defined exit criterion (section 11.5)")
        if status == "active" and project["status"] != "active":
            self._check_active_cap(moving_to_active=True)
        now = _now_iso()
        before = {"status": project["status"]}
        with self._conn:
            self._conn.execute(
                "UPDATE lh_projects SET status=?, status_changed_at=?, updated_at=?,"
                " exit_criterion=COALESCE(?, exit_criterion) WHERE id=?",
                (status, now, now, exit_criterion, project["id"]))
            ev = self._record_event(
                "project", project["id"], project_id=project["id"], actor=actor,
                source=source or "longhouse", before=before, after={"status": status},
                evidence=evidence, correlation_id=correlation_id, provisional=provisional)
        out = self.get_project(project["id"])
        out["event"] = ev
        return out

    # --- registry objects -------------------------------------------------
    def _insert_named(self, table: str, fields: dict[str, Any]) -> str:
        row_id = uuid.uuid4().hex
        cols = ["id", *fields.keys(), "created_at"]
        vals = [row_id, *fields.values(), _now_iso()]
        with self._conn:
            self._conn.execute(
                f"INSERT INTO {table}({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})", vals)
        return row_id

    def _get_row(self, table: str, row_id: str, code: str) -> dict[str, Any]:
        row = self._conn.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
        if row is None:
            raise LonghouseError(code, f"no row {row_id!r} in {table}")
        return _row_dict(row)

    def _list_rows(self, table: str, project_id: str | None = None) -> list[dict[str, Any]]:
        if project_id is not None:
            rows = self._conn.execute(
                f"SELECT * FROM {table} WHERE project_id=? ORDER BY created_at, id",
                (project_id,)).fetchall()
        else:
            rows = self._conn.execute(
                f"SELECT * FROM {table} ORDER BY created_at, id").fetchall()
        return [_row_dict(r) for r in rows]

    def add_repository(self, project_id: str, name: str, *, local_path: str | None = None,
                       remote_url: str | None = None) -> dict[str, Any]:
        project = self.get_project(project_id)
        rid = self._insert_named("lh_repositories", {
            "project_id": project["id"], "name": name, "local_path": local_path,
            "remote_url": _sanitize_remote_url(remote_url) if remote_url else None})
        return self._get_row("lh_repositories", rid, "repository_not_found")

    def get_repository(self, repository_id: str) -> dict[str, Any]:
        return self._get_row("lh_repositories", repository_id, "repository_not_found")

    def list_repositories(self, project_id: str | None = None) -> list[dict[str, Any]]:
        return self._list_rows("lh_repositories", project_id)

    def add_workstream(self, project_id: str, name: str) -> dict[str, Any]:
        project = self.get_project(project_id)
        wid = self._insert_named("lh_workstreams", {"project_id": project["id"], "name": name})
        return self._get_row("lh_workstreams", wid, "workstream_not_found")

    def add_milestone(self, project_id: str, title: str, *, due_at: str | None = None) -> dict[str, Any]:
        project = self.get_project(project_id)
        mid = self._insert_named("lh_milestones", {
            "project_id": project["id"], "title": title, "due_at": due_at})
        return self._get_row("lh_milestones", mid, "milestone_not_found")

    def add_risk(self, project_id: str, title: str, *, severity: str = "medium") -> dict[str, Any]:
        project = self.get_project(project_id)
        rid = self._insert_named("lh_risks", {
            "project_id": project["id"], "title": title, "severity": severity})
        return self._get_row("lh_risks", rid, "risk_not_found")

    def add_decision(self, project_id: str, title: str, *, decision: str | None = None,
                     actor: str | None = None) -> dict[str, Any]:
        project = self.get_project(project_id)
        did = self._insert_named("lh_decisions", {
            "project_id": project["id"], "title": title, "decision": decision, "actor": actor})
        return self._get_row("lh_decisions", did, "decision_not_found")

    def add_machine(self, name: str, *, notes: str | None = None) -> dict[str, Any]:
        mid = self._insert_named("lh_machines", {"name": name, "notes": notes})
        return self._get_row("lh_machines", mid, "machine_not_found")

    def add_workspace(self, project_id: str, *, machine_id: str | None = None,
                      path: str | None = None) -> dict[str, Any]:
        project = self.get_project(project_id)
        wid = self._insert_named("lh_workspaces", {
            "project_id": project["id"], "machine_id": machine_id, "path": path})
        return self._get_row("lh_workspaces", wid, "workspace_not_found")

    def add_checkpoint(self, project_id: str, label: str, *, state: Any = None) -> dict[str, Any]:
        project = self.get_project(project_id)
        cid = self._insert_named("lh_checkpoints", {
            "project_id": project["id"], "label": label,
            "state_json": json.dumps(state) if state is not None else None})
        return self._get_row("lh_checkpoints", cid, "checkpoint_not_found")

    def add_artifact(self, project_id: str, kind: str, title: str, *,
                     ref: str | None = None) -> dict[str, Any]:
        project = self.get_project(project_id)
        aid = self._insert_named("lh_artifacts", {
            "project_id": project["id"], "kind": kind, "title": title, "ref": ref})
        return self._get_row("lh_artifacts", aid, "artifact_not_found")

    def assign_agent(self, project_id: str, agent_name: str, *, task_id: str | None = None,
                     role: str | None = None, observed: bool = False) -> dict[str, Any]:
        """Record an agent assignment. Per section 11.3 the registry
        never claims an agent is online unless observed: unobserved
        assignments are provisional."""
        project = self.get_project(project_id)
        aid = self._insert_named("lh_agent_assignments", {
            "project_id": project["id"], "task_id": task_id, "agent_name": agent_name,
            "role": role, "provisional": 0 if observed else 1,
            "observed_at": _now_iso() if observed else None})
        out = self._get_row("lh_agent_assignments", aid, "assignment_not_found")
        out["provisional"] = bool(out["provisional"])
        return out

    # --- tasks + dependencies ----------------------------------------------
    def create_task(self, project_id: str, title: str, *, workstream_id: str | None = None,
                    milestone_id: str | None = None, exit_criterion: str | None = None,
                    assignee: str | None = None) -> dict[str, Any]:
        project = self.get_project(project_id)
        if not str(title or "").strip():
            raise LonghouseError("missing_title", "a task needs a title")
        task_id = uuid.uuid4().hex
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "INSERT INTO lh_tasks(id, project_id, workstream_id, milestone_id, title,"
                " status, exit_criterion, assignee, created_at, updated_at)"
                " VALUES(?,?,?,?,?,'queued',?,?,?,?)",
                (task_id, project["id"], workstream_id, milestone_id, title,
                 exit_criterion, assignee, now, now))
        return self.get_task(task_id)

    def get_task(self, task_id: str) -> dict[str, Any]:
        return self._get_row("lh_tasks", task_id, "task_not_found")

    def list_tasks(self, project_id: str | None = None) -> list[dict[str, Any]]:
        return self._list_rows("lh_tasks", project_id)

    def set_task_status(self, task_id: str, status: str, *, actor: str | None = None,
                        source: str | None = None, evidence: str | None = None,
                        correlation_id: str | None = None,
                        exit_criterion: str | None = None,
                        provisional: bool = False) -> dict[str, Any]:
        task = self.get_task(task_id)
        if status not in TASK_STATUSES:
            raise LonghouseError("invalid_status", f"task status must be one of {TASK_STATUSES}")
        criterion = exit_criterion if exit_criterion is not None else task.get("exit_criterion")
        if status == "completed" and not criterion:
            raise LonghouseError("exit_criterion_required",
                                 "'completed' requires a defined exit criterion (section 11.5)")
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE lh_tasks SET status=?, updated_at=?,"
                " exit_criterion=COALESCE(?, exit_criterion) WHERE id=?",
                (status, now, exit_criterion, task_id))
            ev = self._record_event(
                "task", task_id, project_id=task["project_id"], actor=actor,
                source=source or "longhouse", before={"status": task["status"]},
                after={"status": status}, evidence=evidence,
                correlation_id=correlation_id, provisional=provisional)
        out = self.get_task(task_id)
        out["event"] = ev
        return out

    def add_dependency(self, project_id: str, from_task_id: str, to_task_id: str, *,
                       kind: str = "blocks") -> dict[str, Any]:
        """from_task blocks to_task (to_task depends on from_task)."""
        project = self.get_project(project_id)
        self.get_task(from_task_id); self.get_task(to_task_id)
        if from_task_id == to_task_id:
            raise LonghouseError("dependency_cycle", "a task cannot depend on itself")
        # Cycle check: adding from->to closes a cycle if to already reaches from.
        graph = self._dependency_graph(project["id"])
        graph.setdefault(from_task_id, []).append(to_task_id)
        if _reaches(graph, to_task_id, from_task_id):
            raise LonghouseError("dependency_cycle", "dependency would create a cycle")
        dep_id = uuid.uuid4().hex
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO lh_dependencies(id, project_id, from_task_id, to_task_id, kind, created_at)"
                    " VALUES(?,?,?,?,?,?)", (dep_id, project["id"], from_task_id, to_task_id, kind, _now_iso()))
        except sqlite3.IntegrityError:
            raise LonghouseError("dependency_exists", "that dependency already exists") from None
        return self._get_row("lh_dependencies", dep_id, "dependency_not_found")

    def _dependency_graph(self, project_id: str) -> dict[str, list[str]]:
        graph: dict[str, list[str]] = {}
        for row in self._conn.execute(
                "SELECT from_task_id, to_task_id FROM lh_dependencies WHERE project_id=?",
                (project_id,)).fetchall():
            graph.setdefault(row[0], []).append(row[1])
        return graph

    def list_dependencies(self, project_id: str) -> list[dict[str, Any]]:
        return self._list_rows("lh_dependencies", self.get_project(project_id)["id"])

    def critical_path(self, project_id: str) -> list[str]:
        """Longest dependency chain (task IDs) in the project."""
        project = self.get_project(project_id)
        graph = self._dependency_graph(project["id"])
        memo: dict[str, list[str]] = {}

        def longest(node: str, seen: frozenset) -> list[str]:
            if node in memo:
                return memo[node]
            best: list[str] = [node]
            for nxt in graph.get(node, []):
                if nxt in seen:
                    continue
                cand = [node] + longest(nxt, seen | {node})
                if len(cand) > len(best):
                    best = cand
            memo[node] = best
            return best

        best_all: list[str] = []
        for task in self.list_tasks(project["id"]):
            cand = longest(task["id"], frozenset())
            if len(cand) > len(best_all):
                best_all = cand
        return best_all

    # --- idea vault + document links + search -------------------------------
    def create_idea(self, title: str, *, detail: str | None = None,
                    project_id: str | None = None) -> dict[str, Any]:
        """Backlog vault (section 11.3): an idea is a record only.
        It NEVER auto-launches a coding session -- there is no launch
        path in this module and ``launches_session`` is always 0."""
        if not str(title or "").strip():
            raise LonghouseError("missing_title", "an idea needs a title")
        iid = self._insert_named("lh_ideas", {
            "title": title, "detail": detail, "project_id": project_id})
        out = self._get_row("lh_ideas", iid, "idea_not_found")
        out["launches_session"] = False
        return out

    def list_ideas(self) -> list[dict[str, Any]]:
        out = self._list_rows("lh_ideas")
        for idea in out:
            idea["launches_session"] = False
        return out

    def link_document(self, project_id: str, document_id: str, *, title: str | None = None,
                      ref: str | None = None) -> dict[str, Any]:
        """Link a corpus document by its stable ID (section 11.2).
        The link is a registry row only; the corpus is never read or
        written here, so task/document edits cannot trigger a Skein
        rebuild."""
        project = self.get_project(project_id)
        try:
            lid = self._insert_named("lh_doc_links", {
                "project_id": project["id"], "document_id": str(document_id),
                "title": title, "ref": ref})
        except sqlite3.IntegrityError:
            row = self._conn.execute(
                "SELECT * FROM lh_doc_links WHERE project_id=? AND document_id=?",
                (project["id"], str(document_id))).fetchone()
            return _row_dict(row)
        return self._get_row("lh_doc_links", lid, "doc_link_not_found")

    def list_doc_links(self, project_id: str) -> list[dict[str, Any]]:
        return self._list_rows("lh_doc_links", self.get_project(project_id)["id"])

    def search(self, query: str) -> dict[str, Any]:
        """Search projects, tasks, linked documents and ideas by text;
        results carry stable IDs traceable back to registry rows."""
        like = f"%{query}%"
        def q(sql, args):
            return [_row_dict(r) for r in self._conn.execute(sql, args).fetchall()]
        return {
            "query": query,
            "projects": q("SELECT * FROM lh_projects WHERE name LIKE ? OR description LIKE ?", (like, like)),
            "tasks": q("SELECT * FROM lh_tasks WHERE title LIKE ?", (like,)),
            "documents": q("SELECT * FROM lh_doc_links WHERE title LIKE ? OR document_id LIKE ?", (like, like)),
            "ideas": q("SELECT * FROM lh_ideas WHERE title LIKE ? OR detail LIKE ?", (like, like)),
        }

    # --- dashboard / timeline ----------------------------------------------
    def timeline(self, project_id: str) -> list[dict[str, Any]]:
        project = self.get_project(project_id)
        return self.list_events(project_id=project["id"])

    def dashboard(self) -> dict[str, Any]:
        projects = self.list_projects()
        by_status = {s: 0 for s in PROJECT_STATUSES}
        for p in projects:
            by_status[p["status"]] = by_status.get(p["status"], 0) + 1
        blocked = [p for p in projects if p["status"] == "blocked"]
        recent = self.list_events()
        return {
            "projects": projects, "by_status": by_status,
            "active": [p for p in projects if p["status"] == "active"],
            "max_active": max_active_projects(),
            "decisions_needed": blocked,
            "ideas": self.list_ideas(),
            "recent_events": recent[-20:],
            "counts": {"projects": len(projects), "tasks": len(self.list_tasks()),
                       "repositories": len(self.list_repositories()),
                       "ideas": len(self.list_ideas())},
        }

    # --- local git adapter (read-only) --------------------------------------
    def sync_local_repository(self, repository_id: str, *, actor: str | None = None,
                              source: str | None = None) -> dict[str, Any]:
        repo = self.get_repository(repository_id)
        if not repo.get("local_path"):
            raise LonghouseError("no_local_path", "repository has no local_path to read")
        meta = LocalGitAdapter().read_metadata(repo["local_path"])
        event_key = f"local:{meta['head_sha']}"
        deduped = self._conn.execute(
            "SELECT COUNT(*) FROM lh_gh_snapshots WHERE repository_id=? AND event_key=?",
            (repository_id, event_key)).fetchone()[0] > 0
        now = _now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE lh_repositories SET default_branch=?, last_commit_sha=?, last_commit_at=?,"
                " last_synced_at=?, remote_url=COALESCE(?, remote_url), metadata_json=? WHERE id=?",
                (meta["branch"], meta["head_sha"], meta["head_at"], now,
                 meta.get("remote_url"), json.dumps(meta), repository_id))
            if not deduped:
                self._conn.execute(
                    "INSERT INTO lh_gh_snapshots(id, repository_id, event_key, kind, revision,"
                    " payload_json, fetched_at) VALUES(?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, repository_id, event_key, "local_commit",
                     meta["head_sha"], json.dumps(meta), now))
            self._record_event("repository", repository_id, project_id=repo["project_id"],
                               actor=actor, source=source or "local-git",
                               before={"last_commit_sha": repo.get("last_commit_sha")},
                               after={"last_commit_sha": meta["head_sha"]},
                               evidence=f"local git read at {repo['local_path']}",
                               correlation_id=None)
        out = self.get_repository(repository_id)
        out["sync"] = {"deduped": deduped, "head_sha": meta["head_sha"], "metadata": meta}
        return out

    # --- GitHub adapter (read-only) ------------------------------------------
    def sync_github_repository(self, repository_id: str, owner_repo: str, *,
                               adapter: "GitHubAdapter | None" = None,
                               actor: str | None = None) -> dict[str, Any]:
        repo = self.get_repository(repository_id)
        adapter = adapter or GitHubAdapter()
        bundle = adapter.fetch_all(owner_repo)
        new_count = 0; dup_count = 0
        now = _now_iso()
        with self._conn:
            for item in bundle["items"]:
                cur = self._conn.execute(
                    "INSERT OR IGNORE INTO lh_gh_snapshots(id, repository_id, event_key, kind,"
                    " revision, payload_json, fetched_at) VALUES(?,?,?,?,?,?,?)",
                    (uuid.uuid4().hex, repository_id, item["event_key"], item["kind"],
                     item.get("revision"), json.dumps(item["payload"]), now))
                if cur.rowcount:
                    new_count += 1
                else:
                    dup_count += 1
            meta = bundle["repository"]
            self._conn.execute(
                "UPDATE lh_repositories SET default_branch=COALESCE(?, default_branch),"
                " last_synced_at=?, metadata_json=? WHERE id=?",
                (meta.get("default_branch"), now, json.dumps(meta), repository_id))
            self._record_event("repository", repository_id, project_id=repo["project_id"],
                               actor=actor, source="github-api",
                               before=None, after={"new": new_count, "duplicates": dup_count},
                               evidence=f"read-only GitHub sync of {owner_repo}",
                               correlation_id=None)
        return {"repository": self.get_repository(repository_id),
                "new": new_count, "duplicates": dup_count}


def _reaches(graph: dict[str, list[str]], start: str, target: str) -> bool:
    stack, seen = [start], set()
    while stack:
        node = stack.pop()
        if node == target:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph.get(node, []))
    return False


def _sanitize_remote_url(url: str | None) -> str | None:
    """Strip any userinfo (credentials) from a remote URL before storage."""
    if not url:
        return url
    if "://" in url:
        scheme, rest = url.split("://", 1)
        if "@" in rest:
            rest = rest.split("@", 1)[1]
        return f"{scheme}://{rest}"
    return url  # scp-like git@host:path carries no password


_READ_ONLY_GIT = ("rev-parse", "branch", "log", "status", "remote", "show")


class LocalGitAdapter:
    """Read-only local git metadata. Only read subcommands are ever
    invoked; there is deliberately no write path."""

    def _git(self, path: str, *args: str) -> str:
        if not args or args[0] not in _READ_ONLY_GIT:
            raise LonghouseError("git_write_refused", "only read-only git commands are allowed")
        proc = subprocess.run(["git", "-C", path, *args], capture_output=True,
                              text=True, timeout=30)
        if proc.returncode != 0:
            raise LonghouseError("git_read_failed", proc.stderr.strip()[:300])
        return proc.stdout.strip()

    def read_metadata(self, path: str | Path) -> dict[str, Any]:
        repo_path = Path(path).expanduser()
        if not repo_path.is_dir():
            raise LonghouseError("repo_not_found", f"no such directory: {repo_path}")
        try:
            inside = self._git(str(repo_path), "rev-parse", "--is-inside-work-tree")
        except LonghouseError:
            raise LonghouseError("not_a_git_repo", f"not a git work tree: {repo_path}") from None
        if inside != "true":
            raise LonghouseError("not_a_git_repo", f"not a git work tree: {repo_path}")
        head_sha = self._git(str(repo_path), "rev-parse", "HEAD")
        branch = self._git(str(repo_path), "branch", "--show-current") or None
        branches = [b for b in self._git(
            str(repo_path), "branch", "--format=%(refname:short)").splitlines() if b]
        log_out = self._git(str(repo_path), "log", "-n", "20",
                            "--format=%H%x1f%aI%x1f%s")
        commits = []
        for line in log_out.splitlines():
            parts = line.split("\x1f")
            if len(parts) == 3:
                commits.append({"sha": parts[0], "at": parts[1], "subject": parts[2]})
        status_out = self._git(str(repo_path), "status", "--porcelain")
        try:
            remote = self._git(str(repo_path), "remote", "get-url", "origin")
        except LonghouseError:
            remote = None
        return {
            "path": str(repo_path), "head_sha": head_sha,
            "head_at": commits[0]["at"] if commits else None,
            "branch": branch, "branches": branches, "commits": commits,
            "dirty": bool(status_out), "changed_files": len(status_out.splitlines()) if status_out else 0,
            "remote_url": _sanitize_remote_url(remote) if remote else None,
        }


Transport = Callable[[str, str, dict], tuple[int, Any, dict]]


def _urllib_transport(method: str, url: str, headers: dict) -> tuple[int, Any, dict]:
    if method != "GET":
        raise LonghouseError("github_write_refused", "the GitHub adapter is read-only (GET only)")
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        except Exception:
            body = {}
        return exc.code, body, {}


class GitHubAdapter:
    """Read-only GitHub metadata adapter (section 11.4). GET only;
    no key embedded -- a token is read from the GITHUB_TOKEN env var
    at call time and never stored or returned. Items carry stable
    event keys / revisions for dedupe."""

    def __init__(self, *, transport: Transport | None = None, token: str | None = None,
                 base_url: str | None = None):
        self._transport = transport or _urllib_transport
        self._token = token if token is not None else os.environ.get("GITHUB_TOKEN")
        self._base = (base_url or os.environ.get("BIFROST_GITHUB_API_BASE")
                      or "https://api.github.com").rstrip("/")

    def _get(self, path: str) -> Any:
        headers = {"Accept": "application/vnd.github+json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        status, body, _ = self._transport("GET", f"{self._base}{path}", headers)
        if status != 200:
            raise LonghouseError("github_http_error", f"GET {path} returned HTTP {status}")
        return body

    def fetch_all(self, owner_repo: str) -> dict[str, Any]:
        if "/" not in owner_repo:
            raise LonghouseError("invalid_repo", "owner_repo must look like 'owner/name'")
        repo = self._get(f"/repos/{owner_repo}")
        items: list[dict[str, Any]] = []
        def add(kind, event_key, revision, payload):
            items.append({"kind": kind, "event_key": event_key,
                          "revision": revision, "payload": payload})
        add("repository", f"gh:{owner_repo}:repo:{repo.get('updated_at')}",
            repo.get("updated_at"), {"full_name": repo.get("full_name"),
            "default_branch": repo.get("default_branch"), "description": repo.get("description"),
            "updated_at": repo.get("updated_at"), "pushed_at": repo.get("pushed_at")})
        for b in self._get(f"/repos/{owner_repo}/branches?per_page=100"):
            sha = (b.get("commit") or {}).get("sha")
            add("branch", f"gh:{owner_repo}:branch:{b.get('name')}:{sha}", sha,
                {"name": b.get("name"), "sha": sha})
        for c in self._get(f"/repos/{owner_repo}/commits?per_page=30"):
            add("commit", f"gh:{owner_repo}:commit:{c.get('sha')}", c.get("sha"),
                {"sha": c.get("sha"), "message": ((c.get("commit") or {}).get("message") or "")[:200],
                 "at": ((c.get("commit") or {}).get("author") or {}).get("date")})
        for i in self._get(f"/repos/{owner_repo}/issues?state=all&per_page=50"):
            kind = "pull_request" if "pull_request" in i else "issue"
            add(kind, f"gh:{owner_repo}:{kind}:{i.get('number')}:{i.get('updated_at')}",
                i.get("updated_at"), {"number": i.get("number"), "title": i.get("title"),
                "state": i.get("state"), "updated_at": i.get("updated_at")})
        try:
            runs = self._get(f"/repos/{owner_repo}/actions/runs?per_page=20")
            for r in runs.get("workflow_runs", []):
                add("workflow_run", f"gh:{owner_repo}:run:{r.get('id')}:{r.get('updated_at')}",
                    r.get("updated_at"), {"id": r.get("id"), "name": r.get("name"),
                    "status": r.get("status"), "conclusion": r.get("conclusion"),
                    "updated_at": r.get("updated_at")})
        except LonghouseError:
            pass  # Actions may be unavailable; metadata sync still stands.
        return {"repository": {"full_name": repo.get("full_name"),
                "default_branch": repo.get("default_branch")}, "items": items}
