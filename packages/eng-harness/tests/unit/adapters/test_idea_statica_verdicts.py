"""IDEA host-verdict mapping on the new check-results shape (plan 0020 T5; spec 0020 AC10, section 4.5).

Items are written from the server shape (`idea-statica-mcp@5c154b5:src/idea_statica_mcp/tools/results.py`
`CheckVerdictItem`): `source: host`, `ratio` beside the percent presentation, `status` PASS/FAIL/
NOT_APPLICABLE/ERROR. The rules kept from spec 0014: no status upgrade, governing from the highest ratio,
zero with pass to the engineer, empty results to `PRECONDITION_FAILED`, kernel messages verbatim.
"""

from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode, Precondition
from eng_contract.kinds.verdicts import VerdictSet
from eng_contract.verdicts import Subject, SubjectKind, Verdict, VerdictSource, VerdictStatus

from eng_harness.adapters.idea_statica_mcp import _verdicts as statica_verdicts


def _item(
    name: str,
    *,
    status: str = "PASS",
    ratio: float | None = 0.5,
    connection: str = "CON1",
    guid: str = "guid-1",
    case: str | None = "LC1",
    code: str = "EN 1993",
) -> dict[str, Any]:
    return {
        "source": "host",
        "check_id": None,
        "name": name,
        "code": code,
        "subject": {"kind": "connection", "id": guid, "name": connection, "component": name, "case": case},
        "demand": None,
        "capacity": None,
        "ratio": ratio,
        "ratio_limit": 1.0,
        "status": status,
    }


def _connection(
    name: str = "CON1",
    *,
    guid: str = "guid-1",
    passed: bool = True,
    calculated: bool = True,
) -> dict[str, Any]:
    return {
        "identifier": guid,
        "name": name,
        "calculated": calculated,
        "passed": passed,
        "bolts": [],
        "plates": [],
        "welds": [],
        "kernel_messages": [],
    }


def _payload(items: list[dict[str, Any]], connections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"items": items, "connections": connections or [_connection()], "kernel_messages": []}


def test_no_status_upgrade() -> None:
    """AC10: a host FAIL is never PASS, a host PASS above the limit is never PASS, zero PASS goes to the engineer."""
    for ratio in (0.0, 0.5, 1.0, 1.5, 99.0):
        verdict = statica_verdicts.map_check(
            _item("Bolts", status="FAIL", ratio=ratio), design_code="EN 1993", route="legacy21"
        )
        assert verdict.status is not VerdictStatus.PASS
        assert verdict.source is VerdictSource.HOST
        assert verdict.ratio_limit == 1.0
    over = statica_verdicts.map_check(
        _item("Bolts", status="PASS", ratio=1.03), design_code="EN 1993", route="legacy21"
    )
    assert over.status is VerdictStatus.NEEDS_ENGINEER
    assert over.ratio == 1.03
    zero = statica_verdicts.map_check(
        _item("Buckling", status="PASS", ratio=0.0), design_code="EN 1993", route="legacy21"
    )
    assert zero.status is VerdictStatus.NEEDS_ENGINEER
    assert any("utilization is exactly zero" in a for a in zero.assumptions)


def test_set_properties_and_governing() -> None:
    """AC10: one verdicts.set/1, host-only, counts match, governing is the highest ratio per connection."""
    payload = _payload(
        [
            _item("Plates", ratio=0.5),
            _item("Bolts", ratio=0.9),
            _item("Skip", status="NOT_APPLICABLE", ratio=0.1),
        ]
    )
    result = statica_verdicts.build_verdict_set(
        payload, design_code="EN 1993", route="legacy21", load_map_confirmed=False
    )
    assert isinstance(result, VerdictSet)
    assert result.draft is True  # load map unconfirmed
    assert all(v.source is VerdictSource.HOST for v in result.verdicts)
    tally = {s: sum(1 for v in result.verdicts if v.status is s) for s in VerdictStatus}
    assert result.counts == tally
    governing = [v for v in result.verdicts if v.governing]
    assert [v.check_id for v in governing] == ["idea:bolts"]
    first = result.verdicts[0]
    assert first.subject.id == "CON1"
    assert first.subject.case == "LC1"
    assert first.code == "EN 1993"
    assert statica_verdicts.HOST_ASSUMPTION in first.assumptions

    confirmed = statica_verdicts.build_verdict_set(
        payload, design_code="EN 1993", route="legacy21", load_map_confirmed=True
    )
    assert confirmed.draft is False
    rest = statica_verdicts.build_verdict_set(payload, design_code="EN 1993", route="rest", load_map_confirmed=True)
    assert rest.draft is True  # route rest always draft (spec 0014 rule kept)
    assert "design code declared in the design basis, not read from the host" in rest.verdicts[0].assumptions


