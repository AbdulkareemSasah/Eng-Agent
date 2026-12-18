"""The Jev wire-format boundary (spec 0009 section 4.6)."""

import json
from collections.abc import Mapping, Sequence
from typing import Literal, Protocol
from urllib.parse import urlsplit

from eng_contract.errors import ContractError, ErrorCode
from pydantic import BaseModel, ConfigDict, JsonValue, field_validator

from eng_harness.decisions.interfaces import (
    REASON_MAX,
    ChoiceAnswer,
    ProviderError,
    ProviderErrorCode,
    ProviderFailure,
    ProviderRequest,
    YesNoAnswer,
)

type JevBackend = Literal["openrouter", "typesafe"]
type Operation = Literal["choose", "yes_no", "score", "batch"]
type ParsedAnswer = ChoiceAnswer | YesNoAnswer | Mapping[str, float] | ProviderFailure


class HttpCall(BaseModel):
    """A POST under the configured endpoint. The shared client supplies authentication."""

    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")

    method: Literal["POST"]
    path: str
    body: dict[str, JsonValue]

    @field_validator("method", mode="before")
    @classmethod
    def _post_only(cls, method: object) -> object:
        if method != "POST":
            raise ContractError(ErrorCode.INVALID_ARGUMENT, "the format HTTP method must be POST", field="method")
        return method

    @field_validator("path")
    @classmethod
    def _endpoint_path(cls, path: str) -> str:
        parts = urlsplit(path)
        if parts.scheme or parts.netloc:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, "the format must supply an endpoint path", field="path")
        return path


class JevFormat(Protocol):
    revision: int
    supports_batch: bool

    def build(self, op: Operation, requests: Sequence[ProviderRequest]) -> HttpCall: ...

    def parse(self, op: Operation, requests: Sequence[ProviderRequest], body: JsonValue) -> list[ParsedAnswer]:
        """Decode entries in request order. Raise BAD_RESPONSE if the response shape cannot be decoded."""


_SYSTEM = (
    "You help a structural engineer decide one decision point of an engineering run. Read the point, its options and "
    "its state, and answer with one JSON object only, no other text."
)
_ASK: dict[str, str] = {
    "choose": (
        'Answer {"choice": <one option value, exactly as given>, "confidence": <0 to 1>, "reason": <one sentence>}.'
    ),
    "yes_no": 'Answer {"answer": <true or false>, "confidence": <0 to 1>, "reason": <one sentence>}.',
}


class OpenAIChatFormat:
    """The decision role over an OpenAI-compatible chat completions endpoint (decided for v1, owner may change; gap
    J-G1). One request per point; the model answers one JSON object holding the choice (or yes or no), a confidence
    and a reason. The reason is required, so an answer without one is refused, but it is not kept: the answer types
    hold the choice and the confidence only. A malformed answer is refused (`INVALID_OUTPUT`), an unreadable envelope
    is `BAD_RESPONSE`; neither error carries the remote text. Scores and batches are not offered (`NOT_IMPLEMENTED`).
    What the model answers stays advisory: the cascade runs a point in shadow until the owner releases it."""

    revision = 1
    supports_batch = False

    def __init__(self, model: str) -> None:
        self._model = model

    def build(self, op: Operation, requests: Sequence[ProviderRequest]) -> HttpCall:
        if op not in _ASK or len(requests) != 1:
            raise ProviderError(ProviderErrorCode.NOT_IMPLEMENTED, gap="J-G1")
        (request,) = requests
        point = {
            "point": request.point,
            "options": [{"value": option.value, "label": option.label} for option in request.options],
            "state": dict(request.state),
        }
        prompt = "\n".join((_ASK[op], json.dumps(point, ensure_ascii=False, sort_keys=True)))
        messages: list[JsonValue] = [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": prompt}]
        body: dict[str, JsonValue] = {
            "model": self._model,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }
        return HttpCall(method="POST", path="chat/completions", body=body)

    def parse(self, op: Operation, requests: Sequence[ProviderRequest], body: JsonValue) -> list[ParsedAnswer]:
        content = _content(body)
        try:
            answer = json.loads(content)
        except ValueError:
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT) from None
        if not isinstance(answer, dict) or not isinstance(answer.get("reason"), str) or not answer["reason"].strip():
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        said = {"confidence": answer.get("confidence"), "reason": answer["reason"].strip()[:REASON_MAX]} | _usage(body)
        try:
            if op == "choose" and isinstance(answer.get("choice"), str):
                return [ChoiceAnswer.model_validate({"choice": answer["choice"], **said})]
            if op == "yes_no" and isinstance(answer.get("answer"), bool):
                return [YesNoAnswer.model_validate({"answer": answer["answer"], **said})]
        except ValueError:  # pydantic refuses a confidence that is not a number from 0 to 1
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT) from None
        raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)


