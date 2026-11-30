# Phase A — Consolidated Baseline (Second Brain Hardening)

Measured 2026-11-30 ~06:55 EST on purplelongship against the live
system, after the Expansion campaign closed (ingest-viewer main
f854766). Corpus at measurement: **5,940 documents / 119,226
chunks**, DB ~1.7 GB. The box was HOT throughout (load ~17,
other campaigns running): every speed number below is a
**loaded-box baseline, not a quiet-box floor**. Harnesses are
committed under `scripts/hardening/`; per-drive detail lives in
`baseline_speed.md`, `baseline_accuracy.md`,
`baseline_robustness.md` beside this file. Raw data:
`baseline_speed.json`, `scripts/hardening/accuracy_results.json`.

## Drive 1 — Speed + efficiency (source: bench_speed.py)

| Path | n | p50 ms | p95 ms | p99 ms |
|---|---:|---:|---:|---:|
| SQL vector NN top-60 | 30 | 13.85 | 20.38 | 22.28 |
| SQL FTS top-60 | 30 | 8.30 | 41.53 | 50.12 |
| SQL full hybrid (k=12) | 30 | 27.08 | 57.04 | 63.19 |
| SQL doc fetch + its chunks | 30 | 180.17 | 201.81 | 204.77 |
| Ollama embed call (own line) | 8 | 120.04 | 209.80 | 245.50 |
| HTTP /api/search (live) | 15 | 213.92 | 276.08 | 292.84 |
| Graph read+parse (91 MB JSON) | 3 | 4,216 | 4,392 | 4,407 |
| Federation dispatch (component) | 30 | 0.05 | 0.44 | 1.23 |

Indictments, in order:
1. **The Ollama embed call (~120 ms p50) is the largest single
   component of search latency** — bigger than the entire hybrid
   SQL (27 ms). HTTP search ≈ embed + hybrid + overhead.
2. **Graph load parses a 91 MB JSON in ~4.2 s** every cold load.
3. FTS has a long tail (p50 8.3 → p95 41.5 ms).
4. Doc fetch is worst-case by construction (largest doc = 6,072
   chunks, full text returned).
5. Graph builds from 346 recorded runs: 750.9 s recent vs
   2,379.6 s worst at near-constant corpus — a ~3× contention
   spread, not a code regression.
6. Federation dispatcher overhead is negligible (0.05 ms);
   federation time will live in its backends (not yet wired to
   the live corpus — expansion gated item).
NOT MEASURED, honestly: ingest throughput (no per-batch timing
records exist anywhere; no synthetic run was substituted),
quiet-box floors, live-corpus federation latency.

## Drive 4 — Data accuracy (source: bench_accuracy.py)

Self-retrieval golden set: 40 documents × 3 query kinds = 120
queries; judged relevant = the source document. This measures
**retrievability and serves as a regression gate** — it is not a
human-judged relevance benchmark, and the doc says so.

| Path | R@5 | R@10 | R@60 | MRR |
|---|---:|---:|---:|---:|
| hybrid (viewer default) | 0.508 | 0.525 | 0.608 | 0.422 |
| fts | 0.383 | 0.417 | 0.433 | 0.366 |
| semantic | 0.300 | 0.317 | 0.408 | 0.226 |

By kind (hybrid): keywords MRR 0.619 / R@60 0.925; phrase MRR
0.600; **title MRR 0.048 / R@60 0.100 — catastrophic on all
paths**, and structural: 39/40 titles appear verbatim nowhere in
their own chunks, and the viewer has **no title/metadata
retrieval path** (chunk text only).

Integrity census — structural integrity otherwise perfect
(0 orphan chunks, 0 zero-chunk documents, 0 chunk_index
discontinuities, 0 char-span anomalies, uniform 768-dim
embeddings, 0 NULL document hashes), with three anomalies:
- **Duplicate chunk text: 7,563 md5 groups covering 40,428
  chunks = 33.9% of the corpus** (7,403 groups cross-document;
  largest group = one chunk text in 143 documents). Verified to
  crowd judged documents out of top-60 result lists.
- **Document metadata is 99.97% empty** (5,938/5,940 = `{}`).
- Confirmed structural gaps: chunks have **no hash column**;
  **no embedding-model identity is stored anywhere** (a model
  swap would silently mix vector spaces); no ingest dedup.

Extraction-fidelity proxy (Skein, string-presence only): entity
name found in linked chunk text in **54.5%** of 200 sampled
entity↔chunk links (of 2,302,776). Referential integrity is
perfect (0 relations with missing endpoints, 0 unlinked
entities). The miss rate means links are broader than literal
mention (or name variants) — a question for semantic judgment,
not a proven error rate.

## Drives 2+3 — Robustness + self-correction (source: baseline_robustness.md)

Grades over 11 long-running components: **SOUND 3, FRAGILE 5,
EXPOSED 2** (+ watch_inbox split SOUND-internals /
FRAGILE-no-external-consumer). The three EXPOSED findings:
1. **Live Skein build supervision is the pre-0021 pattern**:
   spawned on POST, handle held in memory only — no heartbeat,
   no staleness rule, no loop guard (viewer.py:1202,1237–1259).
   A viewer restart orphans it; a wedged build hangs forever.
2. **The backup vault is manual-only**: create/verify exist
   (scripts/backup_vault.py) behind a manual API; nothing ever
   runs them automatically.
3. **kg_extract.py poisons and silently skips**: weak parse
   (regex first-`{...}`, no schema, no kind allow-list) stores
   valid-JSON/wrong-semantics entities silently; a chunk marked
   `failed` is never reselected by pending_chunks — one
   transient malformed reply permanently skips that chunk.

Key structural answer: **the live Skein build runs the OLD
script path** (viewer → `skein` CLI → core.build_skein). The v2
library banked by the expansion (stage contracts S-004,
extraction cache S-005, generations validate-before-publish
S-007) is never imported by the live path — it protects nothing
in production. Also: both long-running services carry
`StartLimitIntervalSec=0` + `Restart=on-failure` (unbounded
crash respawn — the systemd twin of the 0021 loop), and
providers.py schema validation (S-008) is opt-in and unused by
viewer.py, kg_extract.py and skein/core.py.

Existing self-correction, graded: the durable job engine
detects AND remedies (leases/recovery — SOUND); graph_builder
detects AND remedies within its guard (SOUND, the 0021 fix);
generations validate-before-publish + rollback remedies but is
library-only; Watchtower detects drift, remedy is manual;
Observatory detects and displays only; backup verify detects,
runs only by hand.

## Operations-truth finding

The `.env` `VIEWER_TOKEN` is a legacy key whose grace expired
~59 days ago; live auth is the security store's launcher_token.
Any tooling still assuming the env token fails silently (401).
The Phase A harness resolves credentials the way the viewer
itself does; the fact is recorded here so no future tool is
built on the dead key.
