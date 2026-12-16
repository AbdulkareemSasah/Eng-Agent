"""B-990 (spec 0022 section 4.7): declared path arguments are gated to the run folder and workspace.

The port is built over the packaged dxf-mcp profile and the documented schemas snapshot, behind a
recording fake caller, so nothing is started. Every path-taking tool in the dxf profile is refused a
path outside the allowed roots with nothing sent, journaled or previewed.
"""

import asyncio
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from eng_contract.envelope import FailureEnvelope, SuccessEnvelope
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.store import ResultStore
from mcp import types

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.generic_mcp._profile import load_profile
from eng_harness.adapters.generic_mcp._toolport import GenericToolPort
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServersConfig

PACKAGE_ROOT = Path(__file__).resolve().parents[3]
TARGET = HostTarget(product="dxf-mcp", pid=4242)
SHA = "d" * 64
CHECK = ServerCheck(
    server="dxf", build="test+abc", min_build="", fingerprint=SHA, expected_fingerprint=SHA, ok=True, reason=None,
)  # fmt: skip


class FakeCaller:
    """Record each host call; answer one scripted reply."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, dict[str, Any], CallEffect]] = []

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        self.calls.append((server, role, tool, dict(arguments), effect))
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps({"ok": True}))])


def _dxf_profile() -> Any:
    """The packaged dxf-mcp profile."""
    path = PACKAGE_ROOT / "src" / "eng_harness" / "adapters" / "generic_mcp" / "profiles" / "dxf_mcp.toml"
    return load_profile(path.read_text(encoding="utf-8"), "dxf_mcp.toml")


def _dxf_schemas() -> dict[str, Any]:
    """The documented dxf-mcp input schemas at the pinned commit."""
    raw = json.loads((PACKAGE_ROOT / "tests" / "contract" / "dxf_mcp_schemas.json").read_text(encoding="utf-8"))
    return {tool["name"]: tool["input_schema"] for tool in raw["tools"]}


def _config() -> ServersConfig:
    """One generic-mcp section naming the packaged dxf profile."""
    return ServersConfig.model_validate(
        {
            "servers": {
                "dxf": {
                    "adapter": "generic-mcp",
                    "command": os.path.abspath(os.sep + "opt"),
                    "client_grace_s": 5,
                    "max_restarts_per_run": 1,
                    "shutdown_grace_s": 5,
                    "build": {"version": "0.1.0"},
                    "host_key": "dxf",
                    "profile": "dxf_mcp",
                    "roles": {"main": {"classes": ["session", "call", "long"], "call_timeout_s": 30}},
                }
            }
        }
    )


class Rig:
    """A dxf GenericToolPort behind a recording caller, gated to a run folder and a workspace."""

    def __init__(self, tmp_path: Path, store: ResultStore, ids: Any, clock: Any) -> None:
        self.run_dir = tmp_path / "run"
        self.workspace = tmp_path / "ws"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.ledger = WriteLedger(self.run_dir)
        self.caller = FakeCaller()
        self.port = GenericToolPort(
            profile=_dxf_profile(),
            schemas=_dxf_schemas(),
            target=TARGET,
            config=_config(),
            server="dxf",
            caller=self.caller,
            store=store,
            ledger=self.ledger,
            clock=clock,
            ids=ids,
            check=CHECK,
            allowed_roots=(self.run_dir, self.workspace),
        )

    def call(self, tool: str, args: dict[str, Any], **over: Any) -> Any:
        return asyncio.run(self.port.call(tool, args, op_id="op-1", model=None, **over))


@pytest.fixture
def rig(tmp_path: Path, store: ResultStore, ids: Any, clock: Any) -> Rig:
    return Rig(tmp_path, store, ids, clock)


def _path_cases() -> list[tuple[str, str]]:
    """Every (tool, declared path parameter) of the packaged dxf profile."""
    return [(tool.name, param) for tool in _dxf_profile().tools for param in tool.path_params]


@pytest.mark.parametrize(("tool", "param"), _path_cases(), ids=[f"{t}-{p}" for t, p in _path_cases()])
def test_outside_path_refused_for_every_dxf_path_tool(rig: Rig, tmp_path: Path, tool: str, param: str) -> None:
    """A path outside the run folder and the workspace is INVALID_ARGUMENT naming the parameter; nothing
    is sent or journaled, for every path-taking tool in the dxf profile."""
    outside = str(tmp_path / "outside" / "plan.dxf")
    envelope = rig.call(tool, {param: outside})
    assert isinstance(envelope, FailureEnvelope)
    assert envelope.error.code is ErrorCode.INVALID_ARGUMENT
    assert envelope.error.field == param
    assert rig.caller.calls == []
    assert not rig.ledger.path.exists()


def test_traversal_out_of_run_folder_refused(rig: Rig) -> None:
    """A `..` path that resolves out of the run folder is refused."""
    envelope = rig.call("dxf_open_drawing", {"path": str(rig.run_dir / ".." / "escape.dxf")})
    assert isinstance(envelope, FailureEnvelope)
    assert envelope.error.code is ErrorCode.INVALID_ARGUMENT
    assert envelope.error.field == "path"
    assert rig.caller.calls == []


def test_symlink_inside_run_pointing_outside_refused(rig: Rig, tmp_path: Path) -> None:
    """A link inside the run folder whose target is outside resolves outside and is refused."""
    outside = tmp_path / "outside"
    outside.mkdir()
    link = rig.run_dir / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        if sys.platform == "win32":
            try:
                import _winapi

                _winapi.CreateJunction(str(outside), str(link))
            except Exception:
                pytest.skip("symlink and junction creation not permitted on this account (B-990, expires 2027-06-30)")
        else:
            pytest.skip("symlink and junction creation not permitted on this account (B-990, expires 2027-06-30)")
    envelope = rig.call("dxf_open_drawing", {"path": str(link / "plan.dxf")})
    assert isinstance(envelope, FailureEnvelope)
    assert envelope.error.code is ErrorCode.INVALID_ARGUMENT
    assert envelope.error.field == "path"
    assert rig.caller.calls == []


def test_relative_path_refused(rig: Rig) -> None:
    """A relative path argument is refused naming the parameter."""
    envelope = rig.call("dxf_open_drawing", {"path": "plan.dxf"})
    assert isinstance(envelope, FailureEnvelope)
    assert envelope.error.code is ErrorCode.INVALID_ARGUMENT
    assert envelope.error.field == "path"
    assert rig.caller.calls == []


def test_other_drive_and_unc_paths_refused(rig: Rig) -> None:
    """A path on another drive, and a UNC path, are refused naming the parameter."""
    own = Path(rig.run_dir).drive.upper().rstrip(":") or "C"
    other = "Q" if own != "Q" else "Z"
    for value in (f"{other}:\\outside\\plan.dxf", "\\\\server\\share\\plan.dxf"):
        envelope = rig.call("dxf_open_drawing", {"path": value})
        assert isinstance(envelope, FailureEnvelope), value
        assert envelope.error.code is ErrorCode.INVALID_ARGUMENT
        assert envelope.error.field == "path"
    assert rig.caller.calls == []


def test_path_inside_run_folder_and_workspace_sent(rig: Rig) -> None:
    """A path inside the run folder, and one inside the workspace, are sent unchanged."""
    for inside in (rig.run_dir / "plan.dxf", rig.workspace / "plan.dxf"):
        envelope = rig.call("dxf_open_drawing", {"path": str(inside)})
        assert isinstance(envelope, SuccessEnvelope)
        assert rig.caller.calls[-1][3]["path"] == str(inside)


def test_preview_outside_path_refused(rig: Rig, tmp_path: Path) -> None:
    """The preview gates before storing anything: an outside path is INVALID_ARGUMENT."""
    with pytest.raises(ContractError) as caught:
        asyncio.run(rig.port.preview("dxf_open_drawing", {"path": str(tmp_path / "outside" / "plan.dxf")}))
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "path"


def test_export_pdf_existing_file_never_sent_with_confirm(rig: Rig) -> None:
    """Spec 0022 section 4.3 (B-990): `dxf_export_pdf` to an existing file inside the run folder is
    never sent with `confirm: true`, even under an approval: its destination stays confined and the
    existing output is refused server-side, never overwritten by this port."""
    existing = rig.run_dir / "out.pdf"
    existing.write_bytes(b"%PDF")
    envelope = rig.call(
        "dxf_export_pdf",
        {"drawing_id": "d1", "output_path": str(existing)},
        approved=True,
    )
    assert isinstance(envelope, SuccessEnvelope)
    assert rig.caller.calls[-1][2] == "dxf_export_pdf"
    assert "confirm" not in rig.caller.calls[-1][3]


def test_no_allowed_roots_refuses_a_path_argument_and_sends_nothing(
    tmp_path: Path, store: ResultStore, ids: Any, clock: Any
) -> None:
    """B-990 fail-closed: with no allowed roots a present path argument is INVALID_ARGUMENT naming it,
    with nothing sent or journaled, exactly as a path outside the roots; a tool without path
    arguments keeps working."""
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    ledger = WriteLedger(run_dir)
    caller = FakeCaller()
    port = GenericToolPort(
        profile=_dxf_profile(),
        schemas=_dxf_schemas(),
        target=TARGET,
        config=_config(),
        server="dxf",
        caller=caller,
        store=store,
        ledger=ledger,
        clock=clock,
        ids=ids,
        check=CHECK,
    )
    envelope = asyncio.run(port.call("dxf_open_drawing", {"path": str(run_dir / "plan.dxf")}, op_id="op-1", model=None))
    assert isinstance(envelope, FailureEnvelope)
    assert envelope.error.code is ErrorCode.INVALID_ARGUMENT
    assert envelope.error.field == "path"
    assert caller.calls == []
    assert not ledger.path.exists()
    info = asyncio.run(port.call("dxf_get_server_info", {}, op_id="op-2", model=None))
    assert isinstance(info, SuccessEnvelope)
    assert [call[2] for call in caller.calls] == ["dxf_get_server_info"]
