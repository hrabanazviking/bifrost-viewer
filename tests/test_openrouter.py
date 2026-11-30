"""Tests for the S-009 OpenRouter sample-mode adapter
(scripts/openrouter.py). Roadmap section 19 S-009 verification:
"Budget and data-sharing consent gates".

COST RAIL: no real OpenRouter request is ever made. The adapter's
real HTTP code is exercised end-to-end through httpx.MockTransport
with realistic OpenRouter payloads; the API key is an obvious canary
that the suite proves never leaks into any file or error.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

REPO = Path(__file__).resolve().parent.parent

SPEC = importlib.util.spec_from_file_location(
    "providers", REPO / "scripts" / "providers.py")
pv = importlib.util.module_from_spec(SPEC)
sys.modules["providers"] = pv
SPEC.loader.exec_module(pv)

SPEC2 = importlib.util.spec_from_file_location(
    "openrouter", REPO / "scripts" / "openrouter.py")
orp = importlib.util.module_from_spec(SPEC2)
sys.modules["openrouter"] = orp
SPEC2.loader.exec_module(orp)

MODEL = "test/model-1"
CANARY = "CANARY-OPENROUTER-KEY-7f3d9a-DO-NOT-LEAK"
SCHEMA = {"type": "object",
          "properties": {"answer": {"type": "string"}},
          "required": ["answer"]}

MODELS_PAYLOAD = {"data": [
    {"id": MODEL, "name": "Test Model",
     "pricing": {"prompt": "0.000003", "completion": "0.000015"}},
    {"id": "test/other",
     "pricing": {"prompt": "0.000001", "completion": "0.000002"}},
]}


def chat_body(content=None, cost=0.0015):
    if content is None:
        content = json.dumps({"answer": "sky"})
    return {"id": "gen-123",
            "choices": [{"message": {"role": "assistant",
                                      "content": content}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                      "total_tokens": 150, "cost": cost}}


class FakeOpenRouter:
    """MockTransport handler speaking the OpenRouter API shape."""
    def __init__(self, *, chat_status=200, body=None, chat_headers=None):
        self.chat_status = chat_status
        self.body = body if body is not None else chat_body()
        self.chat_headers = chat_headers or {}
        self.calls = []         # (method, path) for every request
        self.chat_payloads = []  # decoded JSON bodies of chat POSTs

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if path.endswith("/models"):
            return httpx.Response(200, json=MODELS_PAYLOAD)
        if path.endswith("/chat/completions"):
            self.chat_payloads.append(json.loads(request.content))
            if self.chat_status != 200:
                return httpx.Response(
                    self.chat_status,
                    json={"error": {"message": "upstream boom"}},
                    headers=self.chat_headers)
            return httpx.Response(200, json=self.body)
        return httpx.Response(404, json={})

    @property
    def chat_calls(self) -> int:
        return sum(1 for _, p in self.calls if p.endswith("/chat/completions"))


def make_provider(tmp_path, fake, **kw):
    state = tmp_path / "state"
    ledger = pv.BudgetLedger(state)
    provider = orp.OpenRouterProvider(
        api_key=CANARY, transport=httpx.MockTransport(fake.handler),
        state_dir=state, ledger=ledger, **kw)
    return provider, ledger, state


def manifest(n=2):
    return orp.build_manifest(
        [(f"doc-{i}", [f"excerpt text number {i} with some words"])
         for i in range(n)])


def optin_and_consent(state, man, **optin_kw):
    orp.create_optin_record(state, consented_by="owner",
                            allowed_models=[MODEL], **optin_kw)
    orp.create_consent_record(state, man, approved_by="owner")


def gen_req(**kw):
    kw.setdefault("prompt", "What colour is the sky?")
    kw.setdefault("schema", SCHEMA)
    kw.setdefault("job_id", "job1")
    return pv.GenerateRequest(**kw)


def run(coro):
    return asyncio.run(coro)


def begin(provider, man, **kw):
    return run(provider.begin_sample_run(man, model_id=MODEL, **kw))


# --- gate 1: strict no-cloud default ------------------------------------------
def test_no_optin_refused_before_any_http(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    profile = provider.chat_profile(MODEL)
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.generate_structured(profile, gen_req()))
    assert ei.value.kind == pv.CLOUD_NOT_OPTED_IN
    with pytest.raises(pv.ProviderError) as ei:
        begin(provider, manifest())
    assert ei.value.kind == pv.CLOUD_NOT_OPTED_IN
    assert fake.calls == []  # zero HTTP attempted
    # ...and the refusal never created an opt-in record implicitly.
    assert not (state / orp.OPTIN_FILENAME).exists()


def test_disabled_optin_refused(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    path = orp.create_optin_record(state, consented_by="owner",
                                   allowed_models=[MODEL])
    raw = json.loads(path.read_text())
    raw["enabled"] = False
    path.write_text(json.dumps(raw))
    with pytest.raises(pv.ProviderError) as ei:
        begin(provider, manifest())
    assert ei.value.kind == pv.CLOUD_NOT_OPTED_IN
    assert fake.calls == []


# --- gate 3: data-sharing consent ----------------------------------------------
def test_optin_without_consent_refused_pre_http(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    orp.create_optin_record(state, consented_by="owner",
                            allowed_models=[MODEL])
    with pytest.raises(pv.ProviderError) as ei:
        begin(provider, manifest())
    assert ei.value.kind == pv.CONSENT_REQUIRED
    assert fake.calls == []
    # Direct dispatch with opt-in but no active run is refused too.
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.generate_structured(provider.chat_profile(MODEL),
                                         gen_req()))
    assert ei.value.kind == pv.CONSENT_REQUIRED
    assert fake.calls == []


def test_consent_for_manifest_a_does_not_authorize_manifest_b(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    man_a, man_b = manifest(2), manifest(3)
    assert man_a.manifest_hash() != man_b.manifest_hash()
    optin_and_consent(state, man_a)
    with pytest.raises(pv.ProviderError) as ei:
        begin(provider, man_b)
    assert ei.value.kind == pv.CONSENT_MISMATCH
    assert fake.calls == []


def test_manifest_public_view_has_hashes_not_text(tmp_path):
    man = manifest(1)
    out = man.write_public_manifest(tmp_path / "manifest.json")
    text = out.read_text()
    assert "excerpt text number" not in text  # no excerpt text on disk
    entry = man.public_entries()[0]["excerpts"][0]
    assert entry["chars"] > 0 and len(entry["sha256"]) == 64
    assert json.loads(text)["manifest_hash"] == man.manifest_hash()


# --- gate 2: sample caps --------------------------------------------------------
def test_sample_cap_documents_hard_and_configured(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    big = orp.build_manifest([(f"d{i}", ["x"]) for i in range(101)])
    optin_and_consent(state, big)
    with pytest.raises(pv.ProviderError) as ei:
        begin(provider, big)
    assert ei.value.kind == pv.SAMPLE_LIMIT  # doc #101 refused
    assert fake.chat_calls == 0
    # A tighter configured cap binds below the hard ceiling too.
    man3 = manifest(3)
    orp.create_optin_record(state, consented_by="owner",
                            allowed_models=[MODEL], max_documents=2)
    orp.create_consent_record(state, man3, approved_by="owner")
    with pytest.raises(pv.ProviderError) as ei:
        begin(provider, man3)
    assert ei.value.kind == pv.SAMPLE_LIMIT
    assert fake.chat_calls == 0


def test_sample_cap_requests_per_run(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    man = manifest(1)
    optin_and_consent(state, man, max_requests=1)
    run_handle = begin(provider, man)
    profile = provider.chat_profile(MODEL, run_handle.quote)
    result = run(provider.generate_structured(profile, gen_req()))
    assert result.data == {"answer": "sky"}
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.generate_structured(profile, gen_req()))
    assert ei.value.kind == pv.SAMPLE_LIMIT
    assert fake.chat_calls == 1  # second request never dispatched


def test_excerpt_shape_caps(tmp_path):
    with pytest.raises(pv.ProviderError) as ei:
        orp.build_manifest([("d", ["x"] * 7)])
    assert ei.value.kind == pv.SAMPLE_LIMIT
    with pytest.raises(pv.ProviderError) as ei:
        orp.build_manifest([("d", ["x" * 1801])])
    assert ei.value.kind == pv.SAMPLE_LIMIT


# --- gate 4: budget --------------------------------------------------------------
def test_forecast_over_run_cap_refused_before_dispatch(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    man = manifest(2)
    optin_and_consent(state, man, max_spend_per_run=0.000001)
    with pytest.raises(pv.ProviderError) as ei:
        begin(provider, man)
    assert ei.value.kind == pv.BUDGET_EXHAUSTED
    assert fake.chat_calls == 0


def test_dispatch_projection_over_run_cap_refused(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    man = manifest(1)
    optin_and_consent(state, man, max_spend_per_run=0.01)
    run_handle = begin(provider, man)  # forecast at 512 out-tokens passes
    profile = provider.chat_profile(MODEL, run_handle.quote)
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.generate_structured(
            profile, gen_req(max_output_tokens=2000)))
    assert ei.value.kind == pv.BUDGET_EXHAUSTED
    assert fake.chat_calls == 0


def test_ledger_ceilings_enforced_across_runs(tmp_path):
    fake = FakeOpenRouter()
    provider, ledger, state = make_provider(tmp_path, fake)
    man = manifest(1)
    # Small output cap keeps each request's *projection* (~0.0003)
    # under the day ceiling; the first run's *actual* charge (0.0015)
    # then leaves no room for a second run's projection.
    optin_and_consent(state, man,
                      caps=pv.BudgetCaps(day=0.0016))
    run1 = begin(provider, man)
    profile = provider.chat_profile(MODEL, run1.quote)
    run(provider.generate_structured(profile,
                                     gen_req(max_output_tokens=10)))
    assert ledger.day_spend() == pytest.approx(0.0015)
    provider.end_sample_run()
    run2 = begin(provider, man)  # same consent still valid
    profile2 = provider.chat_profile(MODEL, run2.quote)
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.generate_structured(profile2,
                                         gen_req(max_output_tokens=10)))
    assert ei.value.kind == pv.BUDGET_EXHAUSTED
    assert fake.chat_calls == 1  # nothing more was dispatched


# --- happy path + accounting ------------------------------------------------------
def test_happy_path_records_actual_cost_against_stamped_quote(tmp_path):
    fake = FakeOpenRouter()
    provider, ledger, state = make_provider(tmp_path, fake)
    man = manifest(2)
    optin_and_consent(state, man)
    run_handle = begin(provider, man)
    profile = provider.chat_profile(MODEL, run_handle.quote)
    req = gen_req()
    result = run(provider.generate_structured(profile, req))
    assert result.data == {"answer": "sky"}  # schema-validated output
    assert result.provider == "openrouter" and result.model == MODEL
    assert result.usage.input_tokens == 100
    assert result.usage.output_tokens == 50
    # Response-reported cost (0.0015) wins over the quote's projection
    # for the same tokens (0.00105): actuals are what get recorded.
    assert run_handle.quote.cost(100, 50) == pytest.approx(0.00105)
    assert result.usage.cost == pytest.approx(0.0015)
    assert ledger.job_spend("job1") == pytest.approx(0.0015)
    assert provider.usage(req.request_id).cost == pytest.approx(0.0015)
    audit = ledger.read_audit()
    dispatch = [a for a in audit if a.get("event") == "openrouter_dispatch"]
    assert len(dispatch) == 1
    entry = dispatch[0]
    assert entry["cost"] == pytest.approx(0.0015)
    assert entry["price_version"] == run_handle.quote.price_version
    assert entry["manifest_hash"] == man.manifest_hash()
    assert entry["input_tokens"] == 100 and entry["output_tokens"] == 50
    # The request carried structured-output + usage accounting asks.
    sent = fake.chat_payloads[0]
    assert sent["response_format"]["type"] == "json_schema"
    assert sent["usage"] == {"include": True}
    assert "provider" not in sent  # no ZDR requirement on this profile


def test_quote_is_fetched_and_stamped_not_hardcoded(tmp_path):
    fake = FakeOpenRouter()
    provider, _, _ = make_provider(tmp_path, fake)
    quote = run(provider.fetch_quote(MODEL))
    assert quote.prompt_per_token == pytest.approx(0.000003)
    assert quote.completion_per_token == pytest.approx(0.000015)
    assert quote.price_version.startswith("openrouter-models:")
    assert quote.fetched_at > 0
    assert run(provider.list_models()) == [MODEL, "test/other"]
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.fetch_quote("test/missing"))
    assert ei.value.kind == pv.UNSUPPORTED_MODEL


# --- gate 5: privacy routing -------------------------------------------------------
def test_zdr_profile_sends_data_collection_deny(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    man = manifest(1)
    optin_and_consent(state, man)
    run_handle = begin(provider, man)
    profile = provider.chat_profile(MODEL, run_handle.quote)
    zdr_profile = pv.ModelProfile(
        model_id=MODEL, provider="openrouter", requires_zdr=True,
        formats=profile.formats, price_in_per_1k=profile.price_in_per_1k,
        price_out_per_1k=profile.price_out_per_1k)
    result = run(provider.generate_structured(zdr_profile, gen_req()))
    assert result.data == {"answer": "sky"}
    assert fake.chat_payloads[0]["provider"] == {"data_collection": "deny"}


def test_zdr_incapable_profile_refused(tmp_path):
    fake = FakeOpenRouter()
    provider, _, state = make_provider(tmp_path, fake)
    man = manifest(1)
    optin_and_consent(state, man)
    begin(provider, man)
    incapable = pv.ModelProfile(
        model_id=MODEL, provider="openrouter", requires_zdr=True,
        formats=frozenset({"text", "json_schema"}))  # no 'zdr' declared
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.generate_structured(incapable, gen_req()))
    assert ei.value.kind == pv.PRIVACY_UNAVAILABLE
    assert fake.chat_calls == 0


# --- error mapping + validation -----------------------------------------------------
@pytest.mark.parametrize("status,kind", [
    (429, pv.RATE_LIMITED), (401, pv.AUTH), (403, pv.AUTH),
    (402, pv.INSUFFICIENT_BALANCE), (500, pv.SERVER_ERROR),
    (503, pv.SERVER_ERROR),
])
def test_http_status_maps_to_normalized_kind(tmp_path, status, kind):
    headers = {"Retry-After": "2"} if status == 429 else {}
    fake = FakeOpenRouter(chat_status=status, chat_headers=headers)
    provider, _, state = make_provider(tmp_path, fake)
    man = manifest(1)
    optin_and_consent(state, man)
    run_handle = begin(provider, man)
    profile = provider.chat_profile(MODEL, run_handle.quote)
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.generate_structured(profile, gen_req()))
    assert ei.value.kind == kind
    assert ei.value.status == status
    if status == 429:
        assert ei.value.retry_after == 2.0
    assert CANARY not in str(ei.value)


def test_unvalidated_structured_output_never_returned(tmp_path):
    for bad in ('{"wrong": 1}', 'this is not json'):
        fake = FakeOpenRouter(body=chat_body(content=bad))
        provider, ledger, state = make_provider(tmp_path, fake)
        man = manifest(1)
        optin_and_consent(state, man)
        run_handle = begin(provider, man)
        profile = provider.chat_profile(MODEL, run_handle.quote)
        with pytest.raises(pv.ProviderError) as ei:
            run(provider.generate_structured(profile, gen_req()))
        assert ei.value.kind == pv.SCHEMA_FAILURE
        assert ledger.job_spend("job1") == 0.0  # nothing charged


def test_embed_refused_chat_only(tmp_path):
    fake = FakeOpenRouter()
    provider, _, _ = make_provider(tmp_path, fake)
    identity = pv.EmbeddingIdentity(model="nomic-embed-text", dimension=768,
                                    vector_space_id="nomic-embed-text:v1:768")
    with pytest.raises(pv.ProviderError) as ei:
        run(provider.embed(identity, pv.EmbedRequest(texts=["x"],
                                                     identity=identity)))
    assert ei.value.kind == pv.UNSUPPORTED_FORMAT
    assert fake.calls == []


# --- executor integration -------------------------------------------------------------
def test_executor_chain_passes_same_gates_and_charges_once(tmp_path):
    fake = FakeOpenRouter()
    provider, ledger, state = make_provider(tmp_path, fake)
    man = manifest(1)
    optin_and_consent(state, man)
    run_handle = begin(provider, man)
    profile = provider.chat_profile(MODEL, run_handle.quote)
    executor = pv.BoundedExecutor({"openrouter": provider}, ledger=ledger)
    result = run(executor.generate(gen_req(), [pv.ChainStep("openrouter",
                                                            profile)]))
    assert result.data == {"answer": "sky"}
    # Provider + executor both record the response; the ledger charges
    # the request_id exactly once.
    assert ledger.job_spend("job1") == pytest.approx(0.0015)


def test_executor_chain_without_optin_dispatches_nothing(tmp_path):
    fake = FakeOpenRouter()
    provider, ledger, _ = make_provider(tmp_path, fake)
    executor = pv.BoundedExecutor({"openrouter": provider}, ledger=ledger)
    profile = provider.chat_profile(MODEL)
    with pytest.raises(pv.ProviderError) as ei:
        run(executor.generate(gen_req(), [pv.ChainStep("openrouter",
                                                       profile)]))
    assert ei.value.kind == pv.CLOUD_NOT_OPTED_IN
    assert fake.calls == []


def test_executor_does_not_retry_auth(tmp_path):
    fake = FakeOpenRouter(chat_status=401)
    provider, ledger, state = make_provider(tmp_path, fake)
    man = manifest(1)
    optin_and_consent(state, man)
    run_handle = begin(provider, man)
    profile = provider.chat_profile(MODEL, run_handle.quote)
    executor = pv.BoundedExecutor(
        {"openrouter": provider}, ledger=ledger,
        config=pv.ExecutorConfig(retry_budget=3, backoff_base=0.01))
    with pytest.raises(pv.ProviderError) as ei:
        run(executor.generate(gen_req(), [pv.ChainStep("openrouter",
                                                       profile)]))
    assert ei.value.kind == pv.AUTH
    assert fake.chat_calls == 1  # 401 is never retried (4.2)


# --- canary: the key leaks nowhere ------------------------------------------------------
def test_canary_key_appears_nowhere_on_disk_or_in_errors(tmp_path):
    fake = FakeOpenRouter()
    provider, ledger, state = make_provider(tmp_path, fake)
    man = manifest(2)
    optin_and_consent(state, man)
    run_handle = begin(provider, man)
    profile = provider.chat_profile(MODEL, run_handle.quote)
    run(provider.generate_structured(profile, gen_req()))
    man.write_public_manifest(state / "manifest_public.json")
    provider.end_sample_run()
    # An error path too: 402 with the key in play.
    fake2 = FakeOpenRouter(chat_status=402)
    provider2, _, _ = make_provider(tmp_path, fake2)
    provider2.state_dir = state
    provider2.ledger = ledger
    begin(provider2, man)
    with pytest.raises(pv.ProviderError) as ei:
        run(provider2.generate_structured(profile, gen_req()))
    assert CANARY not in str(ei.value)
    assert CANARY not in repr(ei.value)
    for path in sorted(state.rglob("*")):
        if path.is_file():
            blob = path.read_bytes().decode("utf-8", errors="ignore")
            assert CANARY not in blob, f"canary leaked into {path.name}"
