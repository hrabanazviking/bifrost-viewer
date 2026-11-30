# Migration guide — pre-expansion Bifröst → the expanded Second Brain

**Campaign:** Bifröst Second Brain Expansion (master roadmap §19 S-020)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Audience:** an operator moving a pre-expansion Bifröst installation
(the Phase 0 baseline) to the system as banked at S-020.

## 0. The two ends of the migration

**Before (Phase 0 baseline, 2026-11-30 ~03:07 EST):** ingest-viewer
`cb546bd`, skein-kg `02ee036`, skry-kg `515d508`. Corpus at audit:
5,863 documents / 118,896 chunks, embeddings 100% `vector(768)`;
viewer graph `v3_118896_118896`; Skein graph stale (last good build
2026-05-26, ~41% coverage). No data backups existed under `~/ai`;
no Google/OAuth integration; Kista not installed.

**After (S-020 close, 2026-11-30):** ingest-viewer, skein-kg and
skry-kg at the S-020 banked heads recorded in `S020_CLOSING.md`.
Corpus at the S-020 vault: 5,940 documents / 119,226 chunks; viewer
graph generation `v3_119206_119206`; Skein last-good generation
`v1_c48977` preserved in the vault. **No live data was migrated or
mutated by the expansion**: every phase added code, durable side
stores and surfaces around the existing knowledge DB; the DB itself
was only ever read or dumped, never restored over.

**To move an installation:** check out the three repos at the S-020
heads (side by side — ingest-viewer consumes skein-kg/skry-kg as
path dependencies), `uv sync` from each lockfile, keep the existing
`.env` / `VIEWER_DB_URL` configuration, and restart bifrost.service
once, at a moment of the operator's choosing, to bring the banked
endpoints live (§4). Nothing else is required; every new store is
created lazily by its owning module on first use.

## 1. What changed, phase by phase (slices and banked heads)

| Phase | Slices (banked head) | What an operator gains |
|---|---|---|
| 0 — Inventory & baseline | S-001 `153c79b`; record `c2e0fb1` | `scripts/inventory.py` — read-only installed-state audit (no writes, no secret values in output). |
| 1 — Backup vault | S-002 `6b4c860` | `scripts/backup_vault.py` — dated vaults: pg_dump -Fc of the knowledge DB + graph generations + hash-only config manifest; `verify`, `preview`, `rehearse` (scratch restore). `/backups` page + `/api/backups`. |
| 2 — Job engine + Quiet | S-003 `9ad79cb`, S-006 `f136548` | Durable SQLite job ledger (`scripts/job_store.py`), `/api/jobs*` + `/jobs` UI; pause protocol (now / after_stage / emergency) and durable quiet mode that refuses heavy work while search stays up. |
| 3 — Skein v2 | S-004 skein `3ca34cc`, S-005 skein `94265af`, S-007 skein `901066f` | Pure stage contracts (`full_rebuild_v1`), persistent per-document extraction cache (unchanged docs are never re-extracted), staged graph generations with validate-before-publish, atomic pointer switch and rollback. |
| 4 — Provider workbench | S-008 `4df2193`, S-009 `4249e1a` | Provider-neutral `ModelProvider` + bounded executor (rate/cost/failover) over local Ollama; OpenRouter adapter in **sample mode only**, behind opt-in + consent-manifest + hard budget gates (zero spend by default). |
| 5 — Source Watchtower | S-010 `5023b66` (+fix `edf7ec2`), S-011 `690f2bc` (+fix `4753650`) | Source revision IDs and scan history over the existing blog/GitHub collectors; `/watchtower` UI with real last/next/retry from recorded scan runs only. |
| 6 — Workspace + LibreOffice | S-012 `38a3c25`, S-013 `1505b70` | Draft/revision editing service (canonical corpus is read-only to it; publish queues a NEW source through Ingest, only with explicit authorization); sandboxed LibreOffice conversion (macros pinned off, timeouts, size cap). |
| 7 — Google bridge | S-014 `f0d46a6`, S-015 `6cd5cad` | Bring-your-own OAuth Drive picker/import and export/sync with conflict safety (no silent overwrite, ever). Built and proven against a local test server; the live-Google leg is gated (§5). |
| 8 — Project Longhouse | S-016 `815e7a7` | Project registry inside Bifröst (14 object types, status events with evidence, read-only git/GitHub adapters, idea vault); `/longhouse` dashboard + 16 `/api/longhouse…` endpoints. No separate app. |
| 9 — Kista + federation | S-017 `7ee76d7`, S-018 `939c7d0` | Capability-only secret source (`scripts/secret_source.py`) — secret values never enter RAG, logs or job payloads (canary-proven); versioned federation API/SDK (`scripts/federation.py`, `sdk/bifrost_sdk.py`) with per-key scopes and denial-tested ACLs. |
| 10 — Observatory | S-019 `0fc18c5`; record `33d2a80` | `scripts/observatory.py` — activity timeline unifying the phases' real recorded events under an honest taxonomy (live/historical/scheduled/estimated/simulated); DAG dry-run planner, quality profiles v1, claim schema. `/observatory` page. |
| Closing | S-020 | CI (manual-only workflows + `scripts/ci.sh`), this guide, the dependency/license review, full regression + restore gate. |

## 2. New state stores (all outside the repos, created lazily)

