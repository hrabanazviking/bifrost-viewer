# H4 — kg_extract self-correction — slice record

Branch: `yrsa/hardening-h4-kgextract` (worktree `~/ai/hardening-h4`,
from main c0c12f3). One commit; not merged — the coordinator
integrates. No service restarted; kg_extract was NOT run against
the live corpus DB in this slice.

## Before state (Phase A baseline, docs/hardening/baseline_robustness.md P3)

- `kg_extract.py:58-76` (at c0c12f3): `parse_response` fence-stripped,
  then extracted the first `{...}` with a regex and `json.loads`'d
  the substring; on decode error returned None. Only checks: result
  is a dict and entities/relations are lists. No schema validation,
  no entity/relation kind allow-list — valid-JSON/wrong-semantics
  output was stored silently (kind merely lowercased/truncated at
  store time, old :101).
- `kg_extract.py:117-123`: a parse failure marked the chunk
  `failed` in `kg_extraction_progress`.
- `kg_extract.py:162-168`: `pending_chunks` selected only chunks
  with NO progress row — a `failed` chunk was never reselected, so
  one transient malformed reply permanently, silently skipped that
  chunk. Same failure family as the 2026-11-02/03 Skein
  malformed-vocabulary-JSON scar.

## Allow-lists adopted + source

Source: the extractor's own SYSTEM prompt (kg_extract.py, the
"Kinds:" line and the predicate examples), i.e. what the model is
actually asked for; no other kind vocabulary exists in the
codebase for this path (grep: the kind list appears only there).

- Entity kinds (9): person, place, deity, artifact, concept,
  event, group, work, other.
- Relation predicates (9): wields, son_of, located_in, member_of,
  killed, created, ruled, associated_with, part_of.

Honest caveat: the prompt presents the predicates as *examples*
("Examples: ...") of an open "short verbs/phrases" vocabulary.
PLAN H4 mandates an entity/relation kind allow-list, so the
example set is adopted as the allow-list — a deliberate
tightening: a novel predicate now goes to re-ask/quarantine
instead of being stored. If that proves too tight in live runs,
widening RELATION_PREDICATES is a one-line change. Kinds and
predicates are canonicalized before validation exactly as the
old store path canonicalized them (lowercase; predicate
spaces→snake_case), so case variants of allowed values pass.

## Design

- Strict parse (`parse_response`): fence-strip (one surrounding
  fence only), then `json.loads` on the WHOLE reply. No regex
  `{...}` extraction — prose-wrapped JSON is rejected, not
  rescued. Any failure raises ValueError with the reason; the
  function never returns an unvalidated payload.
- Schema validation before storage: `KG_SCHEMA` (top-level
  object, required entities/relations arrays, per-entity
  name+kind, per-relation subject/predicate/object, kind and
  predicate enums = the allow-lists) checked with the S-008
  house validator — `validate_schema` imported from
  `scripts/providers.py` (:230; parse_structured pattern :263)
  by file location, the same loading pattern as
  tests/test_providers.py, with a same-subset fallback if that
  module cannot load. Semantic checks the schema subset cannot
  express follow in `validate_payload`: non-empty names (≤200
  chars), relation endpoints must reference entities in the same
  payload (normalized-name match), no self-relations. Invalid →
  never stored (persist() now only accepts validated payloads
  and no longer carries the old silent per-item drop logic).
- Bounded repair ladder per chunk (`process_chunk`): attempt 1
  as-is; on parse/validation failure ONE re-ask whose prompt
  carries the validation error text; if that fails, the round is
  failed with the last error + last raw reply handed to
  record_failure.
- Retry semantics: `kg_extraction_progress` gains an `attempts`
  column (failed rounds). `pending_chunks` now selects chunks
  with no progress row OR status='failed' with attempts <
  MAX_ATTEMPTS (3) — the rule lives in one pure helper,
  `is_retryable`, mirrored by the SQL and pinned by tests. At
  MAX_ATTEMPTS the chunk is quarantined: progress status
  'quarantined' (never reselected) plus a durable record in the
  new `kg_extraction_quarantine` table (chunk_id, attempts,
  last_error, reply_sha256 — the raw reply is represented by its
  sha256 only, never stored in full). Schema changes live in
  kg_schema.sql and apply via the existing schema_apply() on the
  next normal run.
- Run report: run() counts and prints stored / repaired
  (succeeded after re-ask) / retried (chunks reselected with
  prior attempts > 0) / quarantined / failed (still retryable),
  and returns the dict. stats() now also prints the quarantined
  count.

## Battery (fake fetch + fake store; no live model, no live DB)

tests/test_kg_extract.py — 28 tests, all passing:
- fenced JSON parses and stores; plain valid JSON parses;
  case variants of allowed kinds/predicates pass after
  canonicalization.
- Rejected (ValueError, and ZERO records reach the store — the
  fake store re-validates everything it receives): prose-wrapped
  JSON (explicitly NOT regex-rescued), kind outside the
  allow-list, predicate outside the allow-list, relation endpoint
  not in entities, truncated JSON, empty reply, missing
  top-level keys, non-object JSON.
- A chunk that fails once (truncated) then succeeds on the
  re-ask is stored and counted 'repaired', and the re-ask is
  asserted to carry the first error text; first-attempt success
  is 'stored' with no re-ask.
- A permanently malformed chunk, driven through the module's own
  is_retryable/failure_status rule, is retried exactly
  MAX_ATTEMPTS rounds, ends 'quarantined' with a record carrying
  chunk id, attempt count, last error, and sha256 of the raw
  reply; a transiently failed chunk succeeds on a later round.
- Full repo suite: 409 passed, 7 skipped
  (`uv run --frozen python -m pytest tests/ -q`, 58s).

## Honest note

No live extraction run was made in this slice (per rails). The
new behaviour — strict parse, validation, repair ladder, bounded
retry, quarantine, run report, and the kg_schema.sql additions
(attempts column + quarantine table) — goes live the next time
kg_extract runs under its normal operation, when schema_apply()
applies the schema delta.
