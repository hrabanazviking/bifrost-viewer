# Phase 4 — Local/Cloud/Hybrid Provider Workbench (slices S-008, S-009)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §18, Phase 4; §4, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slices:** S-008 — provider adapter interface and bounded async
 executor (verification = rate/cap/failover tests); S-009 —
 OpenRouter sample mode only (verification = budget and
 data-sharing consent gates).
**Repository:** both slices banked in `ingest-viewer`; this record
 lives beside the Phase 0–3 records. No live service was disturbed
 or restarted in this phase; bifrost.service, ingest-watcher.service,
 blog-ingest.timer and github-ingest.timer were verified active at
 phase close. **No paid cloud spend occurred in this phase** — the
 cloud leg is gated, by design, on the owner's budget decision (see
 "Honest caveat" below).

## What was built

### S-008 (banked at ingest-viewer main `4df2193`)

- `scripts/providers.py` — a provider-neutral `ModelProvider`
  protocol (§4.1: `list_models`, `capabilities`, `estimate_tokens`,
  `estimate_cost`, `health`, `generate_structured`, `embed`,
  `cancel`, `usage`) with request IDs and usage accounting on every
  result. One `ProviderError` carries a stable `kind` taxonomy:
  timeout, rate_limited (with Retry-After), server_error, auth,
  insufficient_balance, unsupported_model, unsupported_format,
  schema_failure, oversized_context, cancelled, safety_refusal,
  transport — plus house additions `budget_exhausted`,
  `embedding_mismatch`, `queue_full`. Only transient kinds are
  retryable; auth is never retried.
- `ModelProfile` (stable model ID, endpoint preference, privacy
  constraints, formats, context/output caps, prices) and a separate
  `EmbeddingIdentity` (model + dimension + vector-space ID). The
  executor hard-refuses any chain step whose embedding identity
  differs — checked before dispatch and again on returned vector
  dimensions (§4.1/§4.4: embedding mismatch = hard refusal).
- `OllamaProvider`: a real httpx adapter (base URL from
  `VIEWER_OLLAMA_URL` only) — `/api/tags`, `/api/chat` with the JSON
  schema passed as Ollama `format` and the response re-validated
  locally before it is returned, `/api/embed` in viewer.py's
  existing call shape. Local cost is 0; resource seconds are
  reported instead. Structured output is validated by a
  self-contained JSON-schema subset validator in the same module —
  no new dependency; malformed output raises `schema_failure` and
  is never returned as valid.
- `BoundedExecutor` (§4.2/§4.5): asyncio worker model with a
  semaphore max-in-flight bound, a queue bound, token-bucket
  requests/minute and tokens/minute limiters, per-request timeout,
  capped exponential backoff with jitter, Retry-After honored on
  429, and cancellation that releases admission slots. The failover
  chain order *is* the §4.2 decision tree — retry same provider,
  alternate provider for the same model, approved alternate model,
  optional local fallback — with every attempt recorded.
- `BudgetLedger`: per-job / per-day / per-month spend ceilings in
  SQLite plus an append-only JSONL audit log, both under
  `BIFROST_PROVIDER_STATE` (else XDG state, mirroring the S-003 job
  store). Cost is estimated before dispatch and the actual usage is
  recorded on every response; at cap the executor raises
  `budget_exhausted` and may only skip ahead to a local step — a
  cloud step is never dispatched past a cap. The audit records
  request IDs, provider, model, tokens, cost and outcome only —
  never prompt/response content, never credentials (asserted by
  test).
- Tests: `tests/test_providers.py`, 21 passed — RPM/TPM throttling,
  concurrency cap (3 of 12 parallel), queue-full refusal, budget
  hard-stop with recorded spend ≤ cap, 5xx failover with the step
  recorded in audit, auth no-retry, local fallback, Retry-After
  respected, transport retry, timeout normalization, cancellation,
  embedding mismatch (both checks), schema failure. Live proof
  against the real local Ollama in the same battery: models
  `phi3:mini`, `llama3.2:3b`, `nomic-embed-text:latest`; structured
  answer `{"answer": "blue"}` schema-valid; embedding dimension 768.

### S-009 (banked at ingest-viewer main `4249e1a`)

- `scripts/openrouter.py` — an `OpenRouterProvider` implementing
  the S-008 protocol in **sample mode only**. Five gate kinds were
  added to the shared taxonomy in `providers.py`
  (`cloud_not_opted_in`, `consent_required`, `consent_mismatch`,
  `sample_limit`, `privacy_unavailable`), and `BudgetLedger.charge`
  was made idempotent per request ID (an adapter and the executor
  may both record one response; it is charged exactly once).
- **Opt-in gate (§4.2, strict no-cloud default):** dispatch requires
  an enabled `openrouter_optin.json` in the provider state dir.
  Absent, disabled or unparseable → `cloud_not_opted_in` raised
  before any HTTP is attempted. Only the explicit owner action
  `create_optin_record` writes one; dispatch never creates it.
- **Data-sharing consent gate (§4.2 preflight):** a run is bound to
  a `ConsentManifest` — per document and excerpt, character counts
  and SHA-256 hashes only on disk; excerpt text exists only in
  memory. A consent record must match the manifest hash: none →
  `consent_required`; a changed manifest → `consent_mismatch`.
