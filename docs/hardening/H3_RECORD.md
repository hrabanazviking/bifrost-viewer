# H3 Record — Golden-set regression gate

Slice H3 of docs/hardening/PLAN.md, banked on branch
`yrsa/hardening-h3-gate` (base: origin/main 248020d, the
post-H1/H2/H4 head named in the commission). Measured
2026-11-30 on purplelongship against the live corpus with the
banked golden set (40 docs x 3 kinds = 120 queries, seed
20261130). All DB access read-only (through bench_accuracy).
No service was restarted; nothing in the dirty service checkout
was touched — all work happened in the `~/ai/hardening-h3`
worktree branched from the remote.

## Re-baseline reasoning (the design question)

PLAN.md said the gate compares a fresh run "against the banked
baseline results" — written when the only banked results were
Phase A's. That reference is now stale BY DESIGN: H1 deliberately
improved retrieval far past Phase A (hybrid ALL R@60 0.608 ->
0.883, title MRR 0.048 -> 0.754). A gate pinned to Phase A would
(a) pass almost any future regression that stays above the old
floor, and (b) permanently flag H1's one excepted cell. The
gate's job is to protect the ACCEPTED state, so H3 re-baselines:

- A fresh `bench_accuracy.py --phase measure` run on the current
  tree (248020d) reproduced H1_RECORD's hybrid numbers EXACTLY,
  cell for cell (third exact reproduction of those numbers), and
  reproduced Phase A's FTS numbers exactly. That verified run is
  banked as `scripts/hardening/golden_baseline.json`, with the
  commit hash (248020d61a0898844dd9975bbb75f59e1b509df0) and the
  live corpus counts at run time (5,943 documents / 119,237
  chunks; Phase A census was 5,940 / 119,226 — the corpus grew
  by 3 documents between campaigns, golden set unchanged).
- The known phrase R@60 cell (0.725, vs Phase A 0.800) is part of
  the accepted baseline at its current value — H1 diagnosed it
  as a dedupe-attribution artifact (the identical phrase text IS
  returned, from a twin document). Once re-baselined it needs NO
  special-casing in the gate, and none exists.
- From now on: no future change may regress recall/MRR beyond
  tolerance from this accepted state. Re-baselining again is a
  deliberate act (a new slice record), never automatic.

## Phase A -> accepted baseline (hybrid path)

| Kind | Metric | Phase A | Accepted (H3) | Delta |
|---|---|---|---|---|
| ALL | R@5 | 0.508 | 0.833 | +0.325 |
| ALL | R@10 | 0.525 | 0.858 | +0.333 |
| ALL | R@60 | 0.608 | 0.883 | +0.275 |
| ALL | MRR | 0.422 | 0.678 | +0.256 |
| title | R@5 | 0.075 | 0.975 | +0.900 |
| title | R@10 | 0.075 | 1.000 | +0.925 |
| title | R@60 | 0.100 | 1.000 | +0.900 |
| title | MRR | 0.048 | 0.754 | +0.706 |
| phrase | R@5 | 0.700 | 0.700 | 0.000 |
| phrase | R@10 | 0.725 | 0.700 | -0.025 |
| phrase | R@60 | 0.800 | 0.725 | -0.075 |
| phrase | MRR | 0.600 | 0.607 | +0.007 |
| keywords | R@5 | 0.750 | 0.825 | +0.075 |
| keywords | R@10 | 0.775 | 0.875 | +0.100 |
| keywords | R@60 | 0.925 | 0.925 | 0.000 |
| keywords | MRR | 0.619 | 0.674 | +0.055 |

FTS aggregates are banked in the baseline unchanged from Phase A
(reproduced exactly). Semantic aggregates are banked too but are
NOT bound (below); semantic ALL R@60 moved 0.408 (Phase A) ->
0.383 (H1 and H3 runs) on untouched code.

## Gate design (`scripts/hardening/check_regression.py`)

- Compares per path x kind (ALL/title/phrase/keywords) x metric
  (R@5, R@10, R@60, MRR): regression = fresh < baseline -
  tolerance. Default tolerance 0.02 (`--tolerance`), matching
  the campaign gate in PLAN.md. Improvements never fail.
  A bound metric missing from a run is a failure (MISSING),
  not a silent skip.
