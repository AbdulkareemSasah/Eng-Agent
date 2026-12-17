"""Demo engineering data for the run views: what the agent changed, the analysis and design results, the calculation
traces, the programs and model revisions, the agent team's hand-offs, and token usage.

The numbers are worked out here from the demo inputs (a three-storey RC frame on a 6 m by 5 m grid, storey height
3.5 m, columns 400 and 500 mm square, isolated footings), so a ratio in a table, its trace and the calculation note all
agree. They are demo data: the inputs carry the source ``engineer:demo-engineer`` or ``model:demo``, and nothing here
is a design value. Check ids, clauses and gaps are the code packs' own (structural-codes, ACI 318-14; SBC 304-2018
overlay rows are unconfirmed, so those checks need the engineer, as in the pack).
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from eng_ui.engineering import (
    Actor,
    Alternative,
    Alternatives,
    Assumption,
    CalcStep,
    CalcTrace,
    CalcValue,
    CheckStatus,
    DriftRow,
    GateEvent,
    GateKind,
    Handoff,
    HandoffKind,
    HostMessage,
    LimitRow,
    MemberChange,
    MemberResult,
    ModelRevision,
    ProgramState,
    QuantityRow,
    RevisionRole,
    RunEngineering,
    ScheduleRow,
    Severity,
    SourceKind,
    TaskLogEntry,
    TimelineEntry,
    ToolCall,
    UsageRecord,
    Verdict,
)

ENGINEER = "engineer:demo-engineer"
DRIFT_LIMIT = 0.020  # demo basis value of limits.drift_ratio, typed by the demo engineer
DRIFT_REF = "basis: limits.drift_ratio (demo, engineer)"
ACI = "ACI 318-14"
SBC = "SBC 304-2018"
FC = 28.0  # MPa, demo basis
FY = 420.0  # MPa, demo basis
QA = 300.0  # kPa, demo basis allowable bearing
SETTLE = 25.0  # mm, demo basis settlement limit
BAR_AREA = {16: 201.1, 20: 314.2}  # mm2
BAR_MASS = {16: 1.578, 20: 2.466}  # kg/m
LEADER = "demo-messages"
EXECUTOR = "demo-local"
DECISION = "demo-openrouter"


def _f(value: float, digits: int = 1) -> str:
    return f"{value:,.{digits}f}"


def sbc_id(aci_clause: str, name: str) -> str:
    """The SBC overlay's check id for an unconfirmed row, as structural-codes builds it."""
    clause = "unconfirmed_aci_318_14_" + aci_clause.replace(".", "_")
    return f"sbc304_2018.{clause}.{name}"


# ---- calculations ---------------------------------------------------------------------------------------------------
def column_axial(mark: str, b: float, bars: int, dia: int, pu: float) -> CalcTrace:
    """ACI 318-14 22.4.2: the maximum axial strength of a tied column."""
    ag = b * b
    ast = bars * BAR_AREA[dia]
    po = (0.85 * FC * (ag - ast) + FY * ast) / 1000
    pn_max = 0.80 * po
    phi = 0.65
    capacity = phi * pn_max
    ratio = pu / capacity
    return CalcTrace(
        f"tr-{mark}-axial",
        "aci318_14.22_4_2_1.max_axial_strength",
        "22.4.2.1",
        "Maximum axial strength",
        mark,
        (
            CalcValue("b", _f(b, 0), "mm", "model:demo section"),
            CalcValue("Ast", _f(ast, 0), "mm2", f"model:demo {bars}T{dia}"),
            CalcValue("f'c", _f(FC, 0), "MPa", "basis: materials.fc (demo)"),
            CalcValue("fy", _f(FY, 0), "MPa", "basis: materials.fy (demo)"),
            CalcValue("Pu", _f(pu), "kN", "model:demo forces.member_end, 1.2D+1.6L"),
        ),
        (CalcValue("φ", "0.65", "", "code:21.2.2 (compression-controlled, tied)"),),
        (
            CalcStep("Ag", "b · b", f"{_f(b, 0)} · {_f(b, 0)}", _f(ag, 0), "mm2"),
            CalcStep(
                "Po",
                "0.85 f'c (Ag - Ast) + fy Ast",
                f"0.85 · {FC:g} · ({_f(ag, 0)} - {_f(ast, 0)}) + {FY:g} · {_f(ast, 0)}",
                _f(po),
                "kN",
                "22.4.2.2",
            ),
            CalcStep("Pn,max", "0.80 Po", f"0.80 · {_f(po)}", _f(pn_max), "kN", "22.4.2.1"),
            CalcStep("φPn,max", "φ Pn,max", f"0.65 · {_f(pn_max)}", _f(capacity), "kN", "21.2.2"),
            CalcStep("Pu / φPn,max", "Pu / φPn,max", f"{_f(pu)} / {_f(capacity)}", f"{ratio:.3f}", ""),
        ),
        f"{_f(pu)} kN",
        f"{_f(capacity)} kN",
        round(ratio, 3),
        CheckStatus.PASSED if ratio <= 1.0 else CheckStatus.FAILED,
        ("tied column; spiral factor 0.85 not used",),
    )


def punching(mark: str, c: float, h: float, side: float, pu: float) -> CalcTrace:
    """ACI 318-14 22.6.5.2: two-way shear of an interior column on its footing, stress (a) of Table 22.6.5.2."""
    d = h - 75 - 16
    b0 = 4 * (c + d)
    vc = 0.33 * math.sqrt(FC)
    vc_force = vc * b0 * d / 1000
    capacity = 0.75 * vc_force
    qu = pu / (side * side / 1e6)
    vu = pu - qu * ((c + d) / 1000) ** 2
    ratio = vu / capacity
    return CalcTrace(
        f"tr-{mark}-punching",
        "aci318_14.22_6_5_2.punching_shear",
        "22.6.5.2",
        "Two-way (punching) shear",
        mark,
        (
            CalcValue("c", _f(c, 0), "mm", "model:demo column section"),
            CalcValue("h", _f(h, 0), "mm", "calc: footing size"),
            CalcValue("B = L", _f(side, 0), "mm", "calc: footing size"),
            CalcValue("cover", "75", "mm", "basis: cover.footing (demo)"),
            CalcValue("f'c", _f(FC, 0), "MPa", "basis: materials.fc (demo)"),
            CalcValue("Pu", _f(pu), "kN", "model:demo forces.joint_reactions, 1.2D+1.6L"),
        ),
        (CalcValue("λ", "1.0", "", "code:19.2.4.2 normal weight"), CalcValue("φ", "0.75", "", "code:21.2.1 shear")),
        (
            CalcStep("d", "h - cover - db", f"{_f(h, 0)} - 75 - 16", _f(d, 0), "mm"),
            CalcStep("b0", "4 (c + d)", f"4 · ({_f(c, 0)} + {_f(d, 0)})", _f(b0, 0), "mm", "22.6.4.1"),
            CalcStep("vc", "0.33 λ √f'c", f"0.33 · 1.0 · √{FC:g}", f"{vc:.3f}", "MPa", "22.6.5.2 (a)"),
            CalcStep("Vc", "vc b0 d", f"{vc:.3f} · {_f(b0, 0)} · {_f(d, 0)}", _f(vc_force), "kN", "22.6.1"),
            CalcStep("φVc", "φ Vc", f"0.75 · {_f(vc_force)}", _f(capacity), "kN"),
            CalcStep("qu", "Pu / (B L)", f"{_f(pu)} / ({side / 1000:g} · {side / 1000:g})", _f(qu), "kPa"),
            CalcStep(
                "Vu",
                "Pu - qu (c + d)²",
                f"{_f(pu)} - {_f(qu)} · ({(c + d) / 1000:.3f})²",
                _f(vu),
                "kN",
                "22.6.3.1",
            ),
            CalcStep("Vu / φVc", "Vu / φVc", f"{_f(vu)} / {_f(capacity)}", f"{ratio:.3f}", ""),
        ),
        f"{_f(vu)} kN",
        f"{_f(capacity)} kN",
        round(ratio, 3),
        CheckStatus.PASSED if ratio <= 1.0 else CheckStatus.FAILED,
        ("interior column, square footing, uniform soil pressure under factored loads",),
        ("G-1: shear reinforcement is not checked", "G-2: openings near the column are not checked"),
    )