def test_empty_is_precondition() -> None:
    """AC10: no items, or no calculated connection, is PRECONDITION_FAILED analysis_current."""
    payloads: list[dict[str, Any]] = [
        {"items": [], "connections": [], "kernel_messages": []},
        _payload([_item("Plates")], [_connection(calculated=False)]),
        _payload([], [_connection()]),
    ]
    for payload in payloads:
        with pytest.raises(ContractError) as caught:
            statica_verdicts.build_verdict_set(
                payload, design_code="EN 1993", route="legacy21", load_map_confirmed=True
            )
        assert caught.value.detail.code is ErrorCode.PRECONDITION_FAILED
        assert caught.value.detail.precondition is Precondition.analysis_current


def test_passed_disagreement() -> None:
    """AC10: passed=true over a host FAIL adds idea:connection NEEDS_ENGINEER; passed=false never does."""
    disagree = statica_verdicts.build_verdict_set(
        _payload([_item("Welds", status="FAIL", ratio=1.12)]),
        design_code="EN 1993",
        route="legacy21",
        load_map_confirmed=True,
    )
    extra = [v for v in disagree.verdicts if v.check_id == "idea:connection"]
    assert len(extra) == 1
    assert extra[0].status is VerdictStatus.NEEDS_ENGINEER
    assert extra[0].subject.id == "CON1"
    assert any("connection passed disagrees with its checks" in a for a in extra[0].assumptions)

    passed_false = statica_verdicts.build_verdict_set(
        _payload([_item("Welds", status="FAIL", ratio=0.8)], [_connection(passed=False)]),
        design_code="EN 1993",
        route="legacy21",
        load_map_confirmed=True,
    )
    assert [v for v in passed_false.verdicts if v.check_id == "idea:connection"] == []


def test_host_only_construction() -> None:
    """AC10: a non-host item offered to the set is a construction error, never a merged verdict."""
    item = _item("Plates")
    item["source"] = "code_pack"
    with pytest.raises(ValueError, match="non-host"):
        statica_verdicts.build_verdict_set(
            _payload([item]), design_code="EN 1993", route="legacy21", load_map_confirmed=True
        )
    host = statica_verdicts.build_verdict_set(
        _payload([_item("Plates")]), design_code="EN 1993", route="legacy21", load_map_confirmed=True
    )
    code_pack = Verdict(
        source=VerdictSource.CODE_PACK,
        check_id="aci318_14.flexure.beam_moment",
        code="ACI 318-14",
        clause="22.3",
        subject=host.verdicts[0].subject,
        ratio=0.5,
        status=VerdictStatus.NEEDS_ENGINEER,
        trace_ref="#/traces/0",
        assumptions=[],
    )
    with pytest.raises(ValueError, match=r"^a verdicts\.set of IDEA host checks may not contain a code_pack verdict$"):
        statica_verdicts.require_host_only([*host.verdicts, code_pack])


def test_kernel_messages_verbatim() -> None:
    """AC10: kernel messages come back exactly as the host sent them, never cut or paraphrased."""
    message = "kernel: " + "z" * 900
    payload = _payload([_item("Plates")])
    payload["kernel_messages"] = [{"connection_id": "guid-1", "code": "K1", "severity": "warning", "message": message}]
    messages = statica_verdicts.kernel_messages(payload)
    assert messages == [{"connection_id": "guid-1", "code": "K1", "severity": "warning", "message": message}]


def test_slug_code_and_subject_fallbacks() -> None:
    """Slug, case cut at 200, and the design-basis code (never the item code when one is given)."""
    assert statica_verdicts.slug("Plates") == "plates"
    assert statica_verdicts.slug("") == "check"
    verdict = statica_verdicts.map_check(
        _item("Plate Check", ratio=0.875, case="C" * 250),
        design_code="AISC 360-16",
        route="legacy21",
    )
    assert verdict.check_id == "idea:plate_check"
    assert verdict.code == "AISC 360-16"
    assert verdict.subject.case == "C" * 200
    assert verdict.subject.kind is SubjectKind.JOINT
    assert verdict.demand is None
    assert verdict.capacity is None
    assert verdict.clause is None
    assert verdict.trace_ref is None
    assert verdict.governing is False
    bare = statica_verdicts.map_check({"status": "PASS", "ratio": 0.5, "code": "SAC"}, design_code="", route="legacy21")
    assert bare.check_id == "idea:check"
    assert bare.code == "SAC"
    assert bare.subject.id == "connection"
    assert bare.subject.case is None


def test_tie_governing() -> None:
    """AC10: tied highest ratios are all governing, per connection."""
    payload = _payload(
        [_item("Plates", ratio=0.8), _item("Bolts", ratio=0.8)],
    )
    result = statica_verdicts.build_verdict_set(
        payload, design_code="EN 1993", route="legacy21", load_map_confirmed=True
    )
    assert [v.check_id for v in result.verdicts if v.governing] == ["idea:plates", "idea:bolts"]
    # The built set's subjects are the connection names, kind joint.
    assert all(v.subject.kind.value == "joint" for v in result.verdicts)
    assert Subject(kind=SubjectKind.JOINT, id="CON1").station_mm is None
