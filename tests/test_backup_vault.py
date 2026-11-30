"""Tests for the S-002 backup manifest/verify library (scripts/backup_vault.py).

Pure-library tests run anywhere; the vault-creation and scratch-rehearsal
tests use a throwaway PostgreSQL database when VIEWER_DB_URL points at a
reachable server, and skip otherwise. No test ever touches the live
knowledge database as a restore target: restores go to bifrost_scratch_*
databases only, and the scratch-name validator is itself under test.
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "backup_vault", REPO / "scripts" / "backup_vault.py")
bv = importlib.util.module_from_spec(SPEC)
sys.modules["backup_vault"] = bv
SPEC.loader.exec_module(bv)


def _make_vault(tmp_path: Path) -> Path:
    vault = tmp_path / bv.new_vault_name()
    vault.mkdir()
    (vault / "Bifrost_full_test.dump").write_bytes(b"PGDMP fake dump bytes" * 64)
    graphs = vault / "graph-generations"
    graphs.mkdir()
    (graphs / "graph_v3_1_1.json").write_text('{"nodes": [], "links": []}')
    (vault / bv.CONFIG_MANIFEST_NAME).write_text(
        "path\tsize_bytes\tmtime\tsha256\n.env\t10\t2026-01-01\tabc\n")
    manifest = bv.build_manifest(vault, scope="test", facts={"documents": 3, "chunks": 9})
    bv.write_manifest(vault, manifest)
    return vault


def test_vault_name_is_dated_and_collision_resistant():
    name = bv.new_vault_name(datetime(2026, 11, 30, 3, 26, 0,
                                      tzinfo=timezone.utc))
    assert name.startswith("bifrost-vault-2026-11-30T032600+0000-")
    assert bv.new_vault_name() != bv.new_vault_name()


def test_dated_artifact_name_matches_roadmap_pattern():
    name = bv.dated_artifact_name(
        "Bifrost_full", datetime(2026, 11, 4, 2, 26, 0, tzinfo=timezone.utc))
    assert re.match(r"^Bifrost_full_2026-11-04T022600\+0000_[0-9a-f]{6}$", name)


def test_manifest_roundtrip_and_verify_ok(tmp_path):
    vault = _make_vault(tmp_path)
    result = bv.verify_vault(vault)
    assert result["ok"] is True
    assert result["checked"] == 3
    sums = (vault / bv.CHECKSUMS_NAME).read_text().splitlines()
    assert len(sums) == 3 and all(len(line.split()[0]) == 64 for line in sums)


def test_verify_detects_corruption(tmp_path):
    vault = _make_vault(tmp_path)
    target = vault / "graph-generations" / "graph_v3_1_1.json"
    target.write_text(target.read_text() + "tampered")
    result = bv.verify_vault(vault)
    assert result["ok"] is False
    assert any(p["problem"] == "size_mismatch" for p in result["problems"])


def test_verify_detects_missing_and_unlisted(tmp_path):
    vault = _make_vault(tmp_path)
    (vault / "Bifrost_full_test.dump").unlink()
    (vault / "stray.bin").write_bytes(b"x")
    result = bv.verify_vault(vault)
    problems = {p["problem"] for p in result["problems"]}
    assert "missing" in problems and "unlisted" in problems


def test_restore_preview_is_read_only_and_truthful(tmp_path):
    vault = _make_vault(tmp_path)
    before = sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*"))
    preview = bv.restore_preview(vault)
    after = sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*"))
    assert before == after
    assert preview["verification_ok"] is True
    assert preview["expected_counts"] == {"documents": 3, "chunks": 9}
    assert "never overwritten" in preview["target"]
    assert "second explicit owner confirmation" in preview["live_switch"]


def test_scratch_name_guard():
    assert bv.SCRATCH_DB_RE.match("bifrost_scratch_ab12cd34")
    for bad in ("knowledge", "bifrost_scratch_", "bifrost_scratch_X",
                "bifrost_scratch_a; DROP DATABASE knowledge"):
        assert not bv.SCRATCH_DB_RE.match(bad)


def test_list_vaults_reads_manifests(tmp_path):
    _make_vault(tmp_path)
    listed = bv.list_vaults(tmp_path)
    assert len(listed) == 1
    assert listed[0]["documents"] == 3 and listed[0]["chunks"] == 9
    assert listed[0]["artifacts"] == 3


def test_config_presence_rows_hash_only(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    secret = "hunter2-super-secret-value"
    (repo / ".env").write_text(f"VIEWER_TOKEN={secret}\n")
    rows = bv._config_presence_rows(repo)
    joined = "\n".join(rows)
    assert ".env" in joined
    assert secret not in joined
    assert len(rows[-1].split("\t")[-1]) == 64  # sha256 hex, not contents


def test_scrub_removes_url_and_password():
    url = "postgresql://user:p4ssw0rd@host:5432/knowledge"
    out = bv._scrub(f"failed: {url}", bv._url_secret_parts(url))
    assert "p4ssw0rd" not in out and url not in out


# --- live-DB tests (skip when no reachable database) ----------------------

def _live_db_url() -> str | None:
    url = bv.load_db_url(REPO)
    if not url:
        return None
    try:
        bv.database_facts(url)
    except Exception:
        return None
    return url


@pytest.mark.skipif(_live_db_url() is None, reason="no reachable knowledge DB")
def test_database_facts_counts_are_consistent():
    facts = bv.database_facts(_live_db_url())
    assert facts["documents"] > 0 and facts["chunks"] >= facts["documents"]
    assert "skein_entities" in facts  # last-good generation is in vault scope
    assert facts["database_size_bytes"] > 0


def test_config_presence_uses_state_dir_not_repo_code(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "security").mkdir(parents=True)
    (repo / "security" / "store.py").write_text("# source code, in git\n")
    state = tmp_path / "state"
    state.mkdir()
    (state / "access.sqlite3").write_bytes(b"state-bytes")
    monkeypatch.setenv("VIEWER_SECURITY_DIR", str(state))
    rows = bv._config_presence_rows(repo)
    joined = "\n".join(rows)
    assert "access.sqlite3" in joined
    assert "security/store.py" not in joined


# --- GUI preview surface (viewer endpoints over the same library) ---------

def _gui_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    vault = _make_vault(tmp_path)
    monkeypatch.setenv("BIFROST_BACKUP_ROOT", str(tmp_path))
    store = viewer.get_security()
    headers = {"Authorization": "Bearer " + store.owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, vault


def test_gui_lists_vaults_and_previews_restore(tmp_path, monkeypatch):
    client, headers, vault = _gui_client(tmp_path, monkeypatch)
    assert client.get("/api/backups").status_code == 401
    listed = client.get("/api/backups", headers=headers)
    assert listed.status_code == 200
    names = [v["name"] for v in listed.json()["vaults"]]
    assert vault.name in names
    preview = client.get(f"/api/backups/{vault.name}/restore-preview", headers=headers)
    assert preview.status_code == 200
    body = preview.json()
    assert body["expected_counts"] == {"documents": 3, "chunks": 9}
    assert body["verification_ok"] is True
    verified = client.post(f"/api/backups/{vault.name}/verify", headers=headers)
    assert verified.status_code == 200 and verified.json()["ok"] is True
    assert client.get("/backups").status_code == 200


def test_gui_rejects_path_traversal_names(tmp_path, monkeypatch):
    client, headers, _vault = _gui_client(tmp_path, monkeypatch)
    bad = client.get("/api/backups/..%2F..%2Fetc/restore-preview", headers=headers)
    assert bad.status_code in (400, 404)
    missing = client.get("/api/backups/bifrost-vault-nope/restore-preview", headers=headers)
    assert missing.status_code == 404
