"""H7 tests — query-embedding cache (viewer.py).

DB-free: a fake embed function stands in for Ollama. Run with:
uv run --frozen python -m pytest tests/test_hardening_h7.py -q
"""
from __future__ import annotations

import threading

import pytest

import viewer


def fake_embed_factory(calls):
    def fake(texts):
        calls.append(list(texts))
        return [[float(len(t)), float(sum(map(ord, t)) % 97)] for t in texts]
    return fake


def test_miss_store_hit_returns_identical_vector_without_second_call():
    cache = viewer.QueryEmbeddingCache(maxsize=8)
    calls = []
    fake = fake_embed_factory(calls)
    v1, hit1 = cache.get_or_embed("hello", "model-a", fake)
    v2, hit2 = cache.get_or_embed("hello", "model-a", fake)
    assert hit1 is False and hit2 is True
    assert v1 == v2
    assert len(calls) == 1
    st = cache.stats()
    assert st["hits"] == 1 and st["misses"] == 1 and st["size"] == 1


def test_model_name_change_misses():
    cache = viewer.QueryEmbeddingCache(maxsize=8)
    calls = []
    fake = fake_embed_factory(calls)
    cache.get_or_embed("hello", "model-a", fake)
    _, hit = cache.get_or_embed("hello", "model-b", fake)
    assert hit is False
    assert len(calls) == 2


def test_exact_text_key_whitespace_misses():
    cache = viewer.QueryEmbeddingCache(maxsize=8)
    calls = []
    fake = fake_embed_factory(calls)
    cache.get_or_embed("hello", "m", fake)
    _, hit = cache.get_or_embed("hello ", "m", fake)
    assert hit is False and len(calls) == 2


def test_lru_eviction_at_bound_and_recency_refresh():
    cache = viewer.QueryEmbeddingCache(maxsize=3)
    calls = []
    fake = fake_embed_factory(calls)
    for t in ("a", "b", "c"):
        cache.get_or_embed(t, "m", fake)
    cache.get_or_embed("a", "m", fake)  # refresh a -> LRU order b,c,a
    cache.get_or_embed("d", "m", fake)  # evicts b
    assert cache.stats()["size"] == 3
    _, hit_b = cache.get_or_embed("b", "m", fake)
    _, hit_a = cache.get_or_embed("a", "m", fake)
    assert hit_b is False  # evicted
    assert hit_a is True   # refreshed, retained


def test_error_on_miss_caches_nothing():
    cache = viewer.QueryEmbeddingCache(maxsize=8)
    calls = []

    def flaky(texts):
        calls.append(list(texts))
        if len(calls) == 1:
            raise ConnectionError("ollama offline")
        return [[1.0, 2.0] for _ in texts]

    with pytest.raises(ConnectionError):
        cache.get_or_embed("q", "m", flaky)
    assert cache.stats()["size"] == 0
    v, hit = cache.get_or_embed("q", "m", flaky)
    assert hit is False and v == [1.0, 2.0] and len(calls) == 2


def test_concurrent_access_does_not_corrupt():
    cache = viewer.QueryEmbeddingCache(maxsize=16)
    calls = []
    fake = fake_embed_factory(calls)
    errors = []

    def work(n):
        try:
            for i in range(50):
                text = f"q{(n + i) % 10}"
                v, _ = cache.get_or_embed(text, "m", fake)
                assert v == [float(len(text)), float(sum(map(ord, text)) % 97)]
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    st = cache.stats()
    assert st["size"] <= 16
    assert st["hits"] + st["misses"] == 8 * 50


def test_viewer_level_helper_uses_global_cache_and_embed(monkeypatch):
    viewer._query_embed_cache.clear()
    calls = []
    monkeypatch.setattr(viewer, "ollama_embed", fake_embed_factory(calls))
    v1, h1 = viewer.cached_query_embedding("some query")
    v2, h2 = viewer.cached_query_embedding("some query")
    assert h1 is False and h2 is True and v1 == v2 and len(calls) == 1
    viewer._query_embed_cache.clear()
