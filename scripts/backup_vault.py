"""Backup manifest / verify library and restore vault for Bifröst.

Roadmap slice S-002 (Phase 1 — Backups and restore vault; roadmap §7).

The library provides:

* dated, collision-resistant vault names (roadmap §7.2);
* a JSON manifest plus a ``SHA256SUMS.txt`` covering every artifact;
* vault creation: a consistent ``pg_dump`` (custom format) of the
  knowledge database, the current graph-generation payloads, and a
  config-presence manifest (secret-bearing files are recorded as
  path + size + mtime + SHA-256 only — never copied in clear);
* verification by re-hashing every artifact against the manifest;
* a restore *preview* (read-only: what a restore would do, expected
  counts, incompatibilities) and a scratch restore *rehearsal* that
  restores into a brand-new throwaway database, compares row counts
  against the manifest, and drops the scratch database again.

Invariants:

* The live database is never a restore target. Scratch database names
  must match ``bifrost_scratch_*`` and are validated before any DDL.
* No secret value is ever printed, logged, or written into a vault:
  the database URL is passed to the pg tools as a single argument and
  is scrubbed from every error string.
* The backup destination is discovered, never assumed: the parent
  directory comes from ``BIFROST_BACKUP_ROOT`` when set, else from
  a mounted external drive carrying the ``bifrost-backups`` marker
  directory (the Jarl's dedicated backup drive, preferred
  automatically when connected), else ``~/ai`` on the internal
  NVMe; free space is checked before a dump starts. Discovery
  never raises: a missing or ambiguous drive falls back to the
  internal home and never fails a backup run.

CLI::

    uv run --frozen python scripts/backup_vault.py create [--root PATH]
    uv run --frozen python scripts/backup_vault.py verify VAULT_DIR
    uv run --frozen python scripts/backup_vault.py preview VAULT_DIR
    uv run --frozen python scripts/backup_vault.py rehearse VAULT_DIR
    uv run --frozen python scripts/backup_vault.py list [--root PATH]
    uv run --frozen python scripts/backup_vault.py freshness [--root PATH]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

MANIFEST_NAME = "MANIFEST.json"
CHECKSUMS_NAME = "SHA256SUMS.txt"
REHEARSAL_NAME = "RESTORE_REHEARSAL.json"
VERIFY_NAME = "VERIFY.json"
CONFIG_MANIFEST_NAME = "CONFIG_MANIFEST.tsv"
FORMAT_VERSION = 1
SCRATCH_DB_RE = re.compile(r"^bifrost_scratch_[a-z0-9_]+$")
VAULT_PREFIX = "bifrost-vault-"
# Files whose *contents* are secret-bearing: presence + hash only.
SECRET_BEARING_GLOBS = (".env", "ingest/.env")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _scrub(text: str, secret_values: list[str]) -> str:
    out = text
    for value in secret_values:
        if value and len(value) >= 4:
            out = out.replace(value, "<redacted>")
    return out[:500]


def _run(argv: list[str], *, timeout: float = 3600.0,
         secret_values: list[str] | None = None) -> tuple[int, str, str]:
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    secrets_list = secret_values or []
    return (proc.returncode,
            _scrub(proc.stdout, secrets_list),
            _scrub(proc.stderr, secrets_list))


def dated_stamp(when: datetime | None = None) -> str:
    """Timezone-offset-aware stamp, e.g. 2026-11-30T032600-0500."""
    when = when or datetime.now().astimezone()
    return when.strftime("%Y-%m-%dT%H%M%S%z")


def new_vault_name(when: datetime | None = None) -> str:
    when = when or datetime.now().astimezone()
    return f"{VAULT_PREFIX}{dated_stamp(when)}-{secrets.token_hex(3)}"


def dated_artifact_name(kind: str, when: datetime | None = None) -> str:
    """Roadmap §7.2 style name: Bifrost_full_<stamp>_<short-id>.dump."""
    when = when or datetime.now().astimezone()
    return f"{kind}_{dated_stamp(when)}_{secrets.token_hex(3)}"


EXTERNAL_MARKER_DIR = "bifrost-backups"


def _media_roots() -> list[Path]:
    """Standard per-user removable-media mount roots (Linux)."""
    user = os.environ.get("USER") or Path.home().name
    return [Path("/media") / user, Path("/run/media") / user]


def _external_backup_candidates(
        media_roots: list[Path] | None = None) -> list[Path]:
    """Mounted external drives carrying the bifrost-backups marker.

    A candidate is a first-level entry of a removable-media mount
    root that is itself a mount point and holds a writable
    ``bifrost-backups`` directory. Probing is defensive: any error
    simply drops the candidate — discovery must never fail a run.
    """
    candidates: list[Path] = []
    roots = media_roots if media_roots is not None else _media_roots()
    for media_root in roots:
        try:
            entries = sorted(media_root.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if not entry.is_dir() or not os.path.ismount(entry):
                    continue
                marked = entry / EXTERNAL_MARKER_DIR
                if marked.is_dir() and os.access(marked, os.W_OK):
                    candidates.append(marked)
            except OSError:
                continue
    return candidates


def default_backup_root() -> Path:
    """Discover the vault parent directory, never assume it.

    Order: ``BIFROST_BACKUP_ROOT`` (explicit configuration) -> the
    single marked external backup drive when one is mounted ->
    ``~/ai`` on the internal NVMe. Zero or ambiguous (2+) external
    candidates fall back to the internal home; a missing drive
    never fails a backup run.
    """
    configured = os.environ.get("BIFROST_BACKUP_ROOT")
    if configured:
        return Path(configured).expanduser()
    external = external_backup_root()
    if external is not None:
        return external
    return Path.home() / "ai"


def external_backup_root() -> Path | None:
    """The single marked external backup drive's vault root.

    Returns None when no drive is mounted with the marker, or when
    the discovery is ambiguous (2+ marked drives) — callers fall
    back to their internal home rather than guess.
    """
    candidates = _external_backup_candidates()
    return candidates[0] if len(candidates) == 1 else None


def load_db_url(repo_root: Path) -> str | None:
    """VIEWER_DB_URL from the environment or the repo .env (never printed)."""
    url = os.environ.get("VIEWER_DB_URL")
    if url:
        return url
    env_file = repo_root / ".env"
    try:
        for line in env_file.read_text().splitlines():
            if line.startswith("VIEWER_DB_URL="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return None


def _url_secret_parts(url: str) -> list[str]:
    parsed = urlparse(url)
    parts = [url]
    if parsed.password:
        parts.append(parsed.password)
    return parts




# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------

def build_manifest(vault_dir: Path, *, scope: str,
                   facts: dict[str, Any]) -> dict[str, Any]:
    """Hash every artifact in *vault_dir* (except the manifest files)."""
    artifacts = []
    for path in sorted(vault_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(vault_dir).as_posix()
        if rel in (MANIFEST_NAME, CHECKSUMS_NAME, VERIFY_NAME):
            continue
        artifacts.append({
            "path": rel,
            "size_bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        })
    return {
        "format_version": FORMAT_VERSION,
        "kind": "bifrost-second-brain-vault",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scope": scope,
        "facts": facts,
        "artifacts": artifacts,
    }


def write_manifest(vault_dir: Path, manifest: dict[str, Any]) -> None:
    (vault_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    lines = [f"{a['sha256']}  {a['path']}" for a in manifest["artifacts"]]
    (vault_dir / CHECKSUMS_NAME).write_text("\n".join(lines) + "\n")


def read_manifest(vault_dir: Path) -> dict[str, Any]:
    return json.loads((vault_dir / MANIFEST_NAME).read_text())


def verify_vault(vault_dir: Path) -> dict[str, Any]:
    """Re-hash every artifact; report ok / missing / corrupted / extra."""
    manifest = read_manifest(vault_dir)
    checked, problems = 0, []
    listed = set()
    for artifact in manifest.get("artifacts", []):
        rel = artifact["path"]
        listed.add(rel)
        path = vault_dir / rel
        if not path.is_file():
            problems.append({"path": rel, "problem": "missing"})
            continue
        if path.stat().st_size != artifact["size_bytes"]:
            problems.append({"path": rel, "problem": "size_mismatch"})
            continue
        if sha256_file(path) != artifact["sha256"]:
            problems.append({"path": rel, "problem": "checksum_mismatch"})
            continue
        checked += 1
    for path in sorted(vault_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(vault_dir).as_posix()
            if rel not in listed and rel not in (MANIFEST_NAME, CHECKSUMS_NAME,
                                                 VERIFY_NAME):
                problems.append({"path": rel, "problem": "unlisted"})
    return {
        "vault": str(vault_dir),
        "ok": not problems,
        "checked": checked,
        "problems": problems,
        "manifest_created_at": manifest.get("created_at"),
        "scope": manifest.get("scope"),
    }


def list_vaults(root: Path) -> list[dict[str, Any]]:
    out = []
    if not root.is_dir():
        return out
    for path in sorted(root.glob(VAULT_PREFIX + "*")):
        if path.is_dir() and (path / MANIFEST_NAME).is_file():
            try:
                manifest = read_manifest(path)
            except (OSError, ValueError):
                continue
            facts = manifest.get("facts", {})
            out.append({
                "name": path.name,
                "path": str(path),
                "created_at": manifest.get("created_at"),
                "scope": manifest.get("scope"),
                "artifacts": len(manifest.get("artifacts", [])),
                "documents": facts.get("documents"),
                "chunks": facts.get("chunks"),
                "rehearsal": facts.get("rehearsal"),
            })
    return out


# ---------------------------------------------------------------------------
# verify records + freshness self-report (hardening slice H8)
# ---------------------------------------------------------------------------
# Before H8 nothing persisted a hash-verify result: verify_vault computed
# one and every caller dropped it (create_vault checked it in memory only).
# The only verification evidence on disk was the restore *rehearsal*
# (RESTORE_REHEARSAL.json + manifest facts.rehearsal). record_verify now
# persists a verify summary as VERIFY.json inside the vault; VERIFY.json is
# vault metadata (excluded from the manifest and from verify's unlisted
# check, like MANIFEST.json itself), so recording one never invalidates a
# vault. verify_vault itself stays pure/read-only.

#: A vault whose newest instance is older than this is loudly STALE.
#: Justification: a vault is a full ~650 MB dump + graph payloads; the
#: expansion created them ad hoc, and a weekly cadence is the loosest
#: interval at which a silently-ageing vault is still caught while the
#: loss window stays at one week of second-brain growth.
STALE_AFTER_DAYS = 7


def record_verify(vault_dir: Path) -> dict[str, Any]:
    """Run verify_vault and persist the summary as VERIFY.json in the vault."""
    result = verify_vault(vault_dir)
    record = {
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "ok": result["ok"],
        "checked": result["checked"],
        "problems": result["problems"],
    }
    (vault_dir / VERIFY_NAME).write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n")
    return {**result, "verified_at": record["verified_at"],
            "recorded_to": str(vault_dir / VERIFY_NAME)}


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _verify_evidence(vault_dir: Path,
                     manifest: dict[str, Any]) -> dict[str, Any]:
    """Last verification evidence recorded *in the vault itself*.

    Preference: VERIFY.json (hash verify, H8+), then the restore rehearsal
    recorded in the manifest facts / RESTORE_REHEARSAL.json (a rehearsal is
    strictly stronger than a hash verify: restore + row-count comparison).
    With neither, the state is honestly ``not_recorded``.
    """
    verify_file = vault_dir / VERIFY_NAME
    if verify_file.is_file():
        try:
            record = json.loads(verify_file.read_text())
            return {"state": "recorded", "source": VERIFY_NAME,
                    "ok": record.get("ok"),
                    "checked": record.get("checked"),
                    "problems": len(record.get("problems", [])),
                    "at": record.get("verified_at")}
        except (OSError, ValueError):
            pass
    rehearsal = (manifest.get("facts") or {}).get("rehearsal")
    if isinstance(rehearsal, dict) and rehearsal.get("at"):
        return {"state": "recorded", "source": "rehearsal",
                "ok": rehearsal.get("ok"), "checked": None,
                "problems": None, "at": rehearsal.get("at")}
    rehearsal_file = vault_dir / REHEARSAL_NAME
    if rehearsal_file.is_file():
        try:
            record = json.loads(rehearsal_file.read_text())
            return {"state": "recorded", "source": "rehearsal",
                    "ok": record.get("ok"), "checked": None,
                    "problems": None, "at": record.get("restored_at")}
        except (OSError, ValueError):
            pass
    return {"state": "not_recorded", "source": None, "ok": None,
            "checked": None, "problems": None, "at": None}


def vault_freshness(vault_dir: Path, *, now: datetime,
                    stale_after_days: float = STALE_AFTER_DAYS) -> dict[str, Any]:
    """Freshness facts for one vault, read from its manifest only."""
    manifest = read_manifest(vault_dir)
    created = _parse_iso(manifest.get("created_at"))
    age_seconds = (now - created).total_seconds() if created else None
    verify = _verify_evidence(vault_dir, manifest)
    reasons: list[str] = []
    if created is None:
        reasons.append("manifest has no parseable created_at")
    elif age_seconds is not None and age_seconds > stale_after_days * 86400:
        reasons.append(
            f"age {age_seconds / 86400:.1f} days exceeds the "
            f"{stale_after_days:g}-day threshold")
    if verify["state"] == "not_recorded":
        reasons.append("verify state: not recorded (no VERIFY.json, "
                       "no restore rehearsal on record)")
    elif verify["ok"] is False:
        reasons.append(f"last recorded verification FAILED "
                       f"(source: {verify['source']})")
    return {
        "name": vault_dir.name,
        "path": str(vault_dir),
        "created_at": manifest.get("created_at"),
        "age_seconds": (round(age_seconds, 1)
                        if age_seconds is not None else None),
        "age_days": (round(age_seconds / 86400, 3)
                     if age_seconds is not None else None),
        "scope": manifest.get("scope"),
        "artifacts": len(manifest.get("artifacts", [])),
        "verify": verify,
        "stale": bool(reasons),
        "stale_reasons": reasons,
    }


def backup_freshness(root: Path | None = None, *,
                     now: datetime | None = None,
                     stale_after_days: float = STALE_AFTER_DAYS
                     ) -> dict[str, Any]:
    """Backup freshness self-report over every vault under *root*.

    Detection only (hardening H8): this never creates or verifies a vault;
    it reads manifests and recorded verify evidence. Status is one of
    ``NO_VAULTS`` (nothing to protect us — loudly stale), ``STALE`` (the
    newest vault breaches a rule) or ``OK``.
    """
    root = root or default_backup_root()
    now = now or datetime.now(timezone.utc)
    vaults: list[dict[str, Any]] = []
    if root.is_dir():
        for path in sorted(root.glob(VAULT_PREFIX + "*")):
            if path.is_dir() and (path / MANIFEST_NAME).is_file():
                try:
                    vaults.append(vault_freshness(
                        path, now=now, stale_after_days=stale_after_days))
                except (OSError, ValueError):
                    continue
    vaults.sort(key=lambda v: v["created_at"] or "")
    newest = vaults[-1] if vaults else None
    if newest is None:
        status, stale, reasons = "NO_VAULTS", True, [
            f"no vaults found under {root}"]
    elif newest["stale"]:
        status, stale = "STALE", True
        reasons = [f"newest vault {newest['name']}: {r}"
                   for r in newest["stale_reasons"]]
    else:
        status, stale, reasons = "OK", False, []
    return {
        "root": str(root),
        "checked_at": now.isoformat(),
        "stale_after_days": stale_after_days,
        "status": status,
        "stale": stale,
        "stale_reasons": reasons,
        "vault_count": len(vaults),
        "newest": newest,
        "vaults": vaults,
    }


# ---------------------------------------------------------------------------
# database facts + dump/restore (pg tools; the URL is never printed)
# ---------------------------------------------------------------------------

COUNT_TABLES = ("documents", "chunks", "skein_entities", "skein_relations",
                "skein_entity_chunks")


def database_facts(db_url: str, dbname: str | None = None) -> dict[str, Any]:
    """Read-only facts: server version, DB size, table counts, fingerprint."""
    import psycopg
    facts: dict[str, Any] = {}
    overrides = {"dbname": dbname} if dbname else {}
    with psycopg.connect(db_url,
                         options="-c default_transaction_read_only=on "
                                 "-c statement_timeout=120000",
                         connect_timeout=15, **overrides) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version()")
            facts["postgres_version"] = cur.fetchone()[0]
            cur.execute("SELECT pg_database_size(current_database())")
            facts["database_size_bytes"] = cur.fetchone()[0]
            cur.execute("SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema='public'")
            tables = {row[0] for row in cur.fetchall()}
            for table in COUNT_TABLES:
                if table in tables:
                    cur.execute(f"SELECT count(*) FROM {table}")
                    facts[table] = cur.fetchone()[0]
            if "documents" in tables:
                facts["documents"] = facts.get("documents")
            facts["tables"] = sorted(tables)
    return facts


def _graph_artifacts(repo_root: Path) -> list[Path]:
    """Current graph-generation payloads + their build-status twins."""
    cache = repo_root / ".cache"
    out: list[Path] = []
    if not cache.is_dir():
        return out
    graphs = sorted(cache.glob("graph_*.json")) + sorted(cache.glob("skein_graph_*.json"))
    for graph in graphs:
        out.append(graph)
        fingerprint = graph.stem.removeprefix("graph_").removeprefix("skein_graph_")
        status = cache / f"build_status_{fingerprint}.json"
        if status.is_file():
            out.append(status)
        skein_status = cache / f"skein_build_status_{fingerprint}.json"
        if skein_status.is_file():
            out.append(skein_status)
    return out


def _config_presence_rows(repo_root: Path) -> list[str]:
    rows = ["path\tsize_bytes\tmtime\tsha256"]
    candidates: list[Path] = [repo_root / rel for rel in SECRET_BEARING_GLOBS]
    # The live security *state* (credentials, keys) lives outside the repo:
    # VIEWER_SECURITY_DIR or $XDG_STATE_HOME/bifrost (viewer.py SECURITY_DIR).
    # The repo's security/ package is source code in Git, not state.
    state_home = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    state = Path(os.environ.get("VIEWER_SECURITY_DIR", str(state_home / "bifrost")))
    for extra in (state,):
        if extra.is_dir():
            candidates.extend(sorted(p for p in extra.rglob("*") if p.is_file()))
        elif extra.is_file():
            candidates.append(extra)
    seen = set()
    for path in candidates:
        if not path.is_file() or path in seen:
            continue
        seen.add(path)
        st = path.stat()
        rel = (path.relative_to(repo_root).as_posix()
               if path.is_relative_to(repo_root) else path.as_posix())
        mtime = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()
        rows.append(f"{rel}\t{st.st_size}\t{mtime}\t{sha256_file(path)}")
    return rows


def create_vault(repo_root: Path, backup_root: Path | None = None,
                 *, when: datetime | None = None) -> dict[str, Any]:
    """Create a verified vault: pg_dump + graph generations + config rows."""
    backup_root = backup_root or default_backup_root()
    db_url = load_db_url(repo_root)
    if not db_url:
        raise RuntimeError("VIEWER_DB_URL not configured; cannot dump")
    secret_values = _url_secret_parts(db_url)
    facts = database_facts(db_url)
    dump_size_estimate = int(facts.get("database_size_bytes") or 0)
    free = shutil.disk_usage(backup_root if backup_root.exists() else Path.home()).free
    if free < dump_size_estimate * 2 + (1 << 30):
        raise RuntimeError(
            f"insufficient free space at backup root: {free} bytes free, "
            f"database is {dump_size_estimate} bytes")
    vault_dir = backup_root / new_vault_name(when)
    vault_dir.mkdir(parents=True)
    dump_name = dated_artifact_name("Bifrost_full", when) + ".dump"
    dump_path = vault_dir / dump_name
    code, _out, err = _run(
        ["pg_dump", "-Fc", "-f", str(dump_path), db_url],
        secret_values=secret_values)
    if code != 0:
        raise RuntimeError(f"pg_dump failed (exit {code}): {err.strip()}")
    graphs_dir = vault_dir / "graph-generations"
    copied = []
    for graph in _graph_artifacts(repo_root):
        graphs_dir.mkdir(exist_ok=True)
        shutil.copy2(graph, graphs_dir / graph.name)
        copied.append(graph.name)
    facts["graph_artifacts"] = copied
    # The source generation is the viewer graph generation actually copied
    # into this vault (never a lexicographic guess over status files).
    for name in copied:
        if name.startswith("graph_") and name.endswith(".json"):
            facts["source_generation_fingerprint"] = name.removeprefix("graph_").removesuffix(".json")
    (vault_dir / CONFIG_MANIFEST_NAME).write_text(
        "\n".join(_config_presence_rows(repo_root)) + "\n")
    manifest = build_manifest(
        vault_dir, scope="full: knowledge DB dump + graph generations + "
        "config-presence manifest (hash-only)", facts=facts)
    write_manifest(vault_dir, manifest)
    verification = verify_vault(vault_dir)
    if not verification["ok"]:
        raise RuntimeError(f"fresh vault failed verification: {verification['problems']}")
    record_verify(vault_dir)  # H8: a vault is born with its verify on record
    return {"vault": str(vault_dir), "name": vault_dir.name,
            "manifest": manifest, "verification": verification}


# ---------------------------------------------------------------------------
# restore preview + scratch rehearsal
# ---------------------------------------------------------------------------

def restore_preview(vault_dir: Path) -> dict[str, Any]:
    """Read-only preview: what restoring this vault would involve."""
    manifest = read_manifest(vault_dir)
    verification = verify_vault(vault_dir)
    dump = next((a for a in manifest["artifacts"] if a["path"].endswith(".dump")), None)
    toc_entries = None
    if dump:
        # pg_restore -l output carries no secrets (archive metadata only),
        # so read it directly: _run truncates stdout for secret scrubbing.
        proc = subprocess.run(["pg_restore", "-l", str(vault_dir / dump["path"])],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode == 0:
            toc_entries = sum(1 for line in proc.stdout.splitlines()
                              if line and not line.startswith(";"))
    facts = manifest.get("facts", {})
    return {
        "vault": str(vault_dir),
        "created_at": manifest.get("created_at"),
        "scope": manifest.get("scope"),
        "verification_ok": verification["ok"],
        "verification_problems": verification["problems"],
        "dump_artifact": dump,
        "dump_toc_entries": toc_entries,
        "expected_counts": {t: facts[t] for t in COUNT_TABLES if t in facts},
        "target": "a NEW scratch database (bifrost_scratch_*); the live "
                  "database is never overwritten by this tooling",
        "live_switch": "requires a second explicit owner confirmation "
                       "and a pre-restore backup (roadmap §7.5 step 6)",
    }


def scratch_restore_rehearsal(vault_dir: Path, db_url: str,
                              *, keep: bool = False) -> dict[str, Any]:
    """Restore the vault dump into a scratch DB; compare counts; drop it."""
    import psycopg
    manifest = read_manifest(vault_dir)
    dump = next((a for a in manifest["artifacts"] if a["path"].endswith(".dump")), None)
    if not dump:
        raise RuntimeError("vault has no .dump artifact")
    scratch = "bifrost_scratch_" + secrets.token_hex(4)
    if not SCRATCH_DB_RE.match(scratch):
        raise RuntimeError("internal: scratch name failed validation")
    from psycopg.conninfo import make_conninfo
    secret_values = _url_secret_parts(db_url)
    created = False
    try:
        with psycopg.connect(db_url, dbname="postgres", autocommit=True,
                             connect_timeout=15) as conn:
            with conn.cursor() as cur:
                cur.execute(f'CREATE DATABASE "{scratch}"')
        created = True
        scratch_conninfo = make_conninfo(db_url, dbname=scratch)
        secret_values = secret_values + _url_secret_parts(scratch_conninfo)
        code, _out, err = _run(
            ["pg_restore", "--no-owner", "-d", scratch_conninfo,
             str(vault_dir / dump["path"])],
            secret_values=secret_values)
        if code != 0:
            raise RuntimeError(f"pg_restore failed (exit {code}): {err.strip()}")
        restored = database_facts(db_url, dbname=scratch)
        facts = manifest.get("facts", {})
        comparison = {}
        for table in COUNT_TABLES:
            if table in facts:
                comparison[table] = {
                    "expected": facts[table],
                    "restored": restored.get(table),
                    "match": restored.get(table) == facts[table],
                }
        ok = all(row["match"] for row in comparison.values()) and bool(comparison)
        evidence = {
            "vault": str(vault_dir),
            "scratch_database": scratch,
            "restored_at": datetime.now(timezone.utc).isoformat(),
            "comparison": comparison,
            "ok": ok,
            "scratch_dropped": not keep,
        }
        (vault_dir / REHEARSAL_NAME).write_text(
            json.dumps(evidence, indent=2, sort_keys=True) + "\n")
        manifest = build_manifest(vault_dir, scope=manifest.get("scope", ""),
                                  facts={**facts, "rehearsal": {
                                      "ok": ok, "at": evidence["restored_at"],
                                      "comparison": comparison}})
        write_manifest(vault_dir, manifest)
        return evidence
    finally:
        if created and not keep:
            with psycopg.connect(db_url, dbname="postgres", autocommit=True,
                                 connect_timeout=15) as conn:
                with conn.cursor() as cur:
                    cur.execute(f'DROP DATABASE IF EXISTS "{scratch}"')


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create")
    create.add_argument("--root", type=Path, default=None)
    create.add_argument("--repo", type=Path,
                        default=Path(__file__).resolve().parent.parent)
    for name in ("verify", "preview", "rehearse"):
        cmd = sub.add_parser(name)
        cmd.add_argument("vault", type=Path)
        cmd.add_argument("--repo", type=Path,
                         default=Path(__file__).resolve().parent.parent)
    listing = sub.add_parser("list")
    listing.add_argument("--root", type=Path, default=None)
    freshness = sub.add_parser("freshness")
    freshness.add_argument("--root", type=Path, default=None)
    freshness.add_argument("--stale-days", type=float,
                           default=STALE_AFTER_DAYS)
    args = parser.parse_args(argv)
    if args.command == "create":
        result = create_vault(args.repo, args.root)
        print(json.dumps({"vault": result["vault"],
                          "verification": result["verification"]}, indent=2))
    elif args.command == "verify":
        # H8: an explicit verify leaves its result on record in the vault.
        print(json.dumps(record_verify(args.vault), indent=2))
    elif args.command == "preview":
        print(json.dumps(restore_preview(args.vault), indent=2))
    elif args.command == "rehearse":
        db_url = load_db_url(args.repo)
        if not db_url:
            print("VIEWER_DB_URL not configured", file=sys.stderr)
            return 2
        evidence = scratch_restore_rehearsal(args.vault, db_url)
        print(json.dumps(evidence, indent=2))
        return 0 if evidence["ok"] else 1
    elif args.command == "list":
        print(json.dumps(list_vaults(args.root or default_backup_root()), indent=2))
    elif args.command == "freshness":
        report = backup_freshness(args.root or default_backup_root(),
                                  stale_after_days=args.stale_days)
        print(json.dumps(report, indent=2))
        return 1 if report["stale"] else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
