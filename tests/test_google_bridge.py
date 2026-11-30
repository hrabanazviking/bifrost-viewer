"""Tests for S-014 Google Drive bridge (scripts/google_bridge.py).

Headline proof (roadmap 19 S-014 verification = per-user OAuth and
pagination): the bridge runs its REAL code path against a REAL
loopback HTTP server implementing Drive v3 + the OAuth token
endpoint -- PKCE connect, token stored mode 0600, files.list
pagination exhausted across 3 pages, folder traversal that survives
a shortcut loop and a 403 folder, dry-run that downloads nothing,
and import / re-import with zero duplicates.
"""
from __future__ import annotations

import importlib.util
import json
import stat
import sys
import urllib.parse
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("google_bridge", REPO / "scripts" / "google_bridge.py")
gb = importlib.util.module_from_spec(SPEC)
sys.modules["google_bridge"] = gb
SPEC.loader.exec_module(gb)

FSPEC = importlib.util.spec_from_file_location("_google_fake", REPO / "tests" / "_google_fake.py")
fake = importlib.util.module_from_spec(FSPEC)
FSPEC.loader.exec_module(fake)


@pytest.fixture()
def server():
    httpd, state, base = fake.start_server()
    yield state, base
    httpd.shutdown()


@pytest.fixture()
def bridge(tmp_path, server, monkeypatch):
    state, base = server
    monkeypatch.setenv("BIFROST_GOOGLE_API_BASE", base)
    monkeypatch.setenv("BIFROST_GOOGLE_OAUTH_BASE", base)
    secrets_path = tmp_path / "client_secrets.json"
    secrets_path.write_text(json.dumps(fake.client_secrets_json(base)))
    b = gb.GoogleBridge(
        store=gb.GoogleStore(tmp_path / "google.sqlite3"),
        token_store=gb.TokenStore(tmp_path / "google_tokens.json"),
        client_secrets_path=secrets_path)
    yield b, state, tmp_path
    b.store.close()


def _connect(bridge):
    auth = bridge.authorization_url()
    return bridge.exchange_code("good-code", auth["state"])


def test_not_configured_without_client_secrets(tmp_path):
    b = gb.GoogleBridge(store=gb.GoogleStore(tmp_path / "g.sqlite3"),
                        token_store=gb.TokenStore(tmp_path / "t.json"),
                        client_secrets_path=tmp_path / "absent.json")
    try:
        status = b.status()
        assert status["status"] == "not_configured"
        assert status["configured"] is False
        assert "BIFROST_GOOGLE_CLIENT_SECRETS" in status["guidance"]
        assert "drive.readonly" in status["scopes"]["tradeoff"] or status["scopes"]["broad"]
        with pytest.raises(gb.GoogleError) as ei:
            b.authorization_url()
        assert ei.value.code == "not_configured"
    finally:
        b.store.close()


def test_pkce_authorization_url_shape(bridge):
    b, state, _ = bridge
    auth = b.authorization_url()
    parsed = urllib.parse.urlparse(auth["authorization_url"])
    params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
    assert params["response_type"] == "code"
    assert params["client_id"] == fake.CLIENT_ID
    assert params["code_challenge_method"] == "S256"
    assert params["state"] == auth["state"]
    verifier = b._pending[auth["state"]]["verifier"]
    assert params["code_challenge"] == gb.code_challenge_s256(verifier)
    assert params["scope"] == gb.DRIVE_FILE_SCOPE  # narrow by default
    broad = b.authorization_url(broad=True)
    bparams = {k: v[0] for k, v in urllib.parse.parse_qs(
        urllib.parse.urlparse(broad["authorization_url"]).query).items()}
    assert gb.DRIVE_READONLY_SCOPE in bparams["scope"]


def test_code_exchange_stores_token_mode_0600(bridge):
    b, state, tmp_path = bridge
    conn = _connect(b)
    assert conn["status"] == "connected"
    assert conn["label"].startswith("google-")  # pseudonymous, no email
    token_file = tmp_path / "google_tokens.json"
    assert token_file.is_file()
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    status = b.status()
    assert status["status"] == "connected"
    blob = json.dumps(status)
    assert fake.ACCESS_1 not in blob and fake.REFRESH not in blob
    assert fake.CLIENT_SECRET not in blob


