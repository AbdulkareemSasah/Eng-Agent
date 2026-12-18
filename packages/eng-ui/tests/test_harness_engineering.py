"""Batch B of the harness link (docs/linking.md items 13 and 24): `audit` and `run_engineering` over a real kit run,
plus pure translations from harness payloads. The gateway translates harness records and never designs: a kind that
is absent shows as absent, host verdicts stay labelled as the program's own, and SBC 304 checks stay
needs_engineer. The oracle is always the harness's own record (the journal, or the validated payload), never a
copied number."""

# The implementer creates exactly these module-level functions in eng_ui.harness_link (payload in, screen records
# out; every value copied from the payload, a field the payload does not carry stays empty or None):
#   _changes_from_model_diff(payload: ModelDiff) -> tuple[MemberChange, ...]
#       One row per property of each "changed" change: member "/".join(change.key), member_kind change.section,
#       prop property.pointer, before/after str(value) ("" for None), unit property.unit or "", kind from
#       change.change, by "agent", step_id "".
#   _drifts_from_analysis_summary(payload: AnalysisSummary) -> tuple[DriftRow, ...]
#       One row per governing_drift entry: direction the dict entry name, story the entry story, ratio the entry
#       ratio, limit payload.limit_ratio, limit_ref payload.limit_ref, ratio_before None.
#   _verdicts(payload: VerdictSet | HostDesignVerdicts) -> tuple[Verdict, ...]   (eng_ui.engineering.Verdict)
#       check_id, code, clause or "", title check_id, subject subject.id, demand/capacity the Quantity values or
#       None (never 0), unit the demand or capacity unit or "", ratio copied, combo subject.case or "",
#       trace_id trace_ref or "", note "; ".join(assumptions), source payload source value ("host"/"code_pack").
#       A verdict whose code is "SBC 304-2018" or whose check_id starts "sbc304_2018." is shown NEEDS_ENGINEER
#       whatever the payload status says, with SBC_CLAUSE_UNCONFIRMED in its note.
#   _traces(payload: VerdictSet | HostDesignVerdicts) -> tuple[CalcTrace, ...]
#       trace_id "#/traces/<i>", check_id trace.calc_id, subject trace.subject.id or "", clause/title/demand/
#       capacity "", ratio None, status mapped (a trace with no status is not shown), assumptions (), gaps ().
#       Inputs/constants/steps keep name, value (str), unit or "" and source (the input ref or "", the cited
#       source, the step source); a step's substituted is "" because the payload carries no substituted text.
#   _assumptions_from_design_basis(payload: DesignBasis) -> tuple[Assumption, ...]
#       One per field in payload order: name the path, value str(value), unit or "", source the SourceKind of the
#       source scheme, detail containing the field source and its citation when it has one, confirmed copied,
#       confidence None, used_by ().
#   _members_from_design_summary(payload: DesignSummary) -> tuple[MemberResult, ...]
#       One per payload.members entry: member subject_id, member_kind subject_kind value, story/section/combo "",
#       ratio and check_id copied (ratio None stays None), status mapped, ratio_before None.
#   _messages_from_model_check(payload: ModelCheck) -> tuple[HostMessage, ...]
#       One per issue: program "", severity by value, text the issue message, subject subject.id, code the issue
#       code, step_id "".
#   _schedule_from_footing_schedule(payload: FootingSchedule) -> tuple[ScheduleRow, ...]
#       One per footing: mark design.id, member_kind "footing", size naming Lx_mm, Ly_mm and h_mm, source
#       design.source, concrete "" (the payload carries no concrete class).
# Kinds with no payload model found in the public kind modules, so no pure test is written for them (the kit-run
# tests still pin them absent): SAFE displacements and settlement, Revit quantities, Revit model warnings, the
# write tools' own change_set kind, and decision-point alternatives (footing_fix_strategy options live in the
# journal's decision_made payload, not in a result kind). Kinds whose payload model exists but carries no field
# a screen record could show without inventing one are also left to the absent-means-absent kit tests:
# harness.safe_soil_pressures/1 (no limit in the payload), harness.etabs_analysis_messages/1 (host-shaped rows),
# harness.frame_element_map/1 (no record type holds the pairs), harness.csi_model_status/1 (no revision,
# fingerprint or connected state), and the raw tool-call oplog (journal step arguments, never result kinds).
# `integrity` is not tested: the public journal reader (JournalReader.events, Event) exposes no chain hash.

import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from eng_contract.kinds.basis import DesignBasis
from eng_contract.kinds.issues import ModelCheck
from eng_contract.kinds.verdicts import VerdictSet
from eng_harness import runs
from eng_harness.journal import Event, EventType
from eng_harness.journal import StepView as JournalStepView
from eng_harness.kinds.calcs import DesignSummary, ModelDiff
from eng_harness.kinds.edit_cycle import AnalysisSummary, HostDesignVerdicts
from eng_harness.kinds.footing import FootingSchedule
from eng_harness.testing import KIT_WORKFLOW, kit_services, write_kit_config

from eng_ui import harness_link
from eng_ui.engineering import Actor, ChangeKind, CheckStatus, DriftRow, GateKind, LimitRow, Severity, SourceKind
from eng_ui.gateway import GatewayError, PermissionMode, RunDetail, RunState
from eng_ui.harness_link import LinkedGateway
from eng_ui.i18n import LABELS, LANGS
from eng_ui.screens import run_engineering, run_view

ENGINEER = "Test Engineer"
TIMEOUT_S = 30.0
_SHA = "a" * 64
_REF = "res_00000000000000000000000002#/fields/limits.drift_ratio"
_MODEL_ID = "mdl_" + "0" * 26