- **Sample caps (hard code ceilings; config may only tighten):**
  ≤100 documents per run, ≤100 requests per run, ≤ USD 5.00
  projected per run, §4.3 excerpt shape (≤6 × ≤1,800 chars per
  document) → `sample_limit`. There is deliberately no
  full-deployment path in this slice.
- **Budget gates (§4.2/§4.3):** prices are fetched from the models
  endpoint into a stamped `ModelQuote` (fetch time + payload
  fingerprint as price version; no dollar figure is hardcoded).
  Projected cost is refused pre-dispatch over the run cap or the
  ledger's job/day/month ceilings → `budget_exhausted`; the
  response-reported actual cost is charged to the ledger and
  audited against the quote.
- **Privacy routing:** a `requires_zdr` profile sends
  `provider: {data_collection: "deny"}` and must declare ZDR
  support or is refused `privacy_unavailable`. Embeddings are
  refused (`unsupported_format`) — §4.3 keeps the local
  `nomic-embed-text` space. Error mapping: 429 → `rate_limited`,
  401/403 → `auth`, 402 → `insufficient_balance`, 404 →
  `unsupported_model`, 5xx → `server_error`; unvalidated structured
  output → `schema_failure`, never returned. All gates live inside
  the provider, so direct calls and executor chains pass identical
  checks.
- Tests: `tests/test_openrouter.py`, 27 passed — all through
  `httpx.MockTransport` with realistic OpenRouter payloads (zero
  real spend): pre-HTTP refusal with transport call count 0 for
  every gate, consent-for-A does not authorize B, forecast and
  dispatch projection caps, ledger ceilings across runs, document
  #101 and configured caps, ZDR send/refuse, happy path with
  actual-cost reconciliation against the stamped quote, executor
  charges-once, executor 401-not-retried, and a canary test grepping
  the whole state dir and every error string to prove the API key
  appears nowhere. Live keyless proof (public, free): `GET
  https://openrouter.ai/api/v1/models` → HTTP 200, 472 models;
  through the adapter's own code, `list_models()` → 472 and
  `fetch_quote` returned a stamped quote (price version
  `openrouter-models:30b62f690d96`).

## Exit gate (§18 Phase 4) — MET, with the cloud leg honestly gated

Roadmap exit: "50–100 document local/cloud/hybrid samples pass
quality, privacy, cost and failure gates before full deployment."
Proven by a coordinator-run sample (script kept outside the repo;
state under `/tmp/phase4-gate-state` on purplelongship) driving 50
synthetic documents through the banked `BoundedExecutor` with a
vocabulary-style JSON schema, 2026-11-30:

- **Local mode** (Ollama `llama3.2:3b`): 50/50 completed, 50/50
  schema-valid with non-empty keywords, all at failover step 0,
  wall 49.4 s, job spend 0.0, 50 audit entries, all outcomes `ok`.
- **Hybrid mode** (chain: OpenRouter step → Ollama fallback, with
  **no opt-in record present**): 50/50 completed, 50/50
  schema-valid, **all 50 served at failover step 1** after the cloud
  step was refused `cloud_not_opted_in` pre-HTTP — the audit holds
  100 entries with outcomes {`cloud_not_opted_in`, `ok`}, job spend
  exactly 0.0, wall 48.8 s.
- **Quality gate:** every returned record in both modes passed the
  slice's own schema validator (the executor never returns
  unvalidated structured output).
- **Privacy gate:** the audit JSONL of both runs contains no
  document content (canary phrase grep: zero leaks); the S-009
  canary test separately proves the API key appears in no state
  file, ledger, audit or error string.
- **Cost gate:** total spend for the whole phase is USD 0.00; every
  cloud dispatch path is refused pre-HTTP unless opt-in, consent
  and budget all pass, and sample caps make a full-corpus cloud run
  impossible in this code.
- **Failure gate:** the hybrid run *is* the failure proof — a hard
  cloud refusal on all 50 documents degraded to local service with
  the refusal recorded per request, alongside the S-008 battery's
  5xx/auth/429/timeout failover tests.

**Honest caveat (the cloud leg):** no real paid OpenRouter
chat/completion call has ever been issued, by design under the
campaign cost rail. Cloud *dispatch* correctness rests on
MockTransport end-to-end runs with realistic payloads plus the live
read-only models/pricing proof above. A real cloud sample — the
remaining step before any "full deployment" language is honest —
needs the owner's decision: create the opt-in record, consent to a
named sample manifest, and set a budget (the code's hard ceiling is
USD 5.00 per sample run; a first real sample of 50 documents
projects well under USD 1 at current small-model prices, quoted
live at run time, never hardcoded). Until then the workbench is
fully functional local-only, and hybrid chains degrade to local
exactly as §4.4 prescribes for "no cloud budget".

## Suite at phase close

Full `tests/` suite, coordinator re-run at phase close:
**220 passed, 5 skipped** (Phase 3 close baseline for this repo was
172 passed / 5 skipped at Phase 2 close; S-008 added 21 and S-009
added 27, skips unchanged). Live services untouched and active
throughout; nothing restarted.

## Next

Phase 5 — Source Watchtower (S-010, S-011).
