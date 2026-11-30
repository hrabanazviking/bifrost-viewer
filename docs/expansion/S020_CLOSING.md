# S-020 — Closing slice: CI, dependency/license review, migration guide

**Campaign:** Bifröst Second Brain Expansion (master roadmap §17, §19 S-020, §20)
**Date:** 2026-11-30 · **Machine:** purplelongship
**Slice:** S-020 — CI, dependency/license review, migration guide
(verification = **Full regression and restore gate**).
**Repositories:** ingest-viewer (canonical home of this record, the
review and the guide), skein-kg, skry-kg (CI only — as in Phase 0,
their responsibility files do not call for expansion-doc mirrors).
No live service was disturbed or restarted in this slice;
bifrost.service, ingest-watcher.service, blog-ingest.timer and
github-ingest.timer were verified active at slice close.

## Deliverables

- `docs/expansion/DEPENDENCY_LICENSE_REVIEW.md` — every installed
  distribution in the three venvs, with the version the regression
  ran against and its license, taken from `pyproject.toml`, the
  `uv.lock` pins and installed package metadata on disk. Verdict:
  no GPL, no unknown-license dependency; LGPL-3.0 (psycopg family)
  and MPL-2.0 (certifi/orjson/tqdm) are the only copyleft, both
  compatible with the repos' MIT release. Flags recorded there:
  undeclared optional imports (`unstructured`, `mcp`), imprecise
  license metadata (hdbscan, umap-learn), `>=`-only declarations
  with the lockfile as pin of record, sibling path dependencies.
- `docs/expansion/MIGRATION_GUIDE.md` — pre-expansion baseline →
  current system: per-phase changes with banked heads (S-001..S-019),
  the new state stores and their env vars, what goes live at
  bifrost.service's next restart, the gated items, and rollback
  (git heads + vaults). No data migration exists or is needed.
- CI, per repo: `scripts/ci.sh` (one command: byte-compile +
  canonical suite) and `.github/workflows/ci.yml` —
  **workflow_dispatch only**, per Volmarr's standing law that GitHub
  workflows are manual-only. No push/PR triggers exist in any of
  the three workflows. The ingest-viewer workflow checks out
  skein-kg and skry-kg as siblings because its dependencies are
  path-based. All three repos have GitHub remotes
  (github.com/hrabanazviking/{bifrost-viewer,skein-kg,skry-kg}).
  The workflows are banked but have not been dispatched on GitHub;
  the local runners are the proven floor (results below).

## Full regression gate (coordinator-run, from disk, serialized)

| Repo | Canonical suite (`tests/`) | Result |
|---|---|---|
| ingest-viewer | pytest, 388 collected | **383 passed, 5 skipped** |
| skein-kg | pytest, 78 collected | **78 passed** |
| skry-kg | pytest, 35 collected | **35 passed** |

`scripts/ci.sh` re-proved the same counts end-to-end in all three
repos (ingest-viewer 383 passed / 5 skipped via the runner itself).
Phase 10 closed ingest-viewer at 382 passed / 6 skipped; the +1/−1
delta is suite-internal (a formerly skipped test now runs), not a
regression — zero failures in every repo.

### Pre-existing failures outside the canonical suites (honest record)

Re-checked this slice; both are byte-for-byte the failures the
Phase 2 record documented against the clean tree, and both are
missing **undeclared optional packages** (see the review, flag 1):

- `ingest/tests/`: **1 failed, 18 passed** —
  `ModuleNotFoundError: No module named 'unstructured'` at
  `ingest/ingest.py:171` (`unstructured` is in no pyproject and is
  not installed; `ingest/ingest.py` last changed in pre-campaign
  commit `bbcf839`).
- `clients/tests/`: **collection error** —
  `ModuleNotFoundError: No module named 'mcp'`.

Per Household Law 3 they do not block banking; per the Phase 2
precedent they are recorded, not hidden. They are not bugs
introduced by the expansion; fixing them means a dependency
decision (declare + pin, or remove the paths) that belongs with a
public-release pass, and the review flags exactly that.

## Restore gate (Phase 1 vault machinery, fresh run)

- Fresh vault created with `scripts/backup_vault.py create`:
  `~/ai/bifrost-vault-2026-11-30T062621-0500-675a0a/` — pg_dump -Fc
  (556,912,221 B) + graph generations (viewer `v3_119206_119206`,
  Skein last-good `v1_c48977`) + hash-only CONFIG_MANIFEST.tsv.
- `verify`: **ok — 5 artifacts checked, 0 problems**.
- Manifest facts: documents **5,940** / chunks **119,226** /
  skein_entities **8,586** / skein_relations **26,339** /
  skein_entity_chunks **2,302,776**; source generation fingerprint
  `v3_119206_119206`; PostgreSQL 18.6.
- Scratch restore rehearsal (`rehearse`, scratch DB
  `bifrost_scratch_b3ae9882`): **ok — all five counts restored
  exactly matching the manifest** (5,940 / 119,226 / 8,586 /
  26,339 / 2,302,776), `scratch_dropped: true`; a follow-up query
  confirms **zero `bifrost_scratch%` databases remain**. The live
  knowledge DB was never a restore target. (A first rehearsal run
  also completed and self-cleaned — its JSON was lost to a
  transport timeout on the device channel, so the rehearsal was
  re-run with output captured to a file; the recorded evidence is
  the second run's.)
- The vault lands on the single NVMe — the dedicated backup drive
  Volmarr owns for this purpose is still unconnected; expected,
  not a blocker (campaign note 2026-11-30 ~03:27 EST).

## Gated items carried forward (unchanged, none block completion)

Paid OpenRouter sample (Volmarr's opt-in + budget word); live
Google OAuth consent (account holder's client + one consent pass);
Kista installation on purplelongship; production Watchtower DB
seeding (one operator command); federation retrieval backends
wiring to the live corpus DB. All are detailed in the migration
guide §5.

## Campaign close

With S-020 banked, **the Bifröst Second Brain Master Expansion
Roadmap is complete**: Phases 0–10 exit gates met, slices
S-001..S-020 all banked with ls-remote-verified heads (ledger in
the campaign state file). Final verification and the keeper
stand-down recommendation belong to the keeper.
