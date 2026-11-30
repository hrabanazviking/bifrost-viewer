"""OpenRouter adapter -- SAMPLE MODE ONLY (roadmap slice S-009).

Phase 4, roadmap sections 4.2 (cloud features and controls) and 4.3
(precision cost model), section 19 row S-009: "OpenRouter sample mode
only | Budget and data-sharing consent". This module builds on the
S-008 types in ``providers.py``; it does not reinvent them.

There is deliberately NO full-deployment path here. Cloud dispatch is
possible only inside an explicitly consented *sample run*, and every
dispatch passes all of these gates, in this order, BEFORE any HTTP
request is attempted:

1. **Opt-in (4.2 strict no-cloud default).** Cloud use is OFF unless
   an opt-in record exists in the provider state dir
   (``BIFROST_PROVIDER_STATE`` else XDG state, mirroring S-008):
   ``openrouter_optin.json``, a JSON record the owner creates
   deliberately (enabled, consented_by/at, sample caps, budget caps,
   allowed models). Absent or disabled -> ``cloud_not_opted_in``.
   Dispatch code never creates this record; only the explicit owner
   action :func:`create_optin_record` writes one.
2. **Sample caps (S-009).** Hard ceilings in code, applied on top of
   whatever the opt-in record allows: at most 100 documents per run,
   100 requests per run, USD 5.00 projected spend per run, and the
   4.3 baseline excerpt shape (up to six 1,800-character excerpts per
   document). Beyond a cap -> ``sample_limit``.
3. **Data-sharing consent (4.2 content-visibility preflight).** A
   sample run is bound to a :class:`ConsentManifest` listing exactly
   what would leave the machine: per document, per excerpt -- a
   character count and a SHA-256 content hash, never the excerpt text
   in any file. A consent record (``openrouter_consent.json``, owner
   action :func:`create_consent_record`) must exist whose hash equals
   the manifest's hash. None on file -> ``consent_required``; bound
   to a different manifest -> ``consent_mismatch``.
4. **Budget (4.2/4.3).** Prices are never hardcoded: a quote is
   fetched from the public models endpoint, stamped with fetch time
   and a price version derived from the pricing payload. Each
   request's projected cost is refused with ``budget_exhausted`` when
   it would cross the run's spend cap or the S-008 ``BudgetLedger``
   per-job/per-day/per-month ceilings. Actual usage/cost from each
   response is recorded into the same ledger + audit (ids, model,
   tokens, cost, quote version only -- never content, never the key).
5. **Privacy routing (4.2).** A profile with ``requires_zdr`` sends
   OpenRouter provider routing ``data_collection: "deny"``. A
   profile declares it can honor that by carrying ``"zdr"`` in its
   formats; a ``requires_zdr`` profile without it is refused with
   ``privacy_unavailable``.

Error mapping (S-008 taxonomy): 429 -> ``rate_limited`` (with
Retry-After), 401/403 -> ``auth``, 402 -> ``insufficient_balance``,
404 -> ``unsupported_model``, 5xx -> ``server_error``; malformed or
schema-violating structured output -> ``schema_failure`` (output is
validated locally via S-008 ``parse_structured`` and never returned
unvalidated). Embeddings are refused (``unsupported_format``): per
4.3 the local ``nomic-embed-text`` space stays until a separately
tested migration exists.

The API key is read from ``OPENROUTER_API_KEY`` only, is sent only in
the Authorization header, and never appears in errors, the audit log,
the ledger, or any manifest/consent file.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import httpx

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from providers import (  # noqa: E402
    AUTH, BUDGET_EXHAUSTED, CANCELLED, CLOUD_NOT_OPTED_IN,
    CONSENT_MISMATCH, CONSENT_REQUIRED, INSUFFICIENT_BALANCE,
    OVERSIZED_CONTEXT, PRIVACY_UNAVAILABLE, RATE_LIMITED, SAMPLE_LIMIT,
    SCHEMA_FAILURE, SERVER_ERROR, TIMEOUT, TRANSPORT, UNSUPPORTED_FORMAT,
    UNSUPPORTED_MODEL, BudgetCaps, BudgetLedger, EmbedRequest,
    EmbedResult, EmbeddingIdentity, GenerateRequest, GenerateResult,
    ModelProfile, ProviderError, Usage, estimate_tokens_text,
    parse_structured, profile_cost, resolve_provider_state_dir,
)

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
OPTIN_FILENAME = "openrouter_optin.json"
CONSENT_FILENAME = "openrouter_consent.json"

# --- sample-mode hard caps (S-009): code ceilings, config can only tighten ---
HARD_MAX_DOCUMENTS_PER_RUN = 100
HARD_MAX_REQUESTS_PER_RUN = 100
HARD_MAX_SPEND_PER_RUN = 5.00  # USD, projected
HARD_MAX_EXCERPTS_PER_DOCUMENT = 6    # 4.3 baseline shape
HARD_MAX_EXCERPT_CHARS = 1800         # 4.3 baseline shape


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _state_dir(state_dir: Path | None) -> Path:
    return Path(state_dir) if state_dir else resolve_provider_state_dir()


# --- opt-in record (4.2: strict no-cloud default) -----------------------------
@dataclass(frozen=True)
class OptInRecord:
    """The owner's deliberate cloud opt-in, as stored on disk.

    ``max_*`` fields are the owner's caps; the *effective* caps (the
    properties below) are the tighter of the owner's and the hard
    sample-mode ceilings, so a generous record can never widen
    sample mode beyond S-009.
    """
    enabled: bool
    consented_by: str
    consented_at: str
    max_documents: int = HARD_MAX_DOCUMENTS_PER_RUN
    max_requests: int = HARD_MAX_REQUESTS_PER_RUN
    max_spend_per_run: float = HARD_MAX_SPEND_PER_RUN
    allowed_models: tuple = ()
    caps: BudgetCaps = field(default_factory=BudgetCaps)

    @property
    def effective_max_documents(self) -> int:
        return min(self.max_documents, HARD_MAX_DOCUMENTS_PER_RUN)

    @property
    def effective_max_requests(self) -> int:
        return min(self.max_requests, HARD_MAX_REQUESTS_PER_RUN)

    @property
    def effective_max_spend(self) -> float:
        return min(self.max_spend_per_run, HARD_MAX_SPEND_PER_RUN)


def load_optin(state_dir: Path | None = None) -> OptInRecord | None:
    """Read the opt-in record; None when absent. Fail-closed: a record
    that exists but cannot be parsed is treated as no opt-in."""
    path = _state_dir(state_dir) / OPTIN_FILENAME
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        caps_raw = raw.get("budget_caps") or {}
        return OptInRecord(
            enabled=bool(raw["enabled"]),
            consented_by=str(raw["consented_by"]),
            consented_at=str(raw["consented_at"]),
            max_documents=int(raw.get("max_documents",
                                      HARD_MAX_DOCUMENTS_PER_RUN)),
            max_requests=int(raw.get("max_requests",
                                     HARD_MAX_REQUESTS_PER_RUN)),
            max_spend_per_run=float(raw.get("max_spend_per_run",
                                            HARD_MAX_SPEND_PER_RUN)),
            allowed_models=tuple(raw.get("allowed_models") or ()),
            caps=BudgetCaps(job=caps_raw.get("job"),
                            day=caps_raw.get("day"),
                            month=caps_raw.get("month")))
    except (ValueError, KeyError, TypeError):
        return None


def require_optin(state_dir: Path | None = None) -> OptInRecord:
    record = load_optin(state_dir)
    if record is None or not record.enabled:
        raise ProviderError(
            CLOUD_NOT_OPTED_IN,
            "OpenRouter cloud use is off: no enabled opt-in record "
            f"({OPTIN_FILENAME}) in the provider state dir",
            provider="openrouter")
    return record


def create_optin_record(state_dir: Path | None = None, *,
                        consented_by: str, allowed_models: Iterable[str],
                        max_documents: int = HARD_MAX_DOCUMENTS_PER_RUN,
                        max_requests: int = HARD_MAX_REQUESTS_PER_RUN,
                        max_spend_per_run: float = HARD_MAX_SPEND_PER_RUN,
                        caps: BudgetCaps | None = None) -> Path:
    """OWNER ACTION ONLY: deliberately create the opt-in record.

    Nothing in the dispatch path calls this; creating the record is
    the owner's explicit act of turning cloud use on (4.2).
    """
    directory = _state_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    caps = caps or BudgetCaps()
    payload = {
        "enabled": True, "consented_by": consented_by,
        "consented_at": _now_iso(),
        "max_documents": max_documents, "max_requests": max_requests,
        "max_spend_per_run": max_spend_per_run,
        "allowed_models": list(allowed_models),
        "budget_caps": {"job": caps.job, "day": caps.day,
                        "month": caps.month},
    }
    path = directory / OPTIN_FILENAME
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


# --- consent manifest + record (4.2 content-visibility preflight) ------------
@dataclass
class DocumentSample:
    """One document's excerpts in a sample run. The excerpt text lives
    only in this in-memory object, for dispatch; anything written to
    disk is derived from :meth:`ConsentManifest.public_entries`."""
    document_id: str
    excerpts: list


@dataclass
class ConsentManifest:
    """Precisely what would leave the machine in one sample run."""
    documents: list

    @property
    def document_count(self) -> int:
        return len(self.documents)

    @property
    def excerpt_count(self) -> int:
        return sum(len(d.excerpts) for d in self.documents)

    @property
    def total_chars(self) -> int:
        return sum(len(e) for d in self.documents for e in d.excerpts)

    def public_entries(self) -> list:
        """Disk-safe view: ids, counts and content hashes ONLY."""
        return [{
            "document_id": d.document_id,
            "excerpts": [{
                "chars": len(text),
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            } for text in d.excerpts],
        } for d in self.documents]

    def manifest_hash(self) -> str:
        canonical = json.dumps(self.public_entries(), sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def write_public_manifest(self, path: Path) -> Path:
        """Write the owner-review copy (hashes + counts, no text)."""
        payload = {"manifest_hash": self.manifest_hash(),
                   "generated_at": _now_iso(),
                   "documents": self.document_count,
                   "excerpts": self.excerpt_count,
                   "total_chars": self.total_chars,
                   "entries": self.public_entries()}
        path = Path(path)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
        return path


def build_manifest(documents: Iterable) -> ConsentManifest:
    """Build a manifest from ``(document_id, [excerpt, ...])`` pairs,
    enforcing the 4.3 baseline excerpt shape as a sample cap."""
    docs = []
    for document_id, excerpts in documents:
        excerpts = list(excerpts)
        if len(excerpts) > HARD_MAX_EXCERPTS_PER_DOCUMENT:
            raise ProviderError(
                SAMPLE_LIMIT,
                f"document {document_id!r} has {len(excerpts)} excerpts; "
                f"sample mode allows at most "
                f"{HARD_MAX_EXCERPTS_PER_DOCUMENT} per document",
                provider="openrouter")
        for text in excerpts:
            if len(text) > HARD_MAX_EXCERPT_CHARS:
                raise ProviderError(
                    SAMPLE_LIMIT,
                    f"document {document_id!r} has an excerpt of "
                    f"{len(text)} chars; sample mode allows at most "
                    f"{HARD_MAX_EXCERPT_CHARS}",
                    provider="openrouter")
        docs.append(DocumentSample(document_id=str(document_id),
                                   excerpts=excerpts))
    return ConsentManifest(documents=docs)


@dataclass(frozen=True)
class ConsentRecord:
    manifest_hash: str
    approved_by: str
    approved_at: str


def load_consent(state_dir: Path | None = None) -> ConsentRecord | None:
    path = _state_dir(state_dir) / CONSENT_FILENAME
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return ConsentRecord(manifest_hash=str(raw["manifest_hash"]),
                             approved_by=str(raw["approved_by"]),
                             approved_at=str(raw["approved_at"]))
    except (ValueError, KeyError, TypeError):
        return None


def require_consent(manifest: ConsentManifest,
                    state_dir: Path | None = None) -> ConsentRecord:
    record = load_consent(state_dir)
    if record is None:
        raise ProviderError(
            CONSENT_REQUIRED,
            "no data-sharing consent record on file for a sample run; "
            "the owner must approve the consent manifest first",
            provider="openrouter")
    if record.manifest_hash != manifest.manifest_hash():
        raise ProviderError(
            CONSENT_MISMATCH,
            "consent on file is bound to a different manifest "
            f"(consented {record.manifest_hash[:12]}..., this run "
            f"{manifest.manifest_hash()[:12]}...); changed documents or "
            "excerpts invalidate prior consent",
            provider="openrouter")
    return record


def create_consent_record(state_dir: Path | None,
                          manifest: ConsentManifest, *,
                          approved_by: str) -> Path:
    """OWNER ACTION ONLY: approve exactly this manifest for dispatch.

    Nothing in the dispatch path calls this. The record stores the
    manifest hash + approver + timestamp -- never excerpt text.
    """
    directory = _state_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"manifest_hash": manifest.manifest_hash(),
               "approved_by": approved_by, "approved_at": _now_iso(),
               "documents": manifest.document_count,
               "excerpts": manifest.excerpt_count}
    path = directory / CONSENT_FILENAME
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


# --- priced quotes (4.3: fetched, stamped, never hardcoded) -------------------
@dataclass(frozen=True)
class ModelQuote:
    """A model's price, fetched from the models endpoint and stamped
    with fetch time + a price version derived from the pricing
    payload itself, so a later price change is visible, not silent."""
    model_id: str
    prompt_per_token: float
    completion_per_token: float
    fetched_at: float
    price_version: str

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens * self.prompt_per_token
                + output_tokens * self.completion_per_token)

    @property
    def fetched_at_iso(self) -> str:
        return datetime.fromtimestamp(self.fetched_at,
                                      tz=timezone.utc).isoformat()


def quote_from_models_payload(payload: dict, model_id: str) -> ModelQuote:
    for entry in payload.get("data", []):
        if entry.get("id") != model_id:
            continue
        pricing = entry.get("pricing") or {}
        try:
            prompt_price = float(pricing["prompt"])
            completion_price = float(pricing["completion"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                TRANSPORT, f"model {model_id!r} has no usable pricing "
                "in the models payload", provider="openrouter") from exc
        fingerprint = hashlib.sha256(json.dumps(
            pricing, sort_keys=True).encode("utf-8")).hexdigest()[:12]
        return ModelQuote(model_id=model_id,
                          prompt_per_token=prompt_price,
                          completion_per_token=completion_price,
                          fetched_at=time.time(),
                          price_version=f"openrouter-models:{fingerprint}")
    raise ProviderError(UNSUPPORTED_MODEL,
                        f"model {model_id!r} not in the models payload",
                        provider="openrouter")


# --- sample run ---------------------------------------------------------------
@dataclass
class SampleRun:
    """One consented sample run: the only context in which this
    provider will dispatch. Created by ``begin_sample_run`` after the
    opt-in, cap and consent gates pass and a quote is stamped."""
    manifest: ConsentManifest
    model_id: str
    quote: ModelQuote
    optin: OptInRecord
    consent: ConsentRecord
    started_at: float = field(default_factory=time.time)
    requests_made: int = 0
    projected_spend: float = 0.0
    actual_spend: float = 0.0


class OpenRouterProvider:
    """Real httpx adapter for OpenRouter, sample mode only (S-009).

    Base URL from ``OPENROUTER_BASE_URL`` (public API default), key
    from ``OPENROUTER_API_KEY`` only. All gates live in this class, so
    a direct call and a ``BoundedExecutor`` failover step pass exactly
    the same checks; there is no dispatch path around them.
    """
    name = "openrouter"

    def __init__(self, *, api_key: str | None = None,
                 base_url: str | None = None, timeout: float = 120.0,
                 transport=None, state_dir: Path | None = None,
                 ledger: BudgetLedger | None = None):
        self.api_key = (api_key if api_key is not None
                        else os.environ.get("OPENROUTER_API_KEY", ""))
        self.base_url = (base_url or os.environ.get(
            "OPENROUTER_BASE_URL", DEFAULT_BASE_URL)).rstrip("/")
        self.timeout = timeout
        self._transport = transport
        self.state_dir = _state_dir(state_dir)
        self.ledger = (ledger if ledger is not None
                       else BudgetLedger(self.state_dir))
        self._usage: dict = {}
        self._cancelled: set = set()
        self._quotes: dict = {}
        self._run: SampleRun | None = None

    # -- profiles / interface basics --
    def chat_profile(self, model_id: str,
                     quote: ModelQuote | None = None) -> ModelProfile:
        q = quote or self._quotes.get(model_id)
        return ModelProfile(
            model_id=model_id, provider=self.name,
            formats=frozenset({"text", "json_schema", "zdr"}),
            max_context=128000, max_output_tokens=4096,
            price_in_per_1k=(q.prompt_per_token * 1000 if q else 0.0),
            price_out_per_1k=(q.completion_per_token * 1000 if q else 0.0))

    def capabilities(self, profile: ModelProfile) -> dict:
        return {
            "provider": self.name, "model": profile.model_id,
            "structured_output": "json_schema" in profile.formats,
            "formats": sorted(profile.formats),
            "max_context": profile.max_context,
            "max_output_tokens": profile.max_output_tokens,
            "embedding": False,  # 4.3: local embedding space stays
            "local": False, "cloud": True, "sample_mode_only": True,
            "zdr": True,  # routing deny is always sendable (see gates)
            "zdr_routing": "data_collection: deny",
        }

    def estimate_tokens(self, text: str) -> int:
        return estimate_tokens_text(text)

    def estimate_cost(self, profile: ModelProfile, input_tokens: int,
                      output_tokens: int) -> float:
        quote = self._quotes.get(profile.model_id)
        if quote is not None:
            return quote.cost(input_tokens, output_tokens)
        return profile_cost(profile, input_tokens, output_tokens)

    def usage(self, request_id: str) -> Usage | None:
        return self._usage.get(request_id)

    async def cancel(self, request_id: str) -> bool:
        self._cancelled.add(request_id)
        return True

    # -- HTTP plumbing (never carries the key into errors) --
    def _client(self) -> httpx.AsyncClient:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return httpx.AsyncClient(base_url=self.base_url,
                                 timeout=self.timeout,
                                 transport=self._transport, headers=headers)

    def _raise_mapped(self, resp: httpx.Response):
        if resp.status_code < 400:
            return
        body = resp.text[:300]
        kind = SERVER_ERROR
        if resp.status_code == 429:
            kind = RATE_LIMITED
        elif resp.status_code in (401, 403):
            kind = AUTH
        elif resp.status_code == 402:
            kind = INSUFFICIENT_BALANCE
        elif resp.status_code == 404:
            kind = UNSUPPORTED_MODEL
        elif resp.status_code == 400 and "context" in body.lower():
            kind = OVERSIZED_CONTEXT
        elif resp.status_code < 500:
            kind = TRANSPORT
        retry_after = None
        raw = resp.headers.get("Retry-After")
        if raw:
            try:
                retry_after = float(raw)
            except ValueError:
                retry_after = None
        raise ProviderError(kind, f"openrouter HTTP {resp.status_code}: "
                            f"{body}", retry_after=retry_after,
                            status=resp.status_code, provider=self.name)

    async def _request(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            async with self._client() as client:
                resp = await client.request(method, path, **kw)
        except httpx.TimeoutException as exc:
            raise ProviderError(TIMEOUT, f"openrouter timeout: {exc}",
                                provider=self.name) from exc
        except httpx.TransportError as exc:
            raise ProviderError(TRANSPORT, f"openrouter transport: {exc}",
                                provider=self.name) from exc
        self._raise_mapped(resp)
        return resp

    # -- model discovery + quotes (read-only, no user data leaves) --
    async def fetch_models_payload(self) -> dict:
        resp = await self._request("GET", "/models")
        try:
            return resp.json()
        except ValueError as exc:
            raise ProviderError(TRANSPORT, "models payload is not JSON",
                                provider=self.name) from exc

    async def list_models(self) -> list:
        payload = await self.fetch_models_payload()
        return [m.get("id", "") for m in payload.get("data", [])]

    async def health(self) -> dict:
        try:
            models = await self.list_models()
        except ProviderError as exc:
            return {"ok": False, "provider": self.name, "error": exc.kind}
        return {"ok": True, "provider": self.name, "models": len(models)}

    async def fetch_quote(self, model_id: str) -> ModelQuote:
        payload = await self.fetch_models_payload()
        quote = quote_from_models_payload(payload, model_id)
        self._quotes[model_id] = quote
        return quote

    def quote(self, model_id: str) -> ModelQuote | None:
        return self._quotes.get(model_id)

    # -- sample run lifecycle --
    def forecast_run_cost(self, manifest: ConsentManifest,
                          quote: ModelQuote, *,
                          max_output_tokens: int = 512) -> float:
        """4.3 forecast: one request per document; input estimated
        from excerpt characters, output at the run's output cap."""
        total = 0.0
        for doc in manifest.documents:
            est_in = self.estimate_tokens("".join(doc.excerpts))
            total += quote.cost(est_in, max_output_tokens)
        return total

    async def begin_sample_run(self, manifest: ConsentManifest, *,
                               model_id: str,
                               max_output_tokens: int = 512) -> SampleRun:
        """Open a consented sample run. Gates, in order, all before
        any chat dispatch: opt-in -> sample caps -> consent ->
        allowed model -> stamped quote -> run-spend forecast."""
        optin = require_optin(self.state_dir)
        if manifest.document_count > optin.effective_max_documents:
            raise ProviderError(
                SAMPLE_LIMIT,
                f"run has {manifest.document_count} documents; sample "
                f"mode allows at most {optin.effective_max_documents} "
                "per run", provider=self.name)
        if manifest.document_count > optin.effective_max_requests:
            raise ProviderError(
                SAMPLE_LIMIT,
                "run would need more requests (one per document) than "
                f"the per-run request cap {optin.effective_max_requests}",
                provider=self.name)
        consent = require_consent(manifest, self.state_dir)
        if optin.allowed_models and model_id not in optin.allowed_models:
            raise ProviderError(
                UNSUPPORTED_MODEL,
                f"model {model_id!r} is not in the opt-in record's "
                "allowed models", provider=self.name)
        quote = await self.fetch_quote(model_id)
        forecast = self.forecast_run_cost(manifest, quote,
                                          max_output_tokens=max_output_tokens)
        if forecast > optin.effective_max_spend:
            raise ProviderError(
                BUDGET_EXHAUSTED,
                f"forecast run cost {forecast:.6f} exceeds the sample "
                f"run cap {optin.effective_max_spend:.6f}",
                provider=self.name)
        run = SampleRun(manifest=manifest, model_id=model_id, quote=quote,
                        optin=optin, consent=consent)
        self._run = run
        self.ledger.audit({
            "event": "sample_run_begin", "provider": self.name,
            "model": model_id, "manifest_hash": manifest.manifest_hash(),
            "documents": manifest.document_count,
            "excerpts": manifest.excerpt_count,
            "forecast_cost": forecast,
            "price_version": quote.price_version,
            "quote_fetched_at": quote.fetched_at_iso})
        return run

    def end_sample_run(self):
        if self._run is not None:
            self.ledger.audit({
                "event": "sample_run_end", "provider": self.name,
                "model": self._run.model_id,
                "manifest_hash": self._run.manifest.manifest_hash(),
                "requests": self._run.requests_made,
                "actual_cost": self._run.actual_spend})
        self._run = None

    @property
    def active_run(self) -> SampleRun | None:
        return self._run

    # -- dispatch (the only cloud-writing path; fully gated) --
    async def generate_structured(self, profile: ModelProfile,
                                  request: GenerateRequest) -> GenerateResult:
        optin = require_optin(self.state_dir)
        run = self._run
        if run is None:
            raise ProviderError(
                CONSENT_REQUIRED,
                "no consented sample run is active; cloud dispatch "
                "requires begin_sample_run with owner consent bound to "
                "the run's manifest", provider=self.name)
        if profile.model_id != run.model_id:
            raise ProviderError(
                CONSENT_MISMATCH,
                f"profile model {profile.model_id!r} is not the model "
                f"the active consented run covers ({run.model_id!r})",
                provider=self.name)
        if run.requests_made >= optin.effective_max_requests:
            raise ProviderError(
                SAMPLE_LIMIT,
                f"sample run request cap "
                f"{optin.effective_max_requests} already reached",
                provider=self.name)
        if profile.requires_zdr and "zdr" not in profile.formats:
            raise ProviderError(
                PRIVACY_UNAVAILABLE,
                "profile requires zero data retention but does not "
                "declare ZDR routing support ('zdr' in formats); "
                "refusing rather than sending unprotected",
                provider=self.name)
        quote = run.quote
        est_in = self.estimate_tokens((request.system or "") + request.prompt)
        projected = quote.cost(est_in, request.max_output_tokens)
        if run.projected_spend + projected > optin.effective_max_spend:
            raise ProviderError(
                BUDGET_EXHAUSTED,
                f"projected run spend {run.projected_spend + projected:.6f} "
                f"would exceed the sample run cap "
                f"{optin.effective_max_spend:.6f}", provider=self.name)
        # Ledger ceilings (per-job / per-day / per-month) -- hard stop
        # before dispatch; no fallback may bypass a cap (4.2).
        self.ledger.check(request.job_id, projected, optin.caps)
        messages = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        payload: dict = {
            "model": profile.model_id, "messages": messages,
            "temperature": request.temperature,
            "max_tokens": request.max_output_tokens,
            "usage": {"include": True},  # actual cost in the response
        }
        if request.schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "bifrost_output", "strict": True,
                                "schema": request.schema}}
        if profile.requires_zdr:
            payload["provider"] = {"data_collection": "deny"}
        resp = await self._request("POST", "/chat/completions", json=payload)
        if request.request_id in self._cancelled:
            raise ProviderError(CANCELLED, "request cancelled",
                                provider=self.name)
        try:
            body = resp.json()
            text = body["choices"][0]["message"]["content"]
            if not isinstance(text, str):
                raise TypeError("content is not a string")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError(SCHEMA_FAILURE,
                                f"malformed chat response shape: {exc}",
                                provider=self.name) from exc
        data = (parse_structured(text, request.schema, provider=self.name)
                if request.schema is not None else text)
        raw_usage = body.get("usage") or {}
        in_tokens = int(raw_usage.get("prompt_tokens", 0))
        out_tokens = int(raw_usage.get("completion_tokens", 0))
        reported_cost = raw_usage.get("cost")
        cost = (float(reported_cost) if reported_cost is not None
                else quote.cost(in_tokens, out_tokens))
        usage = Usage(input_tokens=in_tokens, output_tokens=out_tokens,
                      cost=cost,
                      provider_request_id=body.get("id") or request.request_id)
        self._usage[request.request_id] = usage
        run.requests_made += 1
        run.projected_spend += projected
        run.actual_spend += cost
        # Record actuals: ledger charge (idempotent per request_id, so
        # an executor recording the same result never double-charges)
        # + audit with ids/model/tokens/cost/quote version only.
        self.ledger.charge(job_id=request.job_id,
                           request_id=request.request_id,
                           provider=self.name, model=profile.model_id,
                           amount=cost)
        self.ledger.audit({
            "event": "openrouter_dispatch", "provider": self.name,
            "model": profile.model_id, "job_id": request.job_id,
            "request_id": request.request_id,
            "provider_request_id": usage.provider_request_id,
            "manifest_hash": run.manifest.manifest_hash(),
            "input_tokens": in_tokens, "output_tokens": out_tokens,
            "cost": cost, "projected_cost": projected,
            "price_version": quote.price_version,
            "quote_fetched_at": quote.fetched_at_iso,
            "outcome": "ok"})
        return GenerateResult(request_id=request.request_id, data=data,
                              raw_text=text, usage=usage, provider=self.name,
                              model=profile.model_id)

    async def embed(self, identity: EmbeddingIdentity,
                    request: EmbedRequest) -> EmbedResult:
        raise ProviderError(
            UNSUPPORTED_FORMAT,
            "OpenRouter sample mode (S-009) is chat-only; embeddings "
            "stay on the local nomic-embed-text space (4.3)",
            provider=self.name)
