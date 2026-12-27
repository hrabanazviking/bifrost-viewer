"""H6 tests — embedding identity: enforcement, recording, backfill, census.

DB-free: modules are loaded by path and exercised against fake
cursor/connection objects. Run with:
  uv run --frozen python -m pytest tests/test_hardening_h6.py -q
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ident = _load("embedding_identity", "ingest/embedding_identity.py")
backfill = _load("backfill_embedding_identity",
                 "scripts/hardening/backfill_embedding_identity.py")
verify = _load("verify_integrity_h6", "scripts/hardening/verify_integrity.py")

MODEL = "nomic-embed-text"
DIMS = 768


# ── pure identity check ─────────────────────────────────────────────

def test_matching_model_passes():
    ident.check_identity(MODEL, DIMS, MODEL, DIMS)  # no raise


def test_mismatched_model_refused_naming_both():
    with pytest.raises(ident.EmbeddingIdentityMismatch) as exc:
        ident.check_identity(MODEL, DIMS, "other-embed-v2", DIMS)
    assert MODEL in str(exc.value) and "other-embed-v2" in str(exc.value)


def test_dimension_mismatch_refused():
    with pytest.raises(ident.EmbeddingIdentityMismatch):
        ident.check_identity(MODEL, DIMS, MODEL, 1024)


# ── fake DB ─────────────────────────────────────────────────────────

class FakeCursor:
    """Rows: {chunk_id: stamped_model_or_None}; identity: list of rows."""

    def __init__(self, rows=None, identity=None):
        self.rows = rows if rows is not None else {}
        self.identity = identity if identity is not None else []
        self.rowcount = -1
        self._result = []

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        if "to_regclass" in s:
            self._result = [("embedding_identity",)]
        elif s.startswith("CREATE TABLE"):
            self._result = []
        elif "FROM embedding_identity" in s and s.startswith("SELECT model"):
            self._result = [self.identity[-1]] if self.identity else []
        elif s.startswith("INSERT INTO embedding_identity"):
            self.identity.append(tuple(params))
            self._result = []
        elif "count(*)" in s and "embedding_model IS NULL" in s:
            self._result = [(sum(1 for v in self.rows.values() if v is None),)]
        elif "count(*)" in s and "FROM chunks" in s:
            self._result = [(len(self.rows),)]
        elif s.startswith("SELECT id FROM chunks"):
            limit = params[0]
            ids = sorted(i for i, v in self.rows.items() if v is None)[:limit]
            self._result = [(i,) for i in ids]
        elif s.startswith("UPDATE chunks"):
            model, ids = params[0], list(params[1])
            n = 0
            for i in ids:
                if self.rows[i] is None:
                    self.rows[i] = model
                    n += 1
            self.rowcount = n
        else:
            raise AssertionError(f"unexpected SQL: {s}")

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class FakeConn:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


def _rows(n):
    return {i: None for i in range(1, n + 1)}


KW = dict(load_fn=lambda: 0.1, sleep_fn=lambda s: None, log=lambda *a: None)


# ── ensure: enforcement + fresh-DB recording ────────────────────────

def test_ensure_records_on_fresh_db():
    cur = FakeCursor()
    res = ident.ensure_embedding_identity(cur, MODEL, DIMS)
    assert res["action"] == "recorded" and res["source"] == "recorded-at-ingest"
    assert cur.identity == [(MODEL, DIMS, "recorded-at-ingest")]


def test_ensure_matching_passes_without_new_row():
    cur = FakeCursor(identity=[(MODEL, DIMS, "asserted-from-config")])
    res = ident.ensure_embedding_identity(cur, MODEL, DIMS)
    assert res["action"] == "matched" and len(cur.identity) == 1


def test_ensure_mismatch_refused_before_storing():
    cur = FakeCursor(identity=[(MODEL, DIMS, "asserted-from-config")])
    with pytest.raises(ident.EmbeddingIdentityMismatch) as exc:
        ident.ensure_embedding_identity(cur, "other-embed-v2", DIMS)
    assert MODEL in str(exc.value) and "other-embed-v2" in str(exc.value)
    assert len(cur.identity) == 1  # nothing recorded/stored


# ── backfill batching ───────────────────────────────────────────────

def test_backfill_batches_commits_and_records_asserted_identity():
    cur = FakeCursor(rows=_rows(5))
    conn = FakeConn()
    res = backfill.run_backfill(cur, conn, MODEL, DIMS, batch_size=2, **KW)
    assert res["batches"] == 3 and res["updated"] == 5
    assert res["unstamped_after"] == 0
    assert all(v == MODEL for v in cur.rows.values())
    assert cur.identity == [(MODEL, DIMS, "asserted-from-config")]
    assert conn.commits >= 3


def test_backfill_dry_run_changes_nothing():
    cur = FakeCursor(rows=_rows(3))
    conn = FakeConn()
    res = backfill.run_backfill(cur, conn, MODEL, DIMS, batch_size=2,
                                dry_run=True, **KW)
    assert res["dry_run"] is True and res["updated"] == 0
    assert conn.commits == 0 and cur.identity == []
    assert all(v is None for v in cur.rows.values())


def test_backfill_idempotent_second_run():
    cur = FakeCursor(rows=_rows(3))
    conn = FakeConn()
    backfill.run_backfill(cur, conn, MODEL, DIMS, batch_size=2, **KW)
    res2 = backfill.run_backfill(cur, conn, MODEL, DIMS, batch_size=2, **KW)
    assert res2["updated"] == 0 and res2["batches"] == 0
    assert len(cur.identity) == 1


def test_backfill_refuses_when_recorded_identity_differs():
    cur = FakeCursor(rows=_rows(2), identity=[("other-embed-v2", DIMS, "asserted-from-config")])
    conn = FakeConn()
    # backfill imports embedding_identity under its own module name, so
    # the raised class is backfill's binding of the same exception type.
    with pytest.raises(backfill.EmbeddingIdentityMismatch):
        backfill.run_backfill(cur, conn, MODEL, DIMS, batch_size=2, **KW)
    assert all(v is None for v in cur.rows.values())  # nothing stamped


def test_should_pause():
    assert backfill.should_pause(20.1) is True
    assert backfill.should_pause(20.0) is False


# ── verifier identity census (pure) ─────────────────────────────────

def test_identity_census_full_coverage():
    res = verify.identity_census({MODEL: 10, None: 0}, (MODEL, DIMS, "asserted-from-config"), 10)
    assert res["identity_recorded"] is True
    assert res["identity_coverage_pct"] == 100.0
    assert res["identity_distinct_values"] == [MODEL]
    assert res["identity_mismatched_chunks"] == 0


def test_identity_census_detects_mix_and_gaps():
    res = verify.identity_census({MODEL: 7, "other": 2, None: 1}, (MODEL, DIMS, "x"), 10)
    assert res["identity_coverage_pct"] == 90.0
    assert res["identity_mismatched_chunks"] == 2
    fails = verify.evaluate({"drift": 0, "coverage_pct": 100.0, **res}, full=True)
    assert any("identity" in f for f in fails)


def test_identity_census_no_identity_recorded():
    res = verify.identity_census({None: 4}, None, 4)
    assert res["identity_recorded"] is False
    fails = verify.evaluate({"drift": 0, "coverage_pct": 100.0, **res}, full=True)
    assert any("no embedding identity" in f for f in fails)


# ── wiring: ingest stamps + enforces; schema + viewer carry H6 ─────

def test_ingest_wiring():
    src = (REPO / "ingest" / "ingest.py").read_text()
    assert "enforce_embedding_identity" in src
    assert re.search(r"INSERT INTO chunks \(document_id, chunk_index, text, embedding, content_hash, embedding_model\)", src)
    # enforcement runs in add() before embed() is called on the texts
    add_body = src.split("def add(", 1)[1].split("\n@app.command", 1)[0]
    assert add_body.index("enforce_embedding_identity") < add_body.index("embed(texts)")


def test_schema_and_viewer_wiring():
    schema = (REPO / "ingest" / "schema.sql").read_text()
    assert "embedding_model TEXT" in schema and "embedding_identity" in schema
    viewer = (REPO / "viewer.py").read_text()
    assert "embedding_identity_warning" in viewer
