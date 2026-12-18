"""The decision role over an Anthropic-style Messages endpoint (lane 22, decided for v1, owner may change).

The same contract as the OpenAI-compatible format: one request per decision point, one JSON answer with the choice
(or yes or no), a confidence and a reason, validated against the point's options; a refusal or a malformed answer is
refused and its text is never repeated. The key goes in `x-api-key` with the API version; no sampling field is sent.
Every exchange goes through a fake transport: no network.
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from fakes.credential_stores import FakeCredentialStore
from pydantic import SecretStr

from eng_harness.decisions.interfaces import ChoiceAnswer, ProviderError, ProviderErrorCode, YesNoAnswer
from eng_harness.providers._config import DecisionProviderConfig
from eng_harness.providers._jev import build_jev_provider
from eng_harness.providers._jev_format import AnthropicMessagesFormat, select_format
from unit.providers.test_openai_decision_format import REMOTE_TEXT, _request

CONFIG = DecisionProviderConfig(
    name="anthropic-decision",
    style="anthropic",
    backend="openrouter",
    model="claude-opus-5-5",
    model_version="2026-12",
    base_url="https://api.anthropic.invalid/v1",
    key_ref="decision-key",
    request_timeout_ms=1000,
)


def _message(text: str, *, stop: str = "end_turn") -> dict[str, Any]:
    return {
        "type": "message",
        "stop_reason": stop,
        "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}],
        "usage": {"input_tokens": 120, "output_tokens": 30},
    }


def _exchange(op: str, reply: object, seen: list[httpx2.Request] | None = None) -> Any:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return httpx2.Response(200, json=reply)

    store = FakeCredentialStore()
    store.set("decision-key", SecretStr("synthetic-anthropic-key"))

    async def run() -> Any:
        provider = build_jev_provider(CONFIG, store, transport=httpx2.MockTransport(handle))
        try:
            call: Callable[..., Any] = getattr(provider, op)
            return await call(_request())
        finally:
            await provider.aclose()

    return asyncio.run(run())


def test_the_anthropic_style_selects_the_messages_format() -> None:
    assert isinstance(select_format("openrouter", model="m", style="anthropic"), AnthropicMessagesFormat)


def test_a_choice_is_one_messages_request_with_the_key_header_and_one_json_answer() -> None:
    seen: list[httpx2.Request] = []
    said = json.dumps({"choice": "accept", "confidence": 0.8, "reason": "All pass."})
    answer = _exchange("choose", _message(said), seen)
    assert (answer.choice, answer.confidence, answer.reason) == ("accept", 0.8, "All pass.")
    assert isinstance(answer, ChoiceAnswer)
    (request,) = seen
    assert (request.method, request.url.path) == ("POST", "/v1/messages")
    assert request.headers["x-api-key"] == "synthetic-anthropic-key"
    assert request.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert (body["model"], body["output_config"]) == ("claude-opus-5-5", {"effort": "low"})
    assert not {"temperature", "top_p", "top_k", "response_format"} & set(body)  # current models refuse sampling
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert body["system"].startswith("You help a structural engineer decide one decision point")
    point = json.loads(body["messages"][0]["content"].split("\n", 1)[1])
    assert point["options"] == [{"value": "accept", "label": "Accept"}, {"value": "reject", "label": "Reject"}]


def test_a_yes_or_no_answer_and_a_fenced_answer() -> None:
    fenced = "```json\n" + json.dumps({"answer": True, "confidence": 0.6, "reason": "Clear."}) + "\n```"
    answer = _exchange("yes_no", _message(fenced))
    assert isinstance(answer, YesNoAnswer)
    assert (answer.answer, answer.reason) == (True, "Clear.")


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (_message(json.dumps({"choice": "maybe", "confidence": 0.9, "reason": REMOTE_TEXT})), "INVALID_OUTPUT"),
        (_message(json.dumps({"choice": "accept", "confidence": 0.9})), "INVALID_OUTPUT"),  # no reason
        (_message(f"Sure! {REMOTE_TEXT}"), "INVALID_OUTPUT"),  # not JSON
        (_message(REMOTE_TEXT, stop="refusal"), "INVALID_OUTPUT"),  # the model declined
        ({"content": [{"type": "thinking", "thinking": REMOTE_TEXT}]}, "BAD_RESPONSE"),  # no text block
    ],
)
def test_a_refused_or_malformed_answer_is_refused_without_its_text(reply: object, code: str) -> None:
    with pytest.raises(ProviderError) as refused:
        _exchange("choose", reply)
    assert refused.value.code is ProviderErrorCode[code]
    assert REMOTE_TEXT not in str(refused.value)
