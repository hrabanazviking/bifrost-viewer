"""Tests for S-017 Secret capability interface (scripts/secret_source.py).

Roadmap section 12.2 verification: "Canary never leaked". A fake
canary credential is planted through the local provider and every
observable surface is swept for it.
"""
from __future__ import annotations

import io
import json
import logging
import os
import stat
import sys
import traceback
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import secret_source as ss  # noqa: E402

CANARY = "CANARY-SECRET-9f27d1-do-not-leak"
CANARY2 = "CANARY-SECRET-ROTATED-51ab"
PAST = "2000-01-01T00:00:00+00:00"
FUTURE = "2999-01-01T00:00:00+00:00"


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("CANARY_ENV_A", CANARY)
    monkeypatch.setenv("CANARY_ENV_B", CANARY2)
    refs = tmp_path / "state" / "secret-refs.json"
    audit = tmp_path / "state" / "secret-audit.jsonl"
    v = ss.LocalSecretProvider(refs, audit)
    v.register_capability("openrouter.credential", ref_kind="env",
                          ref_target="CANARY_ENV_A", scopes=["inference"],
                          actor="owner")
    v.register_capability("google.oauth", ref_kind="env",
                          ref_target="CANARY_ENV_A", scopes=["export"],
                          expires_at=PAST, actor="owner")
    return v


def test_capability_use_success_and_metadata_only(vault):
    seen = {}
    out = vault.use_capability("openrouter.credential",
                               lambda v: seen.update(v=v) or "len-ok",
                               actor="worker", scope="inference")
    assert out == "len-ok" and seen["v"] == CANARY  # transient, in-process only
    assert vault.invoke("openrouter.credential", lambda v: v == CANARY,
                        actor="worker", scope="inference") is True
    caps = vault.list_capabilities()
    assert {c["capability_id"] for c in caps} == {"openrouter.credential", "google.oauth"}
    blob = json.dumps(caps)
    assert CANARY not in blob and "CANARY_ENV_A" not in blob  # no values, no targets


def test_no_value_returning_api_exists(vault):
    forbidden = ("get_all_secrets", "get_secret", "get_secrets", "list_secrets",
                 "dump_secrets", "export_secrets", "all_secrets", "reveal")
    for name in forbidden:
        assert not hasattr(ss.LocalSecretProvider, name), name
        assert not hasattr(ss.SecretVault, name), name
        assert not hasattr(ss.KistaProvider, name), name
    for cls in (ss.LocalSecretProvider, ss.SecretVault, ss.KistaProvider):
        for attr in dir(cls):
            assert "all_secret" not in attr and not attr.startswith("get_secret")


def test_error_codes_denied_expired_notfound_locked_unavailable(vault, monkeypatch):
    with pytest.raises(ss.SecretError) as e:
        vault.use_capability("nope.missing", lambda v: v, actor="w")
    assert e.value.code == "capability_not_found"
    with pytest.raises(ss.SecretError) as e:
        vault.use_capability("openrouter.credential", lambda v: v,
                             actor="w", scope="wrong-scope")
    assert e.value.code == "capability_denied"
    with pytest.raises(ss.SecretError) as e:
        vault.use_capability("google.oauth", lambda v: v, actor="w", scope="export")
    assert e.value.code == "capability_expired"
    vault.lock()
    with pytest.raises(ss.SecretError) as e:
        vault.use_capability("openrouter.credential", lambda v: v,
                             actor="w", scope="inference")
    assert e.value.code == "vault_locked"
    vault.unlock()
    monkeypatch.delenv("CANARY_ENV_A")
    with pytest.raises(ss.SecretError) as e:
        vault.use_capability("openrouter.credential", lambda v: v,
                             actor="w", scope="inference")
    assert e.value.code == "secret_unavailable"
    for exc_code in ("capability_not_found", "capability_denied", "capability_expired",
                     "vault_locked", "secret_unavailable"):
        assert exc_code in ss.ERROR_CODES
    assert "vault_unavailable" in ss.ERROR_CODES


def test_file_reference_and_rotation(vault, tmp_path, monkeypatch):
    secret_file = tmp_path / "protected" / "tok.txt"
    secret_file.parent.mkdir(parents=True)
    secret_file.write_text(CANARY + "\n")
    os.chmod(secret_file, 0o600)
    vault.register_capability("file.thing", ref_kind="file",
                              ref_target=str(secret_file), scopes=["s"], actor="o")
    assert vault.use_capability("file.thing", lambda v: v == CANARY,
                                actor="w", scope="s") is True
    meta = vault.rotate_capability("openrouter.credential",
                                   new_ref_target="CANARY_ENV_B", actor="owner")
    assert meta["version"] == 2
    assert vault.use_capability("openrouter.credential", lambda v: v == CANARY2,
                                actor="w", scope="inference") is True
    outcomes = [e["outcome"] for e in vault.audit.read_all()]
    assert "rotated" in outcomes
    with pytest.raises(ss.SecretError) as e:
        vault.rotate_capability("ghost.cap", new_ref_target="X")
    assert e.value.code == "capability_not_found"


def test_refs_store_mode_and_references_only(vault):
    mode = stat.S_IMODE(os.stat(vault.refs_path).st_mode)
    assert mode == 0o600, oct(mode)
    raw = vault.refs_path.read_bytes()
    assert b"CANARY_ENV_A" in raw  # the reference (a name) is stored
    assert CANARY.encode() not in raw and CANARY2.encode() not in raw  # never values


