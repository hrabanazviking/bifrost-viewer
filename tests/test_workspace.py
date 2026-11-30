"""Tests for S-012 Bifrost Workspace (scripts/workspace.py).

Headline proof (roadmap 19 S-012 verification = read-only corpus
invariant): drafting, revising, diffing and publishing NEVER touch
the source file -- bytes, sha256 and mtime are exactly unchanged,
and every revision lives only in the workspace DB.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("workspace", REPO / "scripts" / "workspace.py")
ws = importlib.util.module_from_spec(SPEC)
sys.modules["workspace"] = ws
SPEC.loader.exec_module(ws)


@pytest.fixture()
def store(tmp_path):
    s = ws.WorkspaceStore(tmp_path / "workspace.sqlite3")
    yield s
    s.close()


def test_create_blank_draft_revision_one(store):
    d = store.create_draft("Notes", "hello\n")
    assert d["source_kind"] == "blank" and d["current_rev"] == 1
    rev = store.get_revision(d["id"], 1)
    assert rev["content"] == "hello\n"
    assert rev["content_hash"] == hashlib.sha256(b"hello\n").hexdigest()
    assert [x["id"] for x in store.list_drafts()] == [d["id"]]


def test_revision_conflict_on_stale_base(store):
    d = store.create_draft("T", "v1")
    store.add_revision(d["id"], "v2", base_rev=1)
    with pytest.raises(ws.WorkspaceError) as ei:
        store.add_revision(d["id"], "v3", base_rev=1)
    assert ei.value.code == "revision_conflict"


def test_revisions_immutable_and_sequential(store):
    d = store.create_draft("T", "one")
    assert not hasattr(store, "update_revision")
    assert not hasattr(store, "delete_revision")
    store.add_revision(d["id"], "two", base_rev=1, note="second")
    store.add_revision(d["id"], "three", base_rev=2)
    revs = store.list_revisions(d["id"])
    assert [r["rev_no"] for r in revs] == [1, 2, 3]
    assert [r["content"] for r in revs] == ["one", "two", "three"]
    assert revs[1]["parent_rev"] == 1 and revs[2]["parent_rev"] == 2


def test_diff_correctness(store):
    d = store.create_draft("T", "alpha\nbeta\n")
    store.add_revision(d["id"], "alpha\ngamma\ndelta\n", base_rev=1)
    out = store.diff(d["id"], 1, 2)
    assert out["added"] == 2 and out["removed"] == 1
    assert out["stats"]["added"] == 2 and out["stats"]["removed"] == 1
    assert "+gamma" in out["diff"] and "-beta" in out["diff"]


def test_corpus_hash_verify_true_false(store):
    h = hashlib.sha256(b"corpus text").hexdigest()
    d = store.create_draft("Doc", "corpus text", source_kind="corpus", source_ref="42", source_hash=h)
    assert store.verify_source_hash(d["id"], h) is True
    assert store.verify_source_hash(d["id"], "0" * 64) is False
    assert store.verify_source_unchanged(d["id"], h) is True
    assert store.verify_source_unchanged(d["id"], "0" * 64) is False


def test_publish_requires_authorization(store):
    d = store.create_draft("T", "body")
    with pytest.raises(ws.WorkspaceError) as ei:
        store.publish_payload(d["id"], authorized=False)
    assert ei.value.code == "publish_not_authorized"
    pub = store.publish_payload(d["id"], authorized=True)
    assert pub["kind"] == "workspace_publish_v1" and pub["text"] == "body"
    assert pub["source_draft_id"] == d["id"] and pub["source_rev"] == 1
    assert pub["content_hash"] == hashlib.sha256(b"body").hexdigest()


def test_create_from_workspace_db_refused(store, tmp_path):
    with pytest.raises(ws.WorkspaceError) as ei:
        store.create_draft_from_file(tmp_path / "workspace.sqlite3")
    assert ei.value.code == "source_is_workspace_db"


def test_end_to_end_corpus_invariant(store, tmp_path):
    corpus = tmp_path / "corpus.md"
    original = b"alpha\nbeta\n"
    corpus.write_bytes(original)
    os.utime(corpus, (1700000000, 1700000000))
    before_hash = hashlib.sha256(original).hexdigest()
    before_mtime = corpus.stat().st_mtime_ns
    draft = store.create_draft_from_file(corpus)
    assert draft["source_kind"] == "file" and draft["source_hash"] == before_hash
    store.add_revision(draft["id"], "alpha\ngamma\n", base_rev=1, note="edit")
    store.add_revision(draft["id"], "alpha\ngamma\ndelta\n", base_rev=2)
    out = store.diff(draft["id"], 1, 3)
    assert out["added"] == 2 and out["removed"] == 1
    with pytest.raises(ws.WorkspaceError):
        store.publish_payload(draft["id"], authorized=False)
    pub = store.publish_payload(draft["id"], authorized=True)
    assert pub["text"] == "alpha\ngamma\ndelta\n"
    assert store.verify_source_unchanged(draft["id"]) is True
    # INVARIANT: bytes, sha256 AND mtime exactly unchanged.
    assert corpus.read_bytes() == original
    assert hashlib.sha256(corpus.read_bytes()).hexdigest() == before_hash
    assert corpus.stat().st_mtime_ns == before_mtime
    assert len(store.list_revisions(draft["id"])) == 3
