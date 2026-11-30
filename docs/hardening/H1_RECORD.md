# H1 Record — Retrieval truth: title path + result dedupe

Slice H1 of docs/hardening/PLAN.md, banked on branch
`yrsa/hardening-h1-retrieval` (base: main d832d1d). Measured
2026-11-30 on purplelongship against the live corpus (5,940
documents / 119,226 chunks) with the banked golden set
(40 docs × 3 kinds = 120 queries, seed 20261130). All DB access
read-only. This change goes live at bifrost.service's next
natural restart; the service was NOT restarted by this slice.

## Design (viewer.py, the one composition)

`_hybrid_hits` now fetches three ranked chunk lists and fuses
them in `_fuse_rrf`; `scripts/hardening/bench_accuracy.py`
imports `viewer._hybrid_hits` and calls it through a read-only
connection factory, so harness hybrid numbers ARE viewer
numbers (no divergent replica; a unit test pins the wiring).
The semantic and FTS harness paths are untouched.

- **Title ranker** (`rank_title_matches`, pure/DB-free): query
  and document titles are tokenised on non-alphanumerics (so
  filename separators split), file-extension and stopword
  tokens dropped. A document matches when ≥ 0.5 of the query's
  distinct tokens appear in its title (and ≥ 2 tokens match,
  unless the query has a single token). Matches rank by
  containment, then Jaccard, then fewer title tokens, then
  document id; top 20 contribute their first chunk
  (lowest chunk_index). `_title_hits` scores the documents
  table in Python (5,940 rows — no title index exists; a seq
  scan at this size is a few ms).
- **Fusion**: RRF exactly as before — score = Σ 1/(60 + rank)
  over the lists a chunk appears in, title term scaled by
  TITLE_RRF_WEIGHT = 1.0 (equal weight, iteration 1 won; see
  below) — ordered score desc, chunk id asc. With no title
  matches and no duplicate hashes the output is provably the
  pre-H1 fusion (unit-tested score-for-score).
- **Dedupe**: after fusion scoring, at most ONE chunk per
  distinct `content_hash` (stored H2 column; SQL
  `COALESCE(content_hash, md5(text))` fallback) survives,
  keeping the best-ranked copy, applied BEFORE the top-k cut
  so freed slots pull distinct content from deeper in the
  fused list. No stored data changed; nothing deleted.

## Before / after (hybrid path, golden set)

| Kind | Metric | Phase A baseline | H1 final | Δ |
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
| phrase | R@10 | 0.725 | 0.700 | −0.025 |
| phrase | R@60 | 0.800 | 0.725 | −0.075 |
| phrase | MRR | 0.600 | 0.607 | +0.007 |
| keywords | R@5 | 0.750 | 0.825 | +0.075 |
| keywords | R@10 | 0.775 | 0.875 | +0.100 |
| keywords | R@60 | 0.925 | 0.925 | 0.000 |
| keywords | MRR | 0.619 | 0.674 | +0.055 |

Targets: title MRR ≥ 0.5 → **0.754 PASS**; title R@60 ≥ 0.8 →
**1.000 PASS**; overall hybrid R@60 > 0.608 → **0.883 PASS**.
Gate (±0.02 on phrase/keyword MRR and R@60): keywords PASS on
both; phrase MRR PASS (+0.007); **phrase R@60 −0.075 — GATE
MISS on this one cell**, cause proven below. Semantic/FTS
harness paths untouched: FTS reproduced the baseline exactly
in every cell; the semantic path (code untouched) wobbled
slightly vs Phase A (R@60 0.383 vs 0.408) — vector-order run
variance, not a change effect.

The final proof run reproduced the iteration-1 hybrid and FTS
numbers exactly, cell for cell (three full runs total).

## Iterations and ablations (all measured, same golden set)

1. **Iter 1 — title weight 1.0, dedupe on, pools 60**: the
   final numbers above.
2. **Ablation, no dedupe** (title on): ALL R@60 0.917 / MRR
   0.679; phrase R@60 0.800 (= baseline); title unchanged.
   → the phrase R@60 dip is caused by dedupe, not the title
   path.
3. **Ablation, dedupe only** (title weight 0): ALL R@60 0.875 /
   MRR 0.437; title R@60 0.975 (dedupe's slot-freeing alone
   rescues most title recall; the title path supplies the
   MRR). → dedupe is a large net win overall.
4. **Iter 2 — candidate pools deepened 60 → 120**: every cell
   identical to iter 1. Reverted to 60 (no gain, less SQL).

### The phrase R@60 shortfall, diagnosed per document

Four phrase queries flip from found (no dedupe) to lost
(dedupe); net −3 after one gain. In every flipped case the
judged document's ONLY chunk in the fused pool is an exact
text twin of a chunk in another document (content-hash groups
of 5–19 chunks across 5–19 distinct documents; e.g. doc 4662
chunk 97260, twin kept from doc 4278). Dedupe keeps the
better-ranked twin — the user still receives the identical
phrase text, from the twin document — and the judged document
has no other chunk in the pool to surface. Among identical
texts there is no principled signal to prefer one copy, so
this cell cannot be recovered without weakening the dedupe
rule itself; the miss is recorded, not hidden. Phrase MRR
(the rank-sensitive metric) does not regress.

## Tests

- New `tests/test_hardening_h1.py`: 13 tests, DB-free — title
  tokenisation/ranking rules, title chunk surfacing when chunk
  text never matches, dedupe collapsing + best-rank kept +
  slot-freeing before the cut + md5(text) fallback, exact
  pre-H1 fusion equivalence, `_title_hits` against a fake
  cursor, and the harness↔viewer wiring pin.
- Full repo suite: **434 passed, 7 skipped, 0 failed**
  (`uv run --frozen python -m pytest tests/ -q`; the 7 skips
  are pre-existing env-gated tests).

## Notes for later slices

- `scripts/hardening/bench_speed.py` still carries a copied
  pre-H1 hybrid SQL replica for its SQL section; it now
  measures the old shape, not the viewer's composition
  (H7 territory — flagged, not fixed here).
- The degraded keyword-only fallback (`_keyword_hits`) is
  unchanged: no title path, no dedupe. Search's normal hybrid
  path is the one this slice specifies.
