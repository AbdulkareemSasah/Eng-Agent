"""IDEA StatiCa replies: envelope parsing and the server data shapes (plan 0020 T5; spec 0020 section 4.5).

Purpose: parse a success envelope (`ok`, `kind`, `summary`, `data`, `complete`, `warnings`, `provenance`)
and the `data` of model status, project open, the loading list and check results into typed models that
mirror the server output models (`idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/core.py`,
`file.py`, `read.py`, `results.py`). Absolute paths are reduced to base names and free texts are cut at
`TEXT_LIMIT` before storage; kernel messages are kept verbatim. There is no stub guard: the server has no
offline fallback, so the positive shape is asserted instead (spec 0020 section 4.5, B-780).

The reused `harness.idea_*/1` kinds of spec 0014 do not fit these server shapes without inventing values
(`IdeaStatus` needs `installed`/`service`/`read_only`/`script_enabled`; `IdeaProject` needs a backend, a
service flag and per-connection `calculated`; `IdeaLoads` needs `check_equilibrium`, a percentage flag and
a file hash; `IdeaCheckRaw` needs the old route vocabulary and per-check `check_value`/`check_status`), so
the parsers return the faithful server shapes and no kind payload is fabricated. Units: load segments are
already in the server's canonical boundary units (kN, kN·m); check `ratio` is dimensionless and the
governing `value` percent is presentation only. Errors: `ContractError` `HOST_ERROR` (`UNEXPECTED_REPLY`)
for any reply that is not the asserted shape, never a bare `KeyError` or `ValidationError`.
"""

from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Literal, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.mcp import extract_raw_reply
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

__all__ = [
    "TEXT_LIMIT",
    "KernelMessage",
    "ParsedReply",
    "StaticaCheckConnection",
    "StaticaCheckItem",
    "StaticaCheckResults",
    "StaticaConnectionBrief",
    "StaticaLoadEffect",
    "StaticaLoadPage",
    "StaticaLoadSegment",
    "StaticaProject",
    "StaticaQuantity",
    "StaticaStatus",
    "StaticaSubject",
    "StaticaWarning",
    "cut_text",
    "data_of",
    "parse_check_raw",
    "parse_check_results",
    "parse_idea_reply",
    "parse_loads",
    "parse_project",
    "parse_status",
    "reduce_paths",
]

TEXT_LIMIT = 500
"""Maximum length of free texts stored from an IDEA StatiCa reply (spec 0014 section 4.5, kept)."""

_HOST = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


def cut_text(text: str, limit: int = TEXT_LIMIT) -> str:
    """Return `text` cut to at most `limit` characters."""
    return text if len(text) <= limit else text[:limit]


def _is_absolute_path(value: str) -> bool:
    """True for a POSIX-absolute or Windows-rooted path (a drive-relative path is not absolute)."""
    return PurePosixPath(value).is_absolute() or bool(PureWindowsPath(value).root)


def _basename(value: str) -> str:
    """The base name of an absolute path; Windows and POSIX separators both apply."""
    windows = PureWindowsPath(value)
    if windows.root:
        return windows.name
    return PurePosixPath(value).name


