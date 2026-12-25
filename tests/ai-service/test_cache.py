import pytest
from unittest.mock import AsyncMock, patch

from app.cache import SemanticCache, _embed, _normalize_text, _cosine, EMBED_DIM


def test_embed_dimension():
    vec = _embed("hello world")
    assert vec.shape == (EMBED_DIM,)


def test_embed_normalized():
    import numpy as np
    vec = _embed("some longer text for testing normalization")
    norm = np.linalg.norm(vec)
    assert abs(norm - 1.0) < 1e-5


def test_embed_empty_string():
    import numpy as np
    vec = _embed("")
    assert np.allclose(vec, 0)


def test_similar_texts_high_cosine():
    a = _embed("what is the capital of france")
    b = _embed("what is the capital of france?")
    assert _cosine(a, b) > 0.90


def test_different_texts_low_cosine():
    a = _embed("what is the capital of france")
    b = _embed("how to cook pasta with tomato sauce recipe")
    assert _cosine(a, b) < 0.5


def test_normalize_text():
    messages = [{"role": "user", "content": "  Hello  World  "}]
    text = _normalize_text(messages, "GPT-4o")
    assert text == "gpt-4o\nuser:hello world"


def test_normalize_text_multiple_messages():
    messages = [
        {"role": "system", "content": "You are helpful"},
        {"role": "user", "content": "Hi"},
    ]
    text = _normalize_text(messages, "gpt-4o-mini")
    assert "system:you are helpful" in text
    assert "user:hi" in text


@pytest.mark.asyncio
async def test_cache_miss():
    redis = AsyncMock()
    redis.hgetall = AsyncMock(return_value={})
    redis.hincrby = AsyncMock()
    cache = SemanticCache(redis, shared_cache_enabled=False)
    result = await cache.get("gpt-4o", [{"role": "user", "content": "hi"}], tenant_id=1)
    assert result is None
    redis.hincrby.assert_called()


@pytest.mark.asyncio
async def test_cache_put_stores_entry():
    redis = AsyncMock()
    redis.hset = AsyncMock()
    redis.hlen = AsyncMock(return_value=1)
    redis.expire = AsyncMock()
    cache = SemanticCache(redis, shared_cache_enabled=False)
    await cache.put("gpt-4o", [{"role": "user", "content": "hi"}], {"choices": []}, tenant_id=1)
    redis.hset.assert_called_once()
    redis.expire.assert_called_once()
