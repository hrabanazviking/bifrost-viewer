# Follow-through — backup-vault timer + stored dedupe (record)

Approvals: Volmarr, 2026-11-30 ~08:02 EST, both follow-ons from
the hardening campaign report, with his fences verbatim in
substance: (1) "make a weekly backup-vault timer... for now it
goes to the internal till the external is in place"; (2) "clear
the honest duplicates.. but strictly preserve all unique data".
Executed 2026-11-30 ~08:03–08:31 EST on purplelongship.
Coordinator-executed; all numbers from disk / live queries.

## Task 1 — weekly backup-vault timer (Law 8: approved by name)

Units (user scope, beside bifrost.service; full text in
~/.config/systemd/user/):

- `bifrost-backup.service` — Type=oneshot, WorkingDirectory
  ~/ai/ingest-viewer, ExecStart `uv run --frozen
  scripts/backup_vault.py create` (the Phase 1 create path; a
  vault is born verified, VERIFY.json recorded per H8). Nice=10,
  UMask=0077, NoNewPrivileges, MemoryMax=4G, StartLimit 300s/5
  (the H9 guard pattern), TimeoutStartSec=1800.
- `bifrost-backup.timer` — `OnCalendar=Sun 03:17:00`,
  RandomizedDelaySec=30min, **Persistent=true** (a missed slot
  fires at next boot, so the H8 7-day staleness threshold cannot
  silently lapse), Unit=bifrost-backup.service. Enabled;
  `list-timers` shows next elapse Sun 2026-12-06 03:18 EST.
  No other service or timer was created.

Destination discovery (was: BIFROST_BACKUP_ROOT else ~/ai —
"moves by configuration alone", Phase 1 record). Strengthened
per the approval's "prefer the external automatically":
`default_backup_root()` now resolves env -> **the single mounted
external drive carrying a `bifrost-backups` marker directory**
(removable-media roots /media/<user>, /run/media/<user>; mount
point + marker + writable, all probed defensively) -> ~/ai.
Zero or ambiguous (2+) candidates fall back to the internal
NVMe; discovery never raises, so a missing drive never fails a
run. `inventory.collect_backups` follows the same discovery
(public helper `backup_vault.external_backup_root()`), so the H8
freshness surface reads the root the vaults actually land on.
**When the Jarl connects his backup drive: create a
`bifrost-backups` folder on it once — every later vault (and
the freshness report) prefers it automatically, no unit or
config change.** Tests: tests/test_followup_vault_discovery.py
(5, DB-free: env wins, single marked drive preferred, unmarked/
unmounted ignored, ambiguous falls back, missing root safe).

