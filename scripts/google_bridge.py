"""Bifrost Google Drive bridge: per-user OAuth + read-only picker import (S-014).

Roadmap slice S-014 (Phase 7 -- Google Docs/Drive bridge; roadmap
sections 10.1-10.4 and 19 S-014; verification = per-user OAuth and
pagination).

Design (mirrors scripts/workspace.py style):
* Bring-your-own OAuth client: the installed-app client config JSON
  is loaded from the path in ``BIFROST_GOOGLE_CLIENT_SECRETS``. The
  file lives OUTSIDE the repo; no credential value is ever printed,
  logged, returned by an API, or committed. An absent/unusable config
  yields status ``not_configured`` with wizard guidance -- never a
  crash.
* Tokens live in a JSON store OUTSIDE the repo at
  ``BIFROST_GOOGLE_TOKEN_STORE`` else
  ``$XDG_STATE_HOME/bifrost/google_tokens.json``, written mode 0600,
  keyed by connection_id. Diagnostics expose only a pseudonymous
  local label per connection -- never an account email, never a token.
* OAuth is Authorization Code + PKCE (S256) with a state nonce.
  Default scopes are the narrow ``drive.file``; ``drive.readonly`` is
  added only when broad discovery is explicitly requested, and the
  status output states that tradeoff.
* All Google HTTP goes through a small transport interface. The real
  implementation uses urllib against ``https://www.googleapis.com``
  (Drive v3) and ``https://oauth2.googleapis.com`` (token/revoke).
  Both base URLs are overridable via ``BIFROST_GOOGLE_API_BASE`` /
  ``BIFROST_GOOGLE_OAUTH_BASE`` so tests can point the SAME code path
  at a loopback server -- configuration, not a mock mode.
* The connection/import store is SQLite (WAL, synchronous=FULL) at
  ``BIFROST_GOOGLE_DB`` else ``$XDG_STATE_HOME/bifrost/google.sqlite3``
  with the section 10.4 durable mapping: re-importing an unchanged
  revision is a no-op (zero duplicates).
* Errors are :class:`GoogleError` with a stable ``.code``, mirroring
  ``WorkspaceError``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
DEFAULT_SCOPES = (DRIVE_FILE_SCOPE,)
BROAD_SCOPES = (DRIVE_FILE_SCOPE, DRIVE_READONLY_SCOPE)
SCOPE_TRADEOFF = (
    "Default scope is the narrow drive.file (files this app creates or "
    "the user picks). Broad discovery of pre-existing Drive content "
    "requires drive.readonly, which grants read access to the whole "
    "Drive and may need extra consent-screen verification.")

FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
NATIVE_MIMES = {
    "application/vnd.google-apps.document",
    "application/vnd.google-apps.spreadsheet",
    "application/vnd.google-apps.presentation",
    "application/vnd.google-apps.drawing",
}
# Export negotiation: requested format name -> (mime, allowed native kinds)
EXPORT_FORMATS = {
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             {"application/vnd.google-apps.document"}),
    "text": ("text/plain", NATIVE_MIMES),
    "pdf": ("application/pdf", NATIVE_MIMES),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             {"application/vnd.google-apps.spreadsheet"}),
    "csv": ("text/csv", {"application/vnd.google-apps.spreadsheet"}),
    "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation",
             {"application/vnd.google-apps.presentation"}),
}
DEFAULT_EXPORT_FORMAT = {
    "application/vnd.google-apps.document": "docx",
    "application/vnd.google-apps.spreadsheet": "xlsx",
    "application/vnd.google-apps.presentation": "pptx",
    "application/vnd.google-apps.drawing": "pdf",
}
LIST_FIELDS = ("nextPageToken,files(id,name,mimeType,size,modifiedTime,"
               "headRevisionId,version,parents,trashed,shortcutDetails)")
MAX_PAGES = 1000


class GoogleError(Exception):
    """Error with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class GoogleApiError(GoogleError):
    """An HTTP error from a Google endpoint (status kept, body never logged)."""

    def __init__(self, status: int, message: str):
        super().__init__(f"http_{status}", message)
        self.status = status


# --- configuration ----------------------------------------------------

def resolve_client_secrets_path() -> Path | None:
    configured = os.environ.get("BIFROST_GOOGLE_CLIENT_SECRETS")
    return Path(configured).expanduser() if configured else None


def resolve_token_store_path() -> Path:
    configured = os.environ.get("BIFROST_GOOGLE_TOKEN_STORE")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost" / "google_tokens.json"


def resolve_google_db_path() -> Path:
    configured = os.environ.get("BIFROST_GOOGLE_DB")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost" / "google.sqlite3"


