# Phase 1 — Backups and Restore Vault (slice S-002)

**Campaign:** Bifröst Second Brain Expansion (master roadmap §18, Phase 1; §7)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slice:** S-002 — backup manifest/verify library and GUI preview;
verification = scratch restore success.

## What was built

- `scripts/backup_vault.py` — the manifest/verify library and CLI
  (`create | verify | preview | rehearse | list`):
  - Dated, collision-resistant vault names (`bifrost-vault-<ISO stamp
    with UTC offset>-<random>`) and roadmap §7.2 artifact names
    (`Bifrost_full_<stamp>_<short-id>.dump`).
  - `MANIFEST.json` (format v1: scope, creation time, DB facts —
    PostgreSQL version, DB size, per-table counts, source-generation
    fingerprint — and per-artifact size + SHA-256) plus `SHA256SUMS.txt`.
  - Verification re-hashes every artifact and reports missing /
    size-mismatch / checksum-mismatch / unlisted files.
  - The backup destination is **discovered, never assumed**:
    `BIFROST_BACKUP_ROOT` when set, else `~/ai`; free space is checked
    against twice the database size before a dump starts. When Volmarr
    connects the dedicated backup drive he owns for this purpose, the
    vault root moves by configuration alone.
  - Secret-bearing files (`.env`, the live security state under
    `$XDG_STATE_HOME/bifrost`) are recorded as path + size + mtime +
    SHA-256 rows in `CONFIG_MANIFEST.tsv` — never copied in clear,
    never printed. Error strings are scrubbed of the database URL and
    password before they can surface.
- GUI preview surface in the viewer (manual save/verify/restore-preview,
  truthfully labeled): `GET /backups` page (`static/backups.html` +
  `backups.js`), `GET /api/backups`, `POST /api/backups` (manual
  “Back Up Now”, background thread + status), `GET /api/backups/status`,
  `POST /api/backups/{name}/verify`,
  `GET /api/backups/{name}/restore-preview`. Restore from this surface
  is preview-only: restores land in a new scratch database, and a live
  switch requires a second explicit owner confirmation plus a
  pre-restore backup (roadmap §7.5 step 6). Vault names are validated
  (prefix + no path separators) before any filesystem access.
- Tests: `tests/test_backup_vault.py` — 13 passed, 1 skipped in the
  slice battery (the skipped test is the live-DB facts check, which
  the suite harness deliberately pins away from the live database;
  the same facts were verified live by hand, below). Full suite with
  the slice: **147 passed, 5 skipped** (Phase 0 baseline: 134 / 4).

## The vault (real evidence)

- Path: `~/ai/bifrost-vault-2026-11-30T033740-0500-9e50df/` on the
  single NVMe (2.3 TB free) — no dedicated backup drive is attached;
  per the Phase 0 audit this protects against data corruption and
  operator error, not against disk loss, until the drive lands.
- Contents: `Bifrost_full_2026-11-30T033740-0500_f1ecb4.dump`
  (555,967,968 B, `pg_dump -Fc` of the `knowledge` database),
  `graph-generations/` (viewer graph `graph_v3_119014_119014.json`
  91,183,174 B + its build-status twin, and the last-good Skein
  generation `skein_graph_v1_c48977_48977_d1233_1236.json`
  4,102,973 B), `CONFIG_MANIFEST.tsv` (`.env` + security-state rows,
  hash-only), `MANIFEST.json`, `SHA256SUMS.txt`,
  `RESTORE_REHEARSAL.json`.
- Manifest facts at creation: documents **5,883**, chunks **119,014**,
  skein_entities 8,586, skein_relations 26,339,
  skein_entity_chunks 2,302,776 (the current `skein_*` tables, in
  scope as the last-good generation), DB size 1,722,046,143 B,
  PostgreSQL 18.6, source fingerprint `v3_119014_119014`.
- Verification: `verify` after creation — ok, 5 artifacts checked;
  after the rehearsal (which adds its evidence file and rebuilds the
  manifest) — **ok, 6 artifacts checked, 0 problems**. Restore preview:
  verification ok, dump TOC entries 96, expected counts as above.

## Scratch restore rehearsal (the Phase 1 proof)

`scripts/backup_vault.py rehearse` restored the dump with `pg_restore`
into a brand-new scratch database `bifrost_scratch_d37c5e7f`, compared
row counts against the manifest, and dropped the scratch database:

| Table | Expected (manifest) | Restored (scratch) | Match |
|---|---|---|---|
| documents | 5,883 | 5,883 | yes |
| chunks | 119,014 | 119,014 | yes |
| skein_entities | 8,586 | 8,586 | yes |
| skein_relations | 26,339 | 26,339 | yes |
| skein_entity_chunks | 2,302,776 | 2,302,776 | yes |

Evidence: `RESTORE_REHEARSAL.json` inside the vault (`ok: true`,
`scratch_dropped: true`, restored 2026-11-30T08:43:58Z). A follow-up
query confirmed **no `bifrost_scratch_*` database remains**. The live
database was never a restore target; scratch names are validated
against `^bifrost_scratch_[a-z0-9_]+$` before any DDL (unit-tested).

## Defects found and fixed during the slice

1. Source fingerprint was picked by lexicographic sort over build
   status files (`v3_99502…` beat `v3_119014…`). Now derived from the
   graph generation actually copied into the vault.
2. Config-presence rows swept in the repo's `security/` *source code*;
   the secret-bearing state actually lives in `$XDG_STATE_HOME/bifrost`.
   Rows now cover `.env` files plus that state directory only — which
   exposed (3): state files live outside the repo, so repo-relative
   paths raised; outside paths are now recorded absolute.
4. The restore preview counted dump TOC entries from secret-scrubbed
   (500-char-truncated) stdout — 3 instead of 96. The TOC read now
   uses the untruncated output (it carries archive metadata only).
5. Database-URL string surgery broke on this installation's conninfo
   form; admin/scratch connections now use psycopg's `dbname`
   override and `make_conninfo`.

## Phase 1 exit gate (roadmap §18)

| Gate | Verdict | Evidence |
|---|---|---|
| Verified backup (incl. DB dump + graph generations) | **MET** | Vault above; `verify` ok, 6/6 artifacts |
| Successful rehearsal restore | **MET** | Table above; all five counts match; scratch dropped |
| No secrets in Git | **MET** | Vault lives outside the repo; config is hash-manifest-only; `git status` for this slice lists only code, tests, static page, and this record |

**Phase 1 is COMPLETE.** Next in roadmap order: Phase 2 (durable job
engine + Pause for Quiet), slices S-003 then S-006. Standing caveat:
the vault shares the live system's single NVMe until Volmarr connects
the dedicated backup drive; `BIFROST_BACKUP_ROOT` is the only change
needed when it lands.
