"""Minimal Python client SDK for the Bifrost Federation API (S-018).

Speaks HTTP to POST {base}/api/federation/v1/call with the federation
API key in the X-Federation-Key header (separate from the owner token).
Transport is injectable (``exchange``) so tests run against a real
in-process HTTP-shaped fixture without network. Method names match
scripts/federation.py exactly. MCP stdio adapter: deferred (see the
S-018 report) -- the HTTP/OpenAPI surface is the contract for now.
"""
from __future__ import annotations
import json, urllib.request, urllib.error

class SDKError(Exception):
    def __init__(self, code, message="", status=0):
        super().__init__(message or code); self.code=code; self.message=message or code; self.status=status

class BifrostSDK:
    def __init__(self, base_url, api_key, *, exchange=None):
        self.base = str(base_url).rstrip("/"); self._key = api_key; self.exchange = exchange or self._exchange
    def _exchange(self, method, url, headers, body):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r: return r.status, r.read()
        except urllib.error.HTTPError as e: return e.code, e.read()
    def call(self, method, params=None):
        body = json.dumps({"method": method, "params": params or {}}).encode()
        status, raw = self.exchange("POST", f"{self.base}/api/federation/v1/call", {"Content-Type": "application/json", "X-Federation-Key": self._key}, body)
        try: data = json.loads(raw.decode() if isinstance(raw,(bytes,bytearray)) else raw)
        except Exception: raise SDKError("unauthorized", "non-JSON response", status) from None
        if status >= 400 or (isinstance(data, dict) and data.get("error")):
            err = data.get("error") if isinstance(data, dict) else "unauthorized"
            if isinstance(err, dict): raise SDKError(err.get("code","unauthorized"), err.get("message",""), status)
            # viewer shape: {"error": "code: message"} or detail
            text = str(data.get("detail") or err)
            code = text.split(":",1)[0].strip() if ":" in text else text
            raise SDKError(code, text, status)
        return data.get("result", data) if isinstance(data, dict) else data
    # named methods (same names as the service contract)
    def identity(self): return self.call("brain.identity")
    def capabilities(self): return self.call("brain.capabilities")
    def health(self): return self.call("brain.health")
    def corpora_list(self): return self.call("corpora.list")
    def search_hybrid(self, q, **kw): return self.call("search.hybrid", {"q": q, **kw})
    def search_semantic(self, q, **kw): return self.call("search.semantic", {"q": q, **kw})
    def search_keyword(self, q, **kw): return self.call("search.keyword", {"q": q, **kw})
    def search_graph(self, q, **kw): return self.call("search.graph", {"q": q, **kw})
    def documents_get(self, document_id): return self.call("documents.get", {"document_id": document_id})
    def passages_get(self, passage_id): return self.call("passages.get", {"passage_id": passage_id})
    def entities_neighbors(self, entity): return self.call("entities.neighbors", {"entity": entity})
    def graph_path(self, a, b): return self.call("graph.path", {"a": a, "b": b})
    def sources_append(self, **kw): return self.call("sources.append", kw)
    def changes_subscribe(self, cursor=None, **kw): return self.call("changes.subscribe", {"cursor": cursor, **kw})
    def jobs_status(self, job_id=None): return self.call("jobs.status", {"job_id": job_id})
    def jobs_submit(self, **kw): return self.call("jobs.submit", kw)
    def jobs_pause(self, job_id=None): return self.call("jobs.pause", {"job_id": job_id})
    def jobs_resume(self, job_id=None): return self.call("jobs.resume", {"job_id": job_id})
    def project_list(self): return self.call("project.list")
    def project_search(self, q=""): return self.call("project.search", {"q": q})
    def project_events(self, **kw): return self.call("project.events", kw)
    def export_request(self, **kw): return self.call("export.request", kw)
