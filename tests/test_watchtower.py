"""Tests for the S-010 Source Watchtower (scripts/watchtower.py).

Headline proof (roadmap section 19, S-010 verification): repeated
scans of an unchanged source insert ZERO duplicate ingest -- exactly
the same item rows and version rows after a rescan. Everything here
runs end-to-end against real SQLite stores and real tmp fixture
trees / state files; the only fake is the UrlList fetcher callable,
which is the adapter's documented network seam.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "watchtower", REPO / "scripts" / "watchtower.py")
wt = importlib.util.module_from_spec(SPEC)
sys.modules["watchtower"] = wt
SPEC.loader.exec_module(wt)


@pytest.fixture()
def store(tmp_path):
    s = wt.WatchtowerStore(tmp_path / "watchtower.sqlite3")
    yield s
    s.close()


@pytest.fixture()
def engine(store):
    return wt.ScanEngine(store)


def make_folder_source(store, engine, root, source_id="docs"):
    store.register_source(source_id, "local_folder", label="Docs",
                          config={"root": str(root)})
    engine.register_adapter(source_id, wt.LocalFolderAdapter(root))
    return source_id


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# --- (a) folder scan: new / unchanged / updated / formatting-only ----------
def test_folder_scan_new_then_rescan_inserts_no_duplicates(store, engine,
                                                            tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\n")
    write(root / "b.md", b"beta\n")
    write(root / "sub" / "c.md", b"gamma\n")
    make_folder_source(store, engine, root)

    first = engine.scan("docs")
    assert first["counts"] == {"new": 3, "updated": 0, "unchanged": 0,
                               "duplicate": 0, "failed": 0}
    assert store.item_count("docs") == 3
    assert store.version_count("docs") == 3
    for item in store.list_items("docs"):
        assert item["current_version"] == 1
        assert item["processing_stage"] == "imported"

    second = engine.scan("docs")
    assert second["counts"] == {"new": 0, "updated": 0, "unchanged": 3,
                                "duplicate": 0, "failed": 0}
    # THE no-duplicate proof: still exactly 3 items and 3 version rows.
    assert store.item_count("docs") == 3
    assert store.version_count("docs") == 3
    runs = store.list_scans("docs")
    assert len(runs) == 2
    assert runs[1]["counts"]["unchanged"] == 3
    source = store.get_source("docs")
    assert source["last_checked_at"] is not None
    assert source["last_succeeded_at"] is not None
    assert source["last_error"] is None


def test_folder_scan_edit_creates_linked_version_with_diff(store, engine,
                                                           tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\n")
    write(root / "b.md", b"beta\none\n")
    write(root / "c.md", b"gamma\n")
    make_folder_source(store, engine, root)
    engine.scan("docs")

    write(root / "b.md", b"beta\none\ntwo\nthree\n")
    result = engine.scan("docs")
    assert result["counts"] == {"new": 0, "updated": 1, "unchanged": 2,
                                "duplicate": 0, "failed": 0}
    item = store.get_item("docs", "b.md")
    assert item["current_version"] == 2
    versions = store.list_versions(item["id"])
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[0]["content_hash"] != versions[1]["content_hash"]
    summary = versions[1]["diff_summary"]
    assert "sha256" in summary and "bytes" in summary and "lines" in summary
    assert store.version_count("docs") == 4  # 3 originals + 1 new version


def test_formatting_only_edit_is_unchanged(store, engine, tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\nbeta\n")
    make_folder_source(store, engine, root)
    engine.scan("docs")
    # CRLF line endings + trailing spaces: formatting only (8.4).
    write(root / "a.md", b"alpha   \r\nbeta\t \r\n")
    result = engine.scan("docs")
    assert result["counts"]["unchanged"] == 1
    assert result["counts"]["updated"] == 0
    assert store.version_count("docs") == 1


# --- (b) duplicate content across sources -----------------------------------
def test_duplicate_content_second_source_not_imported(store, engine,
                                                      tmp_path):
    root1 = tmp_path / "one"
    root2 = tmp_path / "two"
    write(root1 / "shared.md", b"same content\n")
    write(root2 / "copy.md", b"same content\n")
    write(root2 / "own.md", b"unique\n")
    make_folder_source(store, engine, root1, "one")
    make_folder_source(store, engine, root2, "two")
    engine.scan("one")
    result = engine.scan("two")
    assert result["counts"]["duplicate"] == 1
    assert result["counts"]["new"] == 1
    dup = store.get_item("two", "copy.md")
    assert dup["duplicate_of"] == "one:shared.md"
    assert dup["current_version"] == 0  # no second import
    assert dup["processing_stage"] == "checked"
    assert store.list_versions(dup["id"]) == []
    assert "duplicate_note" in dup["revision"]
    assert store.version_count() == 2  # one:shared v1 + two:own v1 only


# --- (c) rename detection -----------------------------------------------------
def test_rename_is_a_move_not_a_new_version(store, engine, tmp_path):
    root = tmp_path / "docs"
    write(root / "old-name.md", b"movable\n")
    write(root / "stays.md", b"stays\n")
    make_folder_source(store, engine, root)
    engine.scan("docs")
    (root / "old-name.md").rename(root / "new-name.md")
    result = engine.scan("docs")
    assert result["counts"]["new"] == 0
    assert result["counts"]["updated"] == 0
    assert result["counts"]["unchanged"] == 2
    assert store.get_item("docs", "old-name.md") is None
    moved = store.get_item("docs", "new-name.md")
    assert moved is not None
    assert moved["current_version"] == 1
    assert store.version_count("docs") == 2


# --- (d) removal ---------------------------------------------------------------
def test_removed_item_marked_versions_retained(store, engine, tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\n")
    write(root / "gone.md", b"gone\n")
    make_folder_source(store, engine, root)
    engine.scan("docs")
    (root / "gone.md").unlink()
    result = engine.scan("docs")
    assert result["counts"]["unchanged"] == 1
    gone = store.get_item("docs", "gone.md")
    assert gone["status"] == "removed"
    assert len(store.list_versions(gone["id"])) == 1  # retained, not deleted
    assert store.version_count("docs") == 2


def test_symlink_escape_is_never_listed(store, engine, tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    outside = write(tmp_path / "outside.md", b"secret-ish\n")
    (root / "escape.md").symlink_to(outside)
    write(root / "real.md", b"real\n")
    make_folder_source(store, engine, root)
    result = engine.scan("docs")
    assert result["counts"]["new"] == 1
    assert store.get_item("docs", "escape.md") is None


# --- (e) UrlList ETag / conditional fetch --------------------------------------
class FakeFetcher:
    """The adapter's network seam: a local callable, no sockets."""

    def __init__(self):
        self.pages = {}  # url -> (etag, last_modified, body)
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        etag, last_modified, body = self.pages[url]
        if headers.get("If-None-Match") == etag and etag is not None:
            return 304, {}, b""
        return 200, {"ETag": etag, "Last-Modified": last_modified}, body


