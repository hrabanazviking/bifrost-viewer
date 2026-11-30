"""Loopback fake Google server for the S-014 tests.

A REAL HTTP server (http.server in a thread, bound to 127.0.0.1 on an
ephemeral port, test code only) implementing the Drive v3 + OAuth
token endpoints the bridge talks to. The bridge reaches it through
the exact same code path as production -- only the base URLs differ
(BIFROST_GOOGLE_API_BASE / BIFROST_GOOGLE_OAUTH_BASE env config).
All tokens/credentials here are inert test fixtures.
"""
from __future__ import annotations

import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ACCESS_1 = "fake-access-token-1"
ACCESS_2 = "fake-access-token-2"
REFRESH = "fake-refresh-token-1"
CLIENT_ID = "fake-client-id"
CLIENT_SECRET = "fake-client-secret"
FOLDER = "application/vnd.google-apps.folder"
DOC = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
SHORTCUT = "application/vnd.google-apps.shortcut"


def _meta(fid, name, mime, parents, size=0, rev=None):
    return {"id": fid, "name": name, "mimeType": mime, "parents": parents,
            "size": str(size), "modifiedTime": "2026-01-01T00:00:00.000Z",
            "headRevisionId": rev or f"rev-{fid}-1", "trashed": False}


def build_state():
    files = {}
    contents = {}
    for i in range(25):
        fid = f"file-{i:02d}"
        files[fid] = _meta(fid, f"File {i:02d}", "text/plain", ["root"], 100 + i)
        contents[fid] = f"content of file {i:02d}\n".encode()
    files["folder-a"] = _meta("folder-a", "Folder A", FOLDER, ["root"])
    files["folder-secret"] = _meta("folder-secret", "Secret Folder", FOLDER, ["root"])
    files["doc-native"] = _meta("doc-native", "Native Doc", DOC, ["folder-a"])
    files["sheet-native"] = _meta("sheet-native", "Native Sheet", SHEET, ["folder-a"])
    files["file-a1"] = _meta("file-a1", "A One", "text/plain", ["folder-a"], 42)
    contents["file-a1"] = b"a1 original content\n"
    files["folder-b"] = _meta("folder-b", "Folder B", FOLDER, ["folder-a"])
    files["file-b1"] = _meta("file-b1", "B One", "text/plain", ["folder-b"], 7)
    contents["file-b1"] = b"b1 content\n"
    files["file-secret"] = _meta("file-secret", "Hidden", "text/plain", ["folder-secret"], 3)
    contents["file-secret"] = b"secret\n"
    shortcut = _meta("shortcut-loop", "Loop to A", SHORTCUT, ["folder-b"])
    shortcut["shortcutDetails"] = {"targetId": "folder-a", "targetMimeType": FOLDER}
    files["shortcut-loop"] = shortcut
    return {"files": files, "contents": contents, "list_requests": 0,
            "downloads": 0, "exports": 0, "refresh_grants": 0, "revokes": 0,
            "token_requests": [], "writes": [], "changes": [], "changes_expired": False, "fail_files": set(), "created_seq": 0}


def _bump_rev(meta):
    rev = meta.get("headRevisionId") or ("rev-" + meta["id"] + "-0")
    head, _sep, tail = rev.rpartition("-")
    n = int(tail) + 1 if tail.isdigit() else 1
    meta["headRevisionId"] = (head + "-" + str(n)) if head else ("rev-" + str(n))
    return meta["headRevisionId"]


def record_remote_edit(state, fid, content):
    """Simulate a remote-side edit: new content, bumped revision, change entry."""
    meta = state["files"][fid]
    state["contents"][fid] = content
    meta["size"] = str(len(content))
    _bump_rev(meta)
    state["changes"].append({"fileId": fid, "removed": False, "file": dict(meta)})
    return meta


