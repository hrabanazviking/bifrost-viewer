# Phase 3 — Incremental Skein v2 and Graph Generations (slices S-004, S-005, S-007)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §18, Phase 3; §5, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slices:** S-004 — pure stage output contracts for the old algorithm
(verification = same final graph on fixture); S-005 — persistent
per-document extraction cache (verification = zero unnecessary
re-extract); S-007 — staged graph generation + pointer publish
(verification = safe rollback).
**Repository:** all three slices banked in `skein-kg`; this record
lives in `ingest-viewer` beside the Phase 0–2 records. The old
pipeline in `skein/core.py` is untouched and remains the production
`full_rebuild_v1` path (§5.1); the v2 machinery is additive library
code, verified on fixtures — wiring it into a live incremental build
against the production Postgres corpus is later-phase work, and no
live service was disturbed or restarted in this phase.

## What was built

### S-004 (banked at skein-kg main `3ca34cc`)

- `skein/stages.py` — typed, validated, serializable output contracts
  for every stage of the old algorithm (`VocabularyOutput`,
  `MentionsOutput`, `EmbeddingsOutput`, `EdgesOutput`,
  `PredicatesOutput`, `GraphSnapshot`), each with an explicit
  validator raising `ValueError` on malformed data: sanitized-entity
  checks (via `core._sanitize_entity`), dangling mention keys,
  finite/non-zero/unit-normalized embeddings of consistent dimension,
  canonical `a<b` edges with sim in [-1, 1], predicates restricted to
  the supplied vocabulary with non-empty evidence, and snapshot
  referential integrity. `GraphSnapshot` carries a deterministic
  canonical JSON form and a sha256 `content_hash()`.
- Pure stage functions run the whole old algorithm over in-memory
  data — no database, no network — with an extractor callable
  standing in for the one LLM call per document and an embedder
  callable for predicate snapping, reusing core's own pure helpers
  (`_merge_vocabulary`, `_entity_regex`, `build_edges`, `_unit_rows`,
  span helpers). `run_pure_pipeline` is aliased `full_rebuild_v1`
  (§5.1). An empty/failed vocabulary yields an empty-but-valid
  snapshot, never a partial one.
