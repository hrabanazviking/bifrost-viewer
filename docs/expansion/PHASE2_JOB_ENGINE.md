# Phase 2 — Durable Job Engine and Pause for Quiet (slices S-003, S-006)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §18, Phase 2; §3, §6)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slices:** S-003 — durable job store and status endpoint (verification =
restart resilience); S-006 — pause/resume protocol with VRAM release
validation (verification = quiet mode real).

## What was built

### S-003 (banked at main `9ad79cb`)

- `scripts/job_store.py` — durable job ledger in a local SQLite
  orchestration DB (`journal_mode=WAL`, `synchronous=FULL`, foreign
  keys on; roadmap §3.4 explicitly allows this road — no tables were
  added to the live knowledge Postgres). Path: `BIFROST_JOBS_DB` env,
  else `$XDG_STATE_HOME/bifrost/jobs.sqlite3`. No hardcoded addresses.
- State machine exactly per §3.4 (`planned → awaiting_approval →
  queued → running`; `pausing → paused → queued`; `retry_wait`;
  `blocked`; `cancel_requested → canceled`; `validating → staged →
  published`), illegal transitions refused with stable code
  `illegal_transition`; `staged` is the distinct
  completed-but-not-published state.
- Stage contract per §3.3: typed plugin registry (`echo-hash` v1),
  strict validation — unknown stage id, unknown version, and unknown
  fields are refused (`unknown_stage_version` / `unknown_field` /
  `content_id_mismatch`), never ignored. Plans carry input manifests
  with content IDs, idempotency keys, preconditions, cpu/ram/vram
  estimates, quiet-eligibility, retry class, and progress with a real
  denominator.
- Checkpoints per §6.2: one transactional row per completed unit with
  its output hash; `last_good_checkpoint` advances only inside the
  same transaction; resume reconciles completed units and never
  re-runs them. Worker leases with heartbeat + expiry;
  `recover_expired_leases()` returns an expired running job to
  `retry_wait`.
- Resource admission per §3.5 (scoped): priority lanes
  (interactive > editing > light_ingest > heavy_rebuild) with per-lane
  caps, a global worker cap, and a VRAM reservation budget
  (6,144 MB total − 512 MB safety margin). Refusal leaves the job
  queued with a truthful reason (`vram_budget` / `global_worker_cap`
  / `lane_cap`).
- Executor: in-process, heartbeats, checkpoints after each unit; the
  `echo-hash` runner genuinely SHA-256-hashes each unit's real
  content. Viewer endpoints following the `/api/backups` pattern
  (`require_token` + `@safely`): `GET/POST /api/jobs`,
  `GET /api/jobs/{id}` (+ `/stages`, `/events` with the §16.3
  taxonomy), `POST /api/jobs/{id}/run` and `/publish`; progress UI at
  `GET /jobs` (`static/jobs.html` + `jobs.js`). All v1 endpoints
  preserved. The endpoints are banked code; bifrost.service was NOT
  restarted (per campaign rails), so they go live at the service's
  next restart.

### S-006 (banked at main `f136548`)

- Pause protocol per §6.1: `POST /api/jobs/{id}/pause` with modes
  `now` (cooperative stop at the current unit boundary), `after_stage`
  (finish the current stage first), and `emergency` (force-abort; the
  in-flight unit's output is discarded, earlier checkpoints stay
  recoverable). `running → pausing → paused` is finalized **only by
  the worker thread that actually stopped**, in one transaction with
  the VRAM reservation zeroed, the lease cleared, and the validation
  recorded — paused is never a cosmetic icon.
- Quiet mode: durable `quiet_state` (survives restart), `resume_mode`
  `manual` vs `window_end` as distinct choices, optional quiet window
  (midnight-wrap aware). While quiet is active, admission refuses
  heavy work with stable reason `quiet_mode` (heavy = `heavy_rebuild`
  lane or any non-quiet-eligible stage); light/interactive admission
  and all read endpoints are unaffected. `GET/POST /api/quiet`;
  quiet state is visible on the `/jobs` UI with per-job Pause/Resume.
- VRAM release validation: injectable probe; `RealVramProbe` uses the
  same mechanism as `/api/gpu` (`nvidia-smi
  --query-gpu=memory.used,memory.total`) plus Ollama `/api/ps`
  (URL from existing viewer env config). On pause/quiet, only models
  the job itself loaded are unloaded (`keep_alive=0`); the record
  stores `vram_before_mb`, `vram_after_mb`, `released_mb` (the
  measured difference — may be 0, never fabricated), `probe_source`,
  Ollama model lists, and timestamp.