def bearing(mark: str, side: float, h: float, ps: float) -> CalcTrace:
    """ACI 318-14 13.3.1.1: the footing area from service loads and the allowable bearing pressure."""
    area = (side / 1000) ** 2
    weight = area * h / 1000 * 24
    q = (ps + weight) / area
    ratio = q / QA
    return CalcTrace(
        f"tr-{mark}-bearing",
        "aci318_14.13_3_1_1.bearing_pressure_service",
        "13.3.1.1",
        "Bearing pressure under service loads",
        mark,
        (
            CalcValue("B = L", _f(side, 0), "mm", "calc: footing size"),
            CalcValue("h", _f(h, 0), "mm", "calc: footing size"),
            CalcValue("Ps", _f(ps), "kN", "model:demo forces.joint_reactions, D+L"),
            CalcValue("qa", _f(QA, 0), "kPa", "basis: soil.allowable_bearing (demo, engineer)"),
        ),
        (CalcValue("wc", "24", "kN/m3", "basis: materials.unit_weight (demo)"),),
        (
            CalcStep("A", "B L", f"{side / 1000:g} · {side / 1000:g}", f"{area:.2f}", "m2"),
            CalcStep("Wf", "A h wc", f"{area:.2f} · {h / 1000:g} · 24", _f(weight), "kN"),
            CalcStep("q", "(Ps + Wf) / A", f"({_f(ps)} + {_f(weight)}) / {area:.2f}", _f(q), "kPa"),
            CalcStep("q / qa", "q / qa", f"{_f(q)} / {_f(QA, 0)}", f"{ratio:.3f}", ""),
        ),
        f"{_f(q)} kPa",
        f"{_f(QA, 0)} kPa",
        round(ratio, 3),
        CheckStatus.PASSED if ratio <= 1.0 else CheckStatus.FAILED,
        ("soil pressure taken as uniform", "backfill weight not added"),
    )


