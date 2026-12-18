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
from eng_harness.adapters.revit._edits_mcp import (
    BATCH_LIMIT,
    DESTRUCTIVE_TOOLS,
    EDIT_KINDS,
    EDIT_TOOLS,
    GAP_KINDS,
    build_edit_args,
    send_edit,
)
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


def _send(
    rpc: Rpc, ledger: WriteLedger, *, on_write: Any = None, bound_model_id: str = _MODEL_ID, **kwargs: Any
) -> Any:
    """Run one `send_edit` over the fake, asserting the ledger precedes every host write."""

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        if effect is CallEffect.WRITE:
            assert ledger.path.exists(), "ledger must be appended before the host send"
            if on_write is not None:
                on_write(tool, arguments)
        result = await anyio.to_thread.run_sync(functools.partial(rpc.call, tool, arguments, effect))
        return result

    return _run(send_edit(call, ledger, _TARGET, bound_model_id=bound_model_id, **kwargs))


@pytest.mark.parametrize(
    "kind",
    ["create_family_type", "set_family_type_parameters", "set_element_type", "set_element_parameters"],
)
def test_edit_mapping(
    kind: Literal["create_family_type", "set_family_type_parameters", "set_element_type", "set_element_parameters"],
    rpc: Rpc,
    tmp_path: Path,
) -> None:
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


def test_tool_and_gap_constants_are_exact() -> None:
    assert BATCH_LIMIT == 500
    assert EDIT_TOOLS == {
        "create_family_type": "revit_create_family_type",
        "set_family_type_parameters": "revit_set_family_type_parameters",
        "set_element_type": "revit_set_element_type",
        "set_element_parameters": "revit_set_element_parameters",
    }
    assert EDIT_KINDS == (
        "create_family_type",
        "set_family_type_parameters",
        "set_element_type",
        "set_element_parameters",
    )
    assert frozenset({"revit_apply_document_checkpoint"}) == DESTRUCTIVE_TOOLS
    assert (
        frozenset(
            {
                "analytical",
                "create_element",
                "create_elements",
                "delete",
                "delete_elements",
                "loads",
                "materials",
                "move",
                "move_elements",
                "rebar",
                "set_analytical_model",
                "set_loads",
                "set_material",
                "set_materials",
                "set_rebar",
            }
        )
        == GAP_KINDS
    )
    assert not (set(EDIT_KINDS) & GAP_KINDS)


@pytest.mark.parametrize("kind", sorted(GAP_KINDS))
def test_every_gap_kind_raises_with_exact_evidence(kind: str) -> None:
    with pytest.raises(NotImplementedGap) as caught:
        build_edit_args(kind, prior=_prior())
    assert caught.value.message == f"the Revit-MCP edit kind {kind!r} has no allowlisted tool"
    assert caught.value.evidence == ("R-MCP-EDIT-KIND", kind)


@pytest.mark.parametrize("kind", ["payload", "my_material_kind", "rebar_work", "analytical_work"])
def test_gap_token_kinds_raise_gap(kind: str) -> None:
    assert kind not in GAP_KINDS
    with pytest.raises(NotImplementedGap) as caught:
        build_edit_args(kind, prior=_prior())
    assert caught.value.message == f"the Revit-MCP edit kind {kind!r} has no allowlisted tool"


def test_unknown_kind_is_invalid_argument_exact() -> None:
    for kind in ("bogus_kind", "DELETE", "Set_Material"):
        with pytest.raises(ContractError) as caught:
            build_edit_args(kind, prior=_prior())
        assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
        assert caught.value.detail.message == f"unknown edit kind {kind!r}"
        assert caught.value.detail.field == "kind"