def test_pagination_exhausts_all_pages(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    before = state["list_requests"]
    files = b.list_files(conn["id"], q=gb.build_q(parent="root"), page_size=10)
    assert len(files) == 27  # 25 files + folder-a + folder-secret
    assert state["list_requests"] - before == 3  # 10 + 10 + 7 over 3 pages


def test_q_filter_builder_and_server_filter(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    q = gb.build_q(name_contains="File 1", mime_type="text/plain",
                   modified_after="2025-12-31T00:00:00.000Z", parent="root")
    assert "'root' in parents" in q and "name contains 'File 1'" in q
    assert "mimeType = 'text/plain'" in q and "trashed = false" in q
    files = b.list_files(conn["id"], q=q, page_size=100)
    names = {f["name"] for f in files}
    assert names == {f"File 1{i}" for i in range(10)}  # File 10..File 19 (names are zero-padded)


def test_walk_terminates_and_marks_403_unavailable(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    walked = b.walk(conn["id"], "root")
    ids = {f["id"] for f in walked["files"]}
    assert {"doc-native", "sheet-native", "file-a1", "file-b1"} <= ids
    assert "file-secret" not in ids  # behind the 403 folder
    unavailable = {u["folder_id"] for u in walked["unavailable"]}
    assert unavailable == {"folder-secret"}
    by_id = {f["id"]: f for f in walked["files"]}
    assert by_id["file-b1"]["folder_path"] == "Folder A/Folder B"


def test_dry_run_downloads_nothing(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    preview = b.preview(conn["id"], folder_ids=["folder-a"], recursive=True)
    assert preview["dry_run"] is True
    assert preview["count"] == 4
    assert preview["total_size"] == 42 + 7  # file-a1 + file-b1; native sizes are 0
    assert state["downloads"] == 0 and state["exports"] == 0
    out = b.import_selection(conn["id"], folder_ids=["folder-a"], dry_run=True)
    assert out["dry_run"] is True
    assert state["downloads"] == 0 and state["exports"] == 0


def test_import_then_reimport_zero_duplicates(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    out = b.import_selection(conn["id"], folder_ids=["folder-a"], recursive=True)
    assert out["counts"] == {"imported": 4, "updated": 0, "unchanged": 0, "failed": 0}
    assert state["exports"] == 2  # doc-native + sheet-native
    assert state["downloads"] == 2  # file-a1 + file-b1
    imports = b.store.list_imports(conn["id"])
    assert len(imports) == 4
    doc = next(r for r in out["results"] if r["file_id"] == "doc-native")
    import hashlib
    docx_mime = gb.EXPORT_FORMATS["docx"][0]  # default export for a native Doc
    expected = f"exported {docx_mime} of Native Doc".encode()
    assert doc["content_hash"] == hashlib.sha256(expected).hexdigest()
    again = b.import_selection(conn["id"], folder_ids=["folder-a"], recursive=True)
    assert again["counts"] == {"imported": 0, "updated": 0, "unchanged": 4, "failed": 0}
    assert state["exports"] == 2 and state["downloads"] == 2  # nothing re-downloaded
    assert len(b.store.list_imports(conn["id"])) == 4  # zero duplicates


def test_changed_revision_reimports(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    b.import_selection(conn["id"], folder_ids=["folder-a"], recursive=True)
    state["contents"]["file-a1"] = b"a1 CHANGED content\n"
    state["files"]["file-a1"]["headRevisionId"] = "rev-file-a1-2"
    out = b.import_selection(conn["id"], folder_ids=["folder-a"], recursive=True)
    by_id = {r["file_id"]: r for r in out["results"]}
    assert by_id["file-a1"]["status"] == "updated"
    assert by_id["file-a1"]["revision_id"] == "rev-file-a1-2"
    assert by_id["doc-native"]["status"] == "unchanged"
    assert len(b.store.list_imports(conn["id"])) == 4


def test_export_mime_negotiation(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    doc = b.get_file(conn["id"], "doc-native")
    raw, mime = b.export_file(conn["id"], doc, format_name="text")
    assert raw == b"exported text of Native Doc" and mime == "text/plain"
    raw, mime = b.export_file(conn["id"], doc)  # default for a Doc is docx
    assert mime.endswith("wordprocessingml.document")
    sheet = b.get_file(conn["id"], "sheet-native")
    with pytest.raises(gb.GoogleError) as ei:
        b.export_file(conn["id"], sheet, format_name="docx")
    assert ei.value.code == "export_format_not_supported"
    plain = b.get_file(conn["id"], "file-a1")
    with pytest.raises(gb.GoogleError) as ei:
        b.export_file(conn["id"], plain)
    assert ei.value.code == "not_exportable"


def test_start_page_token(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    assert b.get_start_page_token(conn["id"]) == "token-123"


def test_token_refresh_on_expiry(bridge):
    b, state, tmp_path = bridge
    conn = _connect(b)
    record = json.loads((tmp_path / "google_tokens.json").read_text())
    record[conn["id"]]["expires_at"] = 0  # force expiry
    (tmp_path / "google_tokens.json").write_text(json.dumps(record))
    files = b.list_files(conn["id"], q=gb.build_q(parent="folder-b"), page_size=10)
    assert {f["id"] for f in files} >= {"file-b1"}
    assert state["refresh_grants"] == 1


def test_revoked_refresh_marks_connection_revoked(bridge):
    b, state, tmp_path = bridge
    conn = _connect(b)
    record = json.loads((tmp_path / "google_tokens.json").read_text())
    record[conn["id"]]["expires_at"] = 0
    record[conn["id"]]["refresh_token"] = "bogus-refresh-fixture"
    (tmp_path / "google_tokens.json").write_text(json.dumps(record))
    with pytest.raises(gb.GoogleError) as ei:
        b.list_files(conn["id"], q=gb.build_q(parent="root"))
    assert ei.value.code == "token_revoked"
    assert b.store.get_connection(conn["id"])["status"] == "revoked"


def test_disconnect_revokes_and_clears_token(bridge):
    b, state, tmp_path = bridge
    conn = _connect(b)
    out = b.disconnect(conn["id"])
    assert out["status"] == "disconnected" and out["revoked"] is True
    assert state["revokes"] == 1
    assert b.tokens.get(conn["id"]) is None
    with pytest.raises(gb.GoogleError) as ei:
        b.list_files(conn["id"], q=gb.build_q(parent="root"))
    assert ei.value.code == "token_revoked"


def test_no_token_values_in_any_output(bridge):
    b, state, _ = bridge
    conn = _connect(b)
    outputs = [b.status(), b.preview(conn["id"], folder_ids=["root"]),
               b.import_selection(conn["id"], file_ids=["file-00", "doc-native"])]
    blob = json.dumps(outputs)
    for secret in (fake.ACCESS_1, fake.ACCESS_2, fake.REFRESH, fake.CLIENT_SECRET):
        assert secret not in blob
