"""Bifrost Secret capability interface (S-017).

Roadmap slice S-017 (Phase 9; roadmap section 12.1/12.2 and 19 S-017;
verification = "Canary never leaked").

Design (mirrors scripts/longhouse.py / providers.py style):
* CAPABILITY-ONLY API. A consumer never receives a secret by asking
  for it. Instead a privileged in-process consumer callable is handed
  the value transiently inside :meth:`use_capability` /
  :meth:`invoke`, and the backing buffer is overwritten afterwards.
  There is deliberately NO ``get_all_secrets``, NO list-values method
  and NO method that returns secret values at all; the only listing
  surface returns capability *metadata* (id, scopes, expiry, version)
  -- never values, never reference targets.
* The built-in provider stores only *references* (an environment
  variable NAME or a protected file PATH) in a JSON file OUTSIDE the
  repo: ``BIFROST_SECRET_REFS`` when set, else
  ``$XDG_STATE_HOME/bifrost/secret-refs.json``. The file is created
  with mode 0600 and the mode is re-enforced on every open. Values
  are resolved at call time only, from the named env var or file.
  Values are never written to the reference store.
* Kista is an optional provider slot (:class:`KistaProvider`). When
  Kista is not installed it reports ``kista_unavailable`` cleanly;
  the core works without it. Nothing here installs anything.
* Values never enter argv, serialized job payloads, logs, tracebacks
  or subprocess environment captures: :func:`redact` scrubs known
  values from text, :func:`safe_run` passes a secret to a child only
  via stdin (or not at all) and redacts captured output, and
  :func:`serialize_job_payload` redacts before serializing.
  :class:`SecretError` messages never embed a value.
* Every capability use (success, denied, expired, error, rotation)
  is appended to an audit log OUTSIDE the repo (JSONL;
  ``BIFROST_SECRET_AUDIT`` or beside the reference store):
  capability id, actor, timestamp, outcome -- NEVER the value.
* Ephemeral clearing: resolved values live in a ``bytearray`` that is
  overwritten with zeros after use. Honest limit: CPython may keep
  other copies (the decoded ``str`` handed to the consumer, interned
  strings, allocator arenas), so this is best-effort hygiene, NOT a
  zeroization guarantee.
* Errors are :class:`SecretError` with a stable ``.code``:
  capability_not_found, capability_denied, capability_expired,
  vault_locked, vault_unavailable, secret_unavailable, plus
  kista_unavailable for the optional provider slot.
* This module has NO search/ingest/RAG integration: nothing here is
  reachable from the corpus surfaces.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

ERROR_CODES = (
    "capability_not_found", "capability_denied", "capability_expired",
    "vault_locked", "vault_unavailable", "secret_unavailable",
    "kista_unavailable", "invalid_capability", "invalid_reference",
)
REDACTED = "***REDACTED***"


class SecretError(Exception):
    """Error with a stable machine-readable code. Never carries a value."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def __repr__(self) -> str:  # message only; values are never in it
        return f"SecretError({self.code!r}, {self.message!r})"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def resolve_refs_path() -> Path:
    configured = os.environ.get("BIFROST_SECRET_REFS")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost" / "secret-refs.json"


def resolve_audit_path(refs_path: Path | None = None) -> Path:
    configured = os.environ.get("BIFROST_SECRET_AUDIT")
    if configured:
        return Path(configured).expanduser()
    base = refs_path if refs_path is not None else resolve_refs_path()
    return base.parent / "secret-audit.jsonl"


def _enforce_mode(path: Path, mode: int = 0o600) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _wipe(buf: bytearray) -> None:
    """Best-effort overwrite of a mutable buffer (no zeroization guarantee)."""
    for i in range(len(buf)):
        buf[i] = 0


def redact(text: Any, secrets: Any) -> Any:
    """Replace every known secret value in *text* with REDACTED.

    Accepts str/bytes and an iterable of str/bytes secrets. Returns the
    same type it was given. Empty/short (<4 char) secrets are skipped
    to avoid destroying unrelated text.
    """
    if text is None:
        return None
    values = []
    for s in (secrets or []):
        if isinstance(s, (bytes, bytearray)):
            s = bytes(s).decode("utf-8", "ignore")
        if isinstance(s, str) and len(s) >= 4:
            values.append(s)
    if isinstance(text, (bytes, bytearray)):
        out = bytes(text)
        for v in values:
            out = out.replace(v.encode("utf-8", "ignore"), REDACTED.encode())
        return out
    out = str(text)
    for v in values:
        out = out.replace(v, REDACTED)
    return out


