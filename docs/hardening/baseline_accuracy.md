# Phase A — Accuracy Baseline (Second Brain Hardening)

Measured 2026-11-30 on purplelongship against the live corpus
(5,940 documents / 119,226 chunks) with `scripts/hardening/bench_accuracy.py`
(seed 20261130). Full machine-readable results:
`scripts/hardening/accuracy_results.json`; golden set:
`scripts/hardening/golden_set.json`. All DB access was read-only. A second
full run reproduced every retrieval number exactly.

## Method — stated honestly

The golden set is a **self-retrieval** set: 40 documents sampled
deterministically (seeded) across distinct `source` values, with three
queries derived from each document itself — (a) its title, (b) a verbatim
8-word phrase from a middle chunk, (c) its top 4–6 keywords from
title + first chunk. The judged relevant document is the document the query
was derived from (exactly one relevant document per query).

This measures **retrievability** and serves as a **regression gate**: if a
future change makes the corpus worse at finding its own content, these
numbers drop. It is **not** a human-judged relevance benchmark and says
nothing about whether top results are useful answers to real questions.

Retrieval was measured at SQL level using the viewer's own query shapes
(`viewer.py` `_keyword_hits` / `_hybrid_hits`): semantic = cosine `<=>`
top-60 chunks; FTS = `ts_rank` over `plainto_tsquery('english', …)` top-60
chunks; hybrid = the viewer's RRF fusion of both top-60 lists. Chunk hits
were mapped to document ids (deduplicated, order preserved) and metrics
computed at document level. With one relevant document, precision@10 is
capped at 0.10 by construction; **MRR is the more honest headline metric**.

Known harness artifact: phrase queries are built by naive word-splitting,
which splits underscore-joined code identifiers (e.g. `VARS_D3P_fd_…`) into
subwords that `plainto_tsquery` ANDs together but the chunk's tsvector
stores as one token — several FTS phrase misses are this artifact, not a
corpus defect. Stored tsv was verified consistent with chunk text
(0 of 2,000 sampled chunks differ from a regenerated `to_tsvector`).

## Retrieval results (120 queries)

| Path | Kind | R@5 | R@10 | R@60 | P@10 | MRR |
|---|---|---|---|---|---|---|
| semantic | ALL | 0.300 | 0.317 | 0.408 | 0.032 | 0.226 |
| semantic | title | 0.075 | 0.075 | 0.100 | 0.008 | 0.040 |
| semantic | phrase | 0.325 | 0.350 | 0.475 | 0.035 | 0.238 |
| semantic | keywords | 0.500 | 0.525 | 0.650 | 0.053 | 0.401 |
| fts | ALL | 0.383 | 0.417 | 0.433 | 0.042 | 0.366 |
| fts | title | 0.025 | 0.025 | 0.025 | 0.003 | 0.013 |
| fts | phrase | 0.675 | 0.700 | 0.725 | 0.070 | 0.637 |
| fts | keywords | 0.450 | 0.525 | 0.550 | 0.053 | 0.450 |
| hybrid | ALL | 0.508 | 0.525 | 0.608 | 0.053 | 0.422 |
| hybrid | title | 0.075 | 0.075 | 0.100 | 0.008 | 0.048 |
| hybrid | phrase | 0.700 | 0.725 | 0.800 | 0.073 | 0.600 |
| hybrid | keywords | 0.750 | 0.775 | 0.925 | 0.077 | 0.619 |

Headline: **hybrid is the best path on every kind** (overall MRR 0.422 vs
FTS 0.366 vs semantic 0.226) — the viewer's default is the right one.
Semantic-only is the weakest path, including on verbatim phrases
(R@60 0.475), where exact lexical match should dominate.

### The title-query failure is structural, not a tuning miss

Title queries fail on **all** paths (R@60 ≤ 0.10). Diagnosis: **39 of 40
golden titles do not appear verbatim anywhere in their own document's
chunks** — titles are filenames / derived headings, and the viewer's search
considers chunk text only. There is **no title/metadata retrieval path**:
a user who remembers a document's name cannot find it by that name. This is
the single largest accuracy gap found.

