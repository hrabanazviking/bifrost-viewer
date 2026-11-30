#!/usr/bin/env python3
"""H6 — migration + identity record + batched backfill of chunks.embedding_model.

Additively: creates the `embedding_identity` provenance table and
`chunks.embedding_model text` (both IF NOT EXISTS), records ONE
identity row for the current corpus (model from runtime config,
dims from the chunks.embedding column type) with
source='asserted-from-config' — honest marking: pre-existing
vectors were not stamped at creation; the identity is asserted
from the runtime config that produced them. If an identity is
already recorded with a DIFFERENT model, this refuses (hard
error naming both) and changes no chunk rows.

Backfill stamps every chunk whose embedding_model IS NULL with
the recorded model, in keyset batches on id (one commit per
batch, progress per batch, load check between batches — pause
while load1 > 20). Idempotent and resumable. --dry-run reports
only and changes nothing (not even the DDL).

Secrets: VIEWER_DB_URL is read in-process from the repo .env and
never printed. The embed model NAME is configuration, not a secret.
Usage:
  uv run --frozen python scripts/hardening/backfill_embedding_identity.py [--dry-run] [--batch-size 2000] [--model NAME]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN_CHECKOUT = Path.home() / "ai" / "ingest-viewer"
LOAD_LIMIT = 20.0
BATCH_SIZE = 2000
ASSERTED_SOURCE = "asserted-from-config"

# Load ingest/embedding_identity.py by path WITHOUT touching sys.path:
# a permanent sys.path entry for ingest/ would shadow the repo's
# `ingest` namespace package for other importers (tests/test_security).
import importlib.util as _ilu  # noqa: E402

_spec = _ilu.spec_from_file_location(
    "embedding_identity", REPO_ROOT / "ingest" / "embedding_identity.py")
_ei = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_ei)
EmbeddingIdentityMismatch = _ei.EmbeddingIdentityMismatch
check_identity = _ei.check_identity
fetch_identity = _ei.fetch_identity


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


def count_unstamped(cur) -> int:
    cur.execute("SELECT count(*) FROM chunks WHERE embedding_model IS NULL")
    return cur.fetchone()[0]


def count_total(cur) -> int:
    cur.execute("SELECT count(*) FROM chunks")
    return cur.fetchone()[0]


def fetch_unstamped_ids(cur, batch_size: int) -> list:
    cur.execute(
        "SELECT id FROM chunks WHERE embedding_model IS NULL ORDER BY id LIMIT %s",
        (batch_size,))
    return [r[0] for r in cur.fetchall()]


def apply_batch(cur, ids: list, model: str) -> int:
    cur.execute(
        "UPDATE chunks SET embedding_model = %s WHERE id = ANY(%s) AND embedding_model IS NULL",
        (model, list(ids)))
    return cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else len(ids)


def record_asserted_identity(cur, model: str, dims: int) -> dict:
    """Record the asserted identity, or verify against the recorded one."""
    recorded = fetch_identity(cur)
    if recorded is not None:
        rec_model, rec_dims, rec_source = recorded
        check_identity(rec_model, rec_dims, model, dims)  # raises on mismatch
        return {"action": "matched", "model": rec_model, "dims": rec_dims,
                "source": rec_source}
    cur.execute(
        "INSERT INTO embedding_identity (model, dims, source) VALUES (%s, %s, %s)",
        (model, dims, ASSERTED_SOURCE))
    return {"action": "recorded", "model": model, "dims": dims,
            "source": ASSERTED_SOURCE}


def run_backfill(cur, conn, model: str, dims: int, batch_size: int = BATCH_SIZE,
                 dry_run: bool = False, load_fn=loadavg,
                 sleep_fn=time.sleep, log=print) -> dict:
    """Core loop over a psycopg-like cursor/connection (fakeable in tests).

    Assumes the schema (table + column) already exists and, when not
    dry_run, records/verifies the identity before stamping."""
    total = count_total(cur)
    remaining = count_unstamped(cur)
    recorded = fetch_identity(cur)
    log(f"chunks total={total} embedding_model NULL={remaining} recorded_identity={recorded}")
    if dry_run:
        log("dry-run: no changes made")
        return {"total": total, "unstamped_before": remaining, "updated": 0,
                "batches": 0, "unstamped_after": remaining, "dry_run": True,
                "identity": recorded}
    identity = record_asserted_identity(cur, model, dims)
    conn.commit()
    log(f"identity {identity['action']}: model={identity['model']!r} dims={identity['dims']} source={identity['source']!r}")
    updated = 0
    batches = 0
    unstamped_before = remaining
    while remaining > 0:
        ids = fetch_unstamped_ids(cur, batch_size)
        if not ids:
            break
        updated += apply_batch(cur, ids, identity["model"])
        conn.commit()
        batches += 1
        remaining = count_unstamped(cur)
        log(f"batch {batches}: rows done={updated} / NULL remaining={remaining}")
        if remaining > 0:
            wait_for_load(load_fn, sleep_fn, log)
    return {"total": total, "unstamped_before": unstamped_before,
            "updated": updated, "batches": batches,
            "unstamped_after": remaining, "dry_run": False,
            "identity": (identity["model"], identity["dims"], identity["source"])}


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


def target_dims(cur) -> int:
    cur.execute("SELECT format_type(atttypid,atttypmod) FROM pg_attribute WHERE attrelid=to_regclass('public.chunks') AND attname='embedding' AND NOT attisdropped")
    row = cur.fetchone()
    match = re.fullmatch(r"vector\((\d+)\)", row[0]) if row else None
    if not match:
        raise SystemExit("chunks.embedding is not a fixed-dimension vector column")
    return int(match[1])


def _exists(cur, sql) -> bool:
    cur.execute(sql)
    return cur.fetchone()[0] > 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    ap.add_argument("--model", default=None,
                    help="embed model name (default: VIEWER_EMBED_MODEL from .env)")
    args = ap.parse_args(argv)
    load_env(find_env_file())
    db_url = os.environ.get("VIEWER_DB_URL") or os.environ.get("INGEST_DB_URL")
    if not db_url:
        raise SystemExit("VIEWER_DB_URL not set")
    model = args.model or os.environ.get("VIEWER_EMBED_MODEL")
    if not model:
        raise SystemExit("no embed model: pass --model or set VIEWER_EMBED_MODEL")
    import psycopg
    t0 = time.time()
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        dims = target_dims(cur)
        print(f"configured embed model={model!r} dims={dims}")
        if args.dry_run:
            has_table = _exists(cur, "SELECT count(*) FROM information_schema.tables WHERE table_name='embedding_identity'")
            has_col = _exists(cur, "SELECT count(*) FROM information_schema.columns WHERE table_name='chunks' AND column_name='embedding_model'")
            total = count_total(cur)
            if not has_col:
                print(f"column chunks.embedding_model MISSING; identity table {'present' if has_table else 'MISSING'}; chunks total={total} embedding_model NULL={total} (all)")
                print("dry-run: no changes made")
                return 0
            result = run_backfill(cur, conn, model, dims, batch_size=args.batch_size, dry_run=True)
        else:
            cur.execute("CREATE TABLE IF NOT EXISTS embedding_identity (id BIGSERIAL PRIMARY KEY, model TEXT NOT NULL, dims INT NOT NULL, source TEXT NOT NULL, recorded_at TIMESTAMPTZ NOT NULL DEFAULT now())")
            cur.execute("ALTER TABLE chunks ADD COLUMN IF NOT EXISTS embedding_model text")
            conn.commit()
            print("schema ensured: embedding_identity table + chunks.embedding_model column")
            try:
                result = run_backfill(cur, conn, model, dims, batch_size=args.batch_size)
            except EmbeddingIdentityMismatch as exc:
                raise SystemExit(f"REFUSED: {exc}") from exc
    print(f"done in {time.time() - t0:.1f}s: {result}")
    return 0 if result["unstamped_after"] == 0 or args.dry_run else 1


if __name__ == "__main__":
    sys.exit(main())
