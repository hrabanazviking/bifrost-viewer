"""H9 — dead-token loud failure.

The .env VIEWER_TOKEN is the security store's legacy key; once its grace
period expires, tooling that trusts it fails silently with 401s. Startup
must log a loud warning naming the live credential source (the store's
launcher_token), without changing auth behaviour and without ever
logging a token value.
"""
import logging

import pytest

import viewer
from security.store import AccessError, SecurityStore

LEGACY = "h9-legacy-token"


@pytest.fixture
def store(tmp_path):
    return SecurityStore(tmp_path / "private", LEGACY, "owner@example.com")


def expire_legacy(store):
    with store.transaction() as db:
        db.execute("UPDATE keys SET expires=0.1 WHERE id='legacy'")


def warnings(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_warning_fires_for_expired_legacy_env_token(store, caplog):
    expire_legacy(store)
    with caplog.at_level(logging.WARNING, logger="bifrost"):
        assert viewer.warn_if_env_token_legacy_expired(store=store, token=LEGACY) is True
    msgs = [r.getMessage() for r in warnings(caplog)]
    assert any("legacy key past its grace period" in m and "launcher_token" in m for m in msgs)
    # the token value itself is never logged
    assert all(LEGACY not in m for m in msgs)


def test_no_warning_for_valid_legacy_token(store, caplog):
    with caplog.at_level(logging.WARNING, logger="bifrost"):
        assert viewer.warn_if_env_token_legacy_expired(store=store, token=LEGACY) is False
    assert warnings(caplog) == []


def test_no_warning_for_owner_token(store, caplog):
    expire_legacy(store)
    with caplog.at_level(logging.WARNING, logger="bifrost"):
        assert viewer.warn_if_env_token_legacy_expired(store=store, token=store.owner_token()) is False
    assert warnings(caplog) == []


def test_no_warning_when_env_token_absent(store, caplog):
    expire_legacy(store)
    with caplog.at_level(logging.WARNING, logger="bifrost"):
        assert viewer.warn_if_env_token_legacy_expired(store=store, token="") is False
    assert warnings(caplog) == []


def test_store_classification(store):
    assert store.is_expired_legacy_token(LEGACY) is False
    assert store.is_expired_legacy_token(store.owner_token()) is False
    assert store.is_expired_legacy_token("") is False
    assert store.is_expired_legacy_token("unknown-token") is False
    expire_legacy(store)
    assert store.is_expired_legacy_token(LEGACY) is True
    assert store.is_expired_legacy_token(store.owner_token()) is False


def test_auth_behaviour_unchanged(store, caplog):
    # valid legacy token still authenticates before expiry
    assert store.authenticate(LEGACY).scopes == {"read"}
    expire_legacy(store)
    # warning fires, and auth still rejects the expired token exactly as before
    with caplog.at_level(logging.WARNING, logger="bifrost"):
        assert viewer.warn_if_env_token_legacy_expired(store=store, token=LEGACY) is True
    with pytest.raises(AccessError):
        store.authenticate(LEGACY)
    # owner credential unaffected
    assert store.authenticate(store.owner_token()).scopes == {"read", "ingest", "admin"}
