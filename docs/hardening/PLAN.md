# Hardening — Sliced Plan (priority order)

Every slice names the Phase A baseline number it moves and the
proof that will show it moved. Banking rule: a slice banks only
on harness before/after numbers; accuracy slices must also pass
the golden-set gate (no recall/MRR regression beyond ±0.02 on
any query kind). One slice per commit; fetch + remote-diff
before push; explicit refspec; ls-remote verification. Live
services are never restarted by a slice — code goes live at the
service's next natural restart, and each slice says so.

## H1 — Retrieval truth: title path + result dedupe (Accuracy)
Baseline: title-kind MRR 0.048 / R@60 0.100; hybrid R@60 0.608
with duplicate texts verified crowding judged docs out of
top-60 lists; 33.9% of chunks are duplicate text.
Change (viewer.py hybrid search composition): (a) a title
ranker — documents whose title matches the query contribute
their chunks with a title-match rank fused alongside sem/kw
ranks; (b) result dedupe — at most one chunk per distinct
chunk text (md5) in the fused candidate list, so duplicates
cannot occupy multiple top-60 slots. No stored data changes;
nothing is deleted.
Proof: bench_accuracy.py on the banked golden set, before vs
after — title MRR and R@60 up (target MRR ≥ 0.5, R@60 ≥ 0.8),
overall hybrid R@60 up, phrase/keyword kinds within gate.

## H2 — Chunk content hash + integrity verifier (Accuracy)
Baseline: chunk hash coverage 0% (no column); census was a
one-off harness run.
Change: `ALTER TABLE chunks ADD COLUMN content_hash text`;
batched backfill `md5(text)` (small batches, load-checked,
progress logged, resumable); ingest path computes the hash for
new chunks; `scripts/hardening/verify_integrity.py` — full or
sampled verification (stored hash vs md5(text)), orphan /
continuity / duplicate census as a repeatable command with a
drift report.
Proof: coverage 0% → 100% (count query); verifier full run at
close reports drift = 0; census numbers reproduce the Phase A
anomalies (duplicates 40,428) from the stored column.

## H3 — Golden-set regression gate (Accuracy)
Baseline: the golden set exists (banked JSON) but nothing
fails when retrieval regresses.
Change: `scripts/hardening/check_regression.py` compares a
fresh bench_accuracy run against the banked baseline results
and exits non-zero on regression beyond tolerance; wired into
`scripts/ci.sh` as an opt-in stage (needs DB + Ollama, so not
part of the default unit battery).
Proof: gate green on the current tree; gate red on a
documented injected degradation (e.g. FTS path disabled in a
scratch copy) — both runs recorded in the slice record.

## H4 — kg_extract self-correction (Self-correction)
Baseline (robustness inventory P-map): weak regex parse, no
schema, no kind allow-list; valid-JSON/wrong-semantics stored
silently; `failed` chunks never retried (permanent silent
skip) — the 2026-11-02/03 scar, still live.
Change (kg_extract.py): strict JSON parse (no regex
extraction); schema validation with an entity/relation kind
allow-list (providers.py validate_schema pattern); bounded
repair ladder (strip fences → re-ask once with the error →
quarantine with a recorded reason); failed chunks return to a
bounded retry queue (max attempts, then quarantine — visible,
never silent); a run report counts stored / repaired /
retried / quarantined.
Proof: battery with fixtures shaped like the November
failures — 0 invalid records stored; a chunk that fails once
and succeeds on retry is stored; a permanently malformed
chunk lands in quarantine with its reason; no chunk is
silently skipped.

