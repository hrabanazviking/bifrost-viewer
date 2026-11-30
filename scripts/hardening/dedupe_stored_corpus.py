#!/usr/bin/env python3
"""Follow-through — stored-corpus dedupe (Volmarr's approval, 2026-11-30).

Clears ONLY byte-identical stored duplicates: chunk rows whose
content_hash (the H2 census column) is identical to another stored
copy. One canonical copy (lowest id) per content_hash is kept;
every distinct content_hash keeps its data — all unique data is
strictly preserved. Rows with a NULL content_hash are never
touched. Dependent linkages are preserved against the canonical
copy before any row is deleted:

* skein_entity_chunks links re-point to the canonical chunk
  (collisions collapse — the entity<->text association survives
  because the canonical text is byte-identical);
* skein_relations.evidence_chunk_ids arrays are rewritten the
  same way (replace + dedupe, never emptied by replacement);
* kg_relations / kg_extraction_progress references are expected
  to be zero (census); if any appear, the run ABORTS untouched —
  the unexpected is reported, never improvised on.

chunk_index is renumbered per document inside the same
transaction (order preserved) so the H2 verifier's discontinuity
metric stays honest. Everything runs in ONE transaction with
in-transaction asserts: distinct-hash count unchanged, deleted
count == mapped duplicate count, no duplicate groups remaining.

Modes:
  (default)     read-only census, prints JSON, changes nothing.
  --apply       perform the dedupe in one transaction.

Secrets: VIEWER_DB_URL is read in-process from the repo .env and
never printed. Usage:
  uv run --frozen python scripts/hardening/dedupe_stored_corpus.py
  uv run --frozen python scripts/hardening/dedupe_stored_corpus.py --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

CENSUS_SQL = {
    "total_chunks": "SELECT count(*) FROM chunks",
    "distinct_hashes": "SELECT count(DISTINCT content_hash) FROM chunks",
    "null_hashes": "SELECT count(*) FROM chunks WHERE content_hash IS NULL",
    "documents": "SELECT count(*) FROM documents",
}

DUP_MAP_SQL = """
CREATE TEMP TABLE dup_map ON COMMIT DROP AS
SELECT c.id AS dup_id, g.cid AS canon_id
FROM chunks c
JOIN (SELECT content_hash, min(id) AS cid
      FROM chunks GROUP BY content_hash HAVING count(*) > 1) g
  ON c.content_hash = g.content_hash AND c.id <> g.cid
