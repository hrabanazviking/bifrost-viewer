# Phase 10 — Advanced science and the observatory (slice S-019)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §14, §18 Phase 10, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slice:** S-019 — Observatory activity timeline (verification = "Honest event taxonomy").
**Repository:** banked in `ingest-viewer` at `0fc18c5`. No live service was
disturbed or restarted in this phase; bifrost.service, ingest-watcher.service,
blog-ingest.timer and github-ingest.timer were verified active at phase close.
The observatory endpoints/page go live at bifrost.service's next natural
restart, as with prior phases. The standard homepage (`static/workspace.html`)
was not touched (git-verified: the slice commit changes only the five files
listed below).

## Governance (cartography → spec → threat model → fixtures → build)

- **Cartography:** prior phases' pattern — a self-contained module under
  `scripts/` plus a lazy-loaded viewer surface. Phase 10 follows it; no new
  service or timer was created.
- **Spec:** roadmap §14.1/§14.4 (observatory doctrine + accessibility),
  §16.3 (event taxonomy), §3.2/§3.3 (DAG + stage contract), §5.5 (quality
  modes), §5.4 (source-claim row) as written below.
- **Threat model:** the observatory's core risk is *dishonesty*, not
  intrusion: a simulated or planned event presented as actual would corrupt
  every downstream decision. Controls: collectors open source stores
  read-only (`mode=ro` SQLite URIs; files are never created by a read);
  simulated events can only enter via an explicit fixture parameter, are
  forced to the `simulated` label, and are excluded unless explicitly
  requested; a source with no store on disk reports `missing` and a source
  with no events reports `empty` — the timeline invents nothing. All
  endpoints are owner-token gated like the other phase surfaces.
- **Fixtures:** real stores built by their owning modules (JobStore,
  WatchtowerStore, LonghouseStore, BudgetLedger audit, secret AuditLog,
  FederationStore, a backup-vault manifest, Skein generation record files)
  in throwaway /tmp state, plus a coordinator-run gate script over the live
  default paths.

## What was built (S-019, banked at ingest-viewer main `0fc18c5`)

- `scripts/observatory.py` — `collect_timeline()` unifies REAL recorded
  events from the durable stores banked by earlier phases: job ledger
  events + live/scheduled job rows (S-003/S-006), Watchtower scan runs +
  future `next_scan_at` (S-010), provider audit JSONL (S-008/S-009), secret
  audit JSONL (S-017), federation audit + events (S-018), Longhouse status
  events + future incomplete milestones (S-016), backup vault manifests
  (S-002). Every event carries `source_store`, a taxonomy label from
  (`live`, `historical`, `scheduled`, `estimated`, `simulated`), its real
  recorded timestamp, and a textual summary (§14.4). Events are
  sha256-deduped (§16.3 consumers dedup by event ID), newest first.
  Running records label `live`; queued/planned jobs, future scans and
  future milestones label `scheduled`; completed records label
  `historical`. `TimelineCache` (30 s TTL) serves panels and marks them
  stale on builder failure/disconnect. `graph_history()` is the expensive
  view: opt-in only (`opt_in_required`), with quiet mode (S-006) refusal
  taking precedence when no opt-in is given; it renders only REAL recorded
  Skein generation data (S-007).
- Viewer surface: token-gated `GET /api/observatory`,
  `GET /api/observatory/timeline`, `POST /api/observatory/dag/dry-run`,
  `GET /api/observatory/quality-profiles`,
  `GET /api/observatory/graph-history`, and the `/observatory` page
  (`static/observatory.html`): every panel taxonomy-labeled with textual
  status, panels marked `stale — disconnected` on fetch failure, graph
  history behind an explicit opt-in button, and
  `@media (prefers-reduced-motion: reduce)` disabling animation.
- DAG builder (§3.2/§3.3): `validate_dag()` / `dry_run_plan()` over the
  banked job engine's stage registry — typed stages, dependencies,
  topological order; unknown top-level/stage/option/resource fields,
  unknown stage/version, duplicate node ids, missing dependencies and
  cycles (including self-dependency) are all REFUSED with stable codes,
  never silently ignored. Dry run returns order + resource sums with
  `executes: False`. The live job engine's behaviour is not rewired.
