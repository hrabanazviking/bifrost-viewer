"""Tests for H4 — kg_extract self-correction (kg_extract.py).

Fixtures are shaped like the 2026-11-02/03 November failures and
the Phase A robustness P3 finding: fenced JSON, prose-wrapped JSON,
valid JSON with wrong semantics, truncated JSON, empty replies.
A fake fetch (scripted model replies) and a fake store prove the
invariants with NO live model and NO live DB:
  * only validated payloads ever reach the store;
  * a chunk that fails once and succeeds on the re-ask is stored
    and counted repaired;
  * a permanently malformed chunk is quarantined, with its reason,
    after bounded attempts — never silently skipped, never
    retried forever.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "kg_extract", REPO / "kg_extract.py")
kg = importlib.util.module_from_spec(SPEC)
sys.modules["kg_extract"] = kg
SPEC.loader.exec_module(kg)

VALID = json.dumps({
    "entities": [
        {"name": "Odin", "kind": "deity"},
        {"name": "Gungnir", "kind": "artifact"},
    ],
    "relations": [
        {"subject": "Odin", "predicate": "wields", "object": "Gungnir"},
    ],
})
FENCED = "```json\n" + VALID + "\n```"
PROSE_WRAPPED = "Here is the extraction you asked for:\n" + VALID + "\nHope that helps!"
BAD_KIND = json.dumps({
    "entities": [{"name": "Odin", "kind": "wizard"}],
    "relations": [],
})
BAD_PREDICATE = json.dumps({
    "entities": [
        {"name": "Odin", "kind": "deity"},
        {"name": "Asgard", "kind": "place"},
    ],
    "relations": [
        {"subject": "Odin", "predicate": "hangs_out_in", "object": "Asgard"},
    ],
})
DANGLING_ENDPOINT = json.dumps({
    "entities": [{"name": "Odin", "kind": "deity"}],
    "relations": [
        {"subject": "Odin", "predicate": "wields", "object": "Gungnir"},
    ],
})
TRUNCATED = VALID[: len(VALID) // 2]
EMPTY = "   "
MISSING_KEYS = json.dumps({"entities": []})
NOT_AN_OBJECT = json.dumps([1, 2, 3])

ALL_BAD = [PROSE_WRAPPED, BAD_KIND, BAD_PREDICATE, DANGLING_ENDPOINT,
           TRUNCATED, EMPTY, MISSING_KEYS, NOT_AN_OBJECT]


class FakeFetch:
    """Scripted model replies; records the repair hints it was given."""
    def __init__(self, replies):
        self.replies = list(replies)
        self.hints = []

    def __call__(self, text, repair_error=None):
        self.hints.append(repair_error)
        if len(self.replies) > 1:
            return self.replies.pop(0)
        return self.replies[0]


class FakeStore:
    def __init__(self):
        self.stored = []

    def store(self, parsed):
        # The store boundary re-validates: nothing invalid may arrive.
        assert kg.validate_payload(parsed) == [], parsed
        self.stored.append(parsed)


def run_chunk(replies):
    """Drive process_chunk the way worker() does, into a FakeStore."""
    fetch = FakeFetch(replies)
    store = FakeStore()
    parsed, outcome, error, raw = kg.process_chunk("excerpt", fetch)
    if parsed is not None:
        store.store(parsed)
    return fetch, store, outcome, error, raw


# --- strict parse -----------------------------------------------------

def test_fenced_json_parses():
    parsed = kg.parse_response(FENCED)
    assert parsed["entities"][0]["name"] == "Odin"
    assert kg.validate_payload(parsed) == []


def test_plain_valid_json_parses():
    assert kg.parse_response(VALID)["relations"][0]["predicate"] == "wields"


@pytest.mark.parametrize("raw", ALL_BAD)
def test_invalid_replies_are_rejected(raw):
    with pytest.raises(ValueError):
        kg.parse_response(raw)


def test_prose_wrapped_json_is_not_regex_rescued():
    # The old parser extracted the first {...} from prose and stored
    # it. The strict parser must refuse the whole reply instead.
    with pytest.raises(ValueError):
        kg.parse_response(PROSE_WRAPPED)


def test_case_variants_of_allowed_kinds_pass():
    raw = json.dumps({
        "entities": [{"name": "Odin", "kind": "Deity"},
                     {"name": "Gungnir", "kind": "ARTIFACT"}],
        "relations": [{"subject": "Odin", "predicate": "Wields",
                       "object": "Gungnir"}],
    })
    parsed = kg.parse_response(raw)
    assert parsed["entities"][0]["kind"] == "deity"
    assert parsed["relations"][0]["predicate"] == "wields"


# --- repair ladder ------------------------------------------------------

def test_valid_first_attempt_is_stored_not_repaired():
    fetch, store, outcome, error, raw = run_chunk([VALID])
    assert outcome == "stored"
    assert len(store.stored) == 1
    assert fetch.hints == [None]  # no re-ask happened


def test_fail_once_then_repaired_on_reask():
    fetch, store, outcome, error, raw = run_chunk([TRUNCATED, VALID])
    assert outcome == "repaired"
    assert len(store.stored) == 1
    # The re-ask carried the first failure's validation error text.
    assert fetch.hints[0] is None
    assert fetch.hints[1] and "invalid JSON" in fetch.hints[1]


def test_fenced_reply_stored_via_ladder():
    fetch, store, outcome, error, raw = run_chunk([FENCED])
    assert outcome == "stored"
    assert len(store.stored) == 1


@pytest.mark.parametrize("raw", ALL_BAD)
def test_no_invalid_record_reaches_store(raw):
    fetch, store, outcome, error, raw2 = run_chunk([raw, raw])
    assert outcome == "failed"
    assert error  # a reason is always produced
    assert store.stored == []  # ZERO invalid records stored
    assert len(fetch.hints) == 2  # exactly one re-ask, then stop


# --- bounded retry + quarantine state machine ---------------------------

def test_failure_status_boundary():
    assert kg.failure_status(1) == "failed"
    assert kg.failure_status(kg.MAX_ATTEMPTS - 1) == "failed"
    assert kg.failure_status(kg.MAX_ATTEMPTS) == "quarantined"


def test_retryable_selection_rule():
    assert kg.is_retryable(None, 0) is True            # never attempted
    assert kg.is_retryable("failed", 1) is True       # attempts left
    assert kg.is_retryable("failed", kg.MAX_ATTEMPTS) is False
    assert kg.is_retryable("quarantined", 1) is False  # never reselected
    assert kg.is_retryable("done", 0) is False


def test_permanently_malformed_chunk_ends_quarantined():
    """Simulate run-after-run reselection with the module's own rule:
    the chunk is retried while attempts remain, then quarantined
    with a durable record — and never selected again."""
    store = FakeStore()
    status, attempts, record = None, 0, None
    rounds = 0
    while kg.is_retryable(status, attempts):
        rounds += 1
        assert rounds <= kg.MAX_ATTEMPTS  # bounded: cannot loop forever
        fetch = FakeFetch([TRUNCATED])
        parsed, outcome, error, raw = kg.process_chunk("excerpt", fetch)
        assert parsed is None and store.stored == []
        attempts += 1
        status = kg.failure_status(attempts)
        if status == "quarantined":
            record = kg.quarantine_record(42, attempts, error, raw)
    assert rounds == kg.MAX_ATTEMPTS
    assert status == "quarantined"
    assert record["chunk_id"] == 42
    assert record["attempts"] == kg.MAX_ATTEMPTS
    assert "invalid JSON" in record["last_error"]
    assert record["reply_sha256"] == hashlib.sha256(
        TRUNCATED.encode()).hexdigest()
    assert store.stored == []


def test_transient_failure_chunk_succeeds_on_a_later_run():
    # Round 1 fails both attempts; the chunk stays retryable.
    fetch, store, outcome, error, raw = run_chunk([BAD_KIND, BAD_KIND])
    assert outcome == "failed"
    assert kg.is_retryable("failed", 1)
    # Round 2 (a later run reselected it): model now answers well.
    fetch2, store2, outcome2, error2, raw2 = run_chunk([VALID])
    assert outcome2 == "stored"
    assert len(store2.stored) == 1


def test_quarantine_record_hashes_never_stores_raw():
    rec = kg.quarantine_record(7, 3, "boom", "x" * 100000)
    assert len(rec["reply_sha256"]) == 64
    assert "x" * 100 not in json.dumps(rec)
