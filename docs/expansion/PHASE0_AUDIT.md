# Phase 0 Audit — Reality Inventory and Recovery Baseline

**Campaign:** Bifröst Second Brain Expansion (master roadmap §18, Phase 0)
**Date:** 2026-11-30 · **Machine:** purplelongship (purplelongship, Kubuntu, kernel 7.0.0-42)
**Auditor:** Yrsa's coordinator crew (three parallel read-only facets + S-001 live run)
**Method:** read-only throughout — database sessions opened with
`default_transaction_read_only=on`, git run with `GIT_OPTIONAL_LOCKS=0`,
services inspected but never touched, no build re-run as a diagnostic.
Every number below names its source. No secret value appears in this
document; configuration is reported as presence plus the whitelisted
model/port identities the roadmap itself treats as operational facts.

---

## 1. Headline

| Fact | Value | Source |
|---|---|---|
| Documents | **5,863** | DB `count(*) FROM documents` |
| Chunks | **118,896** | DB `count(*) FROM chunks` |
| Document content-hash coverage | **100 %** (5,863 / 5,863) | DB `count(hash)` |
| Chunk embeddings present | **100 %** (118,896 / 118,896), `vector(768)` | DB aggregates + `format_type` |
| Knowledge DB size | **1,720,792,767 B** (1,641 MB) | `pg_database_size()` |
| Viewer graph (current) | fingerprint `v3_118896_118896`, built 2026-11-30 02:55 ET in 2,379.6 s | `.cache/build_status_v3_118896_118896.json` |
| Skein graph (current) | fingerprint `v1_c48977_48977_d1233_1236`, finished **2026-05-26** — **stale** | DB `skein_build` id 5 |
| Dedicated backup drive | **none attached or configured** | `lsblk` / `df` |
| Phase 0 backup | `~/ai/backups-phase0-2026-11-30`, 5,116 files, SHA-256 verified | §7 below |

The roadmap's owner-reported baseline (§0: 2,757 documents / 67,761
chunks) is superseded by reality: the corpus has more than doubled since
that table was written. The viewer chunk graph is current as of tonight;
the Skein entity graph is six months and ~70,000 chunks behind.

## 2. Inventory (roadmap §2.1, item by item)

### 2.1 Repositories, lockfiles, environments

All three repositories: branch `main`, **clean working trees** (porcelain
empty), `requires-python = ">=3.13"`, project venvs on **Python 3.13.13**.
Heads at audit start were the docs/bugs/0021 banks (ingest-viewer
`cb546bd`, skein-kg `02ee036`, skry-kg `515d508`); ingest-viewer advanced
to `153c79b` when S-001 banked during this phase (fetch + remote-diff
before push, `ls-remote` verified).

| Repo | uv.lock size | uv.lock SHA-256 (first 16) |
|---|---|---|
| bifrost-viewer | 160,859 B | `7b0556c3fe6d3ec0` |
| skein-kg | 38,798 B | `77e4c29d96a24519` |
| skry-kg | 38,797 B | `424e53198eb0337b` |
| ingest (subproject) | 490,249 B | `c6fdcff474dd769b` |

The ingest subproject is a directory of bifrost-viewer, not a separate
repo. The two feeder programs (blog-ingest, github-ingest) are plain
directories running on the system Python 3.14.4. Repo bulk is dominated
by environments and caches, not source: ingest-viewer 8.5 GB total of
which `ingest/.venv` is 8.2 GB; github-ingest 15 GB of which `cache/`
(downloaded repo checkouts, 64,701 files) is effectively all of it.

### 2.2 Corpus and embeddings

- Ingest range: 2026-05-18 → 2026-11-29. Content types: markdown 5,799,
  web/markdown 26, json 17, jsonl 9, yaml 6, txt 5, py 1.
- `documents.source` stores one path/URL per document (5,817 distinct
  values for 5,863 documents), so a per-source-system breakdown is not
  meaningful; grouped by path family: 5,833 documents arrived via the
  inbox tree, 26 via http URLs, 4 other.
- Documents carry a UNIQUE `hash` (100 % populated). **Chunks have no
  hash column at all** — chunk-level hash coverage does not exist in
  this schema.