- Quality modes (§5.5): `QUALITY_PROFILES` v1 — Fast/Balanced/Deep/
  Research as named, versioned profiles; `resolve_quality_profile()` is
  deterministic (identical inputs resolve identically apart from the
  recorded timestamp), refuses unknown names/versions, and returns the
  per-document override as a recorded record when one is applied.
- Claim-aware extraction (§5.4, schema level): `validate_claim()` — strict
  claim shape (proposition, polarity in asserted/denied/suspected/quoted,
  timestamp, attribution, tags subset of quotation/denial/suspicion,
  provenance with source_id); unknown fields refused. Every validated
  claim carries `verification_status: unverified_candidate` and the
  honesty label: "Existing Skein edges are heuristic candidate
  relationships, not verified facts." No live corpus claim pass was run
  or claimed.

## Exit gate (§18 Phase 10) — MET

"Expert tools are technically honest, benchmarked and optional; simple
mode remains one click." Coordinator-run evidence:

- Honest taxonomy: battery asserts a simulated fixture event is labeled
  `simulated` and never `live`, and is excluded by default; the
  coordinator gate script re-proved this against the banked code, and
  asserted zero simulated events in the live timeline. An empty/missing
  source yields an honest `empty`/`missing` status with count 0.
- Live-store proof (coordinator, read-only, default paths): backups
  source `ok` with 1 real event (the Phase 1 vault manifest,
  `backup.created`, 2026-11-30T08:43:58Z); jobs, watchtower,
  provider_audit, secret_audit, federation, longhouse and generations
  honestly `missing` — their production stores are not yet seeded on
  this box (the Phase 5 record already noted the production Watchtower
  DB is unseeded; the stores are created by first operator use, and the
  timeline does not create or invent them). Populated-store behaviour is
  proven by the fixture battery over real stores built by their owning
  modules.
- DAG validation: cycle and unknown stage/version refusals re-proven by
  the coordinator gate script (`dependency_cycle`,
  `unknown_stage_version`); the battery additionally covers unknown
  fields at every level, duplicates and missing dependencies.
- Quality profiles: coordinator check — `deep` + per-document override
  `fast` resolves to `fast` with `override_applied`, and two resolutions
  differ ONLY in `recorded_at` (deterministic resolution).
- Benchmarks (coordinator gate script `/tmp/p10_gate.py` on
  purplelongship, 2026-11-30; real timings, no invented numbers):
  `collect_timeline(limit=200)` over the live default paths — median
  0.50 ms, min 0.49 ms, max 0.55 ms over 20 runs (first cold call
  0.86 ms at limit=500). These are small because most production stores
  are unseeded; they benchmark the code path, not a populated corpus.
  `dry_run_plan` on a 2-stage DAG — median 0.258 ms over 100 runs.
- Simple mode untouched: the slice commit does not modify
  `static/workspace.html` or any homepage route (git diff-verified).
- Batteries: S-019 battery 36 passed (coordinator re-run); neighbours
  (jobs + longhouse UI) 15 passed; full ingest-viewer suite at Phase 10
  close: **382 passed, 6 skipped** (coordinator re-run; Phase 9 close
  was 347/5 — the delta is the new battery plus one DB-dependent skip).

## Deferred / gated items

- **Graph history animation (§14.3 Temporal Knowledge Atlas):** deferred
  as an animated view. `graph_history()` serves the real recorded
  generation data with honest labels; no Skein generations root exists
  on purplelongship yet (source honestly reports `missing`), so an
  animation would have nothing real to animate. Re-open when a
  generations store exists on the box.
- **Visual audit / 3D / chart pages (§14.2 tab collection beyond the
  timeline):** deferred — the timeline, DAG dry-run, quality profiles
  and generation history are the honest Phase 10 surface; the remaining
  tabs are follow-on work, not part of this slice's gate.
- **Live claim pass over the corpus:** NOT done and not claimed — §5.4
  schema + validation only, per the phase brief; existing Skein edges
  remain heuristic candidates.
- **Production store seeding:** the timeline populates as the earlier
  phases' stores see first operator use (e.g. the Phase 5 seeding
  command); no seeding was performed or faked in this phase.
- No gated decision items for Volmarr in this phase.

Live services untouched and active throughout; nothing restarted, no
permanent service or timer created.