def _gateway_at(root: Path, steps: list[str]) -> tuple[LinkedGateway, dict[str, str]]:
    environ = {"ENG_WORKSPACE": str(root)}
    gw = LinkedGateway(environ, services=kit_services(), run_input=lambda _f, _m: {"steps": steps}, report=False)
    return gw, environ


def _gateway(tmp_path: Path, steps: list[str]) -> tuple[LinkedGateway, dict[str, str]]:
    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    return _gateway_at(root, steps)


def _until(gw: LinkedGateway, run_id: str, ready: Callable[[RunDetail], bool]) -> RunDetail:
    deadline = time.monotonic() + TIMEOUT_S
    while time.monotonic() < deadline:
        detail = gw.run(run_id)
        if detail is not None and ready(detail):
            return detail
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not reach the state in {TIMEOUT_S} s: {gw.run(run_id)}")


def _drive_to_done(gw: LinkedGateway, run_id: str) -> None:
    """Answer the kit approval, data and sign-off requests through the gateway, as the screens answer them."""
    detail = _until(gw, run_id, lambda d: bool(d.approvals))
    approval = gw.approval(detail.approvals[0])
    assert approval is not None
    gw.answer_approval(
        approval.request_id, shown_sha256=approval.shown_sha256, approve=True, reason="", engineer=ENGINEER
    )
    detail = _until(gw, run_id, lambda d: bool(d.inputs))
    asked = gw.input_request(detail.inputs[0])
    assert asked is not None
    gw.answer_input(asked.request_id, {"label": "kit label"}, ENGINEER, shown_sha256=asked.shown_sha256)
    detail = _until(gw, run_id, lambda d: d.awaiting_sign_off)
    gw.sign_off(run_id, ENGINEER, {}, shown_sha256=detail.sign_off_sha256)
    _until(gw, run_id, lambda d: d.summary.state is RunState.DONE)


def _journal_events(environ: dict[str, str], run_id: str) -> list[Event]:
    with closing(runs.open_journal(runs.open_workspace(environ), run_id)) as journal:
        return journal.events()


def _journal_steps(environ: dict[str, str], run_id: str) -> list[JournalStepView]:
    with closing(runs.open_journal(runs.open_workspace(environ), run_id)) as journal:
        return [step for step in journal.steps() if not step.inserted]