def _matches(meta, q):
    if not q:
        return not meta.get("trashed")
    m = re.search(r"'([^']+)' in parents", q)
    if m and m.group(1) not in (meta.get("parents") or []):
        return False
    m = re.search(r"name contains '([^']*)'", q)
    if m and m.group(1) not in meta["name"]:
        return False
    m = re.search(r"mimeType = '([^']*)'", q)
    if m and meta["mimeType"] != m.group(1):
        return False
    m = re.search(r"modifiedTime > '([^']*)'", q)
    if m and not (meta["modifiedTime"] > m.group(1)):
        return False
    if "trashed = false" in q and meta.get("trashed"):
        return False
    return True


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep test output clean
            pass

        def _send(self, status, body, ctype="application/json"):
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _authed(self):
            auth = self.headers.get("Authorization") or ""
            return auth in (f"Bearer {ACCESS_1}", f"Bearer {ACCESS_2}")

        def do_POST(self):
            if urllib.parse.urlparse(self.path).path == "/upload/drive/v3/files":
                return self._do_upload_create()
            length = int(self.headers.get("Content-Length") or 0)
            form = urllib.parse.parse_qs(self.rfile.read(length).decode())
            form = {k: v[0] for k, v in form.items()}
            path = urllib.parse.urlparse(self.path).path
            if path == "/token":
                state["token_requests"].append(form)
                grant = form.get("grant_type")
                if grant == "authorization_code":
                    if form.get("code") == "good-code" and form.get("code_verifier"):
                        return self._send(200, {
                            "access_token": ACCESS_1, "refresh_token": REFRESH,
                            "expires_in": 3600, "token_type": "Bearer",
                            "scope": "https://www.googleapis.com/auth/drive.file"})
                    return self._send(400, {"error": "invalid_grant"})
                if grant == "refresh_token":
                    if form.get("refresh_token") == REFRESH:
                        state["refresh_grants"] += 1
                        return self._send(200, {
                            "access_token": ACCESS_2, "expires_in": 3600,
                            "token_type": "Bearer"})
                    return self._send(400, {"error": "invalid_grant"})
                return self._send(400, {"error": "unsupported_grant_type"})
            if path == "/revoke":
                state["revokes"] += 1
                return self._send(200, {})
            return self._send(404, {"error": {"message": "not found"}})

        def _parse_multipart(self):
            ctype = self.headers.get("Content-Type") or ""
            boundary = (ctype.split("boundary=", 1)[1].strip().encode()
                        if "boundary=" in ctype else b"")
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            crlf = bytes([13, 10])
            meta = {}
            media = b""
            for part in raw.split(b"--" + boundary):
                if crlf + crlf not in part:
                    continue
                head, body = part.split(crlf + crlf, 1)
                if body.endswith(crlf):
                    body = body[:-2]
                if b"application/json" in head:
                    meta = json.loads(body.decode("utf-8")) if body.strip() else {}
                else:
                    media = body
            return meta, media

        def _do_upload_create(self):
            if not self._authed():
                return self._send(401, {"error": {"message": "unauthenticated"}})
            meta_in, media = self._parse_multipart()
            state["created_seq"] += 1
            fid = f"created-{state['created_seq']}"
            mime = meta_in.get("mimeType") or "application/octet-stream"
            meta = _meta(fid, meta_in.get("name") or fid, mime,
                         meta_in.get("parents") or ["root"], len(media))
            state["files"][fid] = meta
            state["contents"][fid] = media
            state["writes"].append({"op": "create", "file_id": fid,
                                     "name": meta["name"],
                                     "parents": list(meta["parents"]),
                                     "required_revision_id": None,
                                     "result": "ok"})
            state["changes"].append({"fileId": fid, "removed": False,
                                     "file": dict(meta)})
            return self._send(200, meta)

        def do_PATCH(self):
            parsed = urllib.parse.urlparse(self.path)
            params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            m = re.fullmatch(r"/upload/drive/v3/files/([^/]+)", parsed.path)
            if not m:
                return self._send(404, {"error": {"message": "not found"}})
            if not self._authed():
                return self._send(401, {"error": {"message": "unauthenticated"}})
            fid = m.group(1)
            meta = state["files"].get(fid)
            if meta is None:
                return self._send(404, {"error": {"message": "not found"}})
            _meta_in, media = self._parse_multipart()
            required = params.get("requiredRevisionId")
            if required and required != meta["headRevisionId"]:
                state["writes"].append({"op": "update", "file_id": fid,
                                         "required_revision_id": required,
                                         "result": "refused"})
                return self._send(409, {"error": {
                    "message": "revision mismatch",
                    "errors": [{"reason": "revisionMismatch"}]}})
            state["contents"][fid] = media
            meta["size"] = str(len(media))
            _bump_rev(meta)
            state["writes"].append({"op": "update", "file_id": fid,
                                     "required_revision_id": required,
                                     "result": "ok"})
            state["changes"].append({"fileId": fid, "removed": False,
                                     "file": dict(meta)})
            return self._send(200, meta)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
            path = parsed.path
            if path == "/drive/v3/changes/startPageToken":
                if not self._authed():
                    return self._send(401, {"error": {"message": "unauthenticated"}})
                return self._send(200, {"startPageToken": "token-123"})
            if path == "/drive/v3/changes":
                if not self._authed():
                    return self._send(401, {"error": {"message": "unauthenticated"}})
                if state["changes_expired"]:
                    return self._send(410, {"error": {"message": "page token expired"}})
                token = params.get("pageToken") or "token-123"
                idx = 0 if token == "token-123" else int(token.split("-", 1)[1])
                size = int(params.get("pageSize") or 100)
                all_changes = state["changes"]
                page = all_changes[idx:idx + size]
                body = {"changes": page}
                if idx + size < len(all_changes):
                    body["nextPageToken"] = f"chg-{idx + size}"
                else:
                    body["newStartPageToken"] = f"chg-{len(all_changes)}"
                return self._send(200, body)
            if path == "/drive/v3/files":
                if not self._authed():
                    return self._send(401, {"error": {"message": "unauthenticated"}})
                q = params.get("q") or ""
                m = re.search(r"'([^']+)' in parents", q)
                if m and m.group(1) == "folder-secret":
                    return self._send(403, {"error": {"message": "insufficient permissions"}})
                state["list_requests"] += 1
                matched = [f for f in state["files"].values() if _matches(f, q)]
                matched.sort(key=lambda f: f["id"])
                size = int(params.get("pageSize") or 100)
                offset = int(params.get("pageToken") or 0)
                page = matched[offset:offset + size]
                body = {"files": page}
                if offset + size < len(matched):
                    body["nextPageToken"] = str(offset + size)
                return self._send(200, body)
            m = re.fullmatch(r"/drive/v3/files/([^/]+)/export", path)
            if m:
                if not self._authed():
                    return self._send(401, {"error": {"message": "unauthenticated"}})
                meta = state["files"].get(m.group(1))
                if meta is None:
                    return self._send(404, {"error": {"message": "not found"}})
                state["exports"] += 1
                mime = params.get("mimeType") or "text/plain"
                if mime == "text/plain":
                    return self._send(200, f"exported text of {meta['name']}".encode(), "text/plain")
                return self._send(200, f"exported {mime} of {meta['name']}".encode(), mime)
            m = re.fullmatch(r"/drive/v3/files/([^/]+)", path)
            if m:
                if not self._authed():
                    return self._send(401, {"error": {"message": "unauthenticated"}})
                meta = state["files"].get(m.group(1))
                if meta is None:
                    return self._send(404, {"error": {"message": "not found"}})
                if params.get("alt") == "media":
                    if m.group(1) in state["fail_files"]:
                        return self._send(500, {"error": {"message": "injected failure"}})
                    state["downloads"] += 1
                    return self._send(200, state["contents"].get(m.group(1), b""),
                                      "application/octet-stream")
                return self._send(200, meta)
            return self._send(404, {"error": {"message": "not found"}})

    return Handler


def start_server():
    state = build_state()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    return httpd, state, base


def client_secrets_json(base):
    return {"installed": {
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "redirect_uris": ["http://127.0.0.1/callback"],
        "auth_uri": base + "/auth", "token_uri": base + "/token"}}
