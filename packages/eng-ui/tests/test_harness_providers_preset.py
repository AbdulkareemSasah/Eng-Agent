"""Lane 18 P1 end to end over fake transports: a preset key is stored, tested, its models listed, one picked
with a level and saved as `[providers.llm]`, and the conversation (`runs.propose_run_setup`) then replies over
the fake Anthropic transport with that model and effort. No real key, no network, no real model id."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from eng_harness import providers as eng_providers
from eng_harness import runs
from eng_harness.providers._llm import build_llm_provider
from eng_harness.testing import write_kit_config
from nicegui.testing.user import User
from nicegui.testing.user_simulation import user_simulation
from pydantic import SecretStr

from eng_ui.app import build_root
from eng_ui.context import UiContext
from eng_ui.gateway import ConnState, ProviderDraft, ProviderKind, ProviderRefusedError
from eng_ui.harness_link import LinkedGateway

pytestmark = pytest.mark.anyio

KEY = "synthetic-credential-marker"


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


class _FakeAnthropic:
    """The listing endpoint and the Messages API over one handler; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.method == "GET":
            assert request.headers["x-api-key"] == KEY
            return httpx2.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "fake-a",
                            "display_name": "Fake A",
                            "created_at": "2026-01-01",
                            "lifecycle": "active",
                            "max_tokens": 64000,
                            "capabilities": {
                                "effort": {
                                    "low": {"supported": True},
                                    "medium": {"supported": False},
                                    "high": {"supported": True},
                                }
                            },
                        },
                        {
                            "id": "fake-b",
                            "display_name": "Fake B",
                            "created_at": "2026-02-01",
                            "lifecycle": "active",
                            "max_tokens": 32000,
                            "capabilities": {"effort": {"high": {"supported": True}}},
                        },
                    ],
                    "first_id": "fake-a",
                    "last_id": "fake-b",
                    "has_more": False,
                },
            )
        body = json.loads(request.content)
        tool = body["tools"][0]
        return httpx2.Response(
            200,
            json={
                "id": "synthetic-message",
                "type": "message",
                "role": "assistant",
                "model": "fake-a",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "synthetic-call",
                        "name": tool["name"],
                        "input": {
                            "understood": "Design the footings (fake reply)",
                            "workflow": "",
                            "model_file": "",
                            "questions": [],
                        },
                    }
                ],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 3, "output_tokens": 2},
            },
        )

    def listing_calls(self) -> int:
        return sum(1 for r in self.requests if r.method == "GET")

    def message_bodies(self) -> list[dict[str, object]]:
        return [json.loads(r.content) for r in self.requests if r.method == "POST"]


def _gateway(tmp_path: Path) -> tuple[LinkedGateway, Path, _Keys, _FakeAnthropic]:
    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    keys = _Keys()
    fake = _FakeAnthropic()
    gateway = LinkedGateway(
        {"ENG_WORKSPACE": str(root)},
        credentials=keys,
        provider_transport=httpx2.MockTransport(fake),
    )
    return gateway, root, keys, fake


async def _settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0.01)


def _set(user: User, marker: str, value: object) -> None:
    from nicegui.elements.mixins.value_element import ValueElement

    element = user.find(marker=marker).elements.pop()
    assert isinstance(element, ValueElement)
    element.value = value


def test_pasted_key_to_conversation_reply_over_fake_anthropic_transport(tmp_path: Path) -> None:
    gw, root, keys, fake = _gateway(tmp_path)

    presets = gw.provider_presets()
    assert [p.name for p in presets][:2] == ["anthropic", "openai"]
    anthropic_preset = presets[0]
    assert anthropic_preset.style == "anthropic"
    assert anthropic_preset.levels_reported is True

    gw.set_key("anthropic", KEY)
    assert keys.keys == {"anthropic": KEY}

    tested = gw.test_provider("anthropic")
    assert tested.state is ConnState.CONNECTED
    assert fake.listing_calls() == 1

    models = gw.list_provider_models("anthropic")  # cached from the test's listing
    assert fake.listing_calls() == 1
    assert [m.id for m in models] == ["fake-a", "fake-b"]
    picked = models[0]
    assert picked.levels == ("low", "high")
    assert picked.levels_reported is True
    assert picked.recommended is False

    refreshed = gw.list_provider_models("anthropic", refresh=True)
    assert fake.listing_calls() == 2
    assert [m.id for m in refreshed] == ["fake-a", "fake-b"]

    gw.save_provider(
        ProviderDraft(
            name="anthropic",
            kind=ProviderKind.ANTHROPIC_COMPATIBLE,
            base_url=anthropic_preset.base_url,
            model=picked.id,
            model_version=picked.id[:40],
            request_timeout_ms=anthropic_preset.request_timeout_ms,
            max_output_tokens=picked.max_output_tokens,
            reasoning_effort="high",
        ),
        new=True,
    )
    assert KEY not in (root / "harness.toml").read_text(encoding="utf-8")

    services = runs.production_services()
    config = runs.load_config(root / "harness.toml")
    providers_config = runs.load_providers(services, config)
    llm = providers_config.llm
    assert llm is not None
    assert (llm.style, llm.model, llm.model_version) == ("anthropic", "fake-a", "fake-a")
    assert llm.reasoning_effort == "high"
    assert llm.max_output_tokens == 64000
    assert llm.key_ref == "anthropic"
    assert [p.reasoning_effort for p in gw.providers()] == ["high"]

    workspace = runs.open_workspace({"ENG_WORKSPACE": str(root)})
    proposal = runs.propose_run_setup(
        services,
        config,
        workspace,
        "design the footings please",
        {},
        model=lambda: build_llm_provider(llm, keys, transport=httpx2.MockTransport(fake)),
    )
    assert proposal.by_model is True
    assert proposal.understood == "Design the footings (fake reply)"
    (body,) = fake.message_bodies()
    assert body["model"] == "fake-a"
    assert body["thinking"] == {"type": "adaptive"}
    assert body["output_config"] == {"effort": "high"}
    message_request = next(r for r in fake.requests if r.method == "POST")
    assert message_request.headers["x-api-key"] == KEY


