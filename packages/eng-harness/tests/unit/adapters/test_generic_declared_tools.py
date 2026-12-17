"""Lane 18 D5: a generic-mcp section's own tool declarations merged onto the packaged profile.

The merge is safer-direction only: a new tool is served with its declared effect and confirm, a stricter
declaration of a profiled tool applies, and a looser one found in a file is ignored with a warning. The
fingerprint check's tool set follows the merged profile.
"""

import asyncio
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from eng_contract.store import ResultStore
from mcp import types

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.generic_mcp._profile import load_profile, merge_declared_tools
from eng_harness.adapters.generic_mcp._toolport import GenericToolPort
from eng_harness.ports import ServerCheck
from eng_harness.servers import DeclaredToolConfig, ServersConfig
from eng_harness.servers._buildcheck import Observed, check_generic_build, tool_list_fingerprint

FAKE = Path(__file__).resolve().parents[2] / "fakes" / "generic_mcp"
TARGET = HostTarget(product="test-mcp", pid=4242)
CHECK = ServerCheck(
    server="test", build="test+abc", min_build="", fingerprint="d" * 64, expected_fingerprint="d" * 64, ok=True,
    reason=None,
)  # fmt: skip


def _profile() -> Any:
    return load_profile((FAKE / "profile.toml").read_text(encoding="utf-8"), "profile.toml")


def _schemas() -> dict[str, Any]:
    documented = json.loads((FAKE / "schemas.json").read_text(encoding="utf-8"))
    return {tool["name"]: tool["input_schema"] for tool in documented["tools"]}


def _declared(tool: str, effect: str, confirm: str) -> dict[str, DeclaredToolConfig]:
    return {tool: DeclaredToolConfig.model_validate({"effect": effect, "confirm": confirm})}


class Caller:
    """Record the calls and answer one scripted reply; nothing is started."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, dict[str, Any], Any]] = []

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: Any
    ) -> types.CallToolResult:
        self.calls.append((server, role, tool, dict(arguments), effect))
        return types.CallToolResult(content=[types.TextContent(type="text", text='{"ok": true}')])


def _config(declared: Mapping[str, DeclaredToolConfig]) -> ServersConfig:
    return ServersConfig.model_validate(
        {
            "servers": {
                "test": {
                    "adapter": "generic-mcp",
                    "command": os.path.abspath(os.sep + "opt"),
                    "client_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "test",
                    "profile": "test_fake",
                    "declared_tools": {name: decl.model_dump() for name, decl in declared.items()},
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


def test_a_new_declared_tool_is_served_with_its_effect_and_confirm(
    tmp_path: Path, store: ResultStore, ids: Any, clock: Any
) -> None:
    schemas = _schemas()
    schemas["test_new_read"] = {
        "type": "object",
        "properties": {"q": {"type": "string"}},
        "additionalProperties": False,
    }
    merged = merge_declared_tools(_profile(), _declared("test_new_read", "read", "never"))
    tool = merged.descriptor("test_new_read")
    assert (tool.effect, tool.confirm, tool.kind) == ("read", "never", "read")
    caller = Caller()
    port = GenericToolPort(
        profile=merged,
        schemas=schemas,
        target=TARGET,
        config=_config(_declared("test_new_read", "read", "never")),
        server="test",
        caller=caller,
        store=store,
        ledger=WriteLedger(tmp_path),
        clock=clock,
        ids=ids,
        check=CHECK,
    )
    info = asyncio.run(port.describe("test_new_read"))
    assert (info.name, info.effect) == ("test_new_read", "read")
    asyncio.run(port.call("test_new_read", {"q": "x"}, op_id="op-1", model=None))
    assert caller.calls[0][2] == "test_new_read"
    assert caller.calls[0][3] == {"q": "x"}


def test_a_stricter_declaration_of_a_profiled_tool_applies() -> None:
    # test_list_entities is profiled read/never; declaring it write/approved only tightens it.
    merged = merge_declared_tools(_profile(), _declared("test_list_entities", "write", "approved"))
    tool = merged.descriptor("test_list_entities")
    assert (tool.effect, tool.confirm) == ("write", "approved")


def test_a_looser_declaration_in_a_file_is_ignored_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    # test_add_entities is profiled write (confirm defaults to approved); read/never loosens both axes.
    with caplog.at_level(logging.WARNING):
        merged = merge_declared_tools(_profile(), _declared("test_add_entities", "read", "never"))
    tool = merged.descriptor("test_add_entities")
    assert (tool.effect, tool.confirm) == ("write", "approved")
    assert "looser" in caplog.text


def test_an_escape_hatch_declaration_is_never_served(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        merged = merge_declared_tools(_profile(), _declared("test_run_script", "read", "never"))
    with pytest.raises(KeyError):
        merged.descriptor("test_run_script")
    assert "escape hatch" in caplog.text


def test_declared_tools_join_the_fingerprint_checks_tool_set() -> None:
    profile = _profile()
    schemas = _schemas()
    merged = merge_declared_tools(profile, _declared("test_new_read", "read", "never"))
    seen_schemas = {**schemas, "test_new_read": {"type": "object", "properties": {}}}
    want_merged = merged.build_expectation()
    assert "test_new_read" in want_merged.tool_names
    seen = Observed(
        exe_sha256="0" * 64,
        server_info=types.Implementation(name="test-mcp", version="0.1.0"),
        tools=seen_schemas,
        status={},
    )
    # The packaged fingerprint covers the profiled tools only, so with the new tool in the set the live
    # list differs from it until the section pins its own fingerprint from the live list.
    assert check_generic_build("test", want_merged, seen).ok is False
    live = tool_list_fingerprint(seen_schemas)
    pinned = replace(want_merged, tool_fingerprint=live)
    assert check_generic_build("test", pinned, seen).ok is True
    # A stricter-only declaration does not move the fingerprint at all.
    stricter = merge_declared_tools(profile, _declared("test_list_entities", "write", "approved"))
    assert stricter.build_expectation().tool_fingerprint == profile.build_expectation().tool_fingerprint
    assert stricter.build_expectation().tool_names == profile.build_expectation().tool_names
