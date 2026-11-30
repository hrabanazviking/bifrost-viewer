# H2 Record — Chunk content hash + integrity verifier

Slice H2 of docs/hardening/PLAN.md, executed 2026-11-30 on
purplelongship against the live corpus. Branch:
`yrsa/hardening-h2-chunkhash` (worktree ~/ai/hardening-h2, off
main c0c12f3).

## Insert paths found

Repo-wide grep for chunk INSERTs (viewer.py, scripts/, ingest/,
kg_extract.py, *.sql) found exactly ONE chunk-insert path:

- `ingest/ingest.py::_persist` — `cur.executemany("INSERT INTO
  chunks ...")`. Patched: it now also stores `content_hash`,
  computed by the new `chunk_content_hash()` helper
  (`hashlib.md5(text.encode()).hexdigest()`, matching Postgres
  `md5(text)` on the UTF-8 database).
- `ingest/schema.sql` gained `content_hash TEXT` on chunks plus
  a `chunks_content_hash_idx` index, so fresh installs match.

No other code path inserts into chunks (viewer.py only reads
chunks; kg_extract writes kg_* tables only).

## Changes

- `ingest/ingest.py`: `chunk_content_hash()` helper + hash stored
  at the single insert path.
- `ingest/schema.sql`: column + index for fresh installs.
- `scripts/hardening/backfill_chunk_hash.py`: idempotent
  migration (`ADD COLUMN IF NOT EXISTS`) + keyset backfill on id
  (NULL rows ordered by id, batches of 2,000, one commit per
  batch, progress per batch, load check between batches — pause
  while load1 > 20, resumable, `--dry-run` reports NULL counts
  only and changes nothing).
- `scripts/hardening/verify_integrity.py`: `--full` (SQL-level:
  coverage, drift vs md5(text), orphans, chunk_index
  discontinuities, duplicate census FROM the stored column) and
  `--sample N` (deterministic sample, Python-side recompute).
  Exits non-zero on drift > 0, or coverage < 100% in --full mode.
- `tests/test_hardening_h2.py`: 12 DB-free tests (hash vectors
  incl. UTF-8, load gate, fake-cursor backfill batching /
  resumability / dry-run / idempotence, verifier pure logic).

## Before / after (live DB, sources named)

- Before: column absent. `backfill_chunk_hash.py --dry-run`:
  `column chunks.content_hash MISSING; chunks total=119226
  content_hash NULL=119226 (all)` → coverage 0%.
- Backfill: `backfill_chunk_hash.py` (batch size 2,000) —
  60 batches, 119,226 rows updated, wall time 121.4 s
  (`time` real 2m1.607s), load stayed low (0.25 at start), no
  load pauses triggered.
- After: `verify_integrity.py --full` (exit 0):
  documents 5,940 · total_chunks 119,226 · hashed 119,226 ·
  coverage 100.0% · drift 0 · orphan_chunks 0 ·
  chunk_index_discontinuities 0 · duplicate_groups 7,563 ·
  duplicate_chunks 40,428.
- `--sample 500` (exit 0): drift 0, missing 0.

## Census reconciliation vs Phase A

Exact reproduction, no difference to reconcile: Phase A
(baseline_accuracy.md) reported 7,563 duplicate groups covering
40,428 chunks (33.9%) over a corpus of 5,940 documents /
119,226 chunks. The H2 verifier, computing the census FROM the
stored `content_hash` column, reports the identical numbers
(7,563 / 40,428) and the identical corpus totals (5,940 /
119,226) — the corpus did not grow between Phase A and H2.

## Tests

- New: `tests/test_hardening_h2.py` — 12 passed.
- Full repo suite: `uv run --frozen python -m pytest tests/ -q`
  → 393 passed, 7 skipped.
- Neighbour check `ingest/tests/` under the root venv: 18 passed,
  1 failed — pre-existing environment gap, unrelated to this
  diff: `ModuleNotFoundError: No module named 'unstructured'`
  at ingest.py:171 (the ingest subproject's own dependency is
  absent from the root venv, and the subproject venv cannot
  build on Python 3.14 — spacy 3.8.14 has no cp314 wheel).

## Go-live note

The live DB column is populated NOW (additive, nullable; nothing
deleted, no other schema change). The insert-path code change
goes live at bifrost.service's next natural restart — per plan
rules this slice did NOT restart any service. Until that restart,
any chunk ingested by the still-running old code would land with
a NULL hash; the backfill is resumable/idempotent, so a re-run
of `backfill_chunk_hash.py` after the restart closes any such
gap, and `verify_integrity.py --full` detects it.
