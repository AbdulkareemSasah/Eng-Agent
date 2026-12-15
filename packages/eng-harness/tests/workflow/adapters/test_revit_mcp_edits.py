"""Revit-MCP edit kinds against the synthetic fake as a real process (plan 0019 T8; AC13 to AC17).

The fake under `tests/fakes/revit_mcp/` is driven over stdio JSON-RPC (the pattern of
`test_revit_mcp_state.py`); every tool call is recorded so the no-send rules (shared type,
duplicate name, resolution, batch limit, unmapped suffix) are observable.
"""

from __future__ import annotations

import asyncio
import functools
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters.revit._edits_mcp import build_edit_args, send_edit
from eng_harness.errors import NotImplementedGap
from eng_harness.servers import CallEffect

_FAKE = Path(__file__).resolve().parents[2] / "fakes" / "revit_mcp" / "server.py"
_MODEL_ID = "mdl_fake0001"
_TARGET = HostTarget(product="Revit", pid=4242)
_FAMILY = "Concrete-Rectangular-Column"


class Rpc:
    """Newline-delimited JSON-RPC over the fake's stdio, driven from a private event loop."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.proc = self.loop.run_until_complete(
            asyncio.create_subprocess_exec(
                sys.executable,
                str(_FAKE),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                limit=2**20,
            )
        )
        self._id = 0
        self.calls: list[tuple[str, dict[str, Any], CallEffect]] = []
        self.request(
            "initialize",
            {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write((json.dumps(message) + "\n").encode())
        self.loop.run_until_complete(self.proc.stdin.drain())

    def readline(self) -> str:
        assert self.proc.stdout is not None
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.stdout.readline(), 30)).decode()

    def wait(self) -> int:
        return self.loop.run_until_complete(asyncio.wait_for(self.proc.wait(), 10))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        self.send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        line = self.readline()
        assert line, "the fake closed its output"
        reply = json.loads(line)
        assert reply["id"] == self._id
        result = reply["result"]
        assert isinstance(result, dict)
        return result

    def call(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        self.calls.append((tool, dict(arguments), effect))
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        return {
            "content": result["content"],
            "structuredContent": result["structuredContent"],
            "isError": bool(result.get("isError")),
        }

    def writes(self) -> list[tuple[str, dict[str, Any]]]:
        return [(tool, args) for tool, args, effect in self.calls if effect is CallEffect.WRITE]

    def close(self) -> None:
        assert self.proc.stdin is not None
        if not self.proc.stdin.is_closing():
            self.proc.stdin.close()
        self.wait()
        self.loop.close()


@pytest.fixture
def rpc() -> Iterator[Rpc]:
    client = Rpc()
    yield client
    client.close()


def _prior() -> dict[str, Any]:
    """The prior read over the fake model (ids as the synthetic fake serves them)."""
    return {
        "elements": [
            {
                "unique_id": "uid-test-col1",
                "element_id": 2000001,
                "type_id": 300001,
                "parameters": [
                    {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
                    {
                        "key": "Cross-Section Rotation",
                        "name": "Cross-Section Rotation",
                        "storage": "double",
                        "value": 0.0,
                        "unit": "deg",
                    },
                ],
            }
        ],
        "types": [
            {
                "type_id": 300001,
                "unique_id": "type-col-400",
                "family": _FAMILY,
                "name": "400x400",
                "instance_ids": [2000001],
                "parameters": [
                    {"key": "b", "name": "b", "storage": "double", "value": 400.0, "unit": "mm"},
                    {"key": "h", "name": "h", "storage": "double", "value": 400.0, "unit": "mm"},
                ],
            },
            {
                "type_id": 300005,
                "unique_id": "type-col-round",
                "family": "Concrete-Circular-Column",
                "name": "D350",
                "instance_ids": [],
                "parameters": [
                    {"key": "Diameter", "name": "Diameter", "storage": "double", "value": 350.0, "unit": "mm"}
                ],
            },
        ],
    }


def _run(coro: Any) -> Any:
    return anyio.run(lambda: coro)


def _send(rpc: Rpc, ledger: WriteLedger, *, on_write: Any = None, **kwargs: Any) -> Any:
    """Run one `send_edit` over the fake, asserting the ledger precedes every host write."""

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        if effect is CallEffect.WRITE:
            assert ledger.path.exists(), "ledger must be appended before the host send"
            if on_write is not None:
                on_write(tool, arguments)
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments, effect))
        return result

    return _run(send_edit(call, ledger, _TARGET, bound_model_id=_MODEL_ID, **kwargs))


@pytest.mark.parametrize(
    "kind",
    ["create_family_type", "set_family_type_parameters", "set_element_type", "set_element_parameters"],
)
def test_edit_mapping(kind: Literal[str], rpc: Rpc, tmp_path: Path) -> None:
    """AC13: sent arguments equal the §4.8 mapping; fresh journaled op_id; no confirm on these tools."""
    ledger = WriteLedger(tmp_path / "run")
    prior = _prior()
    result: Any = None

    if kind == "create_family_type":
        tool, args = build_edit_args(kind, prior=prior, family=_FAMILY, new_type_name="500x500")
        assert tool == "revit_create_family_type"
        assert args == {"items": [{"family": {"name": _FAMILY}, "name": "500x500"}]}
        result = _send(rpc, ledger, kind=kind, prior=prior, family=_FAMILY, new_type_name="500x500")
        assert result.created_type_id == 300101
        assert result.created_type_unique_id == "type-created-0001"
        assert result.as_write_result().targets[0].type_id == 300101
    elif kind == "set_family_type_parameters":
        tool, args = build_edit_args(
            kind, prior=prior, type_id=300001, parameter_name="b", value_mm=450.0, expected_instances=[2000001]
        )
        assert tool == "revit_set_family_type_parameters"
        assert args == {
            "items": [
                {
                    "type": {"unique_id": "type-col-400"},
                    "parameters": [{"parameter": {"name": "b"}, "value": 450.0, "unit": "mm"}],
                }
            ]
        }
        result = _send(
            rpc,
            ledger,
            kind=kind,
            prior=prior,
            type_id=300001,
            parameter_name="b",
            value_mm=450.0,
            expected_instances=[2000001],
        )
    elif kind == "set_element_type":
        tool, args = build_edit_args(kind, prior=prior, element_ids=[{"$ref": "#/elements/0"}], type_id=300005)
        assert tool == "revit_set_element_type"
        assert args == {"items": [{"element": {"unique_id": "uid-test-col1"}, "type": {"unique_id": "type-col-round"}}]}
        result = _send(rpc, ledger, kind=kind, prior=prior, element_ids=[{"$ref": "#/elements/0"}], type_id=300005)
    else:
        tool, args = build_edit_args(
            kind,
            prior=prior,
            element_ids=[2000001],
            parameter_name="Cross-Section Rotation",
            value=90.0,
            unit="deg",
        )
        assert tool == "revit_set_element_parameters"
        assert args == {
            "items": [
                {
                    "element": {"unique_id": "uid-test-col1"},
                    "parameters": [{"parameter": {"name": "Cross-Section Rotation"}, "value": 90.0, "unit": "deg"}],
                }
            ]
        }
        result = _send(
            rpc,
            ledger,
            kind=kind,
            prior=prior,
            element_ids=[2000001],
            parameter_name="Cross-Section Rotation",
            value=90.0,
            unit="deg",
        )

    writes = rpc.writes()
    assert len(writes) == 1
    sent_tool, sent_args = writes[0]
    assert sent_tool == tool
    assert sent_args["op_id"] == result.op_id
    assert result.op_id.startswith("op-")
    assert "confirm" not in sent_args
    assert ledger.find(result.op_id) is not None
    # A second send mints a different op_id.
    again = _send(
        rpc,
        ledger,
        kind="set_element_type",
        prior=prior,
        element_ids=[2000001],
        type_id=300005,
    )
    assert again.op_id != result.op_id


def test_shared_type_refused(rpc: Rpc, tmp_path: Path) -> None:
    """AC14: expected_instances must equal the type's instances exactly; otherwise CONFLICT, nothing sent."""
    ledger = WriteLedger(tmp_path / "run")
    with pytest.raises(ContractError) as caught:
        _send(
            rpc,
            ledger,
            kind="set_family_type_parameters",
            prior=_prior(),
            type_id=300001,
            parameter_name="b",
            value_mm=450.0,
            expected_instances=[2000001, 2000002],
        )
    assert caught.value.detail.code is ErrorCode.CONFLICT
    assert rpc.writes() == []
    assert not ledger.path.exists()


