# H5 — Skein live build supervision (Record)

Slice H5 of docs/hardening/PLAN.md. Baseline it moves: the live Skein
build was EXPOSED #1 in Phase A (docs/hardening/baseline_robustness.md
§2.1 / inventory row "Skein build"): unsupervised — no heartbeat, no
staleness rule, no loop guard, handle in memory only.

## Before (the pre-0021 pattern)

Pre-H5 viewer.py (origin/main a8e2e06 numbering):

- `_skein_build_proc = {"proc": None, "started_at": None, "log_path": None}`
  (old :1433) — the ONLY record of a running build was this in-memory
  dict; a viewer restart orphaned the build.
- `POST /api/skein/build` (old :1468-1490) spawned
  `uv run skein build` (cwd skein-kg) and stored the Popen handle in
  memory. No status file was written at spawn or during the build.
- `GET /api/skein/status` (old :1445-1466) derived `running` solely
  from `proc.poll()` on that in-memory handle. Nothing ever killed a
  wedged build; nothing counted kills; a dead build could be re-POSTed
  indefinitely (the DB advisory build_lock in skein-kg only prevents
  concurrent builds).

## After (design — mirrors the graph_builder supervision, viewer.py)

Constants (viewer.py:241-244, env-overridable like the graph ones):
`SKEIN_HEARTBEAT_SEC=20`, `SKEIN_STALL_AFTER_SEC=600`,
`SKEIN_STAGE_CEILING_SEC=3600`, `SKEIN_MAX_STALL_KILLS=2` — the same
values as `BUILD_STALL_AFTER_SEC` / `BUILD_STAGE_CEILING_SEC` /
`BUILD_MAX_STALL_KILLS` (viewer.py:225-234), for the same reasons.

- **Status file** `CACHE_DIR/skein_build_status.json` (beside the
  graph `build_status_<fp>.json` files, same atomic_json conventions),
  written at spawn (viewer.py skein_build, :1729ff): `build_id`,
  `pid`, `stage`, `stage_since` (epoch) + `stage_started_at` (ISO),
  `started_at`, `finished_at`, `heartbeat_at` (ISO) +
  `heartbeat_epoch`, `state` (running/done/failed/killed/stalled/
  loop-guard), `running`, `stall_kills` (persisted), `error`,
  `failure_reason`, `log_path`. Skein builds carry no viewer-side
  fingerprint, so the lineage the loop guard counts is this one file.
- **Heartbeat** (`_skein_supervise_loop`, :1547): the skein build is an
  external CLI (`uv run skein build` -> skein/core.build_skein) with
  no stage callbacks into the viewer, so — as the slice allowed — a
  daemon monitor thread in the viewer rewrites the status file every
  `SKEIN_HEARTBEAT_SEC` while the subprocess lives, independent of
  stage progress, and finalizes the terminal state on exit. The build
  is one opaque stage (`stage="build"`) from the viewer's side.
- **Two-tier watchdog** (`_skein_watchdog_check`, :1582), run on every
  status poll via `_skein_sync_and_check`: heartbeat age is the status
  file's mtime (the graph convention). Tier 1: heartbeat stale beyond
  600 s = dead/wedged -> kill the owned subprocess, mark
  state=killed/stage=stalled, `stall_kills += 1`. Tier 2: the same
  dead heartbeat with the stage also older than the 3600 s ceiling is
  reported as stuck-in-stage. **Deliberate difference from the graph
  watchdog, per the 0021 lesson and this slice's spec: a LIVE
  heartbeat is never killed, at any stage length.** The graph tier-2
  kills on stage age with a live heartbeat because graph stages are
  real callbacks from a house subprocess; the skein stage is opaque,
  so stage age alone cannot distinguish slow from wedged — stage age
  is surfaced (`stage_age_seconds`) but carries no kill authority.
- **Loop guard** (skein_build): at spawn, persisted `stall_kills >= 2`
  refuses the respawn; the refusal is the API response
  (`{ok: False, reason: "loop-guard", stall_kills, error}`) and is
  persisted as stage/state `loop-guard`. `POST /api/skein/build?force=true`
  (a human hand, mirroring the graph guard) resets the count to 0.
  The pre-existing no-arg POST keeps its exact prior behaviour and
  response keys (`ok`/`pid`/`log`, `ok`/`reason`/`started_at`);
  responses only GAIN fields (`build_id`, `build_state`).
  `/api/skein/status` likewise keeps every prior key and gains
  `build_state`.
- **Restart recovery** (`_skein_recover`, :1639): called from the
  lifespan at startup (viewer.py:333), from both skein endpoints, and
  before every watchdog check. If the in-memory handle is absent but
  the status file says running: a live recorded pid is reattached via
  a Popen-shaped `_ReattachedProc` (poll/kill by pid) and supervision
  (heartbeat + finalize) resumes — the build is supervised again, not
  orphaned. A dead pid marks the build failed with
  `failure_reason="process-gone"` and an error naming `viewer-restart`;
  stall_kills is NOT incremented (a restart casualty is not a stall).
- **Accounting** (`_skein_finalize`, :1518): exit code 0 -> done and
  `stall_kills` reset to 0 (mirrors graph_builder.py's completion
  write); a non-zero exit -> failed with `failure_reason="exit-code"`
  and stall_kills untouched — a clean failure is not a stall kill.

## Battery (tests/test_hardening_h5.py, DB-free, fake procs)

10 passed. Mapped to the slice's five proof cases:

- (i) wedged build: heartbeat frozen 900 s + stage 7200 s old ->
  watchdog kills the subprocess, state=killed, stall_kills 1->2,
  tier-2 "stuck" wording; a second test with a young stage proves
  tier-1 ("no heartbeat") kills too.
- (ii) 0021 regression shape: heartbeat fresh, stage age 7200 s
  (beyond the 3600 s ceiling) -> NOT killed, still running,
  stall_kills 0, stage age reported.
- (iii) viewer restart: fresh supervisor + status file running + a
  real live `sleep` pid -> reattached (handle polls as running);
  dead pid -> failed, failure_reason=process-gone, error names
  viewer-restart, stall_kills unchanged.
- (iv) loop guard: stall_kills=2 -> POST refused, Popen never called,
  reason + count surfaced in the response and persisted;
  force=true resets the count and spawns.
- (v) clean failure: finalize(rc=3) -> failed, stall_kills unchanged;
  finalize(rc=0) -> done, stall_kills reset. Plus a supervisor-thread
  test: heartbeat lands while the stage is untouched, exit finalizes.

Full repo suite: **480 passed, 7 skipped**
(`uv run --frozen python -m pytest tests/ -q`).

## Go-live

No service was restarted and no real skein build was triggered by
this slice. The supervision goes live at bifrost.service's next
natural restart, per campaign law.
