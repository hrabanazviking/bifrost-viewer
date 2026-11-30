"""Tests for the read-only installation inventory (roadmap slice S-001).

The slice's verification is "No writes/secrets", so these tests prove the
two invariants directly:

* secret hygiene — sentinel credential values planted in a dotenv file
  never appear anywhere in the emitted inventory, and database errors
  cannot leak the connection string;
* no writes — running every filesystem collector against a fixture tree
  leaves every file byte-identical, and the database collector forces a
  read-only session and issues SELECT statements only.

Run with:    uv run pytest tests/test_inventory.py
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import inventory  # noqa: E402

SENTINEL_TOKEN = "SENTINEL-TOKEN-9f27c1"
SENTINEL_PASSWORD = "SENTINEL-PASSWORD-41bd02"
SENTINEL_DSN = f"postgresql://volmarr:{SENTINEL_PASSWORD}@gungnir/knowledge"


def _write_env(path: Path) -> None:
    path.write_text(
        f"VIEWER_DB_URL={SENTINEL_DSN}\n"
        f"VIEWER_TOKEN={SENTINEL_TOKEN}\n"
        "VIEWER_EMBED_MODEL=nomic-embed-text\n"
        "VIEWER_CHAT_MODEL=llama3.2:3b\n"
        "VIEWER_PORT=8731\n"
    )


def _snapshot(tree: Path) -> dict[str, str]:
    return {
        str(p.relative_to(tree)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(tree.rglob("*")) if p.is_file()
    }


# ─── secret hygiene ───────────────────────────────────────────────────────

def test_environment_reports_presence_and_whitelist_only(tmp_path):
    env_file = tmp_path / ".env"
    _write_env(env_file)
    result = inventory.collect_environment(env_file)
    result.pop("_values_by_key", None)  # internal hygiene map, not output
    blob = json.dumps(result)
    assert SENTINEL_TOKEN not in blob
    assert SENTINEL_PASSWORD not in blob
    assert SENTINEL_DSN not in blob
    # presence is reported by name; values only for the whitelist
    assert result["present"]["VIEWER_TOKEN"] is True
    assert result["present"]["VIEWER_DB_URL"] is True
    assert result["values"] == {
        "VIEWER_EMBED_MODEL": "nomic-embed-text",
        "VIEWER_CHAT_MODEL": "llama3.2:3b",
        "VIEWER_PORT": "8731",
    }


def test_scrub_removes_configured_values():
    text = f"connect failed for {SENTINEL_DSN} token={SENTINEL_TOKEN}"
    cleaned = inventory._scrub(text, [SENTINEL_DSN, SENTINEL_TOKEN])
    assert SENTINEL_PASSWORD not in cleaned
    assert SENTINEL_TOKEN not in cleaned
    assert "<redacted>" in cleaned


def test_database_error_never_leaks_dsn(monkeypatch):
    class Boom:
        def __init__(self, *a, **k):
            raise RuntimeError(f"could not connect to {SENTINEL_DSN}")

    import psycopg
    monkeypatch.setattr(psycopg, "connect", Boom)
    result = inventory.collect_database(SENTINEL_DSN)
    assert result["available"] is False
    assert SENTINEL_PASSWORD not in json.dumps(result)
    assert SENTINEL_DSN not in json.dumps(result)


def test_full_inventory_contains_no_sentinels(tmp_path, monkeypatch):
    root = tmp_path / "ingest-viewer"
    root.mkdir()
    _write_env(root / ".env")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "x"\nrequires-python = ">=3.13"\n')
    (root / "uv.lock").write_text("version = 1\n")
    monkeypatch.setattr(inventory, "collect_services", lambda: {})
    monkeypatch.setattr(
        inventory, "collect_hardware",
        lambda url: {"ollama_url_seen": url is not None})
    result = inventory.collect_all(
        root, db_connect=lambda url: {"available": False})
    blob = json.dumps(result)
    assert SENTINEL_TOKEN not in blob
    assert SENTINEL_PASSWORD not in blob
    assert result["hygiene"]["secret_values_in_output"] == 0


def test_numeric_tuning_value_is_not_a_leak(tmp_path, monkeypatch):
    """VIEWER_EDGE_MIN_SIM=0.55 recurs as a recorded build parameter.

    It is a tuning number, not a secret; the hygiene check must not flag
    it (regression: the first live run reported secret_values_in_output=1
    for exactly this coincidence)."""
    root = tmp_path / "ingest-viewer"
    (root / ".cache").mkdir(parents=True)
    _write_env(root / ".env")
    with open(root / ".env", "a") as handle:
        handle.write("VIEWER_EDGE_MIN_SIM=0.55\n")
    (root / ".cache" / "build_status_v3_4_4.json").write_text(json.dumps({
        "stage": "done", "fingerprint": "v3_4_4",
        "started_at": "2026-11-30T02:15:28",
        "finished_at": "2026-11-30T02:16:28", "stall_kills": 0}))
    (root / ".cache" / "graph_v3_4_4.json").write_text(json.dumps({
        "chunk": {"fingerprint": "v3_4_4", "nodes": [1], "links": [],
                  "stats": {"edge_min_sim": 0.55}}}))
    monkeypatch.setattr(inventory, "collect_services", lambda: {})
    monkeypatch.setattr(inventory, "collect_hardware", lambda url: {})
    result = inventory.collect_all(
        root, db_connect=lambda url: {"available": False})
    assert result["hygiene"]["secret_values_in_output"] == 0
    assert result["hygiene"]["leak_keys"] == []


def test_planted_secret_in_output_is_flagged_by_key_name(tmp_path,
                                                         monkeypatch):
    root = tmp_path / "ingest-viewer"
    root.mkdir()
    _write_env(root / ".env")
    monkeypatch.setattr(
        inventory, "collect_services",
        lambda: {"bifrost.service": {"note": SENTINEL_TOKEN}})
    monkeypatch.setattr(inventory, "collect_hardware", lambda url: {})
    result = inventory.collect_all(
        root, db_connect=lambda url: {"available": False})
    assert result["hygiene"]["secret_values_in_output"] == 1
    assert result["hygiene"]["leak_keys"] == ["VIEWER_TOKEN"]


# ─── no writes ────────────────────────────────────────────────────────────

def test_collectors_do_not_write(tmp_path):
    root = tmp_path / "ingest-viewer"
    (root / ".cache").mkdir(parents=True)
    (root / "logs").mkdir()
    _write_env(root / ".env")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "x"\nrequires-python = ">=3.13"\n')
    (root / "uv.lock").write_text("version = 1\n")
    (root / ".cache" / "build_status_v3_4_4.json").write_text(json.dumps({
        "stage": "done", "fingerprint": "v3_4_4",
        "started_at": "2026-11-30T02:15:28", "finished_at": "2026-11-30T02:16:28",
        "stall_kills": 0}))
    (root / ".cache" / "graph_v3_4_4.json").write_text(json.dumps({
        "chunk": {"fingerprint": "v3_4_4", "nodes": [1, 2], "links": [1],
                  "stats": {"n_chunks": 2}},
        "document": {"fingerprint": "v3_4_4", "nodes": [1], "links": [],
                     "stats": {"n_docs": 1}}}))
    (root / "logs" / "viewer.log").write_text("line\n")
    before = _snapshot(tmp_path)
    inventory.collect_environment(root / ".env")
    inventory.collect_repository(root, ".")
    inventory.collect_cache(root / ".cache")
    inventory.collect_paths(root)
    inventory.collect_filesystems(root)
    after = _snapshot(tmp_path)
    assert before == after


def test_git_runs_without_optional_locks(tmp_path, monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return 0, "deadbeef\n", ""

    monkeypatch.setattr(inventory, "_run", fake_run)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "uv.lock").write_text("version = 1\n")
    inventory.collect_repository(tmp_path, "repo")
    git_calls = [c for c in calls if c[0][0] == "git"]
    assert git_calls, "expected git invocations"
    for _argv, kwargs in git_calls:
        assert kwargs["env_extra"]["GIT_OPTIONAL_LOCKS"] == "0"


# ─── database collector is read-only and SELECT-only ─────────────────────

class _FakeCursor:
    def __init__(self, recorder):
        self.recorder = recorder
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.recorder.append(sql)
        normalized = " ".join(sql.split()).lower()
        if "information_schema.tables" in normalized:
            self._rows = [("documents",), ("chunks",), ("kg_entities",),
                          ("kg_relations",), ("kg_extraction_progress",),
                          ("skein_entities",), ("skein_relations",),
                          ("skein_entity_chunks",), ("skein_build",)]
        elif "format_type" in normalized:
            self._rows = [("vector(768)",)]
        elif "pg_indexes" in normalized:
            self._rows = [("chunks_embedding_hnsw",
                           "CREATE INDEX ... USING hnsw (embedding)")]
        elif "group by status" in normalized:
            self._rows = [("done", 10), ("failed", 1)]
        elif "count(distinct chunk_id)" in normalized:
            self._rows = [(7,)]
        elif "count(distinct source)" in normalized:
            self._rows = [(3,)]
        elif "count(hash)" in normalized:
            self._rows = [(42,)]
        elif "count(embedding)" in normalized:
            self._rows = [(99,)]
        elif "pg_database_size" in normalized:
            self._rows = [(123456789,)]
        elif "from kg_entities" in normalized:
            self._rows = [(11,)]
        elif "from kg_relations" in normalized:
            self._rows = [(13,)]
        elif "array_length" in normalized:
            self._rows = [(9,)]
        elif "from skein_build" in normalized:
            from datetime import datetime, timezone
            self._rows = [(7, "v1_test", datetime(2026, 9, 30, tzinfo=timezone.utc),
                           {"n_entities": 21, "model": "fake-model"})]
        elif "from skein_entities" in normalized:
            self._rows = [(21,)]
        elif "from skein_relations" in normalized:
            self._rows = [(22,)]
        elif "from skein_entity_chunks" in normalized:
            self._rows = [(23,)]
        elif "from documents" in normalized:
            self._rows = [(42,)]
        elif "from chunks" in normalized:
            self._rows = [(100,)]
        else:  # pragma: no cover
            self._rows = [(0,)]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConnection:
    def __init__(self, recorder):
        self.recorder = recorder

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return _FakeCursor(self.recorder)


def test_database_collector_is_read_only_and_select_only(monkeypatch):
    import psycopg

    recorder: list[str] = []
    connect_kwargs: dict = {}

    def fake_connect(dsn, **kwargs):
        connect_kwargs.update(kwargs)
        connect_kwargs["dsn"] = dsn
        return _FakeConnection(recorder)

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    result = inventory.collect_database("postgresql://example/knowledge")
    assert result["available"] is True
    assert "default_transaction_read_only=on" in connect_kwargs["options"]
    statements = [" ".join(s.split()).lower() for s in recorder]
    assert statements, "expected the collector to query"
    for statement in statements:
        assert statement.startswith("select"), statement
    assert result["documents"] == {
        "count": 42, "with_content_hash": 42, "distinct_sources": 3}
    assert result["chunks"]["count"] == 100
    assert result["chunks"]["with_embedding"] == 99
    assert result["chunks"]["embedding_type"] == "vector(768)"
    assert result["chunks"]["indexes"]["chunks_embedding_hnsw"] == "hnsw"
    assert result["kg_extraction_progress"] == {"done": 10, "failed": 1}
    assert result["skein_entities"] == {"count": 21}
    assert result["skein_relations"] == {"count": 22, "with_evidence": 9}
    assert result["skein_entity_chunks"] == {"count": 23}
    latest = result["skein_build_latest"]
    assert latest["id"] == 7
    assert latest["fingerprint"] == "v1_test"
    assert latest["finished_at"].startswith("2026-09-30")
    assert latest["stats"]["model"] == "fake-model"
    assert result["database_size_bytes"] == 123456789


def test_database_collector_without_url():
    assert inventory.collect_database(None)["available"] is False


# ─── cache collector ──────────────────────────────────────────────────────

def test_cache_collector_counts_levels_and_duration(tmp_path):
    cache = tmp_path / ".cache"
    cache.mkdir()
    (cache / "build_status_v3_4_4.json").write_text(json.dumps({
        "stage": "done", "fingerprint": "v3_4_4",
        "started_at": "2026-11-30T02:15:28", "finished_at": "2026-11-30T02:55:28",
        "stall_kills": 0}))
    (cache / "graph_v3_4_4.json").write_text(json.dumps({
        "chunk": {"fingerprint": "v3_4_4", "nodes": [0] * 4, "links": [0] * 9,
                  "stats": {"n_chunks": 4}},
        "document": {"fingerprint": "v3_4_4", "nodes": [0], "links": [],
                     "stats": {}}}))
    (cache / "build_status_v3_2_2.json").write_text(json.dumps({
        "stage": "superseded", "fingerprint": "v3_2_2"}))
    result = inventory.collect_cache(cache)
    assert result["file_count"] == 3
    assert result["stage_counts"] == {"done": 1, "superseded": 1}
    assert len(result["builds"]) == 1  # latest per family, not every build
    build = result["builds"][0]
    assert build["duration_seconds"] == 2400.0
    assert build["levels"]["chunk"]["nodes"] == 4
    assert build["levels"]["chunk"]["links"] == 9
    assert build["levels"]["document"]["nodes"] == 1
