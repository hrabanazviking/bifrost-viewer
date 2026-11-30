"""Tests for the S-019 Observatory library (scripts/observatory.py).

Every fixture is a REAL store built by its owning module (JobStore,
WatchtowerStore, LonghouseStore, BudgetLedger, AuditLog,
FederationStore, backup_vault manifests, generation record files) --
the timeline is collected read-only from those real files.
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


obs = _load("observatory")
js = _load("job_store")
wt = _load("watchtower")
lh = _load("longhouse")
pv = _load("providers")
ss = _load("secret_source")
fed = _load("federation")
bv = _load("backup_vault")


def _plan():
    return {"lane": "light_ingest", "stages": [{
        "stage_id": "echo-hash", "stage_version": "1",
        "units": [{"unit_id": "u0", "content": "hello"}]}]}


@pytest.fixture()
def world(tmp_path):
    """Build one of every real store; return collect_timeline kwargs."""
    jobs = js.JobStore(tmp_path / "jobs.sqlite3")
    running = jobs.create_job(_plan())
    jobs.transition(running["job_id"], "running")
    jobs.create_job({**_plan(), "requires_approval": True})
    jobs.close()

    watch = wt.WatchtowerStore(tmp_path / "watchtower.sqlite3")
    watch.register_source("docs", "local_folder", label="Docs")
    done = watch.start_scan("docs", "test")
    watch.finish_scan(done, "completed", {"seen": 1})
    watch.start_scan("docs", "test")  # left running -> live
    watch.set_schedule("docs", 3600)   # next_scan_at in the future
    watch.close()

    house = lh.LonghouseStore(tmp_path / "longhouse.sqlite3")
    proj = house.create_project("Obs Proj", actor="owner")
    house.set_project_status(proj["id"], "active", actor="owner", evidence="go")
    future = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    house.add_milestone(proj["id"], "Ship it", due_at=future)
    house.close()

    ledger = pv.BudgetLedger(tmp_path / "provider-state")
    ledger.audit({"provider": "ollama", "model": "m1", "job_id": "job-x",
                  "request_id": "req-1", "outcome": "ok"})

    audit = ss.AuditLog(tmp_path / "secret-audit.jsonl")
    audit.record("service.thing", "owner", "granted")

    fstore = fed.FederationStore(tmp_path / "federation.sqlite3")
    key = fstore.create_key("alice", permissions=("read",))
    fstore.audit(key["key_id"], "alice", "search.hybrid", "ok")
    fstore.record_event("document.added", {"document_id": "doc-1"})
    fstore.close()

    backups = tmp_path / "backups"
    backups.mkdir()
    vault = backups / bv.new_vault_name()
    vault.mkdir()
    (vault / "dump.bin").write_bytes(b"x" * 32)
    bv.write_manifest(vault, bv.build_manifest(vault, scope="test", facts={"documents": 2}))

    gen_root = tmp_path / "genroot"
    (gen_root / "generations").mkdir(parents=True)
    created = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    published = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
    rec = {"id": "gen-1", "parent": None, "status": "published",
           "created_at": created, "published_at": published,
           "validated": True, "snapshot_hash": "abc123"}
    (gen_root / "generations" / "gen-1.json").write_text(json.dumps(rec))
    (gen_root / "current.json").write_text(json.dumps({"generation_id": "gen-1"}))

    kwargs = {"jobs_db": tmp_path / "jobs.sqlite3",
              "watchtower_db": tmp_path / "watchtower.sqlite3",
              "longhouse_db": tmp_path / "longhouse.sqlite3",
              "federation_db": tmp_path / "federation.sqlite3",
              "provider_audit_path": ledger.audit_path,
              "secret_audit_path": audit.path,
              "backup_root": backups, "generations_root": gen_root}
    return {"kwargs": kwargs, "tmp": tmp_path, "gen_root": gen_root,
            "jobs_db": tmp_path / "jobs.sqlite3"}


def _by(events, source, type_=None):
    return [e for e in events if e["source_store"] == source
            and (type_ is None or e["type"] == type_)]


# --- timeline collection -----------------------------------------------------

def test_timeline_collects_real_events_from_every_store(world):
    out = obs.collect_timeline(**world["kwargs"])
    events = out["events"]
    assert _by(events, "jobs", "job.queued"), "job transition event missing"
    live = _by(events, "jobs", "job.live")
    assert live and live[0]["taxonomy"] == "live"
    sched = _by(events, "jobs", "job.scheduled")
    assert sched and sched[0]["taxonomy"] == "scheduled"
    scans = _by(events, "watchtower", "source.scan")
    assert {e["taxonomy"] for e in scans} == {"live", "historical"}
    assert _by(events, "watchtower", "source.scan.scheduled")
    assert _by(events, "provider_audit", "provider.audit")
    assert _by(events, "secret_audit", "secret.audit")
    assert _by(events, "federation", "federation.audit")
    assert _by(events, "federation", "federation.event")
    assert _by(events, "longhouse", "longhouse.status")
    assert _by(events, "longhouse", "longhouse.milestone.due")
    assert _by(events, "backups", "backup.created")
    assert _by(events, "generations", "graph.staged")
    assert _by(events, "generations", "graph.published")
    # every event is fully shaped + textually summarised (section 14.4)
    for e in events:
        assert e["taxonomy"] in obs.TAXONOMY
        assert e["summary"] and isinstance(e["detail"], dict)
        datetime.fromisoformat(e["timestamp"])  # ISO, parseable
    # newest first
    stamps = [e["timestamp"] for e in events]
    assert stamps == sorted(stamps, reverse=True)
    # deduped
    assert len({e["event_id"] for e in events}) == len(events)
    statuses = {s["source_store"]: s["status"] for s in out["sources"]}
    assert all(v == "ok" for v in statuses.values()), statuses
    assert out["taxonomy_counts"]["live"] >= 2
    assert out["taxonomy_counts"]["historical"] >= 5
    assert out["taxonomy_counts"]["scheduled"] >= 2
    assert out["taxonomy_counts"]["simulated"] == 0


def test_timeline_taxonomy_filter(world):
    out = obs.collect_timeline(**world["kwargs"], taxonomy="live")
    assert out["events"] and all(e["taxonomy"] == "live" for e in out["events"])
    with pytest.raises(obs.ObservatoryError) as exc:
        obs.collect_timeline(**world["kwargs"], taxonomy="bogus")
    assert exc.value.code == "unknown_taxonomy"


def test_simulated_excluded_by_default_and_never_live(world):
    sim = [{"id": "sim-1", "type": "demo.event", "taxonomy": "simulated",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "summary": "simulated demo"},
           {"id": "sim-2", "type": "demo.event", "simulated": True,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "summary": "flagged simulated"}]
    out = obs.collect_timeline(**world["kwargs"], extra_events=sim)
    assert not _by(out["events"], "extra")
    assert all(e["taxonomy"] != "simulated" for e in out["events"])
    out = obs.collect_timeline(**world["kwargs"], extra_events=sim,
                               include_simulated=True)
    sims = [e for e in out["events"] if e["taxonomy"] == "simulated"]
    assert len(sims) == 2
    assert all(e["taxonomy"] != "live" for e in sims)
    # real collectors never emit simulated
    real = [e for e in out["events"] if e["source_store"] != "extra"]
    assert all(e["taxonomy"] != "simulated" for e in real)


def test_missing_and_empty_sources_are_honest(tmp_path):
    out = obs.collect_timeline(
        jobs_db=tmp_path / "nope.sqlite3", watchtower_db=tmp_path / "nope2.sqlite3",
        longhouse_db=tmp_path / "nope3.sqlite3", federation_db=tmp_path / "nope4.sqlite3",
        provider_audit_path=tmp_path / "nope.jsonl",
        secret_audit_path=tmp_path / "nope5.jsonl",
        backup_root=tmp_path / "no-backups",
        generations_root=tmp_path / "no-gens")
    assert out["events"] == []
    statuses = {s["source_store"]: s["status"] for s in out["sources"]}
    assert statuses["jobs"] == "missing"
    assert statuses["watchtower"] == "missing"
    assert statuses["generations"] == "missing"
    assert all(s["count"] == 0 for s in out["sources"])
    # an existing but empty store reports empty, not missing
    empty = js.JobStore(tmp_path / "empty.sqlite3")
    empty.close()
    out = obs.collect_timeline(jobs_db=tmp_path / "empty.sqlite3",
                               watchtower_db=tmp_path / "x.sqlite3",
                               longhouse_db=tmp_path / "x.sqlite3",
                               federation_db=tmp_path / "x.sqlite3",
                               provider_audit_path=tmp_path / "x.jsonl",
                               secret_audit_path=tmp_path / "x.jsonl",
                               backup_root=tmp_path / "x", generations_root=tmp_path / "x")
    statuses = {s["source_store"]: s["status"] for s in out["sources"]}
    assert statuses["jobs"] == "empty"


def test_malformed_jsonl_lines_are_skipped_not_fatal(tmp_path):
    path = tmp_path / "provider_audit.jsonl"
    good = {"ts": time.time(), "provider": "ollama", "request_id": "r1", "outcome": "ok"}
    path.write_text(json.dumps(good) + "\nnot json at all\n")
    out = obs.collect_timeline(
        jobs_db=tmp_path / "x", watchtower_db=tmp_path / "x",
        longhouse_db=tmp_path / "x", federation_db=tmp_path / "x",
        provider_audit_path=path, secret_audit_path=tmp_path / "x",
        backup_root=tmp_path / "x", generations_root=tmp_path / "x")
    assert len(_by(out["events"], "provider_audit")) == 1
    src = next(s for s in out["sources"] if s["source_store"] == "provider_audit")
    assert "malformed" in src["note"]


def test_cache_serves_stale_on_builder_failure():
    cache = obs.TimelineCache(ttl_s=0.05)
    payload = {"events": [], "sources": []}
    got, stale = cache.get(lambda: payload)
    assert got is payload and stale is False
    time.sleep(0.06)
    def boom():
        raise RuntimeError("store exploded")
    got, stale = cache.get(boom)
    assert got is payload and stale is True
    fresh = obs.TimelineCache(ttl_s=30)
    with pytest.raises(RuntimeError):
        fresh.get(boom)


# --- graph history (opt-in / quiet) ------------------------------------------

def test_graph_history_requires_opt_in(world):
    with pytest.raises(obs.ObservatoryError) as exc:
        obs.graph_history(generations_root=world["gen_root"],
                          jobs_db=world["jobs_db"])
    assert exc.value.code == "opt_in_required"
    out = obs.graph_history(opt_in=True, generations_root=world["gen_root"],
                            jobs_db=world["jobs_db"])
    assert out["count"] == 1 and out["current"] == "gen-1"
    meta = out["generations"][0]
    assert meta["id"] == "gen-1" and meta["status"] == "published"
    assert meta["snapshot_hash"] == "abc123" and meta["taxonomy"] == "historical"


def test_graph_history_quiet_takes_precedence(tmp_path, world):
    store = js.JobStore(tmp_path / "quiet.sqlite3")
    store.set_quiet(enabled=True)
    store.close()
    with pytest.raises(obs.ObservatoryError) as exc:
        obs.graph_history(generations_root=world["gen_root"],
                          jobs_db=tmp_path / "quiet.sqlite3")
    assert exc.value.code == "quiet_mode"
    # an explicit opt-in is the owner's word and is honoured
    out = obs.graph_history(opt_in=True, generations_root=world["gen_root"],
                            jobs_db=tmp_path / "quiet.sqlite3")
    assert out["count"] == 1


def test_graph_history_missing_store_is_honest(tmp_path):
    out = obs.graph_history(opt_in=True, generations_root=tmp_path / "nope",
                            jobs_db=tmp_path / "nope.sqlite3")
    assert out["generations"] == [] and "missing" in out["note"]


# --- DAG builder ---------------------------------------------------------------

def _dag():
    return {"name": "ingest-dag", "version": "1", "stages": [
        {"id": "b", "stage_id": "echo-hash", "stage_version": "1",
         "depends_on": ["a"],
         "options": {"resources": {"cpu": 2, "ram_mb": 512, "vram_mb": 0}}},
        {"id": "a", "stage_id": "echo-hash", "stage_version": "1"}]}


def test_dag_valid_topo_order_and_dry_run():
    norm = obs.validate_dag(_dag())
    assert [s["id"] for s in norm["stages"]] == ["a", "b"]
    out = obs.dry_run_plan(_dag())
    assert out["order"] == ["a", "b"] and out["stage_count"] == 2
    assert out["executes"] is False
    assert out["estimated"]["ram_mb"] == 256 + 512
    assert out["estimated"]["cpu"] == 1.0 + 2.0


@pytest.mark.parametrize("mutate,code", [
    (lambda d: d.update(extra=1), "unknown_field"),
    (lambda d: d["stages"][0].update(extra=1), "unknown_field"),
    (lambda d: d["stages"][0].update(options={"bogus": 1}), "unknown_field"),
    (lambda d: d["stages"][0].update(options={"resources": {"gpu": 1}}), "unknown_field"),
    (lambda d: d["stages"][0].update(stage_id="nope"), "unknown_stage_version"),
    (lambda d: d["stages"][0].update(stage_version="99"), "unknown_stage_version"),
    (lambda d: d["stages"].append(dict(d["stages"][0])), "duplicate_node"),
    (lambda d: d["stages"][0].update(depends_on=["ghost"]), "unknown_dependency"),
    (lambda d: d["stages"][0].update(depends_on=["b"]), "dependency_cycle"),
    (lambda d: d["stages"][1].update(depends_on=["a"]), "dependency_cycle"),
    (lambda d: d.update(stages=[]), "empty_stages"),
    (lambda d: d["stages"][0].update(options={"retry_class": "forever"}), "invalid_retry_class"),
])
def test_dag_refusals(mutate, code):
    defn = _dag()
    mutate(defn)
    with pytest.raises(obs.ObservatoryError) as exc:
        obs.validate_dag(defn)
    assert exc.value.code == code, (mutate, exc.value.code)


# --- quality profiles ----------------------------------------------------------

def test_quality_profiles_deterministic_and_override_recorded():
    a = obs.resolve_quality_profile("balanced", document_id="doc-1")
    b = obs.resolve_quality_profile("balanced", document_id="doc-1")
    strip = lambda d: {k: v for k, v in d.items() if k != "recorded_at"}
    assert strip(a) == strip(b)
    assert a["override_applied"] is False and a["version"] == obs.QUALITY_PROFILES_VERSION
    over = obs.resolve_quality_profile("balanced", document_id="doc-1", override="deep")
    assert over["name"] == "deep" and over["override_applied"] is True
    assert over["document_id"] == "doc-1" and over["recorded_at"]
    over2 = obs.resolve_quality_profile("fast", override={"profile": "research"})
    assert over2["name"] == "research" and over2["override_applied"] is True
    assert set(obs.QUALITY_PROFILES) == {"fast", "balanced", "deep", "research"}


def test_quality_profile_unknown_refused():
    with pytest.raises(obs.ObservatoryError) as exc:
        obs.resolve_quality_profile("turbo")
    assert exc.value.code == "unknown_quality_profile"
    with pytest.raises(obs.ObservatoryError) as exc:
        obs.resolve_quality_profile("fast", version="99")
    assert exc.value.code == "unknown_quality_profile"
    with pytest.raises(obs.ObservatoryError):
        obs.resolve_quality_profile("fast", override="turbo")


# --- claims ---------------------------------------------------------------------

def _claim():
    return {"proposition": "The longhouse keeps project status.",
            "polarity": "asserted", "timestamp": "2026-11-30T00:00:00+00:00",
            "attribution": "owner", "tags": ["quotation"],
            "provenance": {"source_id": "doc-1"}}


def test_claim_valid_carries_honesty_label():
    out = obs.validate_claim(_claim())
    assert out["verification_status"] == "unverified_candidate"
    assert out["honesty"] == obs.SKEIN_EDGE_HONESTY
    assert "heuristic candidate" in out["honesty"]
    assert out["tags"] == ["quotation"]


@pytest.mark.parametrize("mutate,code", [
    (lambda c: c.update(extra=1), "unknown_field"),
    (lambda c: c.update(proposition="  "), "invalid_claim"),
    (lambda c: c.update(polarity="maybe"), "invalid_polarity"),
    (lambda c: c.update(tags=["verified"]), "invalid_tags"),
    (lambda c: c.update(provenance={}), "invalid_provenance"),
    (lambda c: c.update(provenance={"source_id": ""}), "invalid_provenance"),
    (lambda c: c.pop("timestamp"), "invalid_claim"),
    (lambda c: c.pop("attribution"), "invalid_claim"),
])
def test_claim_refusals(mutate, code):
    claim = _claim()
    mutate(claim)
    with pytest.raises(obs.ObservatoryError) as exc:
        obs.validate_claim(claim)
    assert exc.value.code == code