def test_url_list_etag_unchanged_then_updated(store, engine):
    fetcher = FakeFetcher()
    url = "https://example.invalid/page"
    fetcher.pages[url] = ('"v1"', "Wed, 01 Jan 2025 00:00:00 GMT",
                          b"page body\n")
    store.register_source("urls", "url_list", config={"urls": [url]})
    engine.register_adapter("urls", wt.UrlListAdapter([url], fetcher))

    first = engine.scan("urls")
    assert first["counts"]["new"] == 1
    item = store.get_item("urls", url)
    assert item["revision"]["etag"] == '"v1"'

    second = engine.scan("urls")
    assert second["counts"] == {"new": 0, "updated": 0, "unchanged": 1,
                                "duplicate": 0, "failed": 0}
    # The conditional header really was sent on the second scan.
    assert fetcher.calls[1][1].get("If-None-Match") == '"v1"'
    assert store.version_count("urls") == 1

    fetcher.pages[url] = ('"v2"', "Thu, 02 Jan 2025 00:00:00 GMT",
                          b"page body changed\n")
    third = engine.scan("urls")
    assert third["counts"]["updated"] == 1
    item = store.get_item("urls", url)
    assert item["current_version"] == 2
    assert item["revision"]["etag"] == '"v2"'


# --- (f) legacy collector imports ------------------------------------------------
def blog_state(tmp_path: Path) -> Path:
    state = {
        "version": 3, "updated": "2026-11-01T02:00:00+00:00",
        "items": {
            "bookofshadows:post:100": {
                "file": "blog-bookofshadows-post-100-9d416926.md",
                "hash": "a" * 64,
                "link": "https://example.invalid/blog/100",
                "modified": "2023-10-25T15:22:44-04:00",
                "placed_at": "2026-11-01T01:29:38+00:00",
                "title": "Post 100"},
            "bookofshadows:post:101": {
                "file": "blog-bookofshadows-post-101-64a43922.md",
                "hash": "b" * 64,
                "link": "https://example.invalid/blog/101",
                "modified": "2023-10-26T15:22:44-04:00",
                "placed_at": "2026-11-01T01:29:40+00:00",
                "title": "Post 101"},
            "otherblog:post:7": {
                "file": "blog-otherblog-post-7-11111111.md",
                "hash": "c" * 64,
                "link": "https://example.invalid/other/7",
                "modified": "2024-01-01T00:00:00+00:00",
                "placed_at": "2026-11-01T01:30:00+00:00",
                "title": "Other 7"},
        }}
    path = tmp_path / "blog-state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