def api_base() -> str:
    return os.environ.get("BIFROST_GOOGLE_API_BASE",
                          "https://www.googleapis.com").rstrip("/")


def oauth_base() -> str:
    return os.environ.get("BIFROST_GOOGLE_OAUTH_BASE",
                          "https://oauth2.googleapis.com").rstrip("/")


def load_client_config(path: Path | None = None) -> dict[str, Any]:
    """Load the installed-app OAuth client config; never returns secrets
    to any diagnostic surface (callers use fields internally only)."""
    path = path if path is not None else resolve_client_secrets_path()
    if path is None or not Path(path).is_file():
        raise GoogleError(
            "not_configured",
            "no Google OAuth client configured: set "
            "BIFROST_GOOGLE_CLIENT_SECRETS to the path of your own "
            "installed-app client JSON (kept outside the repo)")
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GoogleError("client_config_invalid",
                          f"OAuth client config is not readable JSON: {exc}") from exc
    body = raw.get("installed") or raw.get("web") or raw
    client_id = body.get("client_id")
    client_secret = body.get("client_secret")
    redirect_uris = body.get("redirect_uris") or []
    if not client_id or not client_secret or not redirect_uris:
        raise GoogleError(
            "client_config_invalid",
            "OAuth client config must contain client_id, client_secret "
            "and redirect_uris (installed-app shape)")
    return {"client_id": client_id, "client_secret": client_secret,
            "redirect_uris": list(redirect_uris),
            "auth_uri": body.get("auth_uri"), "token_uri": body.get("token_uri")}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- transport ----------------------------------------------------------