| Store | Location / env var | Owner |
|---|---|---|
| Backup vaults | `BIFROST_BACKUP_ROOT` (default `~/ai`), dirs `bifrost-vault-<stamp>-<id>/` | S-002 |
| Job ledger (SQLite WAL) | `BIFROST_JOBS_DB` | S-003/S-006 |
| Provider state + audit JSONL | `BIFROST_PROVIDER_STATE`, `BIFROST_PROVIDER_AUDIT` | S-008/S-009 |
| Watchtower DB (SQLite WAL) | `BIFROST_WATCHTOWER_DB` | S-010 |
| Workspace DB (SQLite WAL) | `BIFROST_WORKSPACE_DB` | S-012 |
| Google bridge DB + token store (0600) | `BIFROST_GOOGLE_DB`, `BIFROST_GOOGLE_TOKEN_STORE`; client config at `BIFROST_GOOGLE_CLIENT_SECRETS` | S-014/S-015 |
| Longhouse DB (SQLite WAL) | `BIFROST_LONGHOUSE_DB` (max active projects `BIFROST_LONGHOUSE_MAX_ACTIVE`, default 3) | S-016 |
| Secret references (0600, references only — never values) + audit | `BIFROST_SECRET_REFS`, `BIFROST_SECRET_AUDIT` | S-017 |
| Federation DB (SQLite WAL) | `BIFROST_FEDERATION_DB` | S-018 |
| Skein extraction cache + generations | skein-kg stores; generations root `BIFROST_GENERATIONS_ROOT` where configured | S-005/S-007 |

Pre-existing configuration is unchanged: `VIEWER_DB_URL`,
`VIEWER_OLLAMA_URL`, `VIEWER_TOKEN`, `VIEWER_SECURITY_DIR`, the
`VIEWER_*` bind/port/TLS variables, and the repo `.env` files.
**No secret value lives in any repo** — the vault's config manifest
is hash-only, and the S-017 canary battery proves values stay out of
logs, payloads and audit files.

## 3. Data migration

None. The knowledge DB schema was not migrated by the expansion;
the corpus grew only through the live system's own ingestion
(5,863 → 5,940 documents between the Phase 0 audit and the S-020
vault). The production Watchtower DB is deliberately **not**
pre-seeded (see §5); the Skein production graph remains the stale
2026-05-26 generation until an operator runs a v2 build — the v2
machinery is proven library code on fixtures (Phase 3 record).

## 4. What goes live at bifrost.service's next restart

The expansion never restarted the live service. Banked in the
viewer and activated by its next natural restart: `/backups` +
`/api/backups` (S-002), `/api/jobs*` + `/jobs` (S-003/S-006),
`/watchtower` + endpoints (S-011), `/api/workspace/…` (S-012),
`/api/google/…` (S-014/S-015), `/api/longhouse…` + `/longhouse`
(S-016), `POST /api/federation/v1/call` (S-018), `/api/observatory…`
+ `/observatory` (S-019). Federation retrieval reports
`backend_unavailable` until backends are wired (§5). The standard
homepage was not modified by any phase.

## 5. Gated items still awaiting Volmarr (nothing here blocks use)

1. **Paid OpenRouter sample** — a real cloud sample needs his word:
   create the opt-in record, consent to a named sample manifest, set
   a budget (code hard ceiling USD 5.00/run). Until then hybrid mode
   degrades to local with zero spend (Phase 4 gate proof).
2. **Live Google OAuth consent** — needs an installed-app OAuth
   client created under the account holder's Google account, its
   JSON placed at `BIFROST_GOOGLE_CLIENT_SECRETS`, and one consent
   pass through `GET /api/google/connect`. Everything downstream is
   built and tested (Phase 7 record).
3. **Kista installation** — Kista is not installed on purplelongship;
   the `KistaProvider` slot reports `kista_unavailable` and the core
   works without it. A live Kista proof needs Kista provided.
4. **Production Watchtower DB seeding** — one operator command via
   the S-010 CLI or the S-011 register endpoint; no production
   UrlList/RSS source is registered yet.
5. **Federation backends wiring** — the viewer federation endpoint
   is ACL-complete; its retrieval backend is injected, not yet wired
   to the live corpus DB.
6. **Dedicated backup drive** — the vault lands on the single NVMe
   (mount-discovered, never an assumed path) until the operator
   connects the big external drive kept for this purpose; the vault
   treats a newly appearing large external mount as its home.

## 6. Rollback

- **Code:** each slice banked as its own commit (heads in §1);
  revert or check out the pre-expansion heads (§0) per repo —
  `git fetch` first, verify with `git ls-remote`. The new stores in
  §2 are additive side files; removing them disables the new
  surfaces without touching the knowledge DB.
- **Data:** restore only ever targets a scratch database
  (`scripts/backup_vault.py rehearse <vault>` proves it; `preview`
  shows what a restore would do). Vaults of record:
  `~/ai/bifrost-vault-2026-11-30T033740-0500-9e50df/` (Phase 1) and
  `~/ai/bifrost-vault-2026-11-30T062621-0500-675a0a/` (S-020 gate) —
  plus the Phase 0 source-preservation archive
  `~/ai/backups-phase0-2026-11-30/` (SHA256SUMS, 5,116 files).
- **Services:** the expansion created no service or timer and
  changed no unit; bifrost.service, ingest-watcher.service,
  blog-ingest.timer and github-ingest.timer run the whole campaign
  untouched.
