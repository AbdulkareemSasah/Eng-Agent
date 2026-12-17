"""Decision policy and settings (spec 0005 section 4.3; 12 section 3).

Units: timeouts in milliseconds, confidence as a ratio. Errors: pydantic ``ValidationError`` for out-of-bounds fields.
"""

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DecisionPolicy(BaseModel):
    """Per-point policy; defaults are those of 12 section 3 (golden file ``decision_policy_defaults.json``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: bool = True  # 12 section 3: allows tier 2
    llm: bool = False  # 12 section 3: allows tier 3
    # ratio; raised per point, never lowered (12 section 6)
    min_confidence: float = Field(default=0.85, ge=0.85, le=1.0)
    shadow: bool = True  # effective shadow also needs a ShadowRelease (spec 4.3)
    timeout_ms_model: int = Field(default=1500, ge=1)  # milliseconds, tier 2 (12 section 3)
    timeout_ms_llm: int = Field(default=20000, ge=1)  # milliseconds, tier 3 (12 section 3)
    require_engineer: bool = False  # no provider is consulted when no rule matches


class PointPolicyOverride(BaseModel):
    """A stricter-only override of one point's workflow policy, from `[decisions.point_policies.<point>]`.

    Every field is optional; an unset field keeps the workflow's value. The merge with the workflow's policy
    (`stricter_policy`) applies a field only in the stricter direction: `require_engineer` and `shadow` may go
    false to true, never back; a tier (`model`, `llm`) may be turned off, never on; `min_confidence` may only
    rise; the timeouts may change within their bounds. A looser field is refused when the override is written
    (`eng_harness.settings.save_point_policy`) and ignored with a warning when it is found in a file.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: bool | None = None
    llm: bool | None = None
    min_confidence: float | None = Field(default=None, ge=0.85, le=1.0)
    shadow: bool | None = None
    timeout_ms_model: int | None = Field(default=None, ge=1)
    timeout_ms_llm: int | None = Field(default=None, ge=1)
    require_engineer: bool | None = None


def looser_fields(base: DecisionPolicy, override: PointPolicyOverride) -> tuple[str, ...]:
    """The override fields that would loosen `base`, in field order; the timeouts are never looser."""
    looser: list[str] = []
    if override.model is True and not base.model:
        looser.append("model")
    if override.llm is True and not base.llm:
        looser.append("llm")
    if override.min_confidence is not None and override.min_confidence < base.min_confidence:
        looser.append("min_confidence")
    if override.shadow is False and base.shadow:
        looser.append("shadow")
    if override.require_engineer is False and base.require_engineer:
        looser.append("require_engineer")
    return tuple(looser)


def stricter_policy(base: DecisionPolicy, override: PointPolicyOverride | None) -> DecisionPolicy:
    """`base` merged with `override`, keeping only the stricter direction of each field.

    A looser field is ignored here (the caller warns); the timeouts are taken as given, within their bounds.
    """
    if override is None:
        return base
    looser = set(looser_fields(base, override))
    values: dict[str, object] = base.model_dump()
    for field in ("model", "llm", "shadow", "timeout_ms_model", "timeout_ms_llm", "require_engineer"):
        value = getattr(override, field)
        if value is not None and field not in looser:
            values[field] = value
    if override.min_confidence is not None and "min_confidence" not in looser:
        values["min_confidence"] = override.min_confidence
    return DecisionPolicy.model_validate(values)


class ShadowRelease(BaseModel):
    """The release of one point version from shadow mode (spec 4.3); ``record`` names the evaluation or decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    point_version: int = Field(ge=1)
    basis: Literal["evaluation", "owner"]
    record: str = Field(min_length=1)


class DecisionSettings(BaseModel):
    """Software settings of the decision layer (read from ``harness.toml`` by spec 0006); not engineering values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_options: int = Field(default=32, ge=1)  # count; spec 4.2, open question Q11
    max_state_bytes: int = Field(default=4096, ge=1)  # bytes of canonical JSON; spec 4.2, Q11
    local_only: bool = False  # 16 section 2: disables non-local providers
    sensitive_values: tuple[str, ...] = ()  # strings that must never leave the machine
    extra_denied_tokens: tuple[str, ...] = ()  # extends the deny list of spec 4.10
    shadow_released: Mapping[str, ShadowRelease] = Field(default_factory=dict)  # keyed by point name
    point_policies: Mapping[str, PointPolicyOverride] = Field(default_factory=dict)  # keyed by point name
    export_enabled: bool = False
