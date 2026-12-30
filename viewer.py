"""Bifröst — 3D graph viewer + knowledge layer over the knowledge DB.

A Mythic Engineering creation. See SYSTEM_VISION.md, ARCHITECTURE.md, and
PROJECT_LAWS.md in the project root for the soul, bones, and immutable rules.

Endpoints
---------
GET  /                              human workspace
GET  /explore                       preserved 3D graph
GET  /connect                       AI connection center
GET  /.well-known/bifrost.json      public credential-free discovery
GET  /api/ai/openapi.json           scoped agent contract
GET  /api/overview                  read-only corpus counts
GET  /api/admin/connection          owner connection metadata
POST /api/admin/connection          save advertised connection details
GET  /api/health                    liveness + DB/ollama/cache check
GET  /api/graph?level=chunk|doc     cached graph layer for chunks or docs
GET  /api/graph/build-status        progress of the async graph build
POST /api/graph/build               kick off (or rebuild) the graph cache in background
GET  /api/chunk/{id}                full chunk text
GET  /api/cluster-names             LLM-named HDBSCAN clusters (cached)
GET  /api/search?q=…&hyde=0         hybrid search; hyde=1 swaps query for hypothetical answer
GET  /api/gate/evidence?q=...&k=...   compact shaped evidence for yes/no gate consumers (stage one; full text via /api/chunk/{id})
GET  /api/path?a=ID&b=ID            shortest-path through the similarity graph (Dijkstra)
GET  /api/skein/status              Skein KG build state + counts
POST /api/skein/build               kick off Skein build in background
GET  /api/skein/graph               entity graph (UMAP-projected) for 3D rendering
GET  /api/skry?q=…                  query-time entity neighborhood
POST /api/ingest/url                queue a bounded URL ingest job
POST /api/ingest/text               queue a bounded text document
GET  /api/ingest/jobs               list retained ingest jobs visible to this key
GET  /api/ingest/jobs/{id}          status of a specific URL ingest job
GET  /api/admin/ingest/status       owner queue and inbox recovery diagnostics
POST /api/admin/ingest/jobs/{job_id}/retry  bounded owner retry of retained failure
GET  /api/gpu                       nvidia-smi snapshot (cached 1.5 s)
GET  /api/kg/status                 legacy llama-per-chunk batch progress (kept for comparison)
GET  /api/backups                   S-002 vault list; POST starts a manual full backup
GET  /api/backups/status            S-002 in-flight backup job state
POST /api/backups/{name}/verify     re-hash a vault against its manifest
GET  /api/backups/{name}/restore-preview  read-only restore preview (scratch target only)
GET  /api/jobs                      S-003 durable job list; POST creates from a stage plan
GET  /api/jobs/{id}                 truthful job status + progress + checkpoint summary
GET  /api/jobs/{id}/stages          per-stage progress for a durable job
GET  /api/jobs/{id}/events          event-taxonomy history for a durable job
POST /api/jobs/{id}/run             start or resume a durable job in background
POST /api/jobs/{id}/publish         publish a staged (completed) durable job
POST /api/jobs/{id}/pause           S-006 pause now / after_stage (truthful, worker-stopped)
POST /api/jobs/{id}/resume          S-006 resume a paused job (stale-plan checked)
GET  /api/quiet                     S-006 quiet-mode state; POST engages/disengages it
GET  /api/watchtower                S-011 Source Watchtower overview (last/next/retry, truthful)
POST /api/watchtower/sources        S-011 register a Watchtower source (credentials by reference only)
GET  /api/watchtower/sources/{source_id}  S-011 source detail + scan history
GET  /api/watchtower/sources/{source_id}/changes  S-011 Inspect Changes for a scan
GET  /api/watchtower/sources/{source_id}/log  S-011 per-source scan log (redacted)
POST /api/watchtower/sources/{source_id}/scan  S-011 Run One Source Now (background)
POST /api/watchtower/scan-all       S-011 Run All enabled, unpaused sources
POST /api/watchtower/retry          S-011 Retry Failed sources from their latest scans
POST /api/watchtower/sources/{source_id}/pause  S-011 pause a source (next scan cleared)
POST /api/watchtower/sources/{source_id}/resume  S-011 resume a paused source
POST /api/watchtower/sources/{source_id}/disable  S-011 disable a source
POST /api/watchtower/sources/{source_id}/enable  S-011 enable a source
POST /api/watchtower/sources/{source_id}/schedule  S-011 set a source scan interval
GET  /api/workspace/drafts          S-012 list workspace drafts
POST /api/workspace/drafts          S-012 create a draft (blank, file or corpus source)
GET  /api/workspace/drafts/{draft_id}  S-012 draft detail + revisions
POST /api/workspace/drafts/{draft_id}/revisions  S-012 append a revision (optimistic concurrency)
GET  /api/workspace/drafts/{draft_id}/diff  S-012 unified diff between revisions
GET  /api/workspace/drafts/{draft_id}/source-check  S-012 verify source unchanged (recorded hash)
POST /api/workspace/drafts/{draft_id}/publish  S-012 publish via versioned Ingest payload (authorized only)
GET  /api/libreoffice/status        S-013 LibreOffice probe (soffice version + UNO import status)
POST /api/libreoffice/convert       S-013 sandboxed headless conversion of a workspace draft revision (macros disabled, timeout enforced)
GET  /api/google/status             S-014 Google bridge status (not_configured wizard state, connections, scope tradeoff)
GET  /api/google/connect            S-014 begin per-user OAuth (PKCE authorization URL) or report not_configured
POST /api/google/callback           S-014 OAuth code exchange (token stored mode 0600, outside the repo)
POST /api/google/disconnect         S-014 revoke + drop a Google connection
GET  /api/google/files              S-014 paginated Drive browse with q filters
POST /api/google/import             S-014 picker import (selection + dry_run flag; unchanged revisions are no-ops)
POST /api/google/export             S-015 export a workspace draft revision to Drive (revision-guarded; overwrite never the default)
POST /api/google/sync               S-015 change-feed sync for a connection (cursor advances only after a page is fully applied)
GET  /api/google/conflicts          S-015 list sync conflicts with both sides' hashes and revisions
POST /api/google/conflicts/{id}/resolve  S-015 resolve a conflict (keep_local | keep_remote | keep_both; losing backup kept)
POST /api/google/revoke             S-015 revoke a Google connection (OAuth revoke + local token deleted + marked revoked)
GET  /api/longhouse                 S-016 Project Longhouse owner dashboard (status counts, active cap, decisions needed)
GET  /api/longhouse/projects        S-016 list projects (optional ?status= filter)
POST /api/longhouse/projects        S-016 create a project (active cap enforced; completed needs exit criterion)
GET  /api/longhouse/projects/{id}   S-016 project detail: tasks, repositories, dependencies, documents, critical path, timeline
POST /api/longhouse/projects/{id}/status  S-016 status change recorded as an 11.5 event (actor/source/before/after/evidence/correlation)
POST /api/longhouse/projects/{id}/tasks   S-016 create a task (registry only; never touches the corpus)
POST /api/longhouse/tasks/{id}/status     S-016 task status change recorded as an 11.5 event
POST /api/longhouse/projects/{id}/dependencies  S-016 add a task dependency (cycles refused)
POST /api/longhouse/projects/{id}/repositories  S-016 register a repository (local path and/or remote URL)
POST /api/longhouse/repositories/{id}/sync-local   S-016 read-only local git metadata sync (deduped by head revision)
POST /api/longhouse/repositories/{id}/sync-github  S-016 read-only GitHub metadata sync (GET only; deduped by event key/revision)
GET  /api/longhouse/ideas           S-016 idea vault list (backlog records only; never launches sessions)
POST /api/longhouse/ideas           S-016 add a backlog idea (launches_session is always false)
POST /api/longhouse/projects/{id}/documents  S-016 link a corpus document by stable ID
GET  /api/longhouse/search?q=...    S-016 search projects, tasks, linked documents and ideas
POST /api/longhouse/events/{id}/corroborate  S-016 corroborate a provisional agent-reported status event
GET  /api/federation/v1/openapi.json  S-018 OpenAPI document for the versioned federation API
POST /api/federation/v1/call         S-018 dispatch one federation method (federation API key, separate from owner token)
GET  /api/observatory               S-019 Observatory summary (per-source status + taxonomy counts, cached)
GET  /api/observatory/timeline      S-019 unified cross-store timeline (?taxonomy=&limit=&include_simulated=)
POST /api/observatory/dag/dry-run   S-019 validate + order a declarative DAG (dry run; executes nothing)
GET  /api/observatory/quality-profiles  S-019 versioned quality-mode profiles (roadmap 5.5)
GET  /api/observatory/graph-history S-019 expensive Skein generation history (explicit ?opt_in=1 only)
GET  /observatory                   S-019 Observatory page
POST /api/refresh                   invalidate caches; equivalent to POST /api/graph/build

All API endpoints require a token via ?token=… or Authorization: Bearer …

Robustness vows (per PROJECT_LAWS.md)
-------------------------------------
* Fault tolerance: every endpoint is wrapped in try/except; failures log
  warnings and return structured errors rather than crashing the server.
* Logging: structured logging via the `logging` module, never bare print().
* DB pooling: shared psycopg_pool.ConnectionPool, opened once at startup.
* Async build: heavy graph rebuilds run in a thread with a status endpoint;
  the loading screen never blocks indefinitely.
* Graceful degradation: ollama-dependent features (HyDE, cluster-naming) fail
  loudly but do not bring down search or graph rendering.
"""
from __future__ import annotations

import datetime
import asyncio
import logging
import os
import sys
import threading
import time
import traceback
from collections import OrderedDict, defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

import httpx
import numpy as np
import orjson
import psycopg
from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field
from security.store import AccessError, SecurityStore
from security.gateway import SecurityGateway, authorize
from security.queue import IngestQueue
from security.routes import router as security_router
from security.connections import router as connection_router
from runtime_support import atomic_json, valid_graph
import build_governor as bg
from inference import from_environment


# ─── request models ─────────────────────────────────────────────────────────

class IngestUrlRequest(BaseModel):
    """POST body for /api/ingest/url. See docs/bugs/0009 for why this exists."""
    url: str = Field(min_length=1, max_length=4096)


class IngestTextRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")
    text: str = Field(min_length=1, max_length=200000)

# ─── config ─────────────────────────────────────────────────────────────────

PROJECT = Path(__file__).parent.resolve()
load_dotenv(PROJECT / ".env")

