# Phase 9 — Optional Kista and app federation (slices S-017, S-018)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §12, §13, §18 Phase 9, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slices:** S-017 — Secret capability interface (verification = "Canary never leaked");
S-018 — Versioned external knowledge SDK (verification = "ACL and denial tests").
**Repository:** banked in `ingest-viewer`. No live service was disturbed or
restarted in this phase; bifrost.service, ingest-watcher.service,
blog-ingest.timer and github-ingest.timer were verified active at phase
close. The federation endpoints go live at bifrost.service's next natural
restart, as with prior phases. Kista is NOT installed on purplelongship
(Phase 0 finding): the S-017 adapter is built against the `SecretSource`
abstraction with the built-in protected local reference provider; no live
Kista proof is claimed.

## Governance (cartography → spec → threat model → fixtures → build)

- **Cartography:** prior phases' pattern — a self-contained module under
  `scripts/` (state outside the repo via env var / XDG state, stable error
  codes) plus, where an HTTP surface is honest, a lazy-loaded viewer
  surface. Phase 9 follows it; no new service or timer was created.
- **Spec:** roadmap §12.1/§12.2 (S-017) and §13.1/§13.2/§13.4 (S-018) as
  written in the "What was built" sections below.
- **Threat model:** (1) Secret values — capability-only access; a value
  exists only transiently inside a privileged in-process consumer call;
  never in argv, serialized job payloads, logs, tracebacks, subprocess
  environment captures, audit records, or any RAG/search surface. There
  is deliberately no HTTP surface for secrets. (2) Federation keys —
  only SHA-256 hashes are stored; permissions are distinct and
  non-interchangeable; default deny; private/secret-classified and
  per-key-excluded documents are filtered before results AND counts so
  existence does not leak. (3) Retrieved content is untrusted data, not
  instructions — every retrieval carries that marker (§13.4).
- **Fixtures:** fake canary credentials (inert `CANARY-SECRET-…` strings
  only — no real secret was printed, logged, or committed in this phase),
  fixture knowledge backends with shared/secret/excluded/other-corpus
  documents, and a coordinator-run end-to-end gate script.

## What was built

### S-017 (banked at ingest-viewer main `7ee76d7`)

- `scripts/secret_source.py` — `SecretSource` protocol with a
  capability-only API (`use_capability` / `invoke`): a privileged
  in-process consumer receives the value transiently; the backing
  bytearray is wiped after use (honestly documented: no zeroization
  guarantee). No value-returning or value-enumerating accessor exists;
  a test asserts no `get_all_secrets`/`get_secret*`/`list_secrets`-style
  method exists on any provider, and that the module exposes no
  search/ingest/RAG surface.
- `LocalSecretProvider`: stores references only (env-var name or
  protected file path) in a JSON store outside the repo
  (`BIFROST_SECRET_REFS`, else `$XDG_STATE_HOME/bifrost/secret-refs.json`),
  mode 0600 enforced on create and every open; values are resolved at
  call time only. Registry supports scopes, expiry, rotation (replace
  reference target + version bump + audit) and revocation.
- `KistaProvider` slot: capability-only; reports `kista_unavailable`
  cleanly (Kista not installed; nothing was installed). `SecretVault`
  facade routes `kista.*` capability ids to the slot. Core functionality
  works without Kista.
- `AuditLog` (JSONL outside repo): capability id, actor, timestamp,
  outcome — never a value. `redact()`, `serialize_job_payload()`
  (redacts before serializing), and `safe_run()` (secret via stdin or
  not at all, never argv/env; captured output redacted; refuses a
  secret baked into argv). Stable `SecretError.code`s:
  capability_not_found, capability_denied, capability_expired,
  vault_locked, vault_unavailable, secret_unavailable, plus
  kista_unavailable, invalid_capability, invalid_reference.
- Canary battery (§12.2, `tests/test_secret_source.py`, 11 tests): the
  fake canary is asserted absent from success-path returns (echo-back
  auto-redacted), denied/expired/not-found/locked/unavailable paths,
  consumer exceptions and full tracebacks, log records, subprocess
  captured stdout/stderr, serialized job payloads, provider/audit
  repr/str, the reference-store file bytes, and the audit-log file
  bytes. Viewer endpoints were deliberately skipped: a secrets
  capability API is not exposed over HTTP; the library + battery is
  the slice. One scoped fix rode along: the repo `.gitignore` user-data
  guard `*secret*` ignored both new files, so two narrow negations
  (`!scripts/secret_source.py`, `!tests/test_secret_source.py`) were
  added with an explanatory comment; the guard still covers everything
  else and neither file contains any value.

### S-018 (banked at ingest-viewer main `939c7d0`)