def github_state(tmp_path: Path) -> Path:
    state = {
        "version": 2, "updated": "2026-11-30T09:50:36+00:00",
        "hashes": {
            "d" * 64: {"file": "gh-x-d.md", "path": "README.md",
                       "placed_at": "2026-11-18T06:36:47+00:00",
                       "repo": "RepoOne"},
            "e" * 64: {"file": "gh-y-e.md", "path": "docs/PLAN.md",
                       "placed_at": "2026-11-26T03:52:45+00:00",
                       "repo": "RepoTwo"}},
        "brain_hashes": {
            "f" * 64: {"file": "gh-z-f.md", "path": "src/main.py",
                       "seen_at": "2026-11-20T00:00:00+00:00",
                       "repo": "RepoOne"}},
        "repos": {
            "RepoOne": {"sha": "1" * 40,
                        "swept_at": "2026-11-30T09:50:36+00:00",
                        "unchanged": True},
            "RepoTwo": {"sha": "2" * 40,
                        "swept_at": "2026-11-30T09:50:37+00:00",
                        "unchanged": False}}}
    path = tmp_path / "github-state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


def test_blog_import_counts_exact_and_idempotent(store, engine, tmp_path):
    path = blog_state(tmp_path)
    result = engine.import_blog_state(path)
    assert result == {"sources": 2, "items_added": 3, "versions_added": 3,
                      "items_skipped": 0}
    assert store.item_count("blog:bookofshadows") == 2
    assert store.item_count("blog:otherblog") == 1
    item = store.get_item("blog:bookofshadows", "bookofshadows:post:100")
    assert item["content_hash"] == "a" * 64
    assert item["canonical_url"] == "https://example.invalid/blog/100"
    assert item["processing_stage"] == "imported"
    assert item["current_version"] == 1
    again = engine.import_blog_state(path)
    assert again == {"sources": 2, "items_added": 0, "versions_added": 0,
                     "items_skipped": 3}
    assert store.item_count() == 3
    assert store.version_count() == 3


def test_github_import_counts_exact_and_idempotent(store, engine, tmp_path):
    path = github_state(tmp_path)
    result = engine.import_github_state(path)
    assert result == {"sources": 1, "items_added": 3, "versions_added": 3,
                      "items_skipped": 0}
    item = store.get_item("github-collector",
                          "RepoOne:README.md#" + "d" * 64)
    assert item["content_hash"] == "d" * 64
    assert item["revision"]["repo_head_sha"] == "1" * 40
    brain = store.get_item("github-collector",
                           "RepoOne:src/main.py#" + "f" * 64)
    assert brain["content_hash"] == "f" * 64  # brain_hashes merged in
    again = engine.import_github_state(path)
    assert again["items_added"] == 0 and again["versions_added"] == 0
    assert again["items_skipped"] == 3
    assert store.version_count("github-collector") == 3


