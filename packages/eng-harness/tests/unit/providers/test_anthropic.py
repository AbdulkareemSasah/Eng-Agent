"""The Anthropic provider style (ADR-0010): config parsing and the Messages API wire over a mock transport."""

import asyncio
import json
import logging
import traceback
from typing import Any, cast

import httpx2
import pytest
from eng_contract.errors import ContractError, ErrorCode
from fakes.credential_stores import FakeCredentialStore
from fakes.recorded_providers import REQUEST, llm_adapter
from pydantic import SecretStr
from pydantic_ai.models.anthropic import AnthropicModel

from eng_harness.decisions.interfaces import LLMAnswer, ProviderError, ProviderErrorCode
from eng_harness.providers import ProviderBuild, check_providers, load_providers_config
from eng_harness.providers._config import LLMProviderConfig

KEY = "synthetic-credential-marker"
REMOTE = "synthetic-response-body"
DECISION: dict[str, Any] = {
    "backend": "openrouter",
    "base_url": "https://example.test/api/v1",
    "model": "vendor/model-x",
    "model_version": "2026-01",
    "key_ref": "jev",
    "request_timeout_ms": 1500,
}
LLM: dict[str, Any] = {
    "base_url": "https://example.test/api/v1",
    "model": "vendor/model-y",
    "model_version": "2026-02",
    "key_ref": "llm",
    "request_timeout_ms": 20000,
    "max_output_tokens": 512,
}
CONFIG = LLMProviderConfig(
    name="synthetic",
    style="anthropic",
    model="fixture-model",
    model_version="fixture",
    base_url="https://model.invalid/v1",
    key_ref="fixture",
    request_timeout_ms=1000,
    max_output_tokens=50,
)


def _store() -> FakeCredentialStore:
    store = FakeCredentialStore()
    store.set("fixture", SecretStr(KEY))
    return store


def anthropic_reply(request: httpx2.Request, arguments: object = None) -> httpx2.Response:
    body = json.loads(request.content)
    tool = body["tools"][0]
    answer: object = {"choice": "deepen", "rationale": "More depth is needed."} if arguments is None else arguments
    if isinstance(answer, dict) and "choice" not in answer:
        enum = tool.get("input_schema", {}).get("properties", {}).get("choice", {}).get("enum")
        if enum:
            answer = {**answer, "choice": enum[0]}
    return httpx2.Response(
        200,
        json={
            "id": "synthetic-message",
            "type": "message",
            "role": "assistant",
            "model": "fixture-model",
            "content": [{"type": "tool_use", "id": "synthetic-call", "name": tool["name"], "input": answer}],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


def test_style_defaults_to_openai_and_parses_for_both_tables() -> None:
    config = load_providers_config({"decision": DECISION, "llm": LLM})
    assert config.decision is not None
    assert config.decision.style == "openai"
    assert config.llm is not None
    assert config.llm.style == "openai"
    anthropic = load_providers_config(
        {"decision": {**DECISION, "style": "anthropic"}, "llm": {**LLM, "style": "anthropic"}}
    )
    assert anthropic.decision is not None
    assert anthropic.decision.style == "anthropic"
    assert anthropic.llm is not None
    assert anthropic.llm.style == "anthropic"
    assert CONFIG.style == "anthropic"


@pytest.mark.parametrize("table", ["decision", "llm"])
def test_unknown_style_is_refused(table: str) -> None:
    base = DECISION if table == "decision" else LLM
    with pytest.raises(ContractError) as info:
        load_providers_config({table: {**base, "style": "other"}})
    assert info.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert info.value.detail.field == f"providers.{table}.style"
    assert KEY not in str(info.value) + repr(info.value.detail)


def test_anthropic_llm_sends_messages_request() -> None:
    calls: list[httpx2.Request] = []

    def replay(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return anthropic_reply(request)

    async def check() -> None:
        async with llm_adapter(CONFIG, _store(), replay) as adapter:
            assert isinstance(cast(Any, adapter)._model, AnthropicModel)
            assert await adapter.decide(REQUEST) == LLMAnswer(
                choice="deepen", rationale="More depth is needed.", input_tokens=1, output_tokens=1
            )  # the reply's own usage figures (lane 22)

    asyncio.run(check())
    assert len(calls) == 1
    (request,) = calls
    assert str(request.url) == "https://model.invalid/v1/messages"
    assert request.headers["x-api-key"] == KEY
    assert "Authorization" not in request.headers
    assert json.loads(request.content)["max_tokens"] == 50


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, ProviderErrorCode.AUTH), (429, ProviderErrorCode.RATE_LIMITED), (500, ProviderErrorCode.HTTP_STATUS)],
)
def test_anthropic_error_maps_like_openai(
    status: int, code: ProviderErrorCode, caplog: pytest.LogCaptureFixture
) -> None:
    def replay(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, text=REMOTE)

    async def check() -> ProviderError:
        async with llm_adapter(CONFIG, _store(), replay) as adapter:
            with pytest.raises(ProviderError) as error:
                await adapter.decide(REQUEST)
            return error.value

    caplog.set_level(logging.DEBUG)
    for name in ("anthropic", "httpx2", "httpcore2", "pydantic_ai"):
        caplog.set_level(logging.DEBUG, logger=name)
    error = asyncio.run(check())
    assert error.code is code
    captured = (
        caplog.text + repr([vars(record) for record in caplog.records]) + "".join(traceback.format_exception(error))
    )
    assert KEY not in captured
    assert REMOTE not in captured


def test_anthropic_no_key_never_sends_the_placeholder() -> None:
    calls: list[httpx2.Request] = []

    def replay(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return anthropic_reply(request)

    async def check() -> None:
        async with llm_adapter(CONFIG, FakeCredentialStore(), replay) as adapter:
            with pytest.raises(ProviderError) as error:
                await adapter.decide(REQUEST)
            assert error.value.code is ProviderErrorCode.NO_KEY

    asyncio.run(check())
    assert calls == []


def test_check_providers_on_an_anthropic_provider() -> None:
    from eng_harness.providers._llm import build_llm_provider

    def replay(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        enum = body["tools"][0]["input_schema"]["properties"]["choice"]["enum"]
        return anthropic_reply(request, {"choice": enum[0], "rationale": "Needs depth."})

    adapter = build_llm_provider(CONFIG, _store(), transport=httpx2.MockTransport(replay))
    build = ProviderBuild(decision=None, llm=adapter, summary={}, warnings=())
    try:
        checks = check_providers(build)
    finally:
        asyncio.run(adapter.aclose())
    assert [(check.tier, check.status, check.passed) for check in checks] == [("llm", "ok", True)]
