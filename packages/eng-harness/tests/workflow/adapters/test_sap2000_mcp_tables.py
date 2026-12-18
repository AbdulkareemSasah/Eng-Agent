"""SAP2000 database-table readers on the fake (plan 0018 T7; spec 0018 AC20).

Declared table keys become typed readers: the catalog lists the documented keys, and each
declared key reads back its rows with the host working units it was reported in (kN, mm, C),
never converted. Field metadata reads for any listed key; rows of any other key stay an SP-4
gap. The adapter import is inside the helpers so a missing module fails the tests.
"""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource

from eng_harness.errors import NotImplementedGap
from eng_harness.servers import CallEffect, ServerManager

from . import _sap2000_mcp_case as case
from .test_sap2000_mcp_results import _opened, _run_current

_START = 1_700_000_000_000


def _reads(tmp_path: Path, control: Path, clock: FixedClock, key: bytes) -> tuple[Any, SeededIdSource, ServerManager]:
    """The table readers with their server on the single `main` role (the import fails first)."""
    from eng_harness.adapters.sap2000_mcp import _tables as tables

    manager = ServerManager(case.make_sap2000_config(tmp_path, control), tmp_path / "run")
    ids = SeededIdSource(key, clock)

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("sap2000", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return tables.SapMcpTables(call=call, ids=ids), ids, manager


def test_typed_table_reads(tmp_path: Path, control: Path) -> None:
    """AC20: the catalog lists the documented keys and the declared keys read back typed rows."""

    async def body() -> None:
        reads, ids, manager = _reads(tmp_path, control, FixedClock(_START), b"tables")
        async with manager:
            await _opened(manager, tmp_path, control, FixedClock(_START), ids)
            await _run_current(manager, ids)
            catalog = await reads.list_tables()
            assert {entry.key for entry in catalog} == {
                "Base Reactions",
                "Joint Coordinates",
                "Material Properties 01 - General",
                "Grid Lines",
                "Frame Section Properties 02 - Concrete Column",
                "Frame Section Properties 03 - Concrete Beam",
            }
            joints = await reads.read_table("Joint Coordinates")
            assert joints.table_key == "Joint Coordinates"
            assert [row.Joint for row in joints.rows] == ["J1", "J2", "J3", "J4"]
            assert (joints.units.force, joints.units.length, joints.units.temperature) == ("kN", "mm", "C")
            materials = await reads.read_table("Material Properties 01 - General")
            assert [row.Material for row in materials.rows] == ["C30"]
            base = await reads.read_table("Base Reactions")
            assert [row.OutputCase for row in base.rows] == ["Dead", "Live"]
            assert [row.GlobalFZ for row in base.rows] == ["25.0", "25.0"]
            fields = await reads.table_fields("Joint Coordinates")
            assert [field.key for field in fields] == ["Joint", "CoordSys", "XorR", "Y", "Z"]

    anyio.run(body)


def _envelope(data: dict[str, Any], *, kind: str = "sap.table_rows/1") -> dict[str, Any]:
    """A success envelope in the server shape around `data`."""
    return {
        "ok": True,
        "kind": kind,
        "summary": {"count": 1, "offset": 0, "limit": 200, "total": 1},
        "data": data,
        "complete": True,
        "warnings": [],
        "provenance": {
            "tool": "sap2000-mcp/test",
            "tool_version": "0.1.0",
            "host": {"program": "SAP2000", "pid": 4242, "model_id": "mdl_x", "model_revision": 0},
            "started_at": "2026-01-01T00:00:00.000Z",
            "duration_ms": 0,
        },
    }


def _result(body: dict[str, Any], *, error: bool = False) -> Mapping[str, Any]:
    """An MCP result mapping carrying `body` as one JSON text block."""
    return {"content": [{"type": "text", "text": json.dumps(body)}], "isError": error}


def _units() -> dict[str, Any]:
    """The host working units of a `sap_read_table` reply."""
    return {"system": "host_working_units", "force": "kN", "length": "mm", "temperature": "C", "note": "n/a"}


def _row() -> dict[str, Any]:
    """One valid `Joint Coordinates` row in host working units."""
    return {"Joint": "J1", "CoordSys": "Global", "XorR": "0.0", "Y": "0.0", "Z": "0.0"}


def test_tables_paging_and_limit(tmp_path: Path, control: Path) -> None:
    """AC20: a full page is followed past the end; a `LIMIT_EXCEEDED` keeps the received count."""
    from eng_harness.adapters.sap2000_mcp import _tables as tables

    async def paged() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_read_table"
            assert effect is CallEffect.READ
            rows = [_row() for _ in range(tables._TABLE_LIMIT)] if arguments["offset"] == 0 else []
            return _result(
                _envelope(
                    {
                        "items": rows,
                        "table_key": "Joint Coordinates",
                        "selected_cases": [],
                        "selected_combos": [],
                        "units": _units(),
                        "record_count": len(rows),
                    }
                )
            )

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-paged", FixedClock(_START)))
        found = await reads.read_table("Joint Coordinates")
        assert len(found.rows) == tables._TABLE_LIMIT

    anyio.run(paged)

    async def limited() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_read_table"
            if arguments["offset"] == 0:
                rows = [_row() for _ in range(tables._TABLE_LIMIT)]
                return _result(
                    _envelope(
                        {
                            "items": rows,
                            "table_key": "Joint Coordinates",
                            "selected_cases": [],
                            "selected_combos": [],
                            "units": _units(),
                            "record_count": len(rows),
                        }
                    )
                )
            return _result(
                {
                    "ok": False,
                    "error": {"code": "LIMIT_EXCEEDED", "message": "limit 6000 exceeds maximum 5000."},
                },
                error=True,
            )

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-limited", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reads.read_table("Joint Coordinates")
        assert caught.value.detail.code is ErrorCode.LIMIT_EXCEEDED
        assert caught.value.detail.received == tables._TABLE_LIMIT

    anyio.run(limited)

    async def stale() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_read_table"
            if arguments["offset"] == 0:
                rows = [_row() for _ in range(tables._TABLE_LIMIT)]
                return _result(
                    _envelope(
                        {
                            "items": rows,
                            "table_key": "Joint Coordinates",
                            "selected_cases": [],
                            "selected_combos": [],
                            "units": _units(),
                            "record_count": len(rows),
                        }
                    )
                )
            return _result(
                {
                    "ok": False,
                    "error": {
                        "code": "PRECONDITION_FAILED",
                        "message": "Current analysis results are missing.",
                        "precondition": "analysis_current",
                    },
                },
                error=True,
            )

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-stale", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reads.read_table("Joint Coordinates")
        assert caught.value.detail.code is ErrorCode.PRECONDITION_FAILED

    anyio.run(stale)


def test_tables_list_paging_and_envelope_errors(tmp_path: Path, control: Path) -> None:
    """AC20: the catalog and field lists page to the end; a non-success envelope is `UNEXPECTED_REPLY`."""
    from eng_harness.adapters.sap2000_mcp import _tables as tables

    del tmp_path, control

    def _entry(index: int) -> dict[str, Any]:
        return {"key": f"T{index:05d}", "title": f"Table {index}", "import_type": 2, "is_empty": False}

    async def listed() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_list_tables"
            assert effect is CallEffect.READ
            rows = [_entry(index) for index in range(tables._TABLE_LIMIT)] if arguments["offset"] == 0 else []
            return _result(_envelope({"items": rows}, kind="sap.tables/1"))

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-listed", FixedClock(_START)))
        assert len(await reads.list_tables()) == tables._TABLE_LIMIT

    anyio.run(listed)

    async def fields() -> None:
        def _field(index: int) -> dict[str, Any]:
            return {
                "key": f"F{index:05d}",
                "name": f"Field {index}",
                "description": "",
                "units": "",
                "is_importable": True,
            }

        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_get_table_fields"
            assert arguments["table_key"] == "Joint Coordinates"
            rows = [_field(index) for index in range(tables._TABLE_LIMIT)] if arguments["offset"] == 0 else []
            return _result(_envelope({"items": rows, "table_key": "Joint Coordinates"}, kind="sap.table_fields/1"))

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-fields", FixedClock(_START)))
        assert len(await reads.table_fields("Joint Coordinates")) == tables._TABLE_LIMIT

    anyio.run(fields)

    async def refused(body: dict[str, Any]) -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_list_tables"
            return _result(body)

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-refused", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reads.list_tables()
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    missing = _envelope({"items": []}, kind="sap.tables/1")
    del missing["data"]
    anyio.run(refused, missing)
    not_success = _envelope({"items": []}, kind="sap.tables/1")
    not_success["ok"] = False
    anyio.run(refused, not_success)


def test_tables_undeclared_key_is_gap(tmp_path: Path, control: Path) -> None:
    """AC20: rows of a listed key with no typed reader stay an SP-4 gap before anything is sent."""
    from eng_harness.adapters.sap2000_mcp import _tables as tables

    async def body() -> None:
        async def boom(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            raise AssertionError(f"no call must be sent for an undeclared key: {tool}")

        reads = tables.SapMcpTables(call=boom, ids=SeededIdSource(b"tables-gap", FixedClock(_START)))
        with pytest.raises(NotImplementedGap) as caught:
            await reads.read_table("Grid Lines")
        assert caught.value.evidence == ("SP-4", "Grid Lines")

        fields_reads, _, manager = _reads(tmp_path, control, FixedClock(_START), b"tables-fields")
        async with manager:
            listed = await fields_reads.table_fields("Grid Lines")
            assert [field.key for field in listed] == [
                "CoordSys",
                "AxisDir",
                "GridID",
                "XRYZCoord",
                "LineType",
                "LineColor",
                "Visible",
                "BubbleLoc",
            ]

    anyio.run(body)


def test_tables_error_paths(tmp_path: Path, control: Path) -> None:
    """AC20: an unknown table maps the host error, an unknown field is refused, and bad shapes are gaps."""
    from eng_harness.adapters.sap2000_mcp import _tables as tables

    async def body() -> None:
        reads, ids, manager = _reads(tmp_path, control, FixedClock(_START), b"tables-errors")
        async with manager:
            await _opened(manager, tmp_path, control, FixedClock(_START), ids)
            await _run_current(manager, ids)
            with pytest.raises(ContractError) as unknown:
                await reads.table_fields("No Such Table")
            assert unknown.value.detail.code is ErrorCode.HOST_ERROR
            assert unknown.value.detail.host_code == "1"
            base = await reads.read_table("Base Reactions", cases=["Dead"])
            assert base.selected_cases == ("Dead",)
            # Lane 9b: the real server filters rows by the requested OutputCase selection, so only
            # the Dead row returns (the old fake ignored the filter and returned both rows).
            assert [row.OutputCase for row in base.rows] == ["Dead"]
            joints = await reads.read_table("Joint Coordinates")
            assert joints.columns == ("Joint", "CoordSys", "XorR", "Y", "Z")

    anyio.run(body)

    async def malformed(data: dict[str, Any]) -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_read_table"
            return _result(_envelope(data))

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-malformed", FixedClock(_START)))
        with pytest.raises(ContractError) as caught:
            await reads.read_table("Joint Coordinates")
        assert caught.value.detail.code is ErrorCode.HOST_ERROR
        assert caught.value.detail.host_code == "UNEXPECTED_REPLY"

    async def empty_read() -> None:
        async def stub(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
            assert tool == "sap_read_table"
            return _result(_envelope(_read_data(items=[], record_count=0)))

        reads = tables.SapMcpTables(call=stub, ids=SeededIdSource(b"tables-empty", FixedClock(_START)))
        found = await reads.read_table("Joint Coordinates")
        assert found.columns == ()
        assert found.rows == ()

    def _read_data(**overrides: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "items": [_row()],
            "table_key": "Joint Coordinates",
            "selected_cases": [],
            "selected_combos": [],
            "units": _units(),
            "record_count": 1,
        }
        data.update(overrides)
        return data

    anyio.run(malformed, _read_data(items=[{"Joint": "J1"}]))
    anyio.run(malformed, _read_data(items=[{**_row(), "Extra": "1"}]))
    anyio.run(malformed, {"table_key": "Joint Coordinates"})
    anyio.run(malformed, _read_data(items="rows"))
    anyio.run(malformed, _read_data(items=["J1"]))
    anyio.run(malformed, _read_data(units={}))
    anyio.run(malformed, _read_data(selected_cases="Dead"))
    anyio.run(empty_read)
