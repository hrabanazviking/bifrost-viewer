"""Provider adapter interface and bounded async executor for Bifrost.

Roadmap slice S-008 (Phase 4 -- provider abstraction and bounded
inference; roadmap sections 4.1, 4.2, 4.4, 4.5).

Design:
* A provider-neutral :class:`ModelProvider` protocol. Graph logic
  never talks to a vendor directly; it talks to this interface and
  receives normalized results with usage accounting.
* One exception type, :class:`ProviderError`, with a stable ``kind``
  code from the 4.1 taxonomy (mirroring job_store.py's stable-code
  style): timeout, rate_limited, server_error, auth,
  insufficient_balance, unsupported_model, unsupported_format,
  schema_failure, oversized_context, cancelled, safety_refusal,
  transport -- plus two house additions in the same style:
  ``budget_exhausted`` (4.2 spend ceilings) and
  ``embedding_mismatch`` (4.4 hard refusal). ``queue_full`` is the
  executor's local admission refusal (4.5 queue bound).
* :class:`ModelProfile` carries a stable model ID, provider, endpoint
  preference, privacy constraints (``requires_zdr`` / ``local_only``),
  output-format support, max context and max output tokens.
  :class:`EmbeddingIdentity` (model + dimension + vector-space id) is
  a *separate* identity from chat interchangeability (4.1): the
  executor hard-refuses to mix embeddings from a different identity,
  even when dimensions happen to match.
* :class:`OllamaProvider` is the real local adapter (httpx) against
  ``VIEWER_OLLAMA_URL`` -- env only, with the same localhost default
  the existing code and tests already use. Local cost is 0 currency;
  resource time is reported instead (4.3).
* :class:`BoundedExecutor` is asyncio-based (4.5: bounded async
  tasks, never one OS process per request) with configurable max
  in-flight, requests/tokens-per-minute limiters, a queue bound,
  per-request timeout and a retry budget. Retries use exponential
  backoff with a capped delay plus jitter, respect ``Retry-After``
  on 429, and never retry auth errors. Failover is the explicit 4.2
  decision tree, in order: retry same provider -> alternate provider
  for the same model -> approved alternate model -> optional local
  fallback; every step is recorded in an append-only audit log.
* :class:`BudgetLedger` keeps per-job / per-day / per-month spend in
  a small SQLite store under a state dir resolved like job_store's
  (``BIFROST_PROVIDER_STATE`` env override, else XDG state). Cost is
  estimated before dispatch and actual usage is recorded on every
  response; at a cap the executor hard-stops with
  ``budget_exhausted`` -- no cloud fallback may bypass a cap; a local
  (zero-cost) fallback may still serve when the chain permits it.
* The audit log is append-only JSONL beside the ledger. It records
  request id, provider, model, tokens, cost, outcome and failover
  step -- never prompt/response content, never any credential.
* JSON schema validation is a small self-contained validator for the
  subset the house needs (type object/array/string/number/integer/
  boolean/null, required, properties, items, enum). No new
  dependency is introduced.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import random
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import httpx

# --- normalized error taxonomy (roadmap 4.1) --------------------------------
TIMEOUT = "timeout"
RATE_LIMITED = "rate_limited"
SERVER_ERROR = "server_error"
AUTH = "auth"
INSUFFICIENT_BALANCE = "insufficient_balance"
UNSUPPORTED_MODEL = "unsupported_model"
UNSUPPORTED_FORMAT = "unsupported_format"
SCHEMA_FAILURE = "schema_failure"
OVERSIZED_CONTEXT = "oversized_context"
CANCELLED = "cancelled"
SAFETY_REFUSAL = "safety_refusal"
TRANSPORT = "transport"
BUDGET_EXHAUSTED = "budget_exhausted"
EMBEDDING_MISMATCH = "embedding_mismatch"
QUEUE_FULL = "queue_full"
# S-009 (OpenRouter sample mode) additions, same stable-code style:
CLOUD_NOT_OPTED_IN = "cloud_not_opted_in"  # 4.2 strict no-cloud default
CONSENT_REQUIRED = "consent_required"      # 4.2 consent preflight, none on file
CONSENT_MISMATCH = "consent_mismatch"      # consent bound to another manifest
SAMPLE_LIMIT = "sample_limit"              # S-009 sample-mode hard caps
PRIVACY_UNAVAILABLE = "privacy_unavailable"  # 4.2 ZDR required, not honor-able

ERROR_KINDS = {
    TIMEOUT, RATE_LIMITED, SERVER_ERROR, AUTH, INSUFFICIENT_BALANCE,
    UNSUPPORTED_MODEL, UNSUPPORTED_FORMAT, SCHEMA_FAILURE,
    OVERSIZED_CONTEXT, CANCELLED, SAFETY_REFUSAL, TRANSPORT,
    BUDGET_EXHAUSTED, EMBEDDING_MISMATCH, QUEUE_FULL,
    CLOUD_NOT_OPTED_IN, CONSENT_REQUIRED, CONSENT_MISMATCH,
    SAMPLE_LIMIT, PRIVACY_UNAVAILABLE,
}
# Kinds worth a bounded retry on the same provider (4.2). Auth is never
# retried with the same credentials; schema/budget/mismatch move along
# the failover tree or stop, they do not retry blindly.
RETRYABLE = {TIMEOUT, RATE_LIMITED, SERVER_ERROR, TRANSPORT}


class ProviderError(Exception):
    """The one normalized provider error; ``kind`` is a stable code."""

    def __init__(self, kind: str, message: str = "", *,
                 retry_after: float | None = None,
                 status: int | None = None,
                 provider: str | None = None):
        if kind not in ERROR_KINDS:
            raise ValueError(f"unknown provider error kind: {kind!r}")
        super().__init__(message or kind)
        self.kind = kind
        self.message = message or kind
        self.retry_after = retry_after
        self.status = status
        self.provider = provider

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"ProviderError({self.kind!r}, {self.message!r})"


# --- identities, profiles, requests, results ---------------------------------
@dataclass(frozen=True)
class EmbeddingIdentity:
    """Exact embedding identity (4.1): model + dimension + space id.

    Two identities are interchangeable only if *all three* match;
    equal dimensions alone never make embeddings compatible.
    """
    model: str
    dimension: int
    vector_space_id: str

    def key(self) -> tuple:
        return (self.model, self.dimension, self.vector_space_id)


@dataclass(frozen=True)
class ModelProfile:
    """Stable per-model profile (4.1). Prices are per 1k tokens in
    ``currency``; local profiles price at 0 and report resource time."""
    model_id: str
    provider: str
    endpoint_preference: str = "default"
    requires_zdr: bool = False
    local_only: bool = False
    formats: frozenset = frozenset({"text"})
    max_context: int = 8192
    max_output_tokens: int = 1024
    price_in_per_1k: float = 0.0
    price_out_per_1k: float = 0.0
    currency: str = "USD"
    is_local: bool = False
    embedding: EmbeddingIdentity | None = None


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    currency: str = "USD"
    provider_request_id: str | None = None
    resource_seconds: float = 0.0  # local providers: wall/resource time

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class GenerateRequest:
    prompt: str
    profile_hint: str = ""  # stable model id the caller asked for
    system: str | None = None
    schema: dict | None = None
    max_output_tokens: int = 512
    temperature: float = 0.0
    job_id: str = "adhoc"
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass
class GenerateResult:
    request_id: str
    data: Any  # parsed, schema-validated JSON when a schema was given
    raw_text: str
    usage: Usage
    provider: str
    model: str
    failover_step: int = 0


@dataclass
class EmbedRequest:
    texts: list
    identity: EmbeddingIdentity
    job_id: str = "adhoc"
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)


@dataclass
class EmbedResult:
    request_id: str
    vectors: list
    usage: Usage
    provider: str
    identity: EmbeddingIdentity
    failover_step: int = 0


# --- JSON schema validation (self-contained subset) --------------------------
_TYPE_CHECKS = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def validate_schema(instance: Any, schema: dict, path: str = "$") -> list:
    """Validate ``instance`` against the supported schema subset.

    Returns a list of human-readable errors; empty means valid.
    Supported: type (single or list), enum, required, properties,
    items. Unknown keywords are ignored, never treated as failures.
    """
    errors: list = []
    if not isinstance(schema, dict):
        return [f"{path}: schema is not an object"]
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} not in enum {schema['enum']!r}")
    declared = schema.get("type")
    if declared is not None:
        types = declared if isinstance(declared, list) else [declared]
        if not any(_TYPE_CHECKS.get(t, lambda v: False)(instance) for t in types):
            errors.append(
                f"{path}: expected type {declared!r}, got {type(instance).__name__}")
            return errors  # deeper checks would be noise
    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: missing required property {key!r}")
        props = schema.get("properties", {})
        for key, subschema in props.items():
            if key in instance:
                errors.extend(validate_schema(instance[key], subschema, f"{path}.{key}"))
    if isinstance(instance, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(instance):
            errors.extend(validate_schema(item, schema["items"], f"{path}[{i}]"))
    return errors


def parse_structured(text: str, schema: dict | None, *, provider: str = "") -> Any:
    """Parse + validate a structured response; never returns invalid data.

    Malformed JSON or a schema violation raises ``schema_failure``.
    """
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise ProviderError(SCHEMA_FAILURE, f"malformed JSON output: {exc}",
                            provider=provider) from exc
    if schema is not None:
        errors = validate_schema(data, schema)
        if errors:
            raise ProviderError(SCHEMA_FAILURE,
                                "schema violation: " + "; ".join(errors[:5]),
                                provider=provider)
    return data


# --- provider interface (roadmap 4.1) ----------------------------------------
@runtime_checkable
class ModelProvider(Protocol):
    """Provider-neutral interface. Implementations are adapters;
    callers (graph logic, the executor) depend only on this shape."""
    name: str

    async def list_models(self) -> list: ...
    def capabilities(self, profile: ModelProfile) -> dict: ...
    def estimate_tokens(self, text: str) -> int: ...
    def estimate_cost(self, profile: ModelProfile, input_tokens: int,
                      output_tokens: int) -> float: ...
    async def health(self) -> dict: ...
    async def generate_structured(self, profile: ModelProfile,
                                  request: GenerateRequest) -> GenerateResult: ...
    async def embed(self, identity: EmbeddingIdentity,
                    request: EmbedRequest) -> EmbedResult: ...
    async def cancel(self, request_id: str) -> bool: ...
    def usage(self, request_id: str) -> Usage | None: ...


def estimate_tokens_text(text: str) -> int:
    """Character-based token *estimate* (~4 chars/token for English).

    Documented as an estimate only (4.2/4.3): used for pre-dispatch
    budgeting and rate limiting; actual usage always comes from the
    provider's own response accounting.
    """
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


def profile_cost(profile: ModelProfile, input_tokens: int, output_tokens: int) -> float:
    if profile.is_local:
        return 0.0
    return (input_tokens / 1000.0 * profile.price_in_per_1k
            + output_tokens / 1000.0 * profile.price_out_per_1k)


# --- Ollama adapter (real local backend) --------------------------------------
_KNOWN_EMBED_DIMS = {"nomic-embed-text": 768}


class OllamaProvider:
    """Real adapter over httpx against a local Ollama server.

    Base URL comes from ``VIEWER_OLLAMA_URL`` (env only; the localhost
    default is the one the existing code/tests already use). Chat and
    embed model names come from ``VIEWER_CHAT_MODEL`` /
    ``VIEWER_EMBED_MODEL`` with the house defaults.
    """
    name = "ollama"

    def __init__(self, base_url: str | None = None, *,
                 chat_model: str | None = None, embed_model: str | None = None,
                 timeout: float = 120.0, transport=None):
        self.base_url = (base_url or os.environ.get(
            "VIEWER_OLLAMA_URL", "http://localhost:11434")).rstrip("/")
        self.chat_model = chat_model or os.environ.get(
            "VIEWER_CHAT_MODEL", "llama3.2:3b")
        self.embed_model = embed_model or os.environ.get(
            "VIEWER_EMBED_MODEL", "nomic-embed-text")
        self.timeout = timeout
        self._transport = transport
        self._usage: dict = {}
        self._cancelled: set = set()

    # -- profiles / identity --
    def chat_profile(self, model: str | None = None) -> ModelProfile:
        model = model or self.chat_model
        return ModelProfile(
            model_id=model, provider=self.name, local_only=True, is_local=True,
            formats=frozenset({"text", "json_object", "json_schema"}),
            max_context=131072, max_output_tokens=4096)

    def embedding_identity(self, model: str | None = None) -> EmbeddingIdentity:
        model = model or self.embed_model
        base = model.split(":")[0]
        dim = _KNOWN_EMBED_DIMS.get(base)
        if dim is None:
            raise ProviderError(UNSUPPORTED_MODEL,
                                f"no known embedding dimension for {model!r}",
                                provider=self.name)
        return EmbeddingIdentity(model=model, dimension=dim,
                                 vector_space_id=f"{base}:v1:{dim}")

    # -- interface --
    def capabilities(self, profile: ModelProfile) -> dict:
        return {
            "provider": self.name, "model": profile.model_id,
            "structured_output": "json_schema" in profile.formats,
            "formats": sorted(profile.formats),
            "max_context": profile.max_context,
            "max_output_tokens": profile.max_output_tokens,
            "embedding": profile.embedding is not None,
            "local": True, "zdr": True,  # nothing leaves the machine
        }

    def estimate_tokens(self, text: str) -> int:
        return estimate_tokens_text(text)

    def estimate_cost(self, profile: ModelProfile, input_tokens: int,
                      output_tokens: int) -> float:
        return 0.0  # local: zero currency; resource time is reported

    def usage(self, request_id: str) -> Usage | None:
        return self._usage.get(request_id)

    async def cancel(self, request_id: str) -> bool:
        # Ollama has no server-side cancel; mark the id so a late
        # response is surfaced as cancelled instead of valid output.
        self._cancelled.add(request_id)
        return True

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout,
                                 transport=self._transport)

    def _raise_mapped(self, resp: httpx.Response):
        if resp.status_code < 400:
            return
        body = resp.text[:300]
        kind = SERVER_ERROR
        if resp.status_code == 429:
            kind = RATE_LIMITED
        elif resp.status_code in (401, 403):
            kind = AUTH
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
        raise ProviderError(kind, f"ollama HTTP {resp.status_code}: {body}",
                            retry_after=retry_after, status=resp.status_code,
                            provider=self.name)

    async def _request(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            async with self._client() as client:
                resp = await client.request(method, path, **kw)
        except httpx.TimeoutException as exc:
            raise ProviderError(TIMEOUT, f"ollama timeout: {exc}",
                                provider=self.name) from exc
        except httpx.TransportError as exc:
            raise ProviderError(TRANSPORT, f"ollama transport: {exc}",
                                provider=self.name) from exc
        self._raise_mapped(resp)
        return resp

    async def list_models(self) -> list:
        resp = await self._request("GET", "/api/tags")
        return [m.get("name", "") for m in resp.json().get("models", [])]

    async def health(self) -> dict:
        try:
            models = await self.list_models()
        except ProviderError as exc:
            return {"ok": False, "provider": self.name, "error": exc.kind}
        return {"ok": True, "provider": self.name, "models": len(models)}

    async def generate_structured(self, profile: ModelProfile,
                                  request: GenerateRequest) -> GenerateResult:
        messages = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        payload: dict = {
            "model": profile.model_id, "messages": messages, "stream": False,
            "options": {"temperature": request.temperature,
                        "num_predict": request.max_output_tokens},
        }
        if request.schema is not None:
            payload["format"] = request.schema  # Ollama structured output
        started = time.monotonic()
        resp = await self._request("POST", "/api/chat", json=payload)
        elapsed = time.monotonic() - started
        if request.request_id in self._cancelled:
            raise ProviderError(CANCELLED, "request cancelled", provider=self.name)
        body = resp.json()
        text = (body.get("message") or {}).get("content", "")
        data = (parse_structured(text, request.schema, provider=self.name)
                if request.schema is not None else text)
        usage = Usage(
            input_tokens=int(body.get("prompt_eval_count", 0)),
            output_tokens=int(body.get("eval_count", 0)),
            cost=0.0, provider_request_id=request.request_id,
            resource_seconds=elapsed)
        self._usage[request.request_id] = usage
        return GenerateResult(request_id=request.request_id, data=data,
                              raw_text=text, usage=usage, provider=self.name,
                              model=profile.model_id)

    async def embed(self, identity: EmbeddingIdentity,
                    request: EmbedRequest) -> EmbedResult:
        if identity.model != self.embed_model:
            raise ProviderError(EMBEDDING_MISMATCH,
                                f"adapter serves {self.embed_model!r}, "
                                f"request identity is {identity.model!r}",
                                provider=self.name)
        started = time.monotonic()
        # Same call shape as viewer.py's ollama_embed: /api/embed, input list.
        resp = await self._request("POST", "/api/embed", json={
            "model": identity.model, "input": request.texts})
        elapsed = time.monotonic() - started
        vectors = resp.json().get("embeddings") or []
        if len(vectors) != len(request.texts):
            raise ProviderError(SCHEMA_FAILURE,
                                "embedding count does not match input count",
                                provider=self.name)
        for vec in vectors:
            if len(vec) != identity.dimension:
                raise ProviderError(EMBEDDING_MISMATCH,
                                    f"vector dimension {len(vec)} != identity "
                                    f"dimension {identity.dimension}",
                                    provider=self.name)
        usage = Usage(input_tokens=int(resp.json().get("prompt_eval_count", 0)),
                      cost=0.0, provider_request_id=request.request_id,
                      resource_seconds=elapsed)
        self._usage[request.request_id] = usage
        return EmbedResult(request_id=request.request_id, vectors=vectors,
                           usage=usage, provider=self.name, identity=identity)


# --- rate limiting (roadmap 4.2) ----------------------------------------------
class TokenBucket:
    """Async token bucket: ``rate_per_minute`` refill, ``burst`` capacity.

    Used for both requests-per-minute (cost 1 per request) and
    tokens-per-minute (cost = estimated tokens). Acquisitions are
    serialized by a lock so concurrent waiters cannot over-draw.
    """

    def __init__(self, rate_per_minute: float, burst: float | None = None):
        self.rate = float(rate_per_minute) / 60.0  # tokens per second
        self.capacity = float(burst if burst is not None else rate_per_minute)
        self.tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, n: float = 1.0):
        n = min(n, self.capacity) if self.capacity > 0 else n
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity,
                                  self.tokens + (now - self._updated) * self.rate)
                self._updated = now
                if self.tokens >= n:
                    self.tokens -= n
                    return
                wait = (n - self.tokens) / self.rate if self.rate > 0 else 1.0
                await asyncio.sleep(min(wait, 5.0))


# --- budget ledger + audit log (roadmap 4.2/4.3) -------------------------------
def resolve_provider_state_dir() -> Path:
    configured = os.environ.get("BIFROST_PROVIDER_STATE")
    if configured:
        return Path(configured).expanduser()
    state_home = Path(os.environ.get(
        "XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    return state_home / "bifrost"


@dataclass(frozen=True)
class BudgetCaps:
    job: float | None = None
    day: float | None = None
    month: float | None = None


class BudgetLedger:
    """SQLite spend ledger + append-only JSONL audit log.

    Spend periods are UTC days/months. The audit log records every
    attempt (including failures, at zero charged cost) and never
    contains prompt/response content or credentials.
    """

    def __init__(self, state_dir: Path | None = None):
        self.dir = Path(state_dir) if state_dir else resolve_provider_state_dir()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "providers.sqlite3"
        self.audit_path = self.dir / "provider_audit.jsonl"
        with self._conn() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS charges (
                ts REAL NOT NULL, day TEXT NOT NULL, month TEXT NOT NULL,
                job_id TEXT NOT NULL, request_id TEXT NOT NULL,
                provider TEXT NOT NULL, model TEXT NOT NULL,
                amount REAL NOT NULL)""")
            conn.execute("CREATE INDEX IF NOT EXISTS charges_job ON charges(job_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS charges_day ON charges(day)")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @staticmethod
    def _periods(ts: float) -> tuple:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m")

    def _spend(self, where: str, arg: str) -> float:
        with self._conn() as conn:
            row = conn.execute(
                f"SELECT COALESCE(SUM(amount), 0) FROM charges WHERE {where}",
                (arg,)).fetchone()
        return float(row[0])

    def job_spend(self, job_id: str) -> float:
        return self._spend("job_id = ?", job_id)

    def day_spend(self, ts: float | None = None) -> float:
        day, _ = self._periods(ts if ts is not None else time.time())
        return self._spend("day = ?", day)

    def month_spend(self, ts: float | None = None) -> float:
        _, month = self._periods(ts if ts is not None else time.time())
        return self._spend("month = ?", month)

    def check(self, job_id: str, estimate: float, caps: BudgetCaps):
        """Hard-stop before dispatch when estimate would cross a cap."""
        if estimate <= 0:
            return  # local / free work is never budget-blocked
        now = time.time()
        checks = []
        if caps.job is not None:
            checks.append(("job", caps.job, self.job_spend(job_id)))
        if caps.day is not None:
            checks.append(("day", caps.day, self.day_spend(now)))
        if caps.month is not None:
            checks.append(("month", caps.month, self.month_spend(now)))
        for scope, cap, spent in checks:
            if spent + estimate > cap:
                raise ProviderError(
                    BUDGET_EXHAUSTED,
                    f"{scope} budget cap {cap} would be exceeded: "
                    f"spent {spent:.6f} + estimate {estimate:.6f}")

    def charge(self, *, job_id: str, request_id: str, provider: str,
               model: str, amount: float):
        if amount <= 0:
            return
        ts = time.time()
        day, month = self._periods(ts)
        with self._conn() as conn:
            # Idempotent per request_id: a provider adapter (S-009) and
            # the executor may both record the same response's cost;
            # the response is charged exactly once either way.
            if conn.execute("SELECT 1 FROM charges WHERE request_id = ?",
                            (request_id,)).fetchone():
                return
            conn.execute(
                "INSERT INTO charges (ts, day, month, job_id, request_id,"
                " provider, model, amount) VALUES (?,?,?,?,?,?,?,?)",
                (ts, day, month, job_id, request_id, provider, model, amount))

    def audit(self, entry: dict):
        record = {"ts": time.time(), **entry}
        with open(self.audit_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")

    def read_audit(self) -> list:
        if not self.audit_path.exists():
            return []
        return [json.loads(line) for line in
                self.audit_path.read_text(encoding="utf-8").splitlines() if line]


# --- bounded async executor (roadmap 4.2/4.5) ----------------------------------
@dataclass
class ExecutorConfig:
    max_in_flight: int = 4
    queue_bound: int = 64
    requests_per_minute: float | None = None
    tokens_per_minute: float | None = None
    burst: float | None = None  # limiter burst; defaults to one second of rate
    timeout_s: float = 120.0
    retry_budget: int = 3  # retries per failover step, after the first attempt
    backoff_base: float = 0.5
    backoff_cap: float = 8.0
    caps: BudgetCaps = field(default_factory=BudgetCaps)


@dataclass(frozen=True)
class ChainStep:
    """One failover step: a provider plus the profile to run on it.

    Chain order *is* the 4.2 decision tree: same-model steps first,
    then approved alternate models, then an optional local fallback
    (a step whose profile ``is_local``).
    """
    provider: str
    profile: ModelProfile


@dataclass(frozen=True)
class EmbedStep:
    provider: str
    identity: EmbeddingIdentity


class BoundedExecutor:
    def __init__(self, providers: dict, *, ledger: BudgetLedger | None = None,
                 config: ExecutorConfig | None = None):
        self.providers = dict(providers)
        self.config = config or ExecutorConfig()
        self.ledger = ledger if ledger is not None else BudgetLedger()
        self._sem = asyncio.Semaphore(self.config.max_in_flight)
        self._admit_lock = asyncio.Lock()
        self._waiting = 0
        self._tasks: dict = {}
        cfg = self.config
        self._rpm = (TokenBucket(cfg.requests_per_minute,
                                 cfg.burst if cfg.burst is not None
                                 else max(1.0, cfg.requests_per_minute / 60.0))
                     if cfg.requests_per_minute else None)
        self._tpm = (TokenBucket(cfg.tokens_per_minute,
                                 cfg.burst if cfg.burst is not None
                                 else max(1.0, cfg.tokens_per_minute / 60.0))
                     if cfg.tokens_per_minute else None)

    # -- admission / cancellation --
    async def _admit(self):
        async with self._admit_lock:
            limit = self.config.max_in_flight + self.config.queue_bound
            if self._waiting >= limit:
                raise ProviderError(QUEUE_FULL,
                                    f"queue bound {self.config.queue_bound} exceeded")
            self._waiting += 1

    async def _release_admission(self):
        async with self._admit_lock:
            self._waiting -= 1

    async def cancel(self, request_id: str) -> bool:
        task = self._tasks.get(request_id)
        provider_hit = False
        for provider in self.providers.values():
            try:
                provider_hit = await provider.cancel(request_id) or provider_hit
            except Exception:
                pass  # provider-side cancel is best-effort; task cancel governs
        if task is not None and not task.done():
            task.cancel()
            return True
        return provider_hit

    def _backoff(self, attempt: int, error: ProviderError) -> float:
        if error.kind == RATE_LIMITED and error.retry_after is not None:
            return error.retry_after + random.uniform(0, 0.05)
        delay = min(self.config.backoff_cap,
                    self.config.backoff_base * (2 ** attempt))
        return delay + random.uniform(0, delay * 0.25)

    def _audit(self, request, *, provider, model, step, attempt, outcome,
               usage: Usage | None = None):
        self.ledger.audit({
            "request_id": request.request_id, "job_id": request.job_id,
            "provider": provider, "model": model, "step": step,
            "attempt": attempt, "outcome": outcome,
            "input_tokens": usage.input_tokens if usage else 0,
            "output_tokens": usage.output_tokens if usage else 0,
            "cost": usage.cost if usage else 0.0,
            "provider_request_id": usage.provider_request_id if usage else None,
        })

    # -- generate --
    async def generate(self, request: GenerateRequest, chain: list) -> GenerateResult:
        if not chain:
            raise ProviderError(UNSUPPORTED_MODEL, "empty failover chain")
        self._tasks[request.request_id] = asyncio.current_task()
        try:
            await self._admit()
            try:
                async with self._sem:
                    return await self._generate_inner(request, chain)
            finally:
                await self._release_admission()
        except asyncio.CancelledError:
            self._audit(request, provider="", model="", step=-1, attempt=0,
                        outcome=CANCELLED)
            raise ProviderError(CANCELLED, "request cancelled",
                                provider="") from None
        finally:
            self._tasks.pop(request.request_id, None)

    async def _generate_inner(self, request: GenerateRequest, chain: list):
        cfg = self.config
        last_error: ProviderError | None = None
        idx = 0
        while idx < len(chain):
            step = chain[idx]
            provider = self.providers[step.provider]
            profile = step.profile
            est_in = provider.estimate_tokens(
                (request.system or "") + request.prompt)
            est_out = request.max_output_tokens
            if self._rpm is not None:
                await self._rpm.acquire(1)
            if self._tpm is not None:
                await self._tpm.acquire(est_in + est_out)
            try:
                est_cost = provider.estimate_cost(profile, est_in, est_out)
                self.ledger.check(request.job_id, est_cost, cfg.caps)
            except ProviderError as exc:
                if exc.kind == BUDGET_EXHAUSTED:
                    self._audit(request, provider=step.provider,
                                model=profile.model_id, step=idx, attempt=0,
                                outcome=BUDGET_EXHAUSTED)
                    # No cloud fallback may bypass a cap; only a later
                    # local (zero-cost) step may still serve (4.2/4.4).
                    nxt = next((j for j in range(idx + 1, len(chain))
                                if chain[j].profile.is_local), None)
                    if nxt is None:
                        raise
                    idx = nxt
                    continue
                raise
            attempt = 0
            while True:
                try:
                    result = await asyncio.wait_for(
                        provider.generate_structured(profile, request),
                        timeout=cfg.timeout_s)
                except asyncio.TimeoutError:
                    result_error = ProviderError(
                        TIMEOUT, f"request exceeded {cfg.timeout_s}s",
                        provider=step.provider)
                except ProviderError as exc:
                    result_error = exc
                else:
                    result.failover_step = idx
                    self.ledger.charge(
                        job_id=request.job_id, request_id=request.request_id,
                        provider=step.provider, model=profile.model_id,
                        amount=result.usage.cost)
                    self._audit(request, provider=step.provider,
                                model=profile.model_id, step=idx,
                                attempt=attempt, outcome="ok", usage=result.usage)
                    return result
                self._audit(request, provider=step.provider,
                            model=profile.model_id, step=idx, attempt=attempt,
                            outcome=result_error.kind)
                last_error = result_error
                if result_error.kind == CANCELLED:
                    raise result_error
                if (result_error.kind in RETRYABLE
                        and attempt < cfg.retry_budget):
                    await asyncio.sleep(self._backoff(attempt, result_error))
                    attempt += 1
                    continue
                break  # auth / schema / other kinds: next failover step
            idx += 1
        assert last_error is not None
        raise last_error

    # -- embed --
    async def embed(self, request: EmbedRequest, chain: list) -> EmbedResult:
        if not chain:
            raise ProviderError(UNSUPPORTED_MODEL, "empty failover chain")
        # 4.4: embedding mismatch is a hard refusal, checked for the
        # whole chain before any provider is touched -- never silently
        # re-embed with a different model/space.
        for step in chain:
            if step.identity.key() != request.identity.key():
                raise ProviderError(
                    EMBEDDING_MISMATCH,
                    f"chain identity {step.identity.key()} != requested "
                    f"identity {request.identity.key()}")
        self._tasks[request.request_id] = asyncio.current_task()
        try:
            await self._admit()
            try:
                async with self._sem:
                    return await self._embed_inner(request, chain)
            finally:
                await self._release_admission()
        except asyncio.CancelledError:
            self._audit(request, provider="", model=request.identity.model,
                        step=-1, attempt=0, outcome=CANCELLED)
            raise ProviderError(CANCELLED, "request cancelled") from None
        finally:
            self._tasks.pop(request.request_id, None)

    async def _embed_inner(self, request: EmbedRequest, chain: list):
        cfg = self.config
        last_error: ProviderError | None = None
        for idx, step in enumerate(chain):
            provider = self.providers[step.provider]
            if self._rpm is not None:
                await self._rpm.acquire(1)
            attempt = 0
            while True:
                try:
                    result = await asyncio.wait_for(
                        provider.embed(step.identity, request),
                        timeout=cfg.timeout_s)
                except asyncio.TimeoutError:
                    result_error = ProviderError(
                        TIMEOUT, f"embed exceeded {cfg.timeout_s}s",
                        provider=step.provider)
                except ProviderError as exc:
                    result_error = exc
                else:
                    for vec in result.vectors:
                        if len(vec) != request.identity.dimension:
                            raise ProviderError(
                                EMBEDDING_MISMATCH,
                                f"vector dimension {len(vec)} != identity "
                                f"dimension {request.identity.dimension}",
                                provider=step.provider)
                    result.failover_step = idx
                    self._audit(request, provider=step.provider,
                                model=step.identity.model, step=idx,
                                attempt=attempt, outcome="ok", usage=result.usage)
                    return result
                self._audit(request, provider=step.provider,
                            model=step.identity.model, step=idx, attempt=attempt,
                            outcome=result_error.kind)
                last_error = result_error
                if result_error.kind == CANCELLED:
                    raise result_error
                if (result_error.kind in RETRYABLE
                        and attempt < cfg.retry_budget):
                    await asyncio.sleep(self._backoff(attempt, result_error))
                    attempt += 1
                    continue
                break
        assert last_error is not None
        raise last_error
