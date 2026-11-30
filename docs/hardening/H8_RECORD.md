# H8 — Backup freshness self-report (Robustness) — slice record

Branch `yrsa/hardening-h8-backupfresh` off origin/main a8e2e06.
Proof date: 2026-11-30 ~07:50 EST, purplelongship, worktree
~/ai/hardening-h8. Detector only — see the timer note at the end.

## Before

Vault create/verify were manual-only (baseline_robustness.md §2.2,
EXPOSED #2): nothing anywhere reported vault age or last-verify state,
so a vault could silently age forever. Worse, on inspection the
hash-verify result was **not persisted anywhere**: `verify_vault`
computed a result and every caller dropped it (`create_vault` checked
it in memory only). The only verification evidence on disk in existing
vaults is the restore *rehearsal* (`RESTORE_REHEARSAL.json` +
manifest `facts.rehearsal`).

## After — where freshness lives

* `scripts/backup_vault.py`
  * `backup_freshness(root=None, *, now=None, stale_after_days=7)` —
    discovers vaults exactly as the vault code does (`bifrost-vault-*`
    under `default_backup_root()`: `$BIFROST_BACKUP_ROOT` else `~/ai`),
    reads each vault's MANIFEST.json only (no hashing, no DB, no
    scratch restore), and reports per vault: path, `created_at` (from
    the manifest, not mtime), age, and last recorded verify evidence;
    plus a top-level `status` (`OK` / `STALE` / `NO_VAULTS`), a boolean
    `stale`, and human-readable `stale_reasons`.
  * `record_verify(vault_dir)` — runs `verify_vault` and persists the
    summary as `VERIFY.json` inside the vault. `VERIFY.json` is vault
    metadata: it is excluded from the manifest artifacts and from
    verify's unlisted-extra check (same treatment as MANIFEST.json),
    so recording one never invalidates a vault (proven by test).
    `verify_vault` itself stays pure/read-only. Wired into the two
    operator paths: the `verify` CLI subcommand and `create_vault`
    (a vault is now born with its verify on record). The viewer's
    manual verify endpoint still calls the pure `verify_vault` —
    viewer.py footprint of this slice is zero, by design.
  * CLI: `backup_vault.py freshness [--root PATH] [--stale-days N]`
    prints the report and exits 1 when stale.
* `scripts/inventory.py` — new `collect_backups(root)` collector and a
  `backups` section in `collect_all`, beside `services`. Read-only
  like every collector (manifests only); the backup root follows the
  vault code's discovery (`BIFROST_BACKUP_ROOT`, else the inventory
  root's parent — `~/ai` in the installed layout, the same directory
  `default_backup_root()` returns there). The inventory command is
  the operator surface; no Observatory/viewer change was needed
  because the inventory JSON is the existing feedstock shape and the
  section is self-describing.

## Threshold + STALE rules (stated, per plan)

* **Age: newest vault older than 7 days → STALE.** Justification: a
  vault is a full ~650 MB dump + graph payloads; the expansion created
  them ad hoc, and a weekly cadence is the loosest interval at which
  a silently-ageing vault is still caught while the loss window stays
  at one week of second-brain growth. Constant:
  `backup_vault.STALE_AFTER_DAYS = 7`, overridable per call / CLI flag.
* **No verification evidence → STALE** (when that vault is the
  newest): an unverified backup is unproven protection. Evidence, in
  preference order: `VERIFY.json` (hash verify, H8+), then the
  recorded restore rehearsal (strictly stronger: restore + row-count
  comparison). With neither, the report says honestly
  `verify.state: "not_recorded"`.
* **Last recorded verification FAILED → STALE.**
* **No vaults at all → status `NO_VAULTS`, `stale: true`** — a clear
  loud state, not a crash and not a silent pass.

## Live proof vs the real vaults on disk

Ground truth read from the manifests on disk first (note: the slice
brief said one real vault; disk holds **two** — a second was created
2026-11-30 06:26 EST after the brief's snapshot):

| vault | manifest created_at (UTC) | artifacts | recorded evidence on disk |
|---|---|---|---|
| bifrost-vault-2026-11-30T033740-0500-9e50df | 2026-11-30T08:43:58.916697+00:00 | 6 | rehearsal ok=true at 2026-11-30T08:43:58.507555+00:00 |
| bifrost-vault-2026-11-30T062621-0500-675a0a | 2026-11-30T11:39:10.609837+00:00 | 6 | rehearsal ok=true at 2026-11-30T11:39:09.698480+00:00 |

(Manifest `created_at` is the post-rehearsal manifest rewrite time —
the rehearsal rebuilds the manifest — so it runs ~13 min after the
directory-name stamp for the second vault. The report uses the
manifest value, as specified.)

`backup_vault.py freshness --root ~/ai` at 2026-11-30T12:50:10Z and
the live `scripts/inventory.py` `backups` section agreed exactly:
status `OK`, stale=false, vault_count=2, newest =
`...062621...675a0a`, created_at `2026-11-30T11:39:10.609837+00:00`,
age_seconds 4259.6 (0.049 days), verify `{state: recorded, source:
rehearsal, ok: true, at: 2026-11-30T11:39:09.698480+00:00}` — every
field matches the manifest / RESTORE_REHEARSAL.json on disk. The
older vault likewise (created 08:43:58.916697Z, age 14771.3 s,
rehearsal ok at 08:43:58.507555Z). Inventory hygiene stayed clean
(secret_values_in_output: 0). No real verify was run against the
production vaults and no vault was created — reads only.

Synthetic STALE proof (in /tmp/h8-proof, never in the real vault
parent): a vault with manifest created_at backdated 30 days and a
fresh VERIFY.json on record reported status `STALE`, reason
"age 30.0 days exceeds the 7-day threshold", CLI exit code 1 —
stale on age alone, exactly as ruled.

## Tests

`tests/test_hardening_h8.py` (8 tests, DB-free, tmp dirs): fresh
verified vault → OK with exact fields; 30-day vault → STALE;
no-verify-record vault → `not_recorded` + STALE; rehearsal counts as
recorded evidence; no vaults (and missing root) → NO_VAULTS;
record_verify persists VERIFY.json without invalidating the vault;
recorded FAILED verify → STALE; inventory carries the backups
section. Full repo suite: **478 passed, 7 skipped**.

## Timer note (Household Law 8)

**No timer was created.** This slice builds the detector only.
Automatic vault creation (and scheduled verification) would need a
new timer/service, which requires the Jarl's explicit word; the
campaign report carries that question to him. Creating vaults stays
a manual/operator act.