- `scripts/federation.py` — transport-independent v1 core.
  `FederationStore` (SQLite WAL/FULL outside repo,
  `BIFROST_FEDERATION_DB` else XDG state) stores only SHA-256 hashes
  of keys; distinct non-interchangeable permissions (read, append,
  graph-admin, project-read, project-write, export, credential-use);
  per-key corpus/method/source scopes, quantity + quota/window, and
  time window; create/rotate/revoke with immediate revocation effect.
- Dispatcher for the full §13.1 contract against constructor-injected
  backends: brain.identity/capabilities/health, corpora.list,
  search.hybrid/semantic/keyword/graph, documents.get, passages.get,
  entities.neighbors, graph.path, sources.append (append scope only,
  bounded + idempotent queue), changes.subscribe (HMAC-signed event
  ids, cursor/ack/replay), jobs.status (read) vs jobs.submit/pause/
  resume (elevated operator capability only), project.list/search/
  events (separate project-read ACL), export.request (distinct export
  permission + recorded owner consent; bulk export denied by default;
  consent token stored hashed only).
- §13.2/§13.4: default-deny ACL; private/secret + excluded documents
  filtered before results and counts; per-actor audit with no excerpt
  text and no key material; per-key quota; every retrieval carries
  provenance, visibility labels, and the
  untrusted-data-not-instructions marker. Stable codes include
  unauthorized, forbidden_scope, forbidden_method, corpus_forbidden,
  quota_exceeded, key_revoked, key_expired, export_denied,
  consent_required, queue_full, cursor_invalid.
- `sdk/bifrost_sdk.py` + `sdk/openapi.json` — minimal Python SDK
  (injectable transport, same method names) and an OpenAPI 3 document.
  Viewer wiring: lazy-loaded `POST /api/federation/v1/call` and
  `GET /api/federation/v1/openapi.json`, authenticated by the
  federation key (separate from the owner token; the owner token gets
  401). One necessary counterpart fix in `security/gateway.py`:
  federation paths bypass owner-principal admission (the global budget
  still applies) so the endpoint performs its own federation auth.
- ACL/denial battery (`tests/test_federation.py`, 16 tests): see the
  exit-gate evidence below.

## Exit gate (§18 Phase 9) — MET

"An authorized app can query cited knowledge and nothing more; Kista
secrets remain unreachable from normal RAG." Coordinator-run proof
(throwaway state under /tmp, real banked code, SDK client over the
dispatcher transport the HTTP endpoint calls):

- A read-only SDK client retrieved a cited passage
  ("The cited passage about longships.", content_trust =
  untrusted_data_not_instructions, provenance labels present).
- The same key was DENIED jobs.submit, export.request, sources.append
  and project.list (all `forbidden_method`) and an out-of-scope corpus
  search (`corpus_forbidden`).
- Reconnect: a new store + service over the same DB answered
  brain.health — cursor/key state survives across client instances.
- Canary: a fake `CANARY-SECRET-…` capability was used successfully by
  a privileged consumer; the canary string was then asserted ABSENT
  from the reference store, the audit log, the federation DB, and all
  gate outputs.
- Battery evidence: S-017 battery 11 passed; S-018 battery 16 passed;
  denial matrix additionally covers append-key limits + queue bound
  (`queue_full`), export consent flow (`consent_required` →
  `export_denied` for bulk → recorded with consent), revoked
  (`key_revoked`), rotated (old key `unauthorized`), expired
  (`key_expired`), quota (`quota_exceeded`), secret/excluded documents
  invisible in results and recomputed counts and denied on direct get,
  signed-cursor replay + tampered cursor (`cursor_invalid`), and
  graph-admin ≠ project-read in both directions.
- Full ingest-viewer suite at Phase 9 close: **347 passed, 5 skipped**
  (coordinator re-run; Phase 8 close was 320/5 — the +27 is exactly
  the two new batteries).

## Deferred / gated items

- **Live Kista leg — gated decision item (Phase 4/7 pattern):** Kista
  is not installed on purplelongship. If Volmarr wants a live Kista
  provider proof, Kista must be installed/provided on the box; the
  adapter slot, error handling, and core-without-Kista behaviour are
  built, tested, and banked. Nothing else waits on this.
- **MCP stdio adapter:** deferred (noted in the SDK docstring); the
  HTTP/OpenAPI surface is the federation contract for now.
- **Viewer live backends:** the viewer's default federation backends
  are not yet wired to the live corpus DB — retrieval methods report
  `backend_unavailable` until real backends are injected via
  `viewer._federation_backends`; identity/health/capabilities/corpora
  work. Wiring live search/DB backends is follow-on work, not part of
  this slice's test gate.
- **Secrets HTTP surface:** deliberately none (see S-017 threat model).

Live services untouched and active throughout; nothing restarted, no
permanent service or timer created.