async def test_providers_new_preset_flow_on_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gw, root, keys, _fake = _gateway(tmp_path)
    checked: list[str] = []

    def check_providers(build: object) -> list[SimpleNamespace]:
        # the harness builds a saved provider with no transport to swap, so its one check is answered here
        checked.append("llm")
        return [SimpleNamespace(tier="llm", passed=True, status="ok")]

    monkeypatch.setattr(eng_providers, "check_providers", check_providers)
    services = runs.production_services()
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="en", demo=False))) as user:
        await user.open("/providers/new")
        await user.should_see(marker="provider-preset")
        await user.should_see(marker="provider-name")  # Custom is the starting form
        _set(user, "provider-preset", "anthropic")
        await _settle()
        await user.should_see(marker="preset-key")
        _set(user, "preset-key", KEY)
        user.find(marker="preset-test").click()
        await _settle()
        await user.should_see(marker="preset-model")
        await user.should_see("reported by the provider")
        _set(user, "preset-model", "fake-a")
        await _settle()
        await user.should_see(marker="preset-level")
        _set(user, "preset-level", "high")
        await _settle()
        user.find(marker="preset-save").click()
        await _settle()
        await user.should_see(marker="provider-test", retries=100)  # landed on the saved provider's page (tested first)

    config = runs.load_providers(services, runs.load_config(root / "harness.toml"))
    assert config.llm is not None
    assert config.llm.name == "anthropic"
    assert config.llm.model == "fake-a"
    assert config.llm.reasoning_effort == "high"
    assert config.llm.model_version == "fake-a"  # the id: the list gives no version, and a date is not one
    assert keys.keys == {"anthropic": KEY}
    (saved,) = gw.providers()
    assert saved.state is ConnState.CONNECTED, (
        saved.error
    )  # tested once on save, so its page does not open "not checked"
    assert saved.checked_at is not None
    assert checked == ["llm"]


def _gateway_401(tmp_path: Path) -> LinkedGateway:
    root = tmp_path / "ws401"
    root.mkdir()
    write_kit_config(root)

    def refuse(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, text="refused")

    return LinkedGateway(
        {"ENG_WORKSPACE": str(root)},
        credentials=_Keys(),
        provider_transport=httpx2.MockTransport(refuse),
    )


def test_a_refused_listing_raises_provider_refused_with_the_auth_code(tmp_path: Path) -> None:
    gw = _gateway_401(tmp_path)
    gw.set_key("anthropic", KEY)
    with pytest.raises(ProviderRefusedError) as info:
        gw.list_provider_models("anthropic")
    assert info.value.code == "auth"
    assert "the provider did not list its models (auth)" in str(info.value)  # plain English for logs


async def test_providers_preset_test_refusal_shows_what_to_do_in_arabic(tmp_path: Path) -> None:
    gw = _gateway_401(tmp_path)
    root = tmp_path / "ws401"
    async with user_simulation(root=build_root(UiContext(gateway=gw, lang="ar", demo=False))) as user:
        await user.open("/providers/new")
        await user.should_see(marker="provider-preset")
        _set(user, "provider-preset", "anthropic")
        await _settle()
        _set(user, "preset-key", KEY)
        user.find(marker="preset-test").click()
        await _settle()
        await user.should_see("رُفض المفتاح")
        await user.should_see("تحقق من المفتاح والصقه من جديد ثم اضغط «اختبار»")
        await user.should_not_see("the provider did not list its models", retries=1)
    assert root.is_dir()
