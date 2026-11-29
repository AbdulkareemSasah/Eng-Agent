"""Generated change-set input for spec 0013 AC31 and plan 0013 T10."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.refs import parse_ref

from eng_harness.calc import InputMeta, RefMeta, TraceBuilder
from eng_harness.calcs import REGISTRY
from eng_harness.calcs.edit_cycle.change_set_check import CheckInput, change_set_check

CASE_PATH = Path(__file__).resolve().parents[2] / "data" / "golden" / "edit_cycle" / "check-resolve-select.json"
ANSWER_KIND = "basis.engineer_input/1"
GENERATED_KIND = "harness.generated_change_set/1"
DIGEST = "ab" * 32
KINDS = {
    "frames": "model.frame_placements/1",
    "areas": "model.area_placements/1",
    "sections": "model.sections/1",
    "restraints": "model.joint_restraints/1",
    "names": "harness.csi_name_lists/1",
    "diff": "harness.model_diff/1",
    "basis": "basis.design_basis/1",
}
BODY_KEYS = ("status", "resolved", "issues", "complete")
C1_ITEM = {"id": "c1", "kind": "frame_section", "frames": ["C1"], "section": "C400"}


def _case() -> dict[str, Any]:
    case: dict[str, Any] = json.loads(CASE_PATH.read_text(encoding="utf-8"))
    return case


def _generated(items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"source": "harness.column_change_set", "items": items or [C1_ITEM], "issues": []}


def _check(change_set: dict[str, Any], change_kind: str, trace: TraceBuilder | None = None) -> Any:
    """Run the check on the golden case input with `change_set`, whose record has kind `change_kind`."""
    case = _case()
    raw = copy.deepcopy(case["input"])
    raw["change_set"] = change_set
    kinds = KINDS | {"change_set": change_kind}
    meta = InputMeta(
        refs={
            name: RefMeta(
                result_id=parse_ref(result_id)[0],
                ref=result_id,
                kind=kinds[name],
                complete=True,
                model_id=None,
                model_revision=None,
                parents=(),
                producer_tool="fixture_tool",
            )
            for name, result_id in case["refs"].items()
        }
    )
    return change_set_check(CheckInput.model_validate(raw), meta, trace or TraceBuilder())


def _body(result: Any) -> dict[str, Any]:
    dumped = result.model_dump(mode="json")
    return {key: dumped[key] for key in BODY_KEYS}


def test_accepts_generated_set() -> None:
    """AC31/Q4: version 2 checks a generated change-set record like an answer and records its source."""
    generated = _check(_generated(), GENERATED_KIND)
    answer = _check({"items": [C1_ITEM]}, ANSWER_KIND)
    assert _body(generated)["status"] == "PASS"
    assert _body(generated)["resolved"] == [{"item_id": "c1", "kind": "frame_section", "targets": ["C1"], "values": []}]
    assert _body(generated) == _body(answer)


def test_generated_set_records_its_source_in_the_trace() -> None:
    """AC31/Q4: the trace holds the source and the item count of the generated record, each with its reference."""
    trace = TraceBuilder()
    _check(_generated(), GENERATED_KIND, trace)
    built = trace.build(REGISTRY["harness.change_set_check"], DIGEST)
    inputs = {entry.name: entry for entry in built.inputs}
    change_ref = _case()["refs"]["change_set"]
    assert (inputs["source"].value, inputs["source"].ref) == ("harness.column_change_set", f"{change_ref}#/source")
    assert (inputs["items"].value, inputs["items"].ref) == (1, f"{change_ref}#/items")


def test_generated_set_under_the_answer_kind_is_refused() -> None:
    """AC31/Q4: a generated change set whose record kind is the answer kind does not match its record kind."""
    with pytest.raises(ContractError) as caught:
        _check(_generated(), ANSWER_KIND)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "change_set"


def test_generated_set_with_a_repeated_item_id_is_refused() -> None:
    """AC31/Q4: item ids of a generated change set are unique, as for an answer."""
    repeated = [{"id": "c1", "kind": "frame_section", "frames": ["B1"], "section": "C400"}, C1_ITEM]
    with pytest.raises(ContractError) as caught:
        _check(_generated(repeated), GENERATED_KIND)
    assert caught.value.detail.code is ErrorCode.INVALID_ARGUMENT
    assert caught.value.detail.field == "change_set"
