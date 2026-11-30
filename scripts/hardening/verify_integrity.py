#!/usr/bin/env python3
"""H2 — repeatable integrity verifier for chunks.content_hash.

Modes:
  --full        SQL-level checks over the whole corpus.
  --sample N    Python-level check of a deterministic sample of N rows
                (stored hash recomputed with hashlib and compared).

Reports: hash coverage %, drift (stored hash != md5(text)) count,
orphan chunks, chunk_index discontinuities, and the duplicate census
computed FROM the stored content_hash column (groups + chunks covered).
Exit code is non-zero if drift > 0, or (in --full mode) coverage < 100%.

Secrets: VIEWER_DB_URL is read in-process from the repo .env and
never printed. Usage:
  uv run --frozen python scripts/hardening/verify_integrity.py --full
  uv run --frozen python scripts/hardening/verify_integrity.py --sample 500
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN_CHECKOUT = Path.home() / "ai" / "ingest-viewer"
SAMPLE_SEED = "20261130"


def chunk_content_hash(text: str) -> str:
    """md5 of the chunk text — must match Postgres md5(text) (UTF-8)."""
    return hashlib.md5(text.encode()).hexdigest()


def coverage_pct(total: int, hashed: int) -> float:
    if total == 0:
        return 100.0
    return round(100.0 * hashed / total, 4)


def check_rows(rows) -> dict:
    """Pure check over (id, text, stored_hash) rows."""
    drift_ids = []
    missing = 0
    for rid, text, stored in rows:
        if stored is None:
            missing += 1
        elif stored != chunk_content_hash(text):
            drift_ids.append(rid)
    return {"checked": len(rows), "drift": len(drift_ids),
            "drift_ids": drift_ids[:20], "missing_hash": missing}


def evaluate(report: dict, full: bool) -> list:
    """Return the list of failure strings for a report (empty = pass)."""
    failures = []
    if report.get("drift", 0) > 0:
        failures.append(f"drift={report['drift']} (>0)")
    if full and report.get("coverage_pct", 100.0) < 100.0:
        failures.append(f"coverage={report.get('coverage_pct')}% (<100% in --full mode)")
    if full and "identity_coverage_pct" in report:
        if not report.get("identity_recorded"):
            failures.append("no embedding identity recorded")
        if report["identity_coverage_pct"] < 100.0:
            failures.append(f"identity coverage={report['identity_coverage_pct']}% (<100% in --full mode)")
        if report.get("identity_mismatched_chunks", 0) > 0:
            failures.append(f"identity mismatched chunks={report['identity_mismatched_chunks']} (>0)")
    return failures


def identity_census(stamped_values, identity_row, total: int) -> dict:
    """Pure H6 census over distinct stamped values + the identity row.

    stamped_values: {model_or_None: count}. identity_row:
    (model, dims, source) or None."""
    stamped = sum(c for v, c in stamped_values.items() if v is not None)
    recorded_model = identity_row[0] if identity_row else None
    mismatched = sum(c for v, c in stamped_values.items()
                     if v is not None and recorded_model is not None
                     and v != recorded_model)
    return {
        "identity_recorded": identity_row is not None,
        "identity_model": recorded_model,
        "identity_dims": identity_row[1] if identity_row else None,
        "identity_source": identity_row[2] if identity_row else None,
        "identity_stamped": stamped,
        "identity_coverage_pct": coverage_pct(total, stamped),
        "identity_distinct_values": sorted(v for v in stamped_values if v is not None),
        "identity_mismatched_chunks": mismatched,
    }


def census_from_hashes(rows) -> dict:
    """Pure duplicate census over an iterable of stored hashes."""
    counts: dict = {}
    for h in rows:
        if h is not None:
            counts[h] = counts.get(h, 0) + 1
    groups = sum(1 for c in counts.values() if c > 1)
    covered = sum(c for c in counts.values() if c > 1)
    return {"duplicate_groups": groups, "duplicate_chunks": covered}


def find_env_file() -> Path:
    for cand in (REPO_ROOT / ".env", MAIN_CHECKOUT / ".env"):
        if cand.exists():
            return cand
    raise SystemExit("no .env found in worktree or main checkout")


def load_env(path: Path) -> None:
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def full_report(cur) -> dict:
    def one(sql):
        cur.execute(sql)
        return cur.fetchone()[0]
    total = one("SELECT count(*) FROM chunks")
    hashed = one("SELECT count(*) FROM chunks WHERE content_hash IS NOT NULL")
    drift = one("SELECT count(*) FROM chunks WHERE content_hash IS NOT NULL AND content_hash <> md5(text)")
    orphans = one("SELECT count(*) FROM chunks c WHERE NOT EXISTS (SELECT 1 FROM documents d WHERE d.id=c.document_id)")
    discont = one("SELECT count(*) FROM (SELECT document_id FROM chunks GROUP BY document_id HAVING count(*) <> max(chunk_index)+1) s")
    cur.execute("SELECT count(*), COALESCE(sum(c),0) FROM (SELECT count(*) c FROM chunks WHERE content_hash IS NOT NULL GROUP BY content_hash HAVING count(*)>1) s")
    groups, covered = cur.fetchone()
    documents = one("SELECT count(*) FROM documents")
    report_identity = {}
    cur.execute("SELECT count(*) FROM information_schema.tables WHERE table_name='embedding_identity'")
    has_table = cur.fetchone()[0] > 0
    cur.execute("SELECT count(*) FROM information_schema.columns WHERE table_name='chunks' AND column_name='embedding_model'")
    has_col = cur.fetchone()[0] > 0
    if has_table and has_col:
        cur.execute("SELECT model, dims, source FROM embedding_identity ORDER BY id DESC LIMIT 1")
        identity_row = cur.fetchone()
        cur.execute("SELECT embedding_model, count(*) FROM chunks GROUP BY embedding_model")
        stamped_values = {r[0]: r[1] for r in cur.fetchall()}
        report_identity = identity_census(stamped_values,
                                          tuple(identity_row) if identity_row else None,
                                          total)
    else:
        report_identity = {"identity_recorded": False, "identity_model": None,
                           "identity_dims": None, "identity_source": None,
                           "identity_stamped": 0,
                           "identity_coverage_pct": coverage_pct(total, 0),
                           "identity_distinct_values": [],
                           "identity_mismatched_chunks": 0}
    return {**report_identity, "documents": documents, "total_chunks": total, "hashed": hashed,
            "coverage_pct": coverage_pct(total, hashed), "drift": drift,
            "orphan_chunks": orphans, "chunk_index_discontinuities": discont,
            "duplicate_groups": groups, "duplicate_chunks": covered}


def sample_report(cur, n: int) -> dict:
    cur.execute(
        "SELECT id, text, content_hash FROM chunks ORDER BY md5(id::text || ':' || %s) LIMIT %s",
        (SAMPLE_SEED, n))
    rows = cur.fetchall()
    res = check_rows(rows)
    total = None
    cur.execute("SELECT count(*) FROM chunks")
    total = cur.fetchone()[0]
    hashed = None
    cur.execute("SELECT count(*) FROM chunks WHERE content_hash IS NOT NULL")
    hashed = cur.fetchone()[0]
    return {"total_chunks": total, "hashed": hashed,
            "coverage_pct": coverage_pct(total, hashed),
            "drift": res["drift"], "drift_ids": res["drift_ids"],
            "sample_checked": res["checked"], "sample_missing_hash": res["missing_hash"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--sample", type=int, default=None, metavar="N")
    args = ap.parse_args(argv)
    if not args.full and args.sample is None:
        ap.error("one of --full or --sample N is required")
    load_env(find_env_file())
    db_url = os.environ.get("VIEWER_DB_URL") or os.environ.get("INGEST_DB_URL")
    if not db_url:
        raise SystemExit("VIEWER_DB_URL not set")
    import psycopg
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        conn.read_only = True
        if args.full:
            report = full_report(cur)
        else:
            report = sample_report(cur, args.sample)
    for k, v in report.items():
        print(f"{k}: {v}")
    failures = evaluate(report, full=bool(args.full))
    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print("OK: no drift" + ("; coverage 100%" if args.full else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