"""


def load_db_url() -> str | None:
    url = os.environ.get("VIEWER_DB_URL")
    if url:
        return url
    env_file = REPO_ROOT / ".env"
    try:
        for line in env_file.read_text().splitlines():
            if line.startswith("VIEWER_DB_URL="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def census(cur) -> dict:
    out = {}
    for key, sql in CENSUS_SQL.items():
        cur.execute(sql)
        out[key] = cur.fetchone()[0]
    cur.execute(
        "SELECT count(*), COALESCE(sum(n),0)::bigint, "
        "COALESCE(sum(n-1),0)::bigint FROM "
        "(SELECT count(*) n FROM chunks GROUP BY content_hash "
        "HAVING count(*) > 1) g")
    groups, in_groups, removable = cur.fetchone()
    out["dup_groups"] = groups
    out["chunks_in_dup_groups"] = in_groups
    out["removable_copies"] = removable
    cur.execute(
        "SELECT count(*) FROM chunks c WHERE EXISTS "
        "(SELECT 1 FROM chunks o WHERE o.content_hash = c.content_hash "
        "AND o.id < c.id)")
    out["dup_rows_by_min_id"] = cur.fetchone()[0]
    return out


def dependent_census(cur) -> dict:
    cur.execute(DUP_MAP_SQL)
    out = {}
    for key, table, col in (
            ("kg_relations", "kg_relations", "chunk_id"),
            ("kg_extraction_progress", "kg_extraction_progress", "chunk_id"),
            ("skein_entity_chunks", "skein_entity_chunks", "chunk_id")):
        cur.execute(
            f"SELECT count(*) FROM {table} WHERE {col} IN "
            "(SELECT dup_id FROM dup_map)")
        out[key] = cur.fetchone()[0]
    cur.execute(
        "SELECT count(*) FROM skein_relations WHERE "
        "evidence_chunk_ids && (SELECT array_agg(dup_id) FROM dup_map)")
    out["skein_relations_arrays"] = cur.fetchone()[0]
    cur.execute(
        "WITH per AS (SELECT c.document_id, count(*) total, "
        "count(*) FILTER (WHERE m.dup_id IS NOT NULL) dups "
        "FROM chunks c LEFT JOIN dup_map m ON m.dup_id = c.id "
        "GROUP BY c.document_id) "
        "SELECT count(*) FILTER (WHERE dups > 0), "
        "count(*) FILTER (WHERE total = dups) FROM per")
    touched, emptied = cur.fetchone()
    out["documents_touched"] = touched
    out["documents_emptied"] = emptied
    cur.execute("DROP TABLE dup_map")
    return out


def apply_dedupe(conn) -> dict:
    with conn.cursor() as cur:
        before = census(cur)
        deps_before = dependent_census(cur)
        if before["null_hashes"]:
            raise RuntimeError(
                f"ABORT: {before['null_hashes']} NULL-hash rows — "
                "outside the approved fence, untouched")
        if (deps_before["kg_relations"]
                or deps_before["kg_extraction_progress"]):
            raise RuntimeError(
                "ABORT: unexpected kg dependents on duplicate rows "
                f"(kg_relations={deps_before['kg_relations']}, "
                f"kg_extraction_progress="
                f"{deps_before['kg_extraction_progress']}) — untouched")
        cur.execute(DUP_MAP_SQL)
        cur.execute("SELECT count(*) FROM dup_map")
        mapped = cur.fetchone()[0]
        if mapped != before["removable_copies"]:
            raise RuntimeError(
                f"ABORT: mapped {mapped} != census removable "
                f"{before['removable_copies']}")
        # skein_relations evidence arrays: replace dup ids with the
        # canonical id, dedupe within the array.
        cur.execute(
            "UPDATE skein_relations r SET evidence_chunk_ids = sub.arr "
            "FROM (SELECT r2.id, (SELECT array_agg(DISTINCT "
            "COALESCE(m.canon_id, e.chunk_id)) "
            "FROM unnest(r2.evidence_chunk_ids) e(chunk_id) "
            "LEFT JOIN dup_map m ON m.dup_id = e.chunk_id) arr "
            "FROM skein_relations r2 WHERE r2.evidence_chunk_ids && "
            "(SELECT array_agg(dup_id) FROM dup_map)) sub "
            "WHERE r.id = sub.id")
        arrays_rewritten = cur.rowcount
        # skein_entity_chunks: stage the canonical links, drop the
        # dup-pointing rows, restore links that were dup-only.
        cur.execute(
            "CREATE TEMP TABLE sec_restore ON COMMIT DROP AS "
            "SELECT DISTINCT s.entity_id, m.canon_id AS chunk_id "
            "FROM skein_entity_chunks s JOIN dup_map m "
            "ON s.chunk_id = m.dup_id")
        cur.execute(
            "DELETE FROM skein_entity_chunks WHERE chunk_id IN "
            "(SELECT dup_id FROM dup_map)")
        sec_deleted = cur.rowcount
        cur.execute(
            "INSERT INTO skein_entity_chunks (entity_id, chunk_id) "
            "SELECT entity_id, chunk_id FROM sec_restore "
            "ON CONFLICT DO NOTHING")
        sec_restored = cur.rowcount
        # The deletion itself (kg dependents asserted zero above;
        # remaining FK cascades have nothing left to take).
        cur.execute(
            "DELETE FROM chunks WHERE id IN (SELECT dup_id FROM dup_map)")
        deleted = cur.rowcount
        if deleted != mapped:
            raise RuntimeError(
                f"ABORT: deleted {deleted} != mapped {mapped}")
        # Renumber chunk_index per document, order preserved. The
        # UNIQUE (document_id, chunk_index) constraint forbids
        # in-place swaps, so changed rows move via a high offset
        # range (rn is unique per document, and no real index
        # approaches the offset) and settle in a second pass.
        cur.execute(
            "UPDATE chunks c SET chunk_index = r.rn + 1000000000 FROM "
            "(SELECT id, row_number() OVER (PARTITION BY document_id "
            "ORDER BY chunk_index, id) - 1 AS rn FROM chunks) r "
            "WHERE c.id = r.id AND c.chunk_index <> r.rn")
        renumbered = cur.rowcount
        cur.execute(
            "UPDATE chunks SET chunk_index = chunk_index - 1000000000 "
            "WHERE chunk_index >= 1000000000")
        after = census(cur)
        if after["distinct_hashes"] != before["distinct_hashes"]:
            raise RuntimeError(
                "ABORT: distinct content_hash count changed "
                f"{before['distinct_hashes']} -> "
                f"{after['distinct_hashes']}")
        if after["total_chunks"] != before["total_chunks"] - mapped:
            raise RuntimeError("ABORT: total chunk count mismatch")
        if after["dup_groups"] != 0:
            raise RuntimeError(
                f"ABORT: {after['dup_groups']} duplicate groups remain")
        if after["documents"] != before["documents"]:
            raise RuntimeError("ABORT: document count changed")
    conn.commit()
    return {"before": before, "dependents_before": deps_before,
            "arrays_rewritten": arrays_rewritten,
            "sec_links_deleted": sec_deleted,
            "sec_links_restored": sec_restored,
            "chunks_deleted": deleted, "chunks_renumbered": renumbered,
            "after": after}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true",
                    help="perform the dedupe (default: census only)")
    args = ap.parse_args()
    db_url = load_db_url()
    if not db_url:
        print("VIEWER_DB_URL not configured", file=sys.stderr)
        return 2
    import psycopg
    with psycopg.connect(db_url) as conn:
        if args.apply:
            result = apply_dedupe(conn)
            print(json.dumps({"mode": "apply", **result}, indent=2))
        else:
            with conn.cursor() as cur:
                report = {"census": census(cur),
                          "dependents": dependent_census(cur)}
            conn.rollback()
            print(json.dumps({"mode": "census", **report}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
