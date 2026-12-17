"""The ready-made provider catalog (lane 18 P1): presets and model listing over fake transports only."""

import asyncio
import json

import httpx2
import pytest

from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode
from eng_harness.providers import PROVIDER_PRESETS, list_models, provider_preset

KEY = "synthetic-credential-marker"
REMOTE = "synthetic-response-body"


def _anthropic_page(request: httpx2.Request) -> httpx2.Response:
    params = request.url.params
    if params.get("after_id") is None:
        return httpx2.Response(
            200,
            json={
                "data": [
                    {
                        "id": "fake-a",
                        "display_name": "Fake A",
                        "created_at": "2026-01-01",
                        "lifecycle": "active",
                        "max_tokens": 64000,
                        "capabilities": {
                            "effort": {
                                "low": {"supported": True},
                                "medium": {"supported": False},
                                "high": {"supported": True},
                                "xhigh": {"supported": False},
                                "max": {"supported": True},
                            }
                        },
                    },
                    {
                        "id": "fake-retired",
                        "display_name": "Fake Retired",
                        "created_at": "2025-01-01",
                        "lifecycle": "retired",
                        "max_tokens": 1000,
                        "capabilities": {"effort": {"low": {"supported": True}}},
                    },
                ],
                "first_id": "fake-a",
                "last_id": "fake-a",
                "has_more": True,
            },
        )
    assert params.get("after_id") == "fake-a"
    return httpx2.Response(
        200,
        json={
            "data": [
                {
                    "id": "fake-b",
                    "display_name": "Fake B",
                    "created_at": "2026-02-01",
                    "max_tokens": 32000,
                    "capabilities": {"effort": {"high": {"supported": True}}},
                }
            ],
            "first_id": "fake-b",
            "last_id": "fake-b",
            "has_more": False,
        },
    )


def test_presets_start_with_anthropic_and_carry_no_model() -> None:
    assert [p.name for p in PROVIDER_PRESETS] == [
        "anthropic",
        "openai",
        "openrouter",
        "deepseek",
        "gemini",
        "xai",
        "mistral",
        "groq",
    ]
    anthropic = provider_preset("anthropic")
    assert anthropic is not None
    assert anthropic.style == "anthropic"
    assert anthropic.auth == "x-api-key"
    assert anthropic.levels_reported is True
    for name in ("openai", "gemini", "xai", "mistral", "groq"):
        preset = provider_preset(name)
        assert preset is not None
        assert preset.levels_reported is False
        assert preset.documented_levels
    for name in ("openrouter", "deepseek"):
        preset = provider_preset(name)
        assert preset is not None
        assert preset.levels_reported is True


def test_anthropic_listing_follows_pagination_and_reads_effort() -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return _anthropic_page(request)

    async def check() -> None:
        preset = provider_preset("anthropic")
        assert preset is not None
        async with httpx2.AsyncClient(base_url=preset.base_url, transport=httpx2.MockTransport(handler)) as client:
            models = await list_models(preset, KEY, client=client)
        assert [m.id for m in models] == ["fake-a", "fake-b"]  # the retired one is filtered out
        first, second = models
        assert first.display_name == "Fake A"
        assert first.created == "2026-01-01"
        assert first.levels == ("low", "high", "max")
        assert first.levels_reported is True
        assert first.max_output_tokens == 64000
        assert first.recommended is False
        assert second.levels == ("high",)
        assert len(calls) == 2
        assert str(calls[0].url) == "https://api.anthropic.com/v1/models?limit=100"
        assert calls[0].headers["x-api-key"] == KEY
        assert calls[1].url.params["after_id"] == "fake-a"

    asyncio.run(check())


def test_openai_style_listing_offers_documented_levels() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        return httpx2.Response(
            200,
            json={"object": "list", "data": [{"id": "fake-o", "object": "model", "created": 123, "owned_by": "x"}]},
        )

    async def check() -> None:
        preset = provider_preset("openai")
        assert preset is not None
        async with httpx2.AsyncClient(base_url=preset.base_url, transport=httpx2.MockTransport(handler)) as client:
            models = await list_models(preset, KEY, client=client)
        assert len(models) == 1
        (model,) = models
        assert model.id == "fake-o"
        assert model.created == "123"
        assert model.levels_reported is False
        assert model.levels == ("none", "minimal", "low", "medium", "high", "xhigh", "max")
        assert model.recommended is False

    asyncio.run(check())


def test_a_401_listing_becomes_a_provider_error_in_words() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, text=REMOTE)

    async def check() -> ProviderError:
        preset = provider_preset("anthropic")
        assert preset is not None
        async with httpx2.AsyncClient(base_url=preset.base_url, transport=httpx2.MockTransport(handler)) as client:
            with pytest.raises(ProviderError) as error:
                await list_models(preset, KEY, client=client)
        return error.value

    error = asyncio.run(check())
    assert error.code is ProviderErrorCode.AUTH
    assert str(error) == "auth"
    assert REMOTE not in str(error)
    assert KEY not in str(error)


def test_an_unreachable_listing_becomes_a_provider_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(REMOTE, request=request)

    async def check() -> None:
        preset = provider_preset("openai")
        assert preset is not None
        async with httpx2.AsyncClient(base_url=preset.base_url, transport=httpx2.MockTransport(handler)) as client:
            with pytest.raises(ProviderError) as error:
                await list_models(preset, KEY, client=client)
        assert error.value.code is ProviderErrorCode.NETWORK
        assert REMOTE not in str(error.value)

    asyncio.run(check())
    assert json.loads(json.dumps({"ok": True})) == {"ok": True}
