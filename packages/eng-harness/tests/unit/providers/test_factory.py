"""Provider construction and health-check wiring (spec 0009 AC28 to AC30, AC47)."""

from __future__ import annotations

import importlib
import json
from collections.abc import Mapping
from types import ModuleType
from typing import Protocol, cast

import pytest
from pydantic import JsonValue, SecretStr

from eng_harness.decisions._policy import DecisionSettings
from eng_harness.decisions.interfaces import ChoiceAnswer, DecisionProvider, LLMAnswer, LLMProvider, ProviderInfo
from eng_harness.providers import DecisionProviderConfig, LLMProviderConfig, ProvidersConfig
from eng_harness.providers._credentials import CredentialStore


class _Store:
    def get(self, key_ref: str) -> SecretStr | None:
        return None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        return None

    def delete(self, key_ref: str) -> bool:
        return False


class _DecisionStub:
    def __init__(self, info: ProviderInfo) -> None:
        self.info = info
        self.requests: list[object] = []

    async def choose(self, request: object) -> ChoiceAnswer:
        self.requests.append(request)
        return ChoiceAnswer(choice="one", confidence=1.0)


class _LlmStub:
    def __init__(self, info: ProviderInfo) -> None:
        self.info = info
        self.requests: list[object] = []

    async def decide(self, request: object) -> LLMAnswer:
        self.requests.append(request)
        raise AssertionError("the check should use the decision provider in this fixture")


class _CheckResult:
    def __init__(self, decision: _DecisionStub, llm: _LlmStub) -> None:
        self.decision = decision
        self.llm = llm


class _ProviderBuild(Protocol):
    decision: DecisionProvider | None
    llm: LLMProvider | None
    summary: Mapping[str, JsonValue]
    warnings: tuple[str, ...]


class _Factory(Protocol):
    def build_providers(
        self, config: ProvidersConfig, settings: DecisionSettings, store: CredentialStore
    ) -> _ProviderBuild: ...


def _factory() -> ModuleType:
    name = "eng_harness.providers._factory"
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        if error.name == name:
            pytest.fail(f"T7 provider factory feature is missing: {name}", pytrace=False)
        raise


def _build(
    factory: ModuleType, config: ProvidersConfig, settings: DecisionSettings, store: CredentialStore
) -> _ProviderBuild:
    build = getattr(factory, "build_providers", None)
    assert callable(build), "T7 provider factory builder is missing"
    return cast(_Factory, factory).build_providers(config, settings, store)


def _remote_decision() -> DecisionProviderConfig:
    return DecisionProviderConfig(
        name="remote-decision",
        backend="openrouter",
        base_url="https://provider.example/v1",
        model="vendor/model",
        model_version="model-version",
        key_ref="decision-key",
        request_timeout_ms=1500,
    )


def _local_decision() -> DecisionProviderConfig:
    return DecisionProviderConfig(
        name="local-decision",
        backend="openrouter",
        base_url="http://127.0.0.1:11434/v1",
        model="local/model",
        model_version="local-version",
        local=True,
        request_timeout_ms=1500,
    )


def _remote_llm() -> LLMProviderConfig:
    return LLMProviderConfig(
        name="remote-llm",
        base_url="https://provider.example/v1",
        model="vendor/llm",
        model_version="llm-version",
        key_ref="llm-key",
        request_timeout_ms=20000,
        max_output_tokens=128,
    )


def _local_llm() -> LLMProviderConfig:
    return LLMProviderConfig(
        name="local-llm",
        base_url="http://127.0.0.1:11434/v1",
        model="local/llm",
        model_version="local-version",
        local=True,
        request_timeout_ms=20000,
        max_output_tokens=128,
    )