def github_state_many_hashes_one_path(tmp_path: Path) -> Path:
    """Synthetic state shaped like the real collector state: one
    repo:path carrying many content hashes (every version ever
    placed accumulates in ``hashes``), plus a brain_hashes entry."""
    state = {
        "version": 2, "updated": "2026-11-30T09:50:36+00:00",
        "hashes": {
            "a" * 64: {"file": "gh-a.md", "path": "WAVE_PLAN.md",
                       "placed_at": "2026-11-18T06:36:47+00:00",
                       "repo": "RuneForgeAI-Samverk"},
            "b" * 64: {"file": "gh-b.md", "path": "WAVE_PLAN.md",
                       "placed_at": "2026-11-19T06:36:47+00:00",
                       "repo": "RuneForgeAI-Samverk"},
            "c" * 64: {"file": "gh-c.md", "path": "WAVE_PLAN.md",
                       "placed_at": "2026-11-20T06:36:47+00:00",
                       "repo": "RuneForgeAI-Samverk"}},
        "brain_hashes": {
            "d" * 64: {"file": "gh-d.md", "path": "WAVE_PLAN.md",
                       "seen_at": "2026-11-21T00:00:00+00:00",
                       "repo": "RuneForgeAI-Samverk"}},
        "repos": {
            "RuneForgeAI-Samverk": {
                "sha": "1" * 40,
                "swept_at": "2026-11-30T09:50:36+00:00",
                "unchanged": True}}}
    path = tmp_path / "github-many-hashes-state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


def test_github_import_many_hashes_one_path_no_scan_churn(store, engine,
                                                          tmp_path):
    # Regression (S-010, roadmap 8.4): item identity is the placement
    # hash, not repo:path. The old repo:path scheme churned these as
    # endless false "updated" versions on repeated scans.
    path = github_state_many_hashes_one_path(tmp_path)
    result = engine.import_github_state(path)
    assert result == {"sources": 1, "items_added": 4, "versions_added": 4,
                      "items_skipped": 0}
    assert store.item_count("github-collector") == 4
    for digest in ("a", "b", "c", "d"):
        item = store.get_item(
            "github-collector",
            "RuneForgeAI-Samverk:WAVE_PLAN.md#" + digest * 64)
        assert item is not None
        assert item["content_hash"] == digest * 64
        assert item["title"] == "RuneForgeAI-Samverk:WAVE_PLAN.md"
        assert item["revision"]["repo"] == "RuneForgeAI-Samverk"
        assert item["revision"]["path"] == "WAVE_PLAN.md"
    first = engine.scan("github-collector")
    assert first["counts"] == {"new": 0, "updated": 0, "unchanged": 4,
                               "duplicate": 0, "failed": 0}
    second = engine.scan("github-collector")
    assert second["counts"] == {"new": 0, "updated": 0, "unchanged": 4,
                                "duplicate": 0, "failed": 0}
    # Stability: no churn versions were created by either scan.
    assert store.item_count("github-collector") == 4
    assert store.version_count("github-collector") == 4
    assert store.version_count("github-collector") == store.item_count(
        "github-collector")


def test_blog_source_scan_after_import_is_unchanged(store, engine, tmp_path):
    path = blog_state(tmp_path)
    engine.import_blog_state(path)
    result = engine.scan("blog:bookofshadows")
    assert result["counts"] == {"new": 0, "updated": 0, "unchanged": 2,
                                "duplicate": 0, "failed": 0}
    assert store.version_count("blog:bookofshadows") == 2


# --- (g) credentials safety -------------------------------------------------------
def test_credentials_value_in_config_refused(store):
    with pytest.raises(wt.WatchtowerError) as exc:
        store.register_source("bad", "url_list",
                              config={"api_key": "sk-live-value"})
    assert exc.value.code == "credentials_value_refused"
    assert "sk-live-value" not in str(exc.value)  # value never surfaces
    assert store.find_source("bad") is None
    with pytest.raises(wt.WatchtowerError):
        store.register_source("bad2", "url_list",
                              config={"nested": {"password": "hunter2"}})
    # A credentials *reference* is the supported shape.
    ok = store.register_source("good", "url_list", config={"urls": []},
                               credentials_ref="vault:bifrost/good")
    assert ok["credentials_ref"] == "vault:bifrost/good"


