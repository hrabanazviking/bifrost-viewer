# 0023 -- Graph builds overwhelm the machine and restart from zero

**Status:** RESOLVED (2026-12-26, Volmarr's direct order)
**Severity:** high (availability of everything else on purplelongship)
**Files:** `viewer.py`, `graph_builder.py`, new `build_governor.py`

## What was wrong

On 2026-12-26 four document ingests each changed the corpus fingerprint,
and the graph pipeline spent the whole afternoon rebuilding: the UMAP
projection over ~396k chunks saturated ~11 cores (load 16--17 for hours),
one build wedged in the UMAP stage and was stall-killed at the 3600 s
stage ceiling (0021), and two design choices made completion nearly
impossible:

1. `_maintenance_tick` **terminated** a running build whenever the corpus
   changed under it, and the builder **discarded** a finished build whose
   fingerprint had drifted -- so any ingest during a multi-hour build
   threw the work away and started over.
2. Retries respawned at the **same pace** after a flat 120 s, until the
   0021 loop guard parked the fingerprint until a human forced a build.
3. No stage checkpoints: a killed build restarted from zero. No resource
   awareness: the builder took every core numba would give it.

## The fix (Volmarr's spec: slow, adaptive, self-recovering, autonomous)

New module `build_governor.py` -- plain local heuristics only. No model
calls, no network, nothing off this machine; the pipeline runs correctly
for days with no agent awake. Every decision is appended to a durable
human-readable audit log, `logs/build_governor.log`.

- **Pacing.** The viewer spawns the builder with a pace profile
  (`BIFROST_BUILD_THREADS/NICE`): attempt 0 caps BLAS/numba pools at a
  quarter of the cores (max 4) at nice 10 (+ idle IO priority). The
  builder also runs a cooperative yield gate before every heavy stage:
  while load/MemAvailable say the machine is busy, it waits in
  heartbeated, status-visible sleeps. Other work always wins.
- **Single-flight + coalescing.** A running build is never terminated on
  corpus change; it publishes the graph for the fingerprint it was built
  from. Fingerprint changes during/after a build collapse into ONE
  follow-up build after a debounce window (default 180 s of fingerprint
  stability), never a queue of full rebuilds.
- **Checkpoints.** UMAP coordinates, cluster labels and term sets are
  checkpointed per fingerprint under `.cache/ckpt_<fp>/`; a killed build
  resumes after its last saved stage.
- **Watchdog coordination.** The builder's heartbeat now carries process
  CPU time; the watchdog gained a tier-3 CPU-progress check (a stage
  burning almost no CPU for 900 s is wedged even with a live heartbeat;
  a yielding builder is exempt). The fixed stage ceiling is demoted to a
  6 h backstop -- paced builds are slow by design and are no longer
  killed for it.
- **Adaptive retry ladder.** Failures (stall-kill, crash, error) are
  counted once per build in persisted governor state
  (`.cache/build_governor.json`, survives viewer restarts). Each retry
  waits longer (300 s, 900 s, 2700 s) and runs slower (threads halved,
  nice +3). After 4 attempts the ladder parks; a new fingerprint or a
  forced build re-arms it. No hot loops anywhere.
- **Degrade rule.** Unreadable resource samples degrade to the slowest
  pace. Search and viewer availability outrank graph freshness at all
  times; the viewer never blocks on a build.

The skein (entity) build keeps its H5 supervision unchanged; it did not
contribute to the 2026-12-26 saturation.

## Proof

`tests/test_build_governor.py` (17 tests): ladder monotonicity, governor
state machine (retry-wait, park, re-arm, debounce), checkpoint
round-trip, build_graph resume (second run re-computes nothing), watchdog
tier-3 kill/spare/yield-exempt, parked kick_off refusal + force re-arm.
Live verification on purplelongship is recorded in the commit message and
in `logs/build_governor.log` itself.