- Verification (the slice's own): a 3-doc / 6-chunk / 3-entity fixture
  graph composed independently from core's helpers equals the pure
  pipeline's `GraphSnapshot` including hash
  `7c3b181e74d2786f77debc3c8c01b0f71d2097c88eb17d49480be88233679932`,
  identical across repeated runs (determinism). Battery:
  `tests/test_stages.py` 9 passed; full skein suite at banking 56
  passed.

### S-005 (banked at skein-kg main `94265af`)

- `skein/cache.py` — content identity per §5.2: `normalize_chunk_text`
  (NFC + whitespace collapse), `chunk_checksum`,
  `document_content_hash` (title + ordered chunk checksums +
  parsing-settings fingerprint), and `ExtractionKey` covering doc id,
  content hash, source revision, visibility scope, extractor model
  name+version, prompt revision, schema revision, sampling strategy,
  embedding model space and predicate vocabulary version — any change
  to any input is a different key and a cache miss.
- `ExtractionCache`: persistent, stdlib-sqlite3, caller-supplied path.
  Entities are sanitized on write (core's sanitizer/merger) and
  strictly validated on read; a corrupted stored payload reads as a
  miss, never as garbage. Errors live in a separate table: a failed
  extraction is never served as a valid empty result (`get()` returns
  `None`; the failure is visible via `get_error`/`stats()`), while a
  legitimately empty extraction is a valid hit distinct from a miss.
- Manifest per §5.3 steps 2–5: `build_manifest` (per-doc hashes +
  whole-manifest fingerprint — not COUNT/MAX(id)) and
  `diff_manifests` → {added, changed, removed, unchanged}, where
  "changed" covers in-place text edits, retitles, source-revision
  bumps and parsing-settings changes. `extract_with_cache` calls the
  extractor only for misses and returns a run report
  {extracted, reused, failed}.
- Verification (the slice's own): over a 4-doc fixture, run 1 calls
  the extractor once per doc; run 2 unchanged calls it **0** times
  with all 4 reused and identical entities. A chunk edit, retitle,
  revision bump or parsing change re-extracts exactly the one
  affected doc; a model/prompt identity change re-extracts all; a
  failing doc is recorded as an error and retried next run while good
  docs stay reused; close/reopen of the cache file preserves all
  hits. Battery: `tests/test_cache.py` 13 passed; full suite at
  banking 69 passed.

### S-007 (banked at skein-kg main `901066f`)

- `skein/generations.py` — `GenerationStore` (caller-supplied
  directory): generations are immutable records
  (`generations/<id>.json`) carrying the §5.4 fields — id, parent,
  source-manifest fingerprint, model/config versions, status,
  created/published timestamps, snapshot hash. Staging never touches
  the published pointer. `publish()` validates first (stages
  validators + referential integrity + stored-hash match) and
  refuses an invalid generation; the pointer switch itself is a
  temp-file write + `os.replace` + fsync, so it is atomic.
  `rollback()` returns the pointer to the current generation's
  parent or a named prior valid generation, and fails cleanly when
  no prior generation exists. Prior generations remain stored and
  readable after publish and after rollback.
- `diff_generations(old, new)` — added/removed/modified entities and
  relations with names/triples, plus a quality summary (relations
  with evidence, mean evidence per relation, evidence coverage) for
  both generations: delta quality is measured, not asserted.
- Incremental path per §5.3 steps 6–12: per-document contribution
  records with reference counting — retracting a document removes
  only what no other document supports (a shared entity survives
  with reduced mentions; a solely-supported entity and its relations
  are removed). Entity reconciliation merges only on explicit rules
  (identical normalized name, caller alias map, or an alias declared
  in a vocabulary record) — near-names such as "Odin" vs "Odinson"
  are never merged on similarity alone. Entity embeddings are
  recomputed only for affected entities; edges are recomputed for
  affected entities against all entities (both top-K directions,
  via `core.build_edges` semantics); a predicate is reevaluated only
  when its evidence/co-occurrence set changed, otherwise carried
  over. The run report {entities_recomputed, entities_reused,
  predicates_reevaluated, predicates_carried, changed_docs} proves
  the work stayed bounded to the affected set.
- Verification (the slice's own): benchmark equality — after a
  one-document change, the incremental snapshot's `content_hash`
  `e0b562d17cc1f848d6d4e30e74dcab3e85c9584664b56955bd4035a072cf68b2`
  **equals** a fresh `run_pure_pipeline` hash on the changed corpus
  (strict equality, no waiver), in the main scenario and in the
  retraction and untouched-component scenarios. Bounded work in the
  untouched-component scenario: entities_recomputed exactly
  [Alpha, Beta], entities_reused [Delta, Gamma], 1 predicate
  reevaluated / 1 carried. Delta quality on the main scenario: old
  {3 entities, 3 relations, mean evidence 1.0, coverage 1.0} → new
  {3 entities, 2 relations, mean evidence 1.5, coverage 1.0}; delta
  = 2 entities modified, 1 relation removed, 2 relations modified.
  Battery: `tests/test_generations.py` 9 passed; full suite at
  banking 78 passed.

## Exit gate (§18, Phase 3) — MET

- **Unchanged documents incur no redundant model calls:** S-005
  proof — second unchanged run makes 0 extractor calls over 4/4
  reused docs; single-doc changes re-extract only that doc.
- **Previous graph survives a failed build:** S-007 proof — an
  invalid staged generation (orphan relation) fails validation
  (`valid=False, orphan_relations=1`), publish is refused, and
  `current()` is byte-identical before and after (content hash
  `6d6fe88abdf40325a8f4a0634e8be9e5283e34fcc3ea0717b9d4e79c6f680755`).
  Rollback restores that same hash exactly after a later publish.
- **Delta quality measured:** `diff_generations` quality summaries
  and the incremental-vs-full strict hash equality above (old → new:
  mean evidence per relation 1.0 → 1.5, evidence coverage 1.0 → 1.0,
  1 relation removed / 2 modified / 2 entities modified on the
  measured fixture).

## State at phase close (verified from disk, coordinator re-run)

- skein-kg main `901066f` (local HEAD = `git ls-remote origin HEAD`),
  tree clean; full suite re-run by the coordinator after banking:
  **78 passed** (`.venv/bin/python -m pytest tests/ -q`).
- ingest-viewer and skry-kg untouched by this phase's slices
  (heads `2e64dbd` / `515d508` at phase open, ls-remote matched).
- Live units `bifrost.service`, `ingest-watcher.service`,
  `blog-ingest.timer`, `github-ingest.timer` all active at phase
  close; none restarted. `skein/__init__.py` public surface
  unchanged (`{build_skein, neighbors_of, schema_apply}` invariant
  green in the suite).
- Standing caveat: the production Skein graph in Postgres is still
  the stale 2026-05-26 generation; Phase 3 built and proved the v2
  machinery as library code on fixtures. A live incremental build
  (job-engine wiring in Bifröst + a cloned-DB verification per
  §5.1) remains future work for a later phase or its own commission.