def _strings(value: object) -> list[str]:
    """Every string inside a JSON value, in order (the tool arguments of a step_started event)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        found: list[str] = []
        for item in value.values():
            found.extend(_strings(item))
        return found
    if isinstance(value, list):
        found = []
        for item in value:
            found.extend(_strings(item))
        return found
    return []


def _translation(name: str, method: str) -> Any:
    """The pure translation function the implementer creates; missing, it refuses exactly as the gateway does."""
    found = getattr(harness_link, name, None)
    if found is None:
        raise GatewayError(f"{method}: not linked to the harness yet")
    return found


_MISSING_FIELD: object = object()


def _screen_function(module: object, name: str) -> Any:
    """A pure screen helper the implementer creates, reached by name so this file type-checks before it exists."""
    found = getattr(module, name, None)
    assert found is not None, f"{name} is missing from {getattr(module, '__name__', module)}"
    return found


def _field(row: object, name: str) -> Any:
    """A view field the implementer creates, reached by name so this file type-checks before it exists."""
    value = getattr(row, name, _MISSING_FIELD)
    assert value is not _MISSING_FIELD, f"{type(row).__name__}.{name} is missing"
    return value


def _calc_parts(calc_id: str, version: int = 1) -> dict[str, Any]:
    """The calc/draft/trace head every calc payload carries, naming the calc the payload claims to be."""
    return {
        "calc": {"id": calc_id, "version": version, "content_sha256": _SHA, "status": "draft"},
        "draft": True,
        "trace": {
            "calc_id": calc_id,
            "calc_version": str(version),
            "content_sha256": _SHA,
            "inputs": [],
            "constants": [],
            "steps": [],
            "outputs": [],
        },
    }


def _model_diff() -> ModelDiff:
    """One changed member with two properties: one text without a unit, one measured in millimetres."""
    return ModelDiff.model_validate(
        {
            **_calc_parts("harness.model_diff"),
            "before": {"model_id": _MODEL_ID, "model_revision": 3, "covered": ["model.frame_placements/1"]},
            "after": {"model_id": _MODEL_ID, "model_revision": 4, "covered": ["model.frame_placements/1"]},
            "tolerances": {},
            "changes": [
                {
                    "section": "model.frame_placements/1",
                    "key": ["C1"],
                    "change": "changed",
                    "before": None,
                    "after": None,
                    "properties": [
                        {
                            "pointer": "/section",
                            "before": "C30",
                            "after": "C40",
                            "unit": None,
                            "quantity_kind": None,
                            "tolerance": None,
                            "rule": "D4",
                        },
                        {
                            "pointer": "/depth_mm",
                            "before": 400,
                            "after": 450,
                            "unit": "mm",
                            "quantity_kind": "length",
                            "tolerance": 1.0,
                            "rule": "D4",
                        },
                    ],
                }
            ],
            "within_tolerance": [],
            "not_compared": [],
            "counts": {
                "model.frame_placements/1": {
                    "added": 0,
                    "removed": 0,
                    "changed": 1,
                    "ambiguous": 0,
                    "unchanged": 0,
                    "within_tolerance": 0,
                }
            },
            "identical": False,
            "complete": True,
        }
    )


def _analysis_summary() -> AnalysisSummary:
    """Governing drift per direction against its own limit; the X story exceeds it, the Y story does not."""
    return AnalysisSummary.model_validate(
        {
            **_calc_parts("harness.analysis_summary"),
            "status": "NEEDS_ENGINEER",
            "counts": {"error": 0, "warning": 0, "info": 0, "unclassified": 0},
            "has_errors": False,
            "has_unclassified": False,
            "limit_ratio": 0.01,
            "limit_ref": _REF,
            "governing_drift": {
                "X": {"story": "S3", "case": "EQX", "ratio": 0.012},
                "Y": {"story": "S1", "case": "EQY", "ratio": 0.004},
            },
            "exceeding": [{"direction": "X", "story": "S3", "case": "EQX", "ratio": 0.012}],
        }
    )


def _verdict_set() -> VerdictSet:
    """A code-pack pass, an ETABS host failure, an unconfirmed SBC 304 row (the pack's NEEDS_ENGINEER), a confirmed SBC
    304 failure and pass, and a not-applicable check: the screen shows each status exactly as the payload says."""
    return VerdictSet.model_validate(
        {
            "verdicts": [
                {
                    "source": "code_pack",
                    "check_id": "aci318_14.flexure.beam_moment",
                    "code": "ACI 318-14",
                    "clause": "22.3",
                    "subject": {"kind": "frame", "id": "B1"},
                    "demand": {"value": 100.0, "unit": "kN.m"},
                    "capacity": {"value": 200.0, "unit": "kN.m"},
                    "ratio": 0.5,
                    "ratio_limit": 1.0,
                    "status": "PASS",
                    "governing": True,
                    "trace_ref": "#/traces/0",
                    "assumptions": ["fixed supports"],
                },
                {
                    "source": "host",
                    "check_id": "etabs.pmm",
                    "code": "ETABS P-M-M",
                    "clause": None,
                    "subject": {"kind": "frame", "id": "C1", "station_mm": 1200.0, "case": "PMM"},
                    "demand": {"value": 240.0, "unit": "kN.m"},
                    "capacity": {"value": 200.0, "unit": "kN.m"},
                    "ratio": 1.2,
                    "ratio_limit": 1.0,
                    "status": "FAIL",
                    "trace_ref": None,
                    "assumptions": [],
                },
                {
                    "source": "code_pack",
                    "check_id": "sbc304_2018.unconfirmed_aci_318_14_13_3_1_1.bearing_pressure_service",
                    "code": "SBC 304-2018",
                    "clause": "13.3.1.1",
                    "subject": {"kind": "footing", "id": "F1"},
                    "demand": {"value": 100.0, "unit": "kPa"},
                    "capacity": {"value": 200.0, "unit": "kPa"},
                    "ratio": 0.5,
                    "ratio_limit": 1.0,
                    "status": "NEEDS_ENGINEER",
                    "trace_ref": "#/traces/1",
                    "assumptions": [],
                },
                {
                    "source": "code_pack",
                    "check_id": "sbc304_2018.13_3_1_1.bearing_pressure_ultimate",
                    "code": "SBC 304-2018",
                    "clause": "13.3.1.1",
                    "subject": {"kind": "footing", "id": "F2"},
                    "demand": {"value": 260.0, "unit": "kPa"},
                    "capacity": {"value": 200.0, "unit": "kPa"},
                    "ratio": 1.3,
                    "ratio_limit": 1.0,
                    "status": "FAIL",
                    "trace_ref": "#/traces/2",
                    "assumptions": ["clause confirmed by the owner (test data)"],
                },
                {
                    "source": "code_pack",
                    "check_id": "sbc304_2018.13_3_1_1.bearing_pressure_service_confirmed",
                    "code": "SBC 304-2018",
                    "clause": "13.3.1.1",
                    "subject": {"kind": "footing", "id": "F3"},
                    "demand": {"value": 120.0, "unit": "kPa"},
                    "capacity": {"value": 200.0, "unit": "kPa"},
                    "ratio": 0.6,
                    "ratio_limit": 1.0,
                    "status": "PASS",
                    "trace_ref": "#/traces/3",
                    "assumptions": [],
                },
                {
                    "source": "code_pack",
                    "check_id": "aci318_14.10_6_1_1.longitudinal_reinforcement_limits",
                    "code": "ACI 318-14",
                    "clause": "10.6.1.1",
                    "subject": {"kind": "frame", "id": "C3"},
                    "demand": None,
                    "capacity": None,
                    "ratio": None,
                    "ratio_limit": 1.0,
                    "status": "NOT_APPLICABLE",
                    "trace_ref": "#/traces/0",
                    "assumptions": [],
                },
            ],
            "traces": [
                {
                    "calc_id": "aci318_14.flexure.beam_moment",
                    "calc_version": "1.0.0",
                    "content_sha256": _SHA,
                    "subject": {"kind": "frame", "id": "B1"},
                    "inputs": [{"name": "Mu", "value": 100.0, "unit": "kN.m", "ref": _REF}],
                    "constants": [
                        {
                            "name": "phi",
                            "cited": {"value": 0.9, "unit": "1", "source": "ACI 318-14 Table 21.2.1(b)"},
                        }
                    ],
                    "steps": [
                        {
                            "name": "phiMn",
                            "value": 200.0,
                            "unit": "kN.m",
                            "formula": "phi * Mn",
                            "source": "22.3",
                            "uses": ["phi"],
                        }
                    ],
                    "outputs": ["phiMn"],
                    "status": "PASS",
                    "messages": [],
                },
                {
                    "calc_id": "sbc304_2018.unconfirmed_aci_318_14_13_3_1_1.bearing_pressure_service",
                    "calc_version": "1",
                    "content_sha256": _SHA,
                    "subject": {"kind": "footing", "id": "F1"},
                    "inputs": [],
                    "constants": [],
                    "steps": [],
                    "outputs": [],
                    "status": "NEEDS_ENGINEER",
                    "messages": ["SBC_CLAUSE_UNCONFIRMED: SBC 304-2018 clause not confirmed"],
                },
                {
                    "calc_id": "sbc304_2018.13_3_1_1.bearing_pressure_ultimate",
                    "calc_version": "1",
                    "content_sha256": _SHA,
                    "subject": {"kind": "footing", "id": "F2"},
                    "inputs": [],
                    "constants": [],
                    "steps": [],
                    "outputs": [],
                    "status": "FAIL",
                    "messages": [],
                },
                {
                    "calc_id": "sbc304_2018.13_3_1_1.bearing_pressure_service_confirmed",
                    "calc_version": "1",
                    "content_sha256": _SHA,
                    "subject": {"kind": "footing", "id": "F3"},
                    "inputs": [],
                    "constants": [],
                    "steps": [],
                    "outputs": [],
                    "status": "PASS",
                    "messages": [],
                },
            ],
            "counts": {"PASS": 2, "FAIL": 2, "NOT_APPLICABLE": 1, "NEEDS_ENGINEER": 1, "ERROR": 0},
            "draft": True,
        }
    )


def _host_design_verdicts() -> HostDesignVerdicts:
    """The host-verdicts kind with the program's own ETABS P-M-M failure and no traces at all."""
    return HostDesignVerdicts.model_validate(
        {
            **_calc_parts("harness.host_design_verdicts"),
            "verdicts": [
                {
                    "source": "host",
                    "check_id": "etabs.pmm",
                    "code": "ETABS P-M-M",
                    "subject": {"kind": "frame", "id": "C1", "case": "PMM"},
                    "demand": {"value": 240.0, "unit": "kN.m"},
                    "capacity": {"value": 200.0, "unit": "kN.m"},
                    "ratio": 1.2,
                    "ratio_limit": 1.0,
                    "status": "FAIL",
                }
            ],
            "traces": [],
            "counts": {"PASS": 0, "FAIL": 1, "NOT_APPLICABLE": 0, "NEEDS_ENGINEER": 0, "ERROR": 0},
        }
    )


def _design_basis() -> DesignBasis:
    """Three fields: a cited template value, an unconfirmed engineer value and a unitless model text."""
    return DesignBasis.model_validate(
        {
            "template": {"name": "office_rc", "version": "1", "sha256": _SHA},
            "fields": {
                "limits.drift_ratio": {
                    "value": 0.02,
                    "unit": "1",
                    "source": "template:office_rc@1",
                    "confirmed": True,
                    "citation": "ASCE 7-16 Table 12.12-1",
                },
                "materials.cover_mm": {
                    "value": 40,
                    "unit": "mm",
                    "source": "engineer:A. Engineer@2026-01-15T10:30:00.000Z",
                    "confirmed": False,
                    "citation": None,
                },
                "site.name": {
                    "value": "Plot 4",
                    "unit": None,
                    "source": "model:res_01JABCDEFGHJKMNPQRSTVWXYZ0#/fields/site",
                    "confirmed": True,
                    "citation": None,
                },
            },
        }
    )


def _design_summary() -> DesignSummary:
    """Two members: one passing with a ratio, one waiting on the engineer with no ratio at all."""
    return DesignSummary.model_validate(
        {
            **_calc_parts("harness.design_summary"),
            "status": "NEEDS_ENGINEER",
            "counts": {"PASS": 1, "FAIL": 0, "NOT_APPLICABLE": 0, "NEEDS_ENGINEER": 1, "ERROR": 0},
            "governing": None,
            "governing_by_group": [],
            "failing": [],
            "failing_members": [],
            "attention": [
                {
                    "subject_kind": "frame",
                    "subject_id": "C2",
                    "check_id": "etabs.pmm",
                    "case": None,
                    "station_mm": None,
                    "ratio": None,
                    "ratio_limit": 1.0,
                    "status": "NEEDS_ENGINEER",
                }
            ],
            "top": {"n": 0, "of_total": 2, "rows": [], "label": "top 0 of 2 by ratio"},
            "not_designed": [],
            "members": [
                {"subject_kind": "frame", "subject_id": "C1", "check_id": "etabs.pmm", "status": "PASS", "ratio": 0.5},
                {
                    "subject_kind": "frame",
                    "subject_id": "C2",
                    "check_id": "etabs.pmm",
                    "status": "NEEDS_ENGINEER",
                    "ratio": None,
                },
            ],
            "changes": {
                "newly_failing": [],
                "newly_passing": [],
                "other_changes": [],
                "appeared": [],
                "disappeared": [],
            },
            "complete": True,
        }
    )


def _model_check() -> ModelCheck:
    """One error and one warning issue, each with its producer code, subject and message."""
    return ModelCheck.model_validate(
        {
            "summary": {"errors": 1, "warnings": 1, "infos": 0, "clean": False},
            "issues": [
                {
                    "severity": "error",
                    "code": "FRAME_ZERO_LENGTH",
                    "subject": {"kind": "frame", "id": "B9"},
                    "message": "end points coincide",
                },
                {
                    "severity": "warning",
                    "code": "LONG_SPAN",
                    "subject": {"kind": "frame", "id": "B2"},
                    "message": "span is long",
                },
            ],
        }
    )


def _footing_schedule() -> FootingSchedule:
    """One calculated footing whose six check families all pass."""
    family = {"status": "PASS", "ratio": 0.5}
    return FootingSchedule.model_validate(
        {
            **_calc_parts("harness.footing_schedule"),
            "footings": [
                {
                    "design": {
                        "id": "F1",
                        "Lx_mm": 2200.0,
                        "Ly_mm": 2200.0,
                        "h_mm": 600.0,
                        "s_mm": 150.0,
                        "source": "calc",
                        "plan_at_max": False,
                        "depth_at_max": False,
                        "spacing_at_min": False,
                        "status": "PASS",
                        "reason": None,
                        "db_mm": 16.0,
                        "n_x": 10,
                        "n_y": 10,
                        "s_x_mm": 150.0,
                        "s_y_mm": 150.0,
                        "As_x_mm2": 2010.0,
                        "As_y_mm2": 2010.0,
                        "d_x_mm": 500.0,
                        "d_y_mm": 484.0,
                        "d_mm": 492.0,
                        "cover_mm": 75.0,
                        "end_cover_mm": 75.0,
                        "reaction_height_mm": 600.0,
                    },
                    "families": {
                        "bearing": family,
                        "one_way_shear": family,
                        "punching": family,
                        "flexure": family,
                        "min_steel": family,
                        "development": family,
                    },
                    "closure": "passed",
                    "reasons": [],
                    "verdict_sets": [],
                    "decisions": [],
                    "neighbour": None,
                }
            ],
        }
    )


def _finished_kit_run(tmp_path: Path, steps: list[str]) -> tuple[LinkedGateway, dict[str, str], str]:
    gw, environ = _gateway(tmp_path, steps)
    run_id = gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _drive_to_done(gw, run_id)
    return gw, environ, run_id


def test_audit_lists_every_journal_event_in_journal_order(tmp_path: Path) -> None:
    gw, environ, run_id = _finished_kit_run(tmp_path, ["approval", "data", "sign_off"])
    events = _journal_events(environ, run_id)
    entries = gw.audit(run_id)
    assert len(entries) == len(events)
    for entry, event in zip(entries, events, strict=True):
        assert entry.run_id == run_id
        assert entry.source == "journal"
        assert entry.kind == event.type.value
        assert entry.at == datetime.fromisoformat(event.at)
        if event.type in (EventType.APPROVAL_REQUESTED, EventType.INPUT_REQUESTED):
            title = getattr(event.payload, "title", None)
            assert isinstance(title, str)
            assert title in entry.text
        if event.type is EventType.STEP_STARTED:
            name = getattr(event.payload, "name", None)
            for argument_text in _strings(getattr(event.payload, "args", None)):
                if len(argument_text) >= 12 and argument_text != name:
                    assert argument_text not in entry.text


def test_audit_without_a_run_id_lists_every_readable_run(tmp_path: Path) -> None:
    gw, environ, first_id = _finished_kit_run(tmp_path, ["approval", "data", "sign_off"])
    second_gw, _ = _gateway_at(Path(environ["ENG_WORKSPACE"]), [])
    second_id = second_gw.start_run(KIT_WORKFLOW, "", "", PermissionMode.TRIAL, {}, ())
    _until(second_gw, second_id, lambda d: d.summary.state is RunState.DONE)
    entries = gw.audit()
    by_run: dict[str, list[str]] = {}
    for entry in entries:
        assert entry.source == "journal"
        by_run.setdefault(entry.run_id, []).append(entry.kind)
    assert set(by_run) == {first_id, second_id}
    for finished_id in (first_id, second_id):
        events = _journal_events(environ, finished_id)
        assert by_run[finished_id] == [event.type.value for event in events]


def test_run_engineering_of_a_kit_run_shows_absent_kinds_as_absent(tmp_path: Path) -> None:
    gw, environ, run_id = _finished_kit_run(tmp_path, ["approval", "data", "sign_off"])
    events = _journal_events(environ, run_id)
    steps = _journal_steps(environ, run_id)
    engineering = gw.run_engineering(run_id)
    assert engineering.run_id == run_id
    assert engineering.changes == ()
    assert engineering.members == ()
    assert engineering.drifts == ()
    assert engineering.limits == ()
    assert engineering.verdicts == ()
    assert engineering.traces == ()
    assert engineering.messages == ()
    assert engineering.tool_calls == ()
    assert engineering.programs == ()
    assert engineering.revisions == ()
    assert engineering.assumptions == ()
    assert engineering.handoffs == ()
    assert engineering.quantities == ()
    assert engineering.schedule == ()
    assert engineering.alternatives == ()
    assert engineering.task_log == ()
    assert engineering.active is None
    assert engineering.model_id == ""
    approvals = [event for event in events if event.type is EventType.APPROVAL_REQUESTED]
    assert len(engineering.gates) == len(approvals)
    for gate, event in zip(engineering.gates, approvals, strict=True):
        title = getattr(event.payload, "title", None)
        request_id = getattr(event.payload, "request_id", None)
        assert isinstance(title, str)
        assert isinstance(request_id, str)
        assert gate.kind is GateKind.APPROVAL
        assert gate.title == title
        assert gate.at == datetime.fromisoformat(event.at)
        assert gate.step_id == (event.path or "")
        assert gate.stopped is True
        assert request_id in gate.reason
        assert "approv" in gate.outcome.lower()
    assert len(engineering.timeline) == len(steps)
    for entry, step in zip(engineering.timeline, steps, strict=True):
        assert entry.at == datetime.fromisoformat(step.started_at)
        assert entry.actor is Actor.ENGINE
        named = runs.step_title("", step.kind, step.name)  # lane 22: the declared title, in both languages
        assert (entry.title, entry.title_ar) == ((named.en, named.ar) if named else (step.name, ""))
        assert entry.ms == (step.duration_ms or 0)
        assert entry.step_id == (f"{step.path}#{step.attempt}" if step.attempt > 1 else step.path)
        assert entry.waiting is False


def test_model_diff_changes_are_translated_per_property() -> None:
    payload = _model_diff()
    change = payload.changes[0]
    rows = _translation("_changes_from_model_diff", "run_engineering")(payload)
    assert len(rows) == len(change.properties)
    for row, prop in zip(rows, change.properties, strict=True):
        assert row.member == "/".join(change.key)
        assert row.member_kind == change.section
        assert row.prop == prop.pointer
        assert row.before == str(prop.before)
        assert row.after == str(prop.after)
        assert row.unit == (prop.unit or "")
        assert row.kind is ChangeKind(change.change)
        assert row.by == "agent"
        assert row.step_id == ""


def test_analysis_summary_governing_drifts_use_its_own_limit() -> None:
    payload = _analysis_summary()
    rows = _translation("_drifts_from_analysis_summary", "run_engineering")(payload)
    assert [row.direction for row in rows] == sorted(payload.governing_drift)
    for row in rows:
        governing = payload.governing_drift[row.direction]
        assert row.story == governing.story
        assert row.ratio == governing.ratio
        assert row.limit == payload.limit_ratio
        assert row.limit_ref == payload.limit_ref
        assert row.ratio_before is None
    # The status of a row is the harness's, never ratio against limit worked out here: X is in the harness's own
    # exceeding list, so it fails; Y is not, and the summary is not PASS, so no status is given for it.
    status = {row.direction: row.status for row in rows}
    assert status == {"X": CheckStatus.FAILED, "Y": None}


def test_a_drift_row_passes_only_when_the_harness_summary_says_pass() -> None:
    payload = _analysis_summary().model_copy(update={"status": "PASS", "exceeding": []})
    rows = _translation("_drifts_from_analysis_summary", "run_engineering")(payload)
    assert {row.status for row in rows} == {CheckStatus.PASSED}


def test_a_drift_or_limit_row_never_works_out_its_own_status() -> None:
    # A record holds the status it was given; without one, a ratio far over its limit still has none.
    assert DriftRow(story="S1", direction="X", ratio=1.0, limit=0.01, limit_ref="ref").status is None
    assert (
        LimitRow(quantity="settlement", location="F1", value=99.0, limit=1.0, unit="mm", limit_ref="ref").status is None
    )


def test_verdicts_are_copied_and_every_status_is_the_payloads_own() -> None:
    payload = _verdict_set()
    by_id = {verdict.check_id: verdict for verdict in payload.verdicts}
    shown = _translation("_verdicts", "run_engineering")(payload)
    assert [row.check_id for row in shown] == [verdict.check_id for verdict in payload.verdicts]
    for row in shown:
        source_row = by_id[row.check_id]
        assert row.code == source_row.code
        assert row.clause == (source_row.clause or "")
        assert row.title == source_row.check_id
        assert row.subject == source_row.subject.id
        assert row.combo == (source_row.subject.case or "")
        assert row.trace_id == (source_row.trace_ref or "")
        assert row.source == source_row.source.value
        assert row.ratio == source_row.ratio
        demand, capacity = source_row.demand, source_row.capacity
        assert row.demand == (demand.value if demand is not None else None)
        assert row.capacity == (capacity.value if capacity is not None else None)
        shown_unit = demand.unit if demand is not None else (capacity.unit if capacity is not None else "")
        assert row.unit == shown_unit
        assert row.note == "; ".join(source_row.assumptions)  # nothing added: the interface never decides a status
    status_by_id = {row.check_id: row.status for row in shown}
    assert status_by_id["aci318_14.flexure.beam_moment"] is CheckStatus.PASSED
    assert status_by_id["etabs.pmm"] is CheckStatus.FAILED
    assert status_by_id["aci318_14.10_6_1_1.longitudinal_reinforcement_limits"] is CheckStatus.NOT_APPLICABLE
    # SBC 304: the pack decides. Unconfirmed, it says NEEDS_ENGINEER; confirmed, its own FAIL or PASS is shown as is.
    unconfirmed = "sbc304_2018.unconfirmed_aci_318_14_13_3_1_1.bearing_pressure_service"
    assert status_by_id[unconfirmed] is CheckStatus.NEEDS_ENGINEER
    assert status_by_id["sbc304_2018.13_3_1_1.bearing_pressure_ultimate"] is CheckStatus.FAILED
    assert status_by_id["sbc304_2018.13_3_1_1.bearing_pressure_service_confirmed"] is CheckStatus.PASSED
    assert all("SBC_CLAUSE_UNCONFIRMED" not in row.note for row in shown)  # never added by the interface
    trace = next(t for t in _translation("_traces", "run_engineering")(payload) if t.check_id == unconfirmed)
    assert trace.messages == ("SBC_CLAUSE_UNCONFIRMED: SBC 304-2018 clause not confirmed",)  # the pack's own words
    host_row = next(row for row in shown if row.check_id == "etabs.pmm")
    assert host_row.source == "host"


def test_traces_are_copied_without_inventing_their_missing_fields() -> None:
    payload = _verdict_set()
    shown = _translation("_traces", "run_engineering")(payload)
    assert len(shown) == len(payload.traces)
    for index, (row, trace) in enumerate(zip(shown, payload.traces, strict=True)):
        assert row.trace_id == f"#/traces/{index}"
        assert row.check_id == trace.calc_id
        assert row.clause == ""
        assert row.title == ""
        assert row.subject == (trace.subject.id if trace.subject is not None else "")
        assert row.demand == ""
        assert row.capacity == ""
        assert row.ratio is None
        assert row.assumptions == ()
        assert row.gaps == ()
        assert trace.status is not None
        assert row.status is CheckStatus(trace.status.value.lower())
        assert len(row.inputs) == len(trace.inputs)
        for shown_input, source_input in zip(row.inputs, trace.inputs, strict=True):
            assert shown_input.symbol == source_input.name
            assert shown_input.value == str(source_input.value)
            assert shown_input.unit == (source_input.unit or "")
            assert shown_input.source == (source_input.ref or "")
        assert len(row.constants) == len(trace.constants)
        for shown_constant, source_constant in zip(row.constants, trace.constants, strict=True):
            assert shown_constant.symbol == source_constant.name
            assert shown_constant.value == str(source_constant.cited.value)
            assert shown_constant.unit == source_constant.cited.unit
            assert shown_constant.source == source_constant.cited.source
        assert len(row.steps) == len(trace.steps)
        for shown_step, source_step in zip(row.steps, trace.steps, strict=True):
            assert shown_step.symbol == source_step.name
            assert shown_step.formula == source_step.formula
            assert shown_step.substituted == ""
            assert shown_step.value == str(source_step.value)
            assert shown_step.unit == (source_step.unit or "")
            assert shown_step.source == source_step.source


def test_host_design_verdicts_stay_labelled_as_the_programs_own() -> None:
    payload = _host_design_verdicts()
    source_row = payload.verdicts[0]
    shown = _translation("_verdicts", "run_engineering")(payload)
    assert len(shown) == 1
    row = shown[0]
    assert row.source == "host"
    assert row.check_id == source_row.check_id
    assert row.code == source_row.code
    assert row.subject == source_row.subject.id
    assert row.ratio == source_row.ratio
    assert row.status is CheckStatus.FAILED
    assert _translation("_traces", "run_engineering")(payload) == ()


def test_design_basis_fields_become_assumptions_with_their_source() -> None:
    payload = _design_basis()
    shown = _translation("_assumptions_from_design_basis", "run_engineering")(payload)
    assert [row.name for row in shown] == list(payload.fields)
    for row in shown:
        field = payload.fields[row.name]
        expected_value = field.value if isinstance(field.value, str) else str(field.value)
        assert row.value == expected_value
        assert row.unit == (field.unit or "")
        assert row.source is SourceKind(field.source.split(":", 1)[0])
        assert field.source in row.detail
        if field.citation is not None:
            assert field.citation in row.detail
        assert row.confirmed is field.confirmed
        assert row.confidence is None
        assert row.used_by == ()


def test_design_summary_members_keep_absent_values_absent() -> None:
    payload = _design_summary()
    shown = _translation("_members_from_design_summary", "run_engineering")(payload)
    assert len(shown) == len(payload.members)
    for row, member in zip(shown, payload.members, strict=True):
        assert row.member == member.subject_id
        assert row.member_kind == member.subject_kind.value
        assert row.story == ""
        assert row.section == ""
        assert row.combo == ""
        assert row.ratio == member.ratio
        assert row.check_id == member.check_id
        assert row.status is CheckStatus(member.status.value.lower())
        assert row.ratio_before is None


def test_model_check_issues_become_host_messages() -> None:
    payload = _model_check()
    shown = _translation("_messages_from_model_check", "run_engineering")(payload)
    assert len(shown) == len(payload.issues)
    for row, issue in zip(shown, payload.issues, strict=True):
        assert row.program == ""
        assert row.severity is Severity(issue.severity.value)
        assert row.text == issue.message
        assert row.subject == issue.subject.id
        assert row.code == issue.code
        assert row.step_id == ""


def test_footing_schedule_rows_keep_the_design_row_values() -> None:
    payload = _footing_schedule()
    shown = _translation("_schedule_from_footing_schedule", "run_engineering")(payload)
    assert len(shown) == len(payload.footings)
    for row, footing in zip(shown, payload.footings, strict=True):
        design = footing.design
        assert row.mark == design.id
        assert row.member_kind == "footing"
        for dimension in (design.Lx_mm, design.Ly_mm, design.h_mm):
            assert str(int(dimension)) in row.size
        assert row.source == design.source
        assert row.concrete == ""
        assert row.at_bound is (design.plan_at_max or design.depth_at_max)


# ---- ratio colour band, a trace with no status, and the run's own harness mode -------------------------------------


@pytest.mark.parametrize(
    ("ratio", "status", "ratio_limit", "expected"),
    [
        (0.5, None, 1.0, "idle"),  # no status given: no colour, whatever the ratio
        (1.5, None, 1.0, "idle"),
        (None, None, None, "idle"),
        (1.2, CheckStatus.FAILED, 1.0, "error"),  # error only for a failed status
        (0.5, CheckStatus.FAILED, 1.0, "error"),
        (1.2, CheckStatus.PASSED, 2.0, "ok"),  # a pass above 1.0 against a higher limit is not red
        (5.0, CheckStatus.PASSED, 1.0, "warn"),  # a pass is never red, however high the ratio
        (run_engineering.NEAR_LIMIT, CheckStatus.PASSED, 1.0, "warn"),  # the near band starts at the limit
        (0.5, CheckStatus.PASSED, 1.0, "ok"),
        (run_engineering.NEAR_LIMIT * 2.0, CheckStatus.PASSED, 2.0, "warn"),
        (1.0, CheckStatus.PASSED, 2.0, "ok"),
        (0.9, CheckStatus.NEEDS_ENGINEER, 1.0, "warn"),  # needs the engineer: amber, never green
        (0.5, CheckStatus.NEEDS_ENGINEER, 1.0, "warn"),
        (None, CheckStatus.NEEDS_ENGINEER, None, "warn"),
        (0.5, CheckStatus.ERROR, 1.0, "error"),  # an error is red, never green
        (1.5, CheckStatus.NOT_APPLICABLE, None, "idle"),  # not applicable: no colour
        (0.5, CheckStatus.NOT_APPLICABLE, 1.0, "idle"),
        (None, CheckStatus.PASSED, 1.0, "ok"),
        (1.5, CheckStatus.PASSED, None, "ok"),
    ],
)
def test_ratio_band_colours_by_status_and_near_limit(
    ratio: float | None, status: CheckStatus | None, ratio_limit: float | None, expected: str
) -> None:
    band = _screen_function(run_engineering, "ratio_band")
    assert band(ratio, status, ratio_limit) == expected


def test_verdicts_copy_the_payloads_ratio_limit() -> None:
    payload = _verdict_set()
    shown = _translation("_verdicts", "run_engineering")(payload)
    assert len(shown) == len(payload.verdicts)
    for row, source_row in zip(shown, payload.verdicts, strict=True):
        assert _field(row, "ratio_limit") == source_row.ratio_limit
    # A payload verdict carrying no limit at all (built past validation, as a future payload shape may):
    # the copied field is then None, never a worked-out 1.0.
    without_limit = payload.verdicts[0].model_copy(update={"ratio_limit": None})
    variant = payload.model_copy(update={"verdicts": [without_limit, *payload.verdicts[1:]]})
    shown_without = _translation("_verdicts", "run_engineering")(variant)
    assert _field(shown_without[0], "ratio_limit") is None
    assert _field(shown_without[1], "ratio_limit") == payload.verdicts[1].ratio_limit


def test_a_trace_with_no_status_is_listed_with_no_status() -> None:
    payload = _verdict_set()
    data: dict[str, Any] = payload.model_dump(mode="json")
    traces_data = data["traces"]
    assert isinstance(traces_data, list)
    first_trace = traces_data[0]
    assert isinstance(first_trace, dict)
    first_trace["status"] = None  # the contract Trace allows no status (status: VerdictStatus | None)
    without_status = VerdictSet.model_validate(data)
    assert without_status.traces[0].status is None
    shown = _translation("_traces", "run_engineering")(without_status)
    assert [row.trace_id for row in shown] == [f"#/traces/{index}" for index in range(len(without_status.traces))]
    assert [row.check_id for row in shown] == [trace.calc_id for trace in without_status.traces]
    assert shown[0].status is None  # listed, never dropped, and never given a status of our own
    for lang in LANGS:
        assert LABELS["cstatus.absent"][lang]  # the trace view shows this where no status was given
    assert LABELS["cstatus.absent"]["en"] == "not given by the harness"


def _journal_mode(environ: dict[str, str], run_id: str) -> str:
    """The permission mode as the journal header of `run_id` writes it (the oracle for `harness_mode`)."""
    with closing(runs.open_journal(runs.open_workspace(environ), run_id)) as journal:
        return journal.run().mode


def test_a_run_started_normally_carries_the_journals_harness_mode(tmp_path: Path) -> None:
    gw, environ, run_id = _finished_kit_run(tmp_path, ["approval", "data", "sign_off"])
    detail = gw.run(run_id)
    assert detail is not None
    harness_mode = _field(detail, "harness_mode")
    assert isinstance(harness_mode, str)
    assert harness_mode == _journal_mode(environ, run_id)


def test_mode_label_names_autonomous_logged_by_its_own_name() -> None:
    label_for = _screen_function(run_view, "mode_label_key")
    autonomous = SimpleNamespace(mode=PermissionMode.PRODUCTION, harness_mode="autonomous_logged")
    assert label_for(autonomous) == "mode.autonomous_logged"
    ordinary = SimpleNamespace(mode=PermissionMode.TRIAL, harness_mode="work_on_copy")
    assert label_for(ordinary) == "mode.trial"
    production = SimpleNamespace(mode=PermissionMode.PRODUCTION, harness_mode="approve_each_write")
    assert label_for(production) == "mode.production"
    unnamed = SimpleNamespace(mode=PermissionMode.DRY_RUN, harness_mode="")
    assert label_for(unnamed) == "mode.dry_run"
    for lang in LANGS:
        assert LABELS["mode.autonomous_logged"][lang]


def test_the_colour_mapping_names_every_status_so_none_can_fall_through_to_green() -> None:
    mapping = _screen_function(run_engineering, "STATUS_BAND")
    assert set(mapping) == set(CheckStatus)  # a status added later fails here until it is given a colour
    assert all(band in {"ok", "warn", "error", "idle"} for band in mapping.values())


def test_the_check_counts_are_the_payloads_own() -> None:
    """Lane 24: the Deliverables summary line shows the verdict set's own counts; the screens never count again."""
    payload = _verdict_set()
    counted = harness_link._check_counts(payload, "verdicts.set/1")
    assert counted.source == "verdicts.set/1"
    assert dict(counted.counts) == {CheckStatus(s.value.lower()): n for s, n in payload.counts.items()}
    assert counted.total == sum(payload.counts.values())
