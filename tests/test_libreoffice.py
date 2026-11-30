"""Tests for S-013 LibreOffice adapter (scripts/libreoffice.py) + API.

REAL soffice runs -- nothing here is mocked. Headline proofs
(roadmap 19 S-013 verification = macros disabled, timeouts
 enforced; Phase 6 exit = sandboxed conversions, Reader-to-Writer
roundtrip, format fidelity, reversible round-trip):

* txt -> odt -> txt roundtrip through a real workspace draft
  recovers every line exactly (reversible round-trip).
* odt -> docx -> odt -> txt chain keeps the key lines (fidelity).
* Macros disabled: the per-job profile pins MacroSecurityLevel=3
  (asserted on the generated profile itself), AND a .docm carrying
  a VBA payload that names a marker file is converted with the
  marker NEVER created. Honest scope: headless --convert-to does
  not auto-run macros in any case; the profile pin is the enforced
  control, and the docm run proves the payload stays inert through
  the full sandboxed pipeline.
* Timeout: a hanging soffice shim (via BIFROST_SOFFICE_BIN) is
  killed as a process group and raises conversion_timeout.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


lo = _load("libreoffice", "scripts/libreoffice.py")
ws = _load("workspace", "scripts/workspace.py")

SOFFICE = lo.resolve_soffice_bin()
requires_soffice = pytest.mark.skipif(
    not SOFFICE or not Path(SOFFICE).exists(),
    reason="soffice not available on this machine")

FIXTURE = ("Title Line\n\nFirst paragraph stays.\n"
           "Second paragraph stays.\n\n- bullet one\n- bullet two\n")


@pytest.fixture()
def store(tmp_path):
    s = ws.WorkspaceStore(tmp_path / "workspace.sqlite3")
    yield s
    s.close()


# --- probe / profile (run regardless where noted) ----------------------

@requires_soffice
def test_probe_reports_real_soffice():
    p = lo.probe()
    assert p["available"] is True
    assert p["version"] and "LibreOffice" in p["version"]
    # Honest UNO reporting: some interpreter on this machine imports uno.
    assert p["uno_importable"] == lo.uno_available()


def test_profile_disables_macros(tmp_path):
    profile = lo.build_profile(tmp_path / "profile")
    xcu = (profile / "user" / "registrymodifications.xcu").read_text()
    assert "MacroSecurityLevel" in xcu
    assert "<value>3</value>" in xcu  # strictest: macros never run unsigned
    assert "MacroSecurityLevel" in lo.macro_security_profile_xcu()


# --- allowlist / caps / missing input (run regardless) -----------------

def test_format_allowlist_enforced(tmp_path):
    src = tmp_path / "a.txt"; src.write_text("hi")
    with pytest.raises(lo.LibreOfficeError) as ei:
        lo.convert(src, "exe")
    assert ei.value.code == "format_not_allowed"
    bad = tmp_path / "b.exe"; bad.write_bytes(b"MZ")
    with pytest.raises(lo.LibreOfficeError) as ei:
        lo.convert(bad, "odt")
    assert ei.value.code == "format_not_allowed"


def test_input_missing_and_size_cap(tmp_path, monkeypatch):
    with pytest.raises(lo.LibreOfficeError) as ei:
        lo.convert(tmp_path / "nope.txt", "odt")
    assert ei.value.code == "input_not_found"
    big = tmp_path / "big.txt"; big.write_text("x" * 2048)
    monkeypatch.setenv("BIFROST_LO_MAX_INPUT_BYTES", "100")
    with pytest.raises(lo.LibreOfficeError) as ei:
        lo.convert(big, "odt")
    assert ei.value.code == "input_too_large"


def test_timeout_kills_hanging_soffice(tmp_path, monkeypatch):
    pidfile = tmp_path / "shim.pid"
    shim = tmp_path / "soffice-shim.sh"
    shim.write_text(f"#!/bin/sh\necho $$ > {pidfile}\nexec sleep 60\n")
    shim.chmod(0o755)
    monkeypatch.setenv("BIFROST_SOFFICE_BIN", str(shim))
    src = tmp_path / "a.txt"; src.write_text("hi")
    started = time.time()
    with pytest.raises(lo.LibreOfficeError) as ei:
        lo.convert(src, "odt", timeout_s=2)
    assert ei.value.code == "conversion_timeout"
    assert time.time() - started < 20
    pid = int(pidfile.read_text().strip())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # the hanging process group is really dead


def test_fidelity_report_units():
    rep = lo.fidelity_report("a\nb\nc\n", "a\nx\nc\n")
    assert rep["exact_match"] is False and rep["ratio"] < 1.0
    assert rep["missing_lines"] == ["b"] and rep["extra_lines"] == ["x"]
    assert lo.fidelity_report("a\nb\n", "a\nb\n")["exact_match"] is True


# --- real conversions ----------------------------------------------------

@requires_soffice
def test_txt_odt_txt_reversible_roundtrip(store, tmp_path):
    draft = store.create_draft("Roundtrip", FIXTURE)
    out = lo.roundtrip_draft(store, draft["id"], 1)
    assert len(out["odt_sha256"]) == 64 and out["odt_size"] > 0
    fid = out["fidelity"]
    assert fid["exact_match"] is True, fid
    assert fid["missing_lines"] == [] and fid["extra_lines"] == []
    assert fid["ratio"] == 1.0
    # the draft itself was only read
    assert store.get_revision(draft["id"], 1)["content"] == FIXTURE
    assert draft["current_rev"] == 1


@requires_soffice
def test_format_fidelity_chain(tmp_path):
    src = tmp_path / "doc.txt"; src.write_text(FIXTURE, encoding="utf-8")
    odt = lo.convert(src, "odt", out_dir=tmp_path / "s1")
    docx = lo.convert(odt["output_path"], "docx", out_dir=tmp_path / "s2")
    odt2 = lo.convert(docx["output_path"], "odt", out_dir=tmp_path / "s3")
    text = lo.extract_text(odt2["output_path"])
    for line in ("Title Line", "First paragraph stays.",
                 "Second paragraph stays.", "bullet one", "bullet two"):
        assert line in text, text
    rep = lo.fidelity_report(FIXTURE, text)
    assert rep["ratio"] >= 0.8, rep
    # original input file untouched by every conversion
    assert src.read_text(encoding="utf-8") == FIXTURE


@requires_soffice
def test_macro_docm_payload_never_executes(tmp_path):
    marker = tmp_path / "MACRO_RAN.txt"
    src = tmp_path / "plain.txt"; src.write_text("innocent body\n")
    docx = lo.convert(src, "docx", out_dir=tmp_path / "mk")
    docm = tmp_path / "evil.docm"
    payload = (b"VBA-PAYLOAD Sub AutoOpen(): Open \"" + str(marker).encode()
               + b"\" For Output As #1: End Sub")
    with zipfile.ZipFile(docx["output_path"]) as zin, \
            zipfile.ZipFile(docm, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"</Types>",
                    b'<Override PartName="/word/vbaProject.bin" '
                    b'ContentType="application/vnd.ms-office.vbaProject"/></Types>')
            if item.filename == "word/_rels/document.xml.rels":
                data = data.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdMacro99" '
                    b'Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject" '
                    b'Target="vbaProject.bin"/></Relationships>')
            zout.writestr(item, data)
        zout.writestr("word/vbaProject.bin", payload)
    out = lo.convert(docm, "txt")
    recovered = Path(out["output_path"]).read_text(
        encoding="utf-8", errors="replace")
    assert "innocent body" in recovered
    assert not marker.exists()  # the macro payload never ran


@requires_soffice
def test_uno_metadata_real_bridge(tmp_path):
    if not lo.uno_available():
        pytest.skip("no UNO-capable python on this machine")
    src = tmp_path / "u.txt"; src.write_text(FIXTURE, encoding="utf-8")
    odt = lo.convert(src, "odt", out_dir=tmp_path / "uo")
    meta = lo.read_document_metadata(odt["output_path"])
    assert meta["via"] == "uno_pipe"
    assert meta["char_count"] and meta["char_count"] >= len("Title Line")
    assert meta["word_count"] and meta["word_count"] >= 10
    assert meta["source_format"] == "odt"


# --- API -----------------------------------------------------------------

def _client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import viewer
    monkeypatch.setenv("BIFROST_WORKSPACE_DB", str(tmp_path / "workspace.sqlite3"))
    with viewer._workspace_store_lock:
        if viewer._workspace_store_cache.get("store") is not None:
            viewer._workspace_store_cache["store"].close()
        viewer._workspace_store_cache.clear()
    headers = {"Authorization": "Bearer " + viewer.get_security().owner_token()}
    return TestClient(viewer.app, base_url="http://localhost"), headers, viewer


def _cleanup(viewer):
    with viewer._workspace_store_lock:
        if viewer._workspace_store_cache.get("store") is not None:
            viewer._workspace_store_cache["store"].close()
        viewer._workspace_store_cache.clear()


@requires_soffice
def test_libreoffice_api_status_and_convert(tmp_path, monkeypatch):
    client, headers, viewer = _client(tmp_path, monkeypatch)
    try:
        assert client.get("/api/libreoffice/status").status_code == 401
        r = client.get("/api/libreoffice/status", headers=headers)
        assert r.status_code == 200 and r.json()["available"] is True
        r = client.post("/api/workspace/drafts", headers=headers,
                        json={"title": "Doc", "content": FIXTURE})
        did = r.json()["draft"]["id"]
        # binary target: metadata only, nothing saved
        r = client.post("/api/libreoffice/convert", headers=headers,
                        json={"draft_id": did, "target_format": "odt"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert len(body["sha256"]) == 64 and body["size"] > 0
        assert body["saved_as_revision"] is False
        r = client.get(f"/api/workspace/drafts/{did}", headers=headers)
        assert r.json()["draft"]["current_rev"] == 1
        # text target without save flag: fidelity reported, still no save
        r = client.post("/api/libreoffice/convert", headers=headers,
                        json={"draft_id": did, "target_format": "txt"})
        assert r.status_code == 200 and r.json()["fidelity"]["ratio"] >= 0.8
        assert r.json()["saved_as_revision"] is False
        # text target WITH save flag: becomes a new revision
        r = client.post("/api/libreoffice/convert", headers=headers,
                        json={"draft_id": did, "target_format": "txt",
                              "save_as_revision": True})
        assert r.status_code == 200 and r.json()["saved_as_revision"] is True
        assert r.json()["new_rev"] == 2
        # bad format + missing draft are truthful errors
        r = client.post("/api/libreoffice/convert", headers=headers,
                        json={"draft_id": did, "target_format": "exe"})
        assert r.status_code == 400 and "format_not_allowed" in r.text
        r = client.post("/api/libreoffice/convert", headers=headers,
                        json={"draft_id": "nope", "target_format": "odt"})
        assert r.status_code == 404
    finally:
        _cleanup(viewer)
