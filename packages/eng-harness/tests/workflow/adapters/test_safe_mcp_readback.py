"""SAFE joint-load read-back and check_model mapping over the fake (plan 0017 T7; spec 0017 AC17, 4.7).

The checker runs the real engine path (the real `ServerManager` against the fake server process):
every written load is read back from `safe_get_assigned_loads` and compared within the basis
tolerance, the punching dimensions read before and after the write must be equal unless the write
set them, and `safe_check_model` findings map to the harness issue kinds with the harness-only
integrity issues. The adapter import is at the top so a missing module fails the test.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.issues import Severity
from eng_contract.verdicts import Subject, SubjectKind

from eng_harness._kinds import JointLoad, JointLoads
from eng_harness.adapters.safe_mcp._checks import (
    READBACK_MISMATCH,
    SafeLoadChecker,
    compare_row,
    map_check_issues,
    soil_issues,
)
from eng_harness.adapters.safe_mcp._edits import SafeEditWriter
from eng_harness.adapters.safe_mcp._errors import success_body
from eng_harness.servers import CallEffect, ServerManager

from . import _safe_mcp_case as case

_START = 1_700_000_000_000
_TOL = 1e-6  # the basis `checks.readback_relative_tolerance_ratio` stand-in of these tests

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]


def _row(
    joint: str,
    pattern: str,
    fx: float = 0.0,
    fy: float = 0.0,
    fz: float = 0.0,
    mx: float = 0.0,
    my: float = 0.0,
    mz: float = 0.0,
    *,
    punch_x_mm: float | None = None,
    punch_y_mm: float | None = None,
) -> JointLoad:
    """One expected or written load row; the six components default to the clearing row."""
    return JointLoad(
        joint=joint,
        pattern=pattern,
        fx_kn=fx,
        fy_kn=fy,
        fz_kn=fz,
        mx_knm=mx,
        my_knm=my,
        mz_knm=mz,
        punch_x_mm=punch_x_mm,
        punch_y_mm=punch_y_mm,
    )


async def _open(tmp_path: Path, run: str, ids: SeededIdSource, manager: ServerManager) -> HostCall:
    """Write a `.FDB` copy, open it on the fake, and return the role-call helper."""
    source = tmp_path / f"{run}.FDB"
    source.write_bytes(b"model-v1")
    await manager.call(
        "safe",
        "main",
        "safe_open_model",
        {"op_id": ids.new_ulid(), "path": str(source)},
        CallEffect.WRITE,
    )

    async def call(tool: str, arguments: dict[str, Any], effect: CallEffect) -> Mapping[str, Any]:
        result = await manager.call("safe", "main", tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    return call


async def _assigned(call: HostCall) -> list[dict[str, Any]]:
    """The point-load rows the fake holds, in storage order (read from the text block: the tool is unlisted)."""
    raw = await call("safe_get_assigned_loads", {"object_type": "point", "offset": 0, "limit": 5000}, CallEffect.READ)
    return list(success_body(raw, tool="safe_get_assigned_loads")["data"]["items"])


def _dims(rows: list[dict[str, Any]]) -> dict[tuple[str, str], tuple[float | None, float | None]]:
    """The punch dimensions of assigned rows by `(joint, pattern)`; a missing key reads as null."""
    return {(row["object_name"], row["load_pattern"]): (row.get("x_dim_mm"), row.get("y_dim_mm")) for row in rows}


def _seeded(tmp_path: Path, name: str, seed: dict[str, Any]) -> Path:
    """A control file whose fake serves `seed` as its model (faults empty)."""
    path = tmp_path / name
    path.write_text(json.dumps({"faults": [], "seed": {"model": seed}}))
    return path


def test_load_mismatch(tmp_path: Path, control: Path) -> None:
    """AC17: every written load reads back within the basis tolerance, else `READBACK_MISMATCH`."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"readback-mismatch", clock)
    payload = JointLoads(
        loads=[
            _row("P1", "Dead", 10.0, 20.0, -150.0, 1.0, 2.0, 3.0),
            _row("P1", "Live", 0.0, 5.0, -50.0, 0.0, 0.0, 0.0),
            _row("P2", "Live"),  # all-zero: clears the (absent) assignment, announced by the import
        ]
    )

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            before = _dims(await _assigned(call))
            assert (await SafeEditWriter(call=call, ids=ids).import_joint_loads(payload)).written == 3
            checker = SafeLoadChecker(call=call, ids=ids)
            found = await checker.check(payload, before=before, tolerance_ratio=_TOL, locked=False)
            assert found.issues == ()
            assert found.summary.clean is True
            assert found.summary.errors == 0
            assert found.summary.warnings == 0
            assert found.summary.infos == 0

            tampered = JointLoads(
                loads=[
                    _row("P1", "Dead", 10.0, 20.0, -999.0, 1.0, 2.0, 3.0),
                    _row("P1", "Live", 0.0, 5.0, -50.0, 0.0, 0.0, 0.0),
                    _row("P2", "Live"),
                ]
            )
            mismatch = await checker.check(tampered, before=before, tolerance_ratio=_TOL, locked=False)
            assert len(mismatch.issues) == 1
            issue = mismatch.issues[0]
            assert issue.code == "READBACK_MISMATCH"
            assert issue.severity is Severity.ERROR
            assert issue.subject == Subject(kind=SubjectKind.JOINT, id="P1", case="Dead")
            assert mismatch.summary.clean is False

            ghost = await checker.check(
                JointLoads(loads=[_row("P9", "Dead", 1.0)]),
                before=before,
                tolerance_ratio=_TOL,
                locked=False,
            )
            assert len(ghost.issues) == 1
            assert "absent" in ghost.issues[0].message

            # The tolerance is relative: inside it reads back, outside it mismatches.
            inside = _row("P1", "Dead", 10.0, 20.0, -150.0 * (1.0 + 5e-7), 1.0, 2.0, 3.0)
            assert (
                await checker.check(JointLoads(loads=[inside]), before=before, tolerance_ratio=_TOL, locked=False)
            ).issues == ()
            outside = _row("P1", "Dead", 10.0, 20.0, -150.0 * (1.0 + 2e-6), 1.0, 2.0, 3.0)
            assert (
                await checker.check(JointLoads(loads=[outside]), before=before, tolerance_ratio=_TOL, locked=False)
            ).issues[0].code == "READBACK_MISMATCH"

            # Without a tolerance a quantity cannot be compared: unavailable, not a mismatch.
            assert [
                issue.code
                for issue in (await checker.check(tampered, before=before, tolerance_ratio=None, locked=False)).issues
            ] == ["READBACK_UNAVAILABLE", "READBACK_UNAVAILABLE"]

            # An error reply from a read raises the mapped code (returned, never raised, by the manager).
            case.arm_fault(control, "timeout_before_apply", "safe_get_assigned_loads")
            with pytest.raises(ContractError) as refused_read:
                await checker.check(payload, before=before, tolerance_ratio=_TOL, locked=False)
            assert refused_read.value.detail.code is ErrorCode.TIMEOUT_NO_EFFECT

        # A cleared row that is still present is a mismatch, not a verified clear.
        held_control = _seeded(
            tmp_path,
            "held-control.json",
            {
                "assigned": [
                    {
                        "object_type": "point",
                        "object_name": "P3",
                        "load_pattern": "Live",
                        "fx_kN": 1.0,
                        "fy_kN": 0.0,
                        "fz_kN": -5.0,
                        "mx_kNm": 0.0,
                        "my_kNm": 0.0,
                        "mz_kNm": 0.0,
                    }
                ]
            },
        )
        held_manager = ServerManager(case.make_safe_config(tmp_path, held_control), tmp_path / "run-held")
        async with held_manager:
            held_call = await _open(tmp_path, "run-held", ids, held_manager)
            held = await SafeLoadChecker(call=held_call, ids=ids).check(
                JointLoads(loads=[_row("P3", "Live")]), before={}, tolerance_ratio=_TOL, locked=False
            )
            assert len(held.issues) == 1
            assert held.issues[0].code == "READBACK_MISMATCH"
            assert "still present" in held.issues[0].message

        # A row the host cannot map is unexpected, never a mismatch.
        broken_control = _seeded(
            tmp_path,
            "broken-control.json",
            {
                "assigned": [
                    {
                        "object_type": "point",
                        "object_name": "P3",
                        "load_pattern": "Live",
                        "fx_kN": "bad",
                        "fy_kN": 0.0,
                        "fz_kN": -5.0,
                        "mx_kNm": 0.0,
                        "my_kNm": 0.0,
                        "mz_kNm": 0.0,
                    }
                ]
            },
        )
        broken_manager = ServerManager(case.make_safe_config(tmp_path, broken_control), tmp_path / "run-broken")
        async with broken_manager:
            broken_call = await _open(tmp_path, "run-broken", ids, broken_manager)
            with pytest.raises(ContractError) as unexpected:
                await SafeLoadChecker(call=broken_call, ids=ids).check(
                    JointLoads(loads=[_row("P3", "Live", 1.0, 0.0, -5.0)]),
                    before={},
                    tolerance_ratio=_TOL,
                    locked=False,
                )
            assert unexpected.value.detail.code is ErrorCode.HOST_ERROR
            assert unexpected.value.detail.host_code == "UNEXPECTED_REPLY"

    anyio.run(body)

    # One field at a time: each component is compared on its own, exactly at the boundary.
    base = _row("P1", "Dead", 1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
    seen = {
        "object_name": "P1",
        "load_pattern": "Dead",
        "fx_kN": 1.0,
        "fy_kN": 2.0,
        "fz_kN": 3.0,
        "mx_kNm": 4.0,
        "my_kNm": 5.0,
        "mz_kNm": 6.0,
        "x_dim_mm": None,
        "y_dim_mm": None,
    }
    assert compare_row(base, dict(seen), (None, None), _TOL) is None
    for key, value in (
        ("fx_kN", 1.0),
        ("fy_kN", 2.0),
        ("fz_kN", 3.0),
        ("mx_kNm", 4.0),
        ("my_kNm", 5.0),
        ("mz_kNm", 6.0),
    ):
        tampered = dict(seen)
        tampered[key] = value + 1.0
        found = compare_row(base, tampered, (None, None), _TOL)
        assert found is not None
        assert found.code == READBACK_MISMATCH
        assert found.subject == Subject(kind=SubjectKind.JOINT, id="P1", case="Dead")
    exact = _row("P1", "Dead", 0.0, 0.0, 1.0)
    exact_seen = {"object_name": "P1", "load_pattern": "Dead", "x_dim_mm": None, "y_dim_mm": None}
    exact_seen.update({"fx_kN": 0.0, "fy_kN": 0.0, "fz_kN": 1.5, "mx_kNm": 0.0, "my_kNm": 0.0, "mz_kNm": 0.0})
    assert compare_row(exact, exact_seen, (None, None), 0.5) is None  # on the boundary reads back
    with pytest.raises(ContractError) as bad_before:
        compare_row(base, dict(seen), ("bad", None), _TOL)
    assert bad_before.value.detail.code is ErrorCode.HOST_ERROR
    assert bad_before.value.detail.host_code == "UNEXPECTED_REPLY"
    dimmed = _row("P1", "Dead", 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, punch_x_mm=400.0, punch_y_mm=600.0)
    bad_dim_seen = dict(seen)
    bad_dim_seen.update({"x_dim_mm": "bad", "y_dim_mm": 600.0})
    with pytest.raises(ContractError) as bad_dim:
        compare_row(dimmed, bad_dim_seen, (None, None), _TOL)
    assert bad_dim.value.detail.code is ErrorCode.HOST_ERROR
    assert bad_dim.value.detail.host_code == "UNEXPECTED_REPLY"


def test_punch_dimension_change_detected(tmp_path: Path, control: Path) -> None:
    """AC17: punch dimensions read before and after the write must be equal unless the write set them."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"readback-punch", clock)
    first = JointLoads(
        loads=[_row("P1", "Dead", 10.0, 20.0, -150.0, 1.0, 2.0, 3.0, punch_x_mm=400.0, punch_y_mm=600.0)]
    )
    second = JointLoads(loads=[_row("P1", "Dead", 10.0, 20.0, -150.0, 1.0, 2.0, 3.0, punch_x_mm=500.0)])

    async def body() -> None:
        config = case.make_safe_config(tmp_path, control)
        manager = ServerManager(config, tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            before = _dims(await _assigned(call))
            assert before[("P1", "Dead")] == (None, None)
            await SafeEditWriter(call=call, ids=ids).import_joint_loads(first)
            checker = SafeLoadChecker(call=call, ids=ids)
            assert (await checker.check(first, before=before, tolerance_ratio=_TOL, locked=False)).issues == ()
            after_first = _dims(await _assigned(call))
            assert after_first[("P1", "Dead")] == (400.0, 600.0)

            # The second write sets only x: y is silently cleared, so the read-back names punch_y_mm.
            await SafeEditWriter(call=call, ids=ids).import_joint_loads(second)
            drift = await checker.check(second, before=after_first, tolerance_ratio=_TOL, locked=False)
            assert len(drift.issues) == 1
            assert drift.issues[0].code == "READBACK_MISMATCH"
            assert "punch_y_mm" in drift.issues[0].message

            # Against the first write both dimensions drifted.
            stale = await checker.check(first, before=before, tolerance_ratio=_TOL, locked=False)
            assert len(stale.issues) == 2
            assert all(issue.code == "READBACK_MISMATCH" for issue in stale.issues)
            joined = " ".join(issue.message for issue in stale.issues)
            assert "punch_x_mm" in joined
            assert "punch_y_mm" in joined

    anyio.run(body)


def _battery() -> list[dict[str, Any]]:
    """One documented `safe_check_model` issue per mapped code, severity and subject kind (PLAN 12)."""
    return [
        {
            "severity": "error",
            "code": "UNIT_STATE_UNKNOWN",
            "subject": {"kind": "model", "id": "mdl_x"},
            "message": "u1",
        },
        {
            "severity": "error",
            "code": "JOINT_DUPLICATE",
            "subject": {"kind": "joint", "id": "J1,J2"},
            "message": "u2",
        },
        {
            "severity": "error",
            "code": "AREA_WITHOUT_SECTION",
            "subject": {"kind": "area", "id": "A9"},
            "message": "u3",
        },
        {
            "severity": "error",
            "code": "FRAME_WITHOUT_SECTION",
            "subject": {"kind": "frame", "id": "F9"},
            "message": "u4",
        },
        {
            "severity": "error",
            "code": "COMBINATION_MISSING_REFERENCE",
            "subject": {"kind": "load_combination", "id": "C9"},
            "message": "u5",
        },
        {"severity": "warning", "code": "AREA_LOAD_UPWARD", "subject": {"kind": "area", "id": "A9"}, "message": "u6"},
        {
            "severity": "warning",
            "code": "SPRING_TENSION_ONLY",
            "subject": {"kind": "spring", "id": "SOIL"},
            "message": "u7",
        },
        {
            "severity": "warning",
            "code": "COLUMN_NOT_ON_SLAB",
            "subject": {"kind": "frame", "id": "F9"},
            "message": "u8",
        },
        {
            "severity": "warning",
            "code": "ANALYSIS_WARNING",
            "subject": {"kind": "analysis", "id": "r1"},
            "message": "u9",
        },
        {
            "severity": "info",
            "code": "ANALYSIS_NOT_2D",
            "subject": {"kind": "model", "id": "mdl_x"},
            "message": "u10",
        },
        {
            "severity": "info",
            "code": "JOINT_LOAD_WITHOUT_COLUMN_DIMS",
            "subject": {"kind": "joint", "id": "P1"},
            "message": "u11",
        },
        {
            "severity": "info",
            "code": "CHECK_UNAVAILABLE",
            "subject": {"kind": "model", "id": "mdl_x"},
            "message": "u12",
        },
    ]


def test_safe_mcp_integrity_issues(tmp_path: Path, control: Path) -> None:
    """AC17: `safe_check_model` maps to harness kinds with the harness-only integrity issues."""
    clock = FixedClock(_START)
    ids = SeededIdSource(b"readback-integrity", clock)
    seeded = _seeded(
        tmp_path,
        "integrity-control.json",
        {
            # The detail rows are named from the area list (lane 12: the real server refuses an
            # unnamed details call), so the list carries the same five areas.
            "areas": [
                {"name": "A1", "section": "S1", "story": "Base"},
                {"name": "A2", "section": "S1", "story": "Base"},
                {"name": "A3", "section": "S1", "story": "Base"},
                {"name": "A4", "section": "S1", "story": "Base"},
                {"name": "A5", "section": "S1", "story": "Base"},
            ],
            "area_details": [
                {"name": "A1", "spring": "SOIL", "is_opening": False},
                {"name": "A2", "spring": None, "is_opening": False},
                {"name": "A3", "spring": None, "is_opening": True},
                {"name": "A4", "spring": "None", "is_opening": False},
                {"name": "A5", "spring": "", "is_opening": False},
            ]
        },
    )

    async def body() -> None:
        manager = ServerManager(case.make_safe_config(tmp_path, seeded), tmp_path / "run")
        async with manager:
            call = await _open(tmp_path, "run", ids, manager)
            case.arm_fault(seeded, "check_issues", "safe_check_model", issues=_battery())
            found = await SafeLoadChecker(call=call, ids=ids).check(
                JointLoads(loads=[]), before={}, tolerance_ratio=_TOL, locked=True
            )
            by_code = [(issue.code, issue.subject.kind, issue.subject.id, issue.severity) for issue in found.issues]
            assert ("SECTION_UNDEFINED", SubjectKind.AREA, "A9", Severity.ERROR) in by_code
            assert ("SECTION_UNDEFINED", SubjectKind.FRAME, "F9", Severity.ERROR) in by_code
            assert ("COMBO_REFERENCE_MISSING", SubjectKind.LOAD_COMBINATION, "C9", Severity.ERROR) in by_code
            assert ("JOINT_DUPLICATE", SubjectKind.JOINT, "J1,J2", Severity.ERROR) in by_code
            assert ("UNIT_STATE_UNKNOWN", SubjectKind.MODEL, "mdl_x", Severity.ERROR) in by_code
            assert ("AREA_LOAD_UPWARD", SubjectKind.AREA, "A9", Severity.WARNING) in by_code
            assert ("SPRING_TENSION_ONLY", SubjectKind.MODEL, "SOIL", Severity.WARNING) in by_code
            assert ("COLUMN_NOT_ON_SLAB", SubjectKind.FRAME, "F9", Severity.WARNING) in by_code
            assert ("ANALYSIS_WARNING", SubjectKind.MODEL, "r1", Severity.WARNING) in by_code
            assert ("ANALYSIS_NOT_2D", SubjectKind.MODEL, "mdl_x", Severity.INFO) in by_code
            assert ("JOINT_LOAD_WITHOUT_COLUMN_DIMS", SubjectKind.JOINT, "P1", Severity.INFO) in by_code
            assert ("CHECK_UNAVAILABLE", SubjectKind.MODEL, "mdl_x", Severity.INFO) in by_code
            # Harness-only: the locked model and every footing area without a spring (not the opening).
            assert ("MODEL_LOCKED", SubjectKind.MODEL, "model", Severity.INFO) in by_code
            assert ("AREA_WITHOUT_SOIL_SUPPORT", SubjectKind.AREA, "A2", Severity.WARNING) in by_code
            assert ("AREA_WITHOUT_SOIL_SUPPORT", SubjectKind.AREA, "A4", Severity.WARNING) in by_code
            assert ("AREA_WITHOUT_SOIL_SUPPORT", SubjectKind.AREA, "A5", Severity.WARNING) in by_code
            assert not [entry for entry in by_code if entry[2] in ("A1", "A3")]
            assert (found.summary.errors, found.summary.warnings, found.summary.infos) == (5, 7, 4)
            assert found.summary.clean is False

    anyio.run(body)


@pytest.mark.parametrize(
    "rows",
    [
        [
            {"severity": "critical", "code": "X", "subject": {"kind": "joint", "id": "J1"}, "message": "m"},
        ],  # unknown severity
        [
            {"severity": "error", "code": "X", "subject": {"kind": "beam", "id": "B1"}, "message": "m"},
        ],  # unknown subject kind
        [
            {"severity": "error", "code": 123, "subject": {"kind": "joint", "id": "J1"}, "message": "m"},
        ],  # non-string code
        [
            {"severity": "error", "code": "lowercase-x", "subject": {"kind": "joint", "id": "J1"}, "message": "m"},
        ],  # code outside the contract shape
        [
            {"severity": "error", "code": "X", "subject": {"kind": "joint"}, "message": "m"},
        ],  # subject without an id
        [
            {"severity": "error", "code": "X", "subject": {"kind": "joint", "id": "J1"}, "message": ""},
        ],  # empty message
        [None],  # a row that is not an object
        "not-a-list",  # issues that are not a list
    ],
)
def test_safe_mcp_issue_shape_refused(rows: Any) -> None:
    """AC13/AC17: a check_model issue outside the documented shape is `UNEXPECTED_REPLY`."""
    with pytest.raises(ContractError) as refused:
        map_check_issues(rows)
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "UNEXPECTED_REPLY"
    assert refused.value.detail.host_method == "safe_check_model"


@pytest.mark.parametrize(
    "details",
    [
        "not-a-list",  # details that are not a list
        [None],  # a row that is not an object
        [{"spring": "SOIL", "is_opening": False}],  # a row without a name
        [{"name": "A1", "spring": "SOIL"}],  # a row without the opening flag
        [{"name": "A1", "spring": 123, "is_opening": False}],  # a spring that is not a string
    ],
)
def test_safe_mcp_soil_shape_refused(details: Any) -> None:
    """AC17: an area-details row outside the documented shape is `UNEXPECTED_REPLY`."""
    with pytest.raises(ContractError) as refused:
        soil_issues(details)
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "UNEXPECTED_REPLY"
    assert refused.value.detail.host_method == "safe_get_area_details"
