"""SAP2000 database-table readers (plan 0018 T7; spec 0018 AC20).

`sap_list_tables` lists the documented catalog, `sap_get_table_fields` returns the declared field
metadata of any listed table, and `sap_read_table` reads the rows of a declared key into its typed
model. Row values stay exactly as the host reports them in host working units (kN, mm, C, per the
reply's `units` block); the server does not convert them and neither does this reader (conversion
belongs to the callers, as in `csi/_tables.py`). A key with no typed model stays `NotImplementedGap`
(SP-4, spec 0018 section 4.13): table-backed reads and edits without a typed reader are gaps until
the owner records their keys. There is no write path (owner decision D-03). Reads page to the end;
a `LIMIT_EXCEEDED` keeps the count received so far. Errors map through the session path of
`_errors` (`UNEXPECTED_REPLY` for a reply without its sections).
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import wraps
from typing import Any, NoReturn

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import IdSource
from eng_contract.mcp import extract_raw_reply
from pydantic import BaseModel, ConfigDict

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply
from eng_harness.errors import NotImplementedGap
from eng_harness.servers import CallEffect

__all__ = [
    "DECLARED_TABLES",
    "BaseReactionRow",
    "JointCoordinatesRow",
    "MaterialGeneralRow",
    "SapMcpTables",
    "TableEntry",
    "TableField",
    "TableRead",
    "TableUnits",
    "parse_table_fields",
    "parse_table_list",
    "parse_table_read",
]

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]
"""One tool call returning the raw MCP result in JSON mode (`model_dump(by_alias=True, mode="json")`)."""

_TABLE_LIMIT = 5000  # the server maximum (tools/tables.py MAX_LIMIT): page to the end with short pages

_JOINT_COORDINATES = "Joint Coordinates"
_MATERIAL_GENERAL = "Material Properties 01 - General"
_BASE_REACTIONS = "Base Reactions"
DECLARED_TABLES = frozenset({_JOINT_COORDINATES, _MATERIAL_GENERAL, _BASE_REACTIONS})
"""Table keys with a typed reader (spec 0018 AC20); every other listed key stays an SP-4 gap."""

_UNDECLARED = "table {key!r} has no typed reader; table-backed reads stay a gap until its keys are recorded (SP-4)"
"""Gap message for `read_table` of a key outside `DECLARED_TABLES` (spec 0018 section 6)."""


class TableEntry(BaseModel):
    """One row of the `sap_list_tables` catalog."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    title: str
    import_type: int
    is_empty: bool


class TableField(BaseModel):
    """One declared field of `sap_get_table_fields`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    name: str
    description: str
    units: str
    is_importable: bool


class TableUnits(BaseModel):
    """The working units a `sap_read_table` reply names its values in (never converted)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    system: str
    force: str
    length: str
    temperature: str
    note: str


class JointCoordinatesRow(BaseModel):
    """One `Joint Coordinates` row: host strings in host working units (mm)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    Joint: str
    CoordSys: str
    XorR: str
    Y: str
    Z: str


class MaterialGeneralRow(BaseModel):
    """One `Material Properties 01 - General` row: descriptive host strings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    Material: str
    Type: str
    Grade: str
    SymType: str
    TempDepend: str
    Color: str
    GUID: str
    Notes: str


class BaseReactionRow(BaseModel):
    """One `Base Reactions` row: host strings in host working units (kN)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    OutputCase: str
    CaseType: str
    GlobalFX: str
    GlobalFY: str
    GlobalFZ: str


class TableRead[RowT: BaseModel](BaseModel):
    """`sap_read_table` as read: the typed rows with the selection and units they were read in."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    table_key: str
    columns: tuple[str, ...]
    rows: tuple[RowT, ...]
    selected_cases: tuple[str, ...] = ()
    selected_combos: tuple[str, ...] = ()
    units: TableUnits


def _bad_reply(field: str, received: object, message: str = "") -> NoReturn:
    raise ContractError(
        ErrorCode.HOST_ERROR,
        message or f"the host reply field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
        received=received,
    )


