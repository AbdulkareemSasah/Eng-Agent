"""The decision role over an OpenAI-compatible chat endpoint (decided for v1, owner may change; gap J-G1).

One request per decision point; the model answers one JSON object with the choice (or yes or no), a confidence and a
reason, validated against the point's options; a malformed answer is refused and its text is never repeated. Every
exchange goes through a fake transport: no network.
"""

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from fakes.credential_stores import FakeCredentialStore

from eng_harness.decisions.interfaces import (
    ChoiceAnswer,
    ProviderError,
    ProviderErrorCode,
    ProviderOption,
    ProviderRequest,
    YesNoAnswer,
)
from eng_harness.providers._config import DecisionProviderConfig
from eng_harness.providers._jev import build_jev_provider
from eng_harness.providers._jev_format import OpenAIChatFormat, select_format

REMOTE_TEXT = "-".join(("never", "repeated", "remote", "text"))
CONFIG = DecisionProviderConfig(
    name="openai-compatible",
    backend="openrouter",
    model="vendor/decision-model",
    model_version="2026-12",
    base_url="http://127.0.0.1:9/v1",
    local=True,
    request_timeout_ms=1000,
)


def _request() -> ProviderRequest:
    return ProviderRequest(
        request_id="req-1",
        point="footing_review",
        point_version=1,
        state={"counts": ["PASSED 3"]},
        options=(ProviderOption(value="accept", label="Accept"), ProviderOption(value="reject", label="Reject")),
    )


def _completion(content: str) -> dict[str, Any]:
    return {"choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]}


def _exchange(op: str, reply: object, seen: list[httpx2.Request] | None = None) -> Any:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return httpx2.Response(200, json=reply)

    async def run() -> Any:
        provider = build_jev_provider(CONFIG, FakeCredentialStore(), transport=httpx2.MockTransport(handle))
        try:
            call: Callable[[ProviderRequest], Any] = getattr(provider, op)
            return await call(_request())
        finally:
            await provider.aclose()

    return asyncio.run(run())


def test_a_choice_is_one_chat_request_and_one_json_answer() -> None:
    seen: list[httpx2.Request] = []
    answer = _exchange(
        "choose", _completion(json.dumps({"choice": "accept", "confidence": 0.8, "reason": "All pass."})), seen
    )
    assert answer == ChoiceAnswer(choice="accept", confidence=0.8, reason="All pass.")
    (request,) = seen
    assert (request.method, request.url.path) == ("POST", "/v1/chat/completions")
    body = json.loads(request.content)
    assert body["model"] == "vendor/decision-model"
    assert body["response_format"] == {"type": "json_object"}
    point = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
    assert point["point"] == "footing_review"
    assert point["options"] == [{"value": "accept", "label": "Accept"}, {"value": "reject", "label": "Reject"}]
    assert point["state"] == {"counts": ["PASSED 3"]}


def test_a_yes_or_no_answer() -> None:
    answer = _exchange("yes_no", _completion(json.dumps({"answer": False, "confidence": 0.6, "reason": "Unclear."})))
    assert answer == YesNoAnswer(answer=False, confidence=0.6, reason="Unclear.")


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (json.dumps({"choice": "maybe", "confidence": 0.9, "reason": REMOTE_TEXT}), ProviderErrorCode.INVALID_OUTPUT),
        (json.dumps({"choice": "accept", "confidence": 0.9}), ProviderErrorCode.INVALID_OUTPUT),  # no reason
        (json.dumps({"choice": "accept", "confidence": 1.5, "reason": "x"}), ProviderErrorCode.INVALID_OUTPUT),
        (json.dumps({"choice": "accept", "reason": "x"}), ProviderErrorCode.INVALID_OUTPUT),  # no confidence
        (f"Sure! {REMOTE_TEXT}", ProviderErrorCode.INVALID_OUTPUT),  # not JSON
        (json.dumps([REMOTE_TEXT]), ProviderErrorCode.INVALID_OUTPUT),  # not an object
    ],
)
def test_a_malformed_or_invalid_answer_is_refused_without_its_text(content: str, code: ProviderErrorCode) -> None:
    with pytest.raises(ProviderError) as refused:
        _exchange("choose", _completion(content))
    assert refused.value.code is code
    assert REMOTE_TEXT not in str(refused.value)
    assert REMOTE_TEXT not in repr(getattr(refused.value, "__notes__", ()))


def test_a_response_that_is_not_a_chat_completion_is_a_bad_response() -> None:
    with pytest.raises(ProviderError) as refused:
        _exchange("choose", {"output": REMOTE_TEXT})
    assert refused.value.code is ProviderErrorCode.BAD_RESPONSE
    assert REMOTE_TEXT not in str(refused.value)


def test_scores_and_batches_are_not_offered() -> None:
    format_ = OpenAIChatFormat("m")
    assert format_.supports_batch is False
    with pytest.raises(ProviderError) as refused:
        format_.build("score", (_request(),))
    assert refused.value.code is ProviderErrorCode.NOT_IMPLEMENTED
    with pytest.raises(ProviderError) as batch:
        asyncio.run(_batch())
    assert batch.value.code is ProviderErrorCode.NOT_IMPLEMENTED


async def _batch() -> object:
    provider = build_jev_provider(CONFIG, FakeCredentialStore(), transport=httpx2.MockTransport(_never))
    try:
        return await provider.batch((_request(),))
    finally:
        await provider.aclose()


def _never(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError("no request is sent for an operation the format does not offer")


def test_the_typesafe_backend_still_awaits_s07() -> None:
    with pytest.raises(ProviderError) as refused:
        select_format("typesafe", model="m")
    assert (refused.value.code, refused.value.gap) == (ProviderErrorCode.NOT_IMPLEMENTED, "J-G1")


def test_a_long_reason_is_cut_to_the_bound_not_refused() -> None:
    from eng_harness.decisions.interfaces import REASON_MAX

    long = "x" * (REASON_MAX + 50)
    answer = _exchange("choose", _completion(json.dumps({"choice": "accept", "confidence": 0.5, "reason": long})))
    assert answer.reason == "x" * REASON_MAX


def test_the_tokens_come_from_the_responses_own_usage_figures() -> None:
    reply = _completion(json.dumps({"choice": "accept", "confidence": 0.5, "reason": "ok"}))
    reply["usage"] = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
    answer = _exchange("choose", reply)
    assert (answer.input_tokens, answer.output_tokens) == (120, 30)
    bare = _exchange("choose", _completion(json.dumps({"choice": "accept", "confidence": 0.5, "reason": "ok"})))
    assert (bare.input_tokens, bare.output_tokens) == (None, None)  # none given: none recorded, never estimated