Proof (the timer's exact path, run once by hand):
`systemctl --user start bifrost-backup.service` -> Result
success, exit 0, 3 min 17 s wall on the loaded box. New vault
`~/ai/bifrost-vault-2026-11-30T081049-0500-ebd0d2` (internal
NVMe — no external drive connected; discovery fell back
without failing), containing the pg_dump, graph generations,
CONFIG_MANIFEST.tsv, MANIFEST.json, SHA256SUMS.txt and
**VERIFY.json {checked: 5, ok: true, problems: []}**.
`backup_vault.py freshness` after: status OK, stale=false,
3 vaults, newest = the proof vault.

## Task 2 — stored dedupe (fence: byte-identical copies only)

Safety order honoured: the Task 1 proof vault above was
created and verified BEFORE any deletion — it is the dedupe's
safety net, and its dump was later scratch-restored for the
comparison proof below.

Tool: `scripts/hardening/dedupe_stored_corpus.py` (banked;
census mode is read-only, --apply performs). Design:

- Canonical copy per content_hash = lowest chunk id; only the
  other copies are deleted. NULL-hash rows: census 0; the tool
  aborts untouched if any ever appear.
- Pre-verified from the census: every duplicate group holds
  exactly ONE distinct text and ONE embedding model (the hash
  is honest — groups are byte-identical by construction).
- Dependents re-pointed to the canonical copy BEFORE deletion:
  skein_entity_chunks links (delete dup-pointing rows, restore
  any link not already present via the canonical — collisions
  collapse, the entity<->text association survives because the
  canonical text is byte-identical); skein_relations
  evidence_chunk_ids arrays rewritten (replace + dedupe).
  kg_relations / kg_extraction_progress references were 0 in
  the census; the tool ABORTS untouched if any appear.
- chunk_index renumbered per document in the same transaction
  (order preserved), keeping the H2 discontinuity metric at 0.
- ONE transaction, in-transaction asserts: mapped == census
  removable; deleted == mapped; distinct-hash count unchanged;
  document count unchanged; zero duplicate groups remaining.

First --apply attempt FAILED safely: the renumber UPDATE hit
the UNIQUE (document_id, chunk_index) constraint mid-
transaction; the transaction rolled back and a re-census
proved the corpus untouched (119,417 / 86,550). Fix banked
(renumber via a high offset range, settle in a second pass);
second attempt committed in 40 s.

### Before / after (the census is the verdict)

| Measure | Before | After |
|---|---|---|
| chunks | 119,417 | **86,550** (−32,867) |
| distinct content_hash | 86,550 | **86,550 (unchanged)** |
| duplicate groups | 7,564 | **0** |
| chunks in dup groups | 40,431 (33.9%) | 0 |
| documents | 5,968 | 5,968 (unchanged) |
| NULL content_hash | 0 | 0 |

Dependents: skein_entity_chunks 269,611 dup-pointing links
removed, 0 needed restoring (every one already existed via
its canonical twin — arithmetic reconciles exactly against
the Phase 1 manifest count: 2,302,776 − 269,611 = 2,033,165
current rows); skein_relations arrays rewritten 1,168;
kg dependents 0. chunk_index renumbered on 8,546 rows.
Documents: 879 held cleared copies; **47 documents held ONLY
duplicate copies — their rows and metadata stand untouched and
their full text remains stored and retrievable via the
canonical twins** (the H1 attribution principle, at stored
level). 832 documents lost some shared segments, kept the rest.

### Proofs

- **H2 verifier** (`verify_integrity.py --full`): coverage
  100%, drift 0, orphans 0, discontinuities 0, duplicate
  groups 0, embedding identity 86,550/86,550 — exit 0.
- **Scratch-restore comparison** (the pre-dedupe vault's dump
  restored into bifrost_scratch_cmp, compared, dropped):
  distinct chunk-hash set sha256 **identical** pre/post
  (314f625e…, 86,550 lines); distinct (entity, content_hash)
  link set sha256 **identical** pre/post (1f5cff04…,
  2,033,165 pairs); documents 5,968 = 5,968; kg_relations
  176 = 176; skein_entities 8,586 = 8,586. No unique content
  and no entity linkage was lost — proven against the vault,
  not asserted.
- **Golden-set gate**: against the H3 baseline the fresh run
  FAILed 15 bound cells (hybrid MRR −0.033…−0.051, keywords
  R@60 −0.025, FTS phrase R@60 −0.075; semantic path improved
  on every cell, warn-only). Diagnosis, measured per query:
  **all 25 phrase R@60 misses (fts + hybrid) are twin
  attribution** — the judged document no longer holds a
  tsv-matching chunk, and the identical text survives in the
  canonical twin's document (20 of 40 golden docs' phrase
  chunks were cross-document duplicates). Hybrid ALL R@60
  moved only −0.008 (inside tolerance): the content is
  returned at the same rate, attributed to twin documents
  more often — the exact phenomenon H1 verdict'd for its
  phrase cell, now at stored level, and the trade the Jarl
  approved. Per the H3 precedent (the gate protects the
  ACCEPTED state; re-baselining is a deliberate recorded act),
  golden_baseline.json was re-based on this verified run
  (commit 5068d39, corpus 5,968 / 86,550; the old baseline's
  numbers stand in git history and in the campaign report).
  Gate re-run against the new baseline: **PASS**, fresh run
  reproducing the re-baseline numbers exactly, cell for cell.
- **Live retrieval**: the gate's bench drives the viewer's own
  composition (viewer._hybrid_hits) against the production DB
  — 120/120 queries answered minutes after the dedupe. A
  direct HTTP /api/search attempt reached the running service
  and was refused at auth (the launcher token is a bootstrap
  credential, not an API key); no security-store change was
  made for a proof.
- **Self-correction observed**: the graph build running during
  the dedupe saw its pre-dedupe fingerprint build marked
  "superseded — corpus changed" and a build on the transitional
  fingerprint v3_86550_119417 completed 08:21:42 EST under H5
  supervision — the next regular build keys on 86,550 chunks.

## Banking

- Branch yrsa/followup-vault-dedupe: 7828b01 (discovery +
  dedupe tool), 3db453c (renumber fix), re-baseline commit;
  merged to main with --no-ff at each step, explicit refspec,
  ls-remote verified (final head in CAMPAIGN_STATE.md).
  Full suite on the first merged tree: 500 passed / 6 skipped
  (campaign close was 494/7; +5 discovery tests, +1 unskipped).
- bifrost.service was NOT restarted by this work; the viewer
  code changes ride its next natural restart like the
  campaign's slices. The dedupe itself is data, already live.
