"""Tool descriptors: one allowlist entry as data (spec 0002 section 4.5.1).

Purpose: the facts about a host tool that the framework needs before any call, taken from the adapter's reviewed
allowlist file and never from the server's own tool list. Units: none; timeouts are classes, whose seconds come from
`harness.toml`. A `[[unit]]` entry records a unit the server does not switch (AC42). Errors: a malformed entry raises
`pydantic.ValidationError` (wrapped by the loader).
"""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from eng_harness.servers._config import ReleaseMarked

__all__ = ["NotServedTool", "ToolDescriptor", "UnitHeader", "UnitScale", "UnsupportedTool"]


class UnitHeader(BaseModel):
    """One `[[unit]]` entry (spec 0002 section 4.5.1, AC42).

    `unit` is a contract unit token, or absent. It is absent exactly when `unit_status` is `missing`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str = Field(pattern=r"^[a-z][a-z0-9_]*$")  # the same name rule as a tool entry
    field: str
    unit: str | None = None
    unit_status: Literal["declared", "missing", "confirmed"]

    @model_validator(mode="after")
    def _unit_matches_status(self) -> Self:
        if (self.unit_status == "missing") == (self.unit is not None):
            raise ValueError("unit is absent exactly when unit_status is missing")
        return self


class UnitScale(BaseModel):
    """One `[[unit_scale]]` entry (spec 0020 section 4.6): a boundary/internal unit pair and its exact factor.

    `factor` is the server's named constant for the quantity (`host/units.py`: N_PER_KN, NM_PER_KNM,
    MM_PER_M, PA_PER_MPA, DEG_PER_RAD), stated exactly as the spec states it; its direction follows that
    constant. No harness conversion invents another factor.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    quantity: str = Field(min_length=1)
    boundary_unit: str = Field(min_length=1)
    internal_unit: str = Field(min_length=1)
    factor: float = Field(gt=0)


class UnsupportedTool(BaseModel):
    """One `[[unsupported]]` entry (spec 0020 section 4.4): a tool the pinned server does not implement on `routes`.

    `reason` is the server coverage reason (`gaps.toml`) for that route; the adapter refuses the tool with
    `NOT_SUPPORTED_BY_VERSION` naming it, without sending.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    routes: tuple[str, ...] = Field(min_length=1)
    reason: str = Field(min_length=1)


class NotServedTool(BaseModel):
    """One `[[not_served]]` entry (spec 0020 section 4.4): a server tool this adapter never serves on `routes`.

    Unlike an unsupported tool, a not-served name is refused as unknown (`INVALID_ARGUMENT`, `field: tool`).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    routes: tuple[str, ...] = Field(min_length=1)
    reason: str = Field(min_length=1)


class ToolDescriptor(ReleaseMarked):
    """One `[[tool]]` entry; `release` and `release_record` come from `ReleaseMarked` (AC38).

    `result_kind` is `None` for a tool whose reply only feeds an adapter reader or a session operation and is not
    stored as a result by itself.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    kind: Literal["read", "write", "analysis", "design", "session"]  # S-12 classification, reviewed
    timeout_class: Literal["session", "call", "long", "attended"]
    effect: Literal["read", "write"]
    action: Literal["plain", "open", "save", "analysis", "design", "delete", "unlock"]
    args_model: str = Field(pattern=r"^[A-Z][A-Za-z0-9]*$")  # canonical argument model in the adapter's code
    result_kind: str | None = None
    units: Literal["token", "none", "present", "declared_ignored"]
    confirm: Literal["never", "approved", "owned", "host_dialog"]
    readback: str | None = Field(default=None, min_length=1)  # read-back helper name
    products: tuple[str, ...] = Field(min_length=1)
    routes: tuple[str, ...] | None = None  # required, and drawn from the header, when the header declares routes
    unit_header: tuple[UnitHeader, ...] = ()  # filled from [[unit]] by the loader (AC42); not a tool-entry field

    @model_validator(mode="before")
    @classmethod
    def _unit_header_not_in_the_entry(cls, data: object) -> object:
        """A tool entry does not carry `unit_header`; those rows are the file's `[[unit]]` entries (AC42)."""
        if isinstance(data, dict) and "unit_header" in data:
            raise ValueError("unit_header is taken from [[unit]] entries, not from the tool entry")
        return data

    @model_validator(mode="after")
    def _write_has_readback(self) -> Self:
        if self.effect == "write" and self.readback is None:
            raise ValueError("readback is required for a write tool")
        return self
