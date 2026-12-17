"""Decision policy, settings and small types (plan 0005 T1; spec 0005 AC6, AC7, section 4.2 and 4.3)."""

import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from eng_harness.decisions._policy import (
    DecisionPolicy,
    DecisionSettings,
    PointPolicyOverride,
    ShadowRelease,
    looser_fields,
    stricter_policy,
)
from eng_harness.decisions.types import DecisionDefinitionError, Label, Pick, Rationale

GOLDEN = Path(__file__).resolve().parents[2] / "data" / "golden" / "decision_policy_defaults.json"


def test_defaults_match_golden() -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert "12-decision-layer.md" in golden["source"]
    assert DecisionPolicy().model_dump() == golden["defaults"]


@pytest.mark.parametrize(
    "bad",
    [
        {"min_confidence": 0.84},
        {"min_confidence": 1.01},
        {"timeout_ms_model": 0},
        {"timeout_ms_llm": 0},
        {"unknown_field": 1},
    ],
)
def test_policy_bounds(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DecisionPolicy.model_validate(bad)


def test_policy_accepts_boundaries_and_is_frozen() -> None:
    assert DecisionPolicy(min_confidence=0.85).min_confidence == 0.85
    assert DecisionPolicy(min_confidence=1.0).min_confidence == 1.0
    assert DecisionPolicy(timeout_ms_model=1).timeout_ms_model == 1
    with pytest.raises(ValidationError):
        DecisionPolicy().model = False


def test_settings_defaults_and_frozen() -> None:
    settings = DecisionSettings()
    assert (settings.max_options, settings.max_state_bytes) == (32, 4096)
    assert settings.local_only is False
    assert settings.export_enabled is False
    assert settings.sensitive_values == ()
    assert settings.extra_denied_tokens == ()
    assert dict(settings.shadow_released) == {}
    assert dict(settings.point_policies) == {}
    with pytest.raises(ValidationError):
        settings.max_options = 5
    with pytest.raises(ValidationError):
        DecisionSettings(max_options=0)
    with pytest.raises(ValidationError):
        DecisionSettings.model_validate({"unknown": 1})


def test_shadow_release_rules() -> None:
    release = ShadowRelease(point_version=1, basis="owner", record="owner decision")
    assert release.basis == "owner"
    with pytest.raises(ValidationError):
        ShadowRelease(point_version=0, basis="owner", record="x")
    with pytest.raises(ValidationError):
        ShadowRelease.model_validate({"point_version": 1, "basis": "agent", "record": "x"})
    with pytest.raises(ValidationError):
        ShadowRelease(point_version=1, basis="evaluation", record="")
    settings = DecisionSettings(shadow_released={"p": release})
    assert settings.shadow_released["p"] == release


def test_override_defaults_to_unset_and_keeps_the_policy_bounds() -> None:
    override = PointPolicyOverride()
    assert override.model_dump(exclude_none=True) == {}
    assert PointPolicyOverride(model=False).model_dump(exclude_none=True) == {"model": False}
    with pytest.raises(ValidationError):
        PointPolicyOverride(min_confidence=0.84)
    with pytest.raises(ValidationError):
        PointPolicyOverride(timeout_ms_model=0)
    with pytest.raises(ValidationError):
        PointPolicyOverride.model_validate({"unknown": 1})
    settings = DecisionSettings(point_policies={"p": PointPolicyOverride(require_engineer=True)})
    assert settings.point_policies["p"].require_engineer is True


def test_stricter_merge_applies_only_the_stricter_direction() -> None:
    base = DecisionPolicy(model=True, llm=False, min_confidence=0.9, require_engineer=True, shadow=True)
    stricter = PointPolicyOverride(
        model=False, llm=True, min_confidence=0.95, shadow=False, timeout_ms_model=3000, require_engineer=False
    )
    assert looser_fields(base, stricter) == ("llm", "shadow", "require_engineer")
    merged = stricter_policy(base, stricter)
    assert (merged.model, merged.llm, merged.min_confidence, merged.shadow) == (False, False, 0.95, True)
    assert (merged.timeout_ms_model, merged.timeout_ms_llm, merged.require_engineer) == (3000, 20000, True)
    assert stricter_policy(base, None) == base
    lowered = PointPolicyOverride(min_confidence=0.85)
    assert looser_fields(base, lowered) == ("min_confidence",)
    assert stricter_policy(base, lowered).min_confidence == 0.9


@pytest.mark.parametrize("text", ["Bearing", "a" * 80, "plan size 2"])
def test_label_accepts(text: str) -> None:
    assert TypeAdapter(Label).validate_python(text) == text


@pytest.mark.parametrize("text", ["", "a" * 81, "a/b", "a\\b", "a@b", "a:b", "a\nb", "a\x00b", "a\x7fb"])
def test_label_refuses(text: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(Label).validate_python(text)


@pytest.mark.parametrize("text", ["Only the bearing check fails.", "x", "y" * 300])
def test_rationale_accepts(text: str) -> None:
    assert TypeAdapter(Rationale).validate_python(text) == text


@pytest.mark.parametrize("text", ["", "z" * 301, "uses 2 bars", "arabic " + chr(0x663), "full " + chr(0xFF15)])
def test_rationale_refuses(text: str) -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(Rationale).validate_python(text)


def test_pick_holds_option_and_is_frozen() -> None:
    assert Pick(2).option == 2
    attribute = "option"
    with pytest.raises(AttributeError):
        setattr(Pick(2), attribute, 3)


def test_definition_error_is_value_error() -> None:
    assert issubclass(DecisionDefinitionError, ValueError)
