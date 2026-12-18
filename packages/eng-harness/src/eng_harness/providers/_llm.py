"""Closed PydanticAI language-model provider over the shared client (spec 0009 sections 4.5 and 4.7)."""

import asyncio
from collections.abc import Callable, Sequence
from typing import cast, override
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, SecretStr, ValidationError
from pydantic_ai import Agent, BinaryContent
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelTimeoutError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import (
    CachePoint,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    SystemPromptPart,
    UserContent,
    UserPromptPart,
)
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.output import ToolOutput
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RunUsage, UsageLimits

from eng_harness.decisions.interfaces import (
    LLMAnswer,
    ProviderError,
    ProviderErrorCode,
    ProviderInfo,
    ProviderRequest,
)
from eng_harness.providers._config import LLMProviderConfig
from eng_harness.providers._credentials import CredentialStore
from eng_harness.providers._http import _classify, build_http_client
from eng_harness.providers._llm_types import build_output_type
from eng_harness.providers._outgoing import find_body_place, guard_request
from eng_harness.providers._prompts import PROMPT_VERSION, PromptMessage, render_messages

_SDK_KEY = "unused"  # spec 0009 section 4.5
_NO_RETRIES = 0  # spec 0009 sections 4.5 and 4.7
_TEMPERATURE = 0.0  # spec 0009 section 4.7
_MS_PER_SECOND = 1000
_CHOICE_COUNT = 1  # one completion carrying the requested output


class _ClientBoundChatModel(OpenAIChatModel):
    """Use the configured client without enabling PydanticAI's process-wide request switch."""

    @override
    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        settings, parameters = self.prepare_request(model_settings, model_request_parameters)
        try:
            # The pinned OpenAIChatModel's non-streaming path, scoped to this private model instance.
            response = await self._completions_create(
                messages, False, cast(OpenAIChatModelSettings, settings or {}), parameters
            )
            if isinstance(response, ModelResponse):
                return response
            if len(response.choices) == _CHOICE_COUNT:
                return self._process_response(response)
        except AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError, UnexpectedModelBehavior:
            pass  # A malformed SDK response can contain arbitrary remote text.
        raise ProviderError(ProviderErrorCode.BAD_RESPONSE)


class _ClientBoundAnthropicModel(AnthropicModel):
    """Use the configured client without enabling PydanticAI's process-wide request switch."""

    @override
    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        settings, parameters = self.prepare_request(model_settings, model_request_parameters)
        anthropic_settings = cast(AnthropicModelSettings, settings or {})
        try:
            # The pinned AnthropicModel's non-streaming path, scoped to this private model instance.
            response = await self._messages_create(messages, False, anthropic_settings, parameters)
            return await self._finish_response(response, messages, anthropic_settings, parameters)
        except AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError, UnexpectedModelBehavior:
            pass  # A malformed SDK response can contain arbitrary remote text.
        raise ProviderError(ProviderErrorCode.BAD_RESPONSE)


def _tool_output(request: ProviderRequest) -> ToolOutput[BaseModel]:
    """The strict tool output PydanticAI uses for this request (spec section 4.7; AC23)."""

    return ToolOutput(build_output_type(request), max_retries=_NO_RETRIES, strict=True)


def _model_messages(messages: Sequence[PromptMessage]) -> list[ModelMessage]:
    """Convert the plain prompt messages to one PydanticAI request (system part, then user part)."""

    parts: list[SystemPromptPart | UserPromptPart] = [
        SystemPromptPart(content=text) if role == "system" else UserPromptPart(content=text) for role, text in messages
    ]
    return [ModelRequest(parts=parts)]