# --- (h) pause / resume / schedule ---------------------------------------------------
def test_paused_source_scan_refused_and_schedule_math(store, engine,
                                                      tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\n")
    make_folder_source(store, engine, root)
    engine.scan("docs")
    checked = store.get_source("docs")["last_checked_at"]

    scheduled = store.set_schedule("docs", 3600)
    expected = (datetime.fromisoformat(checked)
                + timedelta(seconds=3600)).isoformat()
    assert scheduled["next_scan_at"] == expected

    paused = store.pause_source("docs")
    assert paused["paused"] is True
    assert paused["next_scan_at"] is None
    scans_before = len(store.list_scans("docs"))
    with pytest.raises(wt.WatchtowerError) as exc:
        engine.scan("docs")
    assert exc.value.code == "source_paused"
    assert len(store.list_scans("docs")) == scans_before  # records nothing

    resumed = store.resume_source("docs")
    assert resumed["paused"] is False
    assert resumed["next_scan_at"] is not None
    result = engine.scan("docs")
    assert result["counts"]["unchanged"] == 1
    # next_scan_at recomputed from the fresh check + interval.
    after = store.get_source("docs")
    expected = (datetime.fromisoformat(after["last_checked_at"])
                + timedelta(seconds=3600)).isoformat()
    assert after["next_scan_at"] == expected


def test_disabled_source_scan_refused(store, engine, tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\n")
    store.register_source("off", "local_folder", enabled=False,
                          config={"root": str(root)})
    with pytest.raises(wt.WatchtowerError) as exc:
        engine.scan("off")
    assert exc.value.code == "source_disabled"


# --- (i) pending processing --------------------------------------------------------
def test_pending_processing_counts_and_forward_only_marks(store, engine,
                                                          tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\n")
    write(root / "b.md", b"beta\n")
    make_folder_source(store, engine, root)
    engine.scan("docs")
    pending = store.pending_processing()
    assert pending == {"checked_only": 0, "imported_pending_graph": 2,
                       "graph_complete": 0, "total": 2}
    item = store.get_item("docs", "a.md")
    store.mark_processing(item["id"], "graph_complete")
    pending = store.pending_processing("docs")
    assert pending["imported_pending_graph"] == 1
    assert pending["graph_complete"] == 1
    # Forward only: going back is refused with a stable code.
    with pytest.raises(wt.WatchtowerError) as exc:
        store.mark_processing(("docs", "a.md"), "checked")
    assert exc.value.code == "stage_regression"
    # The three stages are distinct states, checked != imported.
    dup_root = tmp_path / "dup"
    write(dup_root / "a.md", b"alpha\n")
    make_folder_source(store, engine, dup_root, "dup")
    engine.scan("dup")
    pending = store.pending_processing()
    assert pending["checked_only"] == 1  # the duplicate sits at 'checked'


# --- (j) dry run ----------------------------------------------------------------------
def test_dry_run_classifies_without_writing_items(store, engine, tmp_path):
    root = tmp_path / "docs"
    write(root / "a.md", b"alpha\n")
    write(root / "b.md", b"beta\n")
    make_folder_source(store, engine, root)
    result = engine.dry_run("docs")
    assert result["counts"]["new"] == 2
    assert store.item_count("docs") == 0
    assert store.version_count("docs") == 0
    runs = store.list_scans("docs")
    assert len(runs) == 1 and runs[0]["trigger"] == "dry_run"
    engine.scan("docs")
    write(root / "a.md", b"alpha changed\n")
    result = engine.dry_run("docs")
    assert result["counts"]["updated"] == 1
    assert result["counts"]["unchanged"] == 1
    item = store.get_item("docs", "a.md")
    assert item["current_version"] == 1  # untouched by the dry run
    assert store.version_count("docs") == 2


# --- (k) failed fetch -------------------------------------------------------------------
class FlakyAdapter(wt.LocalFolderAdapter):
    def fetch(self, item):
        if item["external_id"] == "bad.md":
            raise OSError("simulated read failure")
        return super().fetch(item)


def test_failed_fetch_recorded_scan_continues(store, engine, tmp_path):
    root = tmp_path / "docs"
    write(root / "good.md", b"good\n")
    write(root / "bad.md", b"bad\n")
    store.register_source("flaky", "local_folder",
                          config={"root": str(root)})
    engine.register_adapter("flaky", FlakyAdapter(root))
    result = engine.scan("flaky")
    assert result["counts"]["failed"] == 1
    assert result["counts"]["new"] == 1  # the good item still scanned
    assert result["status"] == "partial"
    source = store.get_source("flaky")
    assert source["last_checked_at"] is not None  # always advances
    assert source["last_succeeded_at"] is None  # NOT advanced on failure
    assert "simulated read failure" in source["last_error"]
    run = store.list_scans("flaky")[-1]
    assert run["counts"]["failed"] == 1
    assert run["error"] is not None
