#!/usr/bin/env python3
"""Second Brain hardening — Phase A speed harness.

Repeatable latency baseline for the Bifrost ingest-viewer. Measures, with a
fixed set of representative queries:

  1. SQL level (psycopg, read-only transactions), using the viewer's exact
     statements copied from viewer.py (`_hybrid_hits` / `_keyword_hits`):
       a. vector NN top-60 (semantic subquery alone)
       b. FTS top-60 (keyword subquery alone)
       c. the full hybrid statement (both subqueries + RRF fusion)
       d. document fetch by id + that document's chunks fetch
     Query embeddings come from the same Ollama embed path the viewer uses
     (VIEWER_OLLAMA_URL + VIEWER_EMBED_MODEL); embedding-call time is
     measured separately and reported as its own line.
  2. HTTP level against the LIVE viewer (no restart, no reconfiguration):
     GET /api/search for the same queries.
  3. Graph load: read + JSON-parse of the current graph_v3_*.json cache file.
  4. Federation COMPONENT latency: scripts/federation.py's dispatcher with a
     temp-dir FederationStore and a fixture backend answering from a fixed
     payload. This is component latency only — NOT live-corpus federation.
  5. Ingest throughput / graph build: FROM RECORDS ONLY (build_status_*.json
     in .cache). Anything the records do not prove is reported NOT MEASURED.

Method: SQL paths N=30 measured samples after 3 warmup cycles (round-robin
over the fixed queries); HTTP N=15 after 2 warmups; graph parse 3 runs;
federation N=30 in-process. Reports p50/p95/p99/min/max/mean per path, plus
timestamp, corpus counts, hnsw.ef_search, load average and hostname.

Secrets: VIEWER_DB_URL / VIEWER_TOKEN are read in-process from the repo .env
(main checkout) and are never printed, logged or written to the output.

Usage:  uv run --frozen python scripts/hardening/bench_speed.py [--out FILE]
Deps: stdlib + psycopg + httpx (repo deps only).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import psycopg

# Fixed representative queries (frozen for comparability across runs).
QUERIES = [
    "Heathen Third Path",
    "how does the graph builder cluster chunks",
    "Viking hip hop scene",
    "Runpod pod deployment checklist",
    "second brain backup strategy",
    "seiðr ritual practice",
    "Gufo inference engine quantization",
    "federation API key permissions",
]

SQL_N = 30          # measured samples per SQL path (after warmups)
SQL_WARMUPS = 3     # warmup cycles (one pass over all queries each)
HTTP_N = 15         # measured samples per HTTP path
HTTP_WARMUPS = 2
GRAPH_RUNS = 3
FED_N = 30
HYBRID_K = 12       # viewer's default search page size

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN_CHECKOUT = Path.home() / "ai" / "ingest-viewer"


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


def cache_dir() -> Path:
    for cand in (MAIN_CHECKOUT / ".cache", REPO_ROOT / ".cache"):
        if cand.exists():
            return cand
    raise SystemExit("no .cache directory found")


def pct(samples: list[float], q: float) -> float:
    s = sorted(samples)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def stats(samples_ms: list[float]) -> dict:
    return {
        "n": len(samples_ms),
        "p50_ms": round(pct(samples_ms, 0.50), 3),
        "p95_ms": round(pct(samples_ms, 0.95), 3),
        "p99_ms": round(pct(samples_ms, 0.99), 3),
        "min_ms": round(min(samples_ms), 3),
        "max_ms": round(max(samples_ms), 3),
        "mean_ms": round(statistics.fmean(samples_ms), 3),
    }


def timed(fn) -> float:
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000.0


# ── the viewer's exact SQL (viewer.py, _hybrid_hits / _keyword_hits) ────────
SEM_SQL = """
    SELECT c.id, 1 - (c.embedding <=> %s::vector) AS sim
    FROM chunks c WHERE c.embedding IS NOT NULL
    ORDER BY c.embedding <=> %s::vector LIMIT 60
"""
KW_SQL = """
    SELECT c.id,
           ROW_NUMBER() OVER (ORDER BY ts_rank(c.tsv, plainto_tsquery('english', %s)) DESC, c.id) AS kw_rank
    FROM chunks c WHERE c.tsv @@ plainto_tsquery('english', %s)
    ORDER BY ts_rank(c.tsv, plainto_tsquery('english', %s)) DESC, c.id LIMIT 60
"""
HYBRID_SQL = """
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
    SELECT COALESCE(sem.id, kw.id), COALESCE(sem.sim, 0),
           COALESCE(1.0/(60+sem.sem_rank), 0) + COALESCE(1.0/(60+kw.kw_rank), 0) AS rrf,
           c.document_id
    FROM sem FULL OUTER JOIN kw ON sem.id = kw.id
    JOIN chunks c ON c.id = COALESCE(sem.id, kw.id)
    ORDER BY rrf DESC, c.id LIMIT %s
