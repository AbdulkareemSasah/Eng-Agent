"""Server profiles of the generic MCP adapter (spec 0022 section 4.2).

A profile is reviewed data, like an allowlist: one TOML file per server under ``profiles/``, naming every tool the
harness may call with its effect, timeout class, approval need and idempotency key, plus the optional
`[session]` table of a file-based server's session tools (section 4.10). Unknown keys are refused
(extras forbidden). Escape-hatch tools are refused at load through the shared deny patterns; analysis and design
kinds stay CSI-only in v1. Errors: `GenericProfileError`; nothing is repaired or skipped.
"""

import logging
import tomllib
from collections.abc import Mapping
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from eng_harness.adapters._allowlist import _DENY, _MARKERS
from eng_harness.servers._buildcheck import GenericExpectation
from eng_harness.servers._config import DeclaredToolConfig

__all__ = [
    "CONFIRM_ORDER",
    "GenericProfile",
    "GenericProfileError",
    "ProfileBuild",
    "ProfileSession",
    "ProfileTool",
    "check_profile_schemas",
    "declared_stricter",
    "load_profile",
    "merge_declared_tools",
    "path_like_params",
]

_LOG = logging.getLogger(__name__)

# How much approval a confirm value asks for, loosest first (lane 18 D5 v1 order): a declaration may
# only move a profiled tool up this order, never down it.
CONFIRM_ORDER = ("never", "owned", "approved", "host_dialog")
_EFFECT_ORDER = ("read", "write")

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
    """One `[[tool]]` entry: the framework facts about a profiled tool (spec 0022 section 4.2).

    `path_params` names the tool's arguments that are file or folder paths (spec 0022 section 4.7, B-990):
    the port gates every declared path argument to the run folder and the workspace, and refuses a tool
    whose live `inputSchema` carries an undeclared path-like parameter.
    """

    name: _Name
    kind: Literal["read", "write", "session"]  # analysis and design kinds stay CSI-only in v1 (a load error)
    timeout_class: Literal["fast", "normal", "long"]  # the server's class, not the harness class
    effect: Literal["read", "write"]
    confirm: Literal["never", "approved", "owned", "host_dialog"] | None = None
    op_id_param: str | None = Field(default=None, min_length=1)  # writes only: the idempotency parameter name
    reconcile_tool: _Name | None = None  # writes only: must be a profiled read tool
    readback_tool: _Name | None = None  # writes only: must be a profiled tool
    path_params: tuple[str, ...] = ()  # the arguments that are file or folder paths (B-990)

    @model_validator(mode="after")
    def _defaults_and_write_only_keys(self) -> Self:
        if len(set(self.path_params)) != len(self.path_params):
            raise ValueError("path_params lists a parameter twice")
        if self.effect == "read":
            if self.op_id_param is not None or self.reconcile_tool is not None or self.readback_tool is not None:
                raise ValueError("op_id_param, reconcile_tool and readback_tool are only for a write tool")
            return self.model_copy(update={"confirm": self.confirm or "never"})
        return self.model_copy(update={"confirm": self.confirm or "approved"})


class ProfileSession(_Model):
    """The optional `[session]` table naming a file-based server's session tools (spec 0022 section 4.10).

    Every key names a tool that must itself be profiled: `open_tool` and `save_as_tool` are session
    tools, `status_tool` and `check_tool` are reads, and `import_tool` (when present) is a write;
    the profile validator in `GenericProfile` enforces that. `units_param` names the open tool's
    units argument, which the harness never supplies. Extensions carry their leading dot.
    """

    open_tool: _Name
    units_param: str = Field(min_length=1)
    close_tool: _Name
    status_tool: _Name
    check_tool: _Name
    save_as_tool: _Name
    import_tool: _Name | None = None  # writes only: converts a non-native file to a native one
    native_extensions: tuple[Annotated[str, Field(pattern=r"^\.[a-z0-9]+$")], ...] = Field(min_length=1)
    import_extensions: tuple[Annotated[str, Field(pattern=r"^\.[a-z0-9]+$")], ...] = ()

    @model_validator(mode="after")
    def _extensions_consistent(self) -> Self:
        pairs = (
            ("native_extensions", self.native_extensions),
            ("import_extensions", self.import_extensions),
        )
        for name, values in pairs:
            if len(set(values)) != len(values):
                raise ValueError(f"session.{name} lists an extension twice")
        overlap = sorted(set(self.native_extensions) & set(self.import_extensions))
        if overlap:
            raise ValueError(f"session extensions are both native and imported: {', '.join(overlap)}")
        return self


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
    session: ProfileSession | None = None  # the drawing-session tools, when the server is file-based (4.10)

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
        if self.session is not None:
            session = self.session

            def named(key: str, tool_name: str) -> ProfileTool:
                entry = by_name.get(tool_name)
                if entry is None:
                    raise ValueError(f"session.{key} {tool_name} is not a profiled tool")
                return entry

            if named("open_tool", session.open_tool).kind != "session":
                raise ValueError(f"session.open_tool {session.open_tool} must be a session tool")
            named("close_tool", session.close_tool)
            if named("status_tool", session.status_tool).effect != "read":
                raise ValueError(f"session.status_tool {session.status_tool} must be a read tool")
            if named("check_tool", session.check_tool).effect != "read":
                raise ValueError(f"session.check_tool {session.check_tool} must be a read tool")
            if named("save_as_tool", session.save_as_tool).kind != "session":
                raise ValueError(f"session.save_as_tool {session.save_as_tool} must be a session tool")
            if session.import_tool is not None and named("import_tool", session.import_tool).effect != "write":
                raise ValueError(f"session.import_tool {session.import_tool} must be a write tool")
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
            uv_lock_sha256=self.build.uv_lock_sha256,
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