def serialize_job_payload(payload: Any, secrets: Any = ()) -> str:
    """Serialize a job payload to JSON with known secrets redacted first.

    Job payloads must never carry secret values; anything matching a
    known secret is replaced before serialization.
    """
    def _clean(obj: Any) -> Any:
        if isinstance(obj, str):
            return redact(obj, secrets)
        if isinstance(obj, dict):
            return {str(k): _clean(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_clean(v) for v in obj]
        return obj
    return json.dumps(_clean(payload), default=str)


def safe_run(argv: list[str], *, secret: bytes | bytearray | str | None = None,
             secret_via: str = "stdin", timeout: float = 30.0,
             extra_secrets: Any = ()) -> dict[str, Any]:
    """Run a subprocess without ever leaking a secret.

    The secret is NEVER placed in argv and NEVER added to the child
    environment. With ``secret_via='stdin'`` it is written to the
    child's stdin only; with ``'none'`` it is not passed at all.
    Captured stdout/stderr are redacted before being returned.
    """
    if secret_via not in ("stdin", "none"):
        raise SecretError("invalid_reference", "secret_via must be 'stdin' or 'none'")
    argv = [str(a) for a in argv]
    secret_bytes = b""
    if isinstance(secret, str):
        secret_bytes = secret.encode()
    elif isinstance(secret, (bytes, bytearray)):
        secret_bytes = bytes(secret)
    known = list(extra_secrets or ())
    if secret_bytes:
        known.append(secret_bytes)
        for a in argv:  # defence in depth: refuse a secret baked into argv
            if secret_bytes.decode("utf-8", "ignore") and secret_bytes.decode("utf-8", "ignore") in a:
                raise SecretError("capability_denied",
                                  "refusing to place a secret value in argv")
    env = dict(os.environ)  # inherited env only; the secret is never added
    stdin_data = secret_bytes if (secret_via == "stdin" and secret_bytes) else None
    try:
        proc = subprocess.run(argv, input=stdin_data, capture_output=True,
                              timeout=timeout, env=env)
        return {"returncode": proc.returncode,
                "stdout": redact(proc.stdout.decode("utf-8", "replace"), known),
                "stderr": redact(proc.stderr.decode("utf-8", "replace"), known)}
    except FileNotFoundError:
        raise SecretError("vault_unavailable", f"command not found: {argv[0]!r}") from None
    except subprocess.TimeoutExpired:
        raise SecretError("vault_unavailable", "subprocess timed out") from None


class AuditLog:
    """Append-only JSONL audit log. Records metadata only, never values."""

    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else resolve_audit_path()

    def record(self, capability_id: str, actor: str | None, outcome: str,
               detail: str | None = None) -> dict[str, Any]:
        entry = {"capability_id": capability_id, "actor": actor,
                 "timestamp": _now_iso(), "outcome": outcome}
        if detail:
            entry["detail"] = detail  # callers pass codes/labels only
        self.path.parent.mkdir(parents=True, exist_ok=True)
        created = not self.path.exists()
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        if created:
            _enforce_mode(self.path)
        return entry

    def read_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    def __repr__(self) -> str:
        return f"AuditLog(path={self.path.name!r})"


@runtime_checkable
class SecretSource(Protocol):
    """Capability-only secret source.

    The ONLY way to touch a value is to hand a privileged in-process
    consumer to use_capability/invoke; the value exists transiently
    inside that call. There is no accessor that returns a value, and
    no method that enumerates values.
    """

    def use_capability(self, capability_id: str,
                       consumer: Callable[[str], Any], *,
                       actor: str | None = None,
                       scope: str | None = None) -> Any: ...

    def invoke(self, capability_id: str,
               consumer: Callable[[str], Any], *,
               actor: str | None = None,
               scope: str | None = None) -> Any: ...

    def list_capabilities(self) -> list[dict[str, Any]]: ...


class LocalSecretProvider:
    """Protected local secret-REFERENCE provider.

    Stores references only (env var name / protected file path) in a
    0600 JSON file outside the repo. Values are resolved at call time.
    """

    def __init__(self, refs_path: Path | str | None = None,
                 audit_path: Path | str | None = None):
        self.refs_path = (Path(refs_path) if refs_path is not None
                          else resolve_refs_path())
        self.audit = AuditLog(audit_path if audit_path is not None
                              else resolve_audit_path(self.refs_path))
        self._locked = False

    # -- store plumbing (references only; values never land here) ------
    def _load(self) -> dict[str, Any]:
        if not self.refs_path.exists():
            return {"capabilities": {}}
        _enforce_mode(self.refs_path)
        try:
            data = json.loads(self.refs_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SecretError("vault_unavailable",
                              "secret reference store is unreadable") from None
        if not isinstance(data, dict) or not isinstance(data.get("capabilities"), dict):
            raise SecretError("vault_unavailable",
                              "secret reference store is malformed") from None
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.refs_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.refs_path.with_suffix(self.refs_path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
        os.replace(tmp, self.refs_path)
        _enforce_mode(self.refs_path)

    # -- registry ------------------------------------------------------
    def register_capability(self, capability_id: str, *, ref_kind: str,
                            ref_target: str, scopes: Any = (),
                            expires_at: str | None = None,
                            description: str | None = None,
                            actor: str | None = None) -> dict[str, Any]:
        if not capability_id or "." not in capability_id:
            raise SecretError("invalid_capability",
                              "capability_id must look like 'service.thing'")
        if ref_kind not in ("env", "file"):
            raise SecretError("invalid_reference", "ref_kind must be 'env' or 'file'")
        if not ref_target:
            raise SecretError("invalid_reference", "a reference target is required")
        data = self._load()
        existing = data["capabilities"].get(capability_id)
        cap = {"capability_id": capability_id, "ref_kind": ref_kind,
               "ref_target": ref_target, "scopes": sorted(set(scopes or ())),
               "expires_at": expires_at, "description": description,
               "version": int(existing["version"]) + 1 if existing else 1,
               "created_at": existing["created_at"] if existing else _now_iso(),
               "updated_at": _now_iso()}
        data["capabilities"][capability_id] = cap
        self._save(data)
        self.audit.record(capability_id, actor, "registered",
                          detail=f"version={cap['version']}")
        return self._metadata(cap)

    @staticmethod
    def _metadata(cap: dict[str, Any]) -> dict[str, Any]:
        # Metadata only: never the reference target, never a value.
        return {"capability_id": cap["capability_id"],
                "scopes": list(cap.get("scopes") or []),
                "expires_at": cap.get("expires_at"),
                "version": cap.get("version", 1),
                "description": cap.get("description")}

    def list_capabilities(self) -> list[dict[str, Any]]:
        data = self._load()
        return [self._metadata(c) for c in
                sorted(data["capabilities"].values(),
                       key=lambda c: c["capability_id"])]

    def rotate_capability(self, capability_id: str, *, new_ref_target: str,
                          ref_kind: str | None = None,
                          expires_at: str | None = ...,
                          actor: str | None = None) -> dict[str, Any]:
        """Rotation = replace the reference target, bump version, audit."""
        data = self._load()
        cap = data["capabilities"].get(capability_id)
        if cap is None:
            raise SecretError("capability_not_found",
                              f"no capability {capability_id!r}")
        cap["ref_target"] = new_ref_target
        if ref_kind is not None:
            if ref_kind not in ("env", "file"):
                raise SecretError("invalid_reference", "ref_kind must be 'env' or 'file'")
            cap["ref_kind"] = ref_kind
        if expires_at is not ...:
            cap["expires_at"] = expires_at  # type: ignore[assignment]
        cap["version"] = int(cap.get("version", 1)) + 1
        cap["updated_at"] = _now_iso()
        self._save(data)
        self.audit.record(capability_id, actor, "rotated",
                          detail=f"version={cap['version']}")
        return self._metadata(cap)

    def revoke_capability(self, capability_id: str, *,
                          actor: str | None = None) -> None:
        data = self._load()
        if capability_id not in data["capabilities"]:
            raise SecretError("capability_not_found",
                              f"no capability {capability_id!r}")
        del data["capabilities"][capability_id]
        self._save(data)
        self.audit.record(capability_id, actor, "revoked")

    # -- lock state ------------------------------------------------------
    def lock(self) -> None:
        self._locked = True

    def unlock(self) -> None:
        self._locked = False

    @property
    def locked(self) -> bool:
        return self._locked

    # -- resolution + capability use ------------------------------------
    def _resolve(self, cap: dict[str, Any]) -> bytearray:
        """Resolve a reference at call time into a wipeable buffer."""
        if cap["ref_kind"] == "env":
            raw = os.environ.get(cap["ref_target"])
            if raw is None or raw == "":
                raise SecretError("secret_unavailable",
                                  "referenced environment value is not set")
            return bytearray(raw.encode("utf-8"))
        path = Path(cap["ref_target"]).expanduser()
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            raise SecretError("secret_unavailable",
                              "referenced secret file is unreadable") from None
        value = raw_bytes.strip()  # strip one trailing newline class of padding
        if not value:
            raise SecretError("secret_unavailable",
                              "referenced secret file is empty")
        return bytearray(value)

    def _check(self, capability_id: str, scope: str | None) -> dict[str, Any]:
        if self._locked:
            raise SecretError("vault_locked", "the secret vault is locked")
        data = self._load()
        cap = data["capabilities"].get(capability_id)
        if cap is None:
            raise SecretError("capability_not_found",
                              f"no capability {capability_id!r}")
        expires = _parse_iso(cap.get("expires_at"))
        if expires is not None and datetime.now(timezone.utc) >= expires:
            raise SecretError("capability_expired",
                              f"capability {capability_id!r} has expired")
        scopes = cap.get("scopes") or []
        if scopes and scope not in scopes:
            raise SecretError("capability_denied",
                              f"consumer scope {scope!r} is not allowed for "
                              f"capability {capability_id!r}")
        return cap

    def use_capability(self, capability_id: str,
                       consumer: Callable[[str], Any], *,
                       actor: str | None = None,
                       scope: str | None = None) -> Any:
        """Hand the value to *consumer* transiently, inside this process.

        The consumer's return value is passed back, redacted if it
        happens to embed the secret. The backing bytearray is wiped
        in all paths. Errors are audited by code only.
        """
        try:
            cap = self._check(capability_id, scope)
        except SecretError as exc:
            self.audit.record(capability_id, actor, "denied" if exc.code == "capability_denied" else "error", detail=exc.code)
            raise
        buf = bytearray()
        try:
            buf = self._resolve(cap)
            value = bytes(buf).decode("utf-8", "replace")
            result = consumer(value)
            if isinstance(result, str) and value and value in result:
                result = redact(result, [value])
            self.audit.record(capability_id, actor, "used")
            return result
        except SecretError as exc:
            self.audit.record(capability_id, actor, "error", detail=exc.code)
            raise
        except Exception as exc:  # consumer failure: re-raise value-free
            self.audit.record(capability_id, actor, "error",
                              detail=type(exc).__name__)
            raise SecretError("secret_unavailable",
                              f"consumer failed ({type(exc).__name__})") from None
        finally:
            _wipe(buf)

    def invoke(self, capability_id: str, consumer: Callable[[str], Any], *,
               actor: str | None = None, scope: str | None = None) -> Any:
        return self.use_capability(capability_id, consumer, actor=actor, scope=scope)

    def __repr__(self) -> str:
        try:
            n = len(self._load()["capabilities"])
        except SecretError:
            n = -1
        return f"LocalSecretProvider(capabilities={n}, locked={self._locked})"

    __str__ = __repr__


class KistaProvider:
    """Optional Kista provider slot (capability-only).

    Kista is NOT installed on this host and this class never installs
    it. When unavailable, every capability use reports
    ``kista_unavailable`` cleanly and the rest of the system is
    unaffected.
    """

    def __init__(self, audit_path: Path | str | None = None):
        self.audit = AuditLog(audit_path) if audit_path is not None else AuditLog()

    @staticmethod
    def available() -> bool:
        return (importlib.util.find_spec("kista") is not None
                or shutil.which("kista") is not None)

    def use_capability(self, capability_id: str,
                       consumer: Callable[[str], Any], *,
                       actor: str | None = None,
                       scope: str | None = None) -> Any:
        if not self.available():
            self.audit.record(capability_id, actor, "error",
                              detail="kista_unavailable")
            raise SecretError("kista_unavailable",
                              "Kista is not installed on this host")
        # Kista present but no bridge is wired in this slice: fail
        # closed, value-free, rather than improvising a retrieval path.
        raise SecretError("kista_unavailable",
                          "Kista bridge is not wired in this slice")

    def invoke(self, capability_id: str, consumer: Callable[[str], Any], *,
               actor: str | None = None, scope: str | None = None) -> Any:
        return self.use_capability(capability_id, consumer, actor=actor, scope=scope)

    def list_capabilities(self) -> list[dict[str, Any]]:
        return []

    def __repr__(self) -> str:
        return f"KistaProvider(available={self.available()})"

    __str__ = __repr__


class SecretVault:
    """Facade routing capability ids to providers by prefix.

    Default route is the local reference provider; ids starting with
    ``kista.`` route to the Kista slot when one is supplied.
    """

    def __init__(self, local: LocalSecretProvider | None = None,
                 kista: KistaProvider | None = None):
        self.local = local if local is not None else LocalSecretProvider()
        self.kista = kista

    def _route(self, capability_id: str) -> Any:
        if capability_id.startswith("kista.") and self.kista is not None:
            return self.kista
        return self.local

    def use_capability(self, capability_id: str,
                       consumer: Callable[[str], Any], *,
                       actor: str | None = None,
                       scope: str | None = None) -> Any:
        return self._route(capability_id).use_capability(
            capability_id, consumer, actor=actor, scope=scope)

    def invoke(self, capability_id: str, consumer: Callable[[str], Any], *,
               actor: str | None = None, scope: str | None = None) -> Any:
        return self.use_capability(capability_id, consumer, actor=actor, scope=scope)

    def list_capabilities(self) -> list[dict[str, Any]]:
        return self.local.list_capabilities()

    def __repr__(self) -> str:
        return f"SecretVault(local={self.local!r}, kista={self.kista!r})"

    __str__ = __repr__