def reduce_paths(value: Any) -> Any:
    """Return `value` with every absolute path string reduced to its base name (paths only, no text cut)."""
    if isinstance(value, str):
        return _basename(value) if _is_absolute_path(value) else value
    if isinstance(value, Mapping):
        return {key: reduce_paths(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [reduce_paths(item) for item in value]
    return value


def _cut_strings(value: Any) -> Any:
    """`value` with every string cut at `TEXT_LIMIT` (kernel messages are handled apart, verbatim)."""
    if isinstance(value, str):
        return cut_text(value)
    if isinstance(value, Mapping):
        return {key: _cut_strings(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_cut_strings(item) for item in value]
    return value


def _structured(value: Any) -> Any:
    """`value` ready for a payload model: paths reduced to base names, free texts cut."""
    return _cut_strings(reduce_paths(value))


def _bad_reply(kind: str, received: object) -> NoReturn:
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"the host reply is not a valid {kind}",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        received=received if isinstance(received, (str, int, float, bool, list, dict, type(None))) else str(received),
    )


class StaticaWarning(BaseModel):
    """One warning of a success envelope (`code`, `message` cut at `TEXT_LIMIT`)."""

    model_config = _HOST

    code: str
    message: str


class ParsedReply(BaseModel):
    """A validated success envelope: the reduced body, its `data`, completeness and warnings."""

    model_config = _HOST

    body: dict[str, Any]
    data: dict[str, Any] | None
    kind: str
    complete: bool
    warnings: tuple[StaticaWarning, ...]


def parse_idea_reply(result: Mapping[str, Any]) -> ParsedReply:
    """Parse an idea-statica-mcp success reply: one JSON envelope with `ok: true`, or raise.

    Raises:
        ContractError: `HOST_ERROR` with host code `UNEXPECTED_REPLY` for an error reply or any other shape.
    """
    raw = extract_raw_reply(result)
    body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
    if raw.is_error or len(raw.texts) != 1 or raw.other_blocks or not isinstance(body, dict):
        _bad_reply("idea-statica-mcp success envelope", "\n".join(raw.texts)[:500])
    kind_value = body.get("kind")
    if body.get("ok") is not True or not isinstance(kind_value, str) or not kind_value:
        _bad_reply("idea-statica-mcp success envelope", kind_value)
    if not isinstance(body.get("summary"), dict):
        _bad_reply("idea-statica-mcp success envelope summary", body.get("summary"))
    data = body.get("data")
    if data is not None and not isinstance(data, dict):
        _bad_reply("idea-statica-mcp success envelope data", data)
    complete = body.get("complete", True)
    if not isinstance(complete, bool):
        _bad_reply("idea-statica-mcp success envelope complete", complete)
    warnings_raw = body.get("warnings", [])
    if not isinstance(warnings_raw, list):
        _bad_reply("idea-statica-mcp success envelope warnings", warnings_raw)
    reduced = reduce_paths(body)
    try:
        warnings = tuple(
            StaticaWarning.model_validate({"code": w["code"], "message": cut_text(str(w["message"]))})
            for w in warnings_raw
            if isinstance(w, dict) and isinstance(w.get("code"), str) and isinstance(w.get("message"), str)
        )
    except KeyError, TypeError, ValueError, ValidationError:
        _bad_reply("idea-statica-mcp success envelope warnings", warnings_raw)
    if len(warnings) != len(warnings_raw):
        _bad_reply("idea-statica-mcp success envelope warnings", warnings_raw)
    return ParsedReply(
        body=reduced,
        data=reduced.get("data"),
        kind=kind_value,
        complete=complete,
        warnings=warnings,
    )


def data_of(parsed: ParsedReply) -> dict[str, Any]:
    """The `data` object of a parsed reply; `UNEXPECTED_REPLY` when the envelope carries none."""
    if parsed.data is None:
        _bad_reply(f"{parsed.kind} data", parsed.kind)
    return parsed.data


class StaticaStatus(BaseModel):
    """`data` of `idea_get_model_status` (tools/core.py `GetModelStatusOutput`); paths reduced."""

    model_config = _HOST

    is_open: StrictBool
    original_path: str | None = None
    working_copy_path: str | None = None
    dirty: StrictBool
    analysis_current: StrictBool
    backend: str
    version: str | None = None
    model_id: str | None = None
    model_revision: StrictInt | None = Field(default=None, ge=0)
    outside_change_detected: StrictBool


class StaticaConnectionBrief(BaseModel):
    """One connection of a project roster (tools/file.py `ConnectionBrief`)."""

    model_config = _HOST

    id: StrictInt
    identifier: str
    name: str
    description: str


class StaticaProject(BaseModel):
    """`data` of `idea_open_project` (tools/file.py `OpenProjectOutput`); paths reduced."""

    model_config = _HOST

    model_id: str
    model_revision: StrictInt = Field(ge=0)
    original_path: str
    working_copy_path: str
    project_name: str
    design_code: str
    connections: list[StaticaConnectionBrief]
    dirty: StrictBool
    analysis_current: StrictBool


class StaticaLoadSegment(BaseModel):
    """One member-end force row in canonical units kN / kN·m (tools/read.py `LoadSegmentOutputItem`).

    The field names are the server's (`nx_kN` and siblings) behind lowercase attributes.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, populate_by_name=True)

    member_id: StrictInt
    position: StrictInt
    nx_kn: float = Field(alias="nx_kN")
    vy_kn: float = Field(alias="vy_kN")
    vz_kn: float = Field(alias="vz_kN")
    mx_knm: float = Field(alias="mx_kNm")
    my_knm: float = Field(alias="my_kNm")
    mz_knm: float = Field(alias="mz_kNm")


class StaticaLoadEffect(BaseModel):
    """One load effect of the loading list, scoped with its parent connection."""

    model_config = _HOST

    name: str
    id: StrictInt | None = None
    active: StrictBool
    segments: list[StaticaLoadSegment]
    connection_id: str
    connection_name: str
    segment_count: StrictInt = Field(ge=0)


class StaticaLoadPage(BaseModel):
    """`data` of `idea_list_load_effects`: one page of load effects with its paging fields."""

    model_config = _HOST

    items: list[StaticaLoadEffect]
    total: StrictInt = Field(ge=0)
    offset: StrictInt = Field(ge=0)
    limit: StrictInt = Field(ge=1)
    has_more: StrictBool


class StaticaQuantity(BaseModel):
    """A unit-bearing host quantity (tools/results.py `VerdictQuantity`)."""

    model_config = _HOST

    value: float
    unit: str


class StaticaSubject(BaseModel):
    """The connection subject of one check item (tools/results.py `VerdictSubject`)."""

    model_config = _HOST

    kind: Literal["connection"] = "connection"
    id: str
    name: str
    component: str
    case: str | None = None


class StaticaCheckItem(BaseModel):
    """One host check item of `idea_get_check_results` (tools/results.py `CheckVerdictItem`).

    `ratio` is the host utilization ratio the verdicts use; the governing percent in the reply summary is
    presentation only (spec 0020 section 4.6).
    """

    model_config = _HOST

    source: str
    check_id: str | None = None
    name: str
    code: str
    subject: StaticaSubject
    demand: StaticaQuantity | None = None
    capacity: StaticaQuantity | None = None
    ratio: float | None = None
    ratio_limit: float | None = None
    status: Literal["PASS", "FAIL", "NOT_APPLICABLE", "ERROR"]


class KernelMessage(BaseModel):
    """One verbatim kernel diagnostic (tools/results.py `KernelMessageOutput`); the message is not cut."""

    model_config = _HOST

    connection_id: str
    code: str
    severity: Literal["error", "warning", "info"]
    message: str


class StaticaCheckConnection(BaseModel):
    """One per-connection check detail of `idea_get_check_results`."""

    model_config = _HOST

    identifier: str
    name: str
    calculated: StrictBool
    passed: StrictBool
    bolts: list[dict[str, Any]]
    plates: list[dict[str, Any]]
    welds: list[dict[str, Any]]
    kernel_messages: list[KernelMessage]


class StaticaCheckResults(BaseModel):
    """`data` of `idea_get_check_results`: verdict items, per-connection details, kernel messages."""

    model_config = _HOST

    items: list[StaticaCheckItem]
    connections: list[StaticaCheckConnection]
    kernel_messages: list[KernelMessage]


def _validate[T: BaseModel](kind: str, payload: Any, model: type[T]) -> T:
    try:
        return model.model_validate(payload)
    except ValidationError, TypeError, ValueError:
        _bad_reply(kind, kind)


def parse_status(payload: Mapping[str, Any]) -> StaticaStatus:
    """The `harness`-side status of `idea_get_model_status` data (paths reduced, texts cut)."""
    return _validate("idea.model_status/1", _structured(dict(payload)), StaticaStatus)


def parse_project(payload: Mapping[str, Any]) -> StaticaProject:
    """The project of `idea_open_project` data (paths reduced, texts cut)."""
    return _validate("idea.project_opened/1", _structured(dict(payload)), StaticaProject)


def parse_loads(payload: Mapping[str, Any]) -> StaticaLoadPage:
    """One page of `idea_list_load_effects` data, segments in canonical kN / kN·m."""
    return _validate("idea.load_effects/1", _structured(dict(payload)), StaticaLoadPage)


def _kernel_messages(raw: object, kind: str) -> list[dict[str, Any]]:
    """Kernel messages validated verbatim: the message text is never cut (spec 0014 kernel rule)."""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes, bytearray)):
        _bad_reply(kind, raw)
    messages: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            _bad_reply(kind, entry)
        messages.append(_validate(kind, dict(entry), KernelMessage).model_dump())
    return messages


def parse_check_results(payload: Mapping[str, Any]) -> StaticaCheckResults:
    """The `data` of `idea_get_check_results`: items and connections cut, kernel messages verbatim."""
    kind = "idea.check_results/1"
    raw = dict(payload)
    top_kernel = _kernel_messages(raw.get("kernel_messages"), kind)
    connections_raw = raw.get("connections")
    if not isinstance(connections_raw, list):
        _bad_reply(kind, connections_raw)
    connections: list[dict[str, Any]] = []
    for entry in connections_raw:
        if not isinstance(entry, Mapping):
            _bad_reply(kind, entry)
        body = {key: value for key, value in entry.items() if key != "kernel_messages"}
        connections.append(
            {**_structured(body), "kernel_messages": _kernel_messages(entry.get("kernel_messages"), kind)}
        )
    structured = {
        "items": _structured(raw.get("items")),
        "connections": connections,
        "kernel_messages": top_kernel,
    }
    return _validate(kind, structured, StaticaCheckResults)


def parse_check_raw(payload: Mapping[str, Any]) -> StaticaCheckResults:
    """Alias of `parse_check_results` under the spec 0014 kind name (the shape is the server's, see module)."""
    return parse_check_results(payload)