def test_batch_boundary_500_ok_501_limit_exceeded_exact() -> None:
    prior = _prior()
    _, args = build_edit_args("set_element_type", prior=prior, element_ids=[2000001] * 500, type_id=300005)
    assert len(args["items"]) == 500
    assert (
        args["items"][0]
        == args["items"][-1]
        == {
            "element": {"unique_id": "uid-test-col1"},
            "type": {"unique_id": "type-col-round"},
        }
    )
    with pytest.raises(ContractError) as caught:
        build_edit_args("set_element_type", prior=prior, element_ids=[2000001] * 501, type_id=300005)
    assert caught.value.detail.code is ErrorCode.LIMIT_EXCEEDED
    assert caught.value.detail.message == "a write batch holds at most 500 items, not 501"
    assert caught.value.detail.received == 501

    _, param_args = build_edit_args(
        "set_element_parameters", prior=prior, element_ids=[2000001] * 500, parameter_name="b", value_mm=410.0
    )
    assert len(param_args["items"]) == 500
    with pytest.raises(ContractError) as caught_param:
        build_edit_args(
            "set_element_parameters", prior=prior, element_ids=[2000001] * 501, parameter_name="b", value_mm=410.0
        )
    assert caught_param.value.detail.code is ErrorCode.LIMIT_EXCEEDED
    assert caught_param.value.detail.received == 501

    items_500 = [{"family": {"name": _FAMILY}, "name": f"T{i}"} for i in range(500)]
    _, create_args = build_edit_args(
        "create_family_type", prior=prior, family=_FAMILY, new_type_name="T500", items=items_500
    )
    assert len(create_args["items"]) == 500
    items_501 = [{"family": {"name": _FAMILY}, "name": f"T{i}"} for i in range(501)]
    with pytest.raises(ContractError) as caught_create:
        build_edit_args("create_family_type", prior=prior, family=_FAMILY, new_type_name="T501", items=items_501)
    assert caught_create.value.detail.code is ErrorCode.LIMIT_EXCEEDED
    assert caught_create.value.detail.message == "a write batch holds at most 500 items, not 501"
    assert caught_create.value.detail.received == 501


def test_create_family_type_family_and_name_resolution() -> None:
    prior = _prior()
    expected = {"items": [{"family": {"name": _FAMILY}, "name": "500x500"}]}
    _, by_mapping = build_edit_args(
        "create_family_type", prior=prior, family={"name": _FAMILY}, new_type_name="500x500"
    )
    assert by_mapping == expected
    _, by_name_kwarg = build_edit_args("create_family_type", prior=prior, family_name=_FAMILY, name="500x500")
    assert by_name_kwarg == expected
    _, by_source = build_edit_args("create_family_type", prior=prior, source_type_id=300001, new_type_name="500x500")
    assert by_source == expected
    _, no_prior = build_edit_args("create_family_type", prior=None, family=_FAMILY, new_type_name="500x500")
    assert no_prior == expected


def test_create_family_type_precondition_errors_exact() -> None:
    prior = _prior()
    with pytest.raises(ContractError) as no_family:
        build_edit_args("create_family_type", prior=prior, new_type_name="500x500")
    assert no_family.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert no_family.value.detail.message == "create_family_type needs a family"
    assert no_family.value.detail.field == "family"
    with pytest.raises(ContractError) as bad_source:
        build_edit_args("create_family_type", prior=prior, source_type_id="300001", new_type_name="500x500")
    assert bad_source.value.detail.field == "family"
    with pytest.raises(ContractError) as no_name:
        build_edit_args("create_family_type", prior=prior, family=_FAMILY)
    assert no_name.value.detail.message == "create_family_type needs a new type name"
    assert no_name.value.detail.field == "name"
    with pytest.raises(ContractError) as empty_overrides:
        build_edit_args(
            "create_family_type", prior=prior, family=_FAMILY, new_type_name="500x500", type_parameter_overrides={}
        )
    assert empty_overrides.value.detail.message == "type_parameter_overrides are refused"
    assert empty_overrides.value.detail.field == "type_parameter_overrides"


def test_create_family_type_items_duplicate_rules() -> None:
    prior = _prior()
    with pytest.raises(ContractError) as duplicate:
        build_edit_args(
            "create_family_type",
            prior=prior,
            family=_FAMILY,
            new_type_name="400x400",
            items=[{"family": _FAMILY, "name": "400x400"}],
        )
    assert duplicate.value.detail.code is ErrorCode.CONFLICT
    assert duplicate.value.detail.message == (f"type name '400x400' already exists in family {_FAMILY!r}")
    _, other_family = build_edit_args(
        "create_family_type",
        prior=prior,
        family=_FAMILY,
        new_type_name="400x400",
        items=[{"family": {"name": "Other"}, "name": "400x400"}],
    )
    assert other_family == {"items": [{"family": {"name": "Other"}, "name": "400x400"}]}
    _, filtered = build_edit_args(
        "create_family_type",
        prior=prior,
        family=_FAMILY,
        new_type_name="500x500",
        items=[{"family": {"name": _FAMILY}, "name": "500x500"}, "junk", 42],
    )
    assert filtered == {"items": [{"family": {"name": _FAMILY}, "name": "500x500"}]}


