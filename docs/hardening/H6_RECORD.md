# H6 Record — Embedding identity, recorded and enforced

Slice H6 of docs/hardening/PLAN.md, executed 2026-11-30 on
purplelongship against the live corpus. Branch:
`yrsa/hardening-h6-embedid` (worktree ~/ai/hardening-h6, off
origin/main 248020d). The dirty main checkout was not touched.

## Config keys found (verified from code + live .env key names/values)

- Viewer (query-time embeds, viewer.py:237): `VIEWER_EMBED_MODEL`
  in ~/ai/ingest-viewer/.env = `nomic-embed-text`; service URL key
  `VIEWER_OLLAMA_URL`.
- Ingest (store-time embeds, ingest/ingest.py:42):
  `INGEST_EMBED_MODEL` = `nomic-embed-text`, in the state-dir
  ingest.env (`~/.local/state/bifrost/ingest.env`, reached via
  INGEST_ENV_FILE); URL key `OLLAMA_URL`.
- Both name the same model; dims 768 (chunks.embedding is
  vector(768); S-008 `_KNOWN_EMBED_DIMS` in scripts/providers.py
  maps nomic-embed-text → 768). The model NAME is configuration,
  not a secret; no secret values were printed or committed.

## S-008 pattern reused

scripts/providers.py (S-008) defines `EmbeddingIdentity`
(model + dimension + vector_space_id; interchangeable only if
all match) and raises ProviderError(EMBEDDING_MISMATCH) on a
model or dimension mismatch. H6 carries that exact refusal
semantics into the live store path via a new dependency-free
module `ingest/embedding_identity.py` (check_identity /
ensure_embedding_identity / EmbeddingIdentityMismatch naming
both models), because the live ingest path never imports
providers.py.

## Scope decision (recorded per brief)

- STORE time (ingest): hard enforcement — mandatory, implemented.
- QUERY time (viewer ollama_embed): warning-level only. A
  one-shot probe reads the recorded identity and logs a warning
  via `embedding_identity_warning()` if the viewer's
  VIEWER_EMBED_MODEL differs; it never blocks or degrades search.
  The ingest CLI `search` command is likewise query-time and
  left unenforced.

## Changes

- `ingest/embedding_identity.py` (new): provenance DDL +
  fetch/check/ensure. ensure creates the table if absent; if an
  identity is recorded, configured model/dims must match exactly
  or EmbeddingIdentityMismatch is raised; if none is recorded
  (fresh DB) the configured identity is recorded with
  source='recorded-at-ingest'.
- `ingest/ingest.py`: `enforce_embedding_identity()` runs at the
  start of `add()` (via database_retry, which retries only
  psycopg errors — the refusal propagates immediately), BEFORE
  parsing/embedding, so no vector is produced or stored on a
  mismatch; it also additively ensures chunks.embedding_model.
  `_persist` stamps `embedding_model` (= configured INGEST_EMBED_MODEL)
  on every new chunk.
- `ingest/schema.sql`: chunks gains `embedding_model TEXT`;
  new `embedding_identity` table for fresh installs.
- `scripts/hardening/backfill_embedding_identity.py` (new,
  mirrors H2's backfill shape): additive migration (table +
  column, IF NOT EXISTS); records ONE identity row with
  source='asserted-from-config' (honest: pre-existing vectors
  were not stamped at creation; the identity is asserted from
  the runtime config that produced them); refuses if a recorded
  identity differs; keyset backfill on id, batches of 2,000, one
  commit per batch, load check between batches (pause while
  load1 > 20), progress printed, idempotent/resumable,
  `--dry-run` reports only.
- `scripts/hardening/verify_integrity.py`: `--full` gains the
  identity census (identity row contents, % chunks stamped,
  distinct stamped values, chunks stamped with a value != the
  recorded model). Full mode now also fails on: no identity
  recorded, identity coverage < 100%, or mismatched chunks > 0.
- `viewer.py`: warning-level query-time check (above).
- `tests/test_hardening_h6.py` (new): 16 DB-free tests.
- `tests/test_hardening_h2.py`: one assertion relaxed — its
  INSERT-shape regex now matches the prefix, because H6 extends
  that same INSERT with the embedding_model column.

## Before / after (live DB, sources named)

- Before: no embedding-model identity stored anywhere (Phase A).
  `backfill_embedding_identity.py --dry-run`: identity table
  MISSING, chunks.embedding_model MISSING, chunks total=119,347,
  unstamped=119,347 → coverage 0%.
- Backfill run 1 was cut at 63,970 stamped rows by a 125 s
  device-invoke timeout (process killed; batches already
  committed stood — the resumable design working as intended).
  Run 2 (background, log /tmp/h6_backfill.log): identity matched
  (already recorded by run 1), 55,377 rows in 28 batches,
  518.7 s on a hot box (load peaked ~18 from parallel campaigns;
  no load pauses triggered — limit is 20). Total stamped across
  both runs: 119,347; NULL remaining = 0.
- After: `verify_integrity.py --full` (exit 0):
  identity_recorded True · identity_model 'nomic-embed-text' ·
  identity_dims 768 · identity_source 'asserted-from-config' ·
  identity_stamped 119,377 · identity_coverage_pct 100.0 ·
  identity_distinct_values ['nomic-embed-text'] ·
  identity_mismatched_chunks 0 · documents 5,960 ·
  total_chunks 119,377 · content-hash coverage 100.0% · drift 0 ·
  orphan_chunks 0 · chunk_index_discontinuities 0 ·
  duplicate_groups 7,564 · duplicate_chunks 40,431.
  (Corpus grew during the slice — 5,940 docs / 119,226 chunks at
  Phase A → 5,960 / 119,377 — because live ingest kept running;
  the duplicate census grew with it, 7,563→7,564 groups.)
- Identity row recorded_at: stamped by the DB default at run 1
  (2026-11-30, during this slice).

## Enforcement proof

- Unit battery (fake cursor): mismatched configured model raises
  EmbeddingIdentityMismatch naming BOTH models before any row is
  recorded/stamped; dimension mismatch also refused; matching
  model passes; fresh DB records source='recorded-at-ingest';
  backfill refuses to stamp when the recorded identity differs.
- Wiring test: in ingest `add()`, enforce_embedding_identity()
  is called before embed(texts).

## Tests

- New: tests/test_hardening_h6.py — 16 passed.
- H2 neighbour battery: 12 passed (after the regex relaxation
  above). One real bug was found and fixed during the full-suite
  run: the backfill script initially put ingest/ on sys.path,
  which shadowed the repo's `ingest` namespace package and broke
  collection of tests/test_security.py; the script now loads
  embedding_identity.py by path via importlib, no sys.path change.
- Full repo suite: `uv run --frozen python -m pytest tests/ -q`
  → 450 passed, 7 skipped.

## Go-live note

The live DB changes are in effect NOW (additive only; nothing
deleted): the embedding_identity row exists and 100% of chunks
are stamped. The insert/enforcement code goes live at the
services' next natural restart — per plan rules this slice did
NOT restart anything. Until that restart, chunks ingested by the
still-running old code land with embedding_model NULL;
`backfill_embedding_identity.py` is idempotent/resumable and a
re-run after the restart closes any such gap, and
`verify_integrity.py --full` detects it (identity coverage < 100%
fails the run).
