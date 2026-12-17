"""The Anthropic provider style in the linked gateway (lane 15, ADR-0010): saved to a tmp workspace's
harness.toml (never the owner's file), read back as ANTHROPIC_COMPATIBLE, and the decision-role note on
/decisions shown only with the linked gateway. The harness reading the file back is the oracle."""

import tomllib
from dataclasses import replace
from pathlib import Path

import pytest
from eng_harness import runs
from nicegui.testing.user_simulation import user_simulation
from pydantic import SecretStr

from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.gateway import ProviderDraft, ProviderKind
from eng_ui.harness_link import LinkedGateway

pytestmark = pytest.mark.anyio

TOML = """
[providers.llm]
name = "model_a"
base_url = "https://llm.example.invalid/v1"
model = "model-a"
model_version = "1"
key_ref = "model_a_key"
request_timeout_ms = 30000
max_output_tokens = 2000
"""


class MemoryStore:
    """A credential store in memory (the real one is the system keyring)."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}

    def get(self, key_ref: str) -> SecretStr | None:
        return SecretStr(self.keys[key_ref]) if key_ref in self.keys else None

    def set(self, key_ref: str, secret: SecretStr) -> None:
        self.keys[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self.keys.pop(key_ref, None) is not None


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    (folder / "harness.toml").write_text(TOML, encoding="utf-8")
    return folder


@pytest.fixture
def gw(root: Path) -> LinkedGateway:
    return LinkedGateway({"ENG_WORKSPACE": str(root)}, credentials=MemoryStore())


def _raw_llm(root: Path) -> dict[str, object]:
    data = tomllib.loads((root / "harness.toml").read_text(encoding="utf-8"))
    providers = data.get("providers")
    llm = providers.get("llm") if isinstance(providers, dict) else None
    return dict(llm) if isinstance(llm, dict) else {}


def _draft(name: str, kind: ProviderKind) -> ProviderDraft:
    return ProviderDraft(
        name=name,
        kind=kind,
        base_url="https://llm.example.invalid/v1",
        model="model-a",
        model_version="1",
        request_timeout_ms=20000,
        max_output_tokens=1000,
    )


def test_an_anthropic_provider_is_saved_and_read_back(gw: LinkedGateway, root: Path) -> None:
    gw.save_provider(_draft("model_a", ProviderKind.ANTHROPIC_COMPATIBLE), new=False)
    assert _raw_llm(root)["style"] == "anthropic"
    config = runs.load_providers(runs.production_services(), runs.load_config(root / "harness.toml"))
    assert config.llm is not None
    assert config.llm.style == "anthropic"
    assert [p.kind for p in gw.providers() if p.name == "model_a"] == [ProviderKind.ANTHROPIC_COMPATIBLE]


def test_a_new_anthropic_decision_provider_is_saved(gw: LinkedGateway, root: Path) -> None:
    draft = ProviderDraft(
        name="decider",
        kind=ProviderKind.ANTHROPIC_COMPATIBLE,
        base_url="https://dec.example.invalid/v1",
        model="model-d",
        model_version="1",
        request_timeout_ms=20000,
    )
    gw.save_provider(draft, new=True)
    config = runs.load_providers(runs.production_services(), runs.load_config(root / "harness.toml"))
    assert config.decision is not None
    assert config.decision.style == "anthropic"
    assert [p.kind for p in gw.providers() if p.name == "decider"] == [ProviderKind.ANTHROPIC_COMPATIBLE]


def test_openai_edit_leaves_an_absent_style_absent(gw: LinkedGateway, root: Path) -> None:
    gw.save_provider(_draft("model_a", ProviderKind.OPENAI_COMPATIBLE), new=False)
    assert "style" not in _raw_llm(root)


def test_openai_edit_rewrites_an_existing_style(gw: LinkedGateway, root: Path) -> None:
    gw.save_provider(_draft("model_a", ProviderKind.ANTHROPIC_COMPATIBLE), new=False)
    assert _raw_llm(root)["style"] == "anthropic"
    gw.save_provider(_draft("model_a", ProviderKind.OPENAI_COMPATIBLE), new=False)
    assert _raw_llm(root)["style"] == "openai"
    assert [p.kind for p in gw.providers() if p.name == "model_a"] == [ProviderKind.OPENAI_COMPATIBLE]


def test_the_decision_wire_follows_the_chosen_provider_style(gw: LinkedGateway) -> None:
    """Built for the OpenAI-compatible style only: none chosen, or an Anthropic decision provider, is not built."""
    assert gw.decisions().decision_provider == ""
    assert gw.capabilities().decision_wire_built is False
    draft = ProviderDraft(
        name="decider",
        kind=ProviderKind.OPENAI_COMPATIBLE,
        base_url="https://dec.example.invalid/v1",
        model="model-d",
        model_version="1",
        request_timeout_ms=20000,
    )
    gw.save_provider(draft, new=True)
    assert gw.decisions().decision_provider == "decider"
    assert gw.capabilities().decision_wire_built is True
    gw.save_provider(replace(draft, kind=ProviderKind.ANTHROPIC_COMPATIBLE), new=False)
    assert gw.capabilities().decision_wire_built is False


async def test_decisions_screen_has_one_decision_status_line(gw: LinkedGateway) -> None:
    """The page says how the decision model answers in lane 22's one status line, not in a second note."""
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en", demo=False))) as user:
        await user.open("/decisions")
        await user.should_not_see("the chosen decision provider does not speak it")
        await user.should_not_see("whatever the provider style")