def test_audit_records_metadata_never_value(vault):
    vault.use_capability("openrouter.credential", lambda v: "ok",
                         actor="worker", scope="inference")
    entries = vault.audit.read_all()
    used = [e for e in entries if e["outcome"] == "used"]
    assert used and used[-1]["capability_id"] == "openrouter.credential"
    assert used[-1]["actor"] == "worker" and used[-1]["timestamp"]
    assert CANARY not in vault.audit.path.read_text()


def test_kista_slot_unavailable_cleanly(tmp_path):
    k = ss.KistaProvider(tmp_path / "kista-audit.jsonl")
    if not k.available():
        with pytest.raises(ss.SecretError) as e:
            k.use_capability("kista.thing", lambda v: v, actor="w")
        assert e.value.code == "kista_unavailable" and "kista_unavailable" in ss.ERROR_CODES
    assert k.list_capabilities() == []
    assert CANARY not in repr(k)


def test_redact_and_payload_and_safe_run(vault):
    assert CANARY not in ss.redact(f"token={CANARY} ok", [CANARY])
    payload = ss.serialize_job_payload({"job": "x", "note": f"uses {CANARY}"}, [CANARY])
    assert CANARY not in payload and json.loads(payload)["job"] == "x"
    # child echoes its stdin back: captured output must be redacted
    out = ss.safe_run([sys.executable, "-c",
                       "import sys; sys.stdout.write(sys.stdin.read());"
                       " sys.stderr.write(sys.stdin.read() if False else 'err')"],
                      secret=CANARY, secret_via="stdin")
    assert out["returncode"] == 0 and CANARY not in out["stdout"] and CANARY not in out["stderr"]
    out2 = ss.safe_run([sys.executable, "-c", "print('clean')"], secret=CANARY, secret_via="none")
    assert out2["stdout"].strip() == "clean"
    with pytest.raises(ss.SecretError):
        ss.safe_run([sys.executable, "-c", "pass", CANARY], secret=CANARY)


def test_canary_never_leaked_anywhere(vault, tmp_path, monkeypatch, caplog):
    """Section 12.2: sweep every observable surface for the canary."""
    surfaces: dict[str, str] = {}
    # success path (consumer deliberately echoes the value back)
    echoed = vault.use_capability("openrouter.credential",
                                  lambda v: f"echo:{v}",
                                  actor="worker", scope="inference")
    surfaces["consumer_echo_return"] = str(echoed)
    # denied / expired / not-found / unavailable paths + tracebacks
    monkeypatch.setenv("CANARY_ENV_A", CANARY)
    calls = [
        ("openrouter.credential", "bad-scope"),
        ("google.oauth", "export"),
        ("ghost.cap", None),
    ]
    tb_text = []
    for cap_id, scope in calls:
        try:
            vault.use_capability(cap_id, lambda v: v, actor="w", scope=scope)
        except ss.SecretError:
            tb_text.append(traceback.format_exc())
    # consumer that raises with the value in its own message
    def boom(v):
        raise RuntimeError(f"inner failure with {v}")
    try:
        vault.use_capability("openrouter.credential", boom,
                             actor="w", scope="inference")
    except ss.SecretError as exc:
        tb_text.append(traceback.format_exc())
        surfaces["wrapped_error"] = f"{exc} {exc.code} {exc.message!r}"
    surfaces["tracebacks"] = "\n".join(tb_text)
    # logging surface
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("secret-test").info("attempt for openrouter.credential by worker")
        try:
            vault.use_capability("openrouter.credential", lambda v: v,
                                 actor="w", scope="bad")
        except ss.SecretError:
            logging.getLogger("secret-test").exception("denied (code only)")
    surfaces["log_records"] = "\n".join(r.getMessage() for r in caplog.records)
    # subprocess capture (child prints stdin + env)
    out = ss.safe_run([sys.executable, "-c",
                       "import os,sys; print(sys.stdin.read());"
                       " print(os.environ.get('CANARY_ENV_A',''))"],
                      secret=CANARY, secret_via="stdin",
                      extra_secrets=[os.environ.get("CANARY_ENV_A", "")])
    surfaces["subprocess"] = out["stdout"] + out["stderr"]
    # serialized job payload
    surfaces["job_payload"] = ss.serialize_job_payload(
        {"capability": "openrouter.credential", "debug": CANARY}, [CANARY])
    # repr / str surfaces
    surfaces["reprs"] = repr(vault) + str(vault) + repr(vault.audit) + repr(ss.KistaProvider())
    # on-disk surfaces: reference store + audit log bytes
    surfaces["refs_file"] = vault.refs_path.read_bytes().decode("utf-8", "replace")
    surfaces["audit_file"] = vault.audit.path.read_bytes().decode("utf-8", "replace")
    for name, text in surfaces.items():
        assert CANARY not in text, f"canary leaked into {name}"
        assert CANARY2 not in text, f"canary2 leaked into {name}"


def test_no_rag_facing_surface(vault):
    # The module exposes no search/ingest integration at all.
    for name in ("search", "ingest", "query", "retrieve_documents", "embed"):
        assert not hasattr(ss, name), name
        assert not hasattr(ss.LocalSecretProvider, name), name
    src = Path(ss.__file__).read_text()
    assert "import viewer" not in src and "from viewer" not in src
    assert "import ingest" not in src


def test_consumer_return_redacted_and_buffer_pattern(vault):
    # A consumer returning the raw value gets a redacted result back.
    out = vault.use_capability("openrouter.credential", lambda v: v,
                               actor="w", scope="inference")
    assert CANARY not in out and ss.REDACTED in out
    # Ephemeral buffer helper actually overwrites.
    buf = bytearray(b"sensitive")
    ss._wipe(buf)
    assert bytes(buf) == b"\x00" * 9