- Resume safety: `plan_fingerprint()` + `verify_resume()` refuse a
  stale plan with stable code `stale_plan` (fingerprint mismatch,
  vanished stage version, or checkpoint content-ID drift); resume
  re-acquires admission and continues from the last-good checkpoint.

## Tests (sources: pytest on purplelongship, `.venv/bin/python -m pytest`)

- S-003 battery: `tests/test_jobs.py` — 13 passed (incl. the headline
  cross-process restart-resilience proof: subprocess A partially runs
  a job 2/5 and exits; subprocess B recovers the expired lease,
  resumes executing only the 3 missing units, ends `staged` with
  `last_good_checkpoint=5`; the viewer TestClient agrees).
- S-006 battery: `tests/test_quiet.py` — 12 passed (cooperative
  pause-now with the worker provably stopped + reservation released +
  checkpoint intact; pause-after-stage; emergency stop discarding
  exactly the in-flight unit; resume with zero re-runs; stale-plan
  refusals; quiet blocking heavy but not light, persisting across
  reopen; fake-probe and real-probe validation truthfulness).
- Coordinator re-runs: `tests/test_jobs.py tests/test_quiet.py` —
  25 passed. Full suite once at Phase 2 close: **172 passed,
  5 skipped** (Phase 1 close was 147 / 5; S-003 full suite was
  160 / 5).
- Known pre-existing failures outside the canonical `tests/` suite,
  verified by the S-006 crew against the clean tree and untouched by
  this phase: `ingest/tests/test_ingest_resilience.py` (1 failure,
  `ModuleNotFoundError` at `ingest/ingest.py:171`) and
  `clients/tests/test_mcp.py` collection (`No module named 'mcp'`).

## Phase 2 exit gate (roadmap §18) — coordinator-run proof

A two-process representative run against a throwaway jobs DB
(6-unit heavy_rebuild job, slow stage runner, execution counted in a
side log), executed by the coordinator after both slices banked:

| Gate | Verdict | Evidence |
|---|---|---|
| Safe pause | **MET** | Process A: job paused at 3/6 units; worker thread stopped; pause record carries the real VRAM validation (below) |
| Shutdown + restart | **MET** | Process A exited; fresh process B read the job truthfully as `paused`, 3/6, before touching it |
| Resume | **MET** | Process B resumed → `staged`, 6/6; execution log 6 lines / 6 unique — zero completed units re-run |
| Quiet mode real | **MET** | In process B, quiet engaged: heavy plan refused (`quiet_mode`), interactive plan admitted; quiet state persisted in the DB across the process boundary |
| Search stays available | **MET** | Quiet gates admission only — read endpoints are not admission-controlled (API tests in `tests/test_quiet.py` exercise reads while quiet); the live bifrost.service was never restarted or disturbed and stayed `active` throughout the phase (verified by the coordinator at close) |

VRAM truthfulness note: at proof time the GPU held no job-loaded
model (Ollama had idle-unloaded its embedding server), so the real
probe recorded `vram_before_mb 1 → vram_after_mb 1, released_mb 0`,
`probe_source "nvidia-smi+ollama:/api/ps"`, empty unload lists. The
record reports the measured 0 rather than inventing a release; the
unload path itself is covered by the fake-probe tests with exact
numbers.

## Defects found and fixed during the phase

1. (S-003) `_jobs_lib()` re-executed the module per call, splitting
   `JobError` class identity between store and endpoints (400s became
   500s) — fixed by caching one module instance in viewer.py.
2. (S-003) Route-docstring budget in `tests/test_invariants.py` was
   already exhausted by S-002; new routes are documented in the
   viewer docstring by hand.
3. (S-006) The executor's pre-unit pause check would have finalized
   an `after_stage` pause mid-stage — fixed so `after_stage` only
   finalizes at a stage boundary; covered by
   `test_pause_after_stage_finishes_stage_then_pauses`.

**Phase 2 is COMPLETE.** Next in roadmap order: Phase 3 (incremental
Skein v2 + graph generations), slices S-004, S-005, S-007. Standing
notes: the Phase 2 endpoints go live at bifrost.service's next
restart (not restarted by this campaign); a live graph_builder run
was in progress during parts of this phase and was never disturbed.
