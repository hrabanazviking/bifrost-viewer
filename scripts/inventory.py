"""Read-only installation inventory for Bifröst (roadmap slice S-001).

Emits a JSON inventory of the *actual installed* Second Brain: repository
checkouts, service units, runtime configuration presence, knowledge-database
counts, graph caches, watchers/collectors, filesystems and hardware.

Invariants (roadmap §2.1, slice S-001 verification "No writes/secrets"):

* **No writes.** Every collector only reads. Git runs with
  ``GIT_OPTIONAL_LOCKS=0`` so even ``git status`` cannot refresh an index;
  the database session is opened with ``default_transaction_read_only=on``
  and every statement is a ``SELECT``.
* **No secrets.** Configuration values are never emitted. The only values
  reported from the environment are the whitelisted, non-secret model /
  port identities in :data:`VALUE_WHITELIST`; everything else is reported
  as presence only. Error strings are scrubbed of every configured value
  before they can reach the output.

Usage::

    uv run --frozen python scripts/inventory.py [--root PATH] [--pretty]

The default root is the repository this script lives in. Output is a
single JSON document on stdout; diagnostics never mix into it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

# Environment values that are identities, not secrets, and may be reported.
VALUE_WHITELIST = (
    "VIEWER_EMBED_MODEL",
    "VIEWER_CHAT_MODEL",
    "VIEWER_PORT",
    "VIEWER_BIND_HOST",
)

# Service units that make up the installed Second Brain.
SERVICE_UNITS = (
    "bifrost.service",
    "ingest-watcher.service",
    "blog-ingest.service",
    "github-ingest.service",
)
TIMER_UNITS = (
    "blog-ingest.timer",
    "github-ingest.timer",
)

REPOSITORIES = (
    ("bifrost-viewer", "."),
    ("skein-kg", "../skein-kg"),
    ("skry-kg", "../skry-kg"),
    ("ingest", "ingest"),
)

# Watchers / collectors whose existence and configuration presence the
# roadmap (§2.1) asks about. Paths are relative to the inventory root's
# parent (~/ai) unless they start with "ingest-viewer/".
WATCHED_PATHS = (
    "ingest-viewer/scripts/watch_inbox.py",
    "ingest-viewer/scripts/inbox.defaults.json",
    "blog-ingest",
    "github-ingest",
)

GRAPH_CACHE_GLOBS = ("graph_*.json", "skein_graph_*.json", "build_status_*.json")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _scrub(text: str, secrets: list[str]) -> str:
    """Remove every configured value from *text* (error-path hygiene)."""
    out = text
    for value in secrets:
        if value and len(value) >= 4:
            out = out.replace(value, "<redacted>")
    return out[:300]


def _run(argv: list[str], *, env_extra: dict[str, str] | None = None,
         timeout: float = 20.0) -> tuple[int, str, str]:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        argv, capture_output=True, text=True, timeout=timeout, env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _file_fact(path: Path) -> dict[str, Any]:
    try:
        st = path.stat()
    except OSError:
        return {"exists": False}
    return {
        "exists": True,
        "size_bytes": st.st_size,
        "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
    }


def _sha256(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


# --------------------------------------------------------------------------
# collectors — each returns a JSON-safe dict and never raises
# --------------------------------------------------------------------------

def collect_environment(env_file: Path) -> dict[str, Any]:
    """Configuration presence + whitelisted identities from a dotenv file."""
    result: dict[str, Any] = {"env_file": _file_fact(env_file), "present": {},
                              "values": {}}
    values: dict[str, str] = {}
    if env_file.is_file():
        try:
            from dotenv import dotenv_values
            values = {k: (v or "") for k, v in dotenv_values(env_file).items()
                      if k}
        except Exception as exc:  # noqa: BLE001 — inventory must not crash
            result["error"] = type(exc).__name__
            return result
    result["present"] = {key: True for key in sorted(values)}
    result["values"] = {key: values[key] for key in VALUE_WHITELIST
                        if key in values}
    result["_values_by_key"] = values  # internal only: hygiene checks
    return result


def collect_repository(root: Path, rel: str) -> dict[str, Any]:
    path = (root / rel).resolve()
    fact: dict[str, Any] = {"path": str(path), "exists": path.is_dir()}
    if not fact["exists"]:
        return fact
    git_env = {"GIT_OPTIONAL_LOCKS": "0"}
    try:
        code, out, _ = _run(["git", "-C", str(path), "rev-parse", "HEAD"],
                            env_extra=git_env, timeout=10)
        fact["head"] = out.strip() if code == 0 else None
        code, out, _ = _run(["git", "-C", str(path), "branch", "--show-current"],
                            env_extra=git_env, timeout=10)
        fact["branch"] = out.strip() if code == 0 else None
        code, out, _ = _run(["git", "-C", str(path), "status", "--porcelain"],
                            env_extra=git_env, timeout=15)
        fact["uncommitted"] = [line for line in out.splitlines() if line] \
            if code == 0 else None
    except Exception as exc:  # noqa: BLE001
        fact["git_error"] = type(exc).__name__
    lock = path / "uv.lock"
    fact["uv_lock"] = {**_file_fact(lock), "sha256": _sha256(lock)}
    pyproject = path / "pyproject.toml"
    fact["pyproject"] = _file_fact(pyproject)
    requires_python = None
    if pyproject.is_file():
        try:
            import tomllib
            with pyproject.open("rb") as handle:
                requires_python = (
                    tomllib.load(handle).get("project", {}).get("requires-python")
                )
        except Exception:  # noqa: BLE001
            requires_python = None
    fact["requires_python"] = requires_python
    venv_python = path / ".venv" / "bin" / "python"
    fact["venv"] = {"path": str(path / ".venv"), "exists": venv_python.exists()}
    if venv_python.exists():
        try:
            code, out, _ = _run(
                [str(venv_python), "-c",
                 "import sys; print('.'.join(map(str, sys.version_info[:3])))" ],
                timeout=10)
            fact["venv"]["python_version"] = out.strip() if code == 0 else None
        except Exception:  # noqa: BLE001
            fact["venv"]["python_version"] = None
    env_file = path / ".env"
    if env_file.exists():
        fact["env_file"] = _file_fact(env_file)
    return fact


def collect_services() -> dict[str, Any]:
    env = {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"}
    units: dict[str, Any] = {}
    for unit in SERVICE_UNITS + TIMER_UNITS:
        entry: dict[str, Any] = {}
        try:
            code, out, _ = _run(
                ["systemctl", "--user", "show", unit,
                 "-p", "LoadState,ActiveState,SubState,UnitFileState"],
                env_extra=env, timeout=10)
            if code == 0:
                for line in out.splitlines():
                    if "=" in line:
                        key, value = line.split("=", 1)
                        entry[key] = value
            else:
                entry["error"] = "systemctl show failed"
        except Exception as exc:  # noqa: BLE001
            entry["error"] = type(exc).__name__
        units[unit] = entry
    return units


def collect_backups(root: Path, *,
                    backup_root: Path | None = None) -> dict[str, Any]:
    """Backup freshness self-report (hardening H8) — manifests only.

    Read-only like every collector: it never creates or verifies a vault,
    it reports what the vaults on disk say about themselves (age from the
    manifest ``created_at``, last recorded verify evidence) plus a loud
    STALE flag. The backup root follows backup_vault's own discovery:
    ``BIFROST_BACKUP_ROOT`` when set, else a mounted marked external
    drive (backup_vault.external_backup_root()), else the inventory
    root's parent (``~/ai`` in the installed layout — the same
    directory ``backup_vault.default_backup_root()`` returns there).
    """
    try:
        import backup_vault
    except Exception as exc:  # noqa: BLE001 — inventory must not crash
        return {"available": False, "reason": type(exc).__name__}
    if backup_root is None:
        configured = os.environ.get("BIFROST_BACKUP_ROOT")
        if configured:
            backup_root = Path(configured).expanduser()
        else:
            backup_root = (backup_vault.external_backup_root()
                           or root.parent)
    try:
        report = backup_vault.backup_freshness(backup_root)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": type(exc).__name__,
                "root": str(backup_root)}
    return {"available": True, **report}


def collect_database(db_url: str | None) -> dict[str, Any]:
    """Corpus counts from the knowledge DB — read-only session, SELECTs only."""
    if not db_url:
        return {"available": False, "reason": "VIEWER_DB_URL not configured"}
    try:
        import psycopg
    except ImportError:
        return {"available": False, "reason": "psycopg not installed"}
    result: dict[str, Any] = {"available": True}
    try:
        with psycopg.connect(
            db_url,
            options="-c default_transaction_read_only=on "
                    "-c statement_timeout=60000",
            connect_timeout=10,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public'")
                tables = sorted(row[0] for row in cur.fetchall())
                result["tables"] = tables

                def count(sql: str) -> Any:
                    cur.execute(sql)
                    row = cur.fetchone()
                    return row[0] if row else None

                if "documents" in tables:
                    result["documents"] = {
                        "count": count("SELECT count(*) FROM documents"),
                        "with_content_hash": count(
                            "SELECT count(hash) FROM documents"),
                        "distinct_sources": count(
                            "SELECT count(DISTINCT source) FROM documents"),
                    }
                if "chunks" in tables:
                    cur.execute(
                        "SELECT format_type(a.atttypid, a.atttypmod) "
                        "FROM pg_attribute a JOIN pg_class c "
                        "ON c.oid = a.attrelid "
                        "WHERE c.relname = 'chunks' AND a.attname = 'embedding'")
                    row = cur.fetchone()
                    result["chunks"] = {
                        "count": count("SELECT count(*) FROM chunks"),
                        "with_embedding": count(
                            "SELECT count(embedding) FROM chunks"),
                        "embedding_type": row[0] if row else None,
                    }
                    cur.execute(
                        "SELECT indexname, indexdef FROM pg_indexes "
                        "WHERE tablename = 'chunks'")
                    result["chunks"]["indexes"] = {
                        name: ("hnsw" if "hnsw" in definition.lower()
                               else "ivfflat" if "ivfflat" in definition.lower()
                               else "other")
                        for name, definition in cur.fetchall()
                    }
                if "kg_entities" in tables:
                    result["kg_entities"] = {
                        "count": count("SELECT count(*) FROM kg_entities")}
                if "kg_relations" in tables:
                    result["kg_relations"] = {
                        "count": count("SELECT count(*) FROM kg_relations"),
                        "evidence_chunks": count(
                            "SELECT count(DISTINCT chunk_id) FROM kg_relations"),
                    }
                if "kg_extraction_progress" in tables:
                    cur.execute(
                        "SELECT status, count(*) FROM kg_extraction_progress "
                        "GROUP BY status")
                    result["kg_extraction_progress"] = {
                        status: n for status, n in cur.fetchall()}
                if "skein_entities" in tables:
                    result["skein_entities"] = {
                        "count": count("SELECT count(*) FROM skein_entities")}
                if "skein_relations" in tables:
                    result["skein_relations"] = {
                        "count": count("SELECT count(*) FROM skein_relations"),
                        "with_evidence": count(
                            "SELECT count(*) FROM skein_relations WHERE "
                            "coalesce(array_length(evidence_chunk_ids, 1), 0)"
                            " > 0"),
                    }
                if "skein_entity_chunks" in tables:
                    result["skein_entity_chunks"] = {
                        "count": count(
                            "SELECT count(*) FROM skein_entity_chunks")}
                if "skein_build" in tables:
                    cur.execute(
                        "SELECT id, fingerprint, finished_at, stats "
                        "FROM skein_build "
                        "ORDER BY finished_at DESC NULLS LAST, id DESC "
                        "LIMIT 1")
                    row = cur.fetchone()
                    if row:
                        finished = row[2]
                        result["skein_build_latest"] = {
                            "id": row[0],
                            "fingerprint": row[1],
                            "finished_at": (finished.isoformat()
                                            if finished is not None
                                            else None),
                            "stats": row[3],
                        }
                result["database_size_bytes"] = count(
                    "SELECT pg_database_size(current_database())")
    except Exception as exc:  # noqa: BLE001 — class name only, never the DSN
        return {"available": False, "reason": f"connect/query failed: "
                                              f"{type(exc).__name__}"}
    return result


def collect_cache(cache_dir: Path) -> dict[str, Any]:
    result: dict[str, Any] = {"dir": _file_fact(cache_dir), "builds": []}
    if not cache_dir.is_dir():
        return result
    try:
        import orjson
    except ImportError:  # pragma: no cover
        orjson = None  # type: ignore
    import json as stdjson
    loads = orjson.loads if orjson is not None else stdjson.loads
    total_bytes = 0
    file_count = 0
    for entry in sorted(cache_dir.iterdir()):
        if entry.is_file():
            file_count += 1
            total_bytes += entry.stat().st_size
    result["file_count"] = file_count
    result["total_bytes"] = total_bytes
    stage_counts: dict[str, int] = {}
    done_statuses: list[tuple[Path, dict[str, Any]]] = []
    for status_path in sorted(cache_dir.glob("build_status_*.json")):
        try:
            status = loads(status_path.read_bytes())
        except Exception:  # noqa: BLE001
            continue
        stage = status.get("stage") or "unknown"
        stage_counts[stage] = stage_counts.get(stage, 0) + 1
        if stage == "done":
            done_statuses.append((status_path, status))
    result["stage_counts"] = stage_counts
    # Only the latest completed build per graph family is a baseline;
    # hundreds of historical status files are counted, not itemised.
    latest: dict[str, tuple[Path, dict[str, Any]]] = {}
    for status_path, status in done_statuses:
        if status_path.name.startswith("build_status_entity_"):
            family = "entity"
        elif "_v2_" in status_path.name:
            family = "chunk-v2"
        else:
            family = "chunk"
        finished = status.get("finished_at") or ""
        current = latest.get(family)
        if current is None or finished > (current[1].get("finished_at") or ""):
            latest[family] = (status_path, status)
    builds = []
    for family in sorted(latest):
        status_path, status = latest[family]
        build: dict[str, Any] = {
            "family": family,
            "status_file": status_path.name,
            "fingerprint": status.get("fingerprint"),
            "started_at": status.get("started_at"),
            "finished_at": status.get("finished_at"),
            "stall_kills": status.get("stall_kills"),
        }
        started, finished = status.get("started_at"), status.get("finished_at")
        if started and finished:
            try:
                delta = (datetime.fromisoformat(finished)
                         - datetime.fromisoformat(started))
                build["duration_seconds"] = round(delta.total_seconds(), 1)
            except ValueError:
                pass
        name = status_path.name
        if name.startswith("build_status_entity_"):
            graph_name = "skein_graph_" + name[len("build_status_entity_"):]
        else:
            graph_name = "graph_" + name[len("build_status_"):]
        graph_path = cache_dir / graph_name
        build["graph_file"] = _file_fact(graph_path)
        if graph_path.is_file():
            try:
                payload = loads(graph_path.read_bytes())
                levels: dict[str, Any] = {}
                if isinstance(payload, dict) and "nodes" in payload:
                    levels["graph"] = {
                        "nodes": len(payload.get("nodes", [])),
                        "links": len(payload.get("links", [])),
                        "fingerprint": payload.get("fingerprint"),
                    }
                elif isinstance(payload, dict):
                    for level, graph in payload.items():
                        if isinstance(graph, dict) and "nodes" in graph:
                            levels[level] = {
                                "nodes": len(graph.get("nodes", [])),
                                "links": len(graph.get("links", [])),
                                "fingerprint": graph.get("fingerprint"),
                                "stats": graph.get("stats"),
                            }
                build["levels"] = levels
            except Exception as exc:  # noqa: BLE001
                build["graph_error"] = type(exc).__name__
        builds.append(build)
    builds.sort(key=lambda b: b.get("finished_at") or "")
    result["builds"] = builds
    return result


def collect_paths(root: Path) -> dict[str, Any]:
    base = root.parent  # ~/ai
    facts: dict[str, Any] = {}
    for rel in WATCHED_PATHS:
        if rel.startswith("ingest-viewer/"):
            path = root / rel[len("ingest-viewer/"):]
        else:
            path = base / rel
        fact = _file_fact(path)
        if path.is_dir():
            fact["is_dir"] = True
            configs = []
            for child in sorted(path.iterdir()):
                if child.is_file() and (
                        child.suffix in (".json", ".toml", ".ini", ".cfg")
                        or "config" in child.name or "state" in child.name):
                    configs.append({"name": child.name, **_file_fact(child)})
            fact["config_files"] = configs
        facts[rel] = fact
    logs_dir = root / "logs"
    logs: dict[str, Any] = _file_fact(logs_dir)
    if logs_dir.is_dir():
        newest = None
        total = 0
        for entry in logs_dir.iterdir():
            if entry.is_file():
                total += entry.stat().st_size
                if newest is None or entry.stat().st_mtime > newest:
                    newest = entry.stat().st_mtime
        logs["total_bytes"] = total
        logs["newest_mtime"] = (datetime.fromtimestamp(newest, timezone.utc)
                                .isoformat() if newest else None)
    facts["ingest-viewer/logs"] = logs
    return facts


def collect_filesystems(root: Path) -> dict[str, Any]:
    mounts: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        lines = Path("/proc/mounts").read_text().splitlines()
    except OSError:
        lines = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mountpoint, fstype = parts[1], parts[2]
        if not (mountpoint == "/" or mountpoint.startswith("/mnt")
                or mountpoint.startswith("/media")
                or mountpoint.startswith("/home")):
            continue
        if mountpoint in seen:
            continue
        seen.add(mountpoint)
        entry: dict[str, Any] = {"mountpoint": mountpoint, "fstype": fstype}
        try:
            usage = shutil.disk_usage(mountpoint)
            entry.update({"total_bytes": usage.total, "free_bytes": usage.free})
        except OSError:
            pass
        mounts.append(entry)
    kista_dir = Path.home() / ".kista"
    return {
        "mounts": mounts,
        "kista": {
            "binary": shutil.which("kista"),
            "state_dir_present": kista_dir.exists(),
        },
        "google_integration_files": _find_integration_files(root),
    }


def _find_integration_files(root: Path) -> list[str]:
    """File *names* (never contents) hinting at Google/OAuth integration."""
    found: list[str] = []
    needles = ("google", "oauth", "drive")
    skip_dirs = {".git", ".venv", "__pycache__", "node_modules", ".cache"}
    bases = [root, root.parent / "skein-kg", root.parent / "skry-kg"]
    for base in bases:
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs]
            for name in filenames:
                lowered = name.lower()
                if any(n in lowered for n in needles):
                    found.append(str(Path(dirpath) / name))
                    if len(found) >= 50:
                        return sorted(found)
    return sorted(found)


def collect_hardware(ollama_url: str | None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    cpu_model = None
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    result["cpu"] = {"model": cpu_model, "count": os.cpu_count()}
    try:
        meminfo = Path("/proc/meminfo").read_text()
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                result["memory_total_kb"] = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    gpu: dict[str, Any] = {"available": False}
    if shutil.which("nvidia-smi"):
        try:
            code, out, _ = _run(
                ["nvidia-smi",
                 "--query-gpu=name,memory.total,memory.used,driver_version",
                 "--format=csv,noheader"], timeout=15)
            if code == 0 and out.strip():
                name, total, used, driver = [p.strip() for p in
                                             out.strip().split(",")]
                gpu = {"available": True, "name": name,
                       "memory_total": total, "memory_used": used,
                       "driver_version": driver}
        except Exception:  # noqa: BLE001
            pass
    result["gpu"] = gpu
    ollama: dict[str, Any] = {"reachable": False, "models": []}
    if ollama_url:
        try:
            request = urllib.request.Request(
                ollama_url.rstrip("/") + "/api/tags")
            with urllib.request.urlopen(request, timeout=3) as response:
                import json as stdjson
                payload = stdjson.loads(response.read())
            ollama["reachable"] = True
            ollama["models"] = sorted(
                m.get("name") for m in payload.get("models", []) if m.get("name"))
        except Exception:  # noqa: BLE001
            pass
    result["ollama"] = ollama
    return result


# --------------------------------------------------------------------------
# assembly
# --------------------------------------------------------------------------

SECRET_KEY_MARKERS = ("TOKEN", "SECRET", "PASSWORD", "PASSWD", "DB_URL",
                      "DSN", "API_KEY", "PRIVATE", "CREDENTIAL")


def _is_number(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def _string_values(node: Any) -> list[str]:
    found: list[str] = []
    if isinstance(node, str):
        found.append(node)
    elif isinstance(node, dict):
        for value in node.values():
            found.extend(_string_values(value))
    elif isinstance(node, (list, tuple)):
        for item in node:
            found.extend(_string_values(item))
    return found


def collect_all(root: Path, *,
                db_connect: Callable[[str | None], dict[str, Any]]
                = collect_database) -> dict[str, Any]:
    root = root.resolve()
    env = collect_environment(root / ".env")
    values_by_key: dict[str, str] = env.pop("_values_by_key", {})
    env_values = env.get("values", {})
    inventory: dict[str, Any] = {
        "tool": "bifrost-inventory",
        "slice": "S-001",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "environment": env,
        "repositories": {name: collect_repository(root, rel)
                         for name, rel in REPOSITORIES},
        "services": collect_services(),
        "backups": collect_backups(root),
        "database": db_connect(os.environ.get("VIEWER_DB_URL")
                               or _dotenv_value(root / ".env",
                                                "VIEWER_DB_URL")),
        "cache": collect_cache(root / ".cache"),
        "watchers_and_collectors": collect_paths(root),
        "filesystems": collect_filesystems(root),
        "hardware": collect_hardware(os.environ.get("VIEWER_OLLAMA_URL")
                                     or _dotenv_value(root / ".env",
                                                      "VIEWER_OLLAMA_URL")),
    }
    # Final hygiene. A leak is: the value of a secret-named key appearing
    # anywhere in the serialised output, or any other non-whitelisted,
    # non-numeric configured value appearing inside an output string.
    # (Numeric tuning values such as VIEWER_EDGE_MIN_SIM=0.55 legitimately
    # recur as recorded build parameters; they are not secrets. Offenders
    # are reported by key NAME only — never by value.)
    text = json.dumps(inventory)
    strings = _string_values(inventory)
    leaked: list[str] = []
    for key, value in values_by_key.items():
        if not value or len(value) < 4 or key in VALUE_WHITELIST:
            continue
        if _is_number(value):
            continue
        if any(marker in key for marker in SECRET_KEY_MARKERS):
            if value in text:
                leaked.append(key)
        elif any(value in s for s in strings):
            leaked.append(key)
    inventory["hygiene"] = {
        "secret_values_in_output": len(leaked),
        "leak_keys": sorted(leaked),
        "whitelisted_values_reported": sorted(env_values),
    }
    return inventory


def _dotenv_value(env_file: Path, key: str) -> str | None:
    if not env_file.is_file():
        return None
    try:
        from dotenv import dotenv_values
        return dotenv_values(env_file).get(key)
    except Exception:  # noqa: BLE001
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only Bifröst installation inventory (S-001).")
    parser.add_argument("--root", type=Path,
                        default=Path(__file__).resolve().parent.parent,
                        help="bifrost-viewer checkout (default: this repo)")
    parser.add_argument("--pretty", action="store_true",
                        help="indent the JSON output")
    args = parser.parse_args(argv)
    inventory = collect_all(args.root)
    json.dump(inventory, sys.stdout, indent=2 if args.pretty else None)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
