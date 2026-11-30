# Phase 8 — Project Longhouse inside Bifröst (slice S-016)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §11, §18 Phase 8, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slice:** S-016 — Project registry/adapter (verification = "No standalone app").
**Repository:** banked in `ingest-viewer`. No live service was disturbed or
restarted in this phase; bifrost.service, ingest-watcher.service,
blog-ingest.timer and github-ingest.timer were verified active at phase
close. The Longhouse endpoints and page go live at bifrost.service's next
natural restart, as with prior phases.

## Governance (cartography → spec → threat model → fixtures → build)

- **Cartography:** prior phases' pattern is a self-contained store module
  under `scripts/` (WAL + `synchronous=FULL` SQLite, env-configured DB
  path, stable error codes) plus a lazy-loaded, token-gated viewer
  surface and a static page. Phase 8 follows it exactly; nothing was
  added to the corpus DB and no new service or timer was created.
- **Spec:** roadmap §11.2–§11.5 as written in the "What was built"
  section below; scope decisions and deferrals are listed there.
- **Threat model:** (1) GitHub credentials — no key is embedded,
  accepted as a parameter to persist, or written anywhere; a token is
  read from `GITHUB_TOKEN` at call time only, and a test asserts the
  token bytes never appear in the registry DB. Remote URLs are stored
  with userinfo stripped. (2) Git safety — the local adapter invokes
  only read subcommands (`rev-parse`, `branch`, `log`, `status`,
  `remote`, `show`) behind an allowlist; any other subcommand is
  refused (`git_write_refused`), and the GitHub transport refuses
  non-GET methods. (3) False status — agent-reported changes are
  provisional until corroborated with recorded evidence;
  "completed" is refused without a defined exit criterion.
  (4) Corpus safety — the registry is a separate SQLite DB; corpus
  documents are referenced by stable ID only, never read or written,
  so task edits cannot trigger a Skein full rebuild.
- **Fixtures:** a two-commit throwaway git repository, a fake GitHub
  transport implementing repo/branches/commits/issues/PRs/workflow
  responses, and the real `ingest-viewer` repository itself for the
  coordinator gate proof.

## What was built

### S-016 (banked at ingest-viewer main `815e7a7`)

- `scripts/longhouse.py` — `LonghouseStore` (SQLite WAL/FULL; DB path
  from `BIFROST_LONGHOUSE_DB`, else `$XDG_STATE_HOME/bifrost/
  longhouse.sqlite3`). All fourteen §11.2 core objects exist as
  separate namespaced tables: `lh_projects`, `lh_repositories`,
  `lh_workstreams`, `lh_milestones`, `lh_tasks`, `lh_dependencies`,
  `lh_risks`, `lh_decisions`, `lh_agent_assignments`, `lh_machines`,
  `lh_workspaces`, `lh_checkpoints`, `lh_artifacts`, `lh_status_events`,
  plus `lh_ideas` (vault), `lh_doc_links` (corpus links) and
  `lh_gh_snapshots` (adapter revisions).
- Statuses (§11.3): active / queued / parked / blocked / completed /
  archived, each with `status_changed_at` and a project
  `source_of_truth`. Only a chosen small number of projects may be
  active: `BIFROST_LONGHOUSE_MAX_ACTIVE` (default 3), enforced on
  create and on transition (`active_limit_reached`). The dashboard's
  "decisions needed" list is the blocked projects.
- Status events (§11.5): every creation and transition records actor,
  timestamp, source, before/after, evidence and correlation/job_id.
  Agent-reported status is provisional until `corroborate_event`
  appends corroborating evidence; unobserved agent assignments are
  likewise provisional and never claim an agent is online.
  "Completed" (project or task) without an exit criterion is refused
  (`exit_criterion_required`).
- Dependencies: `blocks` edges with cycle refusal
  (`dependency_cycle`), duplicate refusal, and a longest-chain
  `critical_path`. Timelines are the per-project chronological
  status-event stream.
