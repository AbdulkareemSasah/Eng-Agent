"""Usage figures and Anthropic prompt caching on the language-model role (lane 22, decided for v1).

An Anthropic-style turn marks the fixed instructions, the tool definitions and the turn's fixed message prefix for
caching, and the provider's own figures (input, output, cache read, cache write) are kept for the caller to record.
An OpenAI-style turn reads the same fixed prefix as the start of the user message. Fake transports only.
"""

import asyncio
import json
from typing import Any

import httpx2
from fakes.credential_stores import FakeCredentialStore
from pydantic import BaseModel, SecretStr

from eng_harness.providers._config import LLMProviderConfig
from eng_harness.providers._llm import build_llm_provider

ANTHROPIC = LLMProviderConfig(
    name="anthropic", style="anthropic", model="claude-opus-5-5", model_version="2026-12",
    base_url="https://api.anthropic.invalid/v1", key_ref="key", request_timeout_ms=30_000, max_output_tokens=500,
)  # fmt: skip


class Answer(BaseModel):
    said: str


def _store() -> FakeCredentialStore:
    store = FakeCredentialStore()
    store.set("key", SecretStr("synthetic-key"))
    return store


def _turn(config: LLMProviderConfig, handle: Any) -> tuple[Answer, dict[str, Any]]:
    provider = build_llm_provider(config, _store(), transport=httpx2.MockTransport(handle))

    async def run() -> Answer:
        try:
            return await provider.agent_turn(
                "Fixed instructions.", "The engineer wrote: hello", Answer, [], max_requests=2, fixed="Workflows: a, b"
            )
        finally:
            await provider.aclose()

    return asyncio.run(run()), dict(provider.last_usage)


def test_an_anthropic_turn_caches_its_fixed_parts_and_keeps_the_cached_counts() -> None:
    seen: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        tool = next(t["name"] for t in body["tools"] if t["name"].startswith("final_result"))
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "stop_reason": "tool_use", "stop_sequence": None,
            "content": [{"type": "tool_use", "id": "toolu_1", "name": tool, "input": {"said": "hi"}}],
            "usage": {"input_tokens": 40, "output_tokens": 12, "cache_read_input_tokens": 900,
                      "cache_creation_input_tokens": 0},
        })  # fmt: skip

    answer, used = _turn(ANTHROPIC, handle)
    assert answer == Answer(said="hi")
    (body,) = seen
    assert "temperature" not in body
    system = body["system"]
    assert any(isinstance(b, dict) and b.get("cache_control") for b in system)  # the instructions are cached
    assert any(t.get("cache_control") for t in body["tools"])  # the tool definitions are cached
    (message,) = body["messages"]
    blocks = message["content"]
    assert blocks[0]["text"] == "Workflows: a, b"
    assert blocks[0]["cache_control"]["type"] == "ephemeral"  # the fixed prefix carries its cache point
    assert blocks[-1]["text"] == "The engineer wrote: hello"
    assert "cache_control" not in blocks[-1]
    assert (used["provider"], used["model"], used["output_tokens"], used["cache_read_tokens"]) == (
        "anthropic", "claude-opus-5-5", 12, 900,
    )  # fmt: skip


def test_an_openai_turn_reads_the_fixed_prefix_first_and_keeps_its_counts() -> None:
    openai = ANTHROPIC.model_copy(update={"style": "openai", "name": "openai", "model": "m"})
    seen: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        tool = next(t["function"]["name"] for t in body["tools"] if t["function"]["name"].startswith("final_result"))
        call = {"id": "c1", "type": "function", "function": {"name": tool, "arguments": json.dumps({"said": "hi"})}}
        return httpx2.Response(200, json={
            "id": "x", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [{"index": 0, "finish_reason": "tool_calls",
                         "message": {"role": "assistant", "content": None, "tool_calls": [call]}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 7, "total_tokens": 37},
        })  # fmt: skip

    answer, used = _turn(openai, handle)
    assert answer == Answer(said="hi")
    user = next(m["content"] for m in seen[0]["messages"] if m["role"] == "user")
    assert user.startswith("Workflows: a, b\n\nThe engineer wrote: hello")
    assert (used["input_tokens"], used["output_tokens"], used["cache_read_tokens"]) == (30, 7, 0)


def test_an_anthropic_turn_sends_a_viewed_image_as_an_image_block() -> None:
    from workflow.test_agent_files import PNG

    from eng_harness.providers._llm import image_content

    bodies: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if len(bodies) == 1:
            content = [{"type": "tool_use", "id": "toolu_v", "name": "view_image", "input": {"path": "detail.png"}}]
        else:
            tool = next(t["name"] for t in body["tools"] if t["name"].startswith("final_result"))
            content = [{"type": "tool_use", "id": "toolu_f", "name": tool, "input": {"said": "a footing detail"}}]
        return httpx2.Response(200, json={
            "id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "stop_reason": "tool_use",
            "stop_sequence": None, "content": content, "usage": {"input_tokens": 5, "output_tokens": 5},
        })  # fmt: skip

    def view_image(path: str) -> object:
        """Show one image."""
        return ["[source: file detail.png image]", image_content(PNG, "image/png")]

    provider = build_llm_provider(ANTHROPIC, _store(), transport=httpx2.MockTransport(handle))

    async def run() -> Answer:
        try:
            return await provider.agent_turn("Rules.", "What is in detail.png?", Answer, [view_image], max_requests=3)
        finally:
            await provider.aclose()

    assert asyncio.run(run()) == Answer(said="a footing detail")
    second = json.dumps(bodies[1])
    assert '"type": "image"' in second
    assert '"media_type": "image/png"' in second
