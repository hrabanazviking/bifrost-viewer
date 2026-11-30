# Phase 7 — Google Docs/Drive bridge (slices S-014, S-015)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §10, §18 Phase 7, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slices:** S-014 — Google Drive picker read-only import prototype (verification =
per-user OAuth and pagination); S-015 — Google export/sync conflict prototype
(verification = no silent overwrite).
**Repository:** both slices banked in `ingest-viewer`. No live service was
disturbed or restarted in this phase; bifrost.service, ingest-watcher.service,
blog-ingest.timer and github-ingest.timer were verified active at phase close.
The Google Bridge endpoints go live at bifrost.service's next restart, as with
prior phases.

## OAuth investigation (roadmap §10.3, §18 task 1)

The roadmap reports an existing Google developer/OAuth setup connected to
Yrsa. It was searched for locally, twice (Phase 0 audit and again at Phase 7
start, 2026-11-30): **no OAuth client configuration, no token store, no
rclone config, no gcloud config exists on this machine**, and no Google
integration code existed in any of the three repos. Phase 7 therefore starts
from zero, as Phase 0 recorded. Nothing was reused because there was nothing
to reuse; no new Google Cloud project was created (that is the account
holder's act, see the gated item below).

## What was built

### S-014 (banked at ingest-viewer main `f0d46a6`)

- `scripts/google_bridge.py` — bring-your-own OAuth client config loaded from
  the file at `BIFROST_GOOGLE_CLIENT_SECRETS` (outside the repo); absent file
  yields status `not_configured` with plain-language setup-wizard guidance,
  never a crash. PKCE (S256) authorization URLs with state nonce; default
  scope is the narrow `drive.file`; `drive.readonly` is requested only on an
  explicit broad-discovery choice, with the tradeoff stated in status output.
  Code exchange, refresh and revoke run through an injectable urllib
  transport against the Drive v3 / OAuth endpoints (base URLs overridable by
  env config — the same code path serves production and the loopback proof).
- Token store lives outside the repo (`BIFROST_GOOGLE_TOKEN_STORE` else
  `$XDG_STATE_HOME/bifrost/google_tokens.json`), written mode 0600, keyed by
  connection_id; connections carry a pseudonymous local label — account
  email never appears in diagnostics or API output. Expired grants refresh;
  revoked grants mark the connection `revoked` with stable error codes.
- Drive client: `files.list` with full pagination (nextPageToken followed to
  exhaustion), `q` filter builder (name, MIME type, modified time,
  trashed=false), recursive folder traversal with a visited set (shortcut
  loops terminate) and partial-permission tolerance (a 403 folder is marked
  unavailable, the walk continues), native-doc export with MIME negotiation,
  and `changes.getStartPageToken`.
- Picker/import: selection of one file, many files, one folder or many
  folders (recursive option); dry-run returns count/size/permissions preview
  and downloads nothing; import records a durable mapping (provider file id +
  revision + content hash), so re-import of an unchanged revision is a no-op
  — zero duplicates. Imported content is hashed and mapped; persisting it
  into Ingest is outside the prototype scope.
- Endpoints (token-gated): GET /api/google/status, GET /api/google/connect,
  POST /api/google/callback, POST /api/google/disconnect,
  GET /api/google/files, POST /api/google/import.

### S-015 (banked at ingest-viewer main `6cd5cad`)

- `scripts/google_sync.py` — sync mapping store per §10.4 (additive tables in
  the same SQLite DB): connection_id, provider_file_id, folder_membership,
  mime_type, remote_revision, local_document_id, local_version_id,
  content_hash, direction, last_sync, result, conflict_state, plus an
  append-only backup table with no delete path — a pre-sync backup of both
  sides is stored before any sync write.
- Export of a workspace draft revision via files.create / files.update,
  revision-guarded end to end: the remote revision is re-read before any
  update and the guard (requiredRevisionId semantics) travels with the
  write; a mismatch refuses the write and records a conflict. Overwrite
  behavior defaults to skip; rename/conflict-copy and new_revision are
  explicit opt-ins, and new_revision is still revision-guarded. Destructive
  overwrite does not exist as a behavior.
- Two-sided change detection: local change = workspace rev/hash differs from
  the mapping; remote change = remote revision differs from the mapping.
  Both changed => conflict, neither side written. One side changed => only
  that direction syncs.
- Sync cursor: per-connection changes feed; the cursor commits only after a
  page is fully applied, so an interruption resumes from the last committed
  cursor with per-file records. An expired cursor (410) flags
  `full_resync_required` — no crash, no silent loss. A 401 marks the
  connection `reauth_required`, recoverable through the S-014 connect flow.
- Endpoints (token-gated): POST /api/google/export, POST /api/google/sync,
  GET /api/google/conflicts, POST /api/google/conflicts/{id}/resolve
  (keep_local | keep_remote | keep_both — keep_remote appends a new
  workspace revision and keep_both creates a conflict copy, so the losing
  side is never deleted), POST /api/google/revoke (OAuth revoke + local
  token deleted + connection marked revoked).

## Evidence

All proofs run the real bridge code over real loopback HTTP against a
Drive v3 + OAuth test server (`tests/_google_fake.py`) implementing
pagination, uploads with a write log, the changes feed and 410 expiry —
the same transport code path the production Google endpoints use.

- S-014 battery: `tests/test_google_bridge.py` + `tests/test_google_bridge_ui.py`
  — 18 passed (coordinator re-run). Pagination exhausts 27 entries in exactly
  3 list requests at pageSize 10; PKCE challenge matches the stored verifier;
  token file mode is exactly 0600; dry-run performs zero downloads/exports;
  import then re-import yields zero duplicates; a bumped revision re-imports
  as updated; no token or client-secret value appears in any API output.
- S-015 battery: `tests/test_google_sync.py` + `tests/test_google_sync_ui.py`
  — 21 passed (coordinator re-run; 39 passed across both Google batteries).
  Centerpiece: with both sides changed, the fake server's write log shows
  ZERO successful update calls for the file and neither side is overwritten;
  a stale revision guard is refused (409) and surfaces as a conflict;
  expired cursor flags full-resync losing nothing; an interrupted page
  leaves the cursor at the last committed token and resumes cleanly.
- Full suite at phase close (coordinator run, 2026-11-30): **306 passed,
  5 skipped** (Phase 6 close was 267 passed, 5 skipped; +39 Google tests).
- Zero credentials in repo: grep over the shipped tree (excluding tests/,
  whose only credential-shaped strings are inert `fake-*` fixtures) for
  access-token, refresh-token and client-secret values returns nothing.
  Token/client-secret values were never printed, logged or committed.
- Live units at phase close: bifrost.service, ingest-watcher.service,
  blog-ingest.timer, github-ingest.timer — all active, none restarted.

## Exit gate (§18) — status

Individual/multi/folder workflows and failure recovery: **validated with
test documents** against the loopback Drive API proof (one/ten/folder
selection, dry-run, import, zero-duplicate re-run, both-sides edit conflict,
guarded export, cursor expiry and interruption recovery, revocation).
Zero credentials in repo: **proven** (grep above).

**Gated decision item (Volmarr's alone):** the live-Google leg — connecting
a real Google account and validating against real Drive documents — cannot
be proven from this machine because no OAuth client exists on it (see the
investigation above). Exactly what is needed: a Google Cloud OAuth client
(installed-app type) created under the account holder's own Google account,
its client JSON placed at the path named by `BIFROST_GOOGLE_CLIENT_SECRETS`,
and one interactive consent pass through GET /api/google/connect by the
account holder. Everything downstream of that consent is built, tested and
banked; no fake live proof was substituted.
