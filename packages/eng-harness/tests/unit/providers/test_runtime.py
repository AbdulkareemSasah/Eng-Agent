"""Assembly of the decision runtime with built providers and verified releases (spec 0009 AC29, AC42, AC49; plan 0009
T10b, which replaces the T10a tests of PR-G1: a spec change, not a test changed to pass)."""

import json
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
from eng_contract.store import LocationClass, Workspace
from fakes.decision_providers import FakeDecisionProvider, FakeLLMProvider
from pydantic import BaseModel, ConfigDict

from eng_harness.decisions import _points
from eng_harness.decisions._points import PointRegistry, decision_point
from eng_harness.decisions._policy import DecisionPolicy, DecisionSettings, ShadowRelease
from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode
from eng_harness.providers import DecisionRuntime, ProvidersConfig, assemble_decision_runtime, load_providers_config

# Built at runtime so the file holds no credential-shaped literal (secrets step).
KEY_REF = "-".join(("ref", "secret", "name"))
HOST = "endpoint-host.example.test"
DECISION: dict[str, Any] = {
    "backend": "openrouter",
    "base_url": f"https://{HOST}/api/v1",
    "model": "vendor/model-x",
    "model_version": "2026-01",
    "key_ref": KEY_REF,
    "request_timeout_ms": 1500,
}
LLM: dict[str, Any] = {
    "name": "local-llm",
    "base_url": "http://127.0.0.1:8080/v1",
    "model": "vendor/model-y",
    "model_version": "2026-02",
    "local": True,
    "request_timeout_ms": 20000,
    "max_output_tokens": 512,
}
EVAL_RELEASE = ShadowRelease(point_version=1, basis="evaluation", record="eval_1")
EMPTY: dict[str, Any] = {"providers": [], "released": {}, "dropped_releases": []}


class Choice(StrEnum):
    A = "a"
    B = "b"


class Case(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    failing: bool


POINT = decision_point(name="pick", version=1, title="Pick", options=Choice, state=Case)(object)


@pytest.fixture(autouse=True)
def fake_builders(monkeypatch: pytest.MonkeyPatch) -> None:
    """The adapters are replaced by fakes, so no key is read and no client is made."""
    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", lambda *a, **k: FakeDecisionProvider())
    monkeypatch.setattr("eng_harness.providers._factory.build_llm_provider", lambda *a, **k: FakeLLMProvider())


def _assemble(
    tmp_path: Path,
    config: ProvidersConfig,
    settings: DecisionSettings | None = None,
    policies: dict[str, DecisionPolicy] | None = None,
) -> DecisionRuntime:
    workspace = Workspace(root=tmp_path / "ws", classification=LocationClass.LOCAL)
    return assemble_decision_runtime(config, settings or DecisionSettings(), workspace, policies or {})


def _config(decision: dict[str, Any] | None = None, llm: dict[str, Any] | None = None) -> ProvidersConfig:
    table = {k: v for k, v in (("decision", decision), ("llm", llm)) if v is not None}
    return load_providers_config(table)


def test_no_provider_table_gives_empty_runtime(tmp_path: Path) -> None:
    runtime = _assemble(tmp_path, _config())
    assert runtime.model is None
    assert runtime.llm is None
    assert runtime.releases == {}
    assert runtime.warnings == ()
    assert dict(runtime.summary) == EMPTY
    assert not (tmp_path / "ws").exists()  # no evaluation store is opened without a release


def test_configured_providers_are_built_and_reported(tmp_path: Path) -> None:
    runtime = _assemble(tmp_path, _config(DECISION, LLM))
    assert isinstance(runtime.model, FakeDecisionProvider)
    assert isinstance(runtime.llm, FakeLLMProvider)
    providers = dict(runtime.summary)["providers"]
    assert isinstance(providers, list)
    assert [p.get("status") if isinstance(p, dict) else None for p in providers] == ["ok", "ok"]
    assert runtime.warnings == ()


def test_failed_build_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise ProviderError(ProviderErrorCode.AUTH)

    monkeypatch.setattr("eng_harness.providers._factory.build_jev_provider", refuse)
    runtime = _assemble(tmp_path, _config(DECISION, None))
    assert runtime.model is None
    assert runtime.summary["providers"] == [
        {"name": "openrouter", "model": "vendor/model-x", "version": "2026-01", "is_local": False, "tier": "decision",
         "status": "failed"},
    ]  # fmt: skip
    assert runtime.warnings == (f"decision: {ProviderErrorCode.AUTH.value}",)


def test_owner_release_is_kept_when_current(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_points, "discover", lambda: PointRegistry([POINT]))
    release = ShadowRelease(point_version=1, basis="owner", record="owner_1")
    runtime = _assemble(tmp_path, _config(), DecisionSettings(shadow_released={"pick": release}))
    assert runtime.releases == {"pick": release}
    assert runtime.summary["released"] == {"pick": {"point_version": 1, "basis": "owner", "record": "owner_1"}}
    assert runtime.summary["dropped_releases"] == []
    assert runtime.warnings == ()


def test_unverified_release_is_dropped(tmp_path: Path) -> None:
    runtime = _assemble(tmp_path, _config(), DecisionSettings(shadow_released={"pick": EVAL_RELEASE}))
    assert runtime.releases == {}
    assert runtime.summary["dropped_releases"] == [{"point": "pick", "reason": "point_version_changed"}]
    assert runtime.warnings == ("release of point pick is dropped, the point stays in shadow: point_version_changed",)


def test_summary_has_no_secrets(tmp_path: Path) -> None:
    settings = DecisionSettings(shadow_released={"pick": EVAL_RELEASE})
    runtime = _assemble(tmp_path, _config(DECISION, LLM), settings)
    text = json.dumps(dict(runtime.summary)) + "\n".join(runtime.warnings)
    for needle in (KEY_REF, HOST, "https://", "127.0.0.1", "api/v1", "key_ref", "base_url", "header"):
        assert needle not in text
    assert json.loads(json.dumps(dict(runtime.summary))) == dict(runtime.summary)  # a plain JSON object
