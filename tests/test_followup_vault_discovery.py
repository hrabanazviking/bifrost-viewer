"""Tests for the follow-through vault-root discovery (Task 1).

default_backup_root() order: BIFROST_BACKUP_ROOT -> the single
mounted external drive carrying the bifrost-backups marker ->
~/ai. DB-free; mount detection is faked per test.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "backup_vault", REPO / "scripts" / "backup_vault.py")
bv = importlib.util.module_from_spec(SPEC)
sys.modules["backup_vault"] = bv
SPEC.loader.exec_module(bv)


def _drive(tmp_path: Path, name: str, *, marker: bool = True) -> Path:
    drive = tmp_path / name
    drive.mkdir()
    if marker:
        (drive / bv.EXTERNAL_MARKER_DIR).mkdir()
    return drive


def _fake_ismount(mounted: set[Path]):
    return lambda p: Path(p) in mounted


def test_env_var_wins_over_external(monkeypatch, tmp_path):
    drive = _drive(tmp_path, "DRIVE")
    monkeypatch.setattr(os.path, "ismount", _fake_ismount({drive}))
    monkeypatch.setattr(bv, "_media_roots", lambda: [tmp_path])
    monkeypatch.setenv("BIFROST_BACKUP_ROOT", str(tmp_path / "cfg"))
    assert bv.default_backup_root() == tmp_path / "cfg"


def test_single_marked_drive_preferred(monkeypatch, tmp_path):
    monkeypatch.delenv("BIFROST_BACKUP_ROOT", raising=False)
    drive = _drive(tmp_path, "BACKUPDRIVE")
    monkeypatch.setattr(os.path, "ismount", _fake_ismount({drive}))
    monkeypatch.setattr(bv, "_media_roots", lambda: [tmp_path])
    assert bv.default_backup_root() == drive / bv.EXTERNAL_MARKER_DIR


def test_no_drive_falls_back_home(monkeypatch, tmp_path):
    monkeypatch.delenv("BIFROST_BACKUP_ROOT", raising=False)
    monkeypatch.setattr(bv, "_media_roots", lambda: [tmp_path / "absent"])
    assert bv.default_backup_root() == Path.home() / "ai"


def test_unmarked_or_unmounted_ignored(monkeypatch, tmp_path):
    monkeypatch.delenv("BIFROST_BACKUP_ROOT", raising=False)
    plain = _drive(tmp_path, "PLAIN", marker=False)
    unmounted = _drive(tmp_path, "NOTMOUNTED")
    monkeypatch.setattr(os.path, "ismount", _fake_ismount({plain}))
    monkeypatch.setattr(bv, "_media_roots", lambda: [tmp_path])
    assert bv._external_backup_candidates() == []
    assert bv.default_backup_root() == Path.home() / "ai"


def test_ambiguous_drives_fall_back_home(monkeypatch, tmp_path):
    monkeypatch.delenv("BIFROST_BACKUP_ROOT", raising=False)
    d1 = _drive(tmp_path, "D1")
    d2 = _drive(tmp_path, "D2")
    monkeypatch.setattr(os.path, "ismount", _fake_ismount({d1, d2}))
    monkeypatch.setattr(bv, "_media_roots", lambda: [tmp_path])
    assert len(bv._external_backup_candidates()) == 2
    assert bv.default_backup_root() == Path.home() / "ai"