- Embeddings: uniformly 768-dimensional, none missing. Index
  `chunks_embedding_hnsw` (HNSW, `vector_cosine_ops`) exists on
  `chunks.embedding`; `skein_entities.embedding` has **no vector index**.
- **Embedding-model identity is not stored in the database** — no model
  column or metadata on any table (`documents.metadata` is `{}` for all
  but one document). Identity is a runtime configuration fact only:
  the viewer is configured for embed model `nomic-embed-text` and chat
  model `llama3.2:3b` (whitelisted `.env` values, S-001 live run), and
  the Ollama instance the viewer points at reports exactly those models
  plus `phi3:mini` via `/api/tags`. A second Ollama store on the same
  machine (system service, ~33 GB) holds six different models (the
  gemma4 family) — two model stores, two purposes; only the viewer's
  instance embeds the corpus.
- Largest relations: `chunks` 1,166 MB total (heap 152 MB — the HNSW
  index dominates), `skein_entity_chunks` 392 MB, `skein_entities`
  59 MB, `skein_relations` 12 MB, `documents` ~2.8 MB.

### 2.3 Skein state

- Five recorded builds (`skein_build`); the latest, id 5, finished
  **2026-05-26 09:48 ET** with 8,586 entities / 26,339 edges. Live table
  counts match build 5 exactly — nothing newer has ever persisted.
- The live graph: **8,586 entities** (top kinds: concept 2,737; work 786;
  artifact 651; event 437; person 430), **26,339 relations** (top
  predicates: created 5,195; depicted_as 3,708; synonym_of 2,979;
  defeated 2,772), **2,302,776** entity↔chunk evidence links, 90,173
  evidence chunk references carried on relations (100 % of relations
  carry evidence).
- **Staleness:** build 5's fingerprint encodes 48,977 chunks / 1,233
  documents — about 41 % of today's corpus. Two later rebuild attempts
  **failed and preserved the old graph** (from `logs/skein_build_*.log`):
  2026-11-02 vocabulary discovery failed for 1,571/1,653 documents;
  2026-11-03 for 2,419/2,533 documents, overwhelmingly "Malformed
  vocabulary JSON" from the chat model. Failure counts exist **only in
  the log files** — `skein_build.stats` records entity/edge counts only,
  and no model name or version is recorded for any build.
- The cached entity graph (`.cache/skein_graph_v1_c48977_48977_d1233_1236.json`,
  4,102,973 B; 8,586 nodes / 26,339 links / 320 kinds) was written
  2026-09-30 — that is the viewer's 31-second *layout* build of the May
  graph generation, not a newer Skein build. The two dates describe two
  different artifacts of one generation.
- Legacy `kg_*` extraction is dormant: 366 entities, 176 relations,
  progress 202 done / 7 failed (`parse_failed`) — all on 2026-05-18;
  118,687 of 118,896 chunks have no `kg_extraction_progress` row.

### 2.4 Bifröst caches and graph builds

- `.cache/`: 1,371 files, ~95 MB. Composition: 1,369 `build_status_*.json`
  (stage counts at audit time: **done 340, superseded 1,028**, one
  in-flight, one stale v2-era file), exactly **one** surviving chunk
  graph payload, and the entity graph above. Older graph payloads are
  not retained — only their status twins remain.
- Tonight's whole-graph baseline (the build that followed the
  docs/bugs/0021 watchdog fix): started 02:15:28, finished 02:55:08 ET,
  **2,379.6 s in one process, `stall_kills: 0`**. Chunk level: 118,896
  nodes, 366,697 links, 107 clusters (52,528 noise nodes). Document
  level: 5,863 nodes, 18,036 links, 0 clusters (by design). Recorded
  parameters: `edge_top_k=4`, `edge_min_sim=0.55`. **No per-stage
  timings and no model identity are recorded in the build artifact** —
  only whole-build start/finish.
- Build-duration trend from status files: ~160–230 s at ~49k chunks,
  864 s at 118,875 chunks (2026-11-29 19:00), 2,379.6 s tonight at
  118,896. The near-3× jump at constant corpus size is unexplained by
  the records (tonight's run shared the machine with incident recovery
  work); flagged as a Phase 2/3 measurement question, not a conclusion.
