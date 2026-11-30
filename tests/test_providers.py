"""Tests for the S-008 provider interface + bounded executor
(scripts/providers.py). Roadmap section 19 S-008 verification:
"Rate/cap/failover tests".

The FakeProvider below is a unit-test double implementing the
ModelProvider interface so limiter / budget / failover logic can be
proven deterministically; the slice's real-backend proof is the
separate live Ollama test at the bottom, which runs the executor
end-to-end against the house's real local Ollama and SKIPS cleanly
when Ollama is unreachable.
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "providers", REPO / "scripts" / "providers.py")
pv = importlib.util.module_from_spec(SPEC)
sys.modules["providers"] = pv
SPEC.loader.exec_module(pv)

SCHEMA = {"type": "object",
          "properties": {"answer": {"type": "string"}},
          "required": ["answer"]}


def prof(provider, model="m1", **kw):
    kw.setdefault("formats", frozenset({"text", "json_schema"}))
    return pv.ModelProfile(model_id=model, provider=provider, **kw)


class FakeProvider:
    """In-process test double for the ModelProvider interface."""
    def __init__(self, name, *, script=None, delay=0.0, fixed_cost=None,
                 embed_dim=4):
        self.name = name
        self.script = list(script or [])
        self.delay = delay
        self.fixed_cost = fixed_cost
        self.embed_dim = embed_dim
        self.calls = 0
        self.embed_calls = 0
        self.current = 0
        self.max_concurrent = 0
        self._usage = {}

    async def list_models(self):
        return ["m1"]

    def capabilities(self, profile):
        return {"provider": self.name, "model": profile.model_id}

    def estimate_tokens(self, text):
        return pv.estimate_tokens_text(text)

    def estimate_cost(self, profile, input_tokens, output_tokens):
        if self.fixed_cost is not None:
            return self.fixed_cost
        return pv.profile_cost(profile, input_tokens, output_tokens)

    async def health(self):
        return {"ok": True, "provider": self.name}

    async def cancel(self, request_id):
        return True

    def usage(self, request_id):
        return self._usage.get(request_id)

    async def generate_structured(self, profile, request):
        self.calls += 1
        self.current += 1
        self.max_concurrent = max(self.max_concurrent, self.current)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            outcome = self.script.pop(0) if self.script else "ok"
            if isinstance(outcome, pv.ProviderError):
                raise outcome
            raw = (outcome if isinstance(outcome, str) and outcome != "ok"
                   else '{"answer": "ok"}')
            data = (pv.parse_structured(raw, request.schema, provider=self.name)
                    if request.schema is not None else raw)
            cost = (self.fixed_cost if self.fixed_cost is not None
                    else pv.profile_cost(profile, 100, 100))
            usage = pv.Usage(input_tokens=100, output_tokens=100, cost=cost,
                             provider_request_id=f"{self.name}-{self.calls}")
            self._usage[request.request_id] = usage
            return pv.GenerateResult(request_id=request.request_id, data=data,
                                     raw_text=raw, usage=usage,
                                     provider=self.name, model=profile.model_id)
        finally:
            self.current -= 1

    async def embed(self, identity, request):
        self.embed_calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        vectors = [[0.1] * self.embed_dim for _ in request.texts]
        usage = pv.Usage(input_tokens=10, provider_request_id=f"{self.name}-e")
        return pv.EmbedResult(request_id=request.request_id, vectors=vectors,
                              usage=usage, provider=self.name, identity=identity)


def make_exec(tmp_path, providers, **cfgkw):
    ledger = pv.BudgetLedger(tmp_path / "state")
    return pv.BoundedExecutor(providers, ledger=ledger,
                              config=pv.ExecutorConfig(**cfgkw)), ledger


def gen_req(**kw):
    kw.setdefault("prompt", "give me an answer")
    kw.setdefault("schema", SCHEMA)
    kw.setdefault("job_id", "job1")
    return pv.GenerateRequest(**kw)


# --- schema validation ---------------------------------------------------------
def test_schema_validator_subset():
    assert pv.validate_schema({"answer": "x"}, SCHEMA) == []
    assert pv.validate_schema({"answer": 5}, SCHEMA) != []
    assert pv.validate_schema({}, SCHEMA) != []
    assert pv.validate_schema([1, 2], {"type": "array",
                                       "items": {"type": "integer"}}) == []
    assert pv.validate_schema([1, "a"], {"type": "array",
                                         "items": {"type": "integer"}}) != []
    assert pv.validate_schema("b", {"type": "string", "enum": ["a", "b"]}) == []
    assert pv.validate_schema(True, {"type": "number"}) != []  # bool is not a number


def test_parse_structured_never_returns_invalid():
    assert pv.parse_structured('{"answer": "x"}', SCHEMA) == {"answer": "x"}
    with pytest.raises(pv.ProviderError) as ei:
        pv.parse_structured("this is not json", SCHEMA)
    assert ei.value.kind == pv.SCHEMA_FAILURE
    with pytest.raises(pv.ProviderError) as ei:
        pv.parse_structured('{"wrong": true}', SCHEMA)
    assert ei.value.kind == pv.SCHEMA_FAILURE


def test_executor_schema_failure_not_returned(tmp_path):
    fake = FakeProvider("bad", script=['{"wrong": true}'])
    ex, _ = make_exec(tmp_path, {"bad": fake}, retry_budget=2)
    with pytest.raises(pv.ProviderError) as ei:
        asyncio.run(ex.generate(gen_req(), [pv.ChainStep("bad", prof("bad"))]))
    assert ei.value.kind == pv.SCHEMA_FAILURE
    assert fake.calls == 1  # schema failure is not blindly retried


# --- concurrency cap + queue bound ----------------------------------------------
def test_concurrency_cap_never_exceeded(tmp_path):
    fake = FakeProvider("f", delay=0.05)
    ex, _ = make_exec(tmp_path, {"f": fake}, max_in_flight=3)
    chain = [pv.ChainStep("f", prof("f"))]

    async def run():
        return await asyncio.gather(*[ex.generate(gen_req(), chain)
                                      for _ in range(12)])
    results = asyncio.run(run())
    assert len(results) == 12
    assert fake.max_concurrent <= 3
    assert fake.max_concurrent == 3  # the cap is actually used, not serialized


def test_queue_bound_refuses_overflow(tmp_path):
    fake = FakeProvider("f", delay=0.3)
    ex, _ = make_exec(tmp_path, {"f": fake}, max_in_flight=1, queue_bound=1)
    chain = [pv.ChainStep("f", prof("f"))]

    async def run():
        t1 = asyncio.create_task(ex.generate(gen_req(), chain))
        t2 = asyncio.create_task(ex.generate(gen_req(), chain))
        await asyncio.sleep(0.05)  # both admitted (1 running + 1 queued)
        with pytest.raises(pv.ProviderError) as ei:
            await ex.generate(gen_req(), chain)
        assert ei.value.kind == pv.QUEUE_FULL
        return await asyncio.gather(t1, t2)
    assert len(asyncio.run(run())) == 2


# --- rate limiting ----------------------------------------------------------------
def test_rate_limit_rpm_throttles(tmp_path):
    fake = FakeProvider("f")
    ex, _ = make_exec(tmp_path, {"f": fake},
                      requests_per_minute=600, burst=1)  # 10/s, no burst stock
    chain = [pv.ChainStep("f", prof("f"))]

    async def run():
        started = time.monotonic()
        for _ in range(4):
            await ex.generate(gen_req(), chain)
        return time.monotonic() - started
    elapsed = asyncio.run(run())
    assert fake.calls == 4
    assert elapsed >= 0.25  # 3 waits of ~0.1s each; bound never exceeded


def test_token_bucket_tpm_math():
    async def run():
        bucket = pv.TokenBucket(rate_per_minute=6000, burst=50)  # 100 tok/s
        await bucket.acquire(50)  # drains the burst stock
        started = time.monotonic()
        await bucket.acquire(50)
        return time.monotonic() - started
    assert asyncio.run(run()) >= 0.4


# --- budget caps -------------------------------------------------------------------
def test_budget_cap_hard_stop(tmp_path):
    fake = FakeProvider("cloud", fixed_cost=0.2)
    ex, ledger = make_exec(tmp_path, {"cloud": fake},
                           caps=pv.BudgetCaps(job=0.3))
    chain = [pv.ChainStep("cloud", prof("cloud"))]
    asyncio.run(ex.generate(gen_req(), chain))
    assert ledger.job_spend("job1") == pytest.approx(0.2)
    with pytest.raises(pv.ProviderError) as ei:
        asyncio.run(ex.generate(gen_req(), chain))
    assert ei.value.kind == pv.BUDGET_EXHAUSTED
    assert fake.calls == 1  # second request never dispatched
    assert ledger.job_spend("job1") <= 0.3  # recorded spend never exceeds cap


def test_budget_cap_not_bypassed_by_cloud_fallback_but_local_may_serve(tmp_path):
    cloud_a = FakeProvider("ca", fixed_cost=0.5)
    cloud_b = FakeProvider("cb", fixed_cost=0.5)
    local = FakeProvider("loc", fixed_cost=0.0)
    ex, _ = make_exec(tmp_path, {"ca": cloud_a, "cb": cloud_b, "loc": local},
                      caps=pv.BudgetCaps(job=0.1))
    chain = [pv.ChainStep("ca", prof("ca")),
             pv.ChainStep("cb", prof("cb")),
             pv.ChainStep("loc", prof("loc", is_local=True, local_only=True))]
    result = asyncio.run(ex.generate(gen_req(), chain))
    assert result.provider == "loc"
    assert result.failover_step == 2
    assert cloud_a.calls == 0 and cloud_b.calls == 0  # cap stopped all cloud

    ex2, _ = make_exec(tmp_path / "x", {"ca": cloud_a, "cb": cloud_b},
                       caps=pv.BudgetCaps(job=0.1))
    with pytest.raises(pv.ProviderError) as ei:
        asyncio.run(ex2.generate(gen_req(), chain[:2]))
    assert ei.value.kind == pv.BUDGET_EXHAUSTED


# --- failover decision tree -----------------------------------------------------------
def test_failover_5xx_to_alternate_provider(tmp_path):
    primary = FakeProvider("p", script=[pv.ProviderError(pv.SERVER_ERROR, "boom")] * 10)
    alt = FakeProvider("a")
    ex, ledger = make_exec(tmp_path, {"p": primary, "a": alt}, retry_budget=1,
                           backoff_base=0.01)
    chain = [pv.ChainStep("p", prof("p")), pv.ChainStep("a", prof("a"))]
    result = asyncio.run(ex.generate(gen_req(), chain))
    assert result.provider == "a"
    assert result.failover_step == 1
    assert primary.calls == 2  # first attempt + retry budget of 1
    outcomes = [(e["step"], e["outcome"]) for e in ledger.read_audit()]
    assert (0, pv.SERVER_ERROR) in outcomes and (1, "ok") in outcomes


def test_auth_error_never_retried(tmp_path):
    primary = FakeProvider("p", script=[pv.ProviderError(pv.AUTH, "bad key")] * 10)
    alt = FakeProvider("a")
    ex, _ = make_exec(tmp_path, {"p": primary, "a": alt}, retry_budget=3,
                      backoff_base=0.01)
    chain = [pv.ChainStep("p", prof("p")), pv.ChainStep("a", prof("a"))]
    result = asyncio.run(ex.generate(gen_req(), chain))
    assert result.provider == "a"
    assert primary.calls == 1  # no retry with the same bad credentials


def test_local_fallback_after_cloud_chain_exhausted(tmp_path):
    cloud = FakeProvider("c", script=[pv.ProviderError(pv.SERVER_ERROR, "down")] * 10)
    local = FakeProvider("loc")
    ex, _ = make_exec(tmp_path, {"c": cloud, "loc": local}, retry_budget=0)
    chain = [pv.ChainStep("c", prof("c")),
             pv.ChainStep("loc", prof("loc", is_local=True, local_only=True))]
    result = asyncio.run(ex.generate(gen_req(), chain))
    assert result.provider == "loc" and result.failover_step == 1


# --- retry policy ----------------------------------------------------------------------
def test_retry_after_respected_on_429(tmp_path):
    fake = FakeProvider("f", script=[
        pv.ProviderError(pv.RATE_LIMITED, "slow down", retry_after=0.2), "ok"])
    ex, _ = make_exec(tmp_path, {"f": fake}, retry_budget=2, backoff_base=0.01)

    async def run():
        started = time.monotonic()
        result = await ex.generate(gen_req(), [pv.ChainStep("f", prof("f"))])
        return result, time.monotonic() - started
    result, elapsed = asyncio.run(run())
    assert result.data == {"answer": "ok"}
    assert fake.calls == 2
    assert elapsed >= 0.18


def test_transient_transport_retried_then_succeeds(tmp_path):
    fake = FakeProvider("f", script=[
        pv.ProviderError(pv.TRANSPORT, "socket reset"), "ok"])
    ex, _ = make_exec(tmp_path, {"f": fake}, retry_budget=2, backoff_base=0.01)
    result = asyncio.run(ex.generate(gen_req(), [pv.ChainStep("f", prof("f"))]))
    assert result.data == {"answer": "ok"} and fake.calls == 2


def test_per_request_timeout_normalized(tmp_path):
    fake = FakeProvider("f", delay=0.5)
    ex, _ = make_exec(tmp_path, {"f": fake}, timeout_s=0.1, retry_budget=0)
    with pytest.raises(pv.ProviderError) as ei:
        asyncio.run(ex.generate(gen_req(), [pv.ChainStep("f", prof("f"))]))
    assert ei.value.kind == pv.TIMEOUT


# --- cancellation ------------------------------------------------------------------------
def test_cancel_surfaces_cancelled_and_releases_slot(tmp_path):
    fake = FakeProvider("f", delay=30.0)
    ex, _ = make_exec(tmp_path, {"f": fake}, max_in_flight=1, timeout_s=60)
    chain = [pv.ChainStep("f", prof("f"))]
    req = gen_req()

    async def run():
        task = asyncio.create_task(ex.generate(req, chain))
        await asyncio.sleep(0.1)
        assert await ex.cancel(req.request_id) is True
        with pytest.raises(pv.ProviderError) as ei:
            await task
        assert ei.value.kind == pv.CANCELLED
        fake.delay = 0.0  # slot must be free again for the next request
        return await ex.generate(gen_req(), chain)
    assert asyncio.run(run()).data == {"answer": "ok"}


# --- embeddings ----------------------------------------------------------------------------
IDENT_A = pv.EmbeddingIdentity(model="emb-a", dimension=4, vector_space_id="a:v1:4")
IDENT_B = pv.EmbeddingIdentity(model="emb-b", dimension=4, vector_space_id="b:v1:4")


def test_embedding_identity_mismatch_hard_refusal(tmp_path):
    fake = FakeProvider("f", embed_dim=4)
    ex, _ = make_exec(tmp_path, {"f": fake})
    req = pv.EmbedRequest(texts=["x"], identity=IDENT_A, job_id="job1")
    # Same dimension, different model/space: still a hard refusal (4.1/4.4).
    with pytest.raises(pv.ProviderError) as ei:
        asyncio.run(ex.embed(req, [pv.EmbedStep("f", IDENT_B)]))
    assert ei.value.kind == pv.EMBEDDING_MISMATCH
    assert fake.embed_calls == 0  # provider never touched


def test_embedding_dimension_mismatch_refused(tmp_path):
    fake = FakeProvider("f", embed_dim=5)  # returns wrong-dimension vectors
    ex, _ = make_exec(tmp_path, {"f": fake})
    req = pv.EmbedRequest(texts=["x"], identity=IDENT_A, job_id="job1")
    with pytest.raises(pv.ProviderError) as ei:
        asyncio.run(ex.embed(req, [pv.EmbedStep("f", IDENT_A)]))
    assert ei.value.kind == pv.EMBEDDING_MISMATCH


def test_embedding_success(tmp_path):
    fake = FakeProvider("f", embed_dim=4)
    ex, _ = make_exec(tmp_path, {"f": fake})
    req = pv.EmbedRequest(texts=["x", "y"], identity=IDENT_A, job_id="job1")
    result = asyncio.run(ex.embed(req, [pv.EmbedStep("f", IDENT_A)]))
    assert len(result.vectors) == 2 and len(result.vectors[0]) == 4
    assert result.identity == IDENT_A


# --- audit hygiene ----------------------------------------------------------------------------
def test_audit_log_records_attempts_without_content(tmp_path):
    fake = FakeProvider("f")
    ex, ledger = make_exec(tmp_path, {"f": fake})
    secret_prompt = "TOPSECRET prompt body"
    asyncio.run(ex.generate(gen_req(prompt=secret_prompt),
                            [pv.ChainStep("f", prof("f"))]))
    raw = ledger.audit_path.read_text(encoding="utf-8")
    assert "TOPSECRET" not in raw
    entries = ledger.read_audit()
    assert entries and entries[-1]["outcome"] == "ok"
    assert entries[-1]["input_tokens"] == 100


# --- REAL BACKEND PROOF: live local Ollama -------------------------------------------------------
def _dotenv_value(key):
    env_file = REPO / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return os.environ.get(key)


def test_live_ollama_end_to_end(tmp_path):
    """Executor -> OllamaProvider -> the house's real Ollama server.

    URL/models resolve exactly as production does (repo .env first,
    then environment). Skips cleanly when Ollama is unreachable.
    """
    url = _dotenv_value("VIEWER_OLLAMA_URL") or "http://localhost:11434"
    chat_model = _dotenv_value("VIEWER_CHAT_MODEL") or "llama3.2:3b"
    embed_model = _dotenv_value("VIEWER_EMBED_MODEL") or "nomic-embed-text"

    async def run():
        provider = pv.OllamaProvider(base_url=url, chat_model=chat_model,
                                     embed_model=embed_model, timeout=30.0)
        health = await provider.health()
        if not health.get("ok"):
            pytest.skip(f"Ollama unreachable at {url}: {health}")
        models = await provider.list_models()
        assert chat_model in models, f"{chat_model} not in {models}"
        executor = pv.BoundedExecutor(
            {"ollama": provider}, ledger=pv.BudgetLedger(tmp_path / "state"),
            config=pv.ExecutorConfig(timeout_s=300.0, retry_budget=1,
                                      backoff_base=0.1))
        result = await executor.generate(
            pv.GenerateRequest(
                prompt="What colour is the sky on a clear day? Reply with a "
                       "JSON object whose 'answer' field is that one word.",
                schema=SCHEMA, max_output_tokens=64, job_id="live-proof"),
            [pv.ChainStep("ollama", provider.chat_profile())])
        assert pv.validate_schema(result.data, SCHEMA) == []
        identity = provider.embedding_identity()
        eres = await executor.embed(
            pv.EmbedRequest(texts=["hello world"], identity=identity,
                            job_id="live-proof"),
            [pv.EmbedStep("ollama", identity)])
        assert len(eres.vectors) == 1
        assert len(eres.vectors[0]) == identity.dimension
        print(f"LIVE PROOF models={models} structured={result.data} "
              f"usage_in={result.usage.input_tokens} "
              f"usage_out={result.usage.output_tokens} "
              f"embed_dim={len(eres.vectors[0])} "
              f"resource_s={result.usage.resource_seconds:.2f}")
    asyncio.run(run())
