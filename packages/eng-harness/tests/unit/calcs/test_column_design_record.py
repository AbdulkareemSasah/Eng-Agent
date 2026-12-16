"""Calc `harness.column_design_record` v1 (plan 0013 T12; spec 0013 4.2, AC22): hand-over values pass through sorted."""

import pytest
from pydantic import ValidationError

from eng_harness.calc import InputMeta, TraceBuilder
from eng_harness.calcs.column_design.design_record import RecordInput, column_design_record

_FP = "fp1:" + "b" * 64
_SHA = "b" * 64


def _input(**overrides: object) -> RecordInput:
    values: dict[str, object] = {
        "revision": "model.rev001",
        "fingerprint": _FP,
        "file_sha256": _SHA,
        "changed": [
            {"frame_id": "C2", "from_section": "C40", "to_section": "C60"},
            {"frame_id": "C1", "from_section": "C40", "to_section": "C50"},
        ],
        "selection": "res_00000000000000000000000001",
        "review": "res_00000000000000000000000002",
    }
    values.update(overrides)
    return RecordInput.model_validate(values)


def test_record_passes_through_sorted() -> None:
    body = column_design_record(_input(), InputMeta(refs={}), TraceBuilder())
    assert body.model_dump(mode="json") == {
        "revision": "model.rev001",
        "fingerprint": _FP,
        "file_sha256": _SHA,
        "changed": [
            {"frame_id": "C1", "from_section": "C40", "to_section": "C50"},
            {"frame_id": "C2", "from_section": "C40", "to_section": "C60"},
        ],
        "selection": "res_00000000000000000000000001",
        "review": "res_00000000000000000000000002",
    }


def test_record_refuses_duplicate_frame() -> None:
    with pytest.raises(ValidationError, match="duplicate frame id in changed"):
        _input(
            changed=[
                {"frame_id": "C1", "from_section": "C40", "to_section": "C50"},
                {"frame_id": "C1", "from_section": "C40", "to_section": "C60"},
            ]
        )