def _usage(body: JsonValue) -> dict[str, int]:
    """The tokens the call used, from the response's own `usage` (prompt and completion tokens); none if absent."""
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return {}
    pairs = (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens"))
    found = {ours: usage.get(theirs) for ours, theirs in pairs}
    return {k: v for k, v in found.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}


def _content(body: JsonValue) -> str:
    """The text of the first choice's message of a chat completions response; `BAD_RESPONSE` for any other shape."""
    choices = body.get("choices") if isinstance(body, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise ProviderError(ProviderErrorCode.BAD_RESPONSE)
    return content


class AnthropicMessagesFormat:
    """The decision role over an Anthropic-style Messages endpoint (lane 22, decided for v1, owner may change): the
    same contract as `OpenAIChatFormat`. One request per point, one JSON object holding the choice (or yes or no), a
    confidence and a reason, validated against the point's options by the provider; a refusal, a malformed answer or
    one without a reason is refused (`INVALID_OUTPUT`), an unreadable envelope is `BAD_RESPONSE`. No sampling field is
    sent (current models refuse one); the effort is low, since a decision is one short answer. Shadow only, as above."""

    revision = 1
    supports_batch = False
    max_tokens = 4_096  # unit: tokens; room for the model's own thinking before the short answer

    def __init__(self, model: str) -> None:
        self._model = model
        self._chat = OpenAIChatFormat(model)

    def build(self, op: Operation, requests: Sequence[ProviderRequest]) -> HttpCall:
        chat = self._chat.build(op, requests)  # the same prompt and the same refusals
        messages = chat.body["messages"]
        user: list[JsonValue] = [
            m
            for m in (messages if isinstance(messages, list) else [])
            if isinstance(m, dict) and m.get("role") == "user"
        ]
        body: dict[str, JsonValue] = {
            "model": self._model,
            "max_tokens": self.max_tokens,
            "system": _SYSTEM,
            "messages": user,
            "output_config": {"effort": "low"},
        }
        return HttpCall(method="POST", path="messages", body=body)

    def parse(self, op: Operation, requests: Sequence[ProviderRequest], body: JsonValue) -> list[ParsedAnswer]:
        if isinstance(body, dict) and body.get("stop_reason") == "refusal":
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT)
        text = _anthropic_text(body).strip()
        if text.startswith("```"):  # a fenced answer: the object inside
            text = text.strip("`").removeprefix("json").strip()
        usage = body.get("usage") if isinstance(body, dict) else None
        chat_usage: dict[str, JsonValue] = {}
        if isinstance(usage, dict):
            chat_usage = {"prompt_tokens": usage.get("input_tokens"), "completion_tokens": usage.get("output_tokens")}
        envelope: dict[str, JsonValue] = {"choices": [{"message": {"content": text}}], "usage": chat_usage}
        return self._chat.parse(op, requests, envelope)


def _anthropic_text(body: JsonValue) -> str:
    """The first `text` block of a Messages response (thinking blocks are skipped); `BAD_RESPONSE` otherwise."""
    blocks = body.get("content") if isinstance(body, dict) else None
    for block in blocks if isinstance(blocks, list) else []:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            return str(block["text"])
    raise ProviderError(ProviderErrorCode.BAD_RESPONSE)


def select_format(backend: JevBackend, *, model: str = "", style: str = "openai") -> JevFormat:
    """The wire format of `backend` and the provider's style: `openrouter` is the OpenAI-compatible chat format, or
    the Messages format for the Anthropic style (decided for v1, gap J-G1); `typesafe` still awaits the S-07 report."""
    if backend == "openrouter":
        return AnthropicMessagesFormat(model) if style == "anthropic" else OpenAIChatFormat(model)
    error = ProviderError(ProviderErrorCode.NOT_IMPLEMENTED, gap="J-G1")
    error.add_note("This Jev wire format awaits spike S-07.")
    raise error