- Read-only GitHub metadata adapter (§11.4): `GitHubAdapter` performs
  GET only against repos, branches, commits, issues, PRs and
  workflow runs (Actions unavailability is tolerated, metadata sync
  still stands). Every item lands in `lh_gh_snapshots` under a stable
  event key carrying its revision, inserted with `INSERT OR IGNORE`:
  a repeat sync of unchanged data records zero new snapshots.
  `LocalGitAdapter` reads a local repository's HEAD, branch list,
  recent commits, dirty state and sanitized remote with read-only
  git subcommands; sync dedupes by head revision.
- Idea vault (§11.3): ideas are backlog records; `launches_session`
  is always false and the module deliberately has no launch path —
  filing an idea cannot start a coding session.
- Searchable project documents: `link_document` ties a project to a
  corpus document by stable ID (repeat links dedupe); `search`
  covers projects, tasks, linked documents and ideas and returns
  stable registry IDs. Editing tasks writes only the registry DB.
- Viewer surface (token-gated, `require_token`): `GET /api/longhouse`
  (owner dashboard), project list/create/detail, project and task
  status transitions, task and dependency creation, repository
  registration, `sync-local` / `sync-github`, idea list/create,
  document linking, search, and event corroboration — plus the
  `/longhouse` page (`static/longhouse.html` + `longhouse.js`)
  showing status counts, the active cap, projects, decisions needed,
  the idea vault and recent activity.

**Deferred beyond this slice (with reasons):** kanban / dependency-web
/ milestone-timeline *rendering* beyond the plain dashboard page (the
registry data and critical path exist; richer rendering is Phase 10
observatory work); GitHub write actions (§11.4 itself defers them to a
later owner-confirmed step); webhook ingestion (polling snapshots
with revision dedupe cover the record here); Samtal bridging (§11.6
marks it optional and routed through the Phase 9 knowledge APIs).

## Evidence

- S-016 battery: `tests/test_longhouse.py` + `tests/test_longhouse_ui.py`
  — **14 passed** (coordinator run). Covered: status-event fields
  (actor/timestamp/source/before/after/evidence/correlation),
  completed-without-criterion refusal, active cap (2 via env),
  provisional → corroborated flow, all registry objects, dependency
  cycle/duplicate refusal and critical path `[t1, t2, t3]`, idea
  `launches_session is False` with no launch method on the store,
  doc-link dedupe + search, a fixture corpus file byte- and
  mtime-identical after task edits, restart durability on a reopened
  store, the local adapter against a real two-commit git repo
  (HEAD unchanged after sync; second sync deduped), and the GitHub
  adapter over a fake transport (6 items first sync, 0 new / 6
  duplicates on re-sync, all requests GET, token absent from the
  registry DB bytes).
- Exit-gate proof (coordinator-run, throwaway DB
  `/tmp/phase8-gate.sqlite3`, real repository): a project registered
  the actual `ingest-viewer` repo and synced it read-only — recorded
  HEAD `703845c5ade2` and branch `main` matched `git rev-parse` /
  `git branch` exactly, the second sync deduped, and the repo HEAD
  was byte-identical afterwards (the adapter wrote nothing). After
  closing and reopening the store, the project status (`active`),
  the repository HEAD and all 5 status events (creation, two syncs,
  blocked with evidence + correlation id, back to active) survived —
  durability across process restart proven.
- Full suite at phase close (coordinator run, 2026-11-30):
  **320 passed, 5 skipped** (Phase 7 close was 306 passed, 5 skipped;
  +14 Longhouse tests).
- Live units at phase close: bifrost.service, ingest-watcher.service,
  blog-ingest.timer, github-ingest.timer — all active, none restarted.

## Exit gate (§18) — status

"Project status remains durable and useful without another separate
project management app": **MET**. The registry, status events and
repository metadata live inside Bifröst (module + API + dashboard
page — no standalone app), survive a process restart on disk,
reflect a real local repository's metadata accurately through a
read-only adapter, record every status change as an evidence-carrying
event, and the full ingest-viewer suite stays green. No gated
decision items: the GitHub adapter needs no credential for public
metadata, and when a `GITHUB_TOKEN` is present in the environment it
is used at call time only.
