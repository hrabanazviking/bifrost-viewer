"""H3 tests — golden-set regression gate comparison logic.

DB-free: check_regression is loaded by path (house pattern from
test_hardening_h2) and its pure compare() exercised directly.
Run with: uv run --frozen python -m pytest tests/test_hardening_h3.py -q
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gate = _load("check_regression", "scripts/hardening/check_regression.py")


def agg(v, **over):
    d = {"n": 40, "recall@5": v, "recall@10": v, "recall@60": v,
         "precision@10": v / 10, "mrr": v}
    d.update(over)
    return d


BASE = {"hybrid|ALL": agg(0.80), "hybrid|title": agg(0.90),
        "fts|ALL": agg(0.40), "semantic|ALL": agg(0.30)}


def test_identical_results_pass():
    r = gate.compare(BASE, dict(BASE), 0.02)
    assert r["failures"] == []


def test_improvement_never_fails():
    fresh = {k: agg(1.0) for k in BASE}
    assert gate.compare(BASE, fresh, 0.02)["failures"] == []


def test_regression_within_tolerance_passes():
    fresh = dict(BASE); fresh["hybrid|ALL"] = agg(0.80, **{"recall@60": 0.785})
    assert gate.compare(BASE, fresh, 0.02)["failures"] == []


def test_regression_exactly_at_tolerance_passes():
    fresh = dict(BASE); fresh["hybrid|ALL"] = agg(0.80, mrr=0.78)
    assert gate.compare(BASE, fresh, 0.02)["failures"] == []


def test_regression_beyond_tolerance_fails_and_names_cell():
    fresh = dict(BASE); fresh["hybrid|title"] = agg(0.90, mrr=0.50)
    r = gate.compare(BASE, fresh, 0.02)
    assert len(r["failures"]) == 1
    assert r["failures"][0]["key"] == "hybrid|title"
    assert r["failures"][0]["metric"] == "mrr"


def test_tolerance_is_configurable():
    fresh = dict(BASE); fresh["hybrid|ALL"] = agg(0.80, **{"recall@5": 0.70})
    assert gate.compare(BASE, fresh, 0.02)["failures"]
    assert gate.compare(BASE, fresh, 0.15)["failures"] == []


def test_missing_bound_metric_is_a_failure():
    fresh = dict(BASE); fresh["hybrid|ALL"] = {"n": 40, "recall@5": 0.8}
    r = gate.compare(BASE, fresh, 0.02)
    assert any(f["status"] == "MISSING" for f in r["failures"])


def test_missing_bound_cell_is_a_failure():
    fresh = {k: v for k, v in BASE.items() if k != "fts|ALL"}
    r = gate.compare(BASE, fresh, 0.02)
    assert any(f["key"] == "fts|ALL" for f in r["failures"])


def test_semantic_path_is_unbound_by_default():
    fresh = dict(BASE); fresh["semantic|ALL"] = agg(0.0)
    r = gate.compare(BASE, fresh, 0.02)
    assert r["failures"] == []
    assert r["warnings"]  # reported, not silent


def test_per_kind_binding_title_drop_caught_even_when_all_holds():
    fresh = dict(BASE)
    fresh["hybrid|title"] = agg(0.90, **{"recall@60": 0.10})
    r = gate.compare(BASE, fresh, 0.02)
    assert [f["key"] for f in r["failures"]] == ["hybrid|title"]


def test_extract_aggregates_accepts_both_shapes():
    assert gate.extract_aggregates({"aggregates": BASE}, "x") == BASE
    assert gate.extract_aggregates({"retrieval": {"aggregates": BASE}}, "x") == BASE


def test_extract_aggregates_rejects_malformed():
    import pytest
    with pytest.raises(ValueError):
        gate.extract_aggregates({"nope": 1}, "x")


def test_banked_baseline_file_is_loadable_and_binds_hybrid():
    base = gate.load_aggregates(REPO / "scripts/hardening/golden_baseline.json")
    assert base["hybrid|ALL"]["recall@60"] > 0.8
    assert base["hybrid|title"]["mrr"] > 0.7
