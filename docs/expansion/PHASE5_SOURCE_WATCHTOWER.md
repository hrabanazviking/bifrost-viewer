# Phase 5 — Source Watchtower (slices S-010, S-011)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §18, Phase 5; §8, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slices:** S-010 — source revision IDs and external scan history
(verification = no duplicate ingest); S-011 — Source Watchtower UI
(verification = actual last/next/retry shown truthfully).
**Repository:** both slices banked in `ingest-viewer`. No live service
was disturbed or restarted in this phase; bifrost.service,
ingest-watcher.service, blog-ingest.timer and github-ingest.timer
were verified active at phase close. The Watchtower UI endpoints go
live at bifrost.service's next restart, as with prior phases.

## Collector inventory first (§8.1)

Yrsa's existing collectors were audited before any code was written
and were preserved, not duplicated: `~/ai/blog-ingest/blog_ingest.py`
(872 lines; full recursive reconciliation of three WordPress blogs
against its `state.json` + the brain, driven by blog-ingest.timer)
and `~/ai/github-ingest/github_ingest.py` (626 lines; SHA-256 exact
dedupe + near-duplicate grouping over the owner's original GitHub
repos, driven by github-ingest.timer), plus the inbox watcher
(ingest-watcher.service). The Watchtower unifies them behind the
§8.2 adapter contract as read bridges over their existing state
files; the collectors keep running exactly as before.

## What was built

### S-010 (banked at ingest-viewer main `5023b66`; identity fix `edf7ec2`)

- `scripts/watchtower.py` — `WatchtowerStore` (SQLite WAL,
  synchronous=FULL; path from `BIFROST_WATCHTOWER_DB` else
  `$XDG_STATE_HOME/bifrost/watchtower.sqlite3`) with four tables:
  sources (stable ID, kind, canonical URL, config, credentials
  *reference* only, enabled/paused, schedule interval, pagination
  cursor, last checked / last succeeded, last error, next scan),
  source_items, item_versions (UNIQUE per item+version), scan_runs
  (external scan history with exact new/updated/unchanged/
  duplicate/failed counts). Processing stage is tracked separately
  as `checked` → `imported` → `graph_complete` (§8.2: checked is
  not imported is not relationship-processing-complete).
- Credentials safety: registering a source whose config carries a
  secret/password/token/api_key *value* is refused with stable code
  `credentials_value_refused`; only `credentials_ref` is stored.
- §8.2 `SourceAdapter` protocol (discover, list, get_metadata,
  fetch, delta_cursor, health, test, dry_run, schedule, pause,
  resume) with four adapters: LocalFolder (recursive/one-level,
  excludes, symlink-escape refusal, hash-based rename = move, no
  new version), UrlList (injectable fetcher; ETag /
  If-Modified-Since conditional fetch, 304 = unchanged), and
  hash-only bridges to the two live collectors' state files.
- ScanEngine classification per §8.4: exact-duplicate content hash
  owned by another item/source = duplicate attribution, no second
  import; changed hash = new linked version with a diff summary;
  formatting-only changes (CRLF / trailing whitespace, normalized
  before hashing) are not false new versions; upstream-removed
  items are marked removed with local versions retained, never
  deleted. Legacy import of both collectors' state is idempotent.
  A minimal CLI offers list-sources / pending / import-blog /
  import-github.
- **Defect found on live data and fixed (`edf7ec2`):** the GitHub
  collector's `hashes` map accumulates *every version ever placed*
  (one repo:path can carry 143 hashes), so repo:path is not an item
  identity. The first live proof churned 514–604 false "updated"
  per scan. Item identity is now the placement:
  `repo:path#content_hash`, applied in the adapter and the import
  (which now share one listing code path). A regression test with
  a many-hashes-one-path fixture fails on the old code and passes
  on the fix.
- Tests: `tests/test_watchtower.py`, 18 passed — including the
  no-duplicate proof (rescan: 0 new / 0 updated, item and version
  counts frozen), rename-as-move, cross-source duplicate, removal
  retention, ETag, legacy import idempotency, credentials refusal,
  pause/schedule math, dry-run purity, failure isolation.