def _confirm_of(tool: ProfileTool) -> str:
    """The confirm value a profiled tool carries after its defaults (never for a read, approved for a write)."""
    return tool.confirm or ("never" if tool.effect == "read" else "approved")


def declared_stricter(tool: ProfileTool, declared: DeclaredToolConfig) -> bool:
    """Whether `declared` is at least as strict as the profiled `tool` on both axes (effect, then confirm)."""
    if _EFFECT_ORDER.index(declared.effect) < _EFFECT_ORDER.index(tool.effect):
        return False
    confirm = declared.confirm or ("never" if declared.effect == "read" else "approved")
    return CONFIRM_ORDER.index(confirm) >= CONFIRM_ORDER.index(_confirm_of(tool))


def merge_declared_tools(profile: GenericProfile, declared: Mapping[str, DeclaredToolConfig]) -> GenericProfile:
    """The profile with the engineer's `declared_tools` merged onto it, safer direction only (lane 18 D5).

    A declaration for a profiled tool applies only when it is not looser on either axis (`read` may
    become `write`, never the reverse; `confirm` may only move up `CONFIRM_ORDER`): a looser one found
    in a file is ignored with a warning, and an escape-hatch name is ignored with a warning too. A tool
    the profile does not know is served with the declared effect and confirm. The packaged `fingerprint`
    field is left as the profile pins it: it covers the profiled tools, so a section that declares a new
    tool joins that tool to the fingerprint check's tool set (the merged tools are what the build check,
    doctor and the probe filter the live list by) and matches only its `tool_fingerprint_pin` until one
    is pinned from the live list.
    """
    if not declared:
        return profile
    tools = list(profile.tools)
    by_name = {tool.name: index for index, tool in enumerate(tools)}
    for name, declaration in declared.items():
        if _DENY.fullmatch(name) or any(marker in name for marker in _MARKERS):
            _LOG.warning("declared_tools: %s is an escape hatch and is never served; declaration ignored", name)
            continue
        confirm = declaration.confirm or ("never" if declaration.effect == "read" else "approved")
        index = by_name.get(name)
        if index is None:
            by_name[name] = len(tools)
            tools.append(
                ProfileTool.model_validate(
                    {
                        "name": name,
                        "kind": declaration.effect,
                        "timeout_class": "normal",
                        "effect": declaration.effect,
                        "confirm": confirm,
                    }
                )
            )
            continue
        current = tools[index]
        if not declared_stricter(current, declaration):
            _LOG.warning(
                "declared_tools: %s declares %s/%s, looser than the profile's %s/%s; declaration ignored",
                name,
                declaration.effect,
                confirm,
                current.effect,
                _confirm_of(current),
            )
            continue
        kind = current.kind
        if kind == "read" and declaration.effect == "write":
            kind = "write"
        tools[index] = current.model_copy(update={"effect": declaration.effect, "confirm": confirm, "kind": kind})
    return profile.model_copy(update={"tools": tuple(tools)})


_PATH_SUFFIXES = ("path", "paths", "dir", "dirs", "file", "files", "folder", "folders")


def _string_typed(schema: Any, depth: int = 0) -> bool:
    """Whether a JSON-schema fragment admits a string, or an array of strings, at its top level."""
    if depth > 8 or not isinstance(schema, dict):
        return False
    if schema.get("type") == "string":
        return True
    if schema.get("type") == "array":
        items = schema.get("items")
        if isinstance(items, dict) and _string_typed(items, depth + 1):
            return True
        prefix = schema.get("prefixItems")
        return isinstance(prefix, list) and any(_string_typed(item, depth + 1) for item in prefix)
    for key in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(key)
        if isinstance(branches, list) and any(_string_typed(branch, depth + 1) for branch in branches):
            return True
    return False


def path_like_params(schema: Any) -> tuple[str, ...]:
    """The string-typed top-level properties of `schema` whose name marks a file or folder path (B-990).

    A name counts when it ends in `path`, `dir`, `file` or `folder` (or their plurals) and the property
    admits a string or an array of strings: `path`, `output_path`, `dxf_path`, and `style_profile` (whose
    string variant is a style-profile file path). A profiled tool must declare every such parameter in
    `path_params`, so a new server tool cannot arrive ungated.
    """
    if not isinstance(schema, dict):
        return ()
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return ()
    return tuple(
        name
        for name, sub in properties.items()
        if isinstance(name, str) and name.lower().endswith(_PATH_SUFFIXES) and _string_typed(sub)
    )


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