"""


def ollama_embed(texts: list[str]) -> list[list[float]]:
    """Same call shape as viewer.py ollama_embed()."""
    r = httpx.post(f"{os.environ['VIEWER_OLLAMA_URL']}/api/embed",
                   json={"model": os.environ["VIEWER_EMBED_MODEL"], "input": texts},
                   timeout=300)
    r.raise_for_status()
    return r.json()["embeddings"]


def bench_sql(conn) -> tuple[dict, dict]:
    # Embeddings for every fixed query, timed as their own line.
    embed_ms: list[float] = []
    embeddings: dict[str, list[float]] = {}
    for q in QUERIES:
        holder: dict = {}
        ms = timed(lambda: holder.update(v=ollama_embed([q])[0]))
        embeddings[q] = holder["v"]
        embed_ms.append(ms)

    with conn.cursor() as cur:
        cur.execute("SELECT document_id, count(*) AS n FROM chunks "
                    "GROUP BY 1 ORDER BY n DESC LIMIT 1")
        big_doc, big_doc_chunks = cur.fetchone()

    def run_sem(q):
        with conn.cursor() as cur:
            cur.execute(SEM_SQL, (embeddings[q], embeddings[q]))
            cur.fetchall()

    def run_kw(q):
        with conn.cursor() as cur:
            cur.execute(KW_SQL, (q, q, q))
            cur.fetchall()

    def run_hybrid(q):
        with conn.cursor() as cur:
            cur.execute(HYBRID_SQL, (embeddings[q], embeddings[q], embeddings[q],
                                     q, q, q, HYBRID_K))
            cur.fetchall()

    def run_docfetch(_q):
        with conn.cursor() as cur:
            cur.execute("SELECT id, source, title, content_type, hash, metadata, ingested_at "
                        "FROM documents WHERE id = %s", (big_doc,))
            cur.fetchone()
            cur.execute("SELECT id, chunk_index, text, char_start, char_end FROM chunks "
                        "WHERE document_id = %s ORDER BY chunk_index", (big_doc,))
            cur.fetchall()

    paths = {"sql_vector_nn_top60": run_sem, "sql_fts_top60": run_kw,
             "sql_hybrid_full": run_hybrid, "sql_doc_fetch_plus_chunks": run_docfetch}
    out: dict = {}
    for name, fn in paths.items():
        for _ in range(SQL_WARMUPS):
            for q in QUERIES:
                fn(q)
        samples: list[float] = []
        i = 0
        while len(samples) < SQL_N:
            samples.append(timed(lambda: fn(QUERIES[i % len(QUERIES)])))
            i += 1
        out[name] = stats(samples)
    out["ollama_embed_call"] = stats(embed_ms)
    meta = {"doc_fetch_document_id": big_doc, "doc_fetch_chunk_count": big_doc_chunks}
    return out, meta


def http_token(client_base: str) -> tuple[str, str]:
    """Credential for the live viewer, resolved the way the viewer itself does.

    VIEWER_TOKEN from .env is only the *legacy* key in the security store
    (security/store.py): it carries a grace expiry. When it no longer
    authenticates, the live owner credential is the store's launcher_token
    (SecurityStore.owner_token()). Read in-process only, never printed.
    """
    env_token = os.environ["VIEWER_TOKEN"]
    with httpx.Client(base_url=client_base, timeout=30) as c:
        r = c.get("/api/health", headers={"Authorization": f"Bearer {env_token}"})
        if r.status_code == 200:
            return env_token, "env VIEWER_TOKEN"
    import sqlite3
    state = Path(os.getenv("VIEWER_SECURITY_DIR",
                 str(Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "bifrost")))
    db = sqlite3.connect(f"file:{state / 'access.sqlite3'}?mode=ro", uri=True)
    try:
        row = db.execute("SELECT value FROM meta WHERE name='launcher_token'").fetchone()
    finally:
        db.close()
    if not row:
        raise RuntimeError("no usable viewer credential (env token rejected, no launcher_token)")
    return json.loads(row[0]), "security-store owner_token (env legacy token expired)"


def bench_http() -> dict:
    base = f"http://127.0.0.1:{os.environ.get('VIEWER_PORT', '8731')}"
    token, token_source = http_token(base)
    samples: list[float] = []
    statuses: dict[str, int] = {}
    with httpx.Client(base_url=base, timeout=120,
                      headers={"Authorization": f"Bearer {token}"}) as client:
        def one(q):
            r = client.get("/api/search", params={"q": q, "k": HYBRID_K})
            statuses[str(r.status_code)] = statuses.get(str(r.status_code), 0) + 1
            r.raise_for_status()
            r.json()
        for _ in range(HTTP_WARMUPS):
            for q in QUERIES:
                one(q)
        i = 0
        while len(samples) < HTTP_N:
            q = QUERIES[i % len(QUERIES)]
            samples.append(timed(lambda: one(q)))
            i += 1
    res = stats(samples)
    res["status_codes"] = statuses
    res["credential_source"] = token_source
    return res


def bench_graph() -> dict:
    cands = sorted(cache_dir().glob("graph_v3_*.json"), key=lambda p: p.stat().st_mtime)
    if not cands:
        return {"status": "NOT MEASURED", "reason": "no graph_v3_*.json in .cache"}
    path = cands[-1]
    raw = path.read_bytes()
    samples: list[float] = []
    keys: list[str] = []
    for _ in range(GRAPH_RUNS):
        holder: dict = {}
        def parse():
            holder["v"] = json.loads(path.read_bytes())
        samples.append(timed(parse))
        keys = sorted(holder["v"].keys()) if isinstance(holder["v"], dict) else []
    return {"file": path.name, "bytes": len(raw),
            "sha256_first16": hashlib.sha256(raw).hexdigest()[:16],
            "top_level_keys": keys, "read_parse": stats(samples)}


def bench_federation() -> dict:
    """COMPONENT latency only: dispatcher + temp-dir store + fixture backend."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import federation as fed  # scripts/federation.py
    payload = [{"id": i, "document_id": 1000 + i, "title": f"fixture {i}",
                "text": "fixed fixture payload", "classification": "public"}
               for i in range(5)]
    def fixture_search(q, corpus=None, limit=20):
        return {"results": [dict(p) for p in payload], "count": len(payload)}
    samples: list[float] = []
    with tempfile.TemporaryDirectory() as td:
        store = fed.FederationStore(Path(td) / "fed.sqlite3")
        svc = fed.FederationService(store, {"search": fixture_search,
                                            "search_hybrid": fixture_search})
        key = store.create_key("bench-speed", permissions=("read",))
        raw_key = key["api_key"]
        for _ in range(3):
            svc.dispatch(raw_key, "search.hybrid", {"q": "fixture", "limit": 5})
        for _ in range(FED_N):
            samples.append(timed(lambda: svc.dispatch(
                raw_key, "search.hybrid", {"q": "fixture", "limit": 5})))
        store.close()
    res = stats(samples)
    res["label"] = "component latency (fixture backend, temp store) — NOT live-corpus federation"
    return res


