"""record_csi.py --details against a fake client (plan 0002 T27; no host program).

The fake client answers the session, state and details calls with canned replies; a
refusal is an error reply, as the real server sends it through record mode.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import types

from eng_harness.servers import CallEffect


def _script() -> Any:
    """The owner's record script, loaded by path (it is not a package module)."""
    path = Path(__file__).resolve().parents[3] / "acceptance" / "scripts" / "record_csi.py"
    spec = importlib.util.spec_from_file_location("record_csi", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ok(body: dict[str, Any], times: int = 1) -> list[tuple[dict[str, Any], bool]]:
    """`times` success replies with `body`."""
    return [(body, False) for _ in range(times)]


class _FakeClient:
    """A canned CSI server: each tool answers its queued replies in order."""

    def __init__(self, replies: dict[str, list[tuple[dict[str, Any], bool]]]) -> None:
        self._replies = {tool: list(queue) for tool, queue in replies.items()}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_tools(self) -> list[Any]:
        return []

    async def call_tool(self, tool: str, arguments: dict[str, Any]) -> types.CallToolResult:
        self.calls.append((tool, arguments))
        queue = self._replies.get(tool)
        if not queue:
            raise AssertionError(f"unscripted call {tool}")
        body, is_error = queue.pop(0)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(body))], isError=is_error
        )


_INFO: dict[str, Any] = {
    "units": "kN_m_C",
    "locked": False,
    "object_counts": {},
    "program_version": "22.0.0",
}


def _state_replies(
    frames: list[dict[str, Any]], table_reads: int
) -> dict[str, list[tuple[dict[str, Any], bool]]]:
    """Canned replies for the session and the ETABS state read; `table_reads` table reads follow it."""
    replies = {
        "csi_status": _ok({}),
        "csi_launch": _ok({"pid": 4242}),
        "csi_open_model": _ok({}),
        "csi_model_info": _ok(_INFO, 2),
        "csi_exit": _ok({}),
        # Six state reads, then the details reads of the test.
        "csi_db_table_read": _ok({"rows": [], "truncated": False}, 6 + table_reads),
    }
    lists = {
        "csi_list_stories": [],
        "csi_list_grids": [],
        "csi_list_frames": frames,
        "csi_list_areas": [],
        "csi_list_load_patterns": [],
        "csi_list_load_combos": [],
        "csi_list_area_sections": [],
    }
    for tool, items in lists.items():
        replies[tool] = _ok({"items": items, "truncated": False})
    return replies


def _frame_rows(count: int) -> list[dict[str, Any]]:
    """`count` mappable frame list rows named F0 and on."""
    return [
        {"name": f"F{i}", "section": "S1", "point1": [0.0, 0.0, 0.0], "point2": [0.0, 0.0, 3000.0]}
        for i in range(count)
    ]


def test_details_records_frame_batches_and_material_tables() -> None:
    """--details batches csi_frame_details under kN_mm_C and reads each Material table's fields and rows."""
    module = _script()
    tables = [
        {"key": "Material Properties - General", "title": "Material Properties - General"},
        {"key": "Material Properties - Concrete Data", "title": "Material Properties - Concrete Data"},
        {"key": "Joint Assignments - Restraints", "title": "Joint Assignments - Restraints"},
    ]  # fmt: skip
    replies = _state_replies(_frame_rows(102), table_reads=2)
    replies["csi_frame_details"] = _ok({"details": []}, 3)
    replies["csi_list_materials"] = _ok({"items": [{"name": "C30", "type": "Concrete"}]})
    replies["csi_db_tables_list"] = _ok({"tables": tables})
    replies["csi_db_table_fields"] = _ok({"fields": ["Material"]}, 2)
    client = _FakeClient(replies)

    async def session() -> None:
        await module._session(client, Path("copy.EDB"), None, product="ETABS", details=True)

    anyio.run(session)

    tools = [tool for tool, _ in client.calls]
    assert tools.count("csi_list_frames") == 1  # reused from the state read, not listed again
    model_info_at = [i for i, (tool, _) in enumerate(client.calls) if tool == "csi_model_info"]
    details_at = [
        i
        for i, (tool, _) in enumerate(client.calls)
        if tool in {"csi_frame_details", "csi_list_materials", "csi_db_tables_list"}
    ]
    assert len(model_info_at) == 2
    assert [client.calls[i][0] for i in details_at] == [
        "csi_frame_details",
        "csi_frame_details",
        "csi_frame_details",
        "csi_list_materials",
        "csi_db_tables_list",
    ]
    assert details_at[0] > model_info_at[1]  # the details read runs after the state read
    batches = [args for tool, args in client.calls if tool == "csi_frame_details"]
    assert [args["frames"] for args in batches] == [
        [f"F{i}" for i in range(0, 50)],
        [f"F{i}" for i in range(50, 100)],
        [f"F{i}" for i in range(100, 102)],
    ]
    assert all(args["units"] == "kN_mm_C" for args in batches)
    assert all(args["target"] == {"product": "ETABS", "pid": 4242} for args in batches)
    assert tools.count("csi_list_materials") == 1
    assert tools.count("csi_db_tables_list") == 1
    fields = [args["table"] for tool, args in client.calls if tool == "csi_db_table_fields"]
    assert fields == ["Material Properties - General", "Material Properties - Concrete Data"]
    reads = [
        (args["table"], args["row_limit"])
        for tool, args in client.calls
        if tool == "csi_db_table_read"
    ]
    assert reads[-2:] == [
        ("Material Properties - General", 2000),
        ("Material Properties - Concrete Data", 2000),
    ]
    assert tools[-1] == "csi_exit"

    # When the state read did not list frames, the details read lists them itself.
    listed = _FakeClient(
        {
            "csi_list_frames": _ok({"items": [{"name": "F1"}]}),
            "csi_frame_details": _ok({}),
            "csi_list_materials": _ok({"items": []}),
            "csi_db_tables_list": _ok({"tables": [{"key": "Material Properties - General"}]}),
            "csi_db_table_fields": _ok({"fields": []}),
            "csi_db_table_read": _ok({"rows": [], "truncated": False}),
        }
    )

    async def explicit() -> None:
        async def call(
            tool: str, arguments: dict[str, Any], effect: CallEffect
        ) -> dict[str, Any]:
            return await module._body(listed, tool, arguments)

        await module._record_details(call, {"target": {"product": "ETABS", "pid": 7}}, None)

    anyio.run(explicit)
    assert [tool for tool, _ in listed.calls].index("csi_list_frames") < [
        tool for tool, _ in listed.calls
    ].index("csi_frame_details")


def test_details_refusal_raises_refused_error() -> None:
    """A refused details call raises RefusedError, after recording it, and the instance is still ended."""
    module = _script()
    replies = _state_replies(_frame_rows(3), table_reads=0)
    replies["csi_frame_details"] = [({"code": "timeout", "message": "timed out"}, True)]
    client = _FakeClient(replies)

    async def session() -> None:
        await module._session(client, Path("copy.EDB"), None, product="ETABS", details=True)

    with pytest.raises(module.RefusedError, match="csi_frame_details"):
        anyio.run(session)
    tools = [tool for tool, _ in client.calls]
    assert "csi_db_tables_list" not in tools  # the refusal stops the details read
    assert tools[-1] == "csi_exit"  # the finally still ends the launched instance
