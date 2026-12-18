"""Parse the pinned Revit-MCP structured envelope (plan 0019 T3; spec 0019 AC5)."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NoReturn, cast

from eng_contract.errors import ContractError, ContractWarning, ErrorCode, WarningCode
from eng_contract.mcp import extract_raw_reply
from pydantic import JsonValue

__all__ = ["McpHostProvenance", "McpProvenance", "ParsedRevitMcpReply", "parse_revit_mcp_reply"]

_WARNING_CODES = {code.value: code for code in WarningCode}
_ENVELOPE_MEMBERS = {"ok", "kind", "summary", "data", "complete", "warnings", "provenance", "error"}
_PROVENANCE_MEMBERS = {"tool", "tool_version", "host", "started_at", "duration_ms"}
_HOST_MEMBERS = {"program", "version", "pid", "addin_version", "document", "model_id", "model_revision"}


@dataclass(frozen=True, slots=True)
class McpHostProvenance:
    """The Revit identity reported by the standalone server."""

    program: str | None
    version: str | None
    pid: int | None
    addin_version: str | None
    document: str | None
    model_id: str | None
    model_revision: int | None


@dataclass(frozen=True, slots=True)
class McpProvenance:
    """Tool build and host metadata from the server envelope."""

    tool: str
    tool_version: str
    host: McpHostProvenance


@dataclass(frozen=True, slots=True)
class ParsedRevitMcpReply:
    """Parsed success fields, contract warnings, optional raw failure, and ignored member paths."""

    kind: str | None
    summary: dict[str, JsonValue] | None
    data: dict[str, JsonValue] | None
    complete: bool | None
    warnings: tuple[ContractWarning, ...]
    provenance: McpProvenance | None
    raw_error: dict[str, JsonValue] | None
    unknown_members: tuple[str, ...]

    def require_data(self, tool: str) -> dict[str, JsonValue]:
        """The success `data` object; a parsed success always carries one.

        The parser returns `data=None` only beside a `raw_error`, so a caller that has
        already handled the error can rely on this instead of re-checking.
        """
        if self.data is None:
            _bad_reply(f"the {tool} reply carries no data object", field="data")
        return dict(self.data)


def _bad_reply(message: str, *, field: str | None = None) -> NoReturn:
    raise ContractError(ErrorCode.HOST_ERROR, message, retryable=False, host_code="UNEXPECTED_REPLY", field=field)


def _mapping(value: object, *, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        _bad_reply(f"the Revit-MCP reply {name} is not an object")
    return cast("Mapping[str, Any]", value)


def _string(value: object, *, name: str) -> str:
    if not isinstance(value, str) or not value:
        _bad_reply(f"the Revit-MCP reply {name} is not a non-empty string")
    return value


def _host(value: object, unknown: list[str]) -> McpHostProvenance:
    raw = _mapping(value, name="provenance.host")
    for key in raw.keys() - _HOST_MEMBERS:
        unknown.extend((str(key), f"provenance.host.{key}"))
    program = raw.get("program")
    version = raw.get("version")
    pid = raw.get("pid")
    addin_version = raw.get("addin_version")
    document = raw.get("document")
    if isinstance(document, Mapping):
        # Write replies carry the document object {title, path, model_id, active, dirty} here (observed
        # at the pinned commit, fake mode); the provenance keeps its title.
        title = document.get("title")
        document = title if isinstance(title, str) else None
        if title is not None and not isinstance(title, str):
            _bad_reply("the Revit-MCP reply provenance.host.document.title is not a string")
    model_id = raw.get("model_id")
    revision = raw.get("model_revision")
    if pid is not None and (not isinstance(pid, int) or isinstance(pid, bool)):
        _bad_reply("the Revit-MCP reply provenance.host.pid is not an integer")
    if revision is not None and (not isinstance(revision, int) or isinstance(revision, bool)):
        _bad_reply("the Revit-MCP reply provenance.host.model_revision is not an integer")
    for name, item in (
        ("program", program),
        ("version", version),
        ("addin_version", addin_version),
        ("document", document),
        ("model_id", model_id),
    ):
        if item is not None and not isinstance(item, str):
            _bad_reply(f"the Revit-MCP reply provenance.host.{name} is not a string")
    return McpHostProvenance(program, version, pid, addin_version, document, model_id, revision)


def _provenance(value: object, unknown: list[str]) -> McpProvenance:
    raw = _mapping(value, name="provenance")
    for key in raw.keys() - _PROVENANCE_MEMBERS:
        unknown.extend((str(key), f"provenance.{key}"))
    return McpProvenance(
        tool=_string(raw.get("tool"), name="provenance.tool"),
        tool_version=_string(raw.get("tool_version"), name="provenance.tool_version"),
        host=_host(raw.get("host"), unknown),
    )


def parse_revit_mcp_reply(result: Mapping[str, Any]) -> ParsedRevitMcpReply:
    """Read MCP ``structuredContent``; preserve failure data for the T4 mapper.

    Server warning objects with the pinned warning codes become contract warnings and are
    removed from payload data. Unknown envelope and provenance members are recorded by path.
    """
    raw = extract_raw_reply(result)
    body = raw.structured
    if body is None:
        _bad_reply("the Revit-MCP tool result has no structuredContent object")
    ok = body.get("ok")
    if not isinstance(ok, bool):
        _bad_reply("the Revit-MCP reply ok member is not a boolean")
    unknown = sorted(key for key in body.keys() - _ENVELOPE_MEMBERS)
    if not ok:
        error = body.get("error")
        if not isinstance(error, Mapping):
            _bad_reply("the Revit-MCP failure reply has no error object")
        return ParsedRevitMcpReply(None, None, None, None, (), None, dict(error), tuple(unknown))
    if raw.is_error:
        _bad_reply("the Revit-MCP reply isError flag disagrees with ok")

    kind = _string(body.get("kind"), name="kind")
    summary = _mapping(body.get("summary"), name="summary")
    data = _mapping(body.get("data"), name="data")
    complete = body.get("complete")
    if not isinstance(complete, bool):
        _bad_reply("the Revit-MCP reply complete member is not a boolean")
    raw_warnings = body.get("warnings")
    if not isinstance(raw_warnings, list):
        _bad_reply("the Revit-MCP reply warnings member is not a list")
    warnings: list[ContractWarning] = []
    for index, item in enumerate(raw_warnings):
        warning = _mapping(item, name=f"warnings[{index}]")
        code_value = warning.get("code")
        code = _WARNING_CODES.get(code_value) if isinstance(code_value, str) else None
        if code is None:
            _bad_reply(f"the Revit-MCP reply warnings[{index}].code is not a supported warning code")
        message = _string(warning.get("message"), name=f"warnings[{index}].message")
        field = warning.get("field")
        if field is not None and not isinstance(field, str):
            _bad_reply(f"the Revit-MCP reply warnings[{index}].field is not a string")
        warnings.append(ContractWarning(code=code, message=message[:2000], field=field))
    provenance = _provenance(body.get("provenance"), unknown)
    return ParsedRevitMcpReply(
        kind, dict(summary), dict(data), complete, tuple(warnings), provenance, None, tuple(unknown)
    )