def _type_param_args(prior: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "type_id": 300001,
        "parameter_name": "b",
        "value_mm": 450.0,
        "expected_instances": [2000001],
    }
    kwargs.update(overrides)
    _, args = build_edit_args("set_family_type_parameters", prior=prior, **kwargs)
    return args


@pytest.mark.parametrize(
    "expected",
    [
        [2000001],
        [2000001, 2000001],
        ["uid-test-col1"],
        [{"unique_id": "uid-test-col1"}],
        [{"element_id": 2000001}],
        [2000001, "uid-test-col1"],
        [{"element_id": 2000001}, {"unique_id": "uid-test-col1"}],
    ],
)
def test_shared_type_expected_forms_that_match(expected: list[Any]) -> None:
    args = _type_param_args(_prior(), expected_instances=expected)
    assert args["items"][0]["type"] == {"unique_id": "type-col-400"}


@pytest.mark.parametrize(
    ("expected", "names"),
    [
        ([2000001, 2000002], 2),
        ([999999], 1),
        (["bogus"], 1),
        ([2000001, "bogus"], 1),
        ([True], 0),
        ([1.5], 0),
    ],
)
def test_shared_type_mismatches_are_conflict_exact(expected: list[Any], names: int) -> None:
    with pytest.raises(ContractError) as caught:
        _type_param_args(_prior(), expected_instances=expected)
    assert caught.value.detail.code is ErrorCode.CONFLICT
    assert caught.value.detail.field == "expected_instances"
    assert caught.value.detail.message == (
        f"the type has 1 instance(s) in the prior read; expected_instances names {names}"
    )


@pytest.mark.parametrize("expected", [None, []])
def test_shared_type_empty_expected_is_invalid_exact(expected: Any) -> None:
    kwargs: dict[str, Any] = {"type_id": 300001, "parameter_name": "b", "value_mm": 450.0}
    if expected is not None:
        kwargs["expected_instances"] = expected
    with pytest.raises(ContractError) as caught:
        build_edit_args("set_family_type_parameters", prior=_prior(), **kwargs)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.message == "expected_instances must name the type's instances exactly"
    assert caught.value.detail.field == "expected_instances"


def test_shared_type_row_none_and_expected_order() -> None:
    with pytest.raises(ContractError) as caught:
        build_edit_args(
            "set_family_type_parameters",
            prior=_prior(),
            type_id=424242,
            type_unique_id="t-stale",
            parameter_name="b",
            value_mm=450.0,
            expected_instances=[2000001],
        )
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.message == "the type's instances can only be checked against a prior read of the type"
    assert caught.value.detail.field == "type_id"
    # The empty-expected refusal comes before the row check.
    with pytest.raises(ContractError) as empty_first:
        build_edit_args(
            "set_family_type_parameters",
            prior=_prior(),
            type_id=424242,
            type_unique_id="t-stale",
            parameter_name="b",
            value_mm=450.0,
            expected_instances=[],
        )
    assert empty_first.value.detail.field == "expected_instances"


def test_shared_type_actual_uids_via_type_unique_id_row() -> None:
    prior = _prior()
    del prior["elements"][0]["type_id"]
    # The element is not in instance_ids by element_id; only its type_unique_id links it.
    prior["elements"][0]["element_id"] = 999999
    prior["elements"][0]["type_unique_id"] = "type-col-400"
    args = _type_param_args(prior, expected_instances=["uid-test-col1"])
    assert args["items"][0]["type"] == {"unique_id": "type-col-400"}


@pytest.mark.parametrize("type_ids", [[], [300001, 300005]])
def test_set_family_type_ids_cardinality(type_ids: list[int]) -> None:
    with pytest.raises(ContractError) as caught:
        build_edit_args(
            "set_family_type_parameters",
            prior=_prior(),
            type_ids=type_ids,
            parameter_name="b",
            value_mm=450.0,
            expected_instances=[2000001],
        )
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.message == "a type parameter write carries exactly one type"
    assert caught.value.detail.field == "type_ids"


