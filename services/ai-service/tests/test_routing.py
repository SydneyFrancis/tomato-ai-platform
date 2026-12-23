import pytest
from unittest.mock import AsyncMock

from app.config import PROVIDER_GEMINI, PROVIDER_OPENAI
from app.routing import Router


def _mock_provider(name: str):
    p = AsyncMock()
    p.name = name
    return p


def test_resolve_auto():
    r = Router({"openai": _mock_provider("openai")})
    assert r.resolve_model("auto") == "gpt-4o-mini"


def test_provider_for_openai_model():
    r = Router({"openai": _mock_provider("openai"), "gemini": _mock_provider("gemini")})
    assert r.provider_for_model("gpt-4o") == PROVIDER_OPENAI


def test_provider_for_gemini_model():
    r = Router({"openai": _mock_provider("openai"), "gemini": _mock_provider("gemini")})
    assert r.provider_for_model("gemini-1.5-flash") == PROVIDER_GEMINI


@pytest.mark.asyncio
async def test_chaos_skips_provider():
    r = Router({"openai": _mock_provider("openai"), "gemini": _mock_provider("gemini")})
    candidates = await r.ordered_providers("gpt-4o", chaos_fail="openai")
    names = [n for n, _ in candidates]
    assert "openai" not in names
    assert "gemini" in names


@pytest.mark.asyncio
async def test_fallback_order():
    r = Router(
        {"openai": _mock_provider("openai"), "gemini": _mock_provider("gemini")},
        default=PROVIDER_OPENAI,
    )
    candidates = await r.ordered_providers("gpt-4o")
    names = [n for n, _ in candidates]
    assert names[0] == "openai"
    assert names[1] == "gemini"