### Duplicate crowding

The duplicate-text census (below) explains part of the remaining loss:
identical chunks exist in up to 143 different documents, so top-60 chunk
lists fill with copies belonging to other documents and the judged document
is crowded out (verified on individual failures: e.g. one phrase query with
113 FTS-matching chunks whose own matching chunk ranked beyond the top-60
chunk cutoff).

## Integrity census

| Check | Result |
|---|---|
| Documents / chunks | 5,940 / 119,226 |
| Orphan chunks (no document row) | 0 |
| Documents with zero chunks | 0 |
| chunk_index discontinuities | 0 |
| char_end < char_start | 0 |
| Negative char spans | 0 |
| Embedding dimensions | uniform: 768 on all 119,226 chunks; 0 NULL embeddings |
| Documents NULL/empty hash | 0 |
| Duplicate document-hash groups | 0 |
| Documents metadata NULL | 0 |
| Documents metadata = `{}` | **5,938 of 5,940 (99.97%) — metadata is effectively unused** |
| Distinct sources | 5,894 (source is a per-file path) |
| Content types | md 5,875 · web/markdown 26 · json 17 · jsonl 9 · txt 6 · yaml 6 · py 1 |
| ingested_at range | 2026-05-18 → 2026-11-30 |
| **Duplicate chunk text (full md5 census, not sampled)** | **7,563 groups covering 40,428 chunks (33.9% of all chunks)** |
| — within-document | 160 groups / 492 chunks |
| — cross-document | **7,403 groups / 39,936 chunks**; largest groups: identical chunk in 143 distinct documents |

Structural integrity is excellent — no orphans, no span or index
corruption, uniform embeddings, complete hashes. The data problem is
**duplication**: a third of the corpus is repeated chunk text, almost all
of it across documents (re-ingested copies / shared boilerplate), which
wastes embedding storage, dilutes ranking, and crowds retrieval results.

## Extraction-fidelity proxy (Skein)

Proxy only: string presence, not semantic judgment. Sample: 200
`skein_entity_chunks` links (deterministic md5 ordering, seed 20261130).

| Check | Result |
|---|---|
| Entities / relations / entity-chunk links | 8,586 / 26,339 / 2,302,776 |
| Entity name appears (case-insensitive) in linked chunk text | **54.5%** (109/200) |
| Relations with missing subject entity | 0 |
| Relations with missing object entity | 0 |
| Entities with zero chunk links | 0 |

Example misses (entity → chunk id): Project AIRI → 48536, Midgard → 1961,
Vite → 27541, Smíðja → 43632, Norns → 15267, AGENTS.md → 38774,
Actor → 24873. Referential integrity is perfect, but nearly half of sampled
entity↔chunk links do not contain the entity's name in the chunk text —
links appear to be made by association/co-occurrence beyond literal
mention (or via name variants/diacritics the proxy can't see). Either the
linker over-links, or link semantics are broader than "mentioned in"; the
proxy cannot distinguish — flagged for the Skein phase to judge semantically.

## Structural gaps (confirmed by schema read)

1. **No chunk hash column** — `chunks(id, document_id, chunk_index, text,
   embedding, tsv, char_start, char_end)` has no content hash, so duplicate
   detection, change detection, and dedup require full-text md5 scans like
   the census above.
2. **No embedding-model identity stored** — no column on `chunks` or
   `documents` records which model produced the vectors. Dimensions are
   uniformly 768 today, but a future model swap would silently mix vector
   spaces with no way to audit which chunks came from which model.
3. **No title/metadata retrieval path** — search is chunk-text only;
   document titles (the strongest human handle) are unsearchable
   (title R@60 ≤ 0.10 on every path).
4. **Document metadata unused** — 99.97% of documents carry `{}`.
5. **Massive cross-document chunk duplication** — 33.9% of chunks are
   duplicate text; no dedup at ingest.
