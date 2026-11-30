"""H1 tests — title path + result dedupe in the viewer hybrid composition.

DB-free: the pure ranker and the RRF fusion are exercised directly;
the title-DB shim is exercised against a fake cursor. Run with:
uv run --frozen python -m pytest tests/test_hardening_h1.py -q
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import viewer

REPO = Path(__file__).resolve().parents[1]


def row(cid, did, sim=0.0, chash=None, text=None):
    r = {"id": cid, "doc_id": did, "sim": sim, "content_hash": chash}
    if text is not None:
        r["text"] = text
    return r


# ── title tokenisation + ranking ──────────────────────────────────────

def test_title_tokens_split_filename_separators_and_drop_extensions():
    assert viewer._title_tokens("AI101_Introduction_to_AI.md") == [
        "ai101", "introduction", "ai"]
    assert viewer._title_tokens("notes.json") == ["notes"]


def test_rank_title_matches_exact_title_first():
    titles = [(7, "9th_century_viking_witches.md"),
              (9, "9th_century_viking_pleasure_bondmaids_report.md"),
              (11, "modern_cooking.md")]
    got = viewer.rank_title_matches("9th_century_viking_witches.md", titles)
    assert got[0] == 7
    assert 11 not in got


def test_rank_title_matches_requires_half_the_query_tokens():
    titles = [(1, "alpha_zeta.md"), (2, "alpha_gamma_delta_epsilon.md")]
    # query has 4 distinct tokens; doc 1 matches 1 (<2 and <50%), doc 2 matches 2 (=50%)
    got = viewer.rank_title_matches("alpha beta gamma delta", titles)
    assert got == [2]


def test_rank_title_matches_single_token_query():
    titles = [(3, "seiðr_notes.md"), (4, "other.md")]
    assert viewer.rank_title_matches("notes", titles) == [3]


def test_rank_title_matches_empty_query():
    assert viewer.rank_title_matches("the and of", [(1, "the_and_of.md")]) == []


# ── fusion: title path surfaces a doc chunk text cannot ───────────────

def test_title_chunk_surfaces_when_chunk_text_never_matches():
    sem = [row(100 + i, 1000 + i, sim=0.5, chash=f"h{i}") for i in range(5)]
    kw = [row(200 + i, 2000 + i, chash=f"k{i}") for i in range(5)]
    title = [row(42, 7, chash="t0")]
    out = viewer._fuse_rrf(sem, kw, title, 12)
    assert 7 in [h["doc_id"] for h in out]
    hit = next(h for h in out if h["id"] == 42)
    assert hit["score"] == viewer.TITLE_RRF_WEIGHT / (60 + 1)


# ── fusion: dedupe by content hash ────────────────────────────────────

def test_dedupe_collapses_same_hash_keeping_best_rank():
    dup = "d" * 32
    sem = [row(1, 10, sim=0.9, chash=dup), row(2, 11, sim=0.8, chash="a" * 32)]
    kw = [row(3, 12, chash=dup), row(4, 13, chash="b" * 32)]
    out = viewer._fuse_rrf(sem, kw, [], 10)
    ids = [h["id"] for h in out]
    # chunk 1 (sem rank 1 + nothing) vs chunk 3 (kw rank 1): chunk 1 wins
    # on the id tie-break at equal RRF; chunk 3 is the duplicate dropped.
    assert ids == [1, 2, 4]
    assert sum(1 for h in out if h["id"] in (1, 3)) == 1


def test_dedupe_frees_slots_before_topk_cut():
    dup = "e" * 32
    sem = [row(1, 10, sim=0.9, chash=dup), row(2, 11, sim=0.8, chash=dup),
           row(3, 12, sim=0.7, chash="f" * 32)]
    out = viewer._fuse_rrf(sem, [], [], 2)
    assert [h["id"] for h in out] == [1, 3]  # not [1] + a dropped duplicate


def test_dedupe_falls_back_to_md5_of_text():
    text = "identical chunk body"
    sem = [row(1, 10, sim=0.9, chash=None, text=text)]
    kw = [row(2, 11, chash=hashlib.md5(text.encode()).hexdigest())]
    out = viewer._fuse_rrf(sem, kw, [], 10)
    assert [h["id"] for h in out] == [1]  # equal RRF, lower id kept


# ── fusion: pre-H1 behaviour unchanged without titles/duplicates ──────

def test_fusion_matches_legacy_rrf_when_no_title_no_dupes():
    sem = [row(5, 50, sim=0.7, chash="1" * 32), row(6, 60, sim=0.6, chash="2" * 32)]
    kw = [row(6, 60, chash="2" * 32), row(7, 70, chash="3" * 32)]
    out = viewer._fuse_rrf(sem, kw, [], 12)
    expect = {5: 1 / 61, 6: 1 / 62 + 1 / 61, 7: 1 / 62}
    assert [h["id"] for h in out] == [6, 5, 7]
    for h in out:
        assert abs(h["score"] - expect[h["id"]]) < 1e-12
    assert next(h for h in out if h["id"] == 6)["sim"] == 0.6


# ── title DB shim (fake cursor) ───────────────────────────────────────

class FakeCursor:
    def __init__(self, titles, reps):
        self.titles = titles  # [(doc_id, title)]
        self.reps = reps      # {doc_id: (chunk_id, hash)}
        self._result = []

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        if s.startswith("SELECT id, title FROM documents"):
            self._result = list(self.titles)
        elif "DISTINCT ON" in s:
            wanted = set(params[0])
            self._result = [(cid, did, ch) for did, (cid, ch) in self.reps.items()
                            if did in wanted]
        else:  # pragma: no cover
            raise AssertionError(f"unexpected SQL: {s}")

    def fetchall(self):
        return self._result


def test_title_hits_returns_first_chunk_in_title_rank_order():
    cur = FakeCursor(
        titles=[(7, "viking_witches.md"), (9, "viking_witches_extra_long_title.md")],
        reps={7: (700, "a" * 32), 9: (900, "b" * 32)})
    hits = viewer._title_hits("viking_witches.md", cur)
    assert [h["doc_id"] for h in hits] == [7, 9]
    assert hits[0]["id"] == 700 and hits[0]["content_hash"] == "a" * 32


def test_title_hits_no_match_returns_empty():
    cur = FakeCursor(titles=[(1, "cooking.md")], reps={1: (100, "c" * 32)})
    assert viewer._title_hits("quantum chromodynamics lecture", cur) == []


# ── harness exercises the same code path ──────────────────────────────

def test_bench_harness_calls_viewer_composition():
    src = (REPO / "scripts" / "hardening" / "bench_accuracy.py").read_text()
    assert "_viewer()._hybrid_hits" in src
    assert "conn_factory=ro_conn" in src