- BOUND paths: `hybrid` (the viewer's own composition — the
  product path, and the gate's primary charge) and `fts`
  (deterministic SQL; reproduced Phase A exactly in the H1 runs
  and the H3 re-baseline run). `--paths` can change the set.
- REPORTED, NOT BOUND: `semantic`. Its numbers wobble between
  runs from vector-order variance on code nobody touched
  (0.408 -> 0.383 across Phase A -> H1/H3); binding it would
  make the gate cry wolf. Semantic regressions print as
  `warn (unbound)` rows — visible, never silent.
- Float edge: the comparison carries a 1e-9 epsilon — caught by
  the unit battery (0.78 - 0.80 is -0.020000000000000018 in
  binary float and would otherwise fail an exactly-at-tolerance
  run). Fixed in the gate, regression-tested.
- Input: `--results` accepts any bench_accuracy results JSON
  (or a baseline-shaped file); with no `--results` the gate runs
  `bench_accuracy.py --phase measure` itself. Output is a full
  diff table plus a named REGRESSION list.
- Exit codes: 0 pass / 1 regression or missing bound metric /
  2 harness error (unreadable or malformed input, bench failed).
- CI wiring: `scripts/ci.sh` gains an opt-in stage —
  `CI_GOLDEN_GATE=1 bash scripts/ci.sh` runs the gate after the
  unit battery. Default `bash scripts/ci.sh` is unchanged and
  needs no DB/Ollama (the gate needs both, via the harness).

## Proof — both ways, real runs

### (a) GREEN on the current tree — exit 0

The 07:28 EST fresh run on 248020d — an independent bench run,
not the baseline file — reproduced H1_RECORD's published
hybrid numbers cell for cell (H1's runs were produced by a
different slice on a different day-part), and the gate run
against the baseline banked from it printed all 32 bound cells
`ok`, verdict: `PASS: no bound metric regressed beyond
tolerance 0.02.`, exit 0.

A later end-to-end run through `CI_GOLDEN_GATE=1 bash
scripts/ci.sh` (unit battery green: 448 passed, 6 skipped)
flagged 6 cells — because the CORPUS moved between the two
runs, not the code: at 07:31 EST, ~17 documents / ~140 chunks
landed from live ingest (corpus 5,943/119,237 -> 5,960/119,377;
`max(ingested_at)` 07:31:29), and new chunks legitimately
compete on keyword/phrase ranks (fts ALL MRR 0.366 -> 0.336,
hybrid keywords R@5 0.825 -> 0.775; hybrid ALL MRR moved only
-0.017, inside tolerance; title MRR rose 0.754 -> 0.766). The
gate detected a real change in retrieval outcomes and named
its cells — that is the gate working. Operational rule this
teaches, recorded for future runners: run the gate against a
settled corpus (or expect flags during bulk imports), and
re-baseline only as a deliberate, recorded act after a bulk
import settles — never silently. The accepted baseline above
stands: it is the verified H1 state, and the drifted numbers
were NOT re-baselined into it. Settled-state determinism was
then proven directly: a further independent bench run on the
post-07:31 corpus, gated against the CI run as reference,
PASSed (exit 0; FTS identical at 0.3359, remaining diffs all
inside tolerance) — on a settled corpus the gate is stable
and green; it flags corpus movement, as it should.

### (b) RED on an injected degradation — exit 1

In a scratch worktree (~/ai/h3-scratch-deg, based on 248020d,
REMOVED after the run; the degradation was never committed):
`TITLE_RRF_WEIGHT = 1.0 -> 0.0` in viewer.py (title path
disabled), bench re-run, gate run. Exit code 1, 15 bound cells
flagged, the title cells named exactly as designed:

```
hybrid|title  R@5   0.975 -> 0.050   -0.925  REGRESSION
hybrid|title  R@10  1.000 -> 0.275   -0.725  REGRESSION
hybrid|title  R@60  1.000 -> 0.875   -0.125  REGRESSION
hybrid|title  MRR   0.754 -> 0.085   -0.668  REGRESSION
hybrid|ALL    MRR   0.678 -> 0.404   -0.275  REGRESSION
FAIL: 15 bound cell(s) regressed beyond tolerance 0.02
```

Honest note on the same run: three FTS MRR cells also dipped
(-0.025..-0.062). The patch cannot touch the FTS path (it never
calls the title fusion); the dip is the same 07:31 corpus step
change documented in the green-proof section (the degraded run
happened to run after it, the baseline run before it — proven
by the CI run on the UNPATCHED tree producing the identical
FTS float, 0.33585978835978836). Hybrid/title regressions of
the size above are unambiguous and are the injected fault.

## Tests

- New `tests/test_hardening_h3.py`: 13 tests, DB-free — pass on
  identical/improved results, tolerance edges (within, exactly
  at, beyond; configurable tolerance), missing metric and
  missing cell as failures, per-kind binding (a title-only drop
  is caught while ALL holds), semantic unbound-but-warned, both
  input shapes accepted, malformed input rejected, and the
  banked baseline file loadable with sane hybrid values.
- Full repo suite: **448 passed, 6 skipped, 0 failed**
  (`CI_GOLDEN_GATE=1 bash scripts/ci.sh`; the 6 skips are
  pre-existing env-gated tests). The gate stage of that same
  run flagged the corpus drift documented above.

## Notes for later slices

- `accuracy_results.json` still holds the Phase A run — kept
  untouched as the historical record; `golden_baseline.json` is
  the gate's reference from H3 on.
- During this session origin/main advanced past 248020d by a
  parallel workstream (a3b39cb, a Google Drive fix). This slice
  stayed on its commissioned base; merging is the
  coordinator's call.