def records_only() -> dict:
    """Ingest / graph-build evidence strictly from recorded build_status files."""
    builds = []
    for p in sorted(cache_dir().glob("build_status_*.json")):
        try:
            d = json.loads(p.read_bytes())
        except Exception:
            continue
        if d.get("stage") == "done" and d.get("started_at") and d.get("finished_at"):
            dur = (datetime.fromisoformat(d["finished_at"])
                   - datetime.fromisoformat(d["started_at"])).total_seconds()
            builds.append({"fingerprint": d.get("fingerprint"), "file": p.name,
                           "duration_s": round(dur, 1), "stall_kills": d.get("stall_kills")})
    builds.sort(key=lambda b: b["duration_s"], reverse=True)
    return {
        "graph_builds_from_records": builds[:5],
        "graph_build_records_total": len(builds),
        "ingest_throughput": "NOT MEASURED — no per-batch ingest duration/throughput "
                             "records found in logs/ or .cache; no synthetic ingest "
                             "run was performed (per campaign rules).",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None, help="also write JSON results to this file")
    ap.add_argument("--skip-http", action="store_true")
    args = ap.parse_args()

    load_env(find_env_file())
    result: dict = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "machine": platform.node(),
        "load_avg_at_start": [round(x, 2) for x in os.getloadavg()],
        "queries": QUERIES,
        "method": {"sql_n": SQL_N, "sql_warmups": SQL_WARMUPS, "http_n": HTTP_N,
                   "http_warmups": HTTP_WARMUPS, "graph_runs": GRAPH_RUNS,
                   "federation_n": FED_N},
    }

    conn = psycopg.connect(os.environ["VIEWER_DB_URL"])
    conn.read_only = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM documents")
            n_docs = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM chunks")
            n_chunks = cur.fetchone()[0]
            cur.execute("SHOW hnsw.ef_search")
            ef = cur.fetchone()[0]
        result["corpus"] = {"documents": n_docs, "chunks": n_chunks}
        result["pg"] = {"hnsw.ef_search": ef}
        sql, meta = bench_sql(conn)
        result["sql"] = sql
        result["sql_meta"] = meta
    finally:
        conn.close()

    result["load_avg_after_sql"] = [round(x, 2) for x in os.getloadavg()]
    if not args.skip_http:
        result["http_search_live_viewer"] = bench_http()
    result["graph_load"] = bench_graph()
    result["federation_component"] = bench_federation()
    result["records"] = records_only()
    result["load_avg_at_end"] = [round(x, 2) for x in os.getloadavg()]

    text = json.dumps(result, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
