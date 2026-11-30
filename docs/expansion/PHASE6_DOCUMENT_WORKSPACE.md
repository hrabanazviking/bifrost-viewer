# Phase 6 — Bifröst document workspace and LibreOffice (slices S-012, S-013)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §18, Phase 6; §9, §19)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slices:** S-012 — draft/version editing service (verification =
read-only corpus invariant); S-013 — LibreOffice subprocess/UNO
prototype (verification = macros disabled, timeouts enforced).
**Repository:** both slices banked in `ingest-viewer`. No live service
was disturbed or restarted in this phase; bifrost.service,
ingest-watcher.service, blog-ingest.timer and github-ingest.timer
were verified active at phase close. The workspace and LibreOffice
endpoints go live at bifrost.service's next restart, as with prior
phases.
**Exit gate (§18):** no accidental edit of canonical source;
reversible round-trip tested. **Both proven** — see Evidence.

## What was built

### S-012 (banked at ingest-viewer main `38a3c25`)

- `scripts/workspace.py` — `WorkspaceStore` (SQLite WAL,
  synchronous=FULL; path from `BIFROST_WORKSPACE_DB` else
  `$XDG_STATE_HOME/bifrost/workspace.sqlite3`) with drafts (stable
  id, title, source_kind corpus|file|blank, source_ref, sha256
  `source_hash` recorded at creation) and revisions (sequential
  rev_no, content, content_hash, note, parent_rev). Revisions are
  immutable: the store exposes no update/delete for them.
- Drafts are created from blank text, from a server-local file
  (raw bytes hashed; the file is only ever read — `read_bytes` is
  the sole source-file access in the module), or from a corpus
  document (viewer reads title + chunk text with SELECT only and
  records the sha256 of the assembled text).
- Editing is optimistic-concurrency checked: `add_revision` with a
  stale `base_rev` fails with stable code `revision_conflict`.
  `diff` gives a unified diff plus added/removed line stats between
  any two revisions.
- §9.1 publish contract: `publish_payload` refuses without explicit
  authorization (`publish_not_authorized`); when authorized, the
  viewer endpoint queues the revision text through the existing
  Ingest text machinery (real job id returned) as a NEW source —
  publishing never writes the canonical corpus.
- Endpoints (token-gated): GET/POST `/api/workspace/drafts`,
  GET `/api/workspace/drafts/{id}`, POST `.../revisions`,
  GET `.../diff`, GET `.../source-check`, POST `.../publish`.
- Tests: `tests/test_workspace.py` (8) + `tests/test_workspace_ui.py`
  (2), including the end-to-end invariant proof in both: a fixture
  corpus file with known bytes and fixed mtime goes through draft
  creation, multiple revisions, diff, a refused publish and an
  authorized publish — afterwards its bytes, sha256 **and** mtime
  are asserted exactly unchanged, with all revisions living only in
  the workspace DB.

### S-013 (banked at ingest-viewer main `1505b70`)

- `scripts/libreoffice.py` — bounded headless conversion adapter
  over the installed LibreOffice 26.2.7.3 (`/usr/bin/soffice`,
  resolved via `BIFROST_SOFFICE_BIN`/`shutil.which`). Each job runs
  in a per-job sandbox temp dir: the input is COPIED in (the
  original is never opened in place or written), a fresh throwaway
  LibreOffice profile pins **MacroSecurityLevel=3** (strictest;
  macros disabled, no trusted authors), cwd is the sandbox, and
  output is collected from the sandbox only.
- Bounds enforced with stable error codes: process-group kill on
  timeout (`conversion_timeout`), 25 MB input cap
  (`input_too_large`), format allowlist for inputs and targets
  (`format_not_allowed`), missing input (`input_not_found`).
- UNO prototype is real, not probe-only: `read_document_metadata()`
  starts a throwaway headless soffice with a UNO **named-pipe**
  bridge only (no socket, no network listener), macro-disabled
  profile, document loaded ReadOnly/Hidden with
  MacroExecutionMode=0, driven by `/usr/bin/python3` (the repo venv
  cannot import `uno`; `probe()` reports this honestly:
  `uno_importable: true, uno_python: /usr/bin/python3,
  uno_in_process: false`), and tears the process group down.
- Round-trip: `roundtrip_draft()` runs a workspace draft revision
  text → ODT (Writer) → txt; `fidelity_report()` measures exact
  match, difflib ratio and missing/extra lines. Endpoints:
  GET `/api/libreoffice/status`, POST `/api/libreoffice/convert`
  (metadata + sha256 for binaries — binaries never enter SQLite; a
  new draft revision is saved only for text targets when
  `save_as_revision: true`).
- Tests: `tests/test_libreoffice.py` (11), all real soffice runs:
  probe, profile macro pin, allowlist, missing input, size cap,
  hanging-shim timeout (asserts the shim process is dead after the
  kill), txt→odt→txt reversible round-trip through a real draft
  (exact match, ratio 1.0, zero missing/extra lines),
  odt→docx→odt→txt fidelity chain (ratio ≥ 0.8, key lines survive,
  source untouched), a zip-surgeried `.docm` carrying a VBA marker
  payload converting with the marker never created, the UNO
  metadata read (word_count ≥ 10 via the pipe bridge), and the API
  surface. Macro-proof scope is stated honestly in the tests:
  headless `--convert-to` does not auto-run macros in any case, so
  the profile pin is the enforced control and the docm run proves
  the payload stays inert through the full sandboxed pipeline.

## Evidence (coordinator-verified from disk)

- Full ingest-viewer suite at phase close: **267 passed, 5 skipped**
  (coordinator re-run; Phase 5 close was 246 passed / 5 skipped;
  Phase 6 adds 10 workspace + 11 LibreOffice tests).
- Read-only corpus invariant: proven end-to-end in the S-012 tests
  (bytes + sha256 + mtime frozen across the full draft lifecycle)
  and by construction — `scripts/workspace.py` contains no write
  path to any source file and no revision update/delete.
- Reversible round-trip: txt → odt → txt recovered the fixture
  exactly (ratio 1.0) in the S-013 battery.
- Live units at phase close: bifrost.service, ingest-watcher.service,
  blog-ingest.timer, github-ingest.timer — all active, untouched.

## Standing notes

- Production workspace DB is created on first use at the XDG state
  path; nothing in this phase seeds or migrates live data.
- The Phase 4 decision item (paid OpenRouter sample opt-in) remains
  Volmarr's alone and did not block this phase.
