#!/usr/bin/env python3
"""H2 — idempotent migration + batched backfill of chunks.content_hash.

Adds `content_hash text` to chunks (IF NOT EXISTS) and fills it with
md5(text) in keyset batches on id (rows still NULL, ordered by id),
one commit per batch, progress printed per batch, a load check
between batches (sleeps briefly while load1 > 20). Resumable:
re-running continues wherever NULLs remain. --dry-run only reports
NULL counts and changes nothing (not even the ALTER).

Secrets: VIEWER_DB_URL is read in-process from the repo .env and
never printed. Usage:
  uv run --frozen python scripts/hardening/backfill_chunk_hash.py [--dry-run] [--batch-size 2000]
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN_CHECKOUT = Path.home() / "ai" / "ingest-viewer"
LOAD_LIMIT = 20.0
BATCH_SIZE = 2000


def chunk_content_hash(text: str) -> str:
    """md5 of the chunk text — must match Postgres md5(text) (UTF-8)."""
    return hashlib.md5(text.encode()).hexdigest()


def loadavg() -> float:
    return float(Path("/proc/loadavg").read_text().split()[0])


def should_pause(load: float, limit: float = LOAD_LIMIT) -> bool:
    return load > limit


def wait_for_load(load_fn=loadavg, sleep_fn=time.sleep, log=print,
                  limit: float = LOAD_LIMIT, pause_s: float = 2.0,
                  max_pauses: int = 150) -> None:
    pauses = 0
    while should_pause(load_fn(), limit):
        pauses += 1
        if pauses > max_pauses:
            raise SystemExit(f"load still > {limit} after {max_pauses} pauses; aborting (resumable)")
        log(f"load {load_fn():.2f} > {limit}; pausing {pause_s}s")
        sleep_fn(pause_s)


def count_nulls(cur) -> int:
    cur.execute("SELECT count(*) FROM chunks WHERE content_hash IS NULL")
    return cur.fetchone()[0]


def count_total(cur) -> int:
    cur.execute("SELECT count(*) FROM chunks")
    return cur.fetchone()[0]


def fetch_null_ids(cur, batch_size: int) -> list:
    cur.execute(
        "SELECT id FROM chunks WHERE content_hash IS NULL ORDER BY id LIMIT %s",
        (batch_size,))
    return [r[0] for r in cur.fetchall()]


def apply_batch(cur, ids: list) -> int:
    cur.execute(
        "UPDATE chunks SET content_hash = md5(text) WHERE id = ANY(%s) AND content_hash IS NULL",
        (list(ids),))
    return cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else len(ids)


def run_backfill(cur, conn, batch_size: int = BATCH_SIZE, dry_run: bool = False,
                 load_fn=loadavg, sleep_fn=time.sleep, log=print) -> dict:
    """Core loop over a psycopg-like cursor/connection (fakeable in tests)."""
    total = count_total(cur)
    remaining = count_nulls(cur)
    log(f"chunks total={total} content_hash NULL={remaining}")
    if dry_run:
        log("dry-run: no changes made")
        return {"total": total, "null_before": remaining, "updated": 0,
                "batches": 0, "null_after": remaining, "dry_run": True}
    updated = 0
    batches = 0
    null_before = remaining
    while remaining > 0:
        ids = fetch_null_ids(cur, batch_size)
        if not ids:
            break
        updated += apply_batch(cur, ids)
        conn.commit()
        batches += 1
        remaining = count_nulls(cur)
        log(f"batch {batches}: rows done={updated} / NULL remaining={remaining}")
        if remaining > 0:
            wait_for_load(load_fn, sleep_fn, log)
    return {"total": total, "null_before": null_before, "updated": updated,
            "batches": batches, "null_after": remaining, "dry_run": False}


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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    args = ap.parse_args(argv)
    load_env(find_env_file())
    db_url = os.environ.get("VIEWER_DB_URL") or os.environ.get("INGEST_DB_URL")
    if not db_url:
        raise SystemExit("VIEWER_DB_URL not set")
    import psycopg
    t0 = time.time()
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        if not args.dry_run:
            cur.execute("ALTER TABLE chunks ADD COLUMN IF NOT EXISTS content_hash text")
            conn.commit()
            print("column chunks.content_hash ensured")
        else:
            cur.execute("SELECT count(*) FROM information_schema.columns WHERE table_name='chunks' AND column_name='content_hash'")
            if cur.fetchone()[0] == 0:
                total = count_total(cur)
                print(f"column chunks.content_hash MISSING; chunks total={total} content_hash NULL={total} (all)")
                print("dry-run: no changes made")
                return 0
        result = run_backfill(cur, conn, batch_size=args.batch_size, dry_run=args.dry_run)
    print(f"done in {time.time() - t0:.1f}s: {result}")
    return 0 if result["null_after"] == 0 or args.dry_run else 1


if __name__ == "__main__":
    sys.exit(main())