def _mapped[**P, R](mapper: Callable[P, R]) -> Callable[P, R]:
    """`mapper` with a missing or unusable reply value raised as `UNEXPECTED_REPLY`, no bare error."""

    @wraps(mapper)
    def run(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return mapper(*args, **kwargs)
        except ContractError:
            raise
        except KeyError as error:
            _bad_reply("rows", None, f"{mapper.__name__}: the host reply has no field {error.args[0]}")
        except AttributeError, TypeError, ValueError:
            _bad_reply("rows", None, f"{mapper.__name__}: a value of the host reply cannot be mapped")

    return run


def _str_list(value: object, *, field: str) -> tuple[str, ...]:
    """A reply list of strings; anything else is `UNEXPECTED_REPLY`."""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        _bad_reply(field, value)
    return tuple(value)


def _items(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The `items` list of dicts of a table reply; `UNEXPECTED_REPLY` for any other shape."""
    items = data["items"]  # a missing key raises through the calling `@_mapped` parser
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        _bad_reply("items", data.get("items"))
    return items


@_mapped
def parse_table_list(data: Mapping[str, Any]) -> list[TableEntry]:
    """The catalog entries of a `sap_list_tables` reply; `UNEXPECTED_REPLY` for any other shape."""
    return [TableEntry.model_validate(item) for item in _items(data)]


@_mapped
def parse_table_fields(data: Mapping[str, Any]) -> list[TableField]:
    """The declared fields of a `sap_get_table_fields` reply; `UNEXPECTED_REPLY` for any other shape."""
    return [TableField.model_validate(item) for item in _items(data)]


@_mapped
def _read_of[RowT: BaseModel](model: type[RowT], table_key: str, data: Mapping[str, Any]) -> TableRead[RowT]:
    """The typed rows of a `sap_read_table` reply (full rows only: column filtering would untype them)."""
    items = _items(data)
    rows = tuple(model.model_validate(item) for item in items)
    seen = tuple(dict.fromkeys(key for item in items if isinstance(item, dict) for key in item))
    return TableRead(
        table_key=table_key,
        columns=seen,
        rows=tuple(rows),
        selected_cases=_str_list(data.get("selected_cases", []), field="selected_cases"),
        selected_combos=_str_list(data.get("selected_combos", []), field="selected_combos"),
        units=TableUnits.model_validate(data["units"]),
    )


def parse_table_read(
    table_key: str, data: Mapping[str, Any]
) -> TableRead[JointCoordinatesRow] | TableRead[MaterialGeneralRow] | TableRead[BaseReactionRow]:
    """The typed read of a declared key; an undeclared key is the SP-4 `NotImplementedGap` before any call."""
    if table_key == _JOINT_COORDINATES:
        return _read_of(JointCoordinatesRow, table_key, data)
    if table_key == _MATERIAL_GENERAL:
        return _read_of(MaterialGeneralRow, table_key, data)
    if table_key == _BASE_REACTIONS:
        return _read_of(BaseReactionRow, table_key, data)
    raise NotImplementedGap(_UNDECLARED.format(key=table_key), evidence=("SP-4", table_key))


_DETAIL_FIELDS = ("incident_id", "host_code", "host_method", "precondition", "hint", "field", "op_id")
"""ErrorDetail fields carried onto the raised `ContractError`, as in `_session_ops`."""


class SapMcpTables:
    """Database-table readers through `call` on the single role of the sap2000-mcp server."""

    def __init__(self, *, call: HostCall, ids: IdSource) -> None:
        self._call = call
        self._ids = ids

    async def list_tables(self) -> list[TableEntry]:
        """Every table of the catalog, paged to the end."""
        rows: list[TableEntry] = []
        offset = 0
        while True:
            page = parse_table_list(
                await self._data("sap_list_tables", {"offset": offset, "limit": _TABLE_LIMIT}, CallEffect.READ)
            )
            rows.extend(page)
            if len(page) < _TABLE_LIMIT:
                return rows
            offset += len(page)

    async def table_fields(self, table_key: str) -> list[TableField]:
        """The declared fields of any listed table, paged to the end."""
        rows: list[TableField] = []
        offset = 0
        while True:
            page = parse_table_fields(
                await self._data(
                    "sap_get_table_fields",
                    {"table_key": table_key, "offset": offset, "limit": _TABLE_LIMIT},
                    CallEffect.READ,
                )
            )
            rows.extend(page)
            if len(page) < _TABLE_LIMIT:
                return rows
            offset += len(page)

    async def read_table(
        self,
        table_key: str,
        *,
        cases: Sequence[str] | None = None,
        combos: Sequence[str] | None = None,
    ) -> TableRead[JointCoordinatesRow] | TableRead[MaterialGeneralRow] | TableRead[BaseReactionRow]:
        """The typed rows of a declared key with the case/combo selection passed through to the server."""
        if table_key not in DECLARED_TABLES:
            raise NotImplementedGap(_UNDECLARED.format(key=table_key), evidence=("SP-4", table_key))
        return parse_table_read(
            table_key,
            await self._paged(
                "sap_read_table",
                {"table_key": table_key, "cases": list(cases or []), "combos": list(combos or [])},
                CallEffect.READ,
            ),
        )

    async def _data(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """The `data` section of a success reply; errors raise through the session-path mapping."""
        raw = await self._call(tool, arguments, effect)
        reply: ErrorReply | None = parse_sap_error_reply(raw)
        if reply is not None:
            detail = SapErrorMapper(self._ids).map(reply, effect=effect, tool=tool, op_id="")
            extra = {name: getattr(detail, name) for name in _DETAIL_FIELDS if getattr(detail, name) is not None}
            raise ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)
        body = extract_raw_reply(raw)
        data = body.json_texts[0] if len(body.json_texts) == 1 else None
        if len(body.texts) != 1 or body.other_blocks or not isinstance(data, dict):
            _bad_reply(tool, None, f"{tool}: the host reply is not a success")
        if data.get("ok") is not True:
            _bad_reply(tool, data.get("ok"), f"{tool}: the host reply is not a success")
        sections = data.get("data")
        if not isinstance(sections, dict):
            _bad_reply(tool, None, f"{tool}: the host reply has no data section")
        return sections

    async def _paged(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """One page per call, merged into a single `data` section; a `LIMIT_EXCEEDED` keeps the received rows."""
        merged: dict[str, Any] = {}
        received = 0
        offset = 0
        while True:
            try:
                data = await self._data(tool, {**arguments, "offset": offset, "limit": _TABLE_LIMIT}, effect)
            except ContractError as error:
                if error.detail.code is not ErrorCode.LIMIT_EXCEEDED:
                    raise
                raise ContractError(
                    ErrorCode.LIMIT_EXCEEDED,
                    f"{tool} exceeded its page limit after {received} received rows",
                    received=received,
                ) from error
            rows = data.get("items")
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                _bad_reply(tool, rows, f"{tool}: the host reply has no row items")
            received += len(rows)
            merged = data if not merged else {**data, "items": [*merged["items"], *rows]}
            if len(rows) < _TABLE_LIMIT:
                return merged
            offset += len(rows)