def test_duplicate_no_overrides(rpc: Rpc, tmp_path: Path) -> None:
    """AC15: an existing type name is CONFLICT before the call; overrides are refused; nothing sent."""
    ledger = WriteLedger(tmp_path / "run")
    with pytest.raises(ContractError) as caught:
        _send(rpc, ledger, kind="create_family_type", prior=_prior(), family=_FAMILY, new_type_name="400x400")
    assert caught.value.detail.code is ErrorCode.CONFLICT
    with pytest.raises(ContractError) as refused:
        _send(
            rpc,
            ledger,
            kind="create_family_type",
            prior=_prior(),
            family=_FAMILY,
            new_type_name="700x700",
            type_parameter_overrides={"b": 700},
        )
    assert refused.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert refused.value.detail.field == "type_parameter_overrides"
    assert rpc.writes() == []


def test_parameter_resolution(rpc: Rpc, tmp_path: Path) -> None:
    """AC16: name refs resolve against the prior read with a warning; zero/ambiguous matches refuse."""
    ledger = WriteLedger(tmp_path / "run")
    prior = _prior()
    # A name ref with no match on the target is INVALID_ARGUMENT (field: parameter), nothing sent.
    with pytest.raises(ContractError) as caught:
        _send(
            rpc,
            ledger,
            kind="set_element_parameters",
            prior=prior,
            element_ids=[2000001],
            parameter_name="No Such Parameter",
            value=1.0,
        )
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "parameter"
    assert rpc.writes() == []
    # Two records with one name are ambiguous and also refused.
    ambiguous = _prior()
    ambiguous["elements"][0]["parameters"].append(
        {"key": "b2", "name": "b", "storage": "double", "value": 1.0, "unit": "mm"}
    )
    with pytest.raises(ContractError):
        _send(
            rpc,
            ledger,
            kind="set_element_parameters",
            prior=ambiguous,
            element_ids=[2000001],
            parameter_name="b",
            value_mm=10.0,
        )
    assert rpc.writes() == []
    # A resolved name ref records the language-dependence warning.
    result = _send(
        rpc,
        ledger,
        kind="set_element_parameters",
        prior=prior,
        element_ids=[2000001],
        parameter_name="b",
        value_mm=410.0,
    )
    assert any("depends on the Revit UI language" in warning.message for warning in result.warnings)
    # A guid ref resolves directly, with no prior-read match needed.
    bare = _prior()
    bare["elements"][0]["parameters"] = []
    direct = _send(
        rpc,
        ledger,
        kind="set_element_parameters",
        prior=bare,
        element_ids=[2000001],
        parameter={"guid": "11111111-1111-1111-1111-111111111111"},
        value_mm=420.0,
        unit="mm",
    )
    assert direct.op_id
    assert rpc.writes()[-1][1]["items"][0]["parameters"][0]["parameter"] == {
        "guid": "11111111-1111-1111-1111-111111111111"
    }


def test_gap_kinds_batch_limit_and_unmapped_suffix(rpc: Rpc, tmp_path: Path) -> None:
    """AC13/AC17: gap kinds and unmapped suffixes raise NotImplementedGap; >500 items is LIMIT_EXCEEDED."""
    ledger = WriteLedger(tmp_path / "run")
    for gap_kind in ("set_material", "set_rebar", "set_loads", "set_analytical_model", "delete_elements"):
        with pytest.raises(NotImplementedGap):
            build_edit_args(gap_kind, prior=_prior())
    with pytest.raises(ContractError) as caught:
        _send(
            rpc,
            ledger,
            kind="set_element_type",
            prior=_prior(),
            element_ids=[2000001] * 501,
            type_id=300005,
        )
    assert caught.value.detail.code is ErrorCode.LIMIT_EXCEEDED
    with pytest.raises(NotImplementedGap):
        _send(
            rpc,
            ledger,
            kind="set_element_parameters",
            prior=_prior(),
            element_ids=[2000001],
            parameter_name="b",
            value=10.0,
            unit="MPa",
        )
    assert rpc.writes() == []
