"""H2 tests — chunk content hash, backfill batching, integrity verifier.

DB-free: the hardening scripts are loaded by path and exercised against
fake cursor/connection objects. Run with: uv run --frozen python -m pytest tests/test_hardening_h2.py -q
"""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


backfill = _load("backfill_chunk_hash", "scripts/hardening/backfill_chunk_hash.py")
verify = _load("verify_integrity", "scripts/hardening/verify_integrity.py")


# ── hash correctness (must match Postgres md5(text)) ─────────────────────

def test_hash_known_vectors():
    assert backfill.chunk_content_hash("") == "d41d8cd98f00b204e9800998ecf8427e"
    assert backfill.chunk_content_hash("hello") == "5d41402abc4b2a76b9719d911017c592"
    assert verify.chunk_content_hash("hello") == "5d41402abc4b2a76b9719d911017c592"


def test_hash_unicode_matches_utf8_md5():
    text = "seiðr — þór ⚡"
    expect = hashlib.md5(text.encode()).hexdigest()
    assert backfill.chunk_content_hash(text) == expect
    assert verify.chunk_content_hash(text) == expect


def test_ingest_hash_matches():
    import re
    src = (REPO / "ingest" / "ingest.py").read_text()
    assert "hashlib.md5(text.encode()).hexdigest()" in src
    assert "content_hash" in src
    assert re.search(r"INSERT INTO chunks \(document_id, chunk_index, text, embedding, content_hash\)", src)


# ── load gate ─────────────────────────────────────────────────────────────

def test_should_pause():
    assert backfill.should_pause(20.1) is True
    assert backfill.should_pause(20.0) is False
    assert backfill.should_pause(0.5) is False


# ── fake DB for backfill batching ─────────────────────────────────────────

class FakeCursor:
    def __init__(self, rows):
        self.rows = rows  # {id: [text, hash_or_None]}
        self.rowcount = -1
        self._result = []

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        if "count(*)" in s and "content_hash IS NULL" in s:
            self._result = [(sum(1 for v in self.rows.values() if v[1] is None),)]
        elif "count(*)" in s and "FROM chunks" in s:
            self._result = [(len(self.rows),)]
        elif s.startswith("SELECT id FROM chunks"):
            limit = params[0]
            ids = sorted(i for i, v in self.rows.items() if v[1] is None)[:limit]
            self._result = [(i,) for i in ids]
        elif s.startswith("UPDATE chunks"):
            ids = list(params[0])
            n = 0
            for i in ids:
                if self.rows[i][1] is None:
                    self.rows[i][1] = hashlib.md5(self.rows[i][0].encode()).hexdigest()
                    n += 1
            self.rowcount = n
        else:
            raise AssertionError(f"unexpected SQL: {s}")

    def fetchone(self):
        return self._result[0]

    def fetchall(self):
        return list(self._result)


class FakeConn:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


def _fake_rows(n):
    return {i: [f"chunk text {i}", None] for i in range(1, n + 1)}


def test_backfill_batches_and_commits_per_batch():
    cur = FakeCursor(_fake_rows(5))
    conn = FakeConn()
    logs = []
    res = backfill.run_backfill(cur, conn, batch_size=2, load_fn=lambda: 0.1,
                                sleep_fn=lambda s: None, log=logs.append)
    assert res["batches"] == 3
    assert res["updated"] == 5
    assert res["null_after"] == 0
    assert conn.commits == 3
    assert all(v[1] == hashlib.md5(v[0].encode()).hexdigest() for v in cur.rows.values())
    assert any("NULL remaining=0" in line for line in logs)


def test_backfill_resumable_partial():
    rows = _fake_rows(4)
    rows[1][1] = hashlib.md5(rows[1][0].encode()).hexdigest()
    rows[2][1] = hashlib.md5(rows[2][0].encode()).hexdigest()
    cur = FakeCursor(rows)
    conn = FakeConn()
    res = backfill.run_backfill(cur, conn, batch_size=10, load_fn=lambda: 0.1,
                                sleep_fn=lambda s: None, log=lambda *a: None)
    assert res["null_before"] == 2
    assert res["updated"] == 2
    assert res["batches"] == 1


def test_backfill_dry_run_changes_nothing():
    cur = FakeCursor(_fake_rows(3))
    conn = FakeConn()
    res = backfill.run_backfill(cur, conn, batch_size=2, dry_run=True,
                                load_fn=lambda: 0.1, sleep_fn=lambda s: None,
                                log=lambda *a: None)
    assert res["dry_run"] is True
    assert res["updated"] == 0
    assert conn.commits == 0
    assert all(v[1] is None for v in cur.rows.values())


def test_backfill_idempotent_second_run():
    cur = FakeCursor(_fake_rows(3))
    conn = FakeConn()
    kw = dict(batch_size=2, load_fn=lambda: 0.1, sleep_fn=lambda s: None, log=lambda *a: None)
    backfill.run_backfill(cur, conn, **kw)
    res2 = backfill.run_backfill(cur, conn, **kw)
    assert res2["updated"] == 0 and res2["batches"] == 0


# ── verifier pure logic ───────────────────────────────────────────────────

def test_coverage_pct():
    assert verify.coverage_pct(200, 200) == 100.0
    assert verify.coverage_pct(200, 50) == 25.0
    assert verify.coverage_pct(0, 0) == 100.0


def test_check_rows_detects_drift_and_missing():
    good = hashlib.md5("alpha".encode()).hexdigest()
    rows = [(1, "alpha", good), (2, "beta", "0" * 32), (3, "gamma", None)]
    res = verify.check_rows(rows)
    assert res["checked"] == 3
    assert res["drift"] == 1 and res["drift_ids"] == [2]
    assert res["missing_hash"] == 1


def test_evaluate_full_requires_full_coverage_and_zero_drift():
    assert verify.evaluate({"drift": 0, "coverage_pct": 100.0}, full=True) == []
    assert verify.evaluate({"drift": 1, "coverage_pct": 100.0}, full=True)
    assert verify.evaluate({"drift": 0, "coverage_pct": 99.0}, full=True)
    assert verify.evaluate({"drift": 0, "coverage_pct": 99.0}, full=False) == []


def test_census_from_hashes():
    res = verify.census_from_hashes(["a", "a", "b", "c", "c", "c", None])
    assert res == {"duplicate_groups": 2, "duplicate_chunks": 5}
