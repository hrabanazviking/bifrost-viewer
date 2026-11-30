#!/usr/bin/env python3
"""Phase A accuracy harness for the Bifrost second brain (ingest-viewer).

Three pieces, all read-only against the live DB:
  1. Golden set: deterministic (seeded) sample of ~40 documents spread across
     `source` values, three query kinds per document (title / verbatim phrase /
     keywords). Judged relevant document = the document the query was derived
     from. This is a SELF-RETRIEVAL golden set: it measures retrievability and
     serves as a regression gate. It is NOT a human-judged relevance benchmark.
  2. Retrieval measurement at SQL level, copying the viewer's real query
     shapes (viewer.py _keyword_hits / _hybrid_hits, ~lines 1117-1140):
     semantic (<=> top-60), FTS (ts_rank top-60), hybrid RRF fusion (top-60).
     Metrics per path and per query kind: recall@5/10/60, precision@10, MRR.
  3. Integrity census (SQL aggregates) + extraction-fidelity proxy over the
     Skein tables (entity-name string presence in linked chunk text).

Secrets: VIEWER_DB_URL / VIEWER_OLLAMA_URL / VIEWER_EMBED_MODEL are read
in-process from the MAIN checkout's .env (~/ai/ingest-viewer/.env). They are
never printed, logged, or written to any output file.

Run:  uv run --frozen python scripts/hardening/bench_accuracy.py --phase all
"""
import argparse
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import httpx
import psycopg

SEED = 20261130
HERE = Path(__file__).resolve().parent
GOLDEN_PATH = HERE / "golden_set.json"
MAIN_ENV = Path.home() / "ai" / "ingest-viewer" / ".env"
TOP_K = 60

STOPWORDS = set("""the a an and or of to in is are was were be been being for on at by with as it its
this that these those from not no yes if then than so such into over under between about after before""".split())


def load_env() -> None:
    for line in MAIN_ENV.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip().strip('"').strip("'"))


def ro_conn():
    conn = psycopg.connect(os.environ["VIEWER_DB_URL"])
    conn.read_only = True
    return conn


def ollama_embed(text: str) -> list[float]:
    r = httpx.post(f"{os.environ['VIEWER_OLLAMA_URL']}/api/embed",
                   json={"model": os.environ["VIEWER_EMBED_MODEL"], "input": [text]},
                   timeout=120)
    r.raise_for_status()
    return r.json()["embeddings"][0]


