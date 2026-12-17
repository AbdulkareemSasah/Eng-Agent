"""`reasoning_effort` of `[providers.llm]` on the wire (lane 18 P1): Anthropic adaptive thinking with effort,
the OpenAI style's `reasoning_effort` (OpenRouter's `reasoning` form), and nothing new when it is unset."""

import asyncio
import json

import httpx2
from fakes.credential_stores import FakeCredentialStore
from fakes.recorded_providers import REQUEST, completion, llm_adapter
from pydantic import SecretStr

from eng_harness.providers._config import LLMProviderConfig

KEY = "synthetic-credential-marker"
OPENAI = LLMProviderConfig(
    name="synthetic",
    model="fixture-model",
    model_version="fixture",
    base_url="https://model.invalid/v1",
    key_ref="fixture",
    request_timeout_ms=1000,
    max_output_tokens=50,
)
ANTHROPIC = OPENAI.model_copy(update={"style": "anthropic"})


def _store() -> FakeCredentialStore:
    store = FakeCredentialStore()
    store.set("fixture", SecretStr(KEY))
    return store


def _anthropic_reply(request: httpx2.Request) -> httpx2.Response:
    body = json.loads(request.content)
    tool = body["tools"][0]
    return httpx2.Response(
        200,
        json={
            "id": "synthetic-message",
            "type": "message",
            "role": "assistant",
            "model": "fixture-model",
            "content": [
                {
                    "type": "tool_use",
                    "id": "synthetic-call",
                    "name": tool["name"],
                    "input": {"choice": "deepen", "rationale": "More depth is needed."},
                }
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


def test_anthropic_effort_sends_adaptive_thinking_and_output_config() -> None:
    calls: list[httpx2.Request] = []

    def replay(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return _anthropic_reply(request)

    async def check() -> None:
        config = ANTHROPIC.model_copy(update={"reasoning_effort": "high"})
        async with llm_adapter(config, _store(), replay) as adapter:
            await adapter.decide(REQUEST)

    asyncio.run(check())
    body = json.loads(calls[0].content)
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "high"}
    assert "temperature" not in body
    assert "top_p" not in body
    assert "top_k" not in body


def test_openai_effort_sends_reasoning_effort() -> None:
    calls: list[httpx2.Request] = []

    def replay(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return completion(request)

    async def check() -> None:
        config = OPENAI.model_copy(update={"reasoning_effort": "medium"})
        async with llm_adapter(config, _store(), replay) as adapter:
            await adapter.decide(REQUEST)

    asyncio.run(check())
    body = json.loads(calls[0].content)
    assert body["reasoning_effort"] == "medium"
    assert body["temperature"] == 0.0  # the openai style keeps spec 0009 4.7's temperature
    assert "thinking" not in body
    assert "output_config" not in body


def test_openrouter_effort_sends_the_reasoning_form() -> None:
    calls: list[httpx2.Request] = []

    def replay(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return completion(request)

    async def check() -> None:
        config = OPENAI.model_copy(
            update={
                "name": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "reasoning_effort": "low",
            }
        )
        async with llm_adapter(config, _store(), replay) as adapter:
            await adapter.decide(REQUEST)

    asyncio.run(check())
    body = json.loads(calls[0].content)
    assert body["reasoning"] == {"effort": "low"}
    assert "reasoning_effort" not in body


def test_no_effort_sends_nothing_new() -> None:
    bodies: list[dict[str, object]] = []

    def replay_openai(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return completion(request)

    def replay_anthropic(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return _anthropic_reply(request)

    async def check() -> None:
        async with llm_adapter(OPENAI, _store(), replay_openai) as adapter:
            await adapter.decide(REQUEST)
        async with llm_adapter(ANTHROPIC, _store(), replay_anthropic) as adapter:
            await adapter.decide(REQUEST)

    asyncio.run(check())
    openai_body, anthropic_body = bodies
    assert "reasoning_effort" not in openai_body
    assert "reasoning" not in openai_body
    assert openai_body["temperature"] == 0.0
    assert "thinking" not in anthropic_body
    assert "output_config" not in anthropic_body
    assert "temperature" not in anthropic_body
    assert "top_p" not in anthropic_body
    assert "top_k" not in anthropic_body
