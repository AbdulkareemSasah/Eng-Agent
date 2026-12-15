"""Server profiles of the generic MCP adapter (spec 0022 section 4.2).

A profile is reviewed data, like an allowlist: one TOML file per server under ``profiles/``, naming every tool the
harness may call with its effect, timeout class, approval need and idempotency key. Unknown keys are refused
(extras forbidden). Escape-hatch tools are refused at load through the shared deny patterns; analysis and design
kinds stay CSI-only in v1. Errors: `GenericProfileError`; nothing is repaired or skipped.
"""

import tomllib
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from eng_harness.adapters._allowlist import _DENY, _MARKERS
from eng_harness.servers._buildcheck import GenericExpectation

__all__ = [
    "GenericProfile",
    "GenericProfileError",
    "ProfileBuild",
    "ProfileTool",
    "check_profile_schemas",
    "load_profile",
]

_Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
_Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]

# The dxf-mcp `plans` toolset (spec 0022 section 4.4): engine sequencing lives in the harness, so a dxf-mcp
# profile listing any of these tools is refused at load (AC2).
_DXF_PLANS_TOOLS = frozenset(
    {
        "dxf_check_plan",
        "dxf_run_plan",
        "dxf_save_plan",
        "dxf_list_plans",
        "dxf_get_plan",
        "dxf_delete_plan",
    }
)


class GenericProfileError(Exception):
    """A profile file is unreadable, malformed or lists a refused tool; raised at load, never later."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProfileBuild(_Model):
    """The pinned server build (spec 0022 section 4.2): the owner commit triple, or the version alone.

    An owner server pins `server_commit`, `uv_lock_sha256` and `version` (a Python server has no executable hash,
    ADR-0037); a third-party server pins only the reported `serverInfo` version beside the profile's fingerprint
    (ADR-0038 item 4). The commit and the lock hash go together, or neither does.
    """

    server_commit: _Commit | None = None
    uv_lock_sha256: _Fingerprint | None = None
    version: str = Field(min_length=1)

    @model_validator(mode="after")
    def _commit_and_lock_together(self) -> Self:
        if (self.server_commit is None) != (self.uv_lock_sha256 is None):
            raise ValueError("server_commit and uv_lock_sha256 go together (owner pin) or neither (third-party pin)")
        return self


class ProfileTool(_Model):
    """One `[[tool]]` entry: the framework facts about a profiled tool (spec 0022 section 4.2)."""

    name: _Name
    kind: Literal["read", "write", "session"]  # analysis and design kinds stay CSI-only in v1 (a load error)
    timeout_class: Literal["fast", "normal", "long"]  # the server's class, not the harness class
    effect: Literal["read", "write"]
    confirm: Literal["never", "approved", "owned", "host_dialog"] | None = None
    op_id_param: str | None = Field(default=None, min_length=1)  # writes only: the idempotency parameter name
    reconcile_tool: _Name | None = None  # writes only: must be a profiled read tool
    readback_tool: _Name | None = None  # writes only: must be a profiled tool

    @model_validator(mode="after")
    def _defaults_and_write_only_keys(self) -> Self:
        if self.effect == "read":
            if self.op_id_param is not None or self.reconcile_tool is not None or self.readback_tool is not None:
                raise ValueError("op_id_param, reconcile_tool and readback_tool are only for a write tool")
            return self.model_copy(update={"confirm": self.confirm or "never"})
        return self.model_copy(update={"confirm": self.confirm or "approved"})


class GenericProfile(_Model):
    """One reviewed server profile: the pin variant, the fingerprint and the per-tool declarations (spec 0022 AC1)."""

    adapter: Literal["generic-mcp"]
    server: str = Field(min_length=1)  # the MCP server name, for messages and provenance
    fingerprint: _Fingerprint  # the tool-list fingerprint over the profiled tools
    # "documented": the fingerprint over the documented schemas at the pinned commit, before a recording
    # (spec 0022 section 4.2 after B-870); "synthetic" drives the test-only fake (plan 0022 T2).
    fingerprint_source: Literal["documented", "recording", "synthetic"]
    build: ProfileBuild
    tools: tuple[ProfileTool, ...] = Field(alias="tool", min_length=1)

    @model_validator(mode="after")
    def _tools_consistent(self) -> Self:
        names = [tool.name for tool in self.tools]
        for name in sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"{name} is listed twice")
        for tool in self.tools:
            if _DENY.fullmatch(tool.name) or any(marker in tool.name for marker in _MARKERS):
                raise ValueError(f"{tool.name} is an escape hatch and is never profiled")
            if self.server == "dxf-mcp" and tool.name in _DXF_PLANS_TOOLS:
                raise ValueError(f"{tool.name} is a plans tool and the plans toolset is never profiled for dxf-mcp")
        by_name = {tool.name: tool for tool in self.tools}
        for tool in self.tools:
            target = by_name.get(tool.reconcile_tool) if tool.reconcile_tool is not None else None
            if tool.reconcile_tool is not None and (target is None or target.kind != "read"):
                raise ValueError(f"{tool.name}: reconcile_tool {tool.reconcile_tool} must be a profiled read tool")
            if tool.readback_tool is not None and tool.readback_tool not in by_name:
                raise ValueError(f"{tool.name}: readback_tool {tool.readback_tool} is not a profiled tool")
        return self

    def descriptor(self, name: str) -> ProfileTool:
        """The entry of `name`; `KeyError` when the profile does not serve the tool (spec 0022 AC3)."""
        for tool in self.tools:
            if tool.name == name:
                return tool
        raise KeyError(name)

    def build_expectation(self) -> GenericExpectation:
        """What the build check compares a started server with (spec 0022 section 4.3 rule 4)."""
        return GenericExpectation(
            server_commit=self.build.server_commit,
            version=self.build.version,
            tool_fingerprint=self.fingerprint,
            tool_names=frozenset(tool.name for tool in self.tools),
        )


def load_profile(text: str, source: str) -> GenericProfile:
    """Parse and validate a profile file's TOML; `GenericProfileError` names the source and the key.

    Args:
        text: The file's content.
        source: A name for messages.

    Raises:
        GenericProfileError: Invalid TOML, an unknown key, a missing or malformed field, a duplicate name, an
            escape-hatch name, or a tool reference the profile does not serve.
    """
    try:
        return GenericProfile.model_validate(tomllib.loads(text))
    except (tomllib.TOMLDecodeError, ValidationError) as error:
        raise GenericProfileError(f"{source}: {error}") from error


def check_profile_schemas(profile: GenericProfile, schemas: Mapping[str, Any]) -> None:
    """Check the write idempotency names against the tools' live `inputSchema` (spec 0022 section 4.2 rule 5).

    Args:
        profile: The loaded profile.
        schemas: The live `tools/list` input schemas by tool name; a profiled tool the listing no longer names is
            the build check's mismatch, not the loader's.

    Raises:
        GenericProfileError: A declared `op_id_param` the tool's schema lacks.
    """
    for tool in profile.tools:
        if tool.op_id_param is None:
            continue
        schema = schemas.get(tool.name)
        if schema is None:
            continue
        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        if tool.op_id_param not in properties:
            message = f"{tool.name}: op_id_param {tool.op_id_param!r} is not in the tool's inputSchema"
            raise GenericProfileError(message)