## H5 — Skein live build supervision (Robustness)
Baseline: live build unsupervised (EXPOSED #1) — no
heartbeat, no staleness rule, no loop guard.
Change (viewer.py skein build spawn/supervision): mirror the
proven graph_builder pattern — a status file with a 20 s
heartbeat independent of stage progress, stage timestamps,
two-tier watchdog (heartbeat-stale = dead; stage-stale beyond
a generous ceiling = stuck), persisted stall_kills loop
guard (refuse respawn at ≥2), build handle recoverable after
a viewer restart (reattach by status file + pid).
Proof: battery — a simulated wedged build is detected and
guarded; a healthy long silent stage is NOT killed (the 0021
regression shape); a viewer restart mid-build leaves the
build supervised, not orphaned.

## H6 — Embedding identity, recorded and enforced (Accuracy)
Baseline: no embedding-model identity stored anywhere; a
model swap silently mixes vector spaces (S-008 built the
EmbeddingIdentity refusal; the live path never calls it).
Change: provenance table recording the corpus embedding
identity (model name from runtime config, dims 768, recorded
as asserted-from-config for pre-existing vectors);
`chunks.embedding_model` stamped for new chunks in the ingest
path; the ingest/embed path refuses (hard error, recorded)
when the configured model differs from the recorded identity.
Proof: census — 100% of chunks carry the recorded identity
(backfill from the asserted record, marked as such); a test
ingest with a mismatched model is refused before any vector
is stored.

## H7 — Query-embedding cache (Speed)
Baseline: Ollama embed call p50 120 ms inside HTTP search
p50 214 ms; identical repeat queries pay it every time.
Change (viewer.py): bounded in-memory cache keyed by
(embedding model, exact query text) for search embeddings —
embeddings are deterministic per model, so invalidation is
exactly "model changed or entry evicted"; size-bounded LRU;
a counter exposed in the search response headers/metrics so
the hit rate is observable, not assumed.
Proof: bench_speed.py HTTP section against a locally launched
instance on a scratch port (real end-to-end; production unit
untouched): repeat-query p50 drops by ~the embed component
(target ≤ 110 ms), first-query p50 unchanged within noise,
SQL sections unchanged (control).

## H8 — Backup freshness self-report (Robustness)
Baseline: vault create/verify are manual-only (EXPOSED #2);
nothing reports vault age or last-verify state.
Change: `scripts/inventory.py` + Observatory gain a backup
freshness panel: newest vault age, last verify result, and a
loud STALE flag past a threshold — detection inside existing
surfaces. Creating vaults stays a manual/operator act
(Household Law 8 forbids a new timer without the Jarl's
word; this slice builds the detector, and the campaign
report will carry the timer question to him explicitly).
Proof: the report run against the real vault directories
names the current newest vault's age and verify state
correctly (checked against the vault manifests on disk) and
flags a synthetic old vault as STALE.

## H9 — Crash-loop guard + dead-token loud failure (Robustness)
Baseline: bifrost.service + ingest-watcher.service carry
`StartLimitIntervalSec=0` + `Restart=on-failure` (unbounded
respawn); the legacy .env token fails silently (401s).
Change: repo systemd units gain StartLimitIntervalSec +
StartLimitBurst (live unit files updated in the same slice;
takes effect at next daemon-reload/restart — recorded, not
forced); viewer startup logs a loud warning when the env
token is present but legacy-expired, naming the live
credential source (no behaviour change to auth itself).
Proof: `systemd-analyze verify` clean on both units; the
warning fires in a test with an expired legacy token and is
absent with a valid one; unit files in repo and live match.

## Backlog (measured, not sliced — with the reason)
- Graph parse 4.2 s: a compiled/compact graph cache needs a
  dependency or format decision; the number is banked and the
  indictment stands for the next campaign round.
- Ingest throughput: no records exist and a fair synthetic
  run needs a scratch-DB window on a quieter box; the harness
  gap itself is the finding.
- Stored-corpus dedupe (33.9%): retrieval-side dedupe is H1;
  destroying stored duplicates is data destruction and waits
  for the Jarl's explicit word.
- Federation live-corpus latency: blocked on the expansion's
  gated backend wiring, not on anything measured here.