def test_set_family_type_value_forms() -> None:
    prior = _prior()
    by_ids = _type_param_args(prior, type_id=None, type_ids=[300001])
    assert by_ids["items"][0]["type"] == {"unique_id": "type-col-400"}
    by_unique_dict = _type_param_args(prior, type={"unique_id": "type-col-400"})
    assert by_unique_dict["items"][0]["type"] == {"unique_id": "type-col-400"}
    by_family = _type_param_args(prior, type={"family": _FAMILY, "type": "400x400"})
    assert by_family["items"][0]["type"] == {"family": _FAMILY, "type": "400x400"}
    by_nested = _type_param_args(prior, type={"family": {"name": _FAMILY}, "type": {"name": "400x400"}})
    assert by_nested["items"][0]["type"] == {"family": _FAMILY, "type": "400x400"}
    by_row = _type_param_args(prior, type=dict(prior["types"][0]))
    assert by_row["items"][0]["type"] == {"unique_id": "type-col-400"}


def test_set_family_type_missing_and_stale_errors_exact() -> None:
    prior = _prior()
    with pytest.raises(ContractError) as missing:
        build_edit_args(
            "set_family_type_parameters",
            prior=prior,
            type_ids="300001",
            parameter_name="b",
            value_mm=450.0,
            expected_instances=[2000001],
        )
    assert missing.value.detail.message == "a type parameter write needs a type"
    assert missing.value.detail.field == "type_id"
    with pytest.raises(ContractError) as stale:
        _type_param_args(prior, type_id=424242)
    assert stale.value.detail.message == (
        "type_id 424242 is not in the prior read and carries no unique_id or family and name"
    )
    assert stale.value.detail.field == "type_id"
    with pytest.raises(ContractError) as stale_family:
        _type_param_args(prior, type_id=424242, type_family="Fam", type_name="X")
    assert stale_family.value.detail.message == (
        "the type's instances can only be checked against a prior read of the type"
    )
    with pytest.raises(ContractError) as bool_type:
        _type_param_args(prior, type_id=True)
    assert bool_type.value.detail.message == "a type reference must not be a boolean"
    assert bool_type.value.detail.field == "type_id"


def test_type_row_without_unique_or_family_name_cannot_be_sent() -> None:
    prior = _prior()
    prior["types"] = [{"type_id": 300001, "instance_ids": [2000001]}]
    with pytest.raises(ContractError) as caught:
        _type_param_args(prior)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.message == "a type row with neither unique_id nor family and name cannot be sent"
    assert caught.value.detail.field == "type_id"


@pytest.mark.parametrize(
    ("type_value", "prior_overrides"),
    [
        ({"$ref": "#/types/1"}, {}),
        ({"$ref": "#/targets/0"}, {"targets": None}),
    ],
)
def test_type_ref_dollar_ref_forms(type_value: dict[str, Any], prior_overrides: dict[str, Any]) -> None:
    prior = _prior()
    if "targets" in prior_overrides:
        prior["targets"] = [prior["types"][1]]
    _, args = build_edit_args("set_element_type", prior=prior, element_ids=[2000001], type=type_value)
    assert args["items"][0]["type"] == {"unique_id": "type-col-round"}


@pytest.mark.parametrize("ref", ["#/types/9", "#/types/x", "#/targets/3", "#/foo/0"])
def test_type_ref_dollar_ref_misses_exact(ref: str) -> None:
    with pytest.raises(ContractError) as caught:
        build_edit_args("set_element_type", prior=_prior(), element_ids=[2000001], type={"$ref": ref})
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.message == f"type reference {ref!r} does not select a prior-read type"
    assert caught.value.detail.field == "type_id"


def test_type_ref_row_without_type_id_via_dollar_ref() -> None:
    prior = _prior()
    prior["types"] = [{"unique_id": "t-noid", "family": _FAMILY, "name": "X", "instance_ids": []}]
    _, args = build_edit_args("set_element_type", prior=prior, element_ids=[2000001], type={"$ref": "#/types/0"})
    assert args["items"][0]["type"] == {"unique_id": "t-noid"}


@pytest.mark.parametrize(
    ("element_ids", "want_element"),
    [
        ([2000001], {"unique_id": "uid-test-col1"}),
        ([999999], {"element_id": 999999}),
        (["uid-other"], {"unique_id": "uid-other"}),
        ([{"unique_id": "uid-x"}], {"unique_id": "uid-x"}),
        ([{"element_id": 777}], {"element_id": 777}),
        ([{"unique_id": "uid-x", "element_id": 777}], {"unique_id": "uid-x"}),
        ([{"$ref": "#/elements/0"}], {"unique_id": "uid-test-col1"}),
        ([{"$ref": "#/elements/0/extra/path"}], {"unique_id": "uid-test-col1"}),
    ],
)
def test_element_ref_wire_forms(element_ids: list[Any], want_element: dict[str, Any]) -> None:
    _, args = build_edit_args("set_element_type", prior=_prior(), element_ids=element_ids, type_id=300005)
    assert args["items"][0]["element"] == want_element
    assert args["items"][0]["type"] == {"unique_id": "type-col-round"}