def _wrapped_code(error: BaseException) -> ProviderErrorCode | None:
    """The code of a `ProviderError` an SDK wrapped as its own connection or API error, if any.

    Only the code is taken; the wrapped error and its frames are dropped, as in the direct case above.
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ProviderError):
            return current.code
        current = current.__cause__ or current.__context__
    return None


async def _check_response(response: httpx2.Response) -> None:
    if response.is_success:
        await response.aread()
    code, _ = _classify(response)
    if code is not None:
        raise ProviderError(code)


class LlmProvider:
    def __init__(
        self,
        config: LLMProviderConfig,
        store: CredentialStore,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        sensitive_values: Sequence[str] = (),
    ) -> None:
        self.last_usage: dict[str, str | int] = {}  # the provider's own figures for the last call; {} when none
        self.info = ProviderInfo(
            provider=config.name,
            model=config.model,
            version=f"{config.model_version};prompt-{PROMPT_VERSION}",
            is_local=config.local,
            supports_batch=False,
        )
        self._requires_key = not config.local or config.key_ref is not None
        self._style = config.style
        self.reasoning_effort = config.reasoning_effort  # the chosen level, named when the provider refuses it
        self.accepts_images = config.images if config.images is not None else config.style == "anthropic"
        self._sensitive_values = tuple(sensitive_values)
        self._timeout_s = config.request_timeout_ms / _MS_PER_SECOND
        self._http = build_http_client(config, store, transport=transport)
        self._http.event_hooks = {"request": [self._check_request], "response": [_check_response]}
        effort = config.reasoning_effort
        if config.style == "anthropic":
            # The SDK key is a placeholder (as for OpenAI): the shared HTTP auth hook reads the real key from the
            # store at send time and `_check_request` places it in the `x-api-key` header, so no client holds it.
            # The Messages API path already carries `/v1`; the SDK appends it to the base URL it is given.
            anthropic_base_url = config.base_url.removesuffix("/v1") or config.base_url
            anthropic_provider = AnthropicProvider(
                base_url=anthropic_base_url, api_key=_SDK_KEY, http_client=self._http
            )
            anthropic_provider.client.max_retries = _NO_RETRIES
            # No temperature (nor top_p/top_k): Anthropic's current models refuse sampling parameters; see
            # https://platform.claude.com/docs/en/models/opus-5-5/migration-guide ("Sampling parameters removed").
            anthropic_settings: AnthropicModelSettings = {
                "max_tokens": config.max_output_tokens,
                "max_retries": _NO_RETRIES,
                "extra_headers": {"x-api-key": ""},  # Only the shared HTTP auth hook supplies the store key
                # Prompt caching (lane 22): the fixed instructions and tool definitions are cached, and a turn's
                # fixed message prefix carries its own cache point (`agent_turn(fixed=...)`).
                "anthropic_cache_instructions": True,
                "anthropic_cache_tool_definitions": True,
            }
            if effort is not None:
                anthropic_settings["extra_body"] = {
                    "thinking": {"type": "adaptive"},
                    "output_config": {"effort": effort},
                }
            self._model: OpenAIChatModel | AnthropicModel = _ClientBoundAnthropicModel(
                config.model,
                provider=anthropic_provider,
                settings=anthropic_settings,
            )
            return
        provider = OpenAICompatibleProvider(
            config.name, base_url=config.base_url, api_key=_SDK_KEY, http_client=self._http
        )
        sdk = provider.client
        sdk.max_retries = _NO_RETRIES
        sdk.admin_api_key = sdk.organization = sdk.project = sdk.webhook_secret = None
        openai_settings: OpenAIChatModelSettings = {
            "temperature": _TEMPERATURE,
            "max_tokens": config.max_output_tokens,
            "extra_headers": {"Authorization": ""},
        }
        if effort is not None:
            extra_body: dict[str, object] = (
                {"reasoning": {"effort": effort}}
                if config.name == "openrouter" or urlsplit(config.base_url).hostname == "openrouter.ai"
                else {"reasoning_effort": effort}
            )
            openai_settings["extra_body"] = extra_body
        self._model = _ClientBoundChatModel(
            config.model,
            provider=provider,
            profile=OpenAIModelProfile(openai_supports_strict_tool_definition=True, openai_supports_reasoning=False),
            settings=openai_settings,
        )

    async def _check_request(self, request: httpx2.Request) -> None:
        # HTTPX runs this after its auth hook and before it invokes the transport.
        authorization = request.headers.get("Authorization", "")
        bearer_key = authorization.removeprefix("Bearer ") if authorization else ""
        sdk_key = request.headers.get("x-api-key", "")
        # The SDK placeholder key is never the store key, whichever header it arrived in.
        key = next((value for value in (bearer_key, sdk_key) if value and value != _SDK_KEY), "")
        if self._requires_key and not key:
            raise ProviderError(ProviderErrorCode.NO_KEY)
        body = await request.aread()
        place = find_body_place(body, self._sensitive_values, SecretStr(key) if key else None)
        if place is not None:
            raise ProviderError(ProviderErrorCode.REDACTION_BLOCKED, where=place)
        # Discard SDK metadata and ambient custom headers. Keep only the request's wire headers and shared auth.
        wire_headers = {
            "Host": request.url.netloc.decode("ascii"),
            "Content-Length": str(len(body)),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self._style == "anthropic":
            for name in ("anthropic-version", "anthropic-beta"):
                if name in request.headers:
                    wire_headers[name] = request.headers[name]
        request.headers = httpx2.Headers(wire_headers)
        if key and self._style == "anthropic":
            request.headers["x-api-key"] = key
        elif key:
            request.headers["Authorization"] = authorization

    async def _run(self, request: ProviderRequest) -> LLMAnswer | ProviderError:
        """Reduce failures to fixed codes here so the raised error cannot retain SDK frames."""
        try:
            guard_request(request, self._sensitive_values)
            agent = Agent(self._model, output_type=_tool_output(request), retries=_NO_RETRIES)
            agent.instrument = False
            async with asyncio.timeout(self._timeout_s):
                result = await agent.run(message_history=_model_messages(render_messages(request)), infer_name=False)
            used = result.usage  # the provider's own usage figures for this call (lane 22: token counts)
            given = used.input_tokens or used.output_tokens  # all zero: the provider gave no figures, none is recorded
            tokens = {"input_tokens": used.input_tokens, "output_tokens": used.output_tokens} if given else {}
            return LLMAnswer.model_validate(result.output.model_dump() | tokens)
        except ProviderError as error:
            return ProviderError(error.code, where=error.where)
        except (TimeoutError, httpx2.TimeoutException, ModelTimeoutError) as error:
            return ProviderError(_wrapped_code(error) or ProviderErrorCode.TIMEOUT)
        except (OSError, httpx2.HTTPError, ModelConnectionError) as error:
            return ProviderError(_wrapped_code(error) or ProviderErrorCode.NETWORK)
        except ModelAPIError as error:
            return ProviderError(_wrapped_code(error) or ProviderErrorCode.BAD_RESPONSE)
        except ValidationError, UnexpectedModelBehavior:
            return ProviderError(ProviderErrorCode.INVALID_OUTPUT)

    async def structured[M: BaseModel](self, system: str, user: str, output: type[M]) -> M:
        """One call that must answer an instance of `output` through a strict tool (lane 22: the run setup proposal).

        The same client, key handling, redaction check of the body and timeout as `decide`; no retry.

        Raises:
            ProviderError: the fixed code of the failure (`INVALID_OUTPUT` for an answer that does not fit `output`);
                the remote text is never carried.
        """
        outcome = await self._structured(system, user, output)
        if isinstance(outcome, ProviderError):
            raise outcome
        return outcome

    async def _structured[M: BaseModel](self, system: str, user: str, output: type[M]) -> M | ProviderError:
        messages = _model_messages([("system", system), ("user", user)])
        try:
            tool = ToolOutput(output, max_retries=_NO_RETRIES, strict=True)
            agent = Agent(self._model, output_type=tool, retries=_NO_RETRIES)
            agent.instrument = False
            async with asyncio.timeout(self._timeout_s):
                result = await agent.run(message_history=messages, infer_name=False)
            self._remember(result.usage)
            return output.model_validate(result.output.model_dump())
        except ProviderError as error:
            return ProviderError(error.code, where=error.where)
        except (TimeoutError, httpx2.TimeoutException, ModelTimeoutError) as error:
            return ProviderError(_wrapped_code(error) or ProviderErrorCode.TIMEOUT)
        except (OSError, httpx2.HTTPError, ModelConnectionError) as error:
            return ProviderError(_wrapped_code(error) or ProviderErrorCode.NETWORK)
        except ModelAPIError as error:
            return ProviderError(_wrapped_code(error) or ProviderErrorCode.BAD_RESPONSE)
        except ValidationError, UnexpectedModelBehavior:
            return ProviderError(ProviderErrorCode.INVALID_OUTPUT)

    def _remember(self, used: RunUsage) -> None:
        """Keep the provider's own figures for this call (lane 22); a call that reports none leaves {}."""
        figures = {
            "input_tokens": used.input_tokens,
            "output_tokens": used.output_tokens,
            "cache_read_tokens": used.cache_read_tokens,
            "cache_write_tokens": used.cache_write_tokens,
        }
        given = any(figures.values())
        self.last_usage = {"provider": self.info.provider, "model": self.info.model, **figures} if given else {}

    def _turn_messages(self, system: str, user: str, fixed: str) -> list[ModelMessage]:
        """The turn's request: with a fixed prefix, an Anthropic-style call caches it (a cache point after it);
        any other style reads it as the start of the user message."""
        if not fixed:
            return _model_messages([("system", system), ("user", user)])
        if self._style != "anthropic":
            return _model_messages([("system", system), ("user", f"{fixed}{chr(10) * 2}{user}")])
        content: list[UserContent] = [fixed, CachePoint(), user]
        return [ModelRequest(parts=[SystemPromptPart(content=system), UserPromptPart(content=content)])]

    async def agent_turn[M: BaseModel](
        self,
        system: str,
        user: str,
        output: type[M],
        tools: Sequence[Callable[..., object]],
        *,
        max_requests: int,
        fixed: str = "",
    ) -> M:
        """One conversation turn: the model may call `tools` (each returns text, never raises) up to `max_requests`
        requests, then must answer an instance of `output` (lane 22: the harness context layer).

        Raises:
            ProviderError: the fixed code of the failure; `INVALID_OUTPUT` also when the request limit is reached.
        """
        messages = self._turn_messages(system, user, fixed)
        try:
            tool = ToolOutput(output, max_retries=_NO_RETRIES, strict=True)
            agent = Agent(self._model, output_type=tool, tools=list(tools), retries=_NO_RETRIES)
            agent.instrument = False
            async with asyncio.timeout(self._timeout_s * max_requests):
                result = await agent.run(
                    message_history=messages, infer_name=False, usage_limits=UsageLimits(request_limit=max_requests)
                )
            self._remember(result.usage)
            return output.model_validate(result.output.model_dump())
        except ProviderError as error:
            raise ProviderError(error.code, where=error.where) from None
        except (TimeoutError, httpx2.TimeoutException, ModelTimeoutError) as error:
            raise ProviderError(_wrapped_code(error) or ProviderErrorCode.TIMEOUT) from None
        except (OSError, httpx2.HTTPError, ModelConnectionError) as error:
            raise ProviderError(_wrapped_code(error) or ProviderErrorCode.NETWORK) from None
        except ModelAPIError as error:
            raise ProviderError(_wrapped_code(error) or ProviderErrorCode.BAD_RESPONSE) from None
        except ValidationError, UnexpectedModelBehavior, UsageLimitExceeded:
            raise ProviderError(ProviderErrorCode.INVALID_OUTPUT) from None

    async def decide(self, request: ProviderRequest) -> LLMAnswer:
        outcome = await self._run(request)
        del request
        if isinstance(outcome, ProviderError):
            raise outcome
        return outcome

    async def aclose(self) -> None:
        await self._http.aclose()


def build_llm_provider(
    config: LLMProviderConfig,
    store: CredentialStore,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
    sensitive_values: Sequence[str] = (),
) -> LlmProvider:
    return LlmProvider(config, store, transport=transport, sensitive_values=sensitive_values)


def image_content(data: bytes, media_type: str) -> object:
    """An image as content the language model can see (lane 22): the one place the model library builds it."""
    return BinaryContent(data=data, media_type=media_type)