### S-011 (banked at ingest-viewer main `690f2bc`; docstring invariant fix `4753650`)

- `viewer.py` — `_watchtower_lib()` / `_watchtower_store()` cached
  pair mirroring the S-003 jobs wiring; adapter factory over the
  S-010 `build_adapter`. Endpoints (all token-gated):
  `GET /api/watchtower` (overview: per-source current/last/next,
  attempted/succeeded/failed, new/updated/unchanged/duplicate,
  pending graph processing, retry list with recorded causes, quiet
  state), source detail + scan history, `…/changes` (Inspect
  Changes: versions a scan created, with hash prefixes and diff
  summaries), `…/log` (redacted), register source, Run One Source
  Now, Run All, Retry Failed, pause/resume/disable/enable, and
  schedule control. Last/next/retry come only from recorded
  scan_runs and stored next_scan_at — null when never scanned or
  unscheduled, never fabricated. While the S-006 quiet mode is
  engaged, scan / scan-all / retry refuse with `quiet_mode`;
  register/pause/resume/schedule stay available. One cross-thread
  SQLite fix in the store (`check_same_thread=False`) was required
  by the viewer's request/background threads.
- `static/watchtower.html` + `static/watchtower.js` — the §8.5 page
  at `/watchtower`, mirroring the jobs/backups pages: current/last/
  next scan, source count, attempted/succeeded/failed, new/
  updated/unchanged/duplicate, pending checked-only /
  imported-pending-graph / graph-complete, retry causes, and the
  §8.5 actions (Inspect Changes, Retry Failed, Temporarily
  Disable, Run One Source Now, Run All) with live refresh.
- Tests: `tests/test_watchtower_ui.py`, 8 passed — pre-scan
  truthfulness (last/next null), register+scan exact counts,
  rescan unchanged, edit → changes shows exactly the edited item
  at version 2, schedule next = last_checked + interval, pause
  clears next and refuses scans, retry after a real failure,
  pending counts dropping as items complete graph processing,
  quiet refusal, credentials refusal with the secret absent from
  the response, page 200.

## Phase 5 exit gate (§18) — coordinator-run live proof

Proof state lived in throwaway DBs under `/tmp/phase5-proof2/`;
the live collectors' own state files were only read.

1. **Repeated scans do not duplicate unchanged sources.** Both
   collectors imported from their real state files (blog: 785
   items across 3 sources; GitHub: 5,245 placements), second
   imports added exactly 0. Two full scan rounds over all four
   sources (6,030 items) each reported new 0 / updated 0 /
   failed 0 — every item unchanged.
2. **Edits are detected accurately.** A folder source over real
   documents (copies of this docs tree): scan 1 = 3 new, scan 2 =
   0 new / 3 unchanged; after appending one real line to one file,
   scan 3 = exactly 1 updated (that file, now version 2) and 2
   unchanged.
3. **Pending graph processing is reported.** After the collector
   scans, pending_processing reported 6,030
   imported-pending-graph / 0 graph-complete; in the folder proof,
   marking the 3 items graph_complete moved the counts to 0
   pending / 3 complete.

Full ingest-viewer suite at phase close: see the campaign state
file for the coordinator's verified count. Live services untouched
and active throughout; nothing restarted.

## Honest caveats

- The production Watchtower DB has not been seeded: the live proof
  ran against throwaway DBs so the first real registration/import
  remains an operator action (the S-011 register endpoint and the
  S-010 CLI both perform it; the collectors' own timers are
  unaffected either way).
- No UrlList source is registered in production yet; the adapter
  is proven by battery + the conditional-fetch contract, and blog
  coverage runs through the collector bridge, not RSS.
- Pending graph processing is reported from the Watchtower store's
  stage field; nothing yet advances real ingested items to
  graph_complete automatically — that wiring belongs with the
  job-engine/Skein integration work, not this phase.
