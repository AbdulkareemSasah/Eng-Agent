"""Build configured providers and their redacted run summary (spec 0009 sections 4.1 and 4.8)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import httpx2
from pydantic import JsonValue

from eng_harness.decisions._policy import DecisionSettings
from eng_harness.decisions.interfaces import DecisionProvider, LLMProvider, ProviderError, ProviderInfo
from eng_harness.providers._config import DecisionProviderConfig, LLMProviderConfig, ProvidersConfig
from eng_harness.providers._credentials import CredentialStore
from eng_harness.providers._jev import build_jev_provider
from eng_harness.providers._llm import build_llm_provider

_TIER_DECISION = "decision"
_TIER_LLM = "llm"
_STATUS_ABSENT = "absent"
_STATUS_BUILT = "ok"
_STATUS_FAILED = "failed"
_STATUS_SKIPPED = "skipped_local_only"


@dataclass(frozen=True)
class ProviderBuild:
    """The two cascade providers plus the safe run-header data produced while building them."""

    decision: DecisionProvider | None
    llm: LLMProvider | None
    summary: dict[str, JsonValue]
    warnings: tuple[str, ...]


def _entry(
    config: DecisionProviderConfig | LLMProviderConfig,
    tier: str,
    status: str,
    info: ProviderInfo | None = None,
) -> dict[str, JsonValue]:
    return {
        "name": info.provider if info is not None else config.name,
        "model": info.model if info is not None else config.model,
        "version": info.version if info is not None else config.model_version,
        "is_local": info.is_local if info is not None else config.local,
        "tier": tier,
        "status": status,
    }


def _failure_code(error: Exception) -> str:
    if isinstance(error, ProviderError):
        return error.code.value
    return _STATUS_FAILED


def _build_decision(
    config: DecisionProviderConfig | None,
    settings: DecisionSettings,
    store: CredentialStore,
    summary: dict[str, JsonValue],
    warnings: list[str],
    transport: httpx2.AsyncBaseTransport | None = None,
) -> DecisionProvider | None:
    if config is None:
        summary[_TIER_DECISION] = {
            "name": _TIER_DECISION,
            "model": "",
            "version": "",
            "is_local": True,
            "tier": _TIER_DECISION,
            "status": _STATUS_ABSENT,
        }
        return None
    if settings.local_only and not config.local:
        summary[_TIER_DECISION] = _entry(config, _TIER_DECISION, _STATUS_SKIPPED)
        warnings.append(f"{_TIER_DECISION}: {_STATUS_SKIPPED}")
        return None
    try:
        provider = build_jev_provider(config, store, transport=transport)
    except Exception as error:
        summary[_TIER_DECISION] = _entry(config, _TIER_DECISION, _STATUS_FAILED)
        warnings.append(f"{_TIER_DECISION}: {_failure_code(error)}")
        return None
    summary[_TIER_DECISION] = _entry(config, _TIER_DECISION, _STATUS_BUILT, provider.info)
    return cast(DecisionProvider, provider)


def _build_llm(
    config: LLMProviderConfig | None,
    settings: DecisionSettings,
    store: CredentialStore,
    summary: dict[str, JsonValue],
    warnings: list[str],
    transport: httpx2.AsyncBaseTransport | None = None,
) -> LLMProvider | None:
    if config is None:
        summary[_TIER_LLM] = {
            "name": _TIER_LLM,
            "model": "",
            "version": "",
            "is_local": True,
            "tier": _TIER_LLM,
            "status": _STATUS_ABSENT,
        }
        return None
    if settings.local_only and not config.local:
        summary[_TIER_LLM] = _entry(config, _TIER_LLM, _STATUS_SKIPPED)
        warnings.append(f"{_TIER_LLM}: {_STATUS_SKIPPED}")
        return None
    try:
        provider = build_llm_provider(config, store, transport=transport)
    except Exception as error:
        summary[_TIER_LLM] = _entry(config, _TIER_LLM, _STATUS_FAILED)
        warnings.append(f"{_TIER_LLM}: {_failure_code(error)}")
        return None
    summary[_TIER_LLM] = _entry(config, _TIER_LLM, _STATUS_BUILT, provider.info)
    return cast(LLMProvider, provider)


def build_providers(
    config: ProvidersConfig,
    settings: DecisionSettings,
    store: CredentialStore,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> ProviderBuild:
    """Build configured decision and language-model providers without leaking configuration secrets.

    `transport` reaches both built providers, so a test or a walk can answer their calls offline (lane 22).
    """
    summary: dict[str, JsonValue] = {}
    warnings = [f"{warning.table}: {warning.code}" for warning in config.warnings]
    decision = _build_decision(config.decision, settings, store, summary, warnings, transport)
    llm = _build_llm(config.llm, settings, store, summary, warnings, transport)
    return ProviderBuild(decision=decision, llm=llm, summary=summary, warnings=tuple(warnings))