- During the audit the corpus grew again (118,896 → 118,932 chunks via
  the feeders) and the viewer started the next build on its own — the
  fingerprint-churn behaviour documented in bug 0021 is the system's
  normal response to feeder growth.

### 2.5 Watchers, collectors, queues

- `bifrost.service`: active/running, enabled (started 02:15:27 ET, the
  0021 restart). `ingest-watcher.service`: active/running, enabled.
- Inbox watcher health (`.watch-health.json`): stage idle, pending 0,
  failed 0, blocked 0; `inbox/processed/` holds 5,790 files,
  `inbox/failed/` holds 0.
- blog-ingest and github-ingest are timer-driven oneshots (30-minute
  cadence, timers active/enabled); most recent runs both exited
  **status 0** (2026-11-30 02:44:39 and 02:45:40 ET). Their state files
  update every run (blog `state.json` 317,181 B; github `state.json`
  1,398,304 B).
- API ingest queue (SQLite `access.sqlite3`, `jobs` table): 1 ok,
  1 failed, 0 queued/running. No queue tables exist in Postgres;
  ingest recovery policy is file-based (`ingest/recovery.json`).

### 2.6 Backups, filesystems, integrations, Kista

- **One physical disk**: NVMe 3.6 TB, ext4 root, 2.3 TB free. `/mnt`
  is empty; **no external or dedicated document-backup drive is
  attached or configured**, and before this phase **no database dumps
  or data backups existed anywhere under `~/ai`**. The roadmap §0 note
  "owner-provided large mechanical storage drive, not yet configured"
  is confirmed as-is.
- Google/Drive/OAuth: **integration code absent** from all three repos
  (name search finds only third-party library files inside venvs);
  **no credential files** in the checked locations; no gcloud config.
  Phase 7 starts from zero.