class UrllibTransport:
    """Real HTTP transport over urllib (stdlib only).

    Interface used by the bridge: ``get_json``, ``get_bytes`` and
    ``post_form``, each returning ``(status, payload)`` on success and
    raising :class:`GoogleApiError` on any HTTP error status.
    """

    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout

    def _open(self, request: urllib.request.Request):
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                parsed = json.loads(exc.read().decode("utf-8", "replace"))
                detail = str((parsed.get("error") or {}).get("message")
                             or parsed.get("error") or "")
            except Exception:  # noqa: BLE001 - error body is best-effort
                detail = ""
            raise GoogleApiError(exc.code, detail or f"HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise GoogleError("transport_error", f"request failed: {exc.reason}") from exc

    @staticmethod
    def _url(url: str, params: dict | None) -> str:
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url = url + "?" + urllib.parse.urlencode(clean)
        return url

    def get_json(self, url: str, params: dict | None = None,
                 headers: dict | None = None):
        req = urllib.request.Request(self._url(url, params), method="GET",
                                     headers=headers or {})
        status, raw, _ = self._open(req)
        return status, json.loads(raw.decode("utf-8")) if raw else {}

    def get_bytes(self, url: str, params: dict | None = None,
                  headers: dict | None = None):
        req = urllib.request.Request(self._url(url, params), method="GET",
                                     headers=headers or {})
        status, raw, resp_headers = self._open(req)
        return status, raw, dict(resp_headers.items())

    def post_form(self, url: str, data: dict, headers: dict | None = None):
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs = {"Content-Type": "application/x-www-form-urlencoded"}
        hdrs.update(headers or {})
        req = urllib.request.Request(url, data=body, method="POST", headers=hdrs)
        status, raw, _ = self._open(req)
        return status, json.loads(raw.decode("utf-8")) if raw else {}

    def _multipart(self, method: str, url: str, metadata: dict,
                   media: bytes, media_mime: str,
                   headers: dict | None = None, params: dict | None = None):
        """multipart/related upload: JSON metadata part + media part."""
        boundary = "bifrost-" + uuid.uuid4().hex
        meta_raw = json.dumps(metadata or {}).encode("utf-8")
        crlf = chr(13) + chr(10)
        bnd = ("--" + boundary + crlf).encode("utf-8")
        body = b"".join([
            bnd,
            ("Content-Type: application/json; charset=UTF-8" + crlf + crlf).encode("utf-8"),
            meta_raw, crlf.encode("utf-8"),
            bnd,
            ("Content-Type: " + media_mime + crlf + crlf).encode("utf-8"),
            bytes(media), crlf.encode("utf-8"),
            ("--" + boundary + "--" + crlf).encode("utf-8"),
        ])
        hdrs = {"Content-Type": f"multipart/related; boundary={boundary}"}
        hdrs.update(headers or {})
        req = urllib.request.Request(self._url(url, params), data=body,
                                     method=method, headers=hdrs)
        status, raw, _ = self._open(req)
        return status, json.loads(raw.decode("utf-8")) if raw else {}

    def post_multipart(self, url: str, metadata: dict, media: bytes,
                       media_mime: str, headers: dict | None = None,
                       params: dict | None = None):
        return self._multipart("POST", url, metadata, media, media_mime,
                               headers=headers, params=params)

    def patch_multipart(self, url: str, metadata: dict, media: bytes,
                        media_mime: str, headers: dict | None = None,
                        params: dict | None = None):
        return self._multipart("PATCH", url, metadata, media, media_mime,
                               headers=headers, params=params)


# --- token store (file, mode 0600, outside the repo) --------------------

class TokenStore:
    """JSON token store keyed by connection_id, written mode 0600.

    Token values are only ever read by the bridge itself; no method
    here returns them to a diagnostic/API surface.
    """

    def __init__(self, path: Path | str | None = None):
        self.path = (Path(path) if path is not None
                     else resolve_token_store_path())

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, indent=1).encode("utf-8")
        fd = os.open(str(self.path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        os.chmod(self.path, 0o600)

    def get(self, connection_id: str) -> dict[str, Any] | None:
        return self._load().get(connection_id)

    def put(self, connection_id: str, record: dict[str, Any]) -> None:
        data = self._load()
        data[connection_id] = record
        self._save(data)

    def delete(self, connection_id: str) -> bool:
        data = self._load()
        if connection_id not in data:
            return False
        del data[connection_id]
        self._save(data)
        return True

    def connection_ids(self) -> list[str]:
        return sorted(self._load().keys())


# --- durable connection / import store (SQLite) -------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    scopes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS imported_files (
    connection_id TEXT NOT NULL REFERENCES connections(id),
    provider_file_id TEXT NOT NULL,
    revision_id TEXT,
    title TEXT,
    mime TEXT,
    folder_path TEXT,
    content_hash TEXT,
    size INTEGER,
    imported_at TEXT NOT NULL,
    PRIMARY KEY (connection_id, provider_file_id)
);
"""


def _connection_dict(row) -> dict[str, Any]:
    return {"id": row["id"], "label": row["label"],
            "scopes": json.loads(row["scopes"]),
            "created_at": row["created_at"], "status": row["status"]}


def _import_dict(row) -> dict[str, Any]:
    return {"connection_id": row["connection_id"],
            "provider_file_id": row["provider_file_id"],
            "revision_id": row["revision_id"], "title": row["title"],
            "mime": row["mime"], "folder_path": row["folder_path"],
            "content_hash": row["content_hash"], "size": row["size"],
            "imported_at": row["imported_at"]}


class GoogleStore:
    """SQLite (WAL, synchronous=FULL) store: connections + import map."""

    def __init__(self, db_path: Path | str | None = None):
        self.db_path = (Path(db_path) if db_path is not None
                        else resolve_google_db_path())
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "GoogleStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # --- connections -----------------------------------------------------
    def create_connection(self, label: str, scopes: list[str],
                          connection_id: str | None = None) -> dict[str, Any]:
        cid = connection_id or uuid.uuid4().hex
        with self._conn:
            self._conn.execute(
                "INSERT INTO connections(id, label, scopes, created_at, status) "
                "VALUES(?,?,?,?,?)",
                (cid, label, json.dumps(list(scopes)), _now_iso(), "connected"))
        return self.get_connection(cid)

    def get_connection(self, connection_id: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT * FROM connections WHERE id=?",
                                 (connection_id,)).fetchone()
        if row is None:
            raise GoogleError("connection_not_found",
                              f"no connection {connection_id!r}")
        return _connection_dict(row)

    def list_connections(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM connections ORDER BY created_at, id").fetchall()
        return [_connection_dict(r) for r in rows]

    def set_connection_status(self, connection_id: str, status: str) -> None:
        with self._conn:
            self._conn.execute("UPDATE connections SET status=? WHERE id=?",
                               (status, connection_id))

    # --- imported files mapping (section 10.4) ---------------------------
    def get_import(self, connection_id: str,
                   provider_file_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM imported_files WHERE connection_id=? "
            "AND provider_file_id=?",
            (connection_id, provider_file_id)).fetchone()
        return _import_dict(row) if row is not None else None

    def record_import(self, connection_id: str, provider_file_id: str, *,
                      revision_id: str | None, title: str | None,
                      mime: str | None, folder_path: str | None,
                      content_hash: str, size: int) -> str:
        """Record an import; returns imported|unchanged|updated.

        An unchanged revision_id with an identical content hash is a
        no-op: the existing row is returned untouched (zero duplicates).
        """
        existing = self.get_import(connection_id, provider_file_id)
        if (existing is not None and revision_id is not None
                and existing["revision_id"] == revision_id
                and existing["content_hash"] == content_hash):
            return "unchanged"
        with self._conn:
            self._conn.execute(
                "INSERT INTO imported_files(connection_id, provider_file_id, "
                "revision_id, title, mime, folder_path, content_hash, size, "
                "imported_at) VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(connection_id, provider_file_id) DO UPDATE SET "
                "revision_id=excluded.revision_id, title=excluded.title, "
                "mime=excluded.mime, folder_path=excluded.folder_path, "
                "content_hash=excluded.content_hash, size=excluded.size, "
                "imported_at=excluded.imported_at",
                (connection_id, provider_file_id, revision_id, title, mime,
                 folder_path, content_hash, int(size), _now_iso()))
        return "updated" if existing is not None else "imported"

    def list_imports(self, connection_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM imported_files WHERE connection_id=? "
            "ORDER BY imported_at, provider_file_id",
            (connection_id,)).fetchall()
        return [_import_dict(r) for r in rows]


# --- PKCE -----------------------------------------------------------------

def generate_code_verifier() -> str:
    return secrets.token_urlsafe(64)[:128]


def code_challenge_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_q(*, name_contains: str | None = None, mime_type: str | None = None,
            modified_after: str | None = None, parent: str | None = None,
            include_trashed: bool = False) -> str:
    """Build a Drive v3 ``q`` filter (trashed=false unless asked)."""
    parts: list[str] = []
    if parent:
        parts.append(f"'{parent}' in parents")
    if name_contains:
        parts.append("name contains '" + name_contains.replace("'", "\\'") + "'")
    if mime_type:
        parts.append(f"mimeType = '{mime_type}'")
    if modified_after:
        parts.append(f"modifiedTime > '{modified_after}'")
    if not include_trashed:
        parts.append("trashed = false")
    return " and ".join(parts)


# --- the bridge -----------------------------------------------------------

class GoogleBridge:
    """Per-user OAuth + Drive v3 read-only picker/import service."""

    def __init__(self, *, transport=None, store: GoogleStore | None = None,
                 token_store: TokenStore | None = None,
                 client_secrets_path: Path | None = None):
        self.transport = transport if transport is not None else UrllibTransport()
        self.store = store if store is not None else GoogleStore()
        self.tokens = token_store if token_store is not None else TokenStore()
        self._secrets_path = client_secrets_path
        self._pending: dict[str, dict[str, Any]] = {}

    # --- configuration / status ------------------------------------------
    def _client_config(self) -> dict[str, Any]:
        return load_client_config(self._secrets_path)

    def configured(self) -> bool:
        try:
            self._client_config()
            return True
        except GoogleError:
            return False

    def status(self) -> dict[str, Any]:
        connections = []
        for conn in self.store.list_connections():
            view = dict(conn)
            view["has_token"] = self.tokens.get(conn["id"]) is not None
            connections.append(view)
        if not self.configured():
            return {
                "status": "not_configured", "configured": False,
                "connections": connections,
                "scopes": {"default": list(DEFAULT_SCOPES),
                           "broad": list(BROAD_SCOPES),
                           "tradeoff": SCOPE_TRADEOFF},
                "guidance": (
                    "Bring your own Google OAuth client: in Google Cloud "
                    "Console create an OAuth client of type 'Desktop app', "
                    "download its JSON, keep it OUTSIDE this repo, and set "
                    "BIFROST_GOOGLE_CLIENT_SECRETS to its path. Then use "
                    "the connect endpoint to authorize. No credential is "
                    "ever stored in the repo or shown in diagnostics."),
            }
        state = "connected" if any(c["status"] == "connected" and c["has_token"]
                                   for c in connections) else "configured"
        return {"status": state, "configured": True,
                "connections": connections,
                "scopes": {"default": list(DEFAULT_SCOPES),
                           "broad": list(BROAD_SCOPES),
                           "tradeoff": SCOPE_TRADEOFF}}

    # --- OAuth -------------------------------------------------------------
    def authorization_url(self, *, broad: bool = False,
                          label: str | None = None,
                          redirect_uri: str | None = None) -> dict[str, Any]:
        config = self._client_config()  # raises not_configured
        redirect = redirect_uri or config["redirect_uris"][0]
        scopes = list(BROAD_SCOPES if broad else DEFAULT_SCOPES)
        connection_id = uuid.uuid4().hex
        state = secrets.token_urlsafe(32)
        verifier = generate_code_verifier()
        self._pending[state] = {"verifier": verifier, "scopes": scopes,
                                "label": label, "connection_id": connection_id,
                                "redirect_uri": redirect}
        params = {
            "client_id": config["client_id"], "redirect_uri": redirect,
            "response_type": "code", "scope": " ".join(scopes),
            "access_type": "offline", "prompt": "consent", "state": state,
            "code_challenge": code_challenge_s256(verifier),
            "code_challenge_method": "S256",
        }
        auth_endpoint = config.get("auth_uri") or (oauth_base() + "/auth")
        url = auth_endpoint + "?" + urllib.parse.urlencode(params)
        return {"authorization_url": url, "state": state,
                "connection_id": connection_id, "scopes": scopes,
                "broad": bool(broad)}

    def _token_endpoint(self, form: dict[str, Any]) -> dict[str, Any]:
        config = self._client_config()
        form = {**form, "client_id": config["client_id"],
                "client_secret": config["client_secret"]}
        try:
            _, payload = self.transport.post_form(oauth_base() + "/token", form)
        except GoogleApiError as exc:
            if exc.status == 400:
                raise GoogleError("invalid_grant",
                                  "the authorization was rejected or has "
                                  "expired; start the connect flow again") from exc
            raise
        return payload

    def _store_token_payload(self, connection_id: str,
                             payload: dict[str, Any],
                             previous: dict | None = None) -> dict[str, Any]:
        record = dict(previous or {})
        record["access_token"] = payload["access_token"]
        if payload.get("refresh_token"):
            record["refresh_token"] = payload["refresh_token"]
        expires_in = int(payload.get("expires_in") or 3600)
        record["expires_at"] = time.time() + expires_in
        record["token_type"] = payload.get("token_type", "Bearer")
        if payload.get("scope"):
            record["scope"] = payload["scope"]
        self.tokens.put(connection_id, record)
        return record

    def exchange_code(self, code: str, state: str) -> dict[str, Any]:
        pending = self._pending.pop(state, None)
        if pending is None:
            raise GoogleError("invalid_state",
                              "unknown or already-used OAuth state; start "
                              "the connect flow again")
        if not code:
            raise GoogleError("missing_code", "callback needs an authorization code")
        payload = self._token_endpoint({
            "code": code, "redirect_uri": pending["redirect_uri"],
            "grant_type": "authorization_code",
            "code_verifier": pending["verifier"]})
        connection_id = pending["connection_id"]
        label = pending["label"] or f"google-{connection_id[:6]}"
        self._store_token_payload(connection_id, payload)
        return self.store.create_connection(label, pending["scopes"],
                                            connection_id=connection_id)

    def _access_token(self, connection_id: str) -> str:
        conn = self.store.get_connection(connection_id)
        if conn["status"] in ("disconnected", "revoked"):
            raise GoogleError("token_revoked",
                              f"connection {conn['label']} is {conn['status']}; "
                              "reconnect to continue")
        record = self.tokens.get(connection_id)
        if record is None:
            raise GoogleError("not_connected",
                              "no stored token for this connection; run the "
                              "connect flow first")
        if float(record.get("expires_at") or 0) > time.time() + 60:
            return record["access_token"]
        if not record.get("refresh_token"):
            self.store.set_connection_status(connection_id, "expired")
            raise GoogleError("token_expired",
                              "access token expired and no refresh token is "
                              "stored; reconnect to continue")
        try:
            payload = self._token_endpoint({
                "grant_type": "refresh_token",
                "refresh_token": record["refresh_token"]})
        except GoogleError as exc:
            if exc.code == "invalid_grant":
                self.store.set_connection_status(connection_id, "revoked")
                raise GoogleError("token_revoked",
                                  "the stored grant was revoked; reconnect "
                                  "to continue") from exc
            raise
        record = self._store_token_payload(connection_id, payload, previous=record)
        return record["access_token"]

    def disconnect(self, connection_id: str) -> dict[str, Any]:
        conn = self.store.get_connection(connection_id)
        record = self.tokens.get(connection_id)
        revoked = False
        if record is not None:
            token = record.get("refresh_token") or record.get("access_token")
            if token:
                try:
                    self.transport.post_form(oauth_base() + "/revoke",
                                             {"token": token})
                    revoked = True
                except GoogleError:
                    revoked = False  # local disconnect still proceeds
            self.tokens.delete(connection_id)
        self.store.set_connection_status(connection_id, "disconnected")
        return {"connection_id": connection_id, "label": conn["label"],
                "status": "disconnected", "revoked": revoked}

    def revoke(self, connection_id: str) -> dict[str, Any]:
        """Full revocation (S-015): OAuth revoke + local token deleted +
        connection marked ``revoked`` (distinct from a local disconnect)."""
        conn = self.store.get_connection(connection_id)
        record = self.tokens.get(connection_id)
        revoked = False
        if record is not None:
            token = record.get("refresh_token") or record.get("access_token")
            if token:
                try:
                    self.transport.post_form(oauth_base() + "/revoke",
                                             {"token": token})
                    revoked = True
                except GoogleError:
                    revoked = False  # local revocation still proceeds
            self.tokens.delete(connection_id)
        self.store.set_connection_status(connection_id, "revoked")
        return {"connection_id": connection_id, "label": conn["label"],
                "status": "revoked", "revoked": revoked}

    # --- Drive v3 client ----------------------------------------------------
    def _auth_headers(self, connection_id: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token(connection_id)}"}

    def get_file(self, connection_id: str, file_id: str) -> dict[str, Any]:
        _, payload = self.transport.get_json(
            f"{api_base()}/drive/v3/files/{urllib.parse.quote(file_id, safe='')}",
            params={"fields": "id,name,mimeType,size,modifiedTime,"
                              "headRevisionId,version,parents,trashed,shortcutDetails"},
            headers=self._auth_headers(connection_id))
        return payload

    def list_files(self, connection_id: str, *, q: str | None = None,
                   page_size: int = 100) -> list[dict[str, Any]]:
        """Full pagination: follows nextPageToken until exhausted."""
        headers = self._auth_headers(connection_id)
        files: list[dict[str, Any]] = []
        page_token: str | None = None
        for _ in range(MAX_PAGES):
            params: dict[str, Any] = {"pageSize": int(page_size),
                                      "fields": LIST_FIELDS}
            if q:
                params["q"] = q
            if page_token:
                params["pageToken"] = page_token
            _, payload = self.transport.get_json(
                f"{api_base()}/drive/v3/files", params=params, headers=headers)
            files.extend(payload.get("files") or [])
            page_token = payload.get("nextPageToken")
            if not page_token:
                return files
        raise GoogleError("pagination_overflow",
                          f"files.list did not terminate within {MAX_PAGES} pages")

    def list_files_page(self, connection_id: str, *, q: str | None = None,
                        page_token: str | None = None,
                        page_size: int = 100) -> dict[str, Any]:
        """One page of a Drive browse: files + nextPageToken, one API call.

        list_files() accumulates the whole Drive before answering, which
        takes minutes on a real (tens-of-thousands of files) Drive; this
        is the single-page road a browsing caller actually wants.
        """
        headers = self._auth_headers(connection_id)
        params: dict[str, Any] = {"pageSize": int(page_size),
                                  "fields": LIST_FIELDS}
        if q:
            params["q"] = q
        if page_token:
            params["pageToken"] = page_token
        _, payload = self.transport.get_json(
            f"{api_base()}/drive/v3/files", params=params, headers=headers)
        return {"files": payload.get("files") or [],
                "nextPageToken": payload.get("nextPageToken")}

    def get_start_page_token(self, connection_id: str) -> str:
        _, payload = self.transport.get_json(
            f"{api_base()}/drive/v3/changes/startPageToken",
            headers=self._auth_headers(connection_id))
        return str(payload.get("startPageToken") or "")

    def create_file_upload(self, connection_id: str, *, name: str,
                           parents: list[str] | None, media: bytes,
                           mime_type: str) -> dict[str, Any]:
        """Drive files.create with a media upload (multipart/related)."""
        metadata: dict[str, Any] = {"name": name, "mimeType": mime_type}
        if parents:
            metadata["parents"] = list(parents)
        _, payload = self.transport.post_multipart(
            f"{api_base()}/upload/drive/v3/files", metadata, media, mime_type,
            headers=self._auth_headers(connection_id),
            params={"uploadType": "multipart",
                    "fields": "id,name,mimeType,size,modifiedTime,"
                              "headRevisionId,version,parents,trashed"})
        return payload

    def update_file_upload(self, connection_id: str, file_id: str, *,
                           media: bytes, mime_type: str,
                           required_revision_id: str | None = None
                           ) -> dict[str, Any]:
        """Drive files.update media upload, revision-guarded.

        When ``required_revision_id`` is given it is sent as the
        writeControl guard: the server must refuse the write (409)
        when the remote file has moved past that revision, so a stale
        writer can never silently clobber a newer remote version.
        """
        params: dict[str, Any] = {
            "uploadType": "multipart",
            "fields": "id,name,mimeType,size,modifiedTime,"
                      "headRevisionId,version,parents,trashed"}
        if required_revision_id:
            params["requiredRevisionId"] = required_revision_id
        _, payload = self.transport.patch_multipart(
            f"{api_base()}/upload/drive/v3/files/"
            f"{urllib.parse.quote(file_id, safe='')}",
            {}, media, mime_type,
            headers=self._auth_headers(connection_id), params=params)
        return payload

    def list_changes_page(self, connection_id: str, page_token: str, *,
                          page_size: int = 100) -> dict[str, Any]:
        """One page of the Drive changes feed (cursor NOT advanced here;
        the caller commits the cursor only after applying the page)."""
        _, payload = self.transport.get_json(
            f"{api_base()}/drive/v3/changes",
            params={"pageToken": page_token, "pageSize": int(page_size),
                    "fields": "nextPageToken,newStartPageToken,changes("
                              "fileId,removed,file(id,name,mimeType,size,"
                              "modifiedTime,headRevisionId,version,parents,"
                              "trashed))"},
            headers=self._auth_headers(connection_id))
        return payload

    def export_file(self, connection_id: str, file_meta: dict[str, Any], *,
                    format_name: str | None = None) -> tuple[bytes, str]:
        """Export a native Google Workspace file; returns (bytes, mime)."""
        native = file_meta.get("mimeType")
        if native not in NATIVE_MIMES:
            raise GoogleError("not_exportable",
                              f"{native} is not a native Google Workspace type; "
                              "use a media download instead")
        fmt = format_name or DEFAULT_EXPORT_FORMAT.get(native, "text")
        if fmt not in EXPORT_FORMATS:
            raise GoogleError("export_format_not_supported",
                              f"unknown export format {fmt!r}")
        mime, allowed = EXPORT_FORMATS[fmt]
        if native not in allowed:
            raise GoogleError("export_format_not_supported",
                              f"cannot export {native} as {fmt}")
        _, raw, _ = self.transport.get_bytes(
            f"{api_base()}/drive/v3/files/"
            f"{urllib.parse.quote(str(file_meta['id']), safe='')}/export",
            params={"mimeType": mime},
            headers=self._auth_headers(connection_id))
        return raw, mime

    def download_file(self, connection_id: str,
                      file_meta: dict[str, Any]) -> tuple[bytes, str]:
        if file_meta.get("mimeType") in NATIVE_MIMES:
            return self.export_file(connection_id, file_meta)
        _, raw, headers = self.transport.get_bytes(
            f"{api_base()}/drive/v3/files/"
            f"{urllib.parse.quote(str(file_meta['id']), safe='')}",
            params={"alt": "media"},
            headers=self._auth_headers(connection_id))
        return raw, headers.get("Content-Type") or file_meta.get("mimeType") or ""

    # --- folder traversal ---------------------------------------------------
    def walk(self, connection_id: str, folder_id: str = "root", *,
             recursive: bool = True) -> dict[str, Any]:
        """Traverse a folder tree.

        Loop protection: a visited-set of folder ids (shortcuts that
        point back into the tree are followed at most once). Partial
        permissions: a 403 listing one folder marks that folder
        ``unavailable`` and the walk continues elsewhere.
        """
        files: list[dict[str, Any]] = []
        unavailable: list[dict[str, Any]] = []
        visited: set[str] = set()
        queue: list[tuple[str, str]] = [(folder_id, "")]
        while queue:
            current, path = queue.pop(0)
            if current in visited:
                continue
            visited.add(current)
            try:
                children = self.list_files(
                    connection_id, q=build_q(parent=current), page_size=100)
            except GoogleApiError as exc:
                if exc.status in (403, 404):
                    unavailable.append({"folder_id": current, "folder_path": path,
                                        "status": exc.status,
                                        "reason": "unavailable"})
                    continue
                raise
            for child in children:
                child_path = f"{path}/{child.get('name') or child['id']}".strip("/")
                mime = child.get("mimeType")
                if mime == FOLDER_MIME:
                    if recursive:
                        queue.append((child["id"], child_path))
                    continue
                if mime == SHORTCUT_MIME:
                    target = (child.get("shortcutDetails") or {}).get("targetId")
                    target_mime = (child.get("shortcutDetails") or {}).get("targetMimeType")
                    if target and target_mime == FOLDER_MIME:
                        if recursive and target not in visited:
                            queue.append((target, child_path))
                        continue
                    if target:
                        try:
                            child = self.get_file(connection_id, target)
                        except GoogleApiError as exc:
                            if exc.status in (403, 404):
                                unavailable.append({
                                    "folder_id": target, "folder_path": child_path,
                                    "status": exc.status, "reason": "unavailable"})
                                continue
                            raise
                entry = dict(child)
                entry["folder_path"] = path
                files.append(entry)
        return {"files": files, "unavailable": unavailable,
                "folders_visited": len(visited)}

    # --- picker / import service --------------------------------------------
    def resolve_selection(self, connection_id: str, *,
                          file_ids: list[str] | None = None,
                          folder_ids: list[str] | None = None,
                          recursive: bool = True) -> dict[str, Any]:
        files: list[dict[str, Any]] = []
        unavailable: list[dict[str, Any]] = []
        seen: set[str] = set()
        for fid in file_ids or []:
            meta = self.get_file(connection_id, fid)
            if meta.get("mimeType") == FOLDER_MIME:
                walked = self.walk(connection_id, fid, recursive=recursive)
                candidates, unav = walked["files"], walked["unavailable"]
            else:
                meta = dict(meta)
                meta.setdefault("folder_path", "")
                candidates, unav = [meta], []
            for entry in candidates:
                if entry["id"] not in seen:
                    seen.add(entry["id"])
                    files.append(entry)
            unavailable.extend(unav)
        for fid in folder_ids or []:
            walked = self.walk(connection_id, fid, recursive=recursive)
            for entry in walked["files"]:
                if entry["id"] not in seen:
                    seen.add(entry["id"])
                    files.append(entry)
            unavailable.extend(walked["unavailable"])
        return {"files": files, "unavailable": unavailable}

    def preview(self, connection_id: str, *, file_ids=None, folder_ids=None,
                recursive: bool = True) -> dict[str, Any]:
        """Dry-run: count/size/permissions preview; downloads NOTHING."""
        resolved = self.resolve_selection(
            connection_id, file_ids=file_ids, folder_ids=folder_ids,
            recursive=recursive)
        total = 0
        items = []
        for meta in resolved["files"]:
            size = int(meta.get("size") or 0)
            total += size
            items.append({"file_id": meta["id"], "title": meta.get("name"),
                          "mime": meta.get("mimeType"), "size": size,
                          "folder_path": meta.get("folder_path", ""),
                          "native": meta.get("mimeType") in NATIVE_MIMES})
        return {"dry_run": True, "count": len(items), "total_size": total,
                "files": items, "unavailable": resolved["unavailable"],
                "permissions": ("read-only import under the connection's "
                                "granted scopes; unavailable folders are "
                                "reported, never treated as deleted")}

    def import_selection(self, connection_id: str, *, file_ids=None,
                         folder_ids=None, recursive: bool = True,
                         dry_run: bool = False,
                         export_format: str | None = None) -> dict[str, Any]:
        if dry_run:
            return self.preview(connection_id, file_ids=file_ids,
                                folder_ids=folder_ids, recursive=recursive)
        resolved = self.resolve_selection(
            connection_id, file_ids=file_ids, folder_ids=folder_ids,
            recursive=recursive)
        results: list[dict[str, Any]] = []
        counts = {"imported": 0, "updated": 0, "unchanged": 0, "failed": 0}
        for meta in resolved["files"]:
            fid = meta["id"]
            revision = meta.get("headRevisionId") or (
                str(meta["version"]) if meta.get("version") is not None else None)
            existing = self.store.get_import(connection_id, fid)
            if (existing is not None and revision is not None
                    and existing["revision_id"] == revision):
                results.append({"file_id": fid, "title": meta.get("name"),
                                "status": "unchanged",
                                "revision_id": revision,
                                "content_hash": existing["content_hash"],
                                "size": existing["size"]})
                counts["unchanged"] += 1
                continue
            try:
                if meta.get("mimeType") in NATIVE_MIMES:
                    raw, _mime = self.export_file(
                        connection_id, meta, format_name=export_format)
                else:
                    raw, _mime = self.download_file(connection_id, meta)
            except GoogleError as exc:
                results.append({"file_id": fid, "title": meta.get("name"),
                                "status": "failed", "error": exc.code})
                counts["failed"] += 1
                continue
            digest = hashlib.sha256(raw).hexdigest()
            outcome = self.store.record_import(
                connection_id, fid, revision_id=revision,
                title=meta.get("name"), mime=meta.get("mimeType"),
                folder_path=meta.get("folder_path", ""),
                content_hash=digest, size=len(raw))
            results.append({"file_id": fid, "title": meta.get("name"),
                            "status": outcome, "revision_id": revision,
                            "content_hash": digest, "size": len(raw)})
            counts[outcome] += 1
        return {"dry_run": False, "results": results, "counts": counts,
                "unavailable": resolved["unavailable"],
                "imported": [r for r in results if r["status"] == "imported"],
                "total": len(results)}
