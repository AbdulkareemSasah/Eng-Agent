"""Providers in the linked app (decided for v1): a new provider takes a free role, a provider moves between roles,
and the key lives only in the credential store. Everything is read back from harness.toml as the harness reads it."""

from dataclasses import replace
from pathlib import Path

import pytest
from eng_harness import runs
from eng_harness.providers import ProvidersConfig
from eng_harness.testing import write_kit_config
from pydantic import SecretStr

from eng_ui.gateway import GatewayError, ProviderDraft, ProviderKind, ProviderRole
from eng_ui.harness_link import LinkedGateway


class _Keys:
    """A credential store in memory (the real one is the system keyring)."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}

    def get(self, key_ref: str) -> SecretStr | None:
        return SecretStr(self.keys[key_ref]) if key_ref in self.keys else None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        self.keys[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self.keys.pop(key_ref, None) is not None


def _gateway(tmp_path: Path) -> tuple[LinkedGateway, Path, _Keys]:
    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    keys = _Keys()
    return LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=keys), root, keys


def _providers(root: Path) -> ProvidersConfig:
    return runs.load_providers(runs.production_services(), runs.load_config(root / "harness.toml"))


LLM = ProviderDraft(
    name="writer",
    kind=ProviderKind.OPENAI_COMPATIBLE,
    base_url="https://llm.example.invalid/v1",
    model="model-a",
    model_version="1",
    request_timeout_ms=30000,
    max_output_tokens=2000,
)
DECIDER = ProviderDraft(
    name="decider",
    kind=ProviderKind.OPENAI_COMPATIBLE,
    base_url="http://127.0.0.1:8080/v1",
    model="model-d",
    model_version="1",
    request_timeout_ms=10000,
    local=True,
)


def test_a_new_provider_takes_its_free_role_and_its_key_goes_to_the_store(tmp_path: Path) -> None:
    gw, root, keys = _gateway(tmp_path)
    gw.save_provider(LLM, new=True)
    gw.save_provider(DECIDER, new=True)
    config = _providers(root)
    assert config.llm is not None
    assert config.llm.name == "writer"
    assert config.llm.max_output_tokens == 2000
    assert config.llm.key_ref == "writer"
    assert config.decision is not None
    assert config.decision.name == "decider"
    assert config.decision.local is True
    assert config.decision.key_ref is None

    gw.set_key("writer", "secret-for-test")
    assert keys.keys == {"writer": "secret-for-test"}
    assert "secret-for-test" not in (root / "harness.toml").read_text(encoding="utf-8")
    assert {p.name: p.key_stored for p in gw.providers()}["writer"] is True


def test_a_taken_role_and_a_repeated_name_are_refused(tmp_path: Path) -> None:
    gw, _, _ = _gateway(tmp_path)
    gw.save_provider(LLM, new=True)
    with pytest.raises(GatewayError, match="exists already"):
        gw.save_provider(LLM, new=True)
    other = replace(LLM, name="second")
    with pytest.raises(GatewayError, match="one language model provider"):
        gw.save_provider(other, new=True)
    no_timeout = replace(DECIDER, request_timeout_ms=None)
    with pytest.raises(GatewayError, match="request timeout"):
        gw.save_provider(no_timeout, new=True)


def test_a_provider_moves_to_a_free_role(tmp_path: Path) -> None:
    gw, root, _ = _gateway(tmp_path)
    gw.save_provider(LLM, new=True)
    gw.assign_role(ProviderRole.LLM, "writer")  # it holds it already: nothing changes
    gw.assign_role(ProviderRole.DECISION, "writer")
    config = _providers(root)
    assert config.llm is None
    assert config.decision is not None
    assert config.decision.name == "writer"
    with pytest.raises(GatewayError, match="one decision model provider"):
        gw.save_provider(DECIDER, new=True)  # no token limit, so it would be the decision model, now taken


def test_moving_into_a_taken_role_or_without_a_token_limit_is_refused(tmp_path: Path) -> None:
    gw, root, _ = _gateway(tmp_path)
    gw.save_provider(LLM, new=True)
    gw.save_provider(DECIDER, new=True)
    with pytest.raises(GatewayError, match="holds that role"):
        gw.assign_role(ProviderRole.LLM, "decider")
    gw.remove_provider("writer")
    with pytest.raises(GatewayError, match="output token limit"):
        gw.assign_role(ProviderRole.LLM, "decider")
    config = _providers(root)
    assert config.decision is not None
    assert config.decision.name == "decider"


def test_the_anthropic_style_is_saved_with_its_style(tmp_path: Path) -> None:
    gw, root, _ = _gateway(tmp_path)
    anthropic = replace(LLM, kind=ProviderKind.ANTHROPIC_COMPATIBLE)
    gw.save_provider(anthropic, new=True)
    config = _providers(root)
    assert config.llm is not None
    assert config.llm.style == "anthropic"
    assert [p.kind for p in gw.providers() if p.name == "writer"] == [ProviderKind.ANTHROPIC_COMPATIBLE]