- Kista: **not installed on this machine** — no binary, no user/system
  unit, no `~/.kista`. Kista-named project directories exist elsewhere
  on the box; locked/healthy status cannot be established from here
  (the working vault is a Mimir concern, outside this machine's audit).

### 2.7 Hardware baseline

AMD Ryzen 9 4900HS (8 cores / 16 threads); RAM 38 GiB total
(`MemTotal` 40,465,868 kB), swap 62 GiB; **NVIDIA RTX 2060 Max-Q,
6,144 MiB VRAM**, driver 595.99.02, 1 MiB used at rest; uptime 28 days
at audit time; load < 1 outside graph builds. Ollama system service
listens on the tailnet address port 11434 only (not localhost, nothing
on 11435 at audit time), which is why a shell `ollama list` fails while
the service is healthy — clients must use the configured address.

## 3. Benchmarks (roadmap §2.2 — what Phase 0 could measure without mutation)

| Benchmark | Result | Source / caveat |
|---|---|---|
| Whole graph build | 2,379.6 s total; per-stage timings **not recorded** | tonight's status artifact |
| Vector NN search | 31.0 ms cold / 2.6 ms warm | single-run indicative, read-only session |
| Keyword ILIKE | 6.1 ms | LIMIT early-exit, not a full-scan measure |
| Full-text (tsv) search | 191.2 ms | single-run indicative |
| Document fetch by id | 1.2 ms | single-run indicative |
| Search p50/p95/p99, recall@k | **not measured** | needs a query harness + judged set; method gap recorded for Phase 2 |

## 4. Findings that shape the next phases

1. **The Skein graph is the stale heart of the system.** Six months
   old, ~41 % corpus coverage, two failed rebuilds on malformed
   vocabulary JSON. Phase 3 (incremental Skein) is correctly ordered
   after the job engine; Phase 1's vault should snapshot the current
   `skein_*` tables as the last-good generation.
2. **Single-disk risk.** Live system, caches, and now the Phase 0
   backup all share one NVMe. Until a dedicated drive exists, no
   backup on this machine protects against disk loss.
3. **Provenance gaps are structural, not incidental:** no embedding
   model identity in the DB, no Skein build model/failure records in
   the DB, no per-stage build timings, no chunk-level hashes. Each is
   a small schema/recording fix that later phases should land with
   their work (roadmap promise 9).
4. **Only the newest graph payload survives.** The cache keeps status
   files forever but discards old graph payloads, so "retain prior
   generations" (promise 8) is not yet true for the viewer graph.

## 5. Slice S-001 — delivered

`scripts/inventory.py` in bifrost-viewer (commit `153c79b`, pushed and
`ls-remote`-verified): a read-only inventory command emitting the
§2.1 inventory as JSON on demand — repositories, services, dotenv
presence with whitelisted identities only, DB counts over a read-only
session, cache baselines (latest completed build per family + stage
counts), watchers/collectors, filesystems, Kista presence, hardware
and Ollama. Tests: `tests/test_inventory.py`, 11 tests proving the
no-write invariant (surveyed tree byte-identical), the read-only DB
invariant (SELECT-only behind `default_transaction_read_only=on`), and
secret hygiene (sentinel credentials never emitted; a planted leak is
flagged by key name only). Full suite with the slice: **134 passed,
4 skipped**. The live run's hygiene self-check reported
`secret_values_in_output: 0`. (First live run caught two defects —
a hygiene false positive on the numeric tuning value 0.55 and a
340-entry build list; both fixed with regression tests before banking.)

## 6. Source-preservation backup — delivered

`~/ai/backups-phase0-2026-11-30/` (163 MB): full working trees + `.git`
of all three repos at the HEADs in §2.1 (all clean — zero uncommitted
files, listed explicitly as none), the two feeder directories, the six
live unit files, the 0021 pre-patch copies, the S-001 live inventory
JSON, and a config-presence manifest. **SHA256SUMS.txt covers 5,116
files; `sha256sum -c` verified ALL OK at creation.**
Deliberate exclusions, recorded in the backup's own manifest: `.venv/`
and `__pycache__/` (regenerable from the preserved lockfiles);
`.env` files and the Bifröst security state (secret-bearing — preserved
as path + size + mtime + SHA-256 rows in `CONFIG_MANIFEST.tsv`, never
copied in clear); `github-ingest/cache/` (15 GB of re-fetchable
downloads — size and file count recorded). The knowledge DB was **not**
dumped in Phase 0 (per the phase's preservation scope); its size and
facts are recorded in §1/§2.2 and in the inventory JSON inside the
backup. The DB-inclusive archive is Phase 1's work.

## 7. Phase 0 exit gates (roadmap §18)

| Gate | Verdict | Evidence |
|---|---|---|
| Verified inventory | **MET** | This report + S-001 live run (hygiene 0), every number sourced |
| Source-preservation backup | **MET** (scope: source, not DB) | §6; SHA-256 verified 5,116 files |
| Hardware baseline | **MET** | §2.7 |
| No live data mutated | **MET** | Read-only sessions throughout; the only writes were new artifacts (S-001 code in a worktree, the backup directory, this report). Services untouched; no build re-run as a diagnostic |

## 8. Phase 1 opening position

Start at **S-002** (backup manifest/verify library + GUI preview) and
build the document-archive vault on the patterns Phase 0 proved:
dated directories, SHA-256 manifests verified by re-hashing, and the
config-presence treatment for secret-bearing files. The vault adds
what Phase 0 deliberately excluded: a `pg_dump` of the `knowledge`
database (1.72 GB today), the graph-generation artifacts, and a
**scratch restore rehearsal** into a throwaway database — never the
live one — as the Phase 1 exit demands. Open decisions Phase 1 must
record: the archive lands on the same single NVMe until the owner
provides the dedicated drive (the vault format must treat the drive
as a mount to discover, never a path to assume); the 15 GB feeder
cache and the 33 GB Ollama store are recommended **out** of vault
scope (re-fetchable / re-pullable), with the current `skein_*` tables
explicitly **in** scope as the last-good graph generation.

## 9. What Phase 0 could not establish

- Embedding-model identity *from database state* — it is not recorded
  there; runtime configuration is the only source (§2.2).
- Chunk content-hash coverage — the column does not exist (§2.2).
- Skein per-build failure/model records from the DB — logs only (§2.3).
- Per-stage graph-build timings — the artifact does not carry them (§2.4).
- Search latency percentiles and recall — no harness exists yet (§3).
- Kista status — not installed on this machine (§2.6).
