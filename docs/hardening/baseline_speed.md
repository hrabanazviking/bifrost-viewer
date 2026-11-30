# Phase A — Speed Baseline (Second Brain Hardening)

Harness: `scripts/hardening/bench_speed.py` (stdlib + psycopg + httpx only).
Raw machine-readable run: `docs/hardening/baseline_speed.json` (single run, below).
Reproduce: `uv run --frozen python scripts/hardening/bench_speed.py --out run.json`

## Run context (verify-from-disk; every number from the run JSON)

| Field | Value |
|---|---|
| Timestamp | 2026-11-30T11:55:46Z (06:55 EST) |
| Machine | purplelongship |
| Corpus at run | **5,940 documents / 119,226 chunks** (live `count(*)` in-session) |
| pg setting | `hnsw.ef_search = 40` (`SHOW` in-session) |
| Load average | 17.84 / 17.02 / 15.10 at start → 17.58 / 17.05 / 15.19 at end — **the box was hot and shared** (other campaigns running); treat these as a loaded-box baseline, not a quiet-box floor |
| Queries | 8 fixed strings frozen in the harness (Heathen Third Path; graph-builder clustering; Viking hip hop; Runpod checklist; backup strategy; seiðr ritual; Gufo quantization; federation key permissions) |
| Method | SQL paths N=30 after 3 warmup cycles, round-robin over the queries; HTTP N=15 after 2 warmups; graph parse 3 runs; federation N=30 in-process. SQL ran in a read-only transaction against the live DB. The live viewer was not restarted or reconfigured. |

## Results (ms)

| Path | n | p50 | p95 | p99 | min | max | mean |
|---|---:|---:|---:|---:|---:|---:|---:|
| SQL vector NN top-60 (viewer's semantic subquery, exact SQL) | 30 | 13.85 | 20.38 | 22.28 | 4.34 | 22.53 | 12.71 |
| SQL FTS top-60 (viewer's keyword subquery, ts_rank + plainto_tsquery) | 30 | 8.30 | 41.53 | 50.12 | 2.21 | 52.76 | 12.51 |
| SQL full hybrid (both subqueries + RRF fusion, k=12) | 30 | 27.08 | 57.04 | 63.19 | 7.30 | 63.96 | 26.65 |
| SQL document fetch + its chunks fetch | 30 | 180.17 | 201.81 | 204.77 | 131.52 | 205.87 | 176.68 |
| Ollama embed call (per query, measured separately) | 8 | 120.04 | 209.80 | 245.50 | 90.74 | 254.42 | 130.83 |
| HTTP `GET /api/search` vs live viewer (k=12, all 200s) | 15 | 213.92 | 276.08 | 292.84 | 131.63 | 297.03 | 216.01 |
| Graph load: read + JSON-parse `graph_v3_119206_119206.json` | 3 | 4216.38 | 4391.54 | 4407.11 | 3667.59 | 4411.01 | 4098.32 |
| Federation dispatch — **component latency only** (fixture backend, temp-dir store) | 30 | 0.05 | 0.44 | 1.23 | 0.05 | 1.43 | 0.12 |

Reading the numbers:

- **End-to-end search ≈ embed + SQL.** HTTP p50 213.9 ms ≈ embed p50 120.0 ms + hybrid SQL p50 27.1 ms + viewer/HTTP overhead. The Ollama embedding call is the single largest component of search latency — bigger than all SQL combined.
- **FTS has a long tail**: p50 8.3 ms but p95 41.5 ms — per-query variance (term frequency) dominates; the vector path is far steadier (p95 20.4 ms).
- **Document fetch is the slowest SQL path** — with a caveat: the harness deliberately fetches the *largest* document (id 55, **6,072 chunks**, full text of every chunk). 180 ms is a worst-case document, not a typical one.
- **Graph load is ~4.1 s** for the current 91,384,498-byte graph file (sha256 first16 `47f02b9ed3e8a632`, fingerprint `v3_119206_119206`). This is paid on every cold graph read that misses cache.
- **Federation dispatch overhead is negligible** (p50 0.05 ms) against a fixture backend — the dispatcher/auth/audit layer is not where federation time will go; live-corpus federation time will be the backends' (i.e. the search paths above). This row is component latency, **not** a live federation measurement.

## From records only (no synthetic runs)

Graph builds — 346 completed `build_status_*.json` records in `.cache`; longest recorded:

| Fingerprint | Duration | stall_kills |
|---|---:|---:|
| v3_118896_118896 | 2,379.6 s (39m40s) | 0 |
| v3_119197_119197 | 1,566.9 s | 0 |
| v3_118863_118863 | 900.1 s | — |
| v3_117312_117312 | 882.2 s | — |
| v3_118875_118875 | 864.0 s | — |

The current graph (`v3_119206_119206`) took **750.9 s** by its own record (started 2026-11-30T05:53:53, finished 06:06:24, stall_kills 0). Build duration at near-constant corpus size varies ~3× across records (cf. Phase 0 audit's unexplained jump) — consistent with builds running on a hot, shared box.

## NOT MEASURED (and why)

- **Ingest throughput: NOT MEASURED.** No per-batch ingest duration/throughput records exist in `logs/` or `.cache` (the bifrost log carries no ingest timing lines), and campaign rules forbid inventing a synthetic ingest run against the live corpus. A future phase needs ingest instrumentation (per-batch duration + chunk counts in the job ledger) before throughput can be baselined.
- **Live-corpus federation latency: NOT MEASURED.** Only the dispatcher component was timed (fixture backend, per the campaign brief). Wiring federation to the real search backends and timing it end-to-end is a separate measurement.
- **Quiet-box numbers: NOT MEASURED.** Load was ~17 throughout; all figures above are loaded-box values. Re-running the same harness on a quiet box is the cheapest follow-up and the harness is built for exactly that comparison.

## Surprise found while building (not a bench number)

The `.env` `VIEWER_TOKEN` no longer authenticates against the live viewer: in `security/store.py` it is only the *legacy* key, and its grace expiry passed ~59 days before this run (401 on every route). The live owner credential is the security store's `launcher_token` (`SecurityStore.owner_token()`). The harness resolves its HTTP credential the same way the viewer does — env token first, store owner token on 401 — reading it in-process only, never printing it. Flagging for the robustness phase: any tooling still assuming `.env` `VIEWER_TOKEN` works against the live service is silently broken.