DB_URL = os.environ["VIEWER_DB_URL"]
BIND_HOST = os.environ.get("VIEWER_BIND_HOST", "127.0.0.1")
PORT = int(os.environ.get("VIEWER_PORT", "8731"))
TOKEN = os.environ["VIEWER_TOKEN"]
SECURITY_DIR = Path(os.getenv("VIEWER_SECURITY_DIR", str(Path(os.getenv("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "bifrost")))
_security_store = None
_ingest_queue = None
_security_lock = threading.RLock()
_chat_router = None


def get_chat_router():
    global _chat_router
    with _security_lock:
        if _chat_router is None:
            _chat_router = from_environment(OLLAMA_URL, CHAT_MODEL)
        return _chat_router


def chat_health():
    try:
        return get_chat_router().health()
    except (OSError, ValueError, KeyError):
        log.warning("Chat configuration unavailable; check private backend settings")
        return {"ready": False, "last_error": "configuration", "embeddings_provider": "ollama"}


def get_security():
    global _security_store
    with _security_lock:
        if _security_store is None:
            _security_store = SecurityStore(SECURITY_DIR, TOKEN, os.getenv("VIEWER_RECOVERY_EMAIL", ""))
        return _security_store


def get_ingest_queue():
    global _ingest_queue
    with _security_lock:
        if _ingest_queue is None:
            env = Path(os.getenv("VIEWER_API_INGEST_ENV_FILE", str(SECURITY_DIR / "ingest.env")))
            _ingest_queue = IngestQueue(get_security(), INGEST_DIR, env)
        return _ingest_queue

EDGE_TOP_K = int(os.environ.get("VIEWER_EDGE_TOP_K", "4"))
EDGE_MIN_SIM = float(os.environ.get("VIEWER_EDGE_MIN_SIM", "0.55"))
HDBSCAN_MIN_CLUSTER = int(os.environ.get("VIEWER_HDBSCAN_MIN_CLUSTER", "8"))
# Above this chunk count, cluster a random subsample and propagate labels by
# 1-NN cosine. Full HDBSCAN on >20k chunks takes 30+ min on one core.
HDBSCAN_SUBSAMPLE_ABOVE = int(os.environ.get("VIEWER_HDBSCAN_SUBSAMPLE_ABOVE", "12000"))
HDBSCAN_SUBSAMPLE_SIZE = int(os.environ.get("VIEWER_HDBSCAN_SUBSAMPLE_SIZE", "6000"))
# docs/bugs/0017: if the graph_builder subprocess goes this long without
# updating its status file, treat it as stalled and kill it.
BUILD_STALL_AFTER_SEC = int(os.environ.get("VIEWER_BUILD_STALL_AFTER_SEC", "600"))
# docs/bugs/0021: the builder heartbeats its status file (graph_builder.py),
# so file staleness now means the process is dead or wedged whole. A live
# builder may still sit in one stage a long time (UMAP over ~119k chunks);
# the stage ceiling is the honest bound for "wedged in a stage", and the
# stall-kill breaker makes a kill-respawn loop impossible: after
# BUILD_MAX_STALL_KILLS watchdog kills of one fingerprint, automatic
# respawn stops until a human forces a build (POST /api/graph/build).
# docs/bugs/0023: paced builds are slow BY DESIGN (Volmarr, 2026-12-26),
# so the stage ceiling is now only a backstop for a truly stuck stage.
# The primary wedge detector is the CPU-progress tier in
# _watchdog_check, and build_governor owns retry pacing/parking.
BUILD_STAGE_CEILING_SEC = int(os.environ.get("VIEWER_BUILD_STAGE_CEILING_SEC", "21600"))
BUILD_MAX_STALL_KILLS = int(os.environ.get("VIEWER_BUILD_MAX_STALL_KILLS", "2"))
# H5 (docs/hardening/PLAN.md): Skein build supervision mirrors the graph
# pattern — a status file (CACHE_DIR/skein_build_status.json) heartbeated
# by a viewer monitor thread independent of stage progress, a two-tier
# watchdog whose kill authority is a dead heartbeat only (a live
# heartbeat is never killed, however long the stage runs — 0021), and a
# persisted stall_kills loop guard. See docs/hardening/H5_RECORD.md.
SKEIN_HEARTBEAT_SEC = float(os.environ.get("VIEWER_SKEIN_HEARTBEAT_SEC", "20"))
SKEIN_STALL_AFTER_SEC = int(os.environ.get("VIEWER_SKEIN_STALL_AFTER_SEC", "600"))
SKEIN_STAGE_CEILING_SEC = int(os.environ.get("VIEWER_SKEIN_STAGE_CEILING_SEC", "3600"))
SKEIN_MAX_STALL_KILLS = int(os.environ.get("VIEWER_SKEIN_MAX_STALL_KILLS", "2"))
# Skein builder selector: "v2" selects the `skein build-v2` CLI verb; any
# other value keeps the original `skein build`. Flip via .env + restart —
# no code edit needed.
SKEIN_BUILDER = os.environ.get("VIEWER_SKEIN_BUILDER", "v1").strip().lower()


def _skein_build_argv() -> list[str]:
    if SKEIN_BUILDER == "v2":
        return ["uv", "run", "skein", "build-v2"]
    return ["uv", "run", "skein", "build"]
EDGE_LABEL_TERMS = int(os.environ.get("VIEWER_EDGE_LABEL_TERMS", "4"))
OLLAMA_URL = os.environ["VIEWER_OLLAMA_URL"]
EMBED_MODEL = os.environ["VIEWER_EMBED_MODEL"]
CHAT_MODEL = os.environ["VIEWER_CHAT_MODEL"]
DB_TIMEOUT = float(os.environ.get("VIEWER_DB_TIMEOUT", "5"))
RECOVERY_INTERVAL = float(os.environ.get("VIEWER_RECOVERY_INTERVAL", "30"))
BUILD_RETRY_DELAY = float(os.environ.get("VIEWER_BUILD_RETRY_DELAY", "120"))
LOOPBACK_HOST = os.environ.get("VIEWER_LOOPBACK_HOST", "127.0.0.1")
EDGE_BLOCK_SIZE = max(1, int(os.environ.get("VIEWER_EDGE_BLOCK_SIZE", "256")))

CACHE_DIR = Path(os.environ.get("VIEWER_CACHE_DIR", str(PROJECT / ".cache")))
CACHE_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR = Path(os.environ.get("VIEWER_LOG_DIR", str(PROJECT / "logs")))
LOG_DIR.mkdir(parents=True, exist_ok=True)

# ─── logging ────────────────────────────────────────────────────────────────

_log_fmt = "%(asctime)s [%(levelname).1s] %(name)s: %(message)s"
logging.basicConfig(
    level=logging.INFO,
    format=_log_fmt,
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_DIR / "bifrost.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("bifrost")


def warn_if_env_token_legacy_expired(store=None, token=None) -> bool:
    """H9: fail LOUDLY (log only) when the VIEWER_TOKEN env value is the
    security store's legacy key past its grace period. Tooling that trusts
    that env token otherwise fails silently with 401s; live auth uses the
    security store's launcher_token. No auth behaviour changes here, and
    no token value is ever logged. Returns True iff the warning fired."""
    token = TOKEN if token is None else token
    if not token:
        return False
    try:
        store = get_security() if store is None else store
        expired = store.is_expired_legacy_token(token)
    except Exception as e:  # classification must never break startup
        log.warning("could not classify env VIEWER_TOKEN against the security store: %s", e)
        return False
    if expired:
        log.warning(
            "VIEWER_TOKEN in env is a legacy key past its grace period; "
            "live auth uses the security store launcher_token — "
            "tooling must not rely on the env token")
    return expired

# ─── DB pool (opened lazily so import does not require the DB) ──────────────

_pool: Optional[ConnectionPool] = None
_pool_lock = threading.Lock()


def _configure_conn(conn: psycopg.Connection) -> None:
    register_vector(conn)


def get_pool() -> ConnectionPool:
    global _pool
    with _pool_lock:
        if _pool is None or _pool.closed:
            _pool = ConnectionPool(
                DB_URL, min_size=1, max_size=8, timeout=DB_TIMEOUT,
                kwargs={"autocommit": False, "connect_timeout": max(1, int(DB_TIMEOUT)), "options": "-c statement_timeout=30000 -c lock_timeout=5000"},
                configure=_configure_conn, open=True,
            )
            log.info("opened DB connection pool")
    return _pool


def db_conn():
    """Return a pool-managed connection context manager.

    Usage::

        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(...)

    docs/bugs/0019: the return type is `psycopg_pool.PoolConnectionContext`
    (a context manager that yields `psycopg.Connection`). We deliberately
    do not import the internal type into the annotation — it isn't part of
    `psycopg_pool`'s public surface — but the contract is documented here.
    """
    return get_pool().connection()


def close_pool() -> None:
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    if pool is not None:
        pool.close()


# ─── app + lifespan + auth ──────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan context manager — docs/bugs/0016 replaces the
    deprecated @app.on_event("startup") / ("shutdown") decorators."""
    log.info("Bifröst starting · host=%s port=%s", BIND_HOST, PORT)
    warn_if_env_token_legacy_expired()
    try:
        get_pool()
    except Exception as e:
        log.warning("DB pool could not open at startup (will retry on demand): %s", e)
    get_ingest_queue().start()
    try:
        _skein_recover()
    except Exception as e:
        log.warning("skein build recovery deferred at startup: %s", e)
    _reconcile_graph_startup()
    maintenance = asyncio.create_task(_maintenance_loop())
    try:
        yield
    finally:
        get_ingest_queue().stop()
        maintenance.cancel()
        try:
            await maintenance
        except asyncio.CancelledError:
            pass
    # shutdown
    global _pool
    if _pool is not None:
        try:
            close_pool()
        except Exception as e:
            log.warning("error closing pool: %s", e)
    log.info("Bifröst shutting down")
    global _chat_router
    if _chat_router is not None:
        _chat_router.close()
        _chat_router = None


app = FastAPI(title="Bifröst", docs_url=None, redoc_url=None, lifespan=lifespan)


def orj(payload: Any, status_code: int = 200, headers: dict | None = None) -> Response:
    """orjson-serialized Response. Faster than FastAPI's default JSONResponse,
    and handles numpy types out of the box (option NUMPY_SERIALIZE_NUMPY)."""
    body = orjson.dumps(payload, option=orjson.OPT_SERIALIZE_NUMPY)
    return Response(content=body, status_code=status_code, media_type="application/json",
                    headers=headers)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    return orj({"error": "Invalid request data", "details": [
        {"location": list(error["loc"]), "message": error["msg"], "type": error["type"]}
        for error in exc.errors()]}, 422)


def require_token(request: Request):
    """All data routes require a credential with the needed scope."""
    try:
        return getattr(request.state, "principal", None) or authorize(get_security(), request.scope)
    except AccessError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from None


def safely(name: str):
    """Decorator: wrap an endpoint with try/except → 500 + structured log."""
    def wrap(fn):
        from functools import wraps

        @wraps(fn)
        def inner(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except AccessError as exc:
                return Response(orjson.dumps({"error": str(exc)}), status_code=exc.status,
                                media_type="application/json",
                                headers={"Retry-After": str(exc.retry)} if exc.retry else {})
            except HTTPException:
                raise
            except Exception as e:
                log.warning("endpoint %s failed: %s\n%s", name, e, traceback.format_exc())
                return orj({"error": "Service operation failed; see private server logs", "endpoint": name}, status_code=500)
        return inner
    return wrap


# ─── graph build ────────────────────────────────────────────────────────────

_STOPWORDS = set("""
a an and are as at be by for from has have he her his i in is it its of on or that
the their them they this to was were will with you your we our us not no but if
""".split())


def chunk_top_terms(texts: list[str], top_n: int = 12) -> list[set[str]]:
    """Per-chunk top tf-idf terms (for cheap edge-label intersection)."""
    from sklearn.feature_extraction.text import TfidfVectorizer
    vec = TfidfVectorizer(
        max_features=4000, stop_words="english", lowercase=True,
        token_pattern=r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\-']{2,}",
    )
    mat = vec.fit_transform(texts)
    vocab = np.array(vec.get_feature_names_out())
    out: list[set[str]] = []
    for i in range(mat.shape[0]):
        row = mat.getrow(i)
        if row.nnz == 0:
            out.append(set())
            continue
        idx = row.indices
        data = row.data
        order = np.argsort(-data)[:top_n]
        out.append({w for w in vocab[idx[order]] if w not in _STOPWORDS})
    return out


def doc_palette(doc_ids: list[int]) -> dict[int, str]:
    uniq = sorted(set(doc_ids))
    return {d: f"hsl({int(360 * i / max(1, len(uniq)))}, 80%, 60%)" for i, d in enumerate(uniq)}


def cluster_palette(cluster_ids: list[int]) -> dict[int, str]:
    uniq = sorted({c for c in cluster_ids if c >= 0})
    pal = {c: f"hsl({int(360 * i / max(1, len(uniq)))}, 70%, 55%)" for i, c in enumerate(uniq)}
    pal[-1] = "#5a5f7a"
    return pal


def fingerprint() -> str:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM chunks")
        n, max_id = cur.fetchone()
    return f"v3_{n}_{max_id}"


def cache_path(fp: str) -> Path:
    return CACHE_DIR / f"graph_{fp}.json"


# ─── build_graph: phase helpers (each one ≤ 50 lines, per ME Iron Law) ─────
# docs/bugs/0013: the orchestrator below delegates to these single-purpose
# functions so build_graph itself stays small and each phase can be tested
# or replaced in isolation.

def _load_chunk_rows() -> list[tuple]:
    """Pull every chunk + its embedding + its document metadata. The single
    DB call for the whole build."""
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.id, c.document_id, c.chunk_index, c.text, c.embedding,
                   d.title, d.content_type, d.source
            FROM chunks c JOIN documents d ON c.document_id = d.id
            WHERE c.embedding IS NOT NULL ORDER BY c.id
            """
        )
        return cur.fetchall()


def _normalize_unit(embeddings: np.ndarray) -> np.ndarray:
    """L2-normalize each row of `embeddings` so dot product == cosine sim."""
    norms = np.linalg.norm(embeddings.astype(np.float64), axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (embeddings / norms).astype(np.float32)


def _project_umap_3d(embeddings: np.ndarray, n: int) -> np.ndarray:
    """3-D UMAP projection rescaled to fit a 200-unit viewer box."""
    if n <= 4:
        return np.zeros((n, 3), dtype=np.float32)
    import umap
    n_neighbors = max(2, min(15, n - 1))
    reducer = umap.UMAP(n_components=3, n_neighbors=n_neighbors, metric="cosine",
                       min_dist=0.1, random_state=42)
    coords = reducer.fit_transform(embeddings)
    coords = coords - coords.mean(axis=0)
    scale = 200.0 / max(1e-6, np.abs(coords).max())
    return coords * scale


def _cluster_subsampled(unit: np.ndarray, n: int, step) -> np.ndarray:
    """HDBSCAN on a deterministic random subsample, then 1-NN label propagation
    to all chunks. Used when n > HDBSCAN_SUBSAMPLE_ABOVE — full HDBSCAN is
    O(N²) and intolerably slow on >15k vectors. See docs/bugs (graph stall)."""
    import hdbscan
    step(f"HDBSCAN clustering · subsample {HDBSCAN_SUBSAMPLE_SIZE}/{n}", 0.55)
    rng = np.random.default_rng(42)
    sample_idx = rng.choice(n, size=min(n, HDBSCAN_SUBSAMPLE_SIZE), replace=False)
    sample_idx.sort()
    sample_unit = unit[sample_idx]
    clusterer = hdbscan.HDBSCAN(
        min_cluster_size=HDBSCAN_MIN_CLUSTER,
        min_samples=max(2, HDBSCAN_MIN_CLUSTER // 4),
        metric="euclidean", cluster_selection_method="eom",
    )
    sample_labels = clusterer.fit_predict(sample_unit)
    step("propagating cluster labels via 1-NN cosine", 0.66)
    labels = np.empty(n, dtype=int)
    for start in range(0, n, EDGE_BLOCK_SIZE):
        stop = min(n, start + EDGE_BLOCK_SIZE)
        nearest = np.argmax(unit[start:stop] @ sample_unit.T, axis=1)
        labels[start:stop] = sample_labels[nearest]
    return labels


def _cluster_full(unit: np.ndarray) -> np.ndarray:
    """Full HDBSCAN on all chunks (used when n ≤ HDBSCAN_SUBSAMPLE_ABOVE)."""
    import hdbscan
    clusterer = hdbscan.HDBSCAN(
        min_cluster_size=HDBSCAN_MIN_CLUSTER,
        min_samples=max(2, HDBSCAN_MIN_CLUSTER // 4),
        metric="euclidean", cluster_selection_method="eom",
    )
    return clusterer.fit_predict(unit)


def _cluster_chunks(unit: np.ndarray, n: int, step) -> np.ndarray:
    """Dispatch to subsampled or full HDBSCAN; degrades to all-noise on
    exception (per Law of Fault Tolerance — clusters are an enrichment,
    their absence does not break the rest of the graph)."""
    cluster_ids = np.full(n, -1, dtype=int)
    if n < max(HDBSCAN_MIN_CLUSTER * 2, 10):
        return cluster_ids
    try:
        if n > HDBSCAN_SUBSAMPLE_ABOVE:
            return _cluster_subsampled(unit, n, step)
        step("HDBSCAN clustering", 0.55)
        return _cluster_full(unit)
    except Exception as e:
        log.warning("HDBSCAN failed: %s — proceeding without clusters", e)
        return cluster_ids


def _compute_term_sets(texts: list[str]) -> list[set[str]]:
    """Per-chunk top tf-idf terms. Returns empty sets on failure."""
    try:
        return chunk_top_terms(texts, top_n=12)
    except Exception as e:
        log.warning("tf-idf failed: %s — edges will have no shared-term labels", e)
        return [set() for _ in texts]


def _build_top_k_edges(
    unit: np.ndarray, ids: list, term_sets: list[set[str]], n: int,
) -> list[dict]:
    """Exact cosine neighbors in row blocks; memory scales with block size."""
    k = min(EDGE_TOP_K, n - 1)
    if k <= 0:
        return []
    seen: set[tuple[int, int]] = set()
    links: list[dict] = []
    for start in range(0, n, EDGE_BLOCK_SIZE):
        stop = min(n, start + EDGE_BLOCK_SIZE)
        sim = unit[start:stop] @ unit.T
        sim[np.arange(stop - start), np.arange(start, stop)] = -1.0
        indices = np.argpartition(-sim, kth=k - 1, axis=1)[:, :k]
        for local, neighbors in enumerate(indices):
            i = start + local
            for j in neighbors:
                j = int(j)
                score = float(sim[local, j])
                a, b = sorted((i, j))
                if score < EDGE_MIN_SIM or i == j or (a, b) in seen:
                    continue
                seen.add((a, b))
                shared = sorted(term_sets[a] & term_sets[b])[:EDGE_LABEL_TERMS]
                links.append({"source": ids[a], "target": ids[b],
                              "sim": round(score, 3), "shared": shared})
    return links


def _build_chunk_payload(
    fp: str, rows: list[tuple], coords: np.ndarray,
    cluster_ids: np.ndarray, links: list[dict],
    doc_color: dict[int, str], cl_color: dict[int, str],
    doc_meta: dict[int, tuple], doc_ids: list[int], ids: list, n: int,
) -> dict:
    """Assemble the chunk-level payload (nodes + links + clusters + stats)."""
    chunk_nodes = []
    for i, r in enumerate(rows):
        cid, did, cidx, text, _emb, title, ctype, source = r
        snippet = text if len(text) <= 200 else text[:200] + "…"
        cl = int(cluster_ids[i])
        chunk_nodes.append({
            "id": cid, "doc_id": did, "doc_title": title, "content_type": ctype,
            "chunk_index": cidx, "snippet": snippet, "cluster": cl,
            "color_doc": doc_color[did], "color_cluster": cl_color[cl],
            "x": float(coords[i, 0]), "y": float(coords[i, 1]), "z": float(coords[i, 2]),
        })
    documents_meta = [
        {"id": d, "title": doc_meta[d][0], "content_type": doc_meta[d][1],
         "source": doc_meta[d][2], "color": doc_color[d]}
        for d in sorted(set(doc_ids))
    ]
    clusters_meta: list[dict] = []
    for cl in sorted(set(cluster_ids.tolist())):
        if cl < 0:
            continue
        mask = cluster_ids == cl
        centroid = coords[mask].mean(axis=0)
        sample = [int(ids[i]) for i in np.where(mask)[0][:8]]
        clusters_meta.append({
            "id": int(cl), "size": int(mask.sum()), "color": cl_color[cl],
            "centroid": [float(centroid[0]), float(centroid[1]), float(centroid[2])],
            "sample_chunk_ids": sample,
        })
    return {
        "fingerprint": fp, "nodes": chunk_nodes, "links": links,
        "documents": documents_meta, "clusters": clusters_meta,
        "stats": {"n_chunks": n, "n_docs": len(documents_meta),
                  "n_edges": len(links), "n_clusters": len(clusters_meta),
                  "edge_top_k": EDGE_TOP_K, "edge_min_sim": EDGE_MIN_SIM},
    }


def _build_document_payload(
    fp: str, doc_ids: list[int], coords: np.ndarray, unit: np.ndarray,
    doc_meta: dict[int, tuple], doc_color: dict[int, str],
) -> dict:
    """Aggregate one node per document at the centroid of its chunks'
    coordinates; cross-doc edges from mean-centroid cosine similarity."""
    doc_to_idx: dict[int, list[int]] = defaultdict(list)
    for i, d in enumerate(doc_ids):
        doc_to_idx[d].append(i)

    doc_nodes = []
    for d in sorted(doc_to_idx):
        idxs = doc_to_idx[d]
        c = coords[idxs].mean(axis=0)
        title, ctype, source = doc_meta[d]
        doc_nodes.append({
            "id": d, "doc_id": d, "doc_title": title, "content_type": ctype,
            "snippet": f"{len(idxs)} chunks · {ctype}",
            "color_doc": doc_color[d], "color_cluster": doc_color[d],
            "size_chunks": len(idxs),
            "x": float(c[0]), "y": float(c[1]), "z": float(c[2]),
        })

    unique_docs = sorted(doc_to_idx)
    doc_centroids = {d: unit[doc_to_idx[d]].mean(axis=0) for d in unique_docs}
    for d, v in doc_centroids.items():
        nv = np.linalg.norm(v)
        if nv > 0:
            doc_centroids[d] = v / nv

    doc_vectors = np.asarray([doc_centroids[d] for d in unique_docs], dtype=np.float32)
    doc_links = _build_top_k_edges(doc_vectors, unique_docs, [set()] * len(unique_docs), len(unique_docs))

    documents_meta = [
        {"id": d, "title": doc_meta[d][0], "content_type": doc_meta[d][1],
         "source": doc_meta[d][2], "color": doc_color[d]}
        for d in unique_docs
    ]
    return {
        "fingerprint": fp, "nodes": doc_nodes, "links": doc_links,
        "documents": documents_meta, "clusters": [],
        "stats": {"n_chunks": len(doc_ids), "n_docs": len(documents_meta),
                  "n_edges": len(doc_links), "n_clusters": 0,
                  "edge_top_k": EDGE_TOP_K, "edge_min_sim": EDGE_MIN_SIM},
    }


def _empty_graph_payload(fp: str) -> dict:
    """Returned when the corpus has zero chunks. Same shape, all empty."""
    empty = {"fingerprint": fp, "nodes": [], "links": [], "documents": [],
             "clusters": [], "stats": {"n_chunks": 0, "n_docs": 0, "n_edges": 0,
             "n_clusters": 0, "edge_top_k": EDGE_TOP_K, "edge_min_sim": EDGE_MIN_SIM}}
    return {"chunk": empty, "document": empty}


def build_graph(fp: str, progress=None, pace=None, ckpt=None) -> dict:
    """Compute chunk-level + doc-level graphs in one pass.

    Orchestrator: each named phase is a helper above. `progress` is called
    with (stage_name, fraction) at each major checkpoint so the subprocess
    can report live state via build_status_<fp>.json. `pace` (docs/bugs/
    0023) is called before each heavy phase so the builder can yield to a
    busy machine; `ckpt` lets a killed build resume after its last saved
    stage instead of starting over.
    """
    def gate(name: str, frac: float) -> None:
        if pace:
            try:
                pace(name, frac)
            except Exception:
                pass

    def step(name: str, frac: float) -> None:
        if progress:
            try:
                progress(name, frac)
            except Exception:
                pass
        log.info("graph build · %s (%.0f%%)", name, frac * 100)

    step("loading chunks from db", 0.02)
    rows = _load_chunk_rows()
    if not rows:
        return _empty_graph_payload(fp)

    ids = [r[0] for r in rows]
    doc_ids = [r[1] for r in rows]
    texts = [r[3] for r in rows]
    embeddings = np.array([r[4] for r in rows], dtype=np.float32)
    if embeddings.ndim != 2 or not np.isfinite(embeddings).all():
        raise ValueError("corpus contains malformed embeddings; existing graph preserved")
    unit = _normalize_unit(embeddings)
    n = len(rows)
    doc_meta = {r[1]: (r[5], r[6], r[7]) for r in rows}

    coords = ckpt.load_array("umap_coords", n) if ckpt else None
    if coords is not None:
        step(f"UMAP projection ({n} chunks) · checkpoint resumed", 0.08)
    else:
        gate(f"UMAP projection ({n} chunks)", 0.08)
        step(f"UMAP projection ({n} chunks)", 0.08)
        coords = _project_umap_3d(embeddings, n)
        if ckpt:
            ckpt.save_array("umap_coords", coords)

    cluster_ids = ckpt.load_array("cluster_ids", n) if ckpt else None
    if cluster_ids is not None:
        step("HDBSCAN clustering · checkpoint resumed", 0.55)
    else:
        gate("HDBSCAN clustering", 0.5)
        cluster_ids = _cluster_chunks(unit, n, step)
        if ckpt:
            ckpt.save_array("cluster_ids", cluster_ids)

    term_sets = ckpt.load_pickle("term_sets", n) if ckpt else None
    if term_sets is not None:
        step("computing edge labels (tf-idf) · checkpoint resumed", 0.72)
    else:
        gate("computing edge labels (tf-idf)", 0.7)
        step("computing edge labels (tf-idf)", 0.72)
        term_sets = _compute_term_sets(texts)
        if ckpt:
            ckpt.save_pickle("term_sets", term_sets)

    gate("computing top-K edges", 0.8)
    step("computing top-K edges", 0.82)
    links = _build_top_k_edges(unit, ids, term_sets, n)

    doc_color = doc_palette(doc_ids)
    cl_color = cluster_palette(cluster_ids.tolist())

    step("assembling payloads", 0.92)
    chunk_payload = _build_chunk_payload(
        fp, rows, coords, cluster_ids, links,
        doc_color, cl_color, doc_meta, doc_ids, ids, n,
    )
    doc_payload = _build_document_payload(
        fp, doc_ids, coords, unit, doc_meta, doc_color,
    )

    step("done", 1.0)
    return {"chunk": chunk_payload, "document": doc_payload}


# ─── async graph build (out-of-process so it cannot GIL-block the server) ───

# The state machine now lives in a JSON file under .cache/, written by the
# graph_builder.py subprocess and read by /api/graph/build-status.

import graph_attempts as ga

_build_proc_lock = threading.RLock()
_graph_lease = None
_build_proc: dict = {"proc": None, "fp": None, "started_at": None, "log_path": None}


def _build_status_path(fp: str) -> Path:
    return CACHE_DIR / f"build_status_{fp}.json"


def _governor_state_path() -> Path:
    return CACHE_DIR / "build_governor.json"


def _governor_log_path() -> Path:
    return LOG_DIR / "build_governor.log"


def _graph_owner_lease() -> bool:
    """One viewer owns graph-attempt state for its lifetime."""
    global _graph_lease
    if _graph_lease is not None:
        return True
    import fcntl
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        stream = (CACHE_DIR / "graph_owner.lock").open("a")
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            stream.close()
            raise
        _graph_lease = stream
        return True
    except OSError as exc:
        log.warning("graph ownership unavailable: %s", exc)
        return False


def _attempt_state():
    return ga.read_state(_governor_state_path(), bg.default_state)


def _save_attempt_state(state):
    # Do not use bg.save_state: the latter swallows write errors.
    atomic_json(_governor_state_path(), state)


def _reconcile_graph_startup() -> bool:
    """No adoption after crash: park a retained attempt or legacy live status."""
    with _build_proc_lock:
        if not _graph_owner_lease():
            return False
        try:
            state = _attempt_state()
            statuses = [orjson.loads(p.read_bytes()) for p in CACHE_DIR.glob("build_status_*.json")
                        if not p.name.startswith("build_status_entity_")]
            reason = ga.park_reason(state, statuses)
            if reason:
                log.warning("graph admission parked: %s", reason)
            return reason is None
        except Exception as exc:
            log.warning("graph admission parked: %s", exc)
            return False


def _record_graph_terminal(fp, outcome, rc):
    state = _attempt_state()
    ident = _build_proc.get("attempt_id")
    if ga.receipt(state, ident, fp, outcome, rc, time.time(), bg):
        _save_attempt_state(state)


def _read_build_status(fp: str) -> dict:
    default = {"running": False, "stage": "idle", "progress": 0.0,
               "started_at": None, "finished_at": None, "error": None, "fingerprint": fp}
    try:
        payload = orjson.loads(_build_status_path(fp).read_bytes())
        if not isinstance(payload, dict):
            raise ValueError("status must be an object")
        result = {**default, **payload}
        if "schema_version" in payload and (type(payload["schema_version"]) is not int
                                             or payload["schema_version"] != ga.SCHEMA):
            return {**result, "stage": "uncertain", "error": "unknown graph status schema"}
        return result
    except FileNotFoundError:
        return default
    except Exception as exc:
        return {**default, "stage": "status-unreadable", "error": str(exc)}


def kick_off_build(force: bool = False) -> bool:
    """Repair absent/corrupt caches, while keeping a previous good file intact."""
    import subprocess
    try:
        fp = fingerprint()
    except Exception as exc:
        log.warning("cannot compute fingerprint: %s", exc)
        return False
    with _build_proc_lock:
        current = _build_proc["proc"]
        if current is not None:
            _checked_build_status(_build_proc["fp"])
            if current.poll() is None:
                return False
        if not _reconcile_graph_startup():
            return False
        if not force and _graph_cache_valid(fp):
            return False
        # docs/bugs/0023: the build governor owns respawn policy now.
        # Debounce coalesces an ingest burst into ONE build of the newest
        # fingerprint; failures retry after escalating waits at slower
        # paces; after VIEWER_BUILD_MAX_ATTEMPTS the ladder parks until a
        # new fingerprint (a real trigger) or a forced build re-arms it.
        # The 0021 stall_kills count still rides in the status file for
        # display; the governor's persisted state is the authority, and
        # every decision lands in logs/build_governor.log.
        prev_status = _read_build_status(fp)
        if prev_status.get("running"):
            # A legacy/unowned status must not allow a same-fingerprint duplicate.
            # Durable startup recovery across different fingerprints is deferred.
            return False
        stall_kills = int(prev_status.get("stall_kills") or 0)
        try:
            gstate = _attempt_state()
        except (ValueError, OSError) as exc:
            log.warning("graph admission parked: unreadable governor state: %s", exc)
            return False
        gchanged = bg.observe_fingerprint(gstate, fp, time.time())
        allowed, greason, attempt = bg.decision(gstate, fp, time.time(), force=force)
        if force:
            stall_kills = 0
            gstate.update(attempts=0, parked=False, next_retry_at=0.0)
            gchanged = True
        if gstate.get("last_decision") != greason:
            gstate["last_decision"] = greason
            gchanged = True
            bg.audit(_governor_log_path(), "decision", fp=fp, reason=greason,
                     attempt=attempt)
        if gchanged:
            _save_attempt_state(gstate)
        if not allowed:
            log.info("graph build deferred by governor (%s): fp=%s", greason, fp)
            return False
        profile = bg.pace_profile(attempt, bg.sample_resources())
        log_path = LOG_DIR / f"graph_build_{time.time_ns()}.log"
        ident = ga.reserve(gstate, fp)
        bg.record_spawn(gstate, fp, time.time())
        _save_attempt_state(gstate)  # durable reservation before Popen
        atomic_json(_build_status_path(fp), {
            "schema_version": ga.SCHEMA, "attempt_id": ident,
            "running": True, "stage": "queued", "progress": 0.0, "fingerprint": fp,
            "started_at": datetime.datetime.now().isoformat(), "error": None,
            "stall_kills": stall_kills,
            "attempt": profile["attempt"], "threads": profile["threads"],
            "nice": profile["nice"],
        })
        build_env = {**os.environ,
                     "BIFROST_BUILD_ATTEMPT_ID": ident,
                     "BIFROST_BUILD_ATTEMPT": str(profile["attempt"]),
                     "BIFROST_BUILD_THREADS": str(profile["threads"]),
                     "BIFROST_BUILD_NICE": str(profile["nice"])}
        try:
            with log_path.open("w") as stream:
                proc = subprocess.Popen([sys.executable, str(PROJECT / "graph_builder.py"), fp],
                                        cwd=PROJECT, stdout=stream, stderr=subprocess.STDOUT,
                                        env=build_env)
        except Exception as exc:
            atomic_json(_build_status_path(fp), {"schema_version": ga.SCHEMA, "attempt_id": ident,
                                                 "fingerprint": fp, "running": False,
                                                 "stage": "failed", "error": str(exc)})
            ga.receipt(gstate, ident, fp, "failed", None, time.time(), bg)
            _save_attempt_state(gstate)
            raise
        _build_proc.update({"proc": proc, "fp": fp, "attempt_id": ident, "started_at": time.time(),
                            "log_path": str(log_path), "retry_after": time.time() + BUILD_RETRY_DELAY})
        log.info("spawned graph_builder pid=%s fp=%s", proc.pid, fp)
        # A spawn followed by a failed birth bind is an ownership fault,
        # not a stall. Keep the durable reservation and the Popen reference.
        try:
            ga.bind(gstate, ident, proc.pid, ga.birth(proc.pid))
            _save_attempt_state(gstate)
        except (RuntimeError, OSError) as exc:
            _build_proc["ownership_fault"] = str(exc)
            log.warning("graph admission parked: spawn birth bind/persist failed: %s", exc)
            return False
        _build_proc.pop("ownership_fault", None)
        bg.audit(_governor_log_path(), "spawn", fp=fp, pid=proc.pid,
                 attempt=profile["attempt"], threads=profile["threads"],
                 nice=profile["nice"], reason=greason)
        return True


def load_cached_graph() -> dict | None:
    """An existing but malformed cache is a cache miss, never a ready graph."""
    try:
        fp = fingerprint()
        payload = orjson.loads(cache_path(fp).read_bytes())
        if valid_graph(payload, fp):
            return payload
        log.warning("graph cache has an invalid shape: %s", fp)
    except FileNotFoundError:
        pass
    except Exception as exc:
        log.warning("graph cache unavailable: %s", exc)
    return None


_cache_check_lock = threading.Lock()
_cache_validity: dict = {}


def _graph_cache_valid(fp: str) -> bool:
    path = cache_path(fp)
    try:
        stat = path.stat()
        signature = (fp, stat.st_mtime_ns, stat.st_size)
        with _cache_check_lock:
            if _cache_validity.get("signature") == signature:
                return _cache_validity["valid"]
            valid = valid_graph(orjson.loads(path.read_bytes()), fp)
            _cache_validity.update(signature=signature, valid=valid)
            return valid
    except (OSError, ValueError):
        return False


def _checked_build_status(fp: str) -> dict:
    with _build_proc_lock:
        status = _read_build_status(fp)
        proc = _build_proc["proc"]
        if proc is None or _build_proc["fp"] != fp:
            return _watchdog_check(status, fp)
        try:
            state = _attempt_state()
        except (ValueError, OSError) as exc:
            log.warning("graph admission parked: unreadable governor state: %s", exc)
            return {**status, "watchdog": "unreadable governor state; parked"}
        active = state.get("active_attempt")
        ident = _build_proc.get("attempt_id")
        if _build_proc.get("ownership_fault"):
            # poll() safely reaps our own child, but no stall/success receipt
            # can be attributed to an identity we failed to bind.
            proc.poll()
            return {**status, "watchdog": "spawn birth bind/persist failed; parked"}
        if ident in state["terminal_receipts"]:
            return status
        if not active or active.get("attempt_id") != ident:
            return {**status, "watchdog": "uncertain ownership; parked"}
        rc = proc.poll()
        if rc is not None:
            # Popen has reaped the child. Unknown schema can never prove success.
            if not ga.matches(status, active):
                _record_graph_terminal(fp, "uncertain", rc)
                return {**status, "watchdog": "uncertain terminal status; parked"}
            import signal
            outcome = ("done" if rc == 0 and status.get("stage") == "done"
                       and not status.get("running") else
                       "stalled" if rc == -signal.SIGKILL and status.get("stage") == "stalled"
                       and not status.get("running") else "failed")
            if outcome == "failed":
                status.update(running=False, stage="failed",
                              error=status.get("error") or "builder stopped before completion")
                atomic_json(_build_status_path(fp), status)
            _record_graph_terminal(fp, outcome, rc)
            return status
        return _watchdog_check(status, fp)


def _maintenance_tick() -> None:
    # Reconcile the process we own before consulting a newer corpus fingerprint.
    with _build_proc_lock:
        proc = _build_proc["proc"]
        running_fp = _build_proc.get("fp")
        if proc is not None and running_fp is not None:
            _checked_build_status(running_fp)
    _check_entity_layout()
    fp = fingerprint()
    if proc is not None and proc.poll() is None and running_fp != fp:
        with _build_proc_lock:
            if _build_proc.get("noted_supersede_fp") != fp:
                _build_proc["noted_supersede_fp"] = fp
                bg.audit(_governor_log_path(), "superseded-noted",
                         running_fp=running_fp, current_fp=fp)
    _checked_build_status(fp)
    if not _graph_cache_valid(fp) and time.time() >= _build_proc.get("retry_after", 0):
        kick_off_build()


async def _maintenance_loop() -> None:
    """Recovery continues even when no browser is polling the viewer."""
    while True:
        try:
            await asyncio.to_thread(_maintenance_tick)
        except Exception as exc:
            log.warning("maintenance deferred; will retry: %s", exc)
        await asyncio.sleep(max(1, RECOVERY_INTERVAL))


# ─── ollama helpers ─────────────────────────────────────────────────────────

_identity_warned = False


def embedding_identity_warning(recorded_model, configured_model):
    """H6 (query time, warning-level only): a query embedded with a
    different model than the recorded corpus identity searches the
    wrong vector space. Returns the warning text or None. Store-time
    enforcement lives in ingest (hard error); search never blocks."""
    if recorded_model is None or recorded_model == configured_model:
        return None
    return (f"embedding identity mismatch: corpus identity is {recorded_model!r} "
            f"but viewer query embed model is {configured_model!r}; "
            f"semantic results are not comparable")


def _warn_embedding_identity_once():
    global _identity_warned
    if _identity_warned:
        return
    _identity_warned = True
    try:
        with psycopg.connect(DB_URL) as conn, conn.cursor() as cur:
            cur.execute("SELECT model FROM embedding_identity ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
        warning = embedding_identity_warning(row[0] if row else None, EMBED_MODEL)
        if warning:
            log.warning("%s", warning)
    except Exception:
        pass  # warning-level only: never break search on an identity probe


def ollama_embed(texts: list[str]) -> list[list[float]]:
    _warn_embedding_identity_once()
    r = httpx.post(f"{OLLAMA_URL}/api/embed",
                   json={"model": EMBED_MODEL, "input": texts}, timeout=300)
    r.raise_for_status()
    vectors = np.asarray(r.json().get("embeddings"), dtype=np.float32)
    if (vectors.ndim != 2 or vectors.shape[0] != len(texts) or not vectors.shape[1]
            or not np.isfinite(vectors).all() or not np.all(np.any(vectors, axis=1))):
        raise ValueError("embedding service returned invalid or incomplete vectors")
    return vectors.tolist()


# ─── H7: query-embedding cache ──────────────────────────────────────────────
# Bounded in-memory LRU for QUERY embeddings only (corpus embeddings are
# never cached here). Key: (embedding model name, exact query text).
# Invalidation is exact by construction: Ollama embeddings are
# deterministic per model, so a cached vector can only be wrong if the
# model changes — and the model name is part of the key, so a model
# change simply misses. Query embeddings do not depend on corpus state,
# so there is no corpus coupling and no TTL.
QUERY_EMBED_CACHE_MAXSIZE = max(1, int(os.environ.get("VIEWER_QUERY_EMBED_CACHE_SIZE", "512")))


class QueryEmbeddingCache:
    """Thread-safe bounded LRU cache for query embedding vectors.

    The embed call itself runs OUTSIDE the lock (it is a network call);
    concurrent misses for the same key may both embed, last store wins —
    harmless because the value is deterministic per (model, text).
    Nothing is stored when the embed call raises."""

    def __init__(self, maxsize: int = 512):
        self.maxsize = max(1, int(maxsize))
        self._store: OrderedDict = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get_or_embed(self, text: str, model: str, embed_fn) -> tuple[list[float], bool]:
        """Return (vector, cache_hit). embed_fn takes [text] -> [vector].
        On a miss the embed error propagates and nothing is cached."""
        key = (model, text)
        with self._lock:
            vec = self._store.get(key)
            if vec is not None:
                self._store.move_to_end(key)
                self.hits += 1
                return list(vec), True
            self.misses += 1
        vec = embed_fn([text])[0]  # outside lock; raises -> nothing cached
        with self._lock:
            self._store[key] = list(vec)
            self._store.move_to_end(key)
            while len(self._store) > self.maxsize:
                self._store.popitem(last=False)
        return list(vec), False

    def stats(self) -> dict:
        with self._lock:
            total = self.hits + self.misses
            return {"hits": self.hits, "misses": self.misses,
                    "hit_rate": (self.hits / total) if total else 0.0,
                    "size": len(self._store), "maxsize": self.maxsize}

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self.hits = 0
            self.misses = 0


_query_embed_cache = QueryEmbeddingCache(QUERY_EMBED_CACHE_MAXSIZE)


def cached_query_embedding(text: str, embed_fn=None, model: str | None = None) -> tuple[list[float], bool]:
    """Query embedding through the H7 cache. embed_fn defaults to the
    module-global ollama_embed resolved at call time (so tests/tools that
    monkeypatch viewer.ollama_embed keep working)."""
    return _query_embed_cache.get_or_embed(text, model or EMBED_MODEL, embed_fn or ollama_embed)


def ollama_chat(prompt: str, *, system: str | None = None, max_tokens: int = 256) -> str:
    """Legacy public name; selected chat provider is independent of embeddings."""
    return get_chat_router().chat(prompt, system=system, max_tokens=max_tokens)


def ollama_alive() -> bool:
    try:
        r = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=3)
        return r.status_code == 200
    except Exception:
        return False


def db_alive() -> bool:
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone()[0] == 1
    except Exception:
        return False


# ─── routes ─────────────────────────────────────────────────────────────────

@app.get("/api/health")
@safely("health")
def health(_=Depends(require_token)):
    db_ok = db_alive()
    ollama_ok = ollama_alive()
    cache_exists = False
    try:
        fp = fingerprint() if db_ok else None
        cache_exists = bool(fp) and _graph_cache_valid(fp)
    except Exception:
        fp = None
    build_st = _read_build_status(fp) if fp else {"stage": "unknown"}
    return orj({
        "ok": db_ok,
        "db": db_ok, "ollama": ollama_ok,
        "inference": chat_health(),
        "chunk_graph_cached": cache_exists,
        "embed_cache": _query_embed_cache.stats(),
        "fingerprint": fp,
        "build_state": build_st,
    })


@app.get("/api/graph")
@safely("graph")
def get_graph(level: str = "chunk", _=Depends(require_token)):
    if level not in ("chunk", "document"):
        raise HTTPException(status_code=400, detail="level must be chunk or document")
    g = load_cached_graph()
    if g is None:
        # Kick off background build if not already running; client should poll
        kick_off_build(force=False)
        return orj({
            "pending": True,
            "build_state": _read_build_status(fingerprint()),
            "message": "graph cache absent or stale; build started in background — poll /api/graph/build-status",
        }, status_code=202)
    return orj(g[level])


def _watchdog_check(st: dict, fp: str) -> dict:
    """docs/bugs/0017 + 0021: two-tier stall detection.

    Tier 1 (0017): the status file's mtime is the builder's heartbeat —
    graph_builder.py rewrites it every ~20 s even mid-stage, so a file
    older than BUILD_STALL_AFTER_SEC means the process is dead or wedged
    whole. Tier 2 (0021): a live builder whose current stage has run
    longer than BUILD_STAGE_CEILING_SEC is a stall candidate. A stall is
    not a recorded kill unless the matching owned child is signalled and
    reaped. Durable attempt identity and restart recovery are separate."""
    if not st.get("running"):
        return st
    status_file = _build_status_path(fp)
    if not status_file.exists():
        return st
    age = time.time() - status_file.stat().st_mtime
    st["status_age_seconds"] = round(age, 1)
    reason = None
    stage_age = None
    if age > BUILD_STALL_AFTER_SEC:
        reason = (f"no heartbeat update for {age:.0f}s "
                  f"(threshold {BUILD_STALL_AFTER_SEC}s)")
    else:
        stage_since = st.get("stage_since")
        if isinstance(stage_since, (int, float)) and stage_since > 0:
            stage_age = time.time() - float(stage_since)
            st["stage_age_seconds"] = round(stage_age, 1)
            if stage_age > BUILD_STAGE_CEILING_SEC:
                reason = (f"stage {st.get('stage')!r} ran {stage_age:.0f}s "
                          f"(ceiling {BUILD_STAGE_CEILING_SEC}s) with a live "
                          "heartbeat — wedged in stage")
    if reason is None and stage_age is not None and not st.get("yielding"):
        # docs/bugs/0023 tier 3 (CPU progress): a live builder in a long
        # stage is healthy while it is actually consuming CPU -- paced
        # builds are slow by design and must not be ceiling-killed for
        # it. A stage that burns (almost) no CPU for a whole window is
        # wedged even though its heartbeat thread lives. A yielding
        # builder is exempt: waiting for a calmer machine is the design,
        # not a wedge.
        cpu_now, cpu_start = st.get("cpu_seconds"), st.get("stage_cpu_start")
        if (isinstance(cpu_now, (int, float)) and isinstance(cpu_start, (int, float))
                and stage_age > bg.CPU_STALL_SEC
                and cpu_now - cpu_start < bg.CPU_MIN_ADVANCE_SEC):
            reason = (f"stage {st.get('stage')!r} consumed only "
                      f"{cpu_now - cpu_start:.0f}s CPU in {stage_age:.0f}s "
                      "— wedged (docs/bugs/0023)")
    if reason is None:
        return st
    # A fresh snapshot must still describe the exact owned attempt.
    with _build_proc_lock:
        p = _build_proc["proc"]
        latest = _read_build_status(fp)
        if _build_proc.get("ownership_fault"):
            return {**st, "watchdog": "spawn birth bind/persist failed; parked"}
        try:
            state = _attempt_state()
        except (ValueError, OSError) as exc:
            log.warning("graph admission parked: unreadable governor state: %s", exc)
            return {**st, "watchdog": "unreadable governor state; parked"}
        active = state.get("active_attempt")
        if (not active or active.get("attempt_id") != _build_proc.get("attempt_id")
                or _build_proc.get("fp") != fp
                or not ga.matches(st, active) or not ga.matches(latest, active)):
            return {**st, "watchdog": "no owned process to kill"}
        fields = ("running", "started_at", "stage", "heartbeat_at", "stage_since",
                  "cpu_seconds", "yielding")
        if not latest.get("running") or any(latest.get(k) != st.get(k) for k in fields):
            return {**latest, "watchdog": "status changed; no kill"}
        result = ga.kill_owned(p, active, latest)
        if result != "reaped":
            return {**latest, "watchdog": result}
        st = {**latest, "running": False, "stage": "stalled",
              "stall_kills": int(latest.get("stall_kills") or 0) + 1,
              "error": reason + "; subprocess killed and reaped"}
        atomic_json(status_file, st)
        _record_graph_terminal(fp, "stalled", p.returncode)
        return st


@app.get("/api/graph/build-status")
@safely("graph_build_status")
def graph_build_status(_=Depends(require_token)):
    try:
        fp = fingerprint()
        state = _checked_build_status(fp)
        state.update(current_fingerprint=fp, cache_exists=_graph_cache_valid(fp))
        return orj(state)
    except Exception as exc:
        return orj({"running": False, "stage": "no-db", "error": str(exc),
                    "cache_exists": False, "current_fingerprint": None})


@app.post("/api/graph/build")
@safely("graph_build")
def graph_build(force: bool = True, _=Depends(require_token)):
    started = kick_off_build(force=force)
    return orj({"ok": True, "started": started,
                "build_state": _read_build_status(fingerprint())})


@app.post("/api/refresh")
@safely("refresh")
def refresh(_=Depends(require_token)):
    started = kick_off_build(force=True)
    # Invalidate cluster names too
    for old in CACHE_DIR.glob("clusternames_*.json"):
        try:
            old.unlink()
        except OSError as e:
            log.warning("could not remove %s: %s", old.name, e)
    return orj({"ok": True, "started": started})


@app.get("/api/chunk/{chunk_id}")
@safely("chunk")
def get_chunk(chunk_id: int, _=Depends(require_token)):
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT c.id, c.text, c.chunk_index, d.id, d.title, d.source, d.content_type "
            "FROM chunks c JOIN documents d ON c.document_id = d.id WHERE c.id = %s",
            (chunk_id,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="chunk not found")
    return orj({"id": row[0], "text": row[1], "chunk_index": row[2],
                "doc_id": row[3], "doc_title": row[4], "source": row[5], "content_type": row[6]})


@app.get("/api/cluster-names")
@safely("cluster_names")
def cluster_names(_=Depends(require_token)):
    g = load_cached_graph()
    if g is None:
        raise HTTPException(status_code=409, detail="chunk graph not cached yet; build it first")
    g = g["chunk"]
    fp = g["fingerprint"]
    names_path = CACHE_DIR / f"clusternames_{fp}.json"
    if names_path.exists():
        try:
            return orj(orjson.loads(names_path.read_bytes()))
        except Exception as e:
            log.warning("cluster-names cache unreadable: %s", e)

    clusters = g.get("clusters", [])
    if not clusters:
        out = {"fingerprint": fp, "names": {}}
        names_path.write_bytes(orjson.dumps(out))
        return orj(out)

    all_ids = [cid for cl in clusters for cid in cl["sample_chunk_ids"]]
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, text FROM chunks WHERE id = ANY(%s)", (all_ids,))
        text_by_id = {r[0]: r[1] for r in cur.fetchall()}

    sys_p = ("You name clusters of related text excerpts. Output ONLY a short label, 2-5 words, "
             "title-case, no quotes, no punctuation, no preamble.")
    names: dict[str, str] = {}
    for cl in clusters:
        samples = [text_by_id.get(cid, "")[:500] for cid in cl["sample_chunk_ids"]]
        prompt = "Excerpts from one cluster:\n\n" + "\n\n---\n\n".join(samples) + "\n\nLabel:"
        try:
            label = ollama_chat(prompt, system=sys_p, max_tokens=24)
        except Exception as e:
            log.warning("cluster name for cluster %s failed: %s", cl["id"], e)
            label = f"Cluster {cl['id']}"
        label = label.split("\n")[0].strip().strip('"').strip(".")[:48] or f"Cluster {cl['id']}"
        names[str(cl["id"])] = label

    out = {"fingerprint": fp, "names": names}
    names_path.write_bytes(orjson.dumps(out))
    return orj(out)


def _keyword_hits(query: str, k: int) -> list[dict]:
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, document_id, ts_rank(tsv, plainto_tsquery('english', %s)) "
                    "FROM chunks WHERE tsv @@ plainto_tsquery('english', %s) "
                    "ORDER BY 3 DESC, id LIMIT %s", (query, query, k))
        return [{"id": cid, "doc_id": did, "sim": 0.0, "score": float(score)} for cid, did, score in cur.fetchall()]


# ─── H1: title path + result dedupe (docs/hardening/PLAN.md H1) ─────────────
#
# The hybrid composition in _hybrid_hits/_fuse_rrf below is the ONE
# composition: scripts/hardening/bench_accuracy.py imports _hybrid_hits
# from here, so harness numbers ARE viewer numbers (no divergent replica).
#
# Title path: chunk text rarely contains the document's title (Phase A:
# 39/40 golden titles appear verbatim nowhere in their own chunks), so
# documents are also matched on title alone. Matching is token
# containment: query and title are tokenised on non-alphanumerics (so
# filename separators split), file-extension and stopword tokens are
# dropped, and a document matches when at least TITLE_MIN_CONTAINMENT of
# the query's distinct tokens appear in its title (and at least two
# tokens match, unless the query has a single token). Matched documents
# rank by containment, then Jaccard similarity, then fewer title tokens
# (closer match), then document id. Each matched document contributes
# its first chunk (lowest chunk_index) with a title rank, fused by the
# same RRF sum as the semantic/keyword ranks, scaled by
# TITLE_RRF_WEIGHT.
#
# Dedupe: the fused candidate list keeps at most one chunk per distinct
# content_hash (the stored H2 column; md5(text) fallback), keeping the
# best-ranked copy. Dedupe runs BEFORE the top-k cut, so slots freed by
# duplicates are filled by distinct content further down the fused list.

TITLE_RRF_WEIGHT = 1.0
# Candidate depth per ranked list (the pre-H1 depth; a 120-deep pool
# was ablated and changed no measured number — see H1_RECORD.md).
_CANDIDATE_LIMIT = 60
TITLE_MATCH_LIMIT = 20
TITLE_MIN_CONTAINMENT = 0.5
_RRF_K = 60

_TITLE_DROP_TOKENS = frozenset({
    "md", "markdown", "json", "jsonl", "txt", "text", "yaml", "yml", "toml",
    "py", "html", "htm", "pdf", "rst", "csv",
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "on", "for",
})


def _title_tokens(text: str) -> list[str]:
    import re as _re
    return [t for t in _re.findall(r"[a-z0-9]+", (text or "").lower())
            if len(t) >= 2 and t not in _TITLE_DROP_TOKENS]


def rank_title_matches(query: str, titles: list, limit: int = TITLE_MATCH_LIMIT) -> list[int]:
    """Pure title ranker: ranked document ids whose title matches `query`.

    `titles` is a list of (document_id, title) pairs. DB-free so the
    matching rule is unit-testable in isolation."""
    q = set(_title_tokens(query))
    if not q:
        return []
    scored = []
    for doc_id, title in titles:
        t = set(_title_tokens(title))
        if not t:
            continue
        matched = len(q & t)
        if not matched:
            continue
        containment = matched / len(q)
        if containment < TITLE_MIN_CONTAINMENT:
            continue
        if len(q) >= 2 and matched < 2:
            continue
        jaccard = matched / len(q | t)
        scored.append((doc_id, containment, jaccard, len(t)))
    scored.sort(key=lambda s: (-s[1], -s[2], s[3], s[0]))
    return [doc_id for doc_id, *_ in scored[:limit]]


def _fuse_rrf(sem: list[dict], kw: list[dict], title: list[dict], k: int) -> list[dict]:
    """RRF fusion of ranked chunk lists + content-hash dedupe before the cut.

    Each list is in rank order (rank = 1-based position). Rows carry
    id / doc_id / sim / content_hash (a row may carry `text` instead of
    a hash, in which case md5(text) is used). A chunk appearing in
    several lists sums its RRF terms; the title list's term is scaled
    by TITLE_RRF_WEIGHT. With no title rows and no duplicate hashes the
    result is exactly the pre-H1 fusion: same scores, same order
    (score desc, chunk id asc)."""
    import hashlib as _hl
    fused: dict[int, dict] = {}
    for rows, weight in ((sem, 1.0), (kw, 1.0), (title, TITLE_RRF_WEIGHT)):
        for rank, row in enumerate(rows, start=1):
            entry = fused.get(row["id"])
            if entry is None:
                chash = row.get("content_hash")
                if not chash and row.get("text"):
                    chash = _hl.md5(row["text"].encode()).hexdigest()
                entry = fused[row["id"]] = {
                    "id": row["id"], "doc_id": row["doc_id"],
                    "sim": float(row.get("sim") or 0.0), "score": 0.0,
                    "_hash": chash}
            entry["score"] += weight / (_RRF_K + rank)
            if row.get("sim"):
                entry["sim"] = float(row["sim"])
    ordered = sorted(fused.values(), key=lambda e: (-e["score"], e["id"]))
    out, seen = [], set()
    for entry in ordered:
        chash = entry.pop("_hash")
        if chash is not None:
            if chash in seen:
                continue
            seen.add(chash)
        out.append(entry)
        if len(out) >= k:
            break
    return out


def _title_hits(query: str, cur) -> list[dict]:
    """Representative (first) chunk of each title-matched document, in
    title-rank order. The documents table is small (thousands of rows),
    so titles are scored in Python by the pure ranker above."""
    cur.execute("SELECT id, title FROM documents")
    doc_ids = rank_title_matches(query, cur.fetchall())
    if not doc_ids:
        return []
    cur.execute(
        "SELECT DISTINCT ON (document_id) id, document_id, "
        "COALESCE(content_hash, md5(text)) FROM chunks "
        "WHERE document_id = ANY(%s) ORDER BY document_id, chunk_index",
        (doc_ids,))
    rep = {did: (cid, chash) for cid, did, chash in cur.fetchall()}
    return [{"id": rep[d][0], "doc_id": d, "sim": 0.0, "content_hash": rep[d][1]}
            for d in doc_ids if d in rep]


def _hybrid_hits(query: str, embedding: list[float], k: int, conn_factory=None) -> list[dict]:
    factory = conn_factory or db_conn
    with factory() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT c.id, c.document_id, 1 - (c.embedding <=> %s::vector), "
            "COALESCE(c.content_hash, md5(c.text)) FROM chunks c "
            "WHERE c.embedding IS NOT NULL "
            "ORDER BY c.embedding <=> %s::vector LIMIT %s",
            (embedding, embedding, _CANDIDATE_LIMIT))
        sem = [{"id": cid, "doc_id": did, "sim": float(sim), "content_hash": chash}
               for cid, did, sim, chash in cur.fetchall()]
        cur.execute(
            "SELECT c.id, c.document_id, COALESCE(c.content_hash, md5(c.text)) "
            "FROM chunks c WHERE c.tsv @@ plainto_tsquery('english', %s) "
            "ORDER BY ts_rank(c.tsv, plainto_tsquery('english', %s)) DESC, c.id LIMIT %s",
            (query, query, _CANDIDATE_LIMIT))
        kw = [{"id": cid, "doc_id": did, "sim": 0.0, "content_hash": chash}
              for cid, did, chash in cur.fetchall()]
        title = _title_hits(query, cur)
    return _fuse_rrf(sem, kw, title, k)


@app.get("/api/search")
@safely("search")
def search(q: str, k: int = 12, hyde: int = 0, _=Depends(require_token)):
    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="empty query")
    if k < 1 or k > 100:
        raise HTTPException(status_code=400, detail="k must be in [1, 100]")
    if len(q) > 10000:
        raise HTTPException(status_code=400, detail="query too long (max 10000 chars)")
    hyde_doc = None
    if hyde:
        try:
            hyde_doc = ollama_chat(
                f"Write a short, factual passage (3-5 sentences) that would answer the question:\n\n{q}",
                system="You are a knowledgeable assistant. Write only the passage, no preamble.", max_tokens=180)
        except Exception as exc:
            log.warning("HyDE unavailable; using raw query: %s", exc)
    try:
        embedding, embed_cache_hit = cached_query_embedding(hyde_doc or q)
    except Exception as exc:
        log.warning("semantic search unavailable; using keyword matches: %s", exc)
        return orj({"query": q, "hyde_used": False, "hyde_doc": None,
                    "hits": _keyword_hits(q, k), "search_mode": "keyword", "degraded": True},
                   headers={"X-Embed-Cache": "miss"})
    return orj({"query": q, "hyde_used": bool(hyde_doc), "hyde_doc": hyde_doc,
                "hits": _hybrid_hits(q, embedding, k), "search_mode": "hybrid", "degraded": False},
               headers={"X-Embed-Cache": "hit" if embed_cache_hit else "miss"})


# ─── Gate evidence connection (yes/no gate consumers) ─────────────────────
#
# GET /api/gate/evidence?q=...&k=... — a compact, read-only evidence feed
# for gate/judge systems (HugrGate and kin) that reach binary verdicts
# and do not need full search payloads. Stage one of a two-stage
# pattern: the gate reads small shaped hits (title + ~600-char snippet)
# and fetches a full chunk via GET /api/chunk/{id} only when a snippet
# is not enough. Retrieval is the SAME hybrid composition as /api/search
# (cached_query_embedding + _hybrid_hits, keyword fallback when the
# embedder is down); this layer adds shaping plus a bounded cache.

_GATE_SNIPPET_CHARS = 600
_GATE_K_DEFAULT = 3
_GATE_K_MAX = 10
_GATE_CACHE_MAX = 128
_GATE_CACHE_TTL_S = 120.0
_gate_cache: OrderedDict = OrderedDict()
_gate_cache_lock = threading.Lock()


def _gate_cache_get(key):
    now = time.monotonic()
    with _gate_cache_lock:
        entry = _gate_cache.get(key)
        if entry is None:
            return None
        stamped, payload = entry
        if now - stamped > _GATE_CACHE_TTL_S:
            del _gate_cache[key]
            return None
        _gate_cache.move_to_end(key)
        return payload


def _gate_cache_put(key, payload) -> None:
    with _gate_cache_lock:
        _gate_cache[key] = (time.monotonic(), payload)
        _gate_cache.move_to_end(key)
        while len(_gate_cache) > _GATE_CACHE_MAX:
            _gate_cache.popitem(last=False)


def _gate_evidence_hits(query: str, k: int):
    """Shared hybrid retrieval, shaped for gate consumers."""
    try:
        embedding, _cache_hit = cached_query_embedding(query)
        raw = _hybrid_hits(query, embedding, k)
        search_mode, degraded = "hybrid", False
    except Exception as exc:
        log.warning("gate evidence: semantic path unavailable; keyword fallback: %s", exc)
        raw = _keyword_hits(query, k)
        search_mode, degraded = "keyword", True
    if not raw:
        return search_mode, degraded, []
    ids = [row["id"] for row in raw]
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT c.id, c.text, d.title FROM chunks c "
            "JOIN documents d ON c.document_id = d.id WHERE c.id = ANY(%s)",
            (ids,))
        enrichment = {cid: (text, title) for cid, text, title in cur.fetchall()}
    hits = []
    for row in raw:
        text, title = enrichment.get(row["id"], ("", ""))
        hits.append({"doc_id": row["doc_id"], "chunk_id": row["id"],
                     "title": title, "score": float(row.get("score") or 0.0),
                     "snippet": (text or "")[:_GATE_SNIPPET_CHARS]})
    return search_mode, degraded, hits


@app.get("/api/gate/evidence")
@safely("gate_evidence")
def gate_evidence(q: str, k: int = _GATE_K_DEFAULT, _=Depends(require_token)):
    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="empty query")
    if len(q) > 10000:
        raise HTTPException(status_code=400, detail="query too long (max 10000 chars)")
    k = max(1, min(int(k), _GATE_K_MAX))
    started = time.perf_counter()
    key = (q, k)
    shaped = _gate_cache_get(key)
    if shaped is None:
        shaped = _gate_evidence_hits(q, k)
        _gate_cache_put(key, shaped)
    search_mode, degraded, hits = shaped
    return orj({"query": q, "search_mode": search_mode, "degraded": degraded,
                "took_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "hits": hits})


@app.get("/api/path")
@safely("path")
def path(a: int, b: int, _=Depends(require_token)):
    import networkx as nx
    g = load_cached_graph()
    if g is None:
        raise HTTPException(status_code=409, detail="chunk graph not cached yet")
    G = nx.Graph()
    for link in g["chunk"]["links"]:
        w = max(1e-3, 1.0 - link["sim"])
        G.add_edge(link["source"], link["target"], weight=w, sim=link["sim"])
    if a not in G or b not in G:
        raise HTTPException(status_code=404, detail="one or both nodes not in similarity graph")
    try:
        nodes = nx.shortest_path(G, a, b, weight="weight")
    except nx.NetworkXNoPath:
        return orj({"a": a, "b": b, "found": False, "nodes": [], "edges": []})
    edges = [{"source": nodes[i], "target": nodes[i + 1],
              "sim": G[nodes[i]][nodes[i + 1]]["sim"]} for i in range(len(nodes) - 1)]
    return orj({"a": a, "b": b, "found": True, "nodes": nodes, "edges": edges})


# ─── Skein + Skry ───────────────────────────────────────────────────────────

SKEIN_DIR = PROJECT.parent / "skein-kg"
_skein_build_proc = {"proc": None, "started_at": None, "log_path": None, "build_id": None}
_skein_build_proc_lock = threading.Lock()   # see docs/bugs/0002-skein-build-race.md
_skein_status_lock = threading.Lock()
_skein_monitor: dict = {"build_id": None, "stop": None, "thread": None}


def _skein_status_path() -> Path:
    return CACHE_DIR / "skein_build_status.json"


def _read_skein_status() -> dict:
    default = {"build_id": None, "pid": None, "stage": "idle", "state": "idle",
               "running": False, "progress": 0.0, "started_at": None,
               "finished_at": None, "stage_since": None, "stage_started_at": None,
               "heartbeat_at": None, "heartbeat_epoch": None, "stall_kills": 0,
               "error": None, "failure_reason": None, "log_path": None}
    try:
        payload = orjson.loads(_skein_status_path().read_bytes())
        if not isinstance(payload, dict):
            raise ValueError("status must be an object")
        return {**default, **payload}
    except FileNotFoundError:
        return default
    except Exception as exc:
        return {**default, "stage": "status-unreadable", "state": "status-unreadable",
                "error": str(exc)}


def _write_skein_status(**fields) -> dict:
    """Merge fields into the persisted skein status file (atomic write)."""
    with _skein_status_lock:
        st = _read_skein_status()
        st.update(fields)
        atomic_json(_skein_status_path(), st)
        return st


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class _ReattachedProc:
    """Popen-shaped handle for a skein build adopted after a viewer
    restart: the original Popen object died with the old viewer, but the
    build subprocess lives on under its recorded pid."""
    def __init__(self, pid: int):
        self.pid = pid
    def poll(self):
        return None if _pid_alive(self.pid) else 1
    def kill(self):
        import signal as _signal
        os.kill(self.pid, _signal.SIGKILL)
    def terminate(self):
        import signal as _signal
        os.kill(self.pid, _signal.SIGTERM)


def _skein_finalize(build_id, returncode) -> None:
    """Record a finished build. A clean failure (non-zero exit) is NOT a
    stall kill — stall_kills is untouched; success resets it to 0,
    mirroring graph_builder.py's completion write."""
    st = _read_skein_status()
    if st.get("build_id") != build_id or not st.get("running"):
        return
    now_iso = datetime.datetime.now().isoformat()
    if returncode == 0:
        _write_skein_status(running=False, state="done", stage="done", progress=1.0,
                            finished_at=now_iso, error=None, failure_reason=None,
                            stall_kills=0)
        log.info("skein build done build_id=%s", build_id)
    else:
        _write_skein_status(running=False, state="failed", stage="failed",
                            finished_at=now_iso,
                            error=f"skein build exited with code {returncode}",
                            failure_reason="exit-code")
        log.warning("skein build failed build_id=%s rc=%s", build_id, returncode)


def _skein_touch_heartbeat(build_id) -> None:
    st = _read_skein_status()
    if st.get("build_id") != build_id or not st.get("running"):
        return
    _write_skein_status(heartbeat_at=datetime.datetime.now().isoformat(),
                        heartbeat_epoch=time.time())


def _skein_supervise_loop(build_id, proc) -> None:
    """Monitor thread: heartbeat the status file (independent of any
    stage progress — the skein CLI is one opaque stage) while the
    subprocess lives, then finalize its terminal state."""
    while True:
        try:
            rc = proc.poll()
        except Exception:
            rc = None
        if rc is not None:
            _skein_finalize(build_id, rc)
            return
        try:
            _skein_touch_heartbeat(build_id)
        except Exception:
            pass
        stop = _skein_monitor.get("stop")
        if stop is not None:
            if stop.wait(SKEIN_HEARTBEAT_SEC):
                return
        else:
            time.sleep(SKEIN_HEARTBEAT_SEC)


def _skein_start_supervision(build_id, proc) -> None:
    old_stop = _skein_monitor.get("stop")
    if old_stop is not None:
        old_stop.set()
    stop = threading.Event()
    thread = threading.Thread(target=_skein_supervise_loop, args=(build_id, proc),
                              daemon=True, name="skein-build-supervisor")
    _skein_monitor.update({"build_id": build_id, "stop": stop, "thread": thread})
    thread.start()


def _skein_watchdog_check(st: dict | None = None) -> dict:
    """H5 two-tier watchdog, mirroring _watchdog_check (docs/bugs/0021)
    with the skein path's one honest difference: the build is a single
    opaque stage inside an external CLI, so there are no stage callbacks
    to distinguish slow from wedged — kill authority rests SOLELY on a
    dead heartbeat. Tier 1: heartbeat stale beyond SKEIN_STALL_AFTER_SEC
    = dead/wedged. Tier 2: the same dead heartbeat with the stage also
    older than SKEIN_STAGE_CEILING_SEC is reported as stuck-in-stage.
    A LIVE heartbeat is never killed, at any stage length (0021: a
    healthy 39m40s build was nearly lost to a false-staleness rule)."""
    st = st if st is not None else _read_skein_status()
    if not st.get("running"):
        return st
    path = _skein_status_path()
    if not path.exists():
        return st
    age = time.time() - path.stat().st_mtime
    st["status_age_seconds"] = round(age, 1)
    stage_since = st.get("stage_since")
    stage_age = None
    if isinstance(stage_since, (int, float)) and stage_since > 0:
        stage_age = time.time() - float(stage_since)
        st["stage_age_seconds"] = round(stage_age, 1)
    if age <= SKEIN_STALL_AFTER_SEC:
        return st
    if stage_age is not None and stage_age > SKEIN_STAGE_CEILING_SEC:
        reason = (f"stage {st.get('stage')!r} ran {stage_age:.0f}s (ceiling "
                  f"{SKEIN_STAGE_CEILING_SEC}s) with no heartbeat for {age:.0f}s "
                  f"(threshold {SKEIN_STALL_AFTER_SEC}s) — stuck")
    else:
        reason = (f"no heartbeat update for {age:.0f}s "
                  f"(threshold {SKEIN_STALL_AFTER_SEC}s) — process dead or wedged")
    with _skein_build_proc_lock:
        p = _skein_build_proc["proc"]
        if p is not None and _skein_build_proc.get("build_id") == st.get("build_id"):
            try:
                if p.poll() is None:
                    p.kill()
                    log.warning("skein build stalled (%s) — killed pid=%s", reason, p.pid)
            except Exception as e:
                log.warning("failed to kill stalled skein build: %s", e)
        _skein_build_proc.update({"proc": None, "build_id": None})
    st["running"] = False
    st["state"] = "killed"
    st["stage"] = "stalled"
    st["stall_kills"] = int(st.get("stall_kills") or 0) + 1
    st["error"] = reason + "; subprocess killed"
    st["failure_reason"] = "stall"
    st["finished_at"] = datetime.datetime.now().isoformat()
    try:
        with _skein_status_lock:
            atomic_json(path, st)
    except Exception:
        pass
    return st


def _skein_recover() -> dict:
    """Restart recovery: if the in-memory handle is absent but the
    status file says a build is running, reattach by pid (the build is
    supervised again instead of orphaned); a dead pid marks the build
    failed with reason process-gone / viewer-restart. A clean failure
    or a restart casualty is NOT a stall kill. An OWNED handle whose
    process has just exited is finalized with its real exit code —
    it is not an orphan (this race otherwise flipped successful
    builds to failed/process-gone when an endpoint poll landed
    between the child's exit and the supervisor's finalize)."""
    st = _read_skein_status()
    if not st.get("running"):
        return st
    with _skein_build_proc_lock:
        p = _skein_build_proc["proc"]
        owned = (p is not None
                 and _skein_build_proc.get("build_id") == st.get("build_id"))
        rc = None
        if owned:
            try:
                rc = p.poll()
            except Exception:
                return st  # cannot tell; the supervisor thread will
    if owned:
        if rc is None:
            return st  # owned and still running
        # Owned build that just exited, not yet finalized by the
        # supervisor thread: record its TRUE terminal state. It is
        # NOT a restart orphan — the orphan path below is only for
        # builds whose handle this process never held (or lost).
        _skein_finalize(st.get("build_id"), rc)
        return _read_skein_status()
    pid = st.get("pid")
    if pid is not None and _pid_alive(pid):
        proc = _ReattachedProc(int(pid))
        with _skein_build_proc_lock:
            _skein_build_proc.update({"proc": proc, "build_id": st.get("build_id"),
                                      "started_at": st.get("started_at"),
                                      "log_path": st.get("log_path")})
        _skein_start_supervision(st.get("build_id"), proc)
        log.info("skein build reattached after viewer restart pid=%s build_id=%s",
                 pid, st.get("build_id"))
        return _read_skein_status()
    st = _write_skein_status(
        running=False, state="failed", stage="failed",
        finished_at=datetime.datetime.now().isoformat(),
        failure_reason="process-gone",
        error=("viewer-restart: skein build process "
               f"{pid} is gone; build marked failed (process-gone)"))
    with _skein_build_proc_lock:
        if _skein_build_proc.get("build_id") == st.get("build_id"):
            _skein_build_proc.update({"proc": None, "build_id": None})
    log.warning("skein build orphan found dead pid=%s — marked failed (viewer-restart)", pid)
    return st


def _skein_sync_and_check() -> dict:
    """Recover (if needed), finalize a just-exited owned build, then run
    the watchdog. Called by the skein endpoints on every poll."""
    st = _skein_recover()
    with _skein_build_proc_lock:
        p = _skein_build_proc["proc"]
        bid = _skein_build_proc.get("build_id")
    if p is not None and bid is not None and st.get("running") and st.get("build_id") == bid:
        try:
            rc = p.poll()
        except Exception:
            rc = None
        if rc is not None:
            _skein_finalize(bid, rc)
            st = _read_skein_status()
    return _skein_watchdog_check(st)


def _skein_tables_exist(cur) -> bool:
    cur.execute(
        "SELECT EXISTS (SELECT FROM information_schema.tables "
        "WHERE table_name = 'skein_entities')"
    )
    return cur.fetchone()[0]


@app.get("/api/skein/status")
@safely("skein_status")
def skein_status(_=Depends(require_token)):
    build_state = _skein_sync_and_check()
    running = bool(build_state.get("running"))
    with db_conn() as conn, conn.cursor() as cur:
        if not _skein_tables_exist(cur):
            return orj({"built": False, "running": running, "n_entities": 0,
                        "n_relations": 0, "build_state": build_state})
        cur.execute("SELECT COUNT(*) FROM skein_entities")
        ne = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM skein_relations")
        nr = cur.fetchone()[0]
        cur.execute("SELECT fingerprint, finished_at, stats FROM skein_build ORDER BY id DESC LIMIT 1")
        last = cur.fetchone()
    return orj({
        "built": ne > 0, "running": running,
        "n_entities": ne, "n_relations": nr,
        "last_build": ({"fingerprint": last[0], "finished_at": last[1].isoformat(),
                        "stats": last[2]} if last else None),
        "build_state": build_state,
    })


@app.post("/api/skein/build")
@safely("skein_build")
def skein_build(force: bool = False, _=Depends(require_token)):
    import subprocess
    _skein_recover()
    with _skein_build_proc_lock:
        p = _skein_build_proc["proc"]
        if p is not None and p.poll() is None:
            return orj({"ok": False, "reason": "already running",
                        "started_at": _skein_build_proc["started_at"],
                        "build_state": _read_skein_status()})
    # H5 loop guard (mirrors kick_off_build / docs/bugs/0021): a build
    # lineage the watchdog has already stall-killed SKEIN_MAX_STALL_KILLS
    # times is not respawned; a forced build (a human hand) resets it.
    prev = _read_skein_status()
    stall_kills = int(prev.get("stall_kills") or 0)
    if force:
        stall_kills = 0
    elif stall_kills >= SKEIN_MAX_STALL_KILLS:
        err = (f"watchdog killed {stall_kills} skein builds; automatic respawn "
               "stopped (loop-guard, H5/docs/bugs/0021) — force a build to retry")
        _write_skein_status(running=False, stage="loop-guard", state="loop-guard",
                            stall_kills=stall_kills, error=err)
        log.warning("skein build loop-guard: stall_kills=%s — not respawning", stall_kills)
        return orj({"ok": False, "reason": "loop-guard", "stall_kills": stall_kills,
                    "error": err, "build_state": _read_skein_status()})
    log_path = LOG_DIR / f"skein_build_{int(time.time())}.log"
    build_id = f"skein-{time.time_ns()}"
    now = time.time()
    with open(log_path, "w") as log_file:
        new = subprocess.Popen(
            _skein_build_argv(),
            cwd=str(SKEIN_DIR),
            stdout=log_file, stderr=subprocess.STDOUT,
        )
    with _skein_build_proc_lock:
        _skein_build_proc.update({
            "proc": new, "started_at": datetime.datetime.now().isoformat(),
            "log_path": str(log_path), "build_id": build_id,
        })
    _write_skein_status(build_id=build_id, pid=new.pid, stage="build",
                        state="running", running=True, progress=0.0,
                        started_at=datetime.datetime.now().isoformat(),
                        finished_at=None, stage_since=now,
                        stage_started_at=datetime.datetime.fromtimestamp(now).isoformat(),
                        heartbeat_at=datetime.datetime.now().isoformat(),
                        heartbeat_epoch=now, stall_kills=stall_kills,
                        error=None, failure_reason=None, log_path=str(log_path))
    _skein_start_supervision(build_id, new)
    log.info("started skein build pid=%s log=%s build_id=%s", new.pid, log_path, build_id)
    return orj({"ok": True, "pid": new.pid, "log": str(log_path),
                "build_id": build_id, "build_state": _read_skein_status()})


def _skein_fingerprint(cur) -> str | None:
    cur.execute("SELECT id,fingerprint FROM skein_build ORDER BY id DESC LIMIT 1")
    r = cur.fetchone()
    return f"v2_build{r[0]}_{r[1]}" if r else None


def _build_skein_graph(fp: str) -> dict:
    import umap
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if (_skein_fingerprint(cur) or "noversion") != fp:
            raise RuntimeError("Entity build generation changed; retry current layout")
        cur.execute("SELECT id, name, kind, mentions, embedding FROM skein_entities ORDER BY id")
        ents = cur.fetchall()
        cur.execute("SELECT subject_id, object_id, predicate, sim, evidence_chunk_ids FROM skein_relations")
        rels = cur.fetchall()
    if not ents:
        return {"fingerprint": fp, "nodes": [], "links": [], "kinds": []}

    embs = np.array([e[4] for e in ents], dtype=np.float32)
    n = len(ents)
    n_neighbors = max(2, min(15, n - 1))
    if n > 4:
        reducer = umap.UMAP(n_components=3, n_neighbors=n_neighbors, metric="cosine",
                           min_dist=0.15, random_state=42)
        coords = reducer.fit_transform(embs)
        coords = coords - coords.mean(axis=0)
        scale = 180.0 / max(1e-6, np.abs(coords).max())
        coords = coords * scale
    else:
        coords = np.zeros((n, 3), dtype=np.float32)

    kinds_sorted = sorted({e[2] or "other" for e in ents})
    kind_color = {k: f"hsl({int(360 * i / max(1, len(kinds_sorted)))}, 75%, 60%)"
                  for i, k in enumerate(kinds_sorted)}

    nodes = [{
        "id": eid, "name": name, "kind": kind or "other", "mentions": int(mentions),
        "color": kind_color.get(kind or "other", "#888"),
        "x": float(coords[i, 0]), "y": float(coords[i, 1]), "z": float(coords[i, 2]),
    } for i, (eid, name, kind, mentions, _emb) in enumerate(ents)]

    links = [{"source": s, "target": o, "predicate": p, "sim": float(sim),
              "evidence": list(ev or [])[:5]} for s, o, p, sim, ev in rels]
    return {
        "fingerprint": fp, "nodes": nodes, "links": links,
        "kinds": [{"kind": k, "color": kind_color[k]} for k in kinds_sorted],
        "stats": {"n_entities": len(nodes), "n_relations": len(links),
                  "n_kinds": len(kinds_sorted)},
    }


_entity_proc: dict = {"proc": None, "fp": None}
_entity_proc_lock = threading.Lock()


def _check_entity_layout() -> None:
    """Supervise entity layout even when no browser is polling it."""
    with _entity_proc_lock:
        proc = _entity_proc["proc"]
        if proc is None or proc.poll() is not None:
            return
        fp = "entity_" + _entity_proc["fp"]
        path = _build_status_path(fp)
        updated = path.stat().st_mtime if path.exists() else _entity_proc["started_at"]
        stale = time.time() - updated > BUILD_STALL_AFTER_SEC
        if not stale and path.exists():
            # docs/bugs/0021: same two-tier rule as the chunk watchdog —
            # a live heartbeat with one stage older than the ceiling is
            # a builder wedged in that stage, not a healthy long stage.
            try:
                _st = orjson.loads(path.read_bytes())
                _since = _st.get("stage_since")
                if isinstance(_since, (int, float)) and _since > 0:
                    stale = time.time() - float(_since) > BUILD_STAGE_CEILING_SEC
            except Exception:
                pass
        if not stale:
            return
        proc.kill()
        proc.wait(timeout=5)
        atomic_json(path, {"running": False, "stage": "stalled", "error": "entity layout stopped after stalled progress"})
        _entity_proc["retry_after"] = time.time() + BUILD_RETRY_DELAY
        log.warning("stalled entity layout killed; retry will follow the cooldown")


def _start_entity_layout(fp: str) -> None:
    import subprocess
    with _entity_proc_lock:
        proc = _entity_proc["proc"]
        if proc is not None and proc.poll() is None:
            return
        atomic_json(_build_status_path("entity_" + fp), {"running": True, "stage": "queued", "progress": 0.0})
        with (LOG_DIR / f"entity_layout_{time.time_ns()}.log").open("w") as stream:
            proc = subprocess.Popen([sys.executable, str(PROJECT / "graph_builder.py"), fp, "entity"],
                                    cwd=PROJECT, stdout=stream, stderr=subprocess.STDOUT)
        _entity_proc.update(proc=proc, fp=fp, started_at=time.time(), retry_after=time.time() + BUILD_RETRY_DELAY)


@app.get("/api/skein/graph")
@safely("skein_graph")
def skein_graph(_=Depends(require_token)):
    with db_conn() as conn, conn.cursor() as cur:
        if not _skein_tables_exist(cur):
            return orj({"fingerprint": None, "nodes": [], "links": [], "kinds": []})
        fp = _skein_fingerprint(cur) or "noversion"
    path = CACHE_DIR / f"skein_graph_{fp}.json"
    try:
        payload = orjson.loads(path.read_bytes())
        if (isinstance(payload, dict) and payload.get("fingerprint") == fp
                and isinstance(payload.get("nodes"), list) and isinstance(payload.get("links"), list)):
            return orj(payload)
    except (OSError, ValueError):
        pass
    status = _read_build_status("entity_" + fp)
    with _entity_proc_lock:
        proc = _entity_proc["proc"]
        failed = proc is not None and proc.poll() is not None and _entity_proc["fp"] == fp
    if failed and status.get("error") and time.time() < _entity_proc.get("retry_after", 0):
        return orj({"error": status["error"], "retryable": True}, status_code=503)
    _start_entity_layout(fp)
    return orj({"pending": True, "build_state": status}, status_code=202)


@app.get("/api/skry")
@safely("skry")
def skry_lookup(q: str, top_chunks: int = 60, top_entities: int = 20,
                _=Depends(require_token)):
    """Live entity-neighborhood projection via the skry-kg library.
    See docs/bugs/0010 for the query-length bound rationale."""
    from skry import skry as _skry
    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="empty query")
    if len(q) > 10000:
        raise HTTPException(status_code=400, detail="query too long (max 10000 chars)")
    if top_chunks < 1 or top_chunks > 500 or top_entities < 1 or top_entities > 200:
        raise HTTPException(status_code=400, detail="top_chunks and top_entities out of bounds")
    result = _skry(DB_URL, ollama_url=OLLAMA_URL, embed_model=EMBED_MODEL,
                   query=q, top_chunks=top_chunks, top_entities=top_entities)
    return orj(result)


# ─── URL ingest ─────────────────────────────────────────────────────────────

INGEST_DIR = Path(os.getenv("VIEWER_INGEST_PROJECT_DIR", str(PROJECT / "ingest"))).expanduser().resolve()
@app.post("/api/ingest/url")
@safely("ingest_url")
def ingest_url(payload: IngestUrlRequest, request: Request, principal=Depends(require_token)):
    from ingest.safe_fetch import destination
    try:
        destination(payload.url.strip())
    except (ValueError, OSError):
        raise AccessError("URL must resolve exclusively to public HTTP(S) web addresses", 400) from None
    return orj(get_ingest_queue().submit(principal, "url", {"url": payload.url.strip()}, request.headers.get("Idempotency-Key")))


@app.post("/api/ingest/text")
@safely("ingest_text")
def ingest_text(payload: IngestTextRequest, request: Request, principal=Depends(require_token)):
    if not payload.text.strip():
        raise AccessError("Document text cannot be empty", 400)
    if "\x00" in payload.text:
        raise AccessError("Document text cannot contain NUL characters", 400)
    return orj(get_ingest_queue().submit(principal, "text", payload.model_dump(), request.headers.get("Idempotency-Key")))


@app.get("/api/ingest/jobs/{job_id}")
@safely("ingest_job_status")
def ingest_job_status(job_id: str, principal=Depends(require_token)):
    states = get_ingest_queue().states(principal, job_id)
    if not states:
        raise HTTPException(status_code=404, detail="no such job")
    return orj(states[0])


@app.get("/api/ingest/jobs")
@safely("ingest_jobs_list")
def ingest_jobs_list(principal=Depends(require_token)):
    return orj(get_ingest_queue().states(principal))


@app.post("/api/admin/ingest/jobs/{job_id}/retry")
@safely("ingest_owner_retry")
def retry_ingest_job(job_id: str, _=Depends(require_token)):
    store = get_security()
    store.spend("owner-ingest-retry", str(int(time.time() // 60)), store.limits["ai_writes_per_minute"])
    return orj(get_ingest_queue().retry(job_id))


@app.get("/api/admin/ingest/status")
@safely("ingest_diagnostics")
def ingest_diagnostics(_=Depends(require_token)):
    configured = os.getenv("INGEST_STATE_DIR")
    default = Path(os.environ["INGEST_ENV_FILE"]).parent if os.getenv("INGEST_ENV_FILE") else INGEST_DIR
    path = Path(configured) if configured else default
    inbox = {"stage": "unavailable"}
    try:
        data = orjson.loads((path / "inbox/.watch-health.json").read_bytes())
        if isinstance(data, dict):
            inbox = {key: data[key] for key in ("stage", "last_scan_at", "dependency_retry_at", "last_error_category", "pending", "failed", "blocked") if key in data}
            if inbox.get("stage") == "running":
                from security.job_state import decoded_progress
                raw = (path / "inbox/.watch-job-progress.json").read_text()
                inbox.update(decoded_progress(raw, inbox.get("last_scan_at", 0)))
    except (OSError, ValueError):
        pass
    return orj({"api_queue": get_ingest_queue().snapshot(), "local_inbox": inbox})


# ─── GPU gauge ──────────────────────────────────────────────────────────────

_gpu_cache: dict = {"at": 0.0, "data": None}
_gpu_cache_lock = threading.Lock()   # see docs/bugs/0001-gpu-cache-race.md


@app.get("/api/gpu")
@safely("gpu")
def gpu(_=Depends(require_token)):
    """nvidia-smi snapshot. Cached for 1.5s to avoid hammering it.

    Lock discipline: the cache read and the cache write are each performed
    inside `_gpu_cache_lock`. The lock is NOT held across the subprocess
    call — we accept that two near-simultaneous misses may both run
    nvidia-smi once, which is far better than holding the lock for 3 s.
    """
    import subprocess
    now = time.time()
    with _gpu_cache_lock:
        if _gpu_cache["data"] is not None and (now - _gpu_cache["at"]) < 1.5:
            return orj(_gpu_cache["data"])
    try:
        r = subprocess.run(
            ["nvidia-smi",
             "--query-gpu=name,utilization.gpu,memory.used,memory.total,"
             "temperature.gpu,power.draw,power.limit",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=3,
        )
        if r.returncode != 0:
            payload = {"available": False, "reason": r.stderr.strip() or "nvidia-smi failed"}
        else:
            gpus = []
            for line in r.stdout.strip().split("\n"):
                parts = [p.strip() for p in line.split(",")]
                if len(parts) < 7:
                    continue
                def _num(s, t=float):
                    try:
                        return t(s)
                    except (ValueError, TypeError):
                        return None
                gpus.append({
                    "name": parts[0],
                    "util_pct": _num(parts[1], int),
                    "mem_used_mb": _num(parts[2], int),
                    "mem_total_mb": _num(parts[3], int),
                    "temp_c": _num(parts[4], int),
                    "power_w": _num(parts[5], float),
                    "power_limit_w": _num(parts[6], float),
                })
            payload = {"available": True, "gpus": gpus}
    except FileNotFoundError:
        payload = {"available": False, "reason": "nvidia-smi not installed"}
    except subprocess.TimeoutExpired:
        payload = {"available": False, "reason": "nvidia-smi timed out"}
    with _gpu_cache_lock:
        _gpu_cache["at"] = now
        _gpu_cache["data"] = payload
    return orj(payload)


# ─── legacy llama-per-chunk KG status (kept for comparison) ─────────────────

@app.get("/api/kg/status")
@safely("kg_status")
def kg_status(_=Depends(require_token)):
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT EXISTS (SELECT FROM information_schema.tables "
            "WHERE table_name = 'kg_extraction_progress')"
        )
        if not cur.fetchone()[0]:
            return orj({"started": False, "total": 0, "done": 0, "entities": 0, "relations": 0})
        cur.execute("SELECT COUNT(*) FROM chunks")
        total = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM kg_extraction_progress WHERE status = 'done'")
        done = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM kg_extraction_progress WHERE status = 'failed'")
        failed = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM kg_entities")
        n_e = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM kg_relations")
        n_r = cur.fetchone()[0]
    return orj({"started": True, "total": total, "done": done, "failed": failed,
                "entities": n_e, "relations": n_r,
                "pct": round(100.0 * done / total, 1) if total else 0.0})



# ─── backup vault (roadmap S-002, Phase 1) ───────────────────────────────
# Manual save / verify / restore-preview surface over scripts/backup_vault.py.
# Restore from this surface is PREVIEW ONLY: the library restores into a new
# scratch database, never over the live corpus, and a live switch needs a
# second explicit owner confirmation (roadmap §7.5).

_backup_job: dict = {"running": False, "stage": "idle"}
_backup_job_lock = threading.Lock()


def _backup_lib():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "backup_vault", PROJECT / "scripts" / "backup_vault.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _vault_dir(name: str) -> Path:
    lib = _backup_lib()
    if "/" in name or "\\" in name or not name.startswith(lib.VAULT_PREFIX):
        raise HTTPException(400, detail="invalid vault name")
    path = lib.default_backup_root() / name
    if not path.is_dir():
        raise HTTPException(404, detail="vault not found")
    return path


@app.get("/api/backups/status")
@safely("backups_status")
def backups_status(_=Depends(require_token)):
    with _backup_job_lock:
        return orj(dict(_backup_job))


@app.get("/api/backups")
@safely("backups_list")
def backups_list(_=Depends(require_token)):
    lib = _backup_lib()
    return orj({"root": str(lib.default_backup_root()),
                "vaults": lib.list_vaults(lib.default_backup_root())})


@app.post("/api/backups")
@safely("backups_create")
def backups_create(_=Depends(require_token)):
    """Manual 'Back Up Now': full vault creation in a background thread."""
    with _backup_job_lock:
        if _backup_job["running"]:
            return orj({"started": False, "reason": "a backup is already running",
                        **_backup_job})
        _backup_job.update({"running": True, "stage": "creating",
                            "error": None, "vault": None})

    def _work():
        try:
            lib = _backup_lib()
            result = lib.create_vault(PROJECT)
            with _backup_job_lock:
                _backup_job.update({"running": False, "stage": "done",
                                    "vault": result["name"]})
        except Exception as exc:  # noqa: BLE001
            log.warning("backup create failed: %s", exc)
            with _backup_job_lock:
                _backup_job.update({"running": False, "stage": "failed",
                                    "error": type(exc).__name__})

    threading.Thread(target=_work, daemon=True, name="bifrost-backup").start()
    return orj({"started": True, "stage": "creating"})


@app.post("/api/backups/{name}/verify")
@safely("backups_verify")
def backups_verify(name: str, _=Depends(require_token)):
    lib = _backup_lib()
    return orj(lib.verify_vault(_vault_dir(name)))


@app.get("/api/backups/{name}/restore-preview")
@safely("backups_restore_preview")
def backups_restore_preview(name: str, _=Depends(require_token)):
    lib = _backup_lib()
    return orj(lib.restore_preview(_vault_dir(name)))


# ─── durable jobs (roadmap S-003, Phase 2) ─────────────────────────────
# Durable job store + status endpoints over scripts/job_store.py (SQLite
# WAL orchestration DB; never the live knowledge Postgres). v1 endpoints
# above are preserved unchanged.

_job_store_cache: dict = {}
_job_store_lock = threading.Lock()


_jobs_lib_cache: dict = {}


def _jobs_lib():
    # Cached: a single module instance, so JobError identity is stable
    # between the store and the endpoint error handlers.
    if "module" not in _jobs_lib_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "job_store", PROJECT / "scripts" / "job_store.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _jobs_lib_cache["module"] = module
    return _jobs_lib_cache["module"]


def _job_store():
    lib = _jobs_lib()
    path = str(lib.resolve_jobs_db_path())
    with _job_store_lock:
        cached = _job_store_cache.get("store")
        if cached is not None and _job_store_cache.get("path") == path:
            return cached
        if cached is not None:
            cached.close()
        store = lib.JobStore(path)
        _job_store_cache.update({"store": store, "path": path})
        return store


def _job_or_404(job_id: str):
    lib = _jobs_lib()
    try:
        return _job_store().get_job(job_id)
    except lib.JobError as exc:
        raise HTTPException(404, detail=f"{exc.code}: {exc.message}") from None


@app.get("/api/jobs")
@safely("jobs_list")
def jobs_list(limit: int = 50, offset: int = 0, _=Depends(require_token)):
    return orj(_job_store().list_jobs(limit=limit, offset=offset))


@app.post("/api/jobs")
@safely("jobs_create")
def jobs_create(payload: dict = Body(...), _=Depends(require_token)):
    lib = _jobs_lib()
    try:
        job = _job_store().create_job(payload)
    except lib.JobError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None
    return orj(job)


@app.get("/api/jobs/{job_id}")
@safely("jobs_get")
def jobs_get(job_id: str, _=Depends(require_token)):
    return orj(_job_or_404(job_id))


@app.get("/api/jobs/{job_id}/stages")
@safely("jobs_stages")
def jobs_stages(job_id: str, _=Depends(require_token)):
    _job_or_404(job_id)
    return orj({"job_id": job_id, "stages": _job_store().list_stages(job_id)})


@app.get("/api/jobs/{job_id}/events")
@safely("jobs_events")
def jobs_events(job_id: str, _=Depends(require_token)):
    _job_or_404(job_id)
    return orj({"job_id": job_id, "events": _job_store().list_events(job_id)})


@app.post("/api/jobs/{job_id}/run")
@safely("jobs_run")
def jobs_run(job_id: str, _=Depends(require_token)):
    _job_or_404(job_id)
    lib = _jobs_lib()
    store = _job_store()
    store.recover_expired_leases()
    def _work():
        try:
            lib.JobExecutor(store).run_job(job_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("job run failed: %s", exc)
    threading.Thread(target=_work, daemon=True, name="bifrost-job").start()
    return orj({"started": True, "job_id": job_id})


@app.post("/api/jobs/{job_id}/publish")
@safely("jobs_publish")
def jobs_publish(job_id: str, _=Depends(require_token)):
    _job_or_404(job_id)
    lib = _jobs_lib()
    try:
        return orj(lib.JobExecutor(_job_store()).publish(job_id))
    except lib.JobError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None


@app.post("/api/jobs/{job_id}/pause")
@safely("jobs_pause")
def jobs_pause(job_id: str, payload: dict = Body(default={}),
               _=Depends(require_token)):
    _job_or_404(job_id)
    lib = _jobs_lib()
    store = _job_store()
    mode = (payload or {}).get("mode", "now")
    timeout_s = min(float((payload or {}).get("timeout_s", 5)), 30.0)
    try:
        if mode == "emergency":
            lib.JobExecutor(store).emergency_stop(job_id)
        else:
            store.request_pause(job_id, mode)
    except lib.JobError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None
    deadline = time.time() + timeout_s
    job = store.get_job(job_id)
    while job["state"] == "pausing" and time.time() < deadline:
        time.sleep(0.05)
        job = store.get_job(job_id)
    return orj({**job, "pause_timed_out": job["state"] == "pausing"})


@app.post("/api/jobs/{job_id}/resume")
@safely("jobs_resume")
def jobs_resume(job_id: str, payload: dict = Body(default={}),
                _=Depends(require_token)):
    _job_or_404(job_id)
    lib = _jobs_lib()
    store = _job_store()
    expected = (payload or {}).get("expected_fingerprint")
    try:
        store.verify_resume(job_id, expected)  # stale plans refused synchronously
    except lib.JobError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None
    def _work():
        try:
            lib.JobExecutor(store).resume_job(job_id, expected)
        except Exception as exc:  # noqa: BLE001
            log.warning("job resume failed: %s", exc)
    threading.Thread(target=_work, daemon=True, name="bifrost-job-resume").start()
    return orj({"started": True, "job_id": job_id})


@app.get("/api/quiet")
@safely("quiet_get")
def quiet_get(_=Depends(require_token)):
    return orj(_job_store().get_quiet())


@app.post("/api/quiet")
@safely("quiet_set")
def quiet_set(payload: dict = Body(...), _=Depends(require_token)):
    lib = _jobs_lib()
    store = _job_store()
    enabled = bool(payload.get("enabled", False))
    validation = None
    if enabled:
        # Real VRAM validation on engage, measured on this machine.
        validation = lib.validate_vram_release(
            lib.RealVramProbe(ollama_url=OLLAMA_URL))
    try:
        state = store.set_quiet(
            enabled=enabled,
            resume_mode=payload.get("resume_mode", "manual"),
            window_start=payload.get("window_start"),
            window_end=payload.get("window_end"),
            validation=validation)
    except lib.JobError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None
    return orj(state)


# --- Source Watchtower UI (roadmap S-011, Phase 5; sections 8.5 + 19 S-011) ---
# Surface over scripts/watchtower.py (S-010): current/last/next scan truthfully
# from scan_runs + stored next_scan_at (never fabricated), retry causes from
# the latest failed scans, pending graph stages from pending_processing(),
# and live per-source logs with credential-looking values redacted.

_watchtower_store_cache: dict = {}
_watchtower_store_lock = threading.Lock()
_watchtower_lib_cache: dict = {}
_watchtower_running: set = set()
_watchtower_running_lock = threading.Lock()

_WATCHTOWER_KINDS = ("local_folder", "url_list", "blog_collector",
                     "github_collector")
_WT_SECRET_PARTS = ("secret", "password", "passwd", "token", "api_key",
                    "apikey", "api-key", "credential")


def _watchtower_lib():
    # Cached: a single module instance, so WatchtowerError identity is
    # stable between the store and the endpoint error handlers.
    if "module" not in _watchtower_lib_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "watchtower", PROJECT / "scripts" / "watchtower.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _watchtower_lib_cache["module"] = module
    return _watchtower_lib_cache["module"]


def _watchtower_store():
    lib = _watchtower_lib()
    path = str(lib.resolve_watchtower_db_path())
    with _watchtower_store_lock:
        cached = _watchtower_store_cache.get("store")
        if cached is not None and _watchtower_store_cache.get("path") == path:
            return cached
        if cached is not None:
            cached.close()
        store = lib.WatchtowerStore(path)
        _watchtower_store_cache.update({"store": store, "path": path})
        return store


def _watchtower_adapter(source: dict):
    """Adapter factory: build a ScanEngine adapter from kind+config.

    Delegates to the S-010 module's own build_adapter (local_folder:
    root/recursive/excludes; url_list: real urllib fetcher with the
    adapter's conditional-header contract; blog/github collectors:
    state_path/report_path). Unknown kind -> truthful 400.
    """
    lib = _watchtower_lib()
    try:
        return lib.build_adapter(source)
    except lib.WatchtowerError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None


def _watchtower_or_404(source_id: str):
    lib = _watchtower_lib()
    try:
        return _watchtower_store().get_source(source_id)
    except lib.WatchtowerError as exc:
        raise HTTPException(404, detail=f"{exc.code}: {exc.message}") from None


def _watchtower_http(exc) -> HTTPException:
    status = 404 if exc.code in ("source_not_found", "item_not_found") else 400
    return HTTPException(status, detail=f"{exc.code}: {exc.message}")


def _wt_redact_config(node):
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            lowered = str(key).lower()
            if any(part in lowered for part in _WT_SECRET_PARTS):
                out[key] = "[redacted]"
            else:
                out[key] = _wt_redact_config(value)
        return out
    if isinstance(node, list):
        return [_wt_redact_config(v) for v in node]
    return node


def _wt_redact_text(text, source=None):
    if text is None:
        return None
    out = str(text)
    config = (source or {}).get("config") or {}
    stack = [config]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                lowered = str(key).lower()
                if (any(p in lowered for p in _WT_SECRET_PARTS)
                        and isinstance(value, str) and len(value) >= 4):
                    out = out.replace(value, "[redacted]")
                stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    import re as _re
    out = _re.sub(r"(?i)(secret|password|passwd|token|api[_-]?key)\s*[:=]\s*\S+",
                  r"\1=[redacted]", out)
    return out


def _wt_scan_view(scan):
    if scan is None:
        return None
    counts = {k: int((scan.get("counts") or {}).get(k, 0))
              for k in ("new", "updated", "unchanged", "duplicate", "failed")}
    failed = counts["failed"]
    succeeded = sum(v for k, v in counts.items() if k != "failed")
    return {"scan_id": scan["id"], "source_id": scan["source_id"],
            "trigger": scan["trigger"], "started_at": scan["started_at"],
            "finished_at": scan["finished_at"], "status": scan["status"],
            "error": scan.get("error"), "counts": counts,
            "attempted": succeeded + failed, "succeeded": succeeded,
            "failed": failed}


def _wt_last_scan(store, source_id: str):
    scans = store.list_scans(source_id)
    return _wt_scan_view(scans[-1]) if scans else None


def _wt_source_view(store, source: dict):
    with _watchtower_running_lock:
        running = source["id"] in _watchtower_running
    return {"id": source["id"], "kind": source["kind"],
            "label": source.get("label", ""),
            "canonical_url": source.get("canonical_url"),
            "credentials_ref": source.get("credentials_ref"),
            "config": _wt_redact_config(source.get("config") or {}),
            "enabled": bool(source["enabled"]), "paused": bool(source["paused"]),
            "schedule_interval_s": source.get("schedule_interval_s"),
            "last_checked_at": source.get("last_checked_at"),
            "last_succeeded_at": source.get("last_succeeded_at"),
            "last_error": _wt_redact_text(source.get("last_error"), source),
            "next_scan_at": (None if source["paused"]
                             else source.get("next_scan_at")),
            "running": running, "scanning": running,
            "last_scan": _wt_last_scan(store, source["id"]),
            "pending_processing": store.pending_processing(source["id"])}


def _wt_retry_list(store):
    retry = []
    for source in store.list_sources():
        scans = store.list_scans(source["id"])
        if not scans:
            continue
        latest = scans[-1]
        view = _wt_scan_view(latest)
        if view["failed"] > 0 or latest["status"] in ("failed", "partial"):
            cause = (latest.get("error")
                     or _wt_redact_text(source.get("last_error"), source)
                     or f"scan {latest['status']}: {view['failed']} item(s) failed")
            retry.append({"source_id": source["id"], "scan_id": latest["id"],
                          "status": latest["status"],
                          "error": _wt_redact_text(cause, source),
                          "cause": _wt_redact_text(cause, source),
                          "counts": view["counts"],
                          "failed": view["failed"]})
    return retry


def _wt_quiet_state():
    try:
        return _job_store().get_quiet()
    except Exception:  # noqa: BLE001 - quiet read must not break the overview
        return {"enabled": False, "active": False}


def _wt_require_not_quiet():
    quiet = _wt_quiet_state()
    if quiet.get("active", quiet.get("enabled")):
        raise HTTPException(400, detail="quiet_mode: quiet mode is active; "
                                        "scans are ingest work and are refused")


def _wt_start_scan(source_id: str, trigger: str = "manual"):
    """Start a background scan; False when one is already running."""
    with _watchtower_running_lock:
        if source_id in _watchtower_running:
            return False
        _watchtower_running.add(source_id)

    def _work():
        try:
            lib = _watchtower_lib()
            # Fresh store on the same DB: the cached store's sqlite
            # connection belongs to the request thread.
            store = lib.WatchtowerStore(_watchtower_store().db_path)
            try:
                source = store.get_source(source_id)
                _watchtower_adapter(source)  # validate kind truthfully
                lib.ScanEngine(store).scan(source_id, trigger=trigger)
            finally:
                store.close()
        except Exception as exc:  # noqa: BLE001
            log.warning("watchtower scan %s failed: %s", source_id, exc)
        finally:
            with _watchtower_running_lock:
                _watchtower_running.discard(source_id)

    threading.Thread(target=_work, daemon=True,
                     name=f"bifrost-watchtower-{source_id}").start()
    return True


def _wt_scan_precheck(source_id: str):
    lib = _watchtower_lib()
    source = _watchtower_or_404(source_id)
    if not source["enabled"]:
        raise HTTPException(400, detail=f"source_disabled: source {source_id!r} is disabled")
    if source["paused"]:
        raise HTTPException(400, detail=f"source_paused: source {source_id!r} is paused")
    _watchtower_adapter(source)
    return source


@app.get("/api/watchtower")
@safely("watchtower_overview")
def watchtower_overview(_=Depends(require_token)):
    store = _watchtower_store()
    sources = [_wt_source_view(store, s) for s in store.list_sources()]
    pending = store.pending_processing()
    quiet = _wt_quiet_state()
    totals = {"source_count": len(sources), "sources": len(sources),
              "pending_processing": pending, "pending": pending,
              "checked_only": pending["checked_only"],
              "imported_pending_graph": pending["imported_pending_graph"],
              "graph_complete": pending["graph_complete"],
              "items": pending["total"]}
    return orj({"sources": sources, "totals": totals,
                "pending_processing": pending, "pending": pending,
                "retry": _wt_retry_list(store), "quiet": quiet})


@app.get("/api/watchtower/sources/{source_id}")
@safely("watchtower_source_detail")
def watchtower_source_detail(source_id: str, _=Depends(require_token)):
    store = _watchtower_store()
    source = _watchtower_or_404(source_id)
    view = _wt_source_view(store, source)
    scans = [_wt_scan_view(s) for s in store.list_scans(source_id)]
    return orj({"source": view, **view, "scans": scans,
                "scan_history": scans,
                "pending_processing": view["pending_processing"],
                "pending": view["pending_processing"]})


@app.get("/api/watchtower/sources/{source_id}/changes")
@safely("watchtower_changes")
def watchtower_changes(source_id: str, scan_id: int = None,
                       _=Depends(require_token)):
    store = _watchtower_store()
    _watchtower_or_404(source_id)
    scans = store.list_scans(source_id)
    if scan_id is None:
        if not scans:
            return orj({"source_id": source_id, "scan_id": None, "changes": []})
        scan_id = scans[-1]["id"]
    changes = []
    for item in store.list_items(source_id):
        versions = store.list_versions(item["id"])
        for idx, ver in enumerate(versions):
            if ver.get("scan_id") != scan_id:
                continue
            old_hash = versions[idx - 1]["content_hash"] if idx > 0 else None
            new_hash = ver.get("content_hash")
            changes.append({
                "external_id": item["external_id"], "item_id": item["id"],
                "version": ver["version"], "scan_id": scan_id,
                "old_hash": old_hash, "new_hash": new_hash,
                "old_hash_prefix": (old_hash or "")[:12] or None,
                "new_hash_prefix": (new_hash or "")[:12] or None,
                "diff_summary": ver.get("diff_summary")})
    return orj({"source_id": source_id, "scan_id": scan_id, "changes": changes})


@app.get("/api/watchtower/sources/{source_id}/log")
@safely("watchtower_source_log")
def watchtower_source_log(source_id: str, limit: int = 20,
                          _=Depends(require_token)):
    store = _watchtower_store()
    source = _watchtower_or_404(source_id)
    scans = [_wt_scan_view(s) for s in store.list_scans(source_id)][-limit:]
    for view in scans:
        view["error"] = _wt_redact_text(view.get("error"), source)
    return orj({"source_id": source_id,
                "last_error": _wt_redact_text(source.get("last_error"), source),
                "credentials_ref": source.get("credentials_ref"),
                "config": _wt_redact_config(source.get("config") or {}),
                "scans": scans, "scan_runs": scans})


@app.post("/api/watchtower/sources")
@safely("watchtower_register")
def watchtower_register(payload: dict = Body(...), _=Depends(require_token)):
    lib = _watchtower_lib()
    source_id = (payload or {}).get("id") or (payload or {}).get("source_id")
    kind = (payload or {}).get("kind")
    if not source_id or not kind:
        raise HTTPException(400, detail="missing_source: register needs id and kind")
    if kind not in _WATCHTOWER_KINDS:
        raise HTTPException(400, detail=f"unknown_source_kind: no adapter factory for kind {kind!r}")
    interval = (payload.get("schedule_interval_s")
                if payload.get("schedule_interval_s") is not None
                else payload.get("interval_s"))
    try:
        source = _watchtower_store().register_source(
            source_id, kind, label=payload.get("label", ""),
            canonical_url=payload.get("canonical_url"),
            config=payload.get("config") or {},
            credentials_ref=payload.get("credentials_ref"),
            enabled=bool(payload.get("enabled", True)),
            schedule_interval_s=interval)
    except lib.WatchtowerError as exc:
        raise _watchtower_http(exc) from None
    store = _watchtower_store()
    return orj({"source": _wt_source_view(store, source),
                **_wt_source_view(store, source)})


@app.post("/api/watchtower/sources/{source_id}/scan")
@safely("watchtower_scan_one")
def watchtower_scan_one(source_id: str, _=Depends(require_token)):
    _wt_require_not_quiet()
    _wt_scan_precheck(source_id)
    if not _wt_start_scan(source_id):
        return orj({"started": False, "source_id": source_id,
                    "reason": "a scan of this source is already running"})
    return orj({"started": True, "source_id": source_id})


@app.post("/api/watchtower/scan-all")
@safely("watchtower_scan_all")
def watchtower_scan_all(_=Depends(require_token)):
    _wt_require_not_quiet()
    store = _watchtower_store()
    started, skipped = [], []
    for source in store.list_sources():
        if not source["enabled"] or source["paused"]:
            skipped.append(source["id"])
            continue
        try:
            _watchtower_adapter(source)
        except HTTPException:
            skipped.append(source["id"])
            continue
        if _wt_start_scan(source["id"], trigger="scan_all"):
            started.append(source["id"])
        else:
            skipped.append(source["id"])
    return orj({"started": started, "skipped": skipped})


@app.post("/api/watchtower/retry")
@safely("watchtower_retry")
def watchtower_retry(payload: dict = Body(default={}), _=Depends(require_token)):
    _wt_require_not_quiet()
    store = _watchtower_store()
    started = []
    for entry in _wt_retry_list(store):
        source_id = entry["source_id"]
        source = store.find_source(source_id)
        if source is None or not source["enabled"] or source["paused"]:
            continue
        if _wt_start_scan(source_id, trigger="retry"):
            started.append(source_id)
    return orj({"started": started, "source_ids": started})


@app.post("/api/watchtower/sources/{source_id}/pause")
@safely("watchtower_pause")
def watchtower_pause(source_id: str, _=Depends(require_token)):
    lib = _watchtower_lib()
    store = _watchtower_store()
    try:
        source = store.pause_source(source_id)
    except lib.WatchtowerError as exc:
        raise _watchtower_http(exc) from None
    return orj({"source": _wt_source_view(store, source),
                **_wt_source_view(store, source)})


@app.post("/api/watchtower/sources/{source_id}/resume")
@safely("watchtower_resume")
def watchtower_resume(source_id: str, _=Depends(require_token)):
    lib = _watchtower_lib()
    store = _watchtower_store()
    try:
        source = store.resume_source(source_id)
    except lib.WatchtowerError as exc:
        raise _watchtower_http(exc) from None
    return orj({"source": _wt_source_view(store, source),
                **_wt_source_view(store, source)})


def _wt_set_enabled(source_id: str, enabled: bool):
    store = _watchtower_store()
    source = _watchtower_or_404(source_id)
    updated = store.register_source(
        source_id, source["kind"], label=source.get("label", ""),
        canonical_url=source.get("canonical_url"),
        config=source.get("config") or {},
        credentials_ref=source.get("credentials_ref"), enabled=enabled,
        schedule_interval_s=source.get("schedule_interval_s"))
    return orj({"source": _wt_source_view(store, updated),
                **_wt_source_view(store, updated)})


@app.post("/api/watchtower/sources/{source_id}/disable")
@safely("watchtower_disable")
def watchtower_disable(source_id: str, _=Depends(require_token)):
    return _wt_set_enabled(source_id, False)


@app.post("/api/watchtower/sources/{source_id}/enable")
@safely("watchtower_enable")
def watchtower_enable(source_id: str, _=Depends(require_token)):
    return _wt_set_enabled(source_id, True)


@app.post("/api/watchtower/sources/{source_id}/schedule")
@safely("watchtower_schedule")
def watchtower_schedule(source_id: str, payload: dict = Body(default={}),
                        _=Depends(require_token)):
    lib = _watchtower_lib()
    store = _watchtower_store()
    interval = (payload or {}).get("interval_s")
    if interval is None:
        interval = (payload or {}).get("schedule_interval_s")
    try:
        source = store.set_schedule(source_id,
                                    float(interval) if interval is not None else None)
    except lib.WatchtowerError as exc:
        raise _watchtower_http(exc) from None
    return orj({"source": _wt_source_view(store, source),
                **_wt_source_view(store, source)})


# --- Bifrost Workspace (roadmap S-012, Phase 6; sections 9.1/9.2 + 19 S-012) ---
# Draft/version editing over scripts/workspace.py: drafts live ONLY in the
# workspace SQLite DB; corpus and source files are read-only. Publishing
# produces a versioned payload and queues it through the existing Ingest
# text machinery -- it never writes the corpus itself.

_workspace_store_cache: dict = {}
_workspace_store_lock = threading.Lock()
_workspace_lib_cache: dict = {}


def _workspace_lib():
    if "module" not in _workspace_lib_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "workspace", PROJECT / "scripts" / "workspace.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _workspace_lib_cache["module"] = module
    return _workspace_lib_cache["module"]


def _workspace_store():
    lib = _workspace_lib()
    path = str(lib.resolve_workspace_db_path())
    with _workspace_store_lock:
        cached = _workspace_store_cache.get("store")
        if cached is not None and _workspace_store_cache.get("path") == path:
            return cached
        if cached is not None:
            cached.close()
        store = lib.WorkspaceStore(path)
        _workspace_store_cache.update({"store": store, "path": path})
        return store


def _workspace_http(exc) -> HTTPException:
    status = 404 if exc.code in ("draft_not_found", "revision_not_found", "source_file_not_found") else 409 if exc.code == "revision_conflict" else 403 if exc.code == "publish_not_authorized" else 400
    return HTTPException(status, detail=f"{exc.code}: {exc.message}")


def _workspace_or_404(draft_id: str):
    lib = _workspace_lib()
    try:
        return _workspace_store().get_draft(draft_id)
    except lib.WorkspaceError as exc:
        raise _workspace_http(exc) from None


def _ws_draft_view(store, draft):
    revisions = store.list_revisions(draft["id"])
    return {**draft, "revisions": revisions, "revision_count": len(revisions)}


@app.get("/api/workspace/drafts")
@safely("workspace_drafts_list")
def workspace_drafts_list(_=Depends(require_token)):
    store = _workspace_store()
    drafts = [_ws_draft_view(store, d) for d in store.list_drafts()]
    return orj({"drafts": drafts, "count": len(drafts)})


@app.post("/api/workspace/drafts")
@safely("workspace_draft_create")
def workspace_draft_create(payload: dict = Body(...), _=Depends(require_token)):
    lib = _workspace_lib()
    store = _workspace_store()
    payload = payload or {}
    try:
        if payload.get("source_file"):
            draft = store.create_draft_from_file(payload["source_file"], title=payload.get("title"))
            if payload.get("content") is not None:
                draft = store.get_draft(draft["id"])
        elif payload.get("source_document_id") is not None:
            doc_id = payload["source_document_id"]
            with db_conn() as conn, conn.cursor() as cur:
                cur.execute("SELECT title FROM documents WHERE id = %s", (doc_id,))
                doc_row = cur.fetchone()
                if not doc_row:
                    raise HTTPException(404, detail="document_not_found: no such corpus document")
                cur.execute("SELECT text FROM chunks WHERE document_id = %s ORDER BY chunk_index", (doc_id,))
                chunk_rows = cur.fetchall()
            text = "".join((r[0] or "") for r in chunk_rows)
            import hashlib as _hl
            draft = store.create_draft(payload.get("title") or doc_row[0] or "Untitled", text, source_kind="corpus", source_ref=str(doc_id), source_hash=_hl.sha256(text.encode("utf-8")).hexdigest())
        else:
            draft = store.create_draft(payload.get("title") or "Untitled", payload.get("content") or "", source_kind=payload.get("source_kind") or "blank", source_ref=payload.get("source_ref"), source_hash=payload.get("source_hash"))
    except lib.WorkspaceError as exc:
        raise _workspace_http(exc) from None
    return orj({"draft": _ws_draft_view(store, draft), **_ws_draft_view(store, draft)})


@app.get("/api/workspace/drafts/{draft_id}")
@safely("workspace_draft_detail")
def workspace_draft_detail(draft_id: str, _=Depends(require_token)):
    store = _workspace_store()
    draft = _workspace_or_404(draft_id)
    return orj({"draft": _ws_draft_view(store, draft), **_ws_draft_view(store, draft)})


@app.post("/api/workspace/drafts/{draft_id}/revisions")
@safely("workspace_revision_create")
def workspace_revision_create(draft_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _workspace_lib()
    store = _workspace_store()
    payload = payload or {}
    if payload.get("base_rev") is None:
        raise HTTPException(400, detail="missing_base_rev: revisions need base_rev")
    try:
        revision = store.add_revision(draft_id, payload.get("content") or "", int(payload["base_rev"]), note=payload.get("note"))
    except lib.WorkspaceError as exc:
        raise _workspace_http(exc) from None
    return orj({"revision": revision, **revision})


@app.get("/api/workspace/drafts/{draft_id}/diff")
@safely("workspace_diff")
def workspace_diff(draft_id: str, from_rev: int = 1, to_rev: int = None, _=Depends(require_token)):
    lib = _workspace_lib()
    store = _workspace_store()
    draft = _workspace_or_404(draft_id)
    try:
        result = store.diff(draft_id, int(from_rev), int(to_rev) if to_rev is not None else draft["current_rev"])
    except lib.WorkspaceError as exc:
        raise _workspace_http(exc) from None
    return orj(result)


@app.get("/api/workspace/drafts/{draft_id}/source-check")
@safely("workspace_source_check")
def workspace_source_check(draft_id: str, _=Depends(require_token)):
    store = _workspace_store()
    draft = _workspace_or_404(draft_id)
    if draft["source_kind"] == "file":
        unchanged = store.verify_source_unchanged(draft_id)
        return orj({"draft_id": draft_id, "source_kind": "file", "source_ref": draft.get("source_ref"), "source_hash": draft.get("source_hash"), "recorded_hash": draft.get("source_hash"), "unchanged": unchanged, "verified": unchanged})
    return orj({"draft_id": draft_id, "source_kind": draft["source_kind"], "source_ref": draft.get("source_ref"), "source_hash": draft.get("source_hash"), "recorded_hash": draft.get("source_hash"), "unchanged": None, "verified": None})


@app.post("/api/workspace/drafts/{draft_id}/publish")
@safely("workspace_publish")
def workspace_publish(draft_id: str, payload: dict = Body(default={}), request: Request = None, principal=Depends(require_token)):
    lib = _workspace_lib()
    store = _workspace_store()
    payload = payload or {}
    authorized = payload.get("authorized") is True
    try:
        pub = store.publish_payload(draft_id, payload.get("rev"), authorized=authorized)
    except lib.WorkspaceError as exc:
        raise _workspace_http(exc) from None
    result = {"status": "publish_payload_ready", "payload": pub, **pub}
    # Queue through the existing ingest_text machinery when feasible.
    try:
        title = (pub["title"] or "Untitled")[:200]
        text = pub["text"]
        if text.strip() and "\x00" not in text and len(text) <= 200000:
            idem = request.headers.get("Idempotency-Key") if request is not None else None
            queued = get_ingest_queue().submit(principal, "text", {"title": title, "text": text}, idem)
            result["status"] = "queued"
            result["ingest"] = queued
            result["ingest_job_id"] = queued.get("job_id")
            result["job_id"] = queued.get("job_id")
    except Exception as exc:  # noqa: BLE001 - payload stays ready if queue unavailable
        log.warning("workspace publish queue failed for %s: %s", draft_id, exc)
        result["ingest_error"] = str(exc)
    return orj(result)


# --- LibreOffice conversion (roadmap S-013, Phase 6; sections 9.3 B+C + 19 S-013) ---
# Surface over scripts/libreoffice.py: sandboxed headless conversions of
# workspace draft revisions (dedicated macro-disabled profile, per-job
# sandbox, timeout enforced). Binary artifacts are reported by hash +
# size only -- never stored in SQLite. A converted text artifact becomes
# a new draft revision ONLY when the caller passes save_as_revision.

_libreoffice_lib_cache: dict = {}


def _libreoffice_lib():
    if "module" not in _libreoffice_lib_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "libreoffice", PROJECT / "scripts" / "libreoffice.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _libreoffice_lib_cache["module"] = module
    return _libreoffice_lib_cache["module"]


@app.get("/api/libreoffice/status")
@safely("libreoffice_status")
def libreoffice_status(_=Depends(require_token)):
    lib = _libreoffice_lib()
    return orj(lib.probe())


@app.post("/api/libreoffice/convert")
@safely("libreoffice_convert")
def libreoffice_convert(payload: dict = Body(...), _=Depends(require_token)):
    lib = _libreoffice_lib()
    ws_lib = _workspace_lib()
    store = _workspace_store()
    payload = payload or {}
    draft_id = payload.get("draft_id")
    target = str(payload.get("target_format") or "").lower()
    if not draft_id:
        raise HTTPException(400, detail="missing_draft_id: convert needs draft_id")
    if not target:
        raise HTTPException(400, detail="missing_target_format: convert needs target_format")
    draft = _workspace_or_404(draft_id)
    rev_no = int(payload["rev"]) if payload.get("rev") is not None else int(draft["current_rev"])
    try:
        revision = store.get_revision(draft_id, rev_no)
    except ws_lib.WorkspaceError as exc:
        raise _workspace_http(exc) from None
    source_text = revision["content"]
    import tempfile as _tf
    from pathlib import Path as _P
    tmp = _P(_tf.mkdtemp(prefix="bifrost-lo-api-"))
    try:
        src = tmp / "draft.txt"
        src.write_text(source_text, encoding="utf-8")
        try:
            result = lib.convert(src, target, out_dir=tmp / "out")
        except lib.LibreOfficeError as exc:
            raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None
        body = {"draft_id": draft_id, "rev": rev_no,
                "target_format": result["target_format"],
                "source_format": result["source_format"],
                "sha256": result["sha256"], "size": result["size"],
                "saved_as_revision": False}
        if target in lib.TEXT_TARGET_FORMATS:
            recovered = _P(result["output_path"]).read_text(
                encoding="utf-8", errors="replace").lstrip("\ufeff")
            body["fidelity"] = lib.fidelity_report(source_text, recovered)
            if payload.get("save_as_revision") is True:
                try:
                    new_rev = store.add_revision(
                        draft_id, recovered, int(draft["current_rev"]),
                        note=f"libreoffice convert to {target} (S-013)")
                except ws_lib.WorkspaceError as exc:
                    raise _workspace_http(exc) from None
                body["saved_as_revision"] = True
                body["new_rev"] = new_rev["rev_no"]
        return orj(body)
    finally:
        import shutil as _sh
        _sh.rmtree(tmp, ignore_errors=True)



# --- Google Drive bridge (roadmap S-014, Phase 7; sections 10.1-10.4 + 19 S-014) ---
# Per-user OAuth (PKCE) + read-only picker import over scripts/google_bridge.py.
# Credentials live outside the repo (env-configured paths, token file mode
# 0600); no endpoint ever returns a token value or an account email.

_google_lib_cache: dict = {}
_google_bridge_cache: dict = {}
_google_bridge_lock = threading.Lock()


def _google_lib():
    if "module" not in _google_lib_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "google_bridge", PROJECT / "scripts" / "google_bridge.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _google_lib_cache["module"] = module
    return _google_lib_cache["module"]


def _google_bridge():
    lib = _google_lib()
    key = (str(lib.resolve_client_secrets_path() or ""),
           str(lib.resolve_token_store_path()),
           str(lib.resolve_google_db_path()),
           lib.api_base(), lib.oauth_base())
    with _google_bridge_lock:
        cached = _google_bridge_cache.get("bridge")
        if cached is not None and _google_bridge_cache.get("key") == key:
            return cached
        if cached is not None:
            cached.store.close()
        bridge = lib.GoogleBridge()
        _google_bridge_cache.update({"bridge": bridge, "key": key})
        return bridge


def _google_http(exc) -> HTTPException:
    status = 404 if exc.code in ("connection_not_found", "http_404", "draft_not_found", "revision_not_found", "mapping_not_found", "backup_not_found") else 401 if exc.code in ("token_revoked", "token_expired", "not_connected", "reauth_required", "http_401") else 403 if exc.code == "http_403" else 400
    return HTTPException(status, detail=f"{exc.code}: {exc.message}")


@app.get("/api/google/status")
@safely("google_status")
def google_status(_=Depends(require_token)):
    return orj(_google_bridge().status())


@app.get("/api/google/connect")
@safely("google_connect")
def google_connect(broad: int = 0, label: str = None, _=Depends(require_token)):
    lib = _google_lib()
    bridge = _google_bridge()
    if not bridge.configured():
        return orj(bridge.status())
    try:
        auth = bridge.authorization_url(broad=bool(broad), label=label)
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj({"status": "authorization_required", **auth})


@app.post("/api/google/callback")
@safely("google_callback")
def google_callback(payload: dict = Body(...), _=Depends(require_token)):
    lib = _google_lib()
    payload = payload or {}
    try:
        conn = _google_bridge().exchange_code(payload.get("code") or "",
                                              payload.get("state") or "")
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj({"connection": conn, **conn})


@app.post("/api/google/disconnect")
@safely("google_disconnect")
def google_disconnect(payload: dict = Body(...), _=Depends(require_token)):
    lib = _google_lib()
    payload = payload or {}
    if not payload.get("connection_id"):
        raise HTTPException(400, detail="missing_connection_id: disconnect needs connection_id")
    try:
        out = _google_bridge().disconnect(payload["connection_id"])
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj(out)


@app.get("/api/google/files")
@safely("google_files")
def google_files(connection_id: str, name_contains: str = None,
                 mime_type: str = None, modified_after: str = None,
                 parent: str = None, page_size: int = 100,
                 page_token: str = None, single_page: bool = False,
                 _=Depends(require_token)):
    lib = _google_lib()
    q = lib.build_q(name_contains=name_contains, mime_type=mime_type,
                    modified_after=modified_after, parent=parent)
    try:
        if single_page or page_token:
            page = _google_bridge().list_files_page(
                connection_id, q=q, page_token=page_token,
                page_size=int(page_size))
            return orj({"files": page["files"], "count": len(page["files"]),
                        "nextPageToken": page["nextPageToken"]})
        files = _google_bridge().list_files(connection_id, q=q,
                                            page_size=int(page_size))
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj({"files": files, "count": len(files), "nextPageToken": None})


@app.post("/api/google/import")
@safely("google_import")
def google_import(payload: dict = Body(...), _=Depends(require_token)):
    lib = _google_lib()
    payload = payload or {}
    if not payload.get("connection_id"):
        raise HTTPException(400, detail="missing_connection_id: import needs connection_id")
    try:
        result = _google_bridge().import_selection(
            payload["connection_id"],
            file_ids=payload.get("file_ids"), folder_ids=payload.get("folder_ids"),
            recursive=payload.get("recursive") is not False,
            dry_run=payload.get("dry_run") is True,
            export_format=payload.get("export_format"))
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj(result)


# --- Google export/sync conflicts (roadmap S-015, Phase 7; sections 10.2/10.4) ---
# Export + change-feed sync + conflict review over scripts/google_sync.py.
# No silent overwrite: updates are revision-guarded and never the default;
# conflicts surface here for explicit resolution; resolution never deletes
# the losing side's stored backup.

_google_sync_lib_cache: dict = {}
_google_sync_cache: dict = {}


def _google_sync_lib():
    if "module" not in _google_sync_lib_cache:
        import importlib.util
        import sys
        sys.modules.setdefault("google_bridge", _google_lib())
        spec = importlib.util.spec_from_file_location(
            "google_sync", PROJECT / "scripts" / "google_sync.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _google_sync_lib_cache["module"] = module
    return _google_sync_lib_cache["module"]


def _google_sync():
    bridge = _google_bridge()
    key = (id(bridge), str(_workspace_lib().resolve_workspace_db_path()))
    with _google_bridge_lock:
        cached = _google_sync_cache.get("sync")
        if cached is not None and _google_sync_cache.get("key") == key:
            return cached
        if cached is not None:
            cached.store.close()
        sync = _google_sync_lib().GoogleSync(bridge, workspace=_workspace_store())
        _google_sync_cache.update({"sync": sync, "key": key})
        return sync


@app.post("/api/google/export")
@safely("google_export")
def google_export(payload: dict = Body(...), _=Depends(require_token)):
    lib = _google_lib()
    payload = payload or {}
    if not payload.get("connection_id"):
        raise HTTPException(400, detail="missing_connection_id: export needs connection_id")
    if not payload.get("draft_id"):
        raise HTTPException(400, detail="missing_draft_id: export needs draft_id")
    try:
        out = _google_sync().export_draft(
            payload["connection_id"], payload["draft_id"],
            folder_id=payload.get("folder_id"),
            behavior=payload.get("behavior") or "skip",
            name=payload.get("name"))
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj(out)


@app.post("/api/google/sync")
@safely("google_sync")
def google_sync_run(payload: dict = Body(...), _=Depends(require_token)):
    lib = _google_lib()
    payload = payload or {}
    if not payload.get("connection_id"):
        raise HTTPException(400, detail="missing_connection_id: sync needs connection_id")
    try:
        out = _google_sync().sync_changes(
            payload["connection_id"], page_size=int(payload.get("page_size") or 100))
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj(out)


@app.get("/api/google/conflicts")
@safely("google_conflicts")
def google_conflicts(connection_id: str = None, _=Depends(require_token)):
    lib = _google_lib()
    try:
        conflicts = _google_sync().list_conflicts(connection_id)
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj({"conflicts": conflicts, "count": len(conflicts)})


@app.post("/api/google/conflicts/{mapping_id}/resolve")
@safely("google_conflict_resolve")
def google_conflict_resolve(mapping_id: str, payload: dict = Body(...),
                            _=Depends(require_token)):
    lib = _google_lib()
    payload = payload or {}
    if not payload.get("connection_id"):
        raise HTTPException(400, detail="missing_connection_id: resolve needs connection_id")
    if not payload.get("choice"):
        raise HTTPException(400, detail="missing_choice: resolve needs keep_local, keep_remote or keep_both")
    try:
        out = _google_sync().resolve_conflict(
            payload["connection_id"], mapping_id, payload["choice"])
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj(out)


@app.post("/api/google/revoke")
@safely("google_revoke")
def google_revoke(payload: dict = Body(...), _=Depends(require_token)):
    lib = _google_lib()
    payload = payload or {}
    if not payload.get("connection_id"):
        raise HTTPException(400, detail="missing_connection_id: revoke needs connection_id")
    try:
        out = _google_bridge().revoke(payload["connection_id"])
    except lib.GoogleError as exc:
        raise _google_http(exc) from None
    return orj(out)


# --- Project Longhouse (roadmap S-016, Phase 8; sections 11.1-11.6 + 19 S-016) ---
# Owner dashboard over scripts/longhouse.py: the project registry lives
# ONLY in its own namespaced SQLite DB; documents link to the corpus by
# stable IDs, so task edits never touch the corpus or trigger a Skein
# rebuild. GitHub sync is read-only (GET only, token from env at call
# time, never stored). Ideas are records only -- nothing here launches
# a coding session.

_longhouse_store_cache: dict = {}
_longhouse_store_lock = threading.Lock()
_longhouse_lib_cache: dict = {}


def _longhouse_lib():
    if "module" not in _longhouse_lib_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "longhouse", PROJECT / "scripts" / "longhouse.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _longhouse_lib_cache["module"] = module
    return _longhouse_lib_cache["module"]


def _longhouse_store():
    lib = _longhouse_lib()
    path = str(lib.resolve_longhouse_db_path())
    with _longhouse_store_lock:
        cached = _longhouse_store_cache.get("store")
        if cached is not None and _longhouse_store_cache.get("path") == path:
            return cached
        if cached is not None:
            cached.close()
        store = lib.LonghouseStore(path)
        _longhouse_store_cache.update({"store": store, "path": path})
        return store


def _longhouse_http(exc) -> HTTPException:
    status = 404 if exc.code in ("project_not_found", "task_not_found", "repository_not_found", "event_not_found") else 409 if exc.code in ("active_limit_reached", "exit_criterion_required", "dependency_cycle", "dependency_exists") else 400
    return HTTPException(status, detail=f"{exc.code}: {exc.message}")


@app.get("/api/longhouse")
@safely("longhouse_dashboard")
def longhouse_dashboard(_=Depends(require_token)):
    return orj(_longhouse_store().dashboard())


@app.get("/api/longhouse/projects")
@safely("longhouse_projects_list")
def longhouse_projects_list(status: str = None, _=Depends(require_token)):
    projects = _longhouse_store().list_projects(status=status)
    return orj({"projects": projects, "count": len(projects)})


@app.post("/api/longhouse/projects")
@safely("longhouse_project_create")
def longhouse_project_create(payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        project = _longhouse_store().create_project(
            payload.get("name") or "", description=payload.get("description"),
            status=payload.get("status") or "queued",
            exit_criterion=payload.get("exit_criterion"),
            source_of_truth=payload.get("source_of_truth"),
            actor=payload.get("actor"), source=payload.get("source"))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"project": project, **project})


@app.get("/api/longhouse/projects/{project_id}")
@safely("longhouse_project_detail")
def longhouse_project_detail(project_id: str, _=Depends(require_token)):
    lib = _longhouse_lib()
    store = _longhouse_store()
    try:
        project = store.get_project(project_id)
        pid = project["id"]
        detail = {"project": project, "tasks": store.list_tasks(pid),
                  "repositories": store.list_repositories(pid),
                  "dependencies": store.list_dependencies(pid),
                  "documents": store.list_doc_links(pid),
                  "critical_path": store.critical_path(pid),
                  "timeline": store.timeline(pid)}
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj(detail)


@app.post("/api/longhouse/projects/{project_id}/status")
@safely("longhouse_project_status")
def longhouse_project_status(project_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        out = _longhouse_store().set_project_status(
            project_id, payload.get("status") or "", actor=payload.get("actor"),
            source=payload.get("source"), evidence=payload.get("evidence"),
            correlation_id=payload.get("correlation_id") or payload.get("job_id"),
            exit_criterion=payload.get("exit_criterion"),
            provisional=bool(payload.get("provisional")))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"project": out, **out})


@app.post("/api/longhouse/projects/{project_id}/tasks")
@safely("longhouse_task_create")
def longhouse_task_create(project_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        task = _longhouse_store().create_task(
            project_id, payload.get("title") or "", workstream_id=payload.get("workstream_id"),
            milestone_id=payload.get("milestone_id"), exit_criterion=payload.get("exit_criterion"),
            assignee=payload.get("assignee"))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"task": task, **task})


@app.post("/api/longhouse/tasks/{task_id}/status")
@safely("longhouse_task_status")
def longhouse_task_status(task_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        out = _longhouse_store().set_task_status(
            task_id, payload.get("status") or "", actor=payload.get("actor"),
            source=payload.get("source"), evidence=payload.get("evidence"),
            correlation_id=payload.get("correlation_id") or payload.get("job_id"),
            exit_criterion=payload.get("exit_criterion"),
            provisional=bool(payload.get("provisional")))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"task": out, **out})


@app.post("/api/longhouse/projects/{project_id}/dependencies")
@safely("longhouse_dependency_create")
def longhouse_dependency_create(project_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        dep = _longhouse_store().add_dependency(
            project_id, payload.get("from_task_id") or "", payload.get("to_task_id") or "",
            kind=payload.get("kind") or "blocks")
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"dependency": dep, **dep})


@app.post("/api/longhouse/projects/{project_id}/repositories")
@safely("longhouse_repository_create")
def longhouse_repository_create(project_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        repo = _longhouse_store().add_repository(
            project_id, payload.get("name") or "", local_path=payload.get("local_path"),
            remote_url=payload.get("remote_url"))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"repository": repo, **repo})


@app.post("/api/longhouse/repositories/{repository_id}/sync-local")
@safely("longhouse_repository_sync_local")
def longhouse_repository_sync_local(repository_id: str, payload: dict = Body(default={}), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        out = _longhouse_store().sync_local_repository(repository_id, actor=payload.get("actor"))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"repository": out, **out})


@app.post("/api/longhouse/repositories/{repository_id}/sync-github")
@safely("longhouse_repository_sync_github")
def longhouse_repository_sync_github(repository_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    if not payload.get("owner_repo"):
        raise HTTPException(400, detail="missing_owner_repo: sync-github needs owner_repo")
    try:
        out = _longhouse_store().sync_github_repository(
            repository_id, payload["owner_repo"], actor=payload.get("actor"))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj(out)


@app.get("/api/longhouse/ideas")
@safely("longhouse_ideas_list")
def longhouse_ideas_list(_=Depends(require_token)):
    ideas = _longhouse_store().list_ideas()
    return orj({"ideas": ideas, "count": len(ideas)})


@app.post("/api/longhouse/ideas")
@safely("longhouse_idea_create")
def longhouse_idea_create(payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        idea = _longhouse_store().create_idea(
            payload.get("title") or "", detail=payload.get("detail"),
            project_id=payload.get("project_id"))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"idea": idea, **idea})


@app.post("/api/longhouse/projects/{project_id}/documents")
@safely("longhouse_document_link")
def longhouse_document_link(project_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    if payload.get("document_id") is None:
        raise HTTPException(400, detail="missing_document_id: link needs a stable document_id")
    try:
        link = _longhouse_store().link_document(
            project_id, payload["document_id"], title=payload.get("title"), ref=payload.get("ref"))
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"link": link, **link})


@app.get("/api/longhouse/search")
@safely("longhouse_search")
def longhouse_search(q: str = "", _=Depends(require_token)):
    return orj(_longhouse_store().search(q))


@app.post("/api/longhouse/events/{event_id}/corroborate")
@safely("longhouse_event_corroborate")
def longhouse_event_corroborate(event_id: str, payload: dict = Body(...), _=Depends(require_token)):
    lib = _longhouse_lib()
    payload = payload or {}
    try:
        ev = _longhouse_store().corroborate_event(event_id, evidence=payload.get("evidence") or "")
    except lib.LonghouseError as exc:
        raise _longhouse_http(exc) from None
    return orj({"event": ev, **ev})


# --- Federation (roadmap S-018, Phase 9; sections 13.1-13.4 + 19 S-018) ---
# Versioned external knowledge API over scripts/federation.py. Auth is
# the federation API key (X-Federation-Key or Bearer), SEPARATE from
# the owner token. Backends are injected via _federation_backends;
# with none wired, retrieval methods report backend_unavailable while
# identity/health/capabilities work. Lazy-loaded; goes live at the
# next natural service restart (no restart is done by this slice).
_federation_cache: dict = {}
_federation_lock = threading.Lock()
_federation_backends: dict = {}


def _federation_lib():
    if "module" not in _federation_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location("federation", PROJECT / "scripts" / "federation.py")
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        _federation_cache["module"] = module
    return _federation_cache["module"]


def _federation_service():
    lib = _federation_lib()
    path = str(lib.resolve_federation_db_path())
    with _federation_lock:
        svc = _federation_cache.get("service")
        if svc is not None and _federation_cache.get("path") == path:
            return svc
        if svc is not None:
            svc.store.close()
        svc = lib.FederationService(lib.FederationStore(path), dict(_federation_backends))
        _federation_cache.update({"service": svc, "path": path})
        return svc


def _federation_http(exc) -> HTTPException:
    status = 401 if exc.code in ("unauthorized", "key_revoked", "key_expired") else 429 if exc.code in ("quota_exceeded", "queue_full") else 404 if exc.code == "method_not_found" else 503 if exc.code == "backend_unavailable" else 403
    return HTTPException(status, detail=f"{exc.code}: {exc.message}")


def _federation_key(request: Request):
    key = request.headers.get("x-federation-key")
    if not key:
        auth = request.headers.get("authorization", "")
        key = auth[7:] if auth.lower().startswith("bearer ") else None
    return key


@app.get("/api/federation/v1/openapi.json")
@safely("federation_openapi")
def federation_openapi():
    return orj(_federation_lib().openapi_document())


@app.post("/api/federation/v1/call")
@safely("federation_call")
def federation_call(request: Request, payload: dict = Body(...)):
    lib = _federation_lib(); payload = payload or {}
    try:
        out = _federation_service().dispatch(_federation_key(request), payload.get("method") or "", payload.get("params") or {})
    except lib.FederationError as exc:
        raise _federation_http(exc) from None
    return orj(out)


# --- Observatory (roadmap S-019, Phase 10; sections 14, 16.3, 3.2/3.3, 5.4/5.5) ---
# Unified read-only timeline over every store (jobs, watchtower,
# provider/secret audit, federation, longhouse, backups, Skein
# generations). Real collectors never emit "simulated"; simulated
# entries stay excluded unless explicitly requested. Graph history
# is expensive and opt-in only. Lazy-loaded like the Longhouse.

_observatory_lib_cache: dict = {}


def _observatory_lib():
    if "module" not in _observatory_lib_cache:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "observatory", PROJECT / "scripts" / "observatory.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _observatory_lib_cache["module"] = module
    return _observatory_lib_cache["module"]


@app.get("/api/observatory")
@safely("observatory_summary")
def observatory_summary(_=Depends(require_token)):
    payload, stale = _observatory_lib().cached_timeline()
    return orj({"sources": payload["sources"],
                "taxonomy_counts": payload["taxonomy_counts"],
                "generated_at": payload["generated_at"],
                "event_count": len(payload["events"]), "stale": stale})


@app.get("/api/observatory/timeline")
@safely("observatory_timeline")
def observatory_timeline(taxonomy: str = None, limit: int = 200,
                         include_simulated: bool = False,
                         _=Depends(require_token)):
    lib = _observatory_lib()
    try:
        out = lib.collect_timeline(limit=limit, taxonomy=taxonomy,
                                   include_simulated=include_simulated)
    except lib.ObservatoryError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None
    return orj(out)


@app.post("/api/observatory/dag/dry-run")
@safely("observatory_dag_dry_run")
def observatory_dag_dry_run(payload: dict = Body(...), _=Depends(require_token)):
    lib = _observatory_lib()
    try:
        out = lib.dry_run_plan(payload or {})
    except lib.ObservatoryError as exc:
        raise HTTPException(400, detail=f"{exc.code}: {exc.message}") from None
    return orj(out)


@app.get("/api/observatory/quality-profiles")
@safely("observatory_quality_profiles")
def observatory_quality_profiles(_=Depends(require_token)):
    lib = _observatory_lib()
    return orj({"version": lib.QUALITY_PROFILES_VERSION,
                "profiles": lib.QUALITY_PROFILES})


@app.get("/api/observatory/graph-history")
@safely("observatory_graph_history")
def observatory_graph_history(opt_in: int = 0, _=Depends(require_token)):
    lib = _observatory_lib()
    try:
        out = lib.graph_history(opt_in=bool(opt_in))
    except lib.ObservatoryError as exc:
        raise HTTPException(403, detail=f"{exc.code}: {exc.message}") from None
    return orj(out)


@app.get("/watchtower")
def watchtower_page():
    return FileResponse(PROJECT / "static" / "watchtower.html")



@app.get("/longhouse")
def longhouse_page():
    return FileResponse(PROJECT / "static" / "longhouse.html")


@app.get("/observatory")
def observatory_page():
    return FileResponse(PROJECT / "static" / "observatory.html")


@app.get("/jobs")
def jobs_page():
    return FileResponse(PROJECT / "static" / "jobs.html")


@app.get("/backups")
def backups_page():
    return FileResponse(PROJECT / "static" / "backups.html")

@app.get("/")
def root():
    return FileResponse(PROJECT / "static" / "workspace.html")


@app.get("/explore")
def explore_page():
    return FileResponse(PROJECT / "static/index.html")


@app.get("/connect")
def connect_page():
    return FileResponse(PROJECT / "static/connect.html")


@app.get("/AI_CONNECT.md")
def agent_instructions():
    return FileResponse(PROJECT / "AI_CONNECT.md", media_type="text/markdown", filename="AI_CONNECT.md")


@app.get("/api/overview")
@safely("overview")
def overview(_=Depends(require_token)):
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT (SELECT COUNT(*) FROM documents), (SELECT COUNT(*) FROM chunks)")
        documents, chunks = cur.fetchone()
    return orj({"documents": documents, "chunks": chunks})


app.include_router(connection_router(get_security, require_token, safely))

app.include_router(security_router(get_security, require_token, safely))
app.add_middleware(SecurityGateway, get_store=get_security, host=BIND_HOST)

@app.get("/security")
def security_page():
    return FileResponse(PROJECT / "static/security.html")


app.mount("/static", StaticFiles(directory=str(PROJECT / "static")), name="static")


# docs/bugs/0016: startup/shutdown logic now lives in the `lifespan`
# async context manager defined above (right after the imports). Deprecated
# `@app.on_event` decorators have been removed.


if __name__ == "__main__":
    # docs/bugs/0008: never print the real token to logs. Operator can read
    # The local launcher reads the owner token from private security state.
    log.info("Bifröst on configured listener %s:%s (use the local owner launcher)",
             BIND_HOST, PORT)
    from local_server import serve
    serve(app, host=BIND_HOST, loopback=LOOPBACK_HOST, port=PORT)