def test_local_only_builds_nothing_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC28: local_only skips remote construction and credential reads, but builds local providers."""
    factory = _factory()
    store = _Store()
    built: list[str] = []

    def build_decision(*args: object, **kwargs: object) -> _DecisionStub:
        built.append("decision")
        return _DecisionStub(
            ProviderInfo(
                provider="local-decision",
                model="local/model",
                version="local-version",
                is_local=True,
                supports_batch=True,
            )
        )

    def build_llm(*args: object, **kwargs: object) -> _LlmStub:
        built.append("llm")
        return _LlmStub(
            ProviderInfo(
                provider="local-llm", model="local/llm", version="local-version", is_local=True, supports_batch=False
            )
        )

    monkeypatch.setattr(factory, "build_jev_provider", build_decision, raising=False)
    monkeypatch.setattr(factory, "build_llm_provider", build_llm, raising=False)

    result = _build(
        factory,
        ProvidersConfig(decision=_remote_decision(), llm=_local_llm()),
        DecisionSettings(local_only=True),
        store,
    )

    assert built == ["llm"]
    assert result.decision is None
    assert result.llm is not None
    assert "skipped_local_only" in json.dumps(result.summary)


def test_summary_has_no_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC29: the run summary contains provider identity/status fields but no endpoint or credential material."""
    factory = _factory()
    monkeypatch.setattr(
        factory,
        "build_jev_provider",
        lambda *args: _DecisionStub(
            ProviderInfo(
                provider="remote-decision",
                model="vendor/model",
                version="model-version",
                is_local=False,
                supports_batch=True,
            )
        ),
        raising=False,
    )
    monkeypatch.setattr(
        factory,
        "build_llm_provider",
        lambda *args: _LlmStub(
            ProviderInfo(
                provider="remote-llm", model="vendor/llm", version="llm-version", is_local=False, supports_batch=False
            )
        ),
        raising=False,
    )

    summary = _build(
        factory,
        ProvidersConfig(decision=_remote_decision(), llm=_remote_llm()),
        DecisionSettings(),
        _Store(),
    ).summary
    rendered = json.dumps(summary, sort_keys=True)

    assert "remote-decision" in rendered
    assert "remote-llm" in rendered
    assert "vendor/model" in rendered
    assert "model-version" in rendered
    for forbidden in ("provider.example", "decision-key", "llm-key", "key_ref", "Authorization", "header"):
        assert forbidden not in rendered


def test_absent_provider_is_phase1_behavior(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC30: absent or failed providers become None and remain visible in summary/warnings."""
    factory = _factory()
    absent = _build(factory, ProvidersConfig(), DecisionSettings(), _Store())
    assert absent.decision is None
    assert absent.llm is None

    def fail(*args: object, **kwargs: object) -> DecisionProvider:
        raise RuntimeError("synthetic provider failure")

    monkeypatch.setattr(factory, "build_jev_provider", fail, raising=False)
    failed = _build(factory, ProvidersConfig(decision=_remote_decision()), DecisionSettings(), _Store())
    assert failed.decision is None
    assert "decision" in json.dumps(failed.summary)
    assert any("decision" in warning for warning in failed.warnings)


def test_check_command_makes_one_call_per_provider(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """AC47: check makes one synthetic call per built provider and emits only safe status lines."""
    factory = _factory()
    providers_cli = importlib.import_module("eng_harness.providers.__main__")
    decision = _DecisionStub(
        ProviderInfo(provider="decision", model="model", version="version", is_local=True, supports_batch=True)
    )
    llm = _LlmStub(ProviderInfo(provider="llm", model="model", version="version", is_local=True, supports_batch=False))
    config = ProvidersConfig(decision=_local_decision(), llm=_local_llm())
    result = _CheckResult(decision, llm)

    monkeypatch.setattr(providers_cli, "_load_providers", lambda config_path: config, raising=False)
    monkeypatch.setattr(providers_cli, "build_store", lambda: _Store(), raising=False)
    monkeypatch.setattr(providers_cli, "build_providers", lambda *args: result, raising=False)
    monkeypatch.setattr(factory, "build_jev_provider", lambda *args: decision, raising=False)
    monkeypatch.setattr(factory, "build_llm_provider", lambda *args: llm, raising=False)

    assert providers_cli.main(["check"]) == 0
    output = capsys.readouterr().out
    assert len(decision.requests) == 1
    assert len(llm.requests) == 1
    assert output.splitlines() == ["decision ok", "llm ok"]
    assert all(value not in output for value in ("provider.example", "key_ref", "Authorization"))


def test_a_given_transport_reaches_both_built_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lane 22: tests and walks pass one transport, so neither provider reaches the network."""
    factory = _factory()
    seen: list[object] = []
    info = ProviderInfo(provider="p", model="m", version="v", is_local=True, supports_batch=False)

    def build_decision(*args: object, transport: object = None, **kwargs: object) -> _DecisionStub:
        seen.append(transport)
        return _DecisionStub(info)

    def build_llm(*args: object, transport: object = None, **kwargs: object) -> _LlmStub:
        seen.append(transport)
        return _LlmStub(info)

    monkeypatch.setattr(factory, "build_jev_provider", build_decision)
    monkeypatch.setattr(factory, "build_llm_provider", build_llm)
    marker = object()
    factory.build_providers(
        ProvidersConfig(decision=_local_decision(), llm=_local_llm()), DecisionSettings(), _Store(), transport=marker
    )
    assert seen == [marker, marker]
