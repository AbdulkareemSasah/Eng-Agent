"""`etabs_read_model_state` and `etabs_read_analysis_messages` (plan 0016 T10; spec 0016 AC22 to AC24, §4.10).

Both tools are adapter-local (spec 0016 §4.10): the first composes the T4 reader, the second reads the host's
analysis-messages table through `etabs_read_table`. Each part is stored as its own result; the answer of the
first is the model status (its summary holds the other references), of the second the messages. The model-state
read runs against the synthetic fake as a real process; the message and error paths use a canned stub caller, so
they run on Windows too. On machines without /proc the fake-driven test fails; the lead runs it on Linux.
The adapter imports are inside the tests so a missing module fails the test.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import ResultStore
from mcp import types

from eng_harness.servers import CallEffect

STATUS_KIND = "harness.csi_model_status/1"  # the carried status kind (spec 0016 §4.10, A1)
MESSAGES_KIND = "harness.etabs_analysis_messages/1"  # the new T10 kind, rows as read
MODEL_PARTS = {  # summary key: stored kind of `etabs_read_model_state` (spec 0016 §4.10)
    "stories": "model.stories/1",
    "grids": "model.grid_system/1",
    "frames": "model.frame_placements/1",
    "areas": "model.area_placements/1",
    "sections": "model.sections/1",
    "materials": "model.materials/1",
    "loads": "model.load_set/1",
    "restraints": "model.joint_restraints/1",
}
MESSAGES_TABLE = "Analysis Messages"  # the host's messages table key (pinned by the §12 live check)
TABLE_LIMIT = 5000  # the server maximum the composed reads send (spec 0016 §4.5 Q2)

_STATUS_DATA = {  # a minimal status the T4 mapping accepts
    "model_id": "mdl_0001",
    "model_revision": 7,
    "dirty": False,
    "locked": False,
    "analysis_current": False,
    "units_verified": True,
    "units": "kN_m_C",
    "object_counts": {"stories": 1},
    "version": "22.0.0",
    "model_path": "C:\\models\\state.EDB",
}
_STORY = {  # one positive-height story: the reader maps every list, so the status test needs only this
    "name": "S1",
    "elevation_mm": 0.0,
    "height_mm": 3500.0,
    "is_master": True,
    "similar_to": "",
}


def _dump(body: dict[str, Any]) -> types.CallToolResult:
    """A success `CallToolResult` carrying the etabs-mcp success envelope `body`."""
    return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(body))])


def _ok(data: dict[str, Any], summary: dict[str, Any] | None = None) -> types.CallToolResult:
    """A success envelope dump with `data` and a non-truncated `summary` unless told otherwise."""
    return _dump({"ok": True, "summary": {"truncated": False, **(summary or {})}, "data": data})


def _port(caller: Any, store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource) -> Any:
    """The `EtabsToolPort` over a canned caller (imported late so a missing module fails the test)."""
    from eng_harness.adapters._ledger import WriteLedger
    from eng_harness.adapters.etabs_mcp._errors import EtabsErrorMapper
    from eng_harness.adapters.etabs_mcp._reconcile import EtabsReconciler
    from eng_harness.adapters.etabs_mcp._tools import EtabsToolPort

    from .test_etabs_edits import CHECK, _Binder, _stub_config, _StubCaller

    return EtabsToolPort(
        binder=_Binder(),
        config=_stub_config(),
        server="etabs_mcp",
        caller=_StubCaller(caller),
        store=store,
        ledger=WriteLedger(run_dir),
        clock=clock,
        ids=ids,
        check=CHECK,
        errors=EtabsErrorMapper(ids),
        reconciler=EtabsReconciler(),
    )


def test_model_state_parts_and_kinds(
    tmp_path: Path,
    control: Path,
    store: ResultStore,
    run_dir: Path,
    clock: FixedClock,
    ids: SeededIdSource,
) -> None:
    """AC22: the composed read stores the eight neutral kinds and the status, each as its own result."""
    from .test_etabs_analysis import _run
    from .test_etabs_state import _seed_kinds

    async def body(rig: Any) -> None:
        info = await rig.port.describe("etabs_read_model_state")
        assert (info.effect, info.action, info.model_param) == ("read", "plain", "model")
        assert rig.port.supports_reconcile("etabs_read_model_state") is False
        answer = await rig.port.call("etabs_read_model_state", {"model": "m"}, op_id="op-rs-1", model="m")
        assert isinstance(answer, SuccessEnvelope), answer
        assert answer.kind == STATUS_KIND
        assert answer.provenance.tool == "etabs-mcp/etabs_read_model_state"
        assert set(answer.summary) == set(MODEL_PARTS)
        for key, kind in MODEL_PARTS.items():
            ref = answer.summary[key]
            assert isinstance(ref, str)
            assert rig.store.get(ref).kind == kind, key
        assert rig.store.get(answer.result_id).complete
        stories: Any = rig.store.payload(str(answer.summary["stories"]))
        assert [row["name"] for row in stories["stories"]] == ["S1", "S2", "S3"]
        frames = {row["id"]: row for row in rig.store.payload(str(answer.summary["frames"]))["frames"]}
        assert [(name, frames[name]["kind"]) for name in sorted(frames)] == [
            ("F1", "column"),
            ("F2", "column"),
            ("F3", "beam"),
            ("F4", "brace"),
            ("F5", "other"),
        ]
        sections = rig.store.payload(str(answer.summary["sections"]))
        frame_sections = {row["name"]: row for row in sections["frame_sections"]}
        assert frame_sections["B30x60"]["shape"] == {"type": "rectangular", "b_mm": 300.0, "h_mm": 600.0}
        materials = {row["name"]: row for row in rig.store.payload(str(answer.summary["materials"]))["materials"]}
        assert materials["C30"]["fc_MPa"] == 30.0
        assert rig.store.payload(str(answer.summary["status"])) == {
            "units": "kN_m_C",
            "locked": False,
            "object_counts": {
                "stories": 3,
                "grids": 1,
                "joints": 6,
                "frames": 5,
                "areas": 1,
                "materials": 4,
                "frame_sections": 4,
                "area_sections": 2,
                "load_patterns": 5,
                "load_cases": 2,
                "load_combinations": 4,
            },
            "program_version": "22.0.0",
            "file_name": "state.EDB",
        }
        assert answer.data == rig.store.payload(answer.result_id)
        for _role, _tool, arguments in rig.recorder.sent:
            assert "target" not in arguments  # the server binds its instance at startup (spec 0016 §4.3)
            assert "model" not in arguments
        assert {tool for _role, tool, _arguments in rig.recorder.sent} == {
            "etabs_get_model_status",
            "etabs_list_stories",
            "etabs_list_grids",
            "etabs_list_joints",
            "etabs_list_frames",
            "etabs_get_frame_details",
            "etabs_list_areas",
            "etabs_get_area_details",
            "etabs_list_frame_sections",
            "etabs_list_area_sections",
            "etabs_list_materials",
            "etabs_list_load_patterns",
            "etabs_list_load_cases",
            "etabs_list_load_combinations",
            "etabs_get_assigned_loads",
        }

    _run(tmp_path, control, store, run_dir, clock, ids, _seed_kinds(), body)


def test_analysis_messages_stored(store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource) -> None:
    """AC23: the host's analysis-messages table, read through `etabs_read_table`, stored rows as read."""
    columns = ["Severity", "Message"]
    rows = [["Warning", "first"], ["Error", "second"]]
    sent: list[tuple[str, dict[str, Any]]] = []

    async def call(
        server: str, role: str, tool: str, arguments: dict[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        assert (server, role, effect) == ("etabs_mcp", "main", CallEffect.READ)
        sent.append((tool, dict(arguments)))
        assert tool == "etabs_read_table"
        assert arguments == {"table": MESSAGES_TABLE, "offset": 0, "limit": TABLE_LIMIT}
        return _ok(
            {"table": MESSAGES_TABLE, "columns": columns, "rows": rows, "record_count": 2},
            {"table": MESSAGES_TABLE, "count": 2, "total": 2, "truncated": False},
        )

    async def scenario() -> None:
        port = _port(call, store, run_dir, clock, ids)
        info = await port.describe("etabs_read_analysis_messages")
        assert (info.effect, info.action, info.model_param) == ("read", "plain", "model")
        assert port.supports_reconcile("etabs_read_analysis_messages") is False
        answer = await port.call("etabs_read_analysis_messages", {"model": "m"}, op_id="op-rm-1", model="m")
        assert isinstance(answer, SuccessEnvelope), answer
        assert answer.kind == MESSAGES_KIND
        assert answer.provenance.tool == "etabs-mcp/etabs_read_analysis_messages"
        assert answer.summary == {}
        assert store.payload(answer.result_id) == {"table": MESSAGES_TABLE, "columns": columns, "rows": rows}

    anyio.run(scenario)
    assert sent == [("etabs_read_table", {"table": MESSAGES_TABLE, "offset": 0, "limit": TABLE_LIMIT})]


def test_truncated_and_missing_rows(store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource) -> None:
    """AC24: a table cut at the page cap gives `LIMIT_EXCEEDED`; a reply without rows gives `HOST_ERROR`."""
    from eng_harness.adapters.etabs_mcp._read_state_tool import MESSAGES, READ_TOOLS

    assert set(READ_TOOLS) == {"etabs_read_model_state", "etabs_read_analysis_messages"}

    def table_call(data: dict[str, Any], summary: dict[str, Any], seen: list[dict[str, Any]]) -> Any:
        async def call(
            server: str, role: str, tool: str, arguments: dict[str, Any], effect: CallEffect
        ) -> types.CallToolResult:
            seen.append(dict(arguments))
            assert tool == "etabs_read_table"
            return _ok(data, summary)

        return call

    async def scenario() -> None:
        seen: list[dict[str, Any]] = []
        port = _port(
            table_call(
                {
                    "table": MESSAGES,
                    "columns": ["Severity"],
                    "rows": [["Warning", f"message {n}"] for n in range(TABLE_LIMIT)],
                    "record_count": TABLE_LIMIT + 1,
                },
                {"table": MESSAGES, "count": TABLE_LIMIT, "total": TABLE_LIMIT + 1, "truncated": True},
                seen,
            ),
            store,
            run_dir,
            clock,
            ids,
        )
        truncated = await port.call("etabs_read_analysis_messages", {"model": "m"}, op_id="op-rm-2", model="m")
        assert isinstance(truncated, FailureEnvelope), truncated
        assert truncated.error.code is ErrorCode.LIMIT_EXCEEDED
        assert truncated.error.message == f"{MESSAGES} was truncated at {TABLE_LIMIT} rows"
        assert truncated.error.received == TABLE_LIMIT
        assert seen == [{"table": MESSAGES, "offset": 0, "limit": TABLE_LIMIT}]

        async def grids_without_items(
            server: str, role: str, tool: str, arguments: dict[str, Any], effect: CallEffect
        ) -> types.CallToolResult:
            if tool == "etabs_get_model_status":
                return _ok(dict(_STATUS_DATA))
            if tool == "etabs_list_stories":
                return _ok({"items": [dict(_STORY)]})
            assert tool == "etabs_list_grids"
            return _ok({})  # the reply has no rows

        port = _port(grids_without_items, store, run_dir, clock, ids)
        missing = await port.call("etabs_read_model_state", {"model": "m"}, op_id="op-rs-2", model="m")
        assert isinstance(missing, FailureEnvelope), missing
        assert missing.error.code is ErrorCode.HOST_ERROR
        assert missing.error.host_code == "UNEXPECTED_REPLY"

        for name, data in (
            ("rows", {"table": MESSAGES, "columns": ["Severity"]}),
            ("columns", {"table": MESSAGES, "rows": [["Warning"]]}),
            ("rows", {"table": MESSAGES, "columns": ["Severity"], "rows": [["Warning"], "oops"]}),
        ):
            port = _port(table_call(dict(data), {"truncated": False}, []), store, run_dir, clock, ids)
            answer = await port.call("etabs_read_analysis_messages", {"model": "m"}, op_id=f"op-rm-{name}", model="m")
            assert isinstance(answer, FailureEnvelope), (name, answer)
            assert answer.error.code is ErrorCode.HOST_ERROR
            assert answer.error.host_code == "UNEXPECTED_REPLY"
            assert answer.error.host_method == "etabs_read_table"
            assert answer.error.field == name
            assert answer.error.retryable is False

    anyio.run(scenario)


def test_arguments_are_checked(store: ResultStore, run_dir: Path, clock: FixedClock, ids: SeededIdSource) -> None:
    """An argument the tools do not have is refused before any host call, as is a tool outside the allowlist."""
    sent: list[tuple[str, str]] = []

    async def call(
        server: str, role: str, tool: str, arguments: dict[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        sent.append((server, tool))
        raise AssertionError(f"no host call is sent for {tool}")

    async def scenario() -> None:
        port = _port(call, store, run_dir, clock, ids)
        for tool in ("etabs_read_model_state", "etabs_read_analysis_messages"):
            info = await port.describe(tool)
            assert (info.effect, info.action, info.model_param) == ("read", "plain", "model")
            answer = await port.call(tool, {"model": "m", "limit": 5}, op_id=f"op-arg-{tool}", model="m")
            assert isinstance(answer, FailureEnvelope), answer
            assert answer.error.code is ErrorCode.INVALID_ARGUMENT
        missing = await port.call("etabs_no_such_read", {"model": "m"}, op_id="op-arg-missing", model="m")
        assert isinstance(missing, FailureEnvelope), missing
        assert missing.error.code is ErrorCode.INVALID_ARGUMENT

    anyio.run(scenario)
    assert sent == []
