"""Tests for the S-016 Project Longhouse registry (scripts/longhouse.py)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import longhouse as lh  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    s = lh.LonghouseStore(tmp_path / "longhouse.sqlite3")
    yield s
    s.close()


def test_project_lifecycle_and_status_events(store):
    p = store.create_project("Alpha", actor="owner", source="test")
    assert p["status"] == "queued" and p["slug"] == "alpha"
    out = store.set_project_status(p["id"], "active", actor="owner", source="ui",
                                   evidence="kickoff", correlation_id="job-1")
    assert out["status"] == "active" and out["status_changed_at"]
    ev = out["event"]
    assert ev["actor"] == "owner" and ev["source"] == "ui"
    assert ev["before"] == {"status": "queued"} and ev["after"] == {"status": "active"}
    assert ev["evidence"] == "kickoff" and ev["correlation_id"] == "job-1"
    assert ev["timestamp"] and ev["provisional"] is False
    events = store.list_events(project_id=p["id"])
    assert len(events) == 2  # creation + transition


def test_completed_requires_exit_criterion(store):
    p = store.create_project("Beta")
    with pytest.raises(lh.LonghouseError) as e:
        store.set_project_status(p["id"], "completed", actor="owner")
    assert e.value.code == "exit_criterion_required"
    out = store.set_project_status(p["id"], "completed", actor="owner",
                                   exit_criterion="tests green and shipped")
    assert out["status"] == "completed"


def test_active_cap(store, monkeypatch):
    monkeypatch.setenv("BIFROST_LONGHOUSE_MAX_ACTIVE", "2")
    a = store.create_project("A", status="active")
    store.create_project("B", status="active")
    c = store.create_project("C")
    with pytest.raises(lh.LonghouseError) as e:
        store.set_project_status(c["id"], "active")
    assert e.value.code == "active_limit_reached"
    store.set_project_status(a["id"], "parked")
    assert store.set_project_status(c["id"], "active")["status"] == "active"


def test_agent_status_provisional_until_corroborated(store):
    p = store.create_project("Gamma")
    out = store.set_project_status(p["id"], "blocked", actor="agent-x", source="agent",
                                   evidence="agent claims CI red", provisional=True)
    assert out["event"]["provisional"] is True
    fixed = store.corroborate_event(out["event"]["id"], evidence="local CI log line 42")
    assert fixed["provisional"] is False and "local CI log" in fixed["evidence"]
    asg = store.assign_agent(p["id"], "worker-1")
    assert asg["provisional"] is True and asg["observed_at"] is None
    asg2 = store.assign_agent(p["id"], "worker-2", observed=True)
    assert asg2["provisional"] is False and asg2["observed_at"]


def test_registry_objects(store):
    p = store.create_project("Delta")
    ws = store.add_workstream(p["id"], "core")
    ms = store.add_milestone(p["id"], "v1", due_at="2026-12-01")
    t = store.create_task(p["id"], "build it", workstream_id=ws["id"], milestone_id=ms["id"])
    assert t["status"] == "queued"
    assert store.add_risk(p["id"], "scope creep", severity="high")["severity"] == "high"
    assert store.add_decision(p["id"], "use sqlite", actor="owner")["title"] == "use sqlite"
    m = store.add_machine("purplelongship")
    assert store.add_workspace(p["id"], machine_id=m["id"], path="~/ai/x")["path"] == "~/ai/x"
    assert store.add_checkpoint(p["id"], "cp1", state={"n": 1})["label"] == "cp1"
    assert store.add_artifact(p["id"], "doc", "Spec", ref="doc-9")["kind"] == "doc"
    with pytest.raises(lh.LonghouseError) as e:
        store.set_task_status(t["id"], "completed")
    assert e.value.code == "exit_criterion_required"
    done = store.set_task_status(t["id"], "completed", exit_criterion="merged")
    assert done["status"] == "completed"


def test_dependencies_cycle_and_critical_path(store):
    p = store.create_project("Epsilon")
    t1 = store.create_task(p["id"], "one"); t2 = store.create_task(p["id"], "two")
    t3 = store.create_task(p["id"], "three"); t4 = store.create_task(p["id"], "four")
    store.add_dependency(p["id"], t1["id"], t2["id"])
    store.add_dependency(p["id"], t2["id"], t3["id"])
    store.add_dependency(p["id"], t1["id"], t4["id"])
    assert store.critical_path(p["id"]) == [t1["id"], t2["id"], t3["id"]]
    with pytest.raises(lh.LonghouseError) as e:
        store.add_dependency(p["id"], t3["id"], t1["id"])
    assert e.value.code == "dependency_cycle"
    with pytest.raises(lh.LonghouseError) as e:
        store.add_dependency(p["id"], t1["id"], t2["id"])
    assert e.value.code == "dependency_exists"


def test_idea_vault_never_launches(store):
    idea = store.create_idea("Teleport the backlog", detail="someday")
    assert idea["status"] == "backlog" and idea["launches_session"] is False
    assert store.list_ideas()[0]["launches_session"] is False
    assert not hasattr(lh.LonghouseStore, "launch_session")
    assert not hasattr(lh.LonghouseStore, "start_coding")


def test_doc_links_and_search(store, tmp_path):
    corpus = tmp_path / "corpus-note.md"
    corpus.write_bytes(b"stable corpus bytes\n")
    before = (corpus.read_bytes(), corpus.stat().st_mtime_ns)
    p = store.create_project("Zeta")
    link = store.link_document(p["id"], "doc-123", title="Zeta design note")
    assert link["document_id"] == "doc-123"
    again = store.link_document(p["id"], "doc-123", title="dup")
    assert again["id"] == link["id"]  # dedupe, no second row
    t = store.create_task(p["id"], "zeta wiring")
    store.set_task_status(t["id"], "active", actor="owner")  # editing a task...
    res = store.search("zeta")
    assert res["projects"] and res["tasks"] and res["documents"][0]["document_id"] == "doc-123"
    assert (corpus.read_bytes(), corpus.stat().st_mtime_ns) == before  # ...never touches corpus


def test_dashboard_and_timeline(store):
    p = store.create_project("Eta", status="active")
    store.set_project_status(p["id"], "blocked", actor="owner", evidence="waiting on disk")
    dash = store.dashboard()
    assert dash["by_status"]["blocked"] == 1 and dash["max_active"] >= 1
    assert dash["decisions_needed"][0]["id"] == p["id"]
    tl = store.timeline(p["id"])
    assert [e["after"]["status"] for e in tl if e["after"]] == ["active", "blocked"]


def test_durability_restart(tmp_path):
    db = tmp_path / "lh.sqlite3"
    s1 = lh.LonghouseStore(db)
    p = s1.create_project("Theta", status="active", exit_criterion="gate passed")
    s1.set_project_status(p["id"], "completed", actor="owner", evidence="proof log")
    s1.close()
    s2 = lh.LonghouseStore(db)  # fresh process-equivalent: new connection
    got = s2.get_project(p["id"])
    assert got["status"] == "completed" and got["exit_criterion"] == "gate passed"
    assert len(s2.list_events(project_id=p["id"])) == 2
    s2.close()


def _make_git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*a):
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True)
    git("init", "-b", "main")
    git("config", "user.email", "t@example.invalid"); git("config", "user.name", "T")
    (repo / "a.txt").write_text("hello\n")
    git("add", "."); git("commit", "-m", "first commit")
    (repo / "a.txt").write_text("hello world\n")
    git("add", "."); git("commit", "-m", "second commit")
    return repo


def test_local_git_adapter_read_only(store, tmp_path):
    repo = _make_git_repo(tmp_path)
    head_before = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                 capture_output=True, text=True).stdout.strip()
    meta = lh.LocalGitAdapter().read_metadata(repo)
    assert meta["head_sha"] == head_before and meta["branch"] == "main"
    assert len(meta["commits"]) == 2 and meta["commits"][0]["subject"] == "second commit"
    assert meta["dirty"] is False
    p = store.create_project("Iota")
    r = store.add_repository(p["id"], "fixture", local_path=str(repo))
    out = store.sync_local_repository(r["id"], actor="owner")
    assert out["last_commit_sha"] == head_before and out["sync"]["deduped"] is False
    out2 = store.sync_local_repository(r["id"], actor="owner")
    assert out2["sync"]["deduped"] is True  # same revision: no duplicate snapshot
    head_after = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                capture_output=True, text=True).stdout.strip()
    assert head_after == head_before  # adapter never wrote to the repo
    with pytest.raises(lh.LonghouseError) as e:
        lh.LocalGitAdapter().read_metadata(tmp_path / "nope")
    assert e.value.code == "repo_not_found"


def _fake_transport(calls):
    def transport(method, url, headers):
        calls.append((method, url, dict(headers)))
        assert method == "GET"
        if url.endswith("/repos/o/r"):
            return 200, {"full_name": "o/r", "default_branch": "main",
                         "description": "d", "updated_at": "2026-11-30T00:00:00Z",
                         "pushed_at": "2026-11-30T00:00:00Z"}, {}
        if "/branches" in url:
            return 200, [{"name": "main", "commit": {"sha": "abc123"}}], {}
        if "/commits" in url:
            return 200, [{"sha": "abc123", "commit": {"message": "c1",
                          "author": {"date": "2026-11-30T00:00:00Z"}}}], {}
        if "/issues" in url:
            return 200, [{"number": 7, "title": "bug", "state": "open",
                          "updated_at": "2026-11-30T01:00:00Z"},
                         {"number": 8, "title": "pr", "state": "open",
                          "updated_at": "2026-11-30T02:00:00Z",
                          "pull_request": {"url": "x"}}], {}
        if "/actions/runs" in url:
            return 200, {"workflow_runs": [{"id": 99, "name": "CI", "status": "completed",
                          "conclusion": "success", "updated_at": "2026-11-30T03:00:00Z"}]}, {}
        return 404, {}, {}
    return transport


def test_github_adapter_readonly_and_dedupe(store, tmp_path):
    calls = []
    adapter = lh.GitHubAdapter(transport=_fake_transport(calls), token="fake-token-xyz")
    p = store.create_project("Kappa")
    r = store.add_repository(p["id"], "o/r", remote_url="https://github.com/o/r.git")
    out = store.sync_github_repository(r["id"], "o/r", adapter=adapter)
    assert out["new"] == 6 and out["duplicates"] == 0  # repo+branch+commit+issue+pr+run
    out2 = store.sync_github_repository(r["id"], "o/r", adapter=adapter)
    assert out2["new"] == 0 and out2["duplicates"] == 6  # dedupe by event key/revision
    assert all(m == "GET" for m, _, _ in calls)
    assert any(h.get("Authorization") == "Bearer fake-token-xyz" for _, _, h in calls)
    raw = (tmp_path / "longhouse.sqlite3").read_bytes()
    assert b"fake-token-xyz" not in raw  # token used at call time, never stored
