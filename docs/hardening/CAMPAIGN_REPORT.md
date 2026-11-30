# Second Brain Hardening — Final Campaign Report

Commissioned by Volmarr 2026-11-30 ~06:50 EST: massive speed +
efficiency, robustness + stability, smart self-correction, and
data accuracy work on the finished Bifröst expansion. Executed
the same morning: Phase A (measure first) + Phase B slices
H1–H9, all banked on ingest-viewer main, final head **95a139c**
(ls-remote verified), full suite **494 passed / 7 skipped**
(expansion close: 383/5). Live services were never restarted
by this campaign; code slices go live at each service's next
natural restart. The two data slices (H2, H6) and the H9 unit
guard are already live in effect (see below).

## Before / after — the four drives

### Drive 4 — Data accuracy (the headline drive)
| Measure | Before (Phase A) | After |
|---|---|---|
| Hybrid R@60 (golden set) | 0.608 | **0.883** |
| Hybrid MRR | 0.422 | **0.678** |
| Title-kind MRR | 0.048 | **0.754** |
| Title-kind R@60 | 0.100 | **1.000** |
| Chunk content-hash coverage | 0% (no column) | **100%**, drift 0 |
| Embedding-model identity stored | nowhere | table + **100% of chunks stamped** (nomic-embed-text/768) |
| Regression protection | none | golden-set gate in CI (opt-in), proven green + red |
| Integrity verification | one-off census | repeatable `verify_integrity.py` (hash + identity) |

How: H1 added a title retrieval path and content-hash result
dedupe to the viewer's real hybrid composition (the harness
now calls the viewer directly — harness numbers are viewer
numbers). H2 added chunk content hashing + a batched backfill
(119,226 rows, 121 s) + the verifier; the duplicate census
reproduces exactly from the stored column (7,563 groups /
40,428 chunks = 33.9% of the corpus is duplicate text). H6
recorded the embedding identity (marked honestly as
asserted-from-config for pre-existing vectors) and made ingest
REFUSE a mismatched model before storing. H3 re-baselined the
golden set on H1's verified numbers and wired the regression
gate (tolerance 0.02; semantic warn-only for known vector
wobble).

**The one excepted cell, in the open:** phrase-kind R@60 went
0.800 → 0.725 (−0.075, outside the ±0.02 gate) under dedupe.
Diagnosed per-document (H1_RECORD): 4 documents whose only
in-pool chunk is byte-identical to another document's chunk;
dedupe keeps the better-ranked twin, so the user still
receives the identical phrase text, attributed to the twin
document. Among identical texts no principled signal can
prefer the judged copy. Banked as a written verdict with full
ablations (dedupe alone lifts ALL R@60 to 0.875; without
dedupe the title path alone reaches 0.917 but duplicates again
occupy multiple top slots).

### Drive 1 — Speed + efficiency
| Measure | Before | After |
|---|---|---|
| Repeat-query /api/search p50 | 127.9 ms (production, same session) | **29.0 ms** (cached, scratch proof) |
| Embed component of search | ~120 ms paid on every query | paid once per (model, query) |
| Cold-query p50 | ~214 ms (Phase A, loaded box) | unchanged within noise (by design) |

H7: bounded LRU (512) query-embedding cache keyed by (model,
exact query text); invalidation exact by construction;
X-Embed-Cache header + /api/health counters make the hit rate
observable. Proof was real end-to-end against a scratch
instance on the real DB/Ollama; production untouched, scratch
instance + its child verified gone.
Still indicted, not fixed (banked in PLAN.md backlog): graph
JSON parse ~4.2 s per cold load (needs a format/dependency
decision); ingest throughput has never been measurable (no
timing records exist — the gap itself is the finding).

### Drive 2 — Robustness + stability
| Exposure (Phase A grade) | After |
|---|---|
| Live Skein build unsupervised (EXPOSED) | H5: status file + 20 s heartbeat + two-tier watchdog + persisted loop guard + restart reattach |
| Backup vault manual-only, freshness invisible (EXPOSED) | H8: freshness report + inventory section; verify results now persisted (VERIFY.json) |
| Services: unbounded crash respawn (StartLimitIntervalSec=0) | H9: 300 s / burst 5 on both units — **already live** (daemon-reload, no restart) |
| Dead legacy .env token fails silently | H9: loud startup warning naming the live credential source |
| kg_extract poisoning + permanent skip (EXPOSED) | H4 (drive 3) |

H5's watchdog gives kill authority solely to a dead
heartbeat: a healthy build in a long silent stage is never
killed at any stage length (the 0021 rule), a wedged build is
killed and counted, and a third stall is refused at spawn
with the reason surfaced (a human can force).

### Drive 3 — Smart self-correction
H4 rebuilt kg_extract's defences: strict JSON parse (the
regex extraction is gone), schema validation with kind
allow-lists from the extractor's own prompt (9 entity kinds,
9 relation predicates — a deliberate tightening of an open
example vocabulary, recorded), one error-carrying re-ask,
failed chunks retried to a bound (3) and then quarantined
with reason + reply hash — never silently stored, never
silently skipped. Battery: 28 tests, zero invalid records
stored in any November-shaped fixture. H6's identity refusal
and H3's gate are also self-correction: the system now refuses
a vector-space mix-up and refuses a silent recall regression.

## What is live when
- **Already in effect:** H2 + H6 data (hashes, identity,
  stamps — in the DB now); H9's systemd guard (live units).
- **At bifrost.service's next natural restart:** H1 retrieval,
  H5 supervision, H7 cache, H9's token warning.
- **At the next ingest / kg_extract run:** H2/H6 insert-path
  stamping + identity enforcement, H4's new extraction
  behaviour (+ its schema delta). Until then, old-code ingests
  can land unstamped rows; both backfills are idempotent and
  the verifier detects any gap.

## Questions carried to the Jarl (his word required)
1. **Backup vault timer:** H8 built the freshness detector;
  creating vaults automatically needs a new timer, which
  Household Law 8 reserves to his explicit word. A weekly
  vault cadence matches the 7-day staleness threshold.
2. **Stored-corpus dedupe:** 33.9% of chunks are duplicate
  text. Retrieval no longer shows duplicates twice (H1), but
  destroying the stored copies is data destruction — his word
  only. The hash census (H2) makes the evidence exact whenever
  he wants it.

## Honest residuals
- All Phase A speed numbers are loaded-box baselines (the box
  ran hot with parallel campaigns); quiet-box floors were
  never claimed.
- The corpus is alive: it grew 5,940 → 5,960 documents during
  the campaign morning. Golden-gate runs must be judged on a
  settled corpus; re-baselining is a deliberate recorded act
  (H3_RECORD carries the drift proof).
- Skein extraction fidelity (54.5% string-presence proxy)
  remains a semantic question, not a proven error rate; the
  v2 Skein library still protects nothing in production — the
  live path is the old script path, now supervised (H5) and
  with a hardened extractor (H4). Wiring the live path onto
  the v2 library is the largest single remaining robustness
  item and wants its own campaign slice.
- Pre-existing, untouched: ingest/tests under the root venv
  lacks the `unstructured` module (environment gap, H2_RECORD).