def flexure(mark: str, c: float, h: float, side: float, pu: float, spacing: float) -> CalcTrace:
    """ACI 318-14 13.2.7.1: flexure at the column face, rectangular stress block of 22.2."""
    d = h - 75 - 16
    bars = int(side // spacing) + 1
    as_ = bars * BAR_AREA[16]
    qu = pu / (side * side / 1e6)
    arm = (side - c) / 2 / 1000
    mu = qu * side / 1000 * arm**2 / 2
    a = as_ * FY / (0.85 * FC * side)
    capacity = 0.9 * as_ * FY * (d - a / 2) / 1e6
    ratio = mu / capacity
    return CalcTrace(
        f"tr-{mark}-flexure",
        "aci318_14.13_2_7_1.flexure_at_column_face",
        "13.2.7.1",
        "Flexure at the column face",
        mark,
        (
            CalcValue("B", _f(side, 0), "mm", "calc: footing size"),
            CalcValue("c", _f(c, 0), "mm", "model:demo column section"),
            CalcValue("d", _f(d, 0), "mm", "calc"),
            CalcValue("As", f"{bars}T16 = {_f(as_, 0)}", "mm2", f"calc: T16@{spacing:g}"),
            CalcValue("qu", _f(qu), "kPa", "calc: Pu / (B L)"),
        ),
        (CalcValue("φ", "0.90", "", "code:21.2.2 tension-controlled"),),
        (
            CalcStep("l", "(B - c) / 2", f"({_f(side, 0)} - {_f(c, 0)}) / 2", f"{arm:.3f}", "m"),
            CalcStep("Mu", "qu B l² / 2", f"{_f(qu)} · {side / 1000:g} · {arm:.3f}² / 2", _f(mu), "kN.m"),
            CalcStep(
                "a", "As fy / (0.85 f'c B)", f"{_f(as_, 0)} · {FY:g} / (0.85 · {FC:g} · {_f(side, 0)})", _f(a), "mm"
            ),
            CalcStep(
                "φMn",
                "φ As fy (d - a/2)",
                f"0.9 · {_f(as_, 0)} · {FY:g} · ({_f(d, 0)} - {_f(a)} / 2)",
                _f(capacity),
                "kN.m",
                "22.2",
            ),
            CalcStep("Mu / φMn", "Mu / φMn", f"{_f(mu)} / {_f(capacity)}", f"{ratio:.3f}", ""),
        ),
        f"{_f(mu)} kN.m",
        f"{_f(capacity)} kN.m",
        round(ratio, 3),
        CheckStatus.PASSED if ratio <= 1.0 else CheckStatus.FAILED,
        ("critical section at the column face", "tension-controlled section assumed and checked by a/d"),
    )


def one_way_shear(mark: str, c: float, h: float, side: float, pu: float) -> CalcTrace:
    """ACI 318-14 22.5.5.1: one-way shear at d from the column face, Vc = 0.17 λ √f'c bw d."""
    d = h - 75 - 16
    qu = pu / (side * side / 1e6)
    reach = (side - c) / 2 - d
    vu = qu * side / 1000 * max(reach, 0) / 1000
    vc = 0.17 * math.sqrt(FC) * side * d / 1000
    capacity = 0.75 * vc
    ratio = vu / capacity
    return CalcTrace(
        f"tr-{mark}-shear",
        "aci318_14.22_5_5_1.one_way_shear",
        "22.5.5.1",
        "One-way shear",
        mark,
        (
            CalcValue("B", _f(side, 0), "mm", "calc: footing size"),
            CalcValue("d", _f(d, 0), "mm", "calc"),
            CalcValue("qu", _f(qu), "kPa", "calc: Pu / (B L)"),
        ),
        (CalcValue("λ", "1.0", "", "code:19.2.4.2"), CalcValue("φ", "0.75", "", "code:21.2.1")),
        (
            CalcStep("x", "(B - c) / 2 - d", f"({_f(side, 0)} - {_f(c, 0)}) / 2 - {_f(d, 0)}", _f(reach, 0), "mm"),
            CalcStep("Vu", "qu B x", f"{_f(qu)} · {side / 1000:g} · {reach / 1000:.3f}", _f(vu), "kN"),
            CalcStep(
                "Vc", "0.17 λ √f'c bw d", f"0.17 · 1.0 · √{FC:g} · {_f(side, 0)} · {_f(d, 0)}", _f(vc), "kN", "22.5.5.1"
            ),
            CalcStep("φVc", "φ Vc", f"0.75 · {_f(vc)}", _f(capacity), "kN"),
            CalcStep("Vu / φVc", "Vu / φVc", f"{_f(vu)} / {_f(capacity)}", f"{ratio:.3f}", ""),
        ),
        f"{_f(vu)} kN",
        f"{_f(capacity)} kN",
        round(ratio, 3),
        CheckStatus.PASSED if ratio <= 1.0 else CheckStatus.FAILED,
        ("critical section at d from the column face",),
    )


def longitudinal(mark: str, b: float, bars: str, ast: float) -> CalcTrace:
    """ACI 318-14 10.6.1.1: 0.01 Ag <= Ast <= 0.08 Ag. The ratio is the governing one of the two bounds."""
    ag = b * b
    low, high = 0.01 * ag, 0.08 * ag
    ratio = max(low / ast, ast / high)
    return CalcTrace(
        f"tr-{mark}-rho",
        "aci318_14.10_6_1_1.longitudinal_reinforcement_limits",
        "10.6.1.1",
        "Longitudinal reinforcement limits",
        mark,
        (
            CalcValue("b", _f(b, 0), "mm", "model:demo section"),
            CalcValue("Ast", _f(ast, 0), "mm2", f"model:demo {bars}"),
        ),
        (CalcValue("rho,min", "0.01", "", "code:10.6.1.1"), CalcValue("rho,max", "0.08", "", "code:10.6.1.1")),
        (
            CalcStep("Ag", "b · b", f"{_f(b, 0)} · {_f(b, 0)}", _f(ag, 0), "mm2"),
            CalcStep("Ast,min", "0.01 Ag", f"0.01 · {_f(ag, 0)}", _f(low, 0), "mm2", "10.6.1.1"),
            CalcStep("Ast,max", "0.08 Ag", f"0.08 · {_f(ag, 0)}", _f(high, 0), "mm2", "10.6.1.1"),
            CalcStep(
                "ratio",
                "max(Ast,min / Ast, Ast / Ast,max)",
                f"max({_f(low, 0)} / {_f(ast, 0)}, {_f(ast, 0)} / {_f(high, 0)})",
                f"{ratio:.3f}",
                "",
            ),
        ),
        f"{_f(low, 0)} mm2",
        f"{_f(ast, 0)} mm2",
        round(ratio, 3),
        CheckStatus.PASSED if ratio <= 1.0 else CheckStatus.FAILED,
    )


def verdict_of(trace: CalcTrace, code: str = ACI, combo: str = "1.2D+1.6L") -> Verdict:
    if trace.status is None:
        raise ValueError("a demo trace always carries its demo status")
    demand = float(trace.demand.split()[0].replace(",", ""))
    capacity = float(trace.capacity.split()[0].replace(",", ""))
    return Verdict(
        trace.check_id,
        code,
        trace.clause,
        trace.title,
        trace.subject,
        demand,
        capacity,
        trace.demand.split()[1],
        trace.ratio,
        trace.status,
        combo,
        trace.trace_id,
        ratio_limit=1.0,  # demo: the demo rows stand in for harness verdicts against a limit of 1.0
    )


def sbc_needs_engineer(aci_clause: str, name: str, title: str, subject: str) -> Verdict:
    return Verdict(
        sbc_id(aci_clause, name),
        SBC,
        f"unconfirmed (ACI 318-14 {aci_clause})",
        title,
        subject,
        None,
        None,
        "",
        None,
        CheckStatus.NEEDS_ENGINEER,
        note="SBC_CLAUSE_UNCONFIRMED: the SBC clause for this check is not confirmed in the code pack yet",
        ratio_limit=1.0,
    )


# ---- the frame ------------------------------------------------------------------------------------------------------
STORIES = ("Story1", "Story2", "Story3")
STORY_H = 3500.0  # mm
_LETTERS = "ABCD"
DEAD = 7.5  # kPa, demo: slab, finishes, partitions
LIVE = 2.5  # kPa, demo: office


def _tributary(ix: int, iy: int) -> float:
    wx = 6.0 if 0 < ix < 3 else 3.0
    wy = 5.0 if iy == 1 else 2.5
    return wx * wy


def column_loads(ix: int, iy: int, story: int) -> tuple[float, float]:
    """Factored and service axial load of a column at a storey (1 is the ground storey), in kN."""
    floors = len(STORIES) - story + 1
    area = _tributary(ix, iy)
    return floors * area * (1.2 * DEAD + 1.6 * LIVE), floors * area * (DEAD + LIVE)


_HOST_RATIO = {  # demo host interaction ratios of the ground-storey columns before the change (PMM, ETABS design)
    ("A", "1"): 0.48,
    ("B", "1"): 0.66,
    ("C", "1"): 0.64,
    ("D", "1"): 0.47,
    ("A", "2"): 0.71,
    ("B", "2"): 1.08,
    ("C", "2"): 1.04,
    ("D", "2"): 0.69,
    ("A", "3"): 0.46,
    ("B", "3"): 0.63,
    ("C", "3"): 0.62,
    ("D", "3"): 0.45,
}
CHANGED_COLUMNS = (("B", "2"), ("C", "2"))
_AFTER_FACTOR = 0.73  # 400 to 500 mm: the demo host ratio after the change


def column_ratio(grid: tuple[str, str], *, after: bool) -> float:
    ratio = _HOST_RATIO[grid]
    return round(ratio * _AFTER_FACTOR, 2) if after and grid in CHANGED_COLUMNS else ratio


def members(*, after: bool) -> tuple[MemberResult, ...]:
    out = []
    for (letter, number), before in _HOST_RATIO.items():
        grid = (letter, number)
        changed = grid in CHANGED_COLUMNS
        ratio = column_ratio(grid, after=after)
        section = "C500x500" if changed and after else "C400x400"
        out.append(
            MemberResult(
                f"demo-C{letter}{number}",
                "column",
                "Story1",
                section,
                ratio,
                CheckStatus.PASSED if ratio <= 1.0 else CheckStatus.FAILED,
                "host: ETABS concrete frame design (PMM)",
                "1.2D+1.6L",
                before if after else None,
                ratio_limit=1.0,
            )
        )
    out += [
        MemberResult(
            "demo-B12-S2",
            "beam",
            "Story2",
            "B300x700" if after else "B300x600",
            0.78 if after else 0.97,
            CheckStatus.PASSED,
            "host: ETABS concrete frame design (flexure)",
            "1.2D+1.6L",
            0.97 if after else None,
            ratio_limit=1.0,
        ),
        MemberResult(
            "demo-B23-S2",
            "beam",
            "Story2",
            "B300x600",
            0.88,
            CheckStatus.PASSED,
            "host: ETABS concrete frame design (flexure)",
            "1.2D+1.6L",
            0.88 if after else None,
            ratio_limit=1.0,
        ),
        MemberResult(
            "demo-B12-S3",
            "beam",
            "Story3",
            "B300x600",
            None,
            CheckStatus.NEEDS_ENGINEER,
            "host: not designed (torsion over the host's limit)",
            "",
            None,
            ratio_limit=1.0,
        ),
    ]
    return tuple(sorted(out, key=lambda m: -(m.ratio or 2.0)))


def drifts(*, after: bool) -> tuple[DriftRow, ...]:
    base = {"Story1": (0.0041, 0.0049), "Story2": (0.0047, 0.0058), "Story3": (0.0033, 0.0040)}
    stiffer = 0.91  # the larger columns stiffen the frame
    rows = []
    for story in reversed(STORIES):
        x, y = base[story]
        for direction, ratio in (("X", x), ("Y", y)):
            now = round(ratio * stiffer, 4) if after else ratio
            rows.append(_demo_drift(story, direction, now, DRIFT_LIMIT, DRIFT_REF, ratio if after else None))
    return tuple(rows)


def changes(*, applied: bool, engineer_edit: bool = False) -> tuple[MemberChange, ...]:
    step = "s5" if applied else "s2"
    out = [
        MemberChange("demo-CB2", "column", "section", "C400x400", "C500x500", "mm", step_id=step),
        MemberChange("demo-CC2", "column", "section", "C400x400", "C500x500", "mm", step_id=step),
        MemberChange("demo-B12-S2", "beam", "section", "B300x600", "B300x700", "mm", step_id=step),
        MemberChange("demo-S3", "load", "superimposed dead", "1.5", "2.0", "kPa", step_id=step),
    ]
    if engineer_edit:
        out.append(MemberChange("demo-CA2", "column", "material", "C28", "C32", "MPa", by="engineer", step_id="s1"))
    return tuple(out)


def quantities(*, after: bool) -> tuple[QuantityRow, ...]:
    """Concrete and steel of the frame, measured below the slab; the change adds two larger columns over three
    storeys and 100 mm on one beam."""
    clear = (STORY_H - 200) / 1000
    col_before = 12 * 3 * 0.4 * 0.4 * clear
    col_after = col_before + 2 * 3 * (0.5 * 0.5 - 0.4 * 0.4) * clear
    beam_before = 27 * 0.3 * 0.4 * 5.6 + 24 * 0.3 * 0.4 * 4.6
    beam_after = beam_before + 0.3 * 0.1 * 5.6
    slab = 18 * 10 * 0.2 * 3
    rows = [
        ("concrete", "columns", col_after if after else col_before, col_before),
        ("concrete", "beams", beam_after if after else beam_before, beam_before),
        ("concrete", "slabs", slab, slab),
    ]
    out = [
        QuantityRow(
            g, item, round(v, 2), "m3", "revit_get_structural_quantities (demo)", round(b, 2) if after else None
        )
        for g, item, v, b in rows
    ]
    steel_before = col_before * 160 + beam_before * 135 + slab * 85  # kg/m3, demo rates
    steel_after = steel_before + (col_after - col_before) * 160 + (beam_after - beam_before) * 135
    out.append(
        QuantityRow(
            "reinforcement",
            "all members",
            round(steel_after if after else steel_before),
            "kg",
            "revit_get_rebar_quantities (demo)",
            round(steel_before) if after else None,
        )
    )
    return tuple(out)


def column_schedule() -> tuple[ScheduleRow, ...]:
    return (
        ScheduleRow("C1", "column", "500x500", "8T20", "T10@150", 6, "C28", "calc"),
        ScheduleRow("C2", "column", "400x400", "8T16", "T10@150", 21, "C28", "calc"),
        ScheduleRow("C3", "column", "400x400", "4T20+4T16", "T10@150", 9, "C28", "calc"),
    )


# ---- the agent team and usage ---------------------------------------------------------------------------------------
def usage(run_id: str, at: datetime, steps: tuple[tuple[str, str, int, int], ...]) -> tuple[UsageRecord, ...]:
    """(step id, role, input tokens, output tokens) to records, one minute apart."""
    provider = {"leader": LEADER, "executor": EXECUTOR, "decision": DECISION}
    model = {"leader": "demo-messages-model", "executor": "demo-local-model", "decision": "demo-decision-model"}
    return tuple(
        UsageRecord(at + timedelta(minutes=i), run_id, step, role, provider[role], model[role], tin, tout)
        for i, (step, role, tin, tout) in enumerate(steps)
    )


def _call(
    at: datetime, i: int, server: str, tool: str, effect: str, ms: int, args: str, result: str, step: str, **kw: object
) -> ToolCall:
    return ToolCall(
        f"call-{i:03d}",
        at,
        server,
        tool,
        effect,
        ms,
        bool(kw.get("ok", True)),
        args,
        result,
        step,
        str(kw.get("role", "executor")),
        bool(kw.get("dry_run", False)),
    )


# ---- the runs -------------------------------------------------------------------------------------------------------
def edit_cycle_waiting(run_id: str, start: datetime) -> RunEngineering:
    """An edit cycle stopped at the approval of its change set: changes planned, results of the last revision."""
    t = start
    calls = (
        _call(
            t + timedelta(seconds=5),
            1,
            "etabs-mcp",
            "etabs_get_model_status",
            "read",
            210,
            '{"model_id": "demo-model"}',
            '{"revision": 6, "dirty": false, "locked": false, "analysis_current": true, "units_verified": true}',
            "s1",
        ),
        _call(
            t + timedelta(seconds=9),
            2,
            "etabs-mcp",
            "etabs_get_design_results",
            "read",
            1840,
            '{"group": "columns", "story": "Story1"}',
            '{"rows": 12, "summary": "2 over 1.0: demo-CB2 1.08, demo-CC2 1.04"}',
            "s1",
        ),
        _call(
            t + timedelta(seconds=14),
            3,
            "etabs-mcp",
            "etabs_get_story_drifts",
            "read",
            620,
            '{"combos": ["EQX", "EQY"]}',
            '{"governing": {"X": 0.0047, "Y": 0.0058}}',
            "s1",
        ),
        _call(
            t + timedelta(minutes=1),
            4,
            "etabs-mcp",
            "etabs_check_plan",
            "write",
            5800,
            '{"plan": "demo-change-set", "dry_run": true}',
            '{"change_set": {"modified": 4, "dry_run": true}, "warnings": ["HOST_WARNING: demo-B12-S2 '
            'depth changes the clear height below it"]}',
            "s3",
            dry_run=True,
        ),
    )
    timeline = (
        TimelineEntry(t, Actor.ENGINE, "Run started (trial)", 0, "s1"),
        TimelineEntry(t + timedelta(seconds=2), Actor.LEADER, "Plan: read, change the over-ratio columns, check", 2400),
        TimelineEntry(t + timedelta(seconds=5), Actor.EXECUTOR, "Read model and results", 4000, "s1"),
        TimelineEntry(t + timedelta(seconds=40), Actor.EXECUTOR, "Plan changes", 1000, "s2"),
        TimelineEntry(t + timedelta(seconds=45), Actor.LEADER, "Review of the change set: accepted", 1800, "s2"),
        TimelineEntry(t + timedelta(minutes=1), Actor.HOST, "Dry run in ETABS", 5800, "s3"),
        TimelineEntry(t + timedelta(minutes=2), Actor.ENGINEER, "Waiting for approval", 600_000, "s4", waiting=True),
    )
    handoffs = (
        Handoff(
            t + timedelta(seconds=2),
            HandoffKind.PLAN,
            Actor.LEADER,
            Actor.EXECUTOR,
            LEADER,
            "Plan for the edit cycle",
            "1. Read the model and the last results. 2. Find columns over 1.0 and size them up one step in the "
            "section list. 3. Check the beam that frames into both. 4. Dry run, then ask for approval.",
        ),
        Handoff(
            t + timedelta(seconds=5),
            HandoffKind.SUBTASK,
            Actor.LEADER,
            Actor.EXECUTOR,
            LEADER,
            "Read the model and the design results",
            "Story1 columns and Story2 beams, combos 1.2D+1.6L, EQX, EQY",
            "s1",
        ),
        Handoff(
            t + timedelta(seconds=38),
            HandoffKind.RESULT,
            Actor.EXECUTOR,
            Actor.LEADER,
            EXECUTOR,
            "Two columns over 1.0",
            "demo-CB2 1.08 and demo-CC2 1.04; demo-B12-S2 at 0.97; drift 0.0058 (Y)",
            "s1",
        ),
        Handoff(
            t + timedelta(seconds=40),
            HandoffKind.SUBTASK,
            Actor.LEADER,
            Actor.EXECUTOR,
            LEADER,
            "Draft the change set",
            "Next section up for both columns; deepen demo-B12-S2 by 100 mm; keep the "
            "slab load change the engineer asked for",
            "s2",
        ),
        Handoff(
            t + timedelta(seconds=44),
            HandoffKind.RESULT,
            Actor.EXECUTOR,
            Actor.LEADER,
            EXECUTOR,
            "Change set: 4 items",
            "2 column sections, 1 beam section, 1 load",
            "s2",
        ),
        Handoff(
            t + timedelta(seconds=45),
            HandoffKind.REVIEW,
            Actor.LEADER,
            Actor.EXECUTOR,
            LEADER,
            "Review: accepted",
            "Sizes follow the list; the beam depth needs the engineer's eye for clear height",
            "s2",
            accepted=True,
        ),
    )
    return RunEngineering(
        run_id,
        changes=changes(applied=False),
        members=members(after=False),
        drifts=drifts(after=False),
        limits=(
            _demo_limit(
                "displacement",
                "roof, joint demo-J47",
                41.0,
                70.0,
                "mm",
                "basis: limits.roof_displacement (demo, engineer: H/150)",
                "ETABS",
                "EQY",
            ),
        ),
        messages=(
            HostMessage(
                "ETABS",
                Severity.WARNING,
                "demo: 2 frame members have end offsets longer than half their length",
                "demo-B34-S1, demo-B34-S2",
                "",
                "s1",
            ),
            HostMessage("ETABS", Severity.INFO, "demo: P-Delta converged in 3 iterations", "", "", "s1"),
            HostMessage(
                "ETABS",
                Severity.WARNING,
                "demo: the deeper beam reduces the clear height below it to 2.75 m",
                "demo-B12-S2",
                "HOST_WARNING",
                "s3",
            ),
        ),
        tool_calls=calls,
        programs=(
            ProgramState("ETABS", "etabs-mcp", "demo-model.EDB", 6, "fp1:3c9e…a41", True, True),
            ProgramState(
                "SAFE", "safe-mcp", "demo-foundation.FDB", 3, "fp1:77d0…b12", True, True, "ETABS revision 6 reactions"
            ),
            ProgramState(
                "Revit",
                "revit-mcp",
                "demo-structure.rvt",
                None,
                "",
                False,
                False,
                "ETABS revision 5",
                "the map is one revision behind; it is refreshed after the change is applied",
            ),
        ),
        revisions=(
            ModelRevision(5, RevisionRole.BASELINE, t - timedelta(days=3), "ETABS", "fp1:91aa…c03", "4f1e…9a"),
            ModelRevision(6, RevisionRole.REVISION, t, "ETABS", "fp1:3c9e…a41", "b72d…11", "before this run", 3),
            ModelRevision(
                6,
                RevisionRole.WORKING_COPY,
                t + timedelta(seconds=3),
                "ETABS",
                "fp1:3c9e…a41",
                "b72d…11",
                "the copy this run writes to",
            ),
        ),
        assumptions=(
            Assumption(
                "limits.drift_ratio",
                f"{DRIFT_LIMIT}",
                "",
                SourceKind.ENGINEER,
                "demo-engineer, 12 min ago",
                True,
                used_by=("s1",),
            ),
            Assumption("materials.fc", f"{FC:g}", "MPa", SourceKind.TEMPLATE, "template blank@0.1.0", True),
            Assumption(
                "section list",
                "C400x400, C500x500, C600x600",
                "mm",
                SourceKind.MODEL,
                "model:demo frame sections",
                True,
                used_by=("s2",),
            ),
            Assumption(
                "next section up",
                "C500x500",
                "mm",
                SourceKind.RULE,
                "edit cycle rule: next in the list",
                True,
                used_by=("s2",),
            ),
            Assumption(
                "beam deepening", "100", "mm", SourceKind.LLM, "leader proposal, reviewed", False, 0.72, ("s2",)
            ),
        ),
        gates=(
            GateEvent(
                t + timedelta(seconds=4),
                GateKind.INVARIANT,
                "Units verified",
                "one unit system in ETABS and the basis",
                "passed",
                "s1",
            ),
            GateEvent(
                t + timedelta(seconds=4),
                GateKind.INVARIANT,
                "One driver per host",
                "no other session holds ETABS",
                "passed",
                "s1",
            ),
            GateEvent(
                t + timedelta(minutes=1, seconds=6),
                GateKind.APPROVAL,
                "Change set approval",
                "a trial run writes only after the engineer approves the change set",
                "waiting",
                "s4",
                True,
            ),
            GateEvent(
                t + timedelta(minutes=1, seconds=6),
                GateKind.LIMIT,
                "Assumption below confidence",
                "the beam deepening came from the language model at 0.72, under the 0.85 floor: shown to the "
                "engineer in the change set",
                "waiting",
                "s4",
                True,
            ),
        ),
        timeline=timeline,
        handoffs=handoffs,
        quantities=quantities(after=False),
        task_log=(
            TaskLogEntry(t + timedelta(seconds=20), "searched", "demo: a section list for beams in the template"),
            TaskLogEntry(
                t + timedelta(seconds=21),
                "not_found",
                "demo: no beam section list; used the model's own sections",
                "EC-G7",
            ),
            TaskLogEntry(
                t + timedelta(seconds=22), "did_instead", "demo: deepened by 100 mm and flagged it for the engineer"
            ),
        ),
        active=Actor.ENGINEER,
        integrity="chain 7e1c…02f (31 events)",
        model_id="demo-model",
    )


def edit_cycle_done(run_id: str, start: datetime) -> RunEngineering:
    """An edit cycle that ran to the end: applied, read back, analysed, designed, promoted and signed."""
    waiting = edit_cycle_waiting(run_id, start)
    t = start
    return RunEngineering(
        run_id,
        changes=changes(applied=True, engineer_edit=True),
        members=members(after=True),
        drifts=drifts(after=True),
        limits=(
            _demo_limit(
                "displacement",
                "roof, joint demo-J47",
                37.4,
                70.0,
                "mm",
                "basis: limits.roof_displacement (demo, engineer: H/150)",
                "ETABS",
                "EQY",
            ),
        ),
        messages=waiting.messages[:2],
        tool_calls=(
            *waiting.tool_calls,
            _call(
                t + timedelta(minutes=4),
                5,
                "etabs-mcp",
                "etabs_save_model_as",
                "write",
                1300,
                '{"role": "revision"}',
                '{"model_revision": 7, "derived_from": 6}',
                "s5",
            ),
            _call(
                t + timedelta(minutes=4, seconds=5),
                6,
                "etabs-mcp",
                "etabs_run_plan",
                "write",
                7200,
                '{"plan": "demo-change-set"}',
                '{"change_set": {"modified": 4, "read_back": "match"}}',
                "s5",
            ),
            _call(
                t + timedelta(minutes=6),
                7,
                "etabs-mcp",
                "etabs_get_story_drifts",
                "read",
                640,
                '{"combos": ["EQX", "EQY"]}',
                '{"governing": {"X": 0.0043, "Y": 0.0053}}',
                "s7",
            ),
        ),
        programs=(
            ProgramState("ETABS", "etabs-mcp", "demo-model.EDB", 8, "fp1:a55b…e90", True, True),
            ProgramState(
                "SAFE", "safe-mcp", "demo-foundation.FDB", 4, "fp1:2b6c…0d1", True, True, "ETABS revision 8 reactions"
            ),
            ProgramState(
                "Revit",
                "revit-mcp",
                "demo-structure.rvt",
                12,
                "",
                True,
                True,
                "ETABS revision 8",
                "2 columns and 1 beam updated; 0 ambiguous",
            ),
        ),
        revisions=(
            ModelRevision(6, RevisionRole.BASELINE, t - timedelta(days=1), "ETABS", "fp1:3c9e…a41", "b72d…11"),
            ModelRevision(
                7,
                RevisionRole.REVISION,
                t + timedelta(minutes=4),
                "ETABS",
                "fp1:5d10…7c4",
                "c1e0…3b",
                "before the writes",
                1,
            ),
            ModelRevision(
                8,
                RevisionRole.PRE_ANALYSIS,
                t + timedelta(minutes=5),
                "ETABS",
                "fp1:a55b…e90",
                "e8f2…77",
                "after the writes, before analysis",
                4,
            ),
            ModelRevision(
                8,
                RevisionRole.PROMOTED,
                t + timedelta(minutes=50),
                "ETABS",
                "fp1:a55b…e90",
                "e8f2…77",
                "promoted with a backup of revision 6",
            ),
        ),
        assumptions=waiting.assumptions,
        gates=(
            GateEvent(
                t + timedelta(minutes=3),
                GateKind.APPROVAL,
                "Change set approval",
                "approved with no item rejected",
                "approved by demo-engineer",
                "s4",
                True,
            ),
            GateEvent(
                t + timedelta(minutes=4, seconds=20),
                GateKind.INVARIANT,
                "Check after write",
                "every written property read back and compared",
                "passed: 4 of 4 match",
                "s6",
            ),
            GateEvent(
                t + timedelta(minutes=50),
                GateKind.APPROVAL,
                "Sign-off",
                "a report is a draft until signed",
                "signed by demo-engineer",
                "s7",
                True,
            ),
        ),
        timeline=(
            *waiting.timeline[:-1],
            TimelineEntry(t + timedelta(minutes=2), Actor.ENGINEER, "Approval", 60000, "s4", waiting=True),
            TimelineEntry(t + timedelta(minutes=4), Actor.HOST, "Apply and read back", 8500, "s5"),
            TimelineEntry(t + timedelta(minutes=5), Actor.HOST, "Analysis and design in ETABS", 74000, "s6"),
            TimelineEntry(t + timedelta(minutes=7), Actor.LEADER, "Summary of the results", 3100, "s7"),
            TimelineEntry(t + timedelta(minutes=8), Actor.ENGINEER, "Sign-off", 2520000, "s7", waiting=True),
        ),
        handoffs=waiting.handoffs,
        quantities=quantities(after=True),
        schedule=column_schedule(),
        active=None,
        integrity="chain 19ad…c55 (58 events)",
        model_id="demo-model",
    )


def column_design(run_id: str, start: datetime) -> RunEngineering:
    """Column design waiting for sign-off: per member checks with traces, the schedule, and the type alternatives."""
    traces = []
    verdicts = []
    for grid, bars, dia in ((("B", "2"), 8, 20), (("A", "2"), 8, 16), (("B", "1"), 8, 16)):
        mark = f"demo-C{grid[0]}{grid[1]}"
        ix, iy = _LETTERS.index(grid[0]), int(grid[1]) - 1
        pu, _ = column_loads(ix, iy, 1)
        side = 500.0 if grid in CHANGED_COLUMNS else 400.0
        trace = column_axial(mark, side, bars, dia, pu)
        traces.append(trace)
        verdicts.append(verdict_of(trace))
        rho_trace = longitudinal(mark, side, f"{bars}T{dia}", bars * BAR_AREA[dia])
        traces.append(rho_trace)
        verdicts.append(verdict_of(rho_trace, combo=""))
        verdicts.append(
            Verdict(
                "host.etabs.pmm",
                "ETABS",
                "host",
                "Axial and flexure (host design)",
                mark,
                None,
                None,
                "",
                column_ratio(grid, after=True),
                CheckStatus.PASSED,
                "1.2D+1.6L",
                source="host",
                note="the program's own verdict; the code pack's uniaxial check covers one direction only",
                ratio_limit=1.0,
            )
        )
        verdicts.append(sbc_needs_engineer("22.4.2.1", "max_axial_strength", "Maximum axial strength", mark))
    corner = longitudinal("demo-CA1-S3", 400.0, "4T16", 4 * BAR_AREA[16])  # the roof corner column, under the minimum
    traces.append(corner)
    verdicts.insert(0, verdict_of(corner, combo=""))
    t = start
    return RunEngineering(
        run_id,
        members=members(after=True),
        drifts=drifts(after=True),
        verdicts=tuple(verdicts),
        traces=tuple(traces),
        messages=(
            HostMessage("ETABS", Severity.INFO, "demo: concrete frame design finished for 36 columns", "", "", "s3"),
            HostMessage(
                "ETABS",
                Severity.WARNING,
                "demo: demo-B12-S3 not designed: torsion over the limit",
                "demo-B12-S3",
                "",
                "s3",
            ),
            HostMessage(
                "Revit",
                Severity.WARNING,
                "demo: 2 column instances overlap a beam family",
                "demo-CB2, demo-CC2",
                "revit_get_model_warnings",
                "s5",
            ),
        ),
        tool_calls=(
            _call(
                t + timedelta(seconds=3),
                1,
                "etabs-mcp",
                "etabs_get_frame_forces",
                "read",
                2100,
                '{"group": "columns", "combos": ["1.2D+1.6L"]}',
                '{"rows": 36}',
                "s2",
            ),
            _call(
                t + timedelta(seconds=40),
                2,
                "etabs-mcp",
                "etabs_get_design_results",
                "read",
                1900,
                '{"group": "columns"}',
                '{"rows": 36, "governing": 0.79}',
                "s3",
            ),
            _call(
                t + timedelta(minutes=2),
                3,
                "revit-mcp",
                "revit_get_structural_quantities",
                "read",
                3300,
                '{"categories": ["columns"]}',
                '{"rows": 3}',
                "s5",
            ),
        ),
        programs=(
            ProgramState("ETABS", "etabs-mcp", "demo-model.EDB", 8, "fp1:a55b…e90", True, True),
            ProgramState(
                "Revit",
                "revit-mcp",
                "demo-structure.rvt",
                12,
                "",
                True,
                False,
                "ETABS revision 8",
                "Revit document changed and not saved (gap CW-G6): save it by hand after review",
                True,
            ),
        ),
        revisions=(
            ModelRevision(8, RevisionRole.BASELINE, t - timedelta(hours=2), "ETABS", "fp1:a55b…e90", "e8f2…77"),
        ),
        assumptions=(
            Assumption("materials.fc", f"{FC:g}", "MPa", SourceKind.ENGINEER, "demo-engineer, yesterday", True),
            Assumption("materials.fy", f"{FY:g}", "MPa", SourceKind.ENGINEER, "demo-engineer, yesterday", True),
            Assumption("φ (tied, compression)", "0.65", "", SourceKind.CODE, "ACI 318-14 21.2.2", True),
            Assumption("tied column", "yes", "", SourceKind.MODEL, "model:demo ties T10@150", True),
            Assumption("max column types", "3", "", SourceKind.ENGINEER, "demo-engineer, yesterday", True),
        ),
        gates=(
            GateEvent(
                t + timedelta(minutes=3),
                GateKind.ALWAYS_ASK,
                "Sign-off",
                "design results are a draft until the engineer signs",
                "waiting",
                "s5",
                True,
            ),
            GateEvent(
                t + timedelta(minutes=3),
                GateKind.LIMIT,
                "SBC clauses unconfirmed",
                "3 checks need the engineer: the SBC 304 overlay rows are not confirmed",
                "waiting",
                "s4",
                True,
            ),
            GateEvent(
                t + timedelta(minutes=3),
                GateKind.LIMIT,
                "A check fails",
                "demo-CA1-S3 is under the minimum "
                "reinforcement; the run does not change a section by itself in a design run",
                "waiting",
                "s4",
                True,
            ),
        ),
        timeline=(
            TimelineEntry(t, Actor.ENGINE, "Run started (trial)", 0, "s1"),
            TimelineEntry(t + timedelta(seconds=3), Actor.EXECUTOR, "Read forces", 2100, "s2"),
            TimelineEntry(t + timedelta(seconds=40), Actor.HOST, "Design in ETABS", 36_000, "s3"),
            TimelineEntry(t + timedelta(minutes=1, seconds=20), Actor.ENGINE, "Code pack checks", 900, "s4"),
            TimelineEntry(t + timedelta(minutes=2), Actor.LEADER, "Report", 4_200, "s5"),
            TimelineEntry(
                t + timedelta(minutes=3), Actor.ENGINEER, "Waiting for sign-off", 86_000_000, "s5", waiting=True
            ),
        ),
        quantities=quantities(after=True)[:1] + quantities(after=True)[-1:],
        schedule=column_schedule(),
        task_log=(
            TaskLogEntry(
                t + timedelta(minutes=1, seconds=21),
                "problem",
                "demo: demo-CA1-S3 has 4T16, under 0.01 Ag",
                blocking=True,
            ),
        ),
        alternatives=(
            Alternatives(
                "column_types",
                "Number of column types",
                (
                    Alternative(
                        "types-2",
                        "2 types",
                        "C500x500 8T20 and C400x400 4T20+4T16",
                        14.9,
                        2_610,
                        0.79,
                        "fewer types, more steel in the light columns",
                    ),
                    Alternative("types-3", "3 types", "as scheduled", 14.9, 2_470, 0.79, suggested=True, chosen=True),
                    Alternative(
                        "types-4",
                        "4 types",
                        "adds C400x400 4T16+4T12 for corners",
                        14.9,
                        2_390,
                        0.79,
                        "least steel, one more type on site",
                    ),
                ),
                "engineer:demo-engineer",
            ),
        ),
        active=Actor.ENGINEER,
        integrity="chain 44b0…9e1 (40 events)",
        model_id="demo-model",
    )


FOOTING_PU, FOOTING_PS = column_loads(1, 1, 1)  # the reaction under demo-CB2: 1170 kN factored, 900 kN service
FOOTING_C = 500.0


def _option(
    key: str, title: str, side: float, h: float, spacing: float, note: str = "", chosen: bool = False
) -> Alternative:
    q = bearing("x", side, h, FOOTING_PS).ratio or 0.0
    p = punching("x", FOOTING_C, h, side, FOOTING_PU).ratio or 0.0
    bars = (int(side // spacing) + 1) * 2
    steel = bars * (side - 150) / 1000 * BAR_MASS[16]
    concrete = (side / 1000) ** 2 * h / 1000
    return Alternative(
        key,
        title,
        f"{side:g}x{side:g}x{h:g}, T16@{spacing:g}",
        round(concrete, 2),
        round(steel, 1),
        round(max(q, p), 3),
        note,
        suggested=chosen,
        chosen=chosen,
    )


def footing_design(run_id: str, start: datetime) -> RunEngineering:
    """Isolated footing design that needed one fix round, chosen by the engineer from the fix strategies."""
    mark = "demo-F-B2"
    c, h, side, first = FOOTING_C, 500.0, 1800.0, 1600.0
    traces = (
        bearing(mark, side, h, FOOTING_PS),
        punching(mark, c, h, side, FOOTING_PU),
        one_way_shear(mark, c, h, side, FOOTING_PU),
        flexure(mark, c, h, side, FOOTING_PU, 150.0),
    )
    as_min = 0.0018 * side * h
    as_prov = (int(side // 150) + 1) * BAR_AREA[16]
    verdicts = (
        *(verdict_of(tr, combo="D+L" if tr.check_id.endswith("service") else "1.2D+1.6L") for tr in traces),
        Verdict(
            "aci318_14.8_6_1_1.min_flexural_reinforcement",
            ACI,
            "8.6.1.1",
            "Minimum flexural reinforcement",
            mark,
            round(as_min),
            round(as_prov),
            "mm2",
            round(as_min / as_prov, 3),
            CheckStatus.PASSED,
            note="0.0018 Ag for grade 420 bars",
            ratio_limit=1.0,
        ),
        sbc_needs_engineer("22.6.5.2", "punching_shear", "Two-way (punching) shear", mark),
    )
    first_ratio = bearing(mark, first, h, FOOTING_PS).ratio or 0.0
    service = bearing(mark, side, h, FOOTING_PS)
    t = start
    return RunEngineering(
        run_id,
        changes=(
            MemberChange(
                mark, "footing", "size", f"{first:g}x{first:g}x{h:g}", f"{side:g}x{side:g}x{h:g}", "mm", step_id="s4"
            ),
        ),
        limits=(
            _demo_limit(
                "soil_pressure",
                mark,
                round((service.ratio or 0.0) * QA * 0.99, 1),
                QA,
                "kPa",
                "basis: soil.allowable_bearing (demo, engineer)",
                "SAFE",
                "D+L",
            ),
            _demo_limit(
                "settlement", mark, 14.0, SETTLE, "mm", "basis: limits.settlement (demo, engineer)", "SAFE", "D+L"
            ),
        ),
        verdicts=verdicts,
        traces=traces,
        messages=(
            HostMessage(
                "SAFE",
                Severity.INFO,
                "demo: equilibrium within 0.2 % of the imported reactions",
                "",
                "safe_equilibrium",
                "s6",
            ),
        ),
        tool_calls=(
            _call(
                t + timedelta(seconds=4),
                1,
                "etabs-mcp",
                "etabs_get_joint_reactions",
                "read",
                900,
                '{"joints": ["demo-J-B2"], "combos": ["D+L", "1.2D+1.6L"]}',
                f'{{"rows": 2, "Pu": {FOOTING_PU:g}, "Ps": {FOOTING_PS:g}}}',
                "s2",
            ),
            _call(
                t + timedelta(minutes=3),
                2,
                "safe-mcp",
                "safe_import_etabs_reactions",
                "write",
                4100,
                '{"from_revision": 8}',
                '{"imported": 12}',
                "s6",
            ),
            _call(
                t + timedelta(minutes=4),
                3,
                "safe-mcp",
                "safe_get_soil_pressures",
                "read",
                1500,
                '{"combos": ["D+L"]}',
                '{"rows": 12}',
                "s6",
            ),
        ),
        programs=(
            ProgramState("ETABS", "etabs-mcp", "demo-model.EDB", 8, "fp1:a55b…e90", True, True),
            ProgramState(
                "SAFE",
                "safe-mcp",
                "demo-foundation.FDB",
                5,
                "fp1:0e4f…a2c",
                True,
                True,
                "ETABS revision 8 reactions",
                "cross-check only: it never changes a verdict",
            ),
        ),
        assumptions=(
            Assumption(
                "soil.allowable_bearing",
                f"{QA:g}",
                "kPa",
                SourceKind.ENGINEER,
                "demo-engineer, from the demo soil report",
                True,
            ),
            Assumption("limits.settlement", f"{SETTLE:g}", "mm", SourceKind.ENGINEER, "demo-engineer", True),
            Assumption("cover.footing", "75", "mm", SourceKind.TEMPLATE, "template blank@0.1.0", True),
            Assumption("fix strategy", "enlarge plan", "", SourceKind.ENGINEER, "demo-engineer chose it", True),
        ),
        gates=(
            GateEvent(
                t + timedelta(minutes=2),
                GateKind.LIMIT,
                "Fix rounds",
                f"bearing {first_ratio:.2f} at {first:g} mm; the basis allows 2 fix rounds",
                "one round used",
                "s3",
            ),
            GateEvent(
                t + timedelta(minutes=2),
                GateKind.ALWAYS_ASK,
                "footing_fix_strategy",
                "the engineer chooses how a failing footing is fixed",
                "enlarge plan, chosen by demo-engineer",
                "s3",
                True,
            ),
        ),
        timeline=(
            TimelineEntry(t, Actor.ENGINE, "Run started (trial)", 0, "s1"),
            TimelineEntry(t + timedelta(seconds=4), Actor.EXECUTOR, "Read reactions", 900, "s2"),
            TimelineEntry(t + timedelta(seconds=10), Actor.ENGINE, "Size and check, round 1", 400, "s3"),
            TimelineEntry(t + timedelta(minutes=2), Actor.ENGINEER, "Choose the fix", 45_000, "s3", waiting=True),
            TimelineEntry(t + timedelta(minutes=3), Actor.ENGINE, "Size and check, round 2", 380, "s4"),
            TimelineEntry(t + timedelta(minutes=3), Actor.HOST, "SAFE cross-check", 9_000, "s6"),
        ),
        quantities=(
            QuantityRow(
                "concrete",
                f"footing {mark}",
                round((side / 1000) ** 2 * h / 1000, 2),
                "m3",
                "calc",
                round((first / 1000) ** 2 * h / 1000, 2),
            ),
        ),
        schedule=(
            ScheduleRow("F1", "footing", f"{side:g}x{side:g}x{h:g}", "bottom T16@150 both ways", "", 2, "C28", "calc"),
            ScheduleRow("F2", "footing", "1400x1400x500", "bottom T16@175 both ways", "", 6, "C28", "calc"),
            ScheduleRow("F3", "footing", "1200x1200x400", "bottom T16@200 both ways", "", 4, "C28", "calc", True),
        ),
        alternatives=(
            Alternatives(
                "footing_fix_strategy",
                f"How to fix {mark} (bearing over the allowable at {first:g}x{first:g}x{h:g})",
                (
                    _option("enlarge_plan", "Enlarge plan", side, h, 150.0, chosen=True),
                    _option("deepen", "Deepen", first, h + 100, 150.0, "more weight on the same area"),
                    _option(
                        "reduce_spacing", "Reduce bar spacing", first, h, 100.0, "does not change the bearing pressure"
                    ),
                ),
                "engineer:demo-engineer",
            ),
        ),
        task_log=(
            TaskLogEntry(
                t + timedelta(minutes=2),
                "problem",
                f"demo: bearing ratio {first_ratio:.2f} at {first:g} mm, one fix round used",
            ),
        ),
        integrity="chain 6b3a…f70 (44 events)",
        model_id="demo-foundation",
    )


def failed_run(run_id: str, start: datetime) -> RunEngineering:
    t = start
    return RunEngineering(
        run_id,
        messages=(HostMessage("ETABS", Severity.ERROR, "demo: the host did not answer", "", "TIMEOUT", "s2"),),
        tool_calls=(
            _call(
                t + timedelta(seconds=4),
                1,
                "etabs-mcp",
                "etabs_get_joint_reactions",
                "read",
                30_000,
                '{"joints": "all"}',
                '{"error": {"code": "TIMEOUT", "retryable": true}}',
                "s2",
                ok=False,
            ),
        ),
        timeline=(
            TimelineEntry(t, Actor.ENGINE, "Run started", 0, "s1"),
            TimelineEntry(t + timedelta(seconds=4), Actor.EXECUTOR, "Read reactions (timed out)", 30_000, "s2"),
        ),
        task_log=(
            TaskLogEntry(t + timedelta(seconds=34), "problem", "demo: ETABS did not answer within 30 s", blocking=True),
        ),
        active=None,
        model_id="demo-model",
    )


def ratio_map(found: tuple[MemberResult, ...]) -> dict[str, float]:
    """Each member's governing ratio by its label, for coloring the model preview."""
    return {m.member: m.ratio for m in found if m.ratio is not None}


def started(run_id: str, start: datetime) -> RunEngineering:
    """A run the engineer has just started: the executor reads the model while the leader's plan stands."""
    return RunEngineering(
        run_id,
        timeline=(TimelineEntry(start, Actor.ENGINE, "Run started", 0, "s1"),),
        handoffs=(
            Handoff(
                start,
                HandoffKind.PLAN,
                Actor.LEADER,
                Actor.EXECUTOR,
                LEADER,
                "Plan for the run",
                "1. Read the model. 2. Plan the changes. 3. Dry run. 4. Ask for approval. 5. Apply and read back. "
                "6. Report.",
            ),
        ),
        active=Actor.EXECUTOR,
        model_id="demo-model",
    )


def step_usage(run_id: str, step_id: str, title: str, at: datetime, index: int) -> tuple[UsageRecord, ...]:
    """What one finished step of a started run cost: the executor's work and the leader's review of it."""
    base = 6_000 + 1_500 * index
    return usage(
        run_id,
        at,
        ((step_id, "executor", base, 600 + 40 * len(title)), (step_id, "leader", base // 2 + 2_000, 350)),
    )


def seeded_usage(now: datetime) -> tuple[UsageRecord, ...]:
    """Model calls of the seeded runs, by step and role."""
    return (
        *usage(
            "run-demo-1",
            now - timedelta(minutes=12),
            (
                ("s1", "leader", 4_200, 520),
                ("s1", "executor", 18_400, 1_150),
                ("s1", "leader", 6_100, 310),
                ("s2", "executor", 22_700, 2_480),
                ("s2", "decision", 1_900, 60),
                ("s2", "leader", 9_800, 640),
                ("s3", "executor", 12_300, 420),
            ),
        ),
        *usage(
            "run-demo-2",
            now - timedelta(days=1),
            (
                ("s1", "leader", 3_900, 480),
                ("s2", "executor", 26_500, 900),
                ("s3", "executor", 31_200, 1_300),
                ("s4", "executor", 14_800, 2_100),
                ("s5", "leader", 21_400, 4_600),
            ),
        ),
        *usage("run-demo-3", now - timedelta(hours=2), (("s1", "executor", 9_600, 300), ("s2", "executor", 2_100, 90))),
        *usage(
            "run-demo-4",
            now - timedelta(days=3),
            (
                ("s1", "leader", 4_000, 500),
                ("s2", "executor", 21_000, 2_300),
                ("s5", "executor", 15_600, 700),
                ("s6", "decision", 2_200, 70),
                ("s7", "leader", 24_800, 5_200),
            ),
        ),
        *usage(
            "run-demo-5",
            now - timedelta(hours=5),
            (("s1", "executor", 17_900, 1_000), ("s2", "executor", 20_300, 2_200)),
        ),
        *usage(
            "run-demo-6",
            now - timedelta(days=6),
            (
                ("s2", "executor", 8_700, 400),
                ("s3", "decision", 2_400, 80),
                ("s3", "leader", 11_200, 900),
                ("s4", "executor", 7_600, 350),
                ("s7", "leader", 16_300, 3_400),
            ),
        ),
    )


def paused_run(run_id: str, start: datetime) -> RunEngineering:
    """An edit cycle stopped during its write: two of four changes confirmed, the model needs the engineer's look."""
    t = start
    return RunEngineering(
        run_id,
        changes=changes(applied=True)[:2],
        messages=(
            HostMessage(
                "ETABS",
                Severity.WARNING,
                "demo: the model was saved by another program during the write",
                "",
                "MODEL_CHANGED_OUTSIDE",
                "s5",
            ),
        ),
        tool_calls=(
            _call(
                t + timedelta(minutes=50),
                1,
                "etabs-mcp",
                "etabs_run_plan",
                "write",
                3100,
                '{"plan": "demo-change-set-2"}',
                '{"error": {"code": "CANCELLED", "applied": 2, "of": 4}}',
                "s5",
                ok=False,
            ),
        ),
        programs=(
            ProgramState(
                "ETABS",
                "etabs-mcp",
                "demo-model-2.EDB",
                4,
                "fp1:d02e…71b",
                True,
                False,
                "",
                "2 of 4 changes are in the file; reconcile before the run goes on",
                True,
            ),
        ),
        revisions=(
            ModelRevision(3, RevisionRole.BASELINE, t - timedelta(days=2), "ETABS", "fp1:aa10…4c2", "1d9b…e0"),
            ModelRevision(
                4,
                RevisionRole.REVISION,
                t + timedelta(minutes=49),
                "ETABS",
                "fp1:c3f1…5a9",
                "7a02…d4",
                "before the writes",
            ),
        ),
        gates=(
            GateEvent(
                t + timedelta(minutes=51),
                GateKind.ESCALATION,
                "Stopped during a write",
                "the stop came between two writes: the engine asks which changes are in the model before it goes on",
                "stopped",
                "s5",
                True,
            ),
        ),
        timeline=(
            TimelineEntry(t, Actor.ENGINE, "Run started (trial)", 0, "s1"),
            TimelineEntry(t + timedelta(minutes=50), Actor.HOST, "Apply (stopped)", 3_100, "s5"),
            TimelineEntry(t + timedelta(minutes=51), Actor.ENGINEER, "Reconcile", 0, "s5", waiting=True),
        ),
        task_log=(
            TaskLogEntry(
                t + timedelta(minutes=51), "problem", "demo: the write stopped after 2 of 4 changes", blocking=True
            ),
        ),
        active=Actor.ENGINEER,
        model_id="demo-model-2",
    )


def _demo_drift(
    story: str, direction: str, ratio: float, limit: float, limit_ref: str, ratio_before: float | None
) -> DriftRow:
    """A demo drift row; the demo stands in for the harness, so it marks its own (demo) status."""
    status = CheckStatus.PASSED if ratio <= limit else CheckStatus.FAILED
    return DriftRow(story, direction, ratio, limit, limit_ref, ratio_before, status)


def _demo_limit(
    quantity: str,
    location: str,
    value: float,
    limit: float,
    unit: str,
    limit_ref: str,
    program: str = "",
    combo: str = "",
) -> LimitRow:
    """A demo limit row; the demo stands in for the harness, so it gives its own (demo) ratio and status."""
    ratio = value / limit if limit else None
    status = None if ratio is None else (CheckStatus.PASSED if ratio <= 1 else CheckStatus.FAILED)
    return LimitRow(quantity, location, value, limit, unit, limit_ref, program, combo, ratio, status)