# ---------------------------------------------------------------- golden set
def build_golden() -> dict:
    rng = random.Random(SEED)
    with ro_conn() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT d.source, array_agg(d.id ORDER BY d.id)
            FROM documents d
            WHERE EXISTS (SELECT 1 FROM chunks c WHERE c.document_id = d.id)
            GROUP BY d.source""")
        by_source = cur.fetchall()
    sources = sorted(s for s, _ in by_source)
    rng.shuffle(sources)
    docs_by_source = dict(by_source)
    chosen: list[tuple[str, int]] = []
    for s in sources:
        if len(chosen) >= 40:
            break
        chosen.append((s, rng.choice(docs_by_source[s])))
    if len(chosen) < 40:  # fewer sources than target: second pass
        for s in sources:
            if len(chosen) >= 40:
                break
            rest = [d for d in docs_by_source[s] if d not in [c[1] for c in chosen]]
            if rest:
                chosen.append((s, rng.choice(rest)))
    documents = []
    with ro_conn() as conn, conn.cursor() as cur:
        for source, doc_id in chosen:
            cur.execute("SELECT title FROM documents WHERE id=%s", (doc_id,))
            title = (cur.fetchone()[0] or "").strip()
            cur.execute("SELECT text FROM chunks WHERE document_id=%s ORDER BY chunk_index LIMIT 1", (doc_id,))
            first_text = cur.fetchone()[0]
            cur.execute("SELECT text FROM chunks WHERE document_id=%s ORDER BY chunk_index", (doc_id,))
            all_texts = [r[0] for r in cur.fetchall()]
            mid_text = all_texts[len(all_texts) // 2]
            words = re.findall(r"[A-Za-z0-9']+", mid_text)
            phrase = ""
            if len(words) >= 6:
                start = rng.randrange(0, max(1, len(words) - 8))
                phrase = " ".join(words[start:start + 8])
            toks = [w.lower() for w in re.findall(r"[A-Za-z0-9']+", (title + " ") * 3 + first_text)
                    if len(w) >= 4 and w.lower() not in STOPWORDS]
            keywords = " ".join(w for w, _ in Counter(toks).most_common(6))
            queries = []
            if title:
                queries.append({"kind": "title", "query": title})
            if phrase:
                queries.append({"kind": "phrase", "query": phrase})
            if keywords:
                queries.append({"kind": "keywords", "query": keywords})
            documents.append({"doc_id": doc_id, "source": source, "title": title, "queries": queries})
    golden = {"seed": SEED, "method": "self-retrieval golden set: queries derived from the judged document itself (title, verbatim 8-word phrase from a middle chunk, top keywords from title+first chunk). Measures retrievability / regression gate, NOT human-judged relevance.",
              "documents": documents}
    GOLDEN_PATH.write_text(json.dumps(golden, indent=1))
    return golden


# ---------------------------------------------------------------- retrieval
def dedupe_docs(doc_ids: list[int]) -> list[int]:
    seen, out = set(), []
    for d in doc_ids:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out


def path_semantic(cur, emb) -> list[int]:
    cur.execute("SELECT document_id FROM chunks WHERE embedding IS NOT NULL "
                "ORDER BY embedding <=> %s::vector LIMIT %s", (emb, TOP_K))
    return dedupe_docs([r[0] for r in cur.fetchall()])


def path_fts(cur, query: str) -> list[int]:
    cur.execute("SELECT document_id FROM chunks WHERE tsv @@ plainto_tsquery('english', %s) "
                "ORDER BY ts_rank(tsv, plainto_tsquery('english', %s)) DESC, id LIMIT %s",
                (query, query, TOP_K))
    return dedupe_docs([r[0] for r in cur.fetchall()])


def path_hybrid(cur, query: str, emb) -> list[int]:
    # SQL copied from viewer.py _hybrid_hits (k=60).
    cur.execute("""
        WITH sem AS (
            SELECT c.id, 1 - (c.embedding <=> %s::vector) AS sim,
                   ROW_NUMBER() OVER (ORDER BY c.embedding <=> %s::vector) AS sem_rank
            FROM chunks c WHERE c.embedding IS NOT NULL
            ORDER BY c.embedding <=> %s::vector LIMIT 60
        ), kw AS (
            SELECT c.id,
                   ROW_NUMBER() OVER (ORDER BY ts_rank(c.tsv, plainto_tsquery('english', %s)) DESC, c.id) AS kw_rank
            FROM chunks c WHERE c.tsv @@ plainto_tsquery('english', %s)
            ORDER BY ts_rank(c.tsv, plainto_tsquery('english', %s)) DESC, c.id LIMIT 60
        )
        SELECT c.document_id
        FROM sem FULL OUTER JOIN kw ON sem.id = kw.id
        JOIN chunks c ON c.id = COALESCE(sem.id, kw.id)
        ORDER BY COALESCE(1.0/(60+sem.sem_rank), 0) + COALESCE(1.0/(60+kw.kw_rank), 0) DESC, c.id
        LIMIT %s""", (emb, emb, emb, query, query, query, TOP_K))
    return dedupe_docs([r[0] for r in cur.fetchall()])


def measure(golden: dict) -> dict:
    rows = []
    flat = [(d["doc_id"], q["kind"], q["query"]) for d in golden["documents"] for q in d["queries"]]
    with ro_conn() as conn, conn.cursor() as cur:
        for i, (doc_id, kind, query) in enumerate(flat):
            emb = ollama_embed(query)
            for path_name, docs in (("semantic", path_semantic(cur, emb)),
                                    ("fts", path_fts(cur, query)),
                                    ("hybrid", path_hybrid(cur, query, emb))):
                rank = docs.index(doc_id) + 1 if doc_id in docs else None
                rows.append({"doc_id": doc_id, "kind": kind, "path": path_name, "rank": rank,
                             "recall@5": bool(rank and rank <= 5), "recall@10": bool(rank and rank <= 10),
                             "recall@60": rank is not None,
                             "precision@10": (1 / 10 if rank and rank <= 10 else 0.0),
                             "rr": (1.0 / rank if rank else 0.0)})
            if (i + 1) % 20 == 0:
                print(f"  measured {i + 1}/{len(flat)} queries", flush=True)
    agg = {}
    groups = defaultdict(list)
    for r in rows:
        groups[(r["path"], "ALL")].append(r)
        groups[(r["path"], r["kind"])].append(r)
    for (path_name, kind), rs in sorted(groups.items()):
        n = len(rs)
        agg[f"{path_name}|{kind}"] = {
            "n": n,
            "recall@5": sum(r["recall@5"] for r in rs) / n,
            "recall@10": sum(r["recall@10"] for r in rs) / n,
            "recall@60": sum(r["recall@60"] for r in rs) / n,
            "precision@10": sum(r["precision@10"] for r in rs) / n,
            "mrr": sum(r["rr"] for r in rs) / n}
    return {"aggregates": agg, "rows": rows}


# ---------------------------------------------------------------- census
def loadavg() -> float:
    return float(Path("/proc/loadavg").read_text().split()[0])


def census() -> dict:
    out = {}
    with ro_conn() as conn, conn.cursor() as cur:
        def one(sql, params=()):
            cur.execute(sql, params)
            return cur.fetchone()
        out["documents"] = one("SELECT count(*) FROM documents")[0]
        out["chunks"] = one("SELECT count(*) FROM chunks")[0]
        out["orphan_chunks"] = one("SELECT count(*) FROM chunks c WHERE NOT EXISTS (SELECT 1 FROM documents d WHERE d.id=c.document_id)")[0]
        out["documents_zero_chunks"] = one("SELECT count(*) FROM documents d WHERE NOT EXISTS (SELECT 1 FROM chunks c WHERE c.document_id=d.id)")[0]
        out["chunk_index_discontinuities"] = one("SELECT count(*) FROM (SELECT document_id FROM chunks GROUP BY document_id HAVING count(*) <> max(chunk_index)+1) s")[0]
        out["char_end_before_start"] = one("SELECT count(*) FROM chunks WHERE char_end < char_start")[0]
        out["char_negative"] = one("SELECT count(*) FROM chunks WHERE char_start < 0 OR char_end < 0")[0]
        cur.execute("SELECT vector_dims(embedding), count(*) FROM chunks WHERE embedding IS NOT NULL GROUP BY 1 ORDER BY 1")
        out["embedding_dims"] = {str(d): c for d, c in cur.fetchall()}
        out["chunks_null_embedding"] = one("SELECT count(*) FROM chunks WHERE embedding IS NULL")[0]
        out["documents_null_or_empty_hash"] = one("SELECT count(*) FROM documents WHERE hash IS NULL OR hash=''")[0]
        out["documents_duplicate_hash_groups"] = one("SELECT count(*) FROM (SELECT hash FROM documents WHERE hash IS NOT NULL AND hash<>'' GROUP BY hash HAVING count(*)>1) s")[0]
        out["documents_metadata_null"] = one("SELECT count(*) FROM documents WHERE metadata IS NULL")[0]
        out["documents_metadata_empty_obj"] = one("SELECT count(*) FROM documents WHERE metadata='{}'::jsonb")[0]
        out["distinct_sources"] = one("SELECT count(DISTINCT source) FROM documents")[0]
        cur.execute("SELECT source, count(*) FROM documents GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 10")
        out["source_top10"] = [{"source": s, "count": c} for s, c in cur.fetchall()]
        lo, hi = one("SELECT min(ingested_at), max(ingested_at) FROM documents")
        out["ingested_at_min"], out["ingested_at_max"] = str(lo), str(hi)
        cur.execute("SELECT content_type, count(*) FROM documents GROUP BY 1 ORDER BY 2 DESC")
        out["content_types"] = {str(t): c for t, c in cur.fetchall()}
    # duplicate chunk text: the one heavy query, gated on load
    dup = {"attempted_full": False, "sampled": False}
    if loadavg() < 20:
        try:
            with ro_conn() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '900s'")
                cur.execute("""WITH g AS (SELECT md5(text) h, count(*) c, count(DISTINCT document_id) dc
                                FROM chunks GROUP BY 1 HAVING count(*) > 1)
                               SELECT count(*), coalesce(sum(c),0),
                                      count(*) FILTER (WHERE dc=1), coalesce(sum(c) FILTER (WHERE dc=1),0),
                                      count(*) FILTER (WHERE dc>1), coalesce(sum(c) FILTER (WHERE dc>1),0) FROM g""")
                g, tot, wg, wc, xg, xc = cur.fetchone()
                dup.update({"attempted_full": True, "groups": g, "chunks_involved": tot,
                            "within_doc_groups": wg, "within_doc_chunks": wc,
                            "cross_doc_groups": xg, "cross_doc_chunks": xc})
        except Exception as e:
            dup["full_error"] = type(e).__name__
    if not dup.get("groups"):
        with ro_conn() as conn, conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '300s'")
            cur.execute("""WITH s AS (SELECT * FROM chunks ORDER BY id LIMIT 20000),
                            g AS (SELECT md5(text) h, count(*) c, count(DISTINCT document_id) dc
                                  FROM s GROUP BY 1 HAVING count(*) > 1)
                           SELECT count(*), coalesce(sum(c),0), count(*) FILTER (WHERE dc=1),
                                  count(*) FILTER (WHERE dc>1) FROM g""")
            g, tot, wg, xg = cur.fetchone()
            dup.update({"sampled": True, "sample_basis": "first 20000 chunks by id",
                        "groups": g, "chunks_involved": tot, "within_doc_groups": wg, "cross_doc_groups": xg})
    out["duplicate_chunk_text"] = dup
    return out


# ---------------------------------------------------------------- fidelity proxy
def fidelity() -> dict:
    out = {}
    with ro_conn() as conn, conn.cursor() as cur:
        def one(sql):
            cur.execute(sql)
            return cur.fetchone()[0]
        out["entities"] = one("SELECT count(*) FROM skein_entities")
        out["relations"] = one("SELECT count(*) FROM skein_relations")
        out["entity_chunk_links"] = one("SELECT count(*) FROM skein_entity_chunks")
        out["relations_subject_missing"] = one("SELECT count(*) FROM skein_relations r WHERE NOT EXISTS (SELECT 1 FROM skein_entities e WHERE e.id=r.subject_id)")
        out["relations_object_missing"] = one("SELECT count(*) FROM skein_relations r WHERE NOT EXISTS (SELECT 1 FROM skein_entities e WHERE e.id=r.object_id)")
        out["entities_zero_chunk_links"] = one("SELECT count(*) FROM skein_entities e WHERE NOT EXISTS (SELECT 1 FROM skein_entity_chunks ec WHERE ec.entity_id=e.id)")
        cur.execute("""SELECT e.name, ec.chunk_id, c.text FROM skein_entity_chunks ec
                       JOIN skein_entities e ON e.id = ec.entity_id
                       JOIN chunks c ON c.id = ec.chunk_id
                       ORDER BY md5(ec.entity_id::text || ':' || ec.chunk_id::text || ':' || %s) LIMIT 200""", (str(SEED),))
        hits, misses = 0, []
        rows = cur.fetchall()
        for name, chunk_id, text in rows:
            if name and name.lower() in (text or "").lower():
                hits += 1
            elif len(misses) < 10:
                misses.append({"entity": name, "chunk_id": chunk_id})
        out["sample_n"] = len(rows)
        out["name_in_chunk_hit_rate"] = (hits / len(rows)) if rows else None
        out["example_misses"] = misses
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="all", choices=["golden", "measure", "census", "fidelity", "all"])
    ap.add_argument("--out", default=str(HERE / "accuracy_results.json"))
    args = ap.parse_args()
    load_env()
    results = {"seed": SEED, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    golden = None
    if args.phase in ("golden", "all"):
        golden = build_golden()
        print(f"golden set: {len(golden['documents'])} documents, "
              f"{sum(len(d['queries']) for d in golden['documents'])} queries -> {GOLDEN_PATH}")
    if args.phase in ("measure", "all"):
        if golden is None:
            golden = json.loads(GOLDEN_PATH.read_text())
        results["retrieval"] = measure(golden)
        for key, a in results["retrieval"]["aggregates"].items():
            print(f"{key:22s} n={a['n']:3d} R@5={a['recall@5']:.3f} R@10={a['recall@10']:.3f} "
                  f"R@60={a['recall@60']:.3f} P@10={a['precision@10']:.3f} MRR={a['mrr']:.3f}")
    if args.phase in ("census", "all"):
        results["census"] = census()
        print(json.dumps(results["census"], indent=1, default=str))
    if args.phase in ("fidelity", "all"):
        results["fidelity"] = fidelity()
        print(json.dumps(results["fidelity"], indent=1, default=str))
    Path(args.out).write_text(json.dumps(results, indent=1, default=str))
    print(f"results -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
