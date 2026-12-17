"""Ready-made model providers and their model listing (lane 18 P1; facts in eng-ui `docs/provider-apis.md`).

A preset is software settings only: style, base URL, how the key authenticates, the request timeout and where the
provider's own model-listing endpoint is. The key itself is never here: `list_models` takes it as a value, adds it
to the one listing request by the preset's own auth form, and never logs it. No model id lives here: the list is
whatever the endpoint answers, and nothing is preselected unless the endpoint marks a model recommended.

Units: timeouts in milliseconds. Errors: a listing refusal or an unreachable endpoint is a `ProviderError` carrying
only a fixed code (no remote text beyond what `_http._classify` already reduces to a code).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

import httpx2
from pydantic import JsonValue, SecretStr

from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode
from eng_harness.providers._config import DecisionProviderConfig, LLMProviderConfig
from eng_harness.providers._http import _classify

type ProviderConfigLike = DecisionProviderConfig | LLMProviderConfig
type Source = "ProviderPreset" | ProviderConfigLike

_ANTHROPIC_VERSION = "2023-06-01"  # the version header the Messages API expects; the SDK sends one too
_MAX_PAGES = 100
_PAGE_LIMIT = 100
_ANTHROPIC_LEVEL_ORDER = ("low", "medium", "high", "xhigh", "max")
_OPENROUTER_ALL_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class ProviderPreset:
    """One ready-made provider: everything prefilled except the key and the model choice."""

    name: str  # the provider section name it saves under (also its credential-store key_ref)
    display_name: str
    style: Literal["openai", "anthropic"]
    base_url: str
    auth: Literal["bearer", "x-api-key"]  # how the key authenticates
    request_timeout_ms: int  # unit: ms
    listing_path: str  # relative to base_url
    levels_reported: bool  # whether the listing reports reasoning levels per model
    documented_levels: tuple[str, ...] = ()  # the provider's documented levels, where none are reported


@dataclass(frozen=True)
class ModelOption:
    """One model the listing endpoint reported: its id, the levels it may be asked for, and nothing invented."""

    id: str
    display_name: str
    created: str  # as reported (an ISO date or the epoch number as text); "" when none is reported
    levels: tuple[str, ...]
    levels_reported: bool
    max_output_tokens: int | None = None
    recommended: bool = False  # only when the endpoint itself marks the model


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        "anthropic",
        "Anthropic",
        "anthropic",
        "https://api.anthropic.com",
        "x-api-key",
        20000,
        "v1/models",
        True,
    ),
    ProviderPreset(
        "openai",
        "OpenAI",
        "openai",
        "https://api.openai.com/v1",
        "bearer",
        20000,
        "models",
        False,
        ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
    ),
    ProviderPreset(
        "openrouter",
        "OpenRouter",
        "openai",
        "https://openrouter.ai/api/v1",
        "bearer",
        20000,
        "models/user",
        True,
    ),
    ProviderPreset(
        "deepseek",
        "DeepSeek",
        "openai",
        "https://api.deepseek.com",
        "bearer",
        20000,
        "models",
        True,
        ("low", "high", "max"),
    ),
    ProviderPreset(
        "gemini",
        "Google Gemini",
        "openai",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "bearer",
        20000,
        "models",
        False,
        ("minimal", "low", "medium", "high", "xhigh"),
    ),
    ProviderPreset(
        "xai",
        "xAI",
        "openai",
        "https://api.x.ai/v1",
        "bearer",
        20000,
        "models",
        False,
        ("none", "low", "medium", "high", "xhigh"),
    ),
    ProviderPreset(
        "mistral",
        "Mistral",
        "openai",
        "https://api.mistral.ai/v1",
        "bearer",
        20000,
        "models",
        False,
        ("none", "low", "medium", "high"),
    ),
    ProviderPreset(
        "groq",
        "Groq",
        "openai",
        "https://api.groq.com/openai/v1",
        "bearer",
        20000,
        "models",
        False,
        ("none", "default", "minimal", "low", "medium", "high", "xhigh", "max"),
    ),
)


_BY_NAME: dict[str, ProviderPreset] = {preset.name: preset for preset in PROVIDER_PRESETS}


def provider_preset(name: str) -> ProviderPreset | None:
    """The preset called `name`, or None when no ready-made provider has that name."""
    return _BY_NAME.get(name)


def _resolve(source: Source) -> ProviderPreset:
    if isinstance(source, ProviderPreset):
        return source
    preset = provider_preset(source.name)
    if preset is not None and preset.style == source.style and preset.base_url == source.base_url:
        return preset
    if source.name == "openrouter" or urlsplit(source.base_url).hostname == "openrouter.ai":
        preset = _BY_NAME["openrouter"]
        return ProviderPreset(
            preset.name,
            preset.display_name,
            source.style,
            source.base_url,
            preset.auth,
            source.request_timeout_ms,
            preset.listing_path,
            True,
        )
    if source.style == "anthropic":
        return ProviderPreset(
            source.name,
            source.name,
            "anthropic",
            source.base_url,
            "x-api-key",
            source.request_timeout_ms,
            "v1/models",
            True,
        )
    known = provider_preset(source.name)
    if known is not None and known.style == "openai":
        return ProviderPreset(
            known.name,
            known.display_name,
            "openai",
            source.base_url,
            "bearer",
            source.request_timeout_ms,
            known.listing_path,
            known.levels_reported,
            known.documented_levels,
        )
    openai = _BY_NAME["openai"]
    return ProviderPreset(
        source.name,
        source.name,
        "openai",
        source.base_url,
        "bearer",
        source.request_timeout_ms,
        "models",
        False,
        openai.documented_levels,
    )


def _levels_of(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, Mapping):
        for key in ("level", "id", "name", "value"):
            inner = value.get(key)
            if isinstance(inner, str) and inner:
                return (inner,)
        return ()
    if isinstance(value, (list, tuple)):
        levels: list[str] = []
        for item in value:
            levels.extend(_levels_of(item))
        return tuple(levels)
    return ()


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _recommended(item: Mapping[str, JsonValue]) -> bool:
    return item.get("recommended") is True or item.get("is_recommended") is True


def _anthropic_levels(item: Mapping[str, JsonValue]) -> tuple[str, ...]:
    capabilities = item.get("capabilities")
    if not isinstance(capabilities, Mapping):
        return ()
    effort = capabilities.get("effort")
    if not isinstance(effort, Mapping):
        return ()
    levels: list[str] = []
    for level in _ANTHROPIC_LEVEL_ORDER:
        entry = effort.get(level)
        if entry is True or (isinstance(entry, Mapping) and entry.get("supported") is True):
            levels.append(level)
    return tuple(levels)


def _openrouter_levels(item: Mapping[str, JsonValue]) -> tuple[str, ...] | None:
    reasoning = item.get("reasoning")
    if not isinstance(reasoning, Mapping) or "supported_efforts" not in reasoning:
        return None
    efforts = reasoning.get("supported_efforts")
    if efforts is None:  # null means every gateway value is accepted
        return _OPENROUTER_ALL_LEVELS
    return _levels_of(efforts)


def _deepseek_levels(item: Mapping[str, JsonValue]) -> tuple[str, ...] | None:
    effort = item.get("effort")
    if not isinstance(effort, Mapping) or "supported_levels" not in effort:
        return None
    return _levels_of(effort.get("supported_levels"))


def _option(preset: ProviderPreset, item: Mapping[str, JsonValue]) -> ModelOption | None:
    raw_id = item.get("id")
    if not isinstance(raw_id, str) or not raw_id:
        return None
    name = item.get("display_name") or item.get("name")
    display_name = name if isinstance(name, str) and name else raw_id
    created_raw = item.get("created_at") or item.get("created") or ""
    created = created_raw if isinstance(created_raw, str) else str(created_raw) if created_raw else ""
    max_output = _int_or_none(item.get("max_output_tokens")) or _int_or_none(item.get("max_tokens"))
    recommended = _recommended(item)
    if preset.name == "anthropic" or preset.style == "anthropic":
        lifecycle = item.get("lifecycle")
        if isinstance(lifecycle, str) and lifecycle != "active":
            return None
        return ModelOption(raw_id, display_name, created, _anthropic_levels(item), True, max_output, recommended)
    if preset.name == "openrouter":
        levels = _openrouter_levels(item)
        if levels is None:
            return ModelOption(raw_id, display_name, created, (), False, max_output, recommended)
        return ModelOption(raw_id, display_name, created, levels, True, max_output, recommended)
    if preset.name == "deepseek":
        levels = _deepseek_levels(item)
        if levels is None:
            return ModelOption(raw_id, display_name, created, preset.documented_levels, False, max_output, recommended)
        return ModelOption(raw_id, display_name, created, levels, True, max_output, recommended)
    return ModelOption(raw_id, display_name, created, preset.documented_levels, False, max_output, recommended)


def _key_text(key: str | SecretStr) -> str:
    return key.get_secret_value() if isinstance(key, SecretStr) else key


async def _get_page(
    client: httpx2.AsyncClient, preset: ProviderPreset, key: str, params: Mapping[str, str]
) -> dict[str, JsonValue]:
    headers = {"Accept": "application/json"}
    if preset.auth == "x-api-key":
        headers["x-api-key"] = key
        headers["anthropic-version"] = _ANTHROPIC_VERSION
    elif key:
        headers["Authorization"] = f"Bearer {key}"
    code: ProviderErrorCode | None = None
    data: dict[str, JsonValue] | None = None
    try:
        response = await client.get(preset.listing_path, params=dict(params), headers=headers)
    except TimeoutError, httpx2.TimeoutException:
        code = ProviderErrorCode.TIMEOUT
    except httpx2.HTTPError, OSError:
        code = ProviderErrorCode.NETWORK
    else:
        code, data = _classify(response)
    if code is not None or data is None:
        raise ProviderError(code or ProviderErrorCode.BAD_RESPONSE)
    return data


async def list_models(
    preset_or_config: Source, key: str | SecretStr, *, client: httpx2.AsyncClient
) -> tuple[ModelOption, ...]:
    """The models `key` may use, from the provider's own listing endpoint, through `client` (never logged).

    Args:
        preset_or_config: a ready-made preset, or a validated provider config (its style and base URL then say
            where the listing is).
        key: the provider key, from the credential store; it authenticates this one listing by the preset's
            auth form and is held nowhere else.
        client: the shared HTTP client to send through (its base URL is the provider's; a fake transport in tests).

    Raises:
        ProviderError: `AUTH`, `RATE_LIMITED`, `HTTP_STATUS`, `BAD_RESPONSE`, `TIMEOUT` or `NETWORK` — a code in
            words for the caller, never a remote text and never a crash.
    """
    preset = _resolve(preset_or_config)
    secret = _key_text(key)
    options: list[ModelOption] = []
    params: dict[str, str] = {"limit": str(_PAGE_LIMIT)} if preset.style == "anthropic" else {}
    for _ in range(_MAX_PAGES):
        page = await _get_page(client, preset, secret, params)
        items = page.get("data")
        if not isinstance(items, list):
            raise ProviderError(ProviderErrorCode.BAD_RESPONSE)
        for item in items:
            if isinstance(item, Mapping):
                option = _option(preset, item)
                if option is not None:
                    options.append(option)
        if preset.style != "anthropic" or page.get("has_more") is not True:
            break
        last_id = page.get("last_id")
        if not isinstance(last_id, str) or not last_id:
            break
        params = {"limit": str(_PAGE_LIMIT), "after_id": last_id}
    return tuple(options)