def test_element_ref_prior_row_without_unique_id_uses_element_id() -> None:
    prior = _prior()
    prior["elements"] = [{"element_id": 555, "type_id": 300001, "parameters": []}]
    _, args = build_edit_args("set_element_type", prior=prior, element_ids=[555], type_id=300005)
    assert args["items"][0]["element"] == {"element_id": 555}
    prior["elements"] = [{"element_id": 556, "unique_id": 123, "type_id": 300001, "parameters": []}]
    _, args2 = build_edit_args("set_element_type", prior=prior, element_ids=[556], type_id=300005)
    assert args2["items"][0]["element"] == {"element_id": 556}


def test_element_ref_pairs_dollar_ref() -> None:
    prior = _prior()
    prior["pairs"] = [{"unique_id": "pair-uid", "element_id": 55}]
    _, args = build_edit_args("set_element_type", prior=prior, element_ids=[{"$ref": "#/pairs/0"}], type_id=300005)
    assert args["items"][0]["element"] == {"unique_id": "pair-uid"}


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (True, "an element reference must not be a boolean"),
        ("", "element reference '' is not an id or a typed ref"),
        (None, "element reference None is not an id or a typed ref"),
        (1.5, "element reference 1.5 is not an id or a typed ref"),
        ({}, "element reference {} is not an id or a typed ref"),
        ({"element_id": "x"}, "element reference {'element_id': 'x'} is not an id or a typed ref"),
        ({"element_id": True}, "element reference {'element_id': True} is not an id or a typed ref"),
        ({"$ref": 123}, "element reference {'$ref': 123} is not an id or a typed ref"),
        ({"$ref": "#/elements/9"}, "element reference '#/elements/9' does not select a prior-read element"),
        ({"$ref": "#/elements/x"}, "element reference '#/elements/x' does not select a prior-read element"),
        ({"$ref": "#/foo/0"}, "element reference '#/foo/0' does not select a prior-read element"),
        ({"$ref": "#/pairs/2"}, "element reference '#/pairs/2' does not select a prior-read element"),
    ],
)
def test_element_ref_errors_exact(value: Any, message: str) -> None:
    with pytest.raises(ContractError) as caught:
        build_edit_args("set_element_type", prior=_prior(), element_ids=[value], type_id=300005)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.message == message
    assert caught.value.detail.field == "element_ids"


@pytest.mark.parametrize("kind", ["set_element_type", "set_element_parameters"])
@pytest.mark.parametrize("element_ids", [None, [], "uid-test-col1", 2000001])
def test_element_ids_must_be_nonempty_list(kind: str, element_ids: Any) -> None:
    kwargs: dict[str, Any] = {"prior": _prior(), "element_ids": element_ids}
    if kind == "set_element_type":
        kwargs["type_id"] = 300005
    else:
        kwargs.update(parameter_name="b", value_mm=410.0)
    with pytest.raises(ContractError) as caught:
        build_edit_args(kind, **kwargs)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.message == "element_ids must be a non-empty list of references"
    assert caught.value.detail.field == "element_ids"


def test_set_element_type_missing_type_exact() -> None:
    with pytest.raises(ContractError) as caught:
        build_edit_args("set_element_type", prior=_prior(), element_ids=[2000001])
    assert caught.value.detail.message == "assigning a type needs the target type"
    assert caught.value.detail.field == "type_id"


def test_prior_rows_mapping_and_junk_forms() -> None:
    prior = _prior()
    mapping_prior = {"elements": {"a": prior["elements"][0], "b": "junk"}, "types": prior["types"]}
    _, args = build_edit_args("set_element_type", prior=mapping_prior, element_ids=[2000001], type_id=300005)
    assert args["items"][0]["element"] == {"unique_id": "uid-test-col1"}
    junk_prior = {"elements": "junk", "types": {"a": prior["types"][1]}}
    _, args2 = build_edit_args("set_element_type", prior=junk_prior, element_ids=[2000001], type_id=300005)
    assert args2["items"][0]["element"] == {"element_id": 2000001}
    assert args2["items"][0]["type"] == {"unique_id": "type-col-round"}
    _, args3 = build_edit_args(
        "set_element_type",
        prior=None,
        element_ids=[{"unique_id": "u"}],
        type={"unique_id": "t"},
    )
    assert args3["items"][0] == {"element": {"unique_id": "u"}, "type": {"unique_id": "t"}}


