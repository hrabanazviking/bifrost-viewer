# H7 — Query-embedding cache (Record)

Slice H7 of docs/hardening/PLAN.md. Baseline it moves: Ollama embed
call p50 120 ms inside HTTP /api/search p50 214 ms (Phase A,
docs/hardening/baseline_speed.md); identical repeat queries paid
the embed every time.

## Change (viewer.py)

- `QueryEmbeddingCache`: bounded in-memory LRU, **max 512 entries**
  (override: `VIEWER_QUERY_EMBED_CACHE_SIZE`), keyed by
  **(embedding model name, exact query text)** → embedding vector.
  Thread-safe: a lock guards the store/counters (FastAPI/uvicorn
  serves requests on multiple threads); the embed network call runs
  OUTSIDE the lock, so concurrent misses for one key may both embed
  and last-store-wins — harmless, the value is deterministic.
  Hits refresh recency; insertion past the bound evicts the LRU entry.
- `/api/search` now embeds via `cached_query_embedding()` (which
  resolves the module-global `ollama_embed` at call time). Only the
  search query embedding is cached — corpus embeddings never are.
- **Invalidation is exact by construction**: embeddings are
  deterministic per model, and the model name is in the key — a model
  change simply misses and embeds fresh. Query embeddings do not
  depend on corpus state, so there is no corpus coupling and no TTL.
  The only other invalidation is LRU eviction / process restart.
- **Failure behaviour unchanged**: on a miss, an Ollama error
  propagates exactly as before (search falls back to keyword mode,
  degraded=True) and **nothing is cached on error**.
- **Observability**: `/api/search` responses carry
  `X-Embed-Cache: hit|miss` (miss also on the degraded path), and
  `/api/health` gains an `embed_cache` object
  `{hits, misses, hit_rate, size, maxsize}` from the live counters.
  The hit rate is observable, not assumed.

## Tests

`tests/test_hardening_h7.py` (DB-free, fake embed function):
miss→store→hit returns the identical vector with exactly one embed
call; model-name change misses; exact-text key (trailing space
misses); LRU eviction at the bound with recency refresh; error on
miss caches nothing and a retry embeds; 8-thread × 50-call smoke
test — no corruption, counters sum exactly, size ≤ bound; the
viewer-level helper honours a monkeypatched `ollama_embed`.
Full suite: **454 passed, 7 skipped** (`uv run --frozen python -m pytest tests/ -q`).

## Proof (real end-to-end, 2026-11-30 ~07:44 EST)

Method: bench_speed.py's HTTP methodology (timed GET /api/search,
k=12, credential resolved as the harness does — security-store
launcher_token, never printed). The BEFORE column was measured live
in the same session against the production endpoint (port 8731,
uncached code) — not just the Phase A banked numbers. The AFTER
column is a scratch instance of this worktree on loopback port
18731 against the real DB/Ollama, with an isolated COPY of the
security store (the live store's ingest-queue lock is single-owner;
production was never touched). Box was shared (load ~10–11).

| Measurement | Before — prod 8731 (no cache) | After — scratch 18731 (H7) |
|---|---:|---:|
| Cold: 8 distinct queries, first call each, p50 | 180.7 ms | 126.1 ms (all `X-Embed-Cache: miss`) |
| Repeat: same query ×15, p50 | 127.9 ms | **29.0 ms** (all `hit`) |
| Repeat prime (first call of that query) | 170.8 ms (no header) | 91.3 ms (`miss`) |
| Control: brand-new query after repeats | 279.6 ms (no header) | 66.6 ms, header `miss` — paid the embed |
| /api/health embed_cache | absent | hits 15, misses 10, hit_rate 0.60, size 10, maxsize 512 |

Reading: cold latency is unchanged within shared-box noise (the
Phase A banked cold p50 was 213.9 ms under load ~17). Repeat p50
drops by ~99 ms vs the same-session production repeat and ~185 ms
vs the Phase A baseline — ≈ the embed component (120 ms p50) —
landing at 29.0 ms, well under the ≤110 ms target; what remains is
the hybrid SQL (~27 ms Phase A) + overhead. The health counters
account exactly: 10 misses = 8 cold + 1 prime + 1 control; 15 hits
= the 15 repeats. The single control sample is noisy on a shared
box; its `miss` header + the cold-distinct set are the control
evidence that non-repeated queries still pay full price.
Note (H1 caveat): bench_speed.py's SQL sections still use its
copied pre-H1 hybrid replica — untouched by this slice; all numbers
above are HTTP-section measurements against live viewer code.

## Go-live

This code goes live at bifrost.service's next natural restart.
The production service was NOT restarted. The scratch instance
was killed and verified gone: no hardening-h7 processes remain
(its graph-builder child was also killed), port 18731 is closed,
production on 8731 still answers 200.
