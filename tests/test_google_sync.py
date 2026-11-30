"""Tests for S-015 Google export/sync (scripts/google_sync.py).

Headline proof (roadmap 19 S-015 verification = **no silent
overwrite**): against the REAL loopback fake Google server (the same
code path as production), a both-sides change produces a conflict
and the fake server's write log shows ZERO successful update calls
for that file; a stale requiredRevisionId is refused by the server
(409) and surfaces as a conflict, never as an overwrite.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gb = _load("google_bridge", REPO / "scripts" / "google_bridge.py")
gs = _load("google_sync", REPO / "scripts" / "google_sync.py")
ws = _load("workspace", REPO / "scripts" / "workspace.py")
fake = _load("_google_fake", REPO / "tests" / "_google_fake.py")


@pytest.fixture()
def server():
    httpd, state, base = fake.start_server()
    yield state, base
    httpd.shutdown()


@pytest.fixture()
def env(tmp_path, server, monkeypatch):
    state, base = server
    monkeypatch.setenv("BIFROST_GOOGLE_API_BASE", base)
    monkeypatch.setenv("BIFROST_GOOGLE_OAUTH_BASE", base)
    secrets_path = tmp_path / "client_secrets.json"
    secrets_path.write_text(json.dumps(fake.client_secrets_json(base)))
    bridge = gb.GoogleBridge(
        store=gb.GoogleStore(tmp_path / "google.sqlite3"),
        token_store=gb.TokenStore(tmp_path / "google_tokens.json"),
        client_secrets_path=secrets_path)
    workspace = ws.WorkspaceStore(tmp_path / "workspace.sqlite3")
    sync = gs.GoogleSync(bridge, workspace=workspace,
                         store=gs.SyncStore(tmp_path / "google.sqlite3"))
    yield bridge, sync, workspace, state, tmp_path
    bridge.store.close()
    sync.store.close()
    workspace.close()


def _connect(bridge):
    auth = bridge.authorization_url()
    return bridge.exchange_code("good-code", auth["state"])


def _updates(state, fid=None, result="ok"):
    return [w for w in state["writes"] if w["op"] == "update"
            and w["result"] == result and (fid is None or w["file_id"] == fid)]


def _exported(env, content="draft v1", title="Sync Doc"):
    bridge, sync, workspace, state, _tmp = env
    conn = _connect(bridge)
    draft = workspace.create_draft(title, content)
    out = sync.export_draft(conn["id"], draft["id"], folder_id="folder-a")
    assert out["status"] == "created"
    return conn, draft, out


def test_export_creates_remote_file_and_records_mapping(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    assert state["contents"][fid] == b"draft v1"
    creates = [w for w in state["writes"] if w["op"] == "create"]
    assert len(creates) == 1 and creates[0]["file_id"] == fid
    mapping = out["mapping"]
    assert mapping["provider_file_id"] == fid
    assert mapping["local_document_id"] == draft["id"]
    assert mapping["local_version_id"] == "1"
    assert mapping["remote_revision"] == state["files"][fid]["headRevisionId"]
    assert mapping["content_hash"] == hashlib.sha256(b"draft v1").hexdigest()
    assert mapping["conflict_state"] == "in_sync"
    assert mapping["direction"] == "export"
    assert "folder-a" in mapping["folder_membership"]


def test_reexport_with_no_local_change_writes_nothing(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    writes_before = len(state["writes"])
    again = sync.export_draft(conn["id"], draft["id"])
    assert again["status"] == "unchanged"
    assert len(state["writes"]) == writes_before


def test_local_only_change_skips_by_default_then_updates_once(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    workspace.add_revision(draft["id"], "draft v2", base_rev=1)
    skipped = sync.export_draft(conn["id"], draft["id"])  # default behavior
    assert skipped["status"] == "skipped"
    assert _updates(state, fid) == []
    assert state["contents"][fid] == b"draft v1"  # untouched
    updated = sync.export_draft(conn["id"], draft["id"], behavior="new_revision")
    assert updated["status"] == "updated"
    ups = _updates(state, fid)
    assert len(ups) == 1  # exactly once
    assert ups[0]["required_revision_id"] == "rev-created-1-1"  # the guard
    assert state["contents"][fid] == b"draft v2"
    mapping = sync.store.get_by_local(conn["id"], draft["id"])
    assert mapping["local_version_id"] == "2"
    assert mapping["remote_revision"] == state["files"][fid]["headRevisionId"]
    assert mapping["result"] == "updated"
    # backups of both pre-sync sides were stored
    kinds = {b["kind"] for b in sync.store.list_backups(mapping["id"])}
    assert "local_pre_sync" in kinds and "remote_pre_sync" in kinds
    again = sync.export_draft(conn["id"], draft["id"], behavior="new_revision")
    assert again["status"] == "unchanged" and len(_updates(state, fid)) == 1


def test_rename_behavior_creates_conflict_copy_instead_of_overwrite(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    workspace.add_revision(draft["id"], "draft v2", base_rev=1)
    out2 = sync.export_draft(conn["id"], draft["id"], behavior="rename")
    assert out2["status"] == "rename_copy_created"
    assert "(conflict " in out2["copy_name"]
    assert state["contents"][fid] == b"draft v1"  # original untouched
    assert state["contents"][out2["copy_file_id"]] == b"draft v2"
    assert _updates(state) == []


def test_remote_only_change_is_pulled_without_touching_local(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    fake.record_remote_edit(state, fid, b"remote edit")
    result = sync.sync_changes(conn["id"])
    assert result["status"] == "ok"
    pulled = [a for a in result["applied"] if a["file_id"] == fid]
    assert pulled and pulled[-1]["status"] == "pulled"
    mapping = sync.store.get_by_local(conn["id"], draft["id"])
    assert mapping["remote_revision"] == state["files"][fid]["headRevisionId"]
    assert mapping["remote_content_hash"] == hashlib.sha256(b"remote edit").hexdigest()
    assert mapping["result"] == "pulled"
    # local draft NOT touched by the pull
    current = workspace.get_revision(draft["id"], 1)
    assert workspace.get_draft(draft["id"])["current_rev"] == 1
    assert current["content"] == "draft v1"
    kinds = {b["kind"] for b in sync.store.list_backups(mapping["id"])}
    assert "remote_snapshot" in kinds
    assert _updates(state) == []


def test_both_sides_change_conflict_and_zero_update_writes(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    workspace.add_revision(draft["id"], "local v2", base_rev=1)
    fake.record_remote_edit(state, fid, b"remote v2")
    writes_before = len(state["writes"])
    out2 = sync.export_draft(conn["id"], draft["id"], behavior="new_revision")
    assert out2["status"] == "conflict"
    result = sync.sync_changes(conn["id"])
    assert any(a["file_id"] == fid and a["status"] == "conflict"
               for a in result["applied"])
    # THE no-silent-overwrite proof: zero update calls reached the server,
    # and neither side's content was overwritten.
    assert _updates(state, fid) == []
    assert len(state["writes"]) == writes_before
    assert state["contents"][fid] == b"remote v2"
    assert workspace.get_revision(draft["id"], 2)["content"] == "local v2"
    conflicts = sync.list_conflicts(conn["id"])
    assert len(conflicts) == 1
    view = conflicts[0]
    assert view["local"]["current_content_hash"] == hashlib.sha256(b"local v2").hexdigest()
    assert view["local"]["synced_content_hash"] == hashlib.sha256(b"draft v1").hexdigest()
    assert view["remote"]["seen_revision"] == state["files"][fid]["headRevisionId"]
    assert view["remote"]["synced_revision"] != view["remote"]["seen_revision"]


def test_stale_required_revision_refused_by_server(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    fake.record_remote_edit(state, fid, b"remote v2")
    with pytest.raises(gb.GoogleApiError) as ei:
        bridge.update_file_upload(conn["id"], fid, media=b"stale write",
                                  mime_type="text/plain",
                                  required_revision_id="rev-created-1-1")
    assert ei.value.status == 409
    assert state["contents"][fid] == b"remote v2"  # not overwritten
    refused = _updates(state, fid, result="refused")
    assert len(refused) == 1 and _updates(state, fid) == []


def test_stale_guard_surfaces_as_conflict_not_overwrite(env, monkeypatch):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    workspace.add_revision(draft["id"], "local v2", base_rev=1)
    fake.record_remote_edit(state, fid, b"remote v2")
    real_get_file = bridge.get_file
    stale_meta = dict(state["files"][fid])
    stale_meta["headRevisionId"] = "rev-created-1-1"  # what a stale reader sees
    monkeypatch.setattr(bridge, "get_file", lambda cid, f: stale_meta)
    out2 = sync.export_draft(conn["id"], draft["id"], behavior="new_revision")
    monkeypatch.setattr(bridge, "get_file", real_get_file)
    assert out2["status"] == "conflict"
    assert _updates(state, fid) == []  # refused, never written
    assert len(_updates(state, fid, result="refused")) == 1
    assert state["contents"][fid] == b"remote v2"
    mapping = sync.store.get_by_local(conn["id"], draft["id"])
    assert mapping["conflict_state"] == "conflict"


def test_expired_cursor_flags_full_resync_and_loses_nothing(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    fake.record_remote_edit(state, fid, b"remote v2")
    state["changes_expired"] = True
    result = sync.sync_changes(conn["id"])
    assert result["status"] == "full_resync_required"
    assert sync.sync_state(conn["id"])["full_resync_required"] is True
    mapping = sync.store.get_by_local(conn["id"], draft["id"])
    assert mapping["remote_revision"] == "rev-created-1-1"  # unchanged, not lost
    assert workspace.get_draft(draft["id"])["current_rev"] == 1
    again = sync.sync_changes(conn["id"])  # flagged state, not a crash
    assert again["status"] == "full_resync_required"


def test_interrupted_page_does_not_advance_cursor(env):
    bridge, sync, workspace, state, _tmp = env
    conn = _connect(bridge)
    ids = []
    for i in (1, 2):
        draft = workspace.create_draft(f"Doc {i}", f"content {i}")
        out = sync.export_draft(conn["id"], draft["id"])
        ids.append((draft["id"], out["file_id"]))
    for _did, fid in ids:
        fake.record_remote_edit(state, fid, b"remote edit")
    # changes feed: [create1, create2, edit1, edit2]; page size 1.
    state["fail_files"].add(ids[1][1])
    result = sync.sync_changes(conn["id"], page_size=1)
    assert result["status"] == "interrupted"
    assert result["error"] == "http_500"
    # cursor committed only through the fully-applied pages (2 creates + edit1)
    assert sync.sync_state(conn["id"])["cursor"] == "chg-3"
    m1 = sync.store.get_by_local(conn["id"], ids[0][0])
    m2 = sync.store.get_by_local(conn["id"], ids[1][0])
    assert m1["result"] == "pulled"
    assert m2["result"] == "created"  # edit2 not applied yet
    state["fail_files"].clear()
    resumed = sync.sync_changes(conn["id"], page_size=1)
    assert resumed["status"] == "ok"
    assert sync.store.get_by_local(conn["id"], ids[1][0])["result"] == "pulled"
    assert sync.sync_state(conn["id"])["cursor"] == "chg-4"


def _make_conflict(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    fid = out["file_id"]
    workspace.add_revision(draft["id"], "local v2", base_rev=1)
    fake.record_remote_edit(state, fid, b"remote v2")
    out2 = sync.export_draft(conn["id"], draft["id"], behavior="new_revision")
    assert out2["status"] == "conflict"
    mapping = sync.store.get_by_local(conn["id"], draft["id"])
    return conn, draft, fid, mapping


def test_resolve_keep_both_leaves_both_contents_retrievable(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, fid, mapping = _make_conflict(env)
    out = sync.resolve_conflict(conn["id"], mapping["id"], "keep_both")
    assert out["status"] == "resolved"
    copy_id = out["copy_file_id"]
    assert state["contents"][copy_id] == b"local v2"      # local side kept remotely
    assert state["contents"][fid] == b"remote v2"          # remote side untouched
    current = workspace.get_draft(draft["id"])["current_rev"]
    assert workspace.get_revision(draft["id"], current)["content"] == "remote v2"
    assert workspace.get_revision(draft["id"], 2)["content"] == "local v2"  # never deleted
    assert sync.list_conflicts(conn["id"]) == []
    assert sync.store.get_mapping(mapping["id"])["conflict_state"] == "in_sync"


def test_resolve_keep_local_pushes_guarded_and_keeps_backups(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, fid, mapping = _make_conflict(env)
    out = sync.resolve_conflict(conn["id"], mapping["id"], "keep_local")
    assert out["status"] == "resolved"
    assert state["contents"][fid] == b"local v2"
    ups = _updates(state, fid)
    assert len(ups) == 1
    assert ups[0]["required_revision_id"] == "rev-created-1-2"  # guarded at the seen remote revision
    kinds = {b["kind"] for b in sync.store.list_backups(mapping["id"])}
    assert "remote_pre_sync" in kinds  # losing side's backup retained
    saved = sync.store.get_mapping(mapping["id"])
    assert saved["conflict_state"] == "in_sync" and saved["result"] == "resolved_keep_local"
    # the pre-sync remote content is still retrievable from the backup store
    backups = sync.store.list_backups(mapping["id"])
    remote_backup = next(b for b in backups if b["kind"] == "remote_pre_sync")
    assert sync.store.get_backup_content(remote_backup["id"]) == b"remote v2"


def test_resolve_keep_remote_appends_revision_loser_preserved(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, fid, mapping = _make_conflict(env)
    out = sync.resolve_conflict(conn["id"], mapping["id"], "keep_remote")
    assert out["status"] == "resolved"
    assert state["contents"][fid] == b"remote v2"  # remote untouched
    assert _updates(state, fid) == []
    current = workspace.get_draft(draft["id"])["current_rev"]
    assert workspace.get_revision(draft["id"], current)["content"] == "remote v2"
    assert workspace.get_revision(draft["id"], 2)["content"] == "local v2"


def test_revoke_deletes_token_and_marks_connection_revoked(env):
    bridge, sync, workspace, state, tmp_path = env
    conn = _connect(bridge)
    out = sync.revoke(conn["id"])
    assert out["status"] == "revoked" and out["revoked"] is True
    assert state["revokes"] == 1
    assert bridge.tokens.get(conn["id"]) is None
    on_disk = json.loads((tmp_path / "google_tokens.json").read_text())
    assert conn["id"] not in on_disk
    assert bridge.store.get_connection(conn["id"])["status"] == "revoked"


def test_auth_failure_marks_reauth_required(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, out = _exported(env)
    record = bridge.tokens.get(conn["id"])
    record["access_token"] = "fake-access-token-bogus"
    bridge.tokens.put(conn["id"], record)
    draft2 = workspace.create_draft("Second", "second doc")
    with pytest.raises(gb.GoogleError) as ei:
        sync.export_draft(conn["id"], draft2["id"])
    assert ei.value.code == "reauth_required"
    assert bridge.store.get_connection(conn["id"])["status"] == "reauth_required"


def test_no_token_values_in_any_sync_output(env):
    bridge, sync, workspace, state, _tmp = env
    conn, draft, fid, mapping = _make_conflict(env)
    outputs = [
        sync.export_draft(conn["id"], draft["id"]),
        sync.sync_changes(conn["id"]),
        sync.list_conflicts(conn["id"]),
        sync.sync_state(conn["id"]),
        bridge.status(),
    ]
    blob = json.dumps(outputs)
    for secret in (fake.ACCESS_1, fake.ACCESS_2, fake.REFRESH, fake.CLIENT_SECRET):
        assert secret not in blob
