"""Tests for hardening slice H8 — backup freshness self-report.

DB-free, tmp-dir only: synthetic vaults are built with backup_vault's own
manifest helpers. Covered: a fresh verified vault is not stale and its
fields are right; a backdated vault is STALE; a vault with no verify
record is flagged 'not recorded' and (by the H8 rule) makes the report
STALE when it is the newest; no vaults at all is a clear NO_VAULTS state,
not a crash; record_verify persists VERIFY.json without invalidating the
vault; the inventory carries a backups section beside services.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "backup_vault", REPO / "scripts" / "backup_vault.py")
bv = importlib.util.module_from_spec(SPEC)
sys.modules["backup_vault"] = bv
SPEC.loader.exec_module(bv)

sys.path.insert(0, str(REPO / "scripts"))
import inventory  # noqa: E402

NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)


def _make_vault(root: Path, *, created_at: datetime,
                name: str | None = None) -> Path:
    vault = root / (name or bv.new_vault_name(created_at))
    vault.mkdir(parents=True)
    (vault / "Bifrost_full_test.dump").write_bytes(b"PGDMP fake" * 32)
    manifest = bv.build_manifest(vault, scope="test",
                                 facts={"documents": 3, "chunks": 9})
    manifest["created_at"] = created_at.isoformat()
    bv.write_manifest(vault, manifest)
    return vault


def test_fresh_verified_vault_is_not_stale(tmp_path):
    vault = _make_vault(tmp_path, created_at=NOW - timedelta(hours=2))
    bv.record_verify(vault)
    report = bv.backup_freshness(tmp_path, now=NOW)
    assert report["status"] == "OK"
    assert report["stale"] is False
    assert report["stale_after_days"] == bv.STALE_AFTER_DAYS == 7
    newest = report["newest"]
    assert newest["name"] == vault.name
    assert newest["created_at"] == (NOW - timedelta(hours=2)).isoformat()
    assert newest["age_seconds"] == 7200.0
    assert newest["verify"]["state"] == "recorded"
    assert newest["verify"]["source"] == "VERIFY.json"
    assert newest["verify"]["ok"] is True
    assert newest["verify"]["checked"] == 1


def test_old_vault_is_stale(tmp_path):
    _make_vault(tmp_path, created_at=NOW - timedelta(days=30))
    report = bv.backup_freshness(tmp_path, now=NOW)
    assert report["status"] == "STALE"
    assert report["stale"] is True
    assert any("30.0 days" in r and "7-day threshold" in r
               for r in report["stale_reasons"])


def test_unverified_vault_is_flagged_not_recorded_and_stale(tmp_path):
    _make_vault(tmp_path, created_at=NOW - timedelta(hours=1))
    report = bv.backup_freshness(tmp_path, now=NOW)
    newest = report["newest"]
    assert newest["verify"]["state"] == "not_recorded"
    assert newest["verify"]["ok"] is None
    # H8 rule: the newest vault carrying no verification evidence at all
    # is STALE even when it is young — an unverified backup is unproven.
    assert report["status"] == "STALE"
    assert any("not recorded" in r for r in report["stale_reasons"])


def test_rehearsal_counts_as_recorded_evidence(tmp_path):
    vault = _make_vault(tmp_path, created_at=NOW - timedelta(hours=3))
    manifest = bv.read_manifest(vault)
    manifest["facts"]["rehearsal"] = {
        "ok": True, "at": (NOW - timedelta(hours=3)).isoformat()}
    bv.write_manifest(vault, manifest)
    report = bv.backup_freshness(tmp_path, now=NOW)
    assert report["status"] == "OK"
    assert report["newest"]["verify"]["source"] == "rehearsal"
    assert report["newest"]["verify"]["ok"] is True


def test_no_vaults_is_a_clear_state_not_a_crash(tmp_path):
    report = bv.backup_freshness(tmp_path, now=NOW)
    assert report["status"] == "NO_VAULTS"
    assert report["stale"] is True
    assert report["vault_count"] == 0
    assert report["newest"] is None
    missing = bv.backup_freshness(tmp_path / "does-not-exist", now=NOW)
    assert missing["status"] == "NO_VAULTS"


def test_record_verify_does_not_invalidate_the_vault(tmp_path):
    vault = _make_vault(tmp_path, created_at=NOW - timedelta(hours=1))
    result = bv.record_verify(vault)
    assert result["ok"] is True and result["checked"] == 1
    record = json.loads((vault / bv.VERIFY_NAME).read_text())
    assert record["ok"] is True and "verified_at" in record
    # VERIFY.json is metadata: a later verify must not flag it unlisted.
    assert bv.verify_vault(vault)["ok"] is True


def test_failed_verify_on_record_is_stale(tmp_path):
    vault = _make_vault(tmp_path, created_at=NOW - timedelta(hours=1))
    (vault / bv.VERIFY_NAME).write_text(json.dumps({
        "verified_at": NOW.isoformat(), "ok": False, "checked": 0,
        "problems": [{"path": "x", "problem": "missing"}]}))
    report = bv.backup_freshness(tmp_path, now=NOW)
    assert report["status"] == "STALE"
    assert any("FAILED" in r for r in report["stale_reasons"])


def test_inventory_carries_a_backups_section(tmp_path):
    root = tmp_path / "ingest-viewer"
    root.mkdir()
    vault = _make_vault(tmp_path, created_at=datetime.now(timezone.utc))
    bv.record_verify(vault)
    section = inventory.collect_backups(root)
    assert section["available"] is True
    assert section["status"] == "OK"
    assert section["newest"]["name"] == vault.name
    assert section["vault_count"] == 1