def _param_entry(prior: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    _, args = build_edit_args("set_element_parameters", prior=prior, element_ids=[2000001], **kwargs)
    entry = args["items"][0]["parameters"][0]
    assert isinstance(entry, dict)
    return {str(key): value for key, value in entry.items()}


def test_parameter_value_passthrough_branches() -> None:
    prior = _prior()
    assert _param_entry(prior, parameter_name="b", value=True) == {
        "parameter": {"name": "b"},
        "value": True,
    }
    assert _param_entry(prior, parameter_name="b", value="text", unit="deg") == {
        "parameter": {"name": "b"},
        "value": "text",
        "unit": "deg",
    }
    assert _param_entry(prior, parameter_name="b", value="text", unit=5) == {
        "parameter": {"name": "b"},
        "value": "text",
    }
    guid = {"guid": "11111111-1111-1111-1111-111111111111"}
    assert _param_entry(prior, parameter=guid, value=5.0) == {"parameter": guid, "value": 5.0}
    assert _param_entry(prior, parameter=guid, value=5.0, unit="none") == {"parameter": guid, "value": 5.0}
    assert _param_entry(prior, parameter_name="b", value_mm=0) == {
        "parameter": {"name": "b"},
        "value": 0.0,
        "unit": "mm",
    }


def test_parameter_unit_precedence_spec_then_record() -> None:
    prior = _prior()
    # Spec unit "none" is ignored; the matched prior record's mm applies.
    assert _param_entry(prior, parameter_name="b", value=450.0, unit="none") == {
        "parameter": {"name": "b"},
        "value": 450.0,
        "unit": "mm",
    }
    # The spec's source_unit applies when no spec unit is given.
    assert _param_entry(prior, parameter_name="b", value=450.0, source_unit="mm")["unit"] == "mm"
    # A spec unit beats the matched record's unit (mm there, deg here).
    assert _param_entry(prior, parameter_name="b", value=90.0, unit="deg") == {
        "parameter": {"name": "b"},
        "value": 90.0,
        "unit": "deg",
    }


def test_parameter_matched_record_unmapped_unit_is_gap() -> None:
    prior = _prior()
    prior["elements"][0]["parameters"][0]["unit"] = "MPa"
    with pytest.raises(NotImplementedGap):
        build_edit_args("set_element_parameters", prior=prior, element_ids=[2000001], parameter_name="b", value_mm=10.0)


def test_parameter_spec_errors_exact() -> None:
    prior = _prior()
    cases: list[tuple[dict[str, Any], str, str]] = [
        ({"value": 1.0}, "a parameter write needs a typed parameter ref or a parameter_name", "parameter"),
        (
            {"parameter_name": "", "value": 1.0},
            "a parameter write needs a typed parameter ref or a parameter_name",
            "parameter",
        ),
        ({"parameter_name": "b"}, "a parameter write needs value or value_mm", "value"),
        ({"parameter_name": "b", "value_mm": True}, "value_mm must be a number", "value_mm"),
        ({"parameter_name": "b", "value_mm": "450"}, "value_mm must be a number", "value_mm"),
    ]
    for kwargs, message, field in cases:
        with pytest.raises(ContractError) as caught:
            build_edit_args("set_element_parameters", prior=prior, element_ids=[2000001], **kwargs)
        assert caught.value.detail.message == message
        assert caught.value.detail.field == field
    for bad_value in (None, [1], {"x": 1}):
        with pytest.raises(ContractError) as caught_bad:
            build_edit_args(
                "set_element_parameters",
                prior=prior,
                element_ids=[2000001],
                parameters=[{"parameter_name": "b", "value": bad_value}],
            )
        assert caught_bad.value.detail.message == "a parameter value must be a string, number or boolean"
        assert caught_bad.value.detail.field == "value"


def test_parameter_entries_empty_and_multiple() -> None:
    prior = _prior()
    empty_cases: list[dict[str, Any]] = [{"parameters": []}, {"parameters": "b"}, {}]
    for kwargs in empty_cases:
        with pytest.raises(ContractError) as caught:
            build_edit_args("set_element_parameters", prior=prior, element_ids=[2000001], **kwargs)
        assert caught.value.detail.message == "a parameter write needs at least one parameter"
        assert caught.value.detail.field == "parameters"
    _, args = build_edit_args(
        "set_element_parameters",
        prior=prior,
        element_ids=[2000001],
        parameters=[
            {"parameter_name": "b", "value_mm": 410.0},
            "junk",
            {"parameter_name": "Cross-Section Rotation", "value": 90.0, "unit": "deg"},
        ],
    )
    assert args["items"][0]["parameters"] == [
        {"parameter": {"name": "b"}, "value": 410.0, "unit": "mm"},
        {"parameter": {"name": "Cross-Section Rotation"}, "value": 90.0, "unit": "deg"},
    ]


def test_send_element_id_only_target_and_explicit_op_id(rpc: Rpc, tmp_path: Path) -> None:
    """An element_id-only wire ref still yields a valid target carrying the element_id (Bug: empty target)."""
    ledger = WriteLedger(tmp_path / "run")
    result = _send(
        rpc,
        ledger,
        kind="set_element_type",
        prior=_prior(),
        element_ids=[{"element_id": 2000001}],
        type_id=300005,
        op_id="op-explicit-1",
    )
    assert result.op_id == "op-explicit-1"
    assert rpc.writes()[0][1]["op_id"] == "op-explicit-1"
    assert rpc.writes()[0][1]["items"][0]["element"] == {"element_id": 2000001}
    assert result.targets[0].element_id == 2000001
    assert result.targets[0].unique_id is None
    assert ledger.find("op-explicit-1") is not None


def test_send_write_result_targets_and_summary(rpc: Rpc, tmp_path: Path) -> None:
    ledger = WriteLedger(tmp_path / "run")
    result = _send(rpc, ledger, kind="set_element_type", prior=_prior(), element_ids=[2000001], type_id=300005)
    assert result.targets[0].unique_id == "uid-test-col1"
    assert result.targets[0].element_id is None
    summary = result.as_write_result()
    assert summary.tool == "revit_set_element_type"
    assert summary.op_id == result.op_id
    revision = result.data["model_revision"]
    assert summary.reply_summary == f"revit_set_element_type op_id={result.op_id} model_revision={revision}"


def test_send_bound_model_mismatch_sends_nothing(rpc: Rpc, tmp_path: Path) -> None:
    ledger = WriteLedger(tmp_path / "run")
    with pytest.raises(ContractError) as caught:
        _send(
            rpc,
            ledger,
            bound_model_id="mdl_other",
            kind="set_element_type",
            prior=_prior(),
            element_ids=[2000001],
            type_id=300005,
        )
    assert caught.value.detail.code is ErrorCode.CONFLICT
    assert caught.value.detail.field == "model_open"
    assert caught.value.detail.received == _MODEL_ID
    assert caught.value.detail.message == (
        f"the active document model_id {_MODEL_ID!r} is not the bound document 'mdl_other'"
    )
    assert rpc.writes() == []
    assert not ledger.path.exists()


def test_send_fake_not_found_maps_through_error_mapper(rpc: Rpc, tmp_path: Path) -> None:
    ledger = WriteLedger(tmp_path / "run")
    with pytest.raises(ContractError) as caught:
        _send(
            rpc,
            ledger,
            kind="set_element_type",
            prior=_prior(),
            element_ids=["uid-missing"],
            type_id=300005,
        )
    assert caught.value.detail.code is ErrorCode.NOT_FOUND
    assert caught.value.detail.message.startswith("NOT_FOUND: ")
    assert "uid-missing" in caught.value.detail.message
    assert len(rpc.writes()) == 1
    assert ledger.path.exists()


def _stub_reply(body: dict[str, Any]) -> dict[str, Any]:
    return {"structuredContent": body, "content": [], "isError": body.get("ok") is False}


def _success_body(data: dict[str, Any], **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "ok": True,
        "kind": "revit.write/1",
        "summary": {},
        "data": data,
        "complete": True,
        "warnings": [],
        "provenance": {"tool": "t", "tool_version": "1", "host": {}},
    }
    body.update(extra)
    return body


def _stub_call(write_reply: dict[str, Any], calls: list[tuple[str, dict[str, Any], CallEffect]]) -> Any:
    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        calls.append((tool, dict(arguments), effect))
        if tool == "revit_get_model_status":
            return _stub_reply(_success_body({"model_id": _MODEL_ID}))
        return write_reply

    return call


def _send_stub(tmp_path: Path, write_reply: dict[str, Any], **kwargs: Any) -> Any:
    ledger = WriteLedger(tmp_path / "run")
    calls: list[tuple[str, dict[str, Any], CallEffect]] = []
    call = _stub_call(write_reply, calls)
    kwargs.setdefault("kind", "set_element_type")
    kwargs.setdefault("prior", _prior())
    kwargs.setdefault("element_ids", [2000001])
    kwargs.setdefault("type_id", 300005)
    result = _run(send_edit(call, ledger, _TARGET, bound_model_id=_MODEL_ID, **kwargs))
    return result, calls, ledger


@pytest.mark.parametrize(
    ("changes", "want_type_id", "want_unique_id"),
    [
        ({"created": [{"element_id": 300101, "unique_id": "t-ok"}]}, 300101, "t-ok"),
        ({"created": [{"element_id": True, "unique_id": "t-bool"}]}, None, "t-bool"),
        ({"created": [{"element_id": 300777, "unique_id": 123}]}, 300777, None),
        ({"created": []}, None, None),
        ({"created": "junk"}, None, None),
        ("junk", None, None),
    ],
)
def test_send_stub_created_parsing_variants(
    tmp_path: Path, changes: Any, want_type_id: int | None, want_unique_id: str | None
) -> None:
    result, calls, _ledger = _send_stub(
        tmp_path,
        _stub_reply(_success_body({"model_revision": 7}, changes=changes)),
        kind="create_family_type",
        family=_FAMILY,
        new_type_name="500x500",
    )
    assert result.created_type_id == want_type_id
    assert result.created_type_unique_id == want_unique_id
    if want_type_id is None and want_unique_id is None:
        assert result.targets == ()
    else:
        assert result.targets[0].type_id == want_type_id
        assert result.targets[0].unique_id == want_unique_id
    if isinstance(changes, dict):
        assert result.changes == changes
    else:
        assert result.changes is None
    assert [tool for tool, _args, _effect in calls] == ["revit_get_model_status", "revit_create_family_type"]


def test_send_stub_error_reply_preserves_detail_fields(tmp_path: Path) -> None:
    error = {
        "code": "INVALID_ARGUMENT",
        "message": "bad items",
        "field": "items",
        "hint": "fix it",
        "expected": {"kind": "array"},
        "received": 3,
        "retryable": False,
    }
    with pytest.raises(ContractError) as caught:
        _send_stub(tmp_path, _stub_reply({"ok": False, "error": error}))
    detail = caught.value.detail
    assert detail.code is ErrorCode.INVALID_ARGUMENT
    assert detail.message == "INVALID_ARGUMENT: bad items"
    assert detail.field == "items"
    assert detail.hint == "fix it"
    assert detail.expected == {"kind": "array"}
    assert detail.received == 3


@pytest.mark.parametrize(
    ("error", "want_code", "want_op_id", "want_host_code", "want_incident_id"),
    [
        (
            {"code": "TIMEOUT_UNKNOWN_OUTCOME", "message": "lost", "op_id": "server-op", "retryable": False},
            ErrorCode.TIMEOUT_UNKNOWN_OUTCOME,
            "server-op",
            None,
            None,
        ),
        (
            {"code": "HOST_ERROR", "message": "boom", "host_code": "E42", "retryable": False},
            ErrorCode.HOST_ERROR,
            None,
            "E42",
            None,
        ),
        (
            {"code": "INTERNAL", "message": "boom", "incident_id": "inc-9", "retryable": False},
            ErrorCode.INTERNAL,
            None,
            None,
            "inc-9",
        ),
        (
            {"code": "PRECONDITION_FAILED", "message": "no doc", "precondition": "document_open", "retryable": False},
            ErrorCode.PRECONDITION_FAILED,
            None,
            None,
            None,
        ),
    ],
)
def test_send_stub_error_codes_preserve_ids(
    tmp_path: Path,
    error: dict[str, Any],
    want_code: ErrorCode,
    want_op_id: str | None,
    want_host_code: str | None,
    want_incident_id: str | None,
) -> None:
    with pytest.raises(ContractError) as caught:
        _send_stub(tmp_path, _stub_reply({"ok": False, "error": error}))
    detail = caught.value.detail
    assert detail.code is want_code
    assert detail.op_id == want_op_id
    assert detail.host_code == want_host_code
    if want_incident_id is not None:
        assert detail.incident_id == want_incident_id
    else:
        assert detail.incident_id is None
    if error["code"] == "PRECONDITION_FAILED":
        assert detail.precondition is not None
        assert detail.precondition.value == "model_open"
