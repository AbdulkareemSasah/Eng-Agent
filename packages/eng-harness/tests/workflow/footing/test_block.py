"""Spec 0010 AC17-AC20 and AC34 through the real Engine and ACI pack."""

from collections.abc import Callable, Mapping
from fractions import Fraction
from math import ceil, sqrt
from pathlib import Path
from typing import Any, cast

from pydantic import JsonValue

from eng_harness._calc._code_packs import FOOTING_CHECK_IDS
from eng_harness.engine import RunStatus
from eng_harness.journal import _events as ev
from eng_harness.ports import InputAnswer, InputRequest

from .conftest import (
    BASIS_VALUES,
    BY,
    Observed,
    Stand,
    build_stand,
    reaction_row,
    reactions_payload,
    subject,
    subjects_payload,
)

PLAN = "harness.footing_plan_size"
LAYOUT = "harness.footing_layout"
STATUS = "harness.footing_status"
RESIZE = "harness.footing_resize"
DIM_COPY = "harness.footing_rows_dims"
DESIGN_COPY = "harness.footing_rows_design"
STATUS_COPY = "harness.footing_rows_status"
FAMILIES = ("bearing", "one_way_shear", "punching", "flexure", "min_steel", "development")
SERVICE = 576.0  # synthetic service load from the plan-gross golden (spec 0010 P2-P4)
FACTORED = 800.0  # synthetic concentric strength load
MOMENT = 50.0  # synthetic service moment giving full contact and bearing failure at the P4 size
LONGER_BEARING_FAILURE = 95.0  # synthetic moment that still fails after one R1 step
PLAN_STEP = "foundation.plan_increment_mm"
PLAN_MIN = "foundation.min_plan_dimension_mm"
PLAN_MAX = "foundation.max_plan_dimension_mm"
DEPTH = "foundation.min_depth_mm"
DEPTH_STEP = "foundation.depth_increment_mm"
SPACING = "reinforcement.max_spacing_mm"
SPACING_STEP = "reinforcement.spacing_increment_mm"
ATTEMPTS = "attempts.footing_rounds"
Dim = tuple[float, float, float, float]
Responder = Callable[[Stand, InputRequest], InputAnswer | None]


def singleton(
    root: Path,
    *,
    service: float = SERVICE,
    factored: float = FACTORED,
    moment: float = MOMENT,
    column: float = 400.0,
    basis: Mapping[str, tuple[JsonValue, str | None]] | None = None,
) -> Stand:
    return build_stand(
        root,
        subjects=subjects_payload(subject(cx_mm=column, cy_mm=column)),
        reactions=reactions_payload(
            reaction_row("J1", "S1", fz=service, my=moment), reaction_row("J1", "U1", fz=factored)
        ),
        basis=basis,
    )


def initial(basis: Mapping[str, tuple[JsonValue, str | None]], service: float = SERVICE) -> Dim:
    """P2-P6, gross bearing basis. The unit conversion is the definition of mm per metre."""

    def q(path: str) -> Fraction:
        value = basis[path][0]
        assert isinstance(value, int | float)
        return Fraction(value)

    mm_per_m = 1000
    h, s, step = q(DEPTH), q(SPACING), q(PLAN_STEP)
    overburden = (
        h * q("materials.concrete_unit_weight_kN_m3")
        + q("foundation.soil_depth_above_footing_mm") * q("foundation.soil_unit_weight_kN_m3")
    ) / mm_per_m + q("foundation.surcharge_kPa")
    net = q("foundation.allowable_bearing_pressure_kPa") - overburden
    needed = mm_per_m * sqrt(float(Fraction(service) / net)) if service > 0 else 0
    size = min(max(ceil(needed / step), ceil(q(PLAN_MIN) / step)), q(PLAN_MAX) // step) * step
    return float(size), float(size), float(h), float(s)


def enlarged(stand: Stand, before: Dim) -> Dim:
    step = stand.number(PLAN_STEP)
    side = (before[0] // step + 1) * step
    return side, side, before[2], before[3]


def capped_basis() -> dict[str, tuple[JsonValue, str | None]]:
    # P5 must actually cap the P4 size to set plan_at_max. The other two limits are clear.
    step = BASIS_VALUES[PLAN_STEP][0]
    assert isinstance(step, int | float)
    return {PLAN_MAX: (initial(BASIS_VALUES)[0] - step, "mm")}


def refuse_input(_stand: Stand, shown: InputRequest) -> InputAnswer:
    raise AssertionError(f"unexpected screen: {shown.kind} {shown.title}")


def choose(option: str) -> Responder:
    return lambda stand, shown: stand.choose(shown, option)


def ref(value: object) -> str:
    if isinstance(value, str):
        return value
    assert isinstance(value, dict), value
    result_id = value.get("$ref")
    assert isinstance(result_id, str), value
    return result_id


def rows(stand: Stand, value: object) -> dict[str, dict[str, Any]]:
    record = stand.store.payload(ref(value))
    return {row["id"]: row for row in cast(list[dict[str, Any]], record["footings"])}


def dims(row: Mapping[str, Any]) -> Dim:
    return row["Lx_mm"], row["Ly_mm"], row["h_mm"], row["s_mm"]


def args(stand: Stand, step: ev.StepStarted) -> dict[str, JsonValue]:
    if step.args is not None:
        return step.args
    assert step.args_ref is not None
    value = stand.store.payload(step.args_ref)["value"]
    assert isinstance(value, dict)
    return value


def completed(stand: Stand, *names: str) -> list[str]:
    return [
        event.payload.result.ref
        for event in stand.events()
        if isinstance(event.payload, ev.StepCompleted)
        and event.payload.calc is not None
        and event.payload.calc.id in names
        and event.payload.result is not None
    ]


def calls(stand: Stand, name: str) -> list[dict[str, JsonValue]]:
    return [args(stand, step) for step in stand.steps("calc") if step.name == name]


def decisions(stand: Stand) -> list[ev.DecisionMade]:
    return [event.payload for event in stand.events() if isinstance(event.payload, ev.DecisionMade)]


def screens(stand: Stand) -> list[ev.InputRequested]:
    return [event.payload for event in stand.events() if isinstance(event.payload, ev.InputRequested)]


def play(stand: Stand, *, rounds: int, responder: Responder = refuse_input) -> dict[str, Any]:
    outcome = stand.play(responder)
    assert outcome.status is RunStatus.COMPLETED, outcome
    assert isinstance(outcome.output, Observed)
    out = cast(dict[str, Any], outcome.output.value)
    assert out["rounds"] == rounds
    assert len(completed(stand, LAYOUT)) == rounds
    check_steps = [step.name for step in stand.steps("calc") if step.name in FOOTING_CHECK_IDS]
    assert len(check_steps) == len(FOOTING_CHECK_IDS) * len(completed(stand, STATUS))
    for index in range(0, len(check_steps), len(FOOTING_CHECK_IDS)):
        assert sorted(check_steps[index : index + len(FOOTING_CHECK_IDS)]) == sorted(FOOTING_CHECK_IDS)
    actual = [ref(value) for value in out["verdict_sets"]]
    assert len(actual) == len(check_steps)
    assert set(actual) == set(completed(stand, *FOOTING_CHECK_IDS))
    assert len(out["decisions"]) == len(decisions(stand))
    return out


def state(stand: Stand, status_ref: str, footing: str = "F1", **exceptions: str) -> None:
    expected = {family: exceptions.get(family, "PASS") for family in FAMILIES}
    actual = rows(stand, status_ref)[footing]
    assert {family: actual["families"][family]["status"] for family in FAMILIES} == expected
    closure = "failing" if "FAIL" in expected.values() else "needs_engineer" if exceptions else "passed"
    assert actual["closure"] == closure


def closure(out: dict[str, Any], footing: str, reason: str | None) -> dict[str, Any]:
    (record,) = [item for item in out["closures"] if item["id"] == footing]
    assert record["reason"] == reason
    if reason is not None:
        assert record["status"] == "NEEDS_ENGINEER"
    return cast(dict[str, Any], record)


def closure_rows(stand: Stand, record: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Find the last stored rows named by a closure, by record kind."""
    found = {}
    for value in record.values():
        if (isinstance(value, dict) and "$ref" in value) or (isinstance(value, str) and value.startswith("res_")):
            result_id = ref(value)
            found[stand.store.get(result_id).kind] = rows(stand, result_id)[record["id"]]
    return found


def assert_resize(
    stand: Stand,
    *,
    index: int,
    actions: dict[str, str],
    expected: dict[str, Dim],
    engineer_refs: Mapping[str, dict[str, str]] | None = None,
) -> None:
    call = calls(stand, RESIZE)[index]
    assert call["actions"] == actions
    refs = stand.early_refs if engineer_refs is None else engineer_refs
    assert {key: ref(call[key]) for key in refs} == {key: value["$ref"] for key, value in refs.items()}
    result = rows(stand, completed(stand, RESIZE)[index])
    assert {key: dims(row) for key, row in result.items()} == expected


def assert_decisions(stand: Stand, expected: list[tuple[str, str]], *, input_screens: list[str]) -> None:
    made = decisions(stand)
    assert [(item.choice, item.decided_by) for item in made] == expected
    assert all(item.point == "footing_fix_strategy" for item in made)
    assert [item.kind for item in screens(stand)] == input_screens


def rule(action: str, name: str) -> tuple[str, str]:
    return action, f"rule:footing_fix_strategy.{name}"


def _automatic(stand: Stand, family: str, action: str, rule_name: str, after: Dim) -> None:
    out = play(stand, rounds=2)
    first, last = completed(stand, STATUS)
    state(stand, first, **{family: "FAIL"})
    state(stand, last)
    assert_decisions(stand, [rule(action, rule_name)], input_screens=[])
    assert len(stand.steps("decide_many")) == 1
    assert len(calls(stand, RESIZE)) == 1
    assert_resize(stand, index=0, actions={"F1": action}, expected={"F1": after})
    assert dims(rows(stand, completed(stand, PLAN)[0])["F1"]) == initial(stand.basis)
    assert dims(rows(stand, out["design"])["F1"]) == after
    assert rows(stand, out["status"]) == rows(stand, last)
    kept = closure_rows(stand, closure(out, "F1", None))
    assert dims(kept["harness.footing_dims/1"]) == after
    assert kept["harness.footing_design/1"] == rows(stand, out["design"])["F1"]
    assert kept["harness.footing_status/1"] == rows(stand, last)["F1"]


def test_enlarge_until_pass(tmp_path: Path) -> None:
    """The first grid point after the failing P4 plan passes all six ACI families."""
    stand = singleton(tmp_path)
    _automatic(stand, "bearing", "enlarge_plan", "bearing_only", enlarged(stand, initial(stand.basis)))


def test_shear_deepens(tmp_path: Path) -> None:
    """The synthetic concentric strength load fails punching alone until one R2 step."""
    stand = singleton(tmp_path, moment=0, factored=2600.0, column=500.0)
    lx, ly, h, s = initial(stand.basis)
    _automatic(stand, "punching", "increase_depth", "shear_only", (lx, ly, h + stand.number(DEPTH_STEP), s))


def test_flexure_reduces_spacing(tmp_path: Path) -> None:
    """The ACI flexure verdict alone fails with this synthetic basis and concentric load."""
    stand = singleton(
        tmp_path,
        moment=0,
        factored=1300.0,
        basis={
            PLAN_MIN: (2200.0, "mm"),
            DEPTH: (400.0, "mm"),
            SPACING: (150.0, "mm"),
            "materials.rebar_fy_MPa": (280.0, "MPa"),
        },
    )
    lx, ly, h, s = initial(stand.basis)
    _automatic(stand, "flexure", "reduce_bar_spacing", "steel_only", (lx, ly, h, s - stand.number(SPACING_STEP)))


def test_attempts_exhausted_closes_open_footings(tmp_path: Path) -> None:
    stand = singleton(tmp_path, moment=LONGER_BEARING_FAILURE, basis={ATTEMPTS: (2, None)})
    stand.run_schedule = True
    limit = int(stand.number(ATTEMPTS))
    out = play(stand, rounds=limit)
    assert_decisions(stand, [rule("enlarge_plan", "bearing_only")] * (limit - 1), input_screens=[])
    assert len(calls(stand, RESIZE)) == limit - 1
    expected = enlarged(stand, initial(stand.basis))
    assert_resize(stand, index=0, actions={"F1": "enlarge_plan"}, expected={"F1": expected})
    statuses = completed(stand, STATUS)
    for status in statuses:
        state(stand, status, bearing="FAIL")
    kept = closure_rows(stand, closure(out, "F1", "ATTEMPTS_EXHAUSTED"))
    assert dims(kept["harness.footing_dims/1"]) == expected
    assert rows(stand, out["design"]) == {"F1": kept["harness.footing_design/1"]}
    assert rows(stand, out["status"]) == {"F1": kept["harness.footing_status/1"]} == rows(stand, statuses[-1])
    (scheduled,) = cast(list[dict[str, Any]], stand.store.payload(out["schedule"])["footings"])
    assert scheduled["design"] == kept["harness.footing_design/1"]
    assert scheduled["reasons"] == ["ATTEMPTS_EXHAUSTED"]


def test_eccentric_reaction_needs_engineer(tmp_path: Path) -> None:
    stand = singleton(tmp_path, moment=300.0)
    out = play(stand, rounds=1)
    assert_decisions(stand, [], input_screens=[])
    assert stand.steps("decide_many") == []
    assert calls(stand, RESIZE) == []
    (last,) = completed(stand, STATUS)
    state(stand, last, bearing="NEEDS_ENGINEER")
    kept = closure_rows(stand, closure(out, "F1", "G-1"))
    assert dims(kept["harness.footing_dims/1"]) == initial(stand.basis)
    (bearing,) = completed(stand, FOOTING_CHECK_IDS[0])
    evidence = cast(dict[str, Any], stand.store.payload(bearing))
    assert [v["status"] for v in evidence["verdicts"]] == ["NEEDS_ENGINEER"]
    assert any(
        "FULL_CONTACT" in message and "G-1" in message for trace in evidence["traces"] for message in trace["messages"]
    )


def test_engineer_dimensions(tmp_path: Path) -> None:
    stand = singleton(tmp_path, basis=capped_basis())
    stand.run_schedule = True
    lx, _, h, s = initial(stand.basis)
    # Move two plan steps from the capped size. R4 preserves the engineer's answer, even outside the bound.
    length = lx + 2 * stand.number(PLAN_STEP)
    depth = h + stand.number(DEPTH_STEP)
    spacing = s - stand.number(SPACING_STEP)
    expected = length, length, depth, spacing

    def respond(stand: Stand, shown: InputRequest) -> InputAnswer:
        if shown.kind == "engine.decision":
            return stand.choose(shown, "ask_engineer")
        assert shown.kind == "block"
        assert set(cast(dict[str, JsonValue], shown.fields_schema["properties"])) == {"L", "h", "s"}
        return stand.give(
            shown,
            {
                "L": {"value": length, "unit": "mm"},
                "h": {"value": depth, "unit": "mm"},
                "s": {"value": spacing, "unit": "mm"},
            },
        )

    out = play(stand, rounds=2, responder=respond)
    assert_decisions(stand, [("ask_engineer", BY)], input_screens=["engine.decision", "block"])
    ask_screen = screens(stand)[1]
    (answer,) = [
        event.payload
        for event in stand.events()
        if isinstance(event.payload, ev.InputProvided) and event.payload.request_id == ask_screen.request_id
    ]
    refs = {
        f"engineer_{name}": {"$ref": f"{answer.answer_ref}#/fields/{field}/value"}
        for name, field in zip(("plan", "depth", "spacing"), ("L", "h", "s"), strict=True)
    }
    assert len(calls(stand, RESIZE)) == 1
    assert_resize(stand, index=0, actions={"F1": "engineer_set"}, expected={"F1": expected}, engineer_refs=refs)
    first, last = completed(stand, STATUS)
    state(stand, first, bearing="FAIL")
    state(stand, last)
    row = rows(stand, out["design"])["F1"]
    assert (dims(row), row["source"]) == (expected, "engineer")
    assert rows(stand, calls(stand, STATUS)[1]["design"])["F1"] == row
    (scheduled,) = cast(list[dict[str, Any]], stand.store.payload(out["schedule"])["footings"])
    assert scheduled["design"] == row


def test_combine_closes(tmp_path: Path) -> None:
    stand = singleton(tmp_path, basis=capped_basis())
    out = play(stand, rounds=1, responder=choose("combine_with_neighbor"))
    assert_decisions(stand, [("combine_with_neighbor", BY)], input_screens=["engine.decision"])
    assert len(stand.steps("decide_many")) == 1
    assert calls(stand, RESIZE) == []
    kept = closure_rows(stand, closure(out, "F1", "COMBINE_REQUESTED"))
    assert dims(kept["harness.footing_dims/1"]) == initial(stand.basis)


def test_limit_closes(tmp_path: Path) -> None:
    stand = singleton(tmp_path, basis=capped_basis())
    before = initial(stand.basis)
    assert enlarged(stand, before)[0] > stand.number(PLAN_MAX)
    out = play(stand, rounds=1, responder=choose("enlarge_plan"))
    assert_decisions(stand, [("enlarge_plan", BY)], input_screens=["engine.decision"])
    assert len(calls(stand, RESIZE)) == 1
    assert_resize(stand, index=0, actions={"F1": "enlarge_plan"}, expected={"F1": before})
    kept = closure_rows(stand, closure(out, "F1", "LIMIT_REACHED"))
    row = kept["harness.footing_dims/1"]
    assert (dims(row), row["status"], row["plan_at_max"]) == (before, "LIMIT_REACHED", True)


def test_one_way_shear_deepens(tmp_path: Path) -> None:
    # Concentric synthetic factored reaction and rectangular column isolate one-way shear in the real ACI pack.
    stand = build_stand(
        tmp_path,
        subjects=subjects_payload(subject(cx_mm=800.0, cy_mm=400.0)),
        reactions=reactions_payload(
            reaction_row("J1", "S1", fz=SERVICE),
            reaction_row("J1", "U1", fz=2900.0),
        ),
        basis={SPACING: (75.0, "mm")},
    )
    lx, ly, depth, spacing = initial(stand.basis)
    expected = lx, ly, depth + stand.number(DEPTH_STEP), spacing
    _automatic(stand, "one_way_shear", "increase_depth", "shear_only", expected)


def test_noncompression_closes_with_precondition_code(tmp_path: Path) -> None:
    stand = singleton(tmp_path, factored=0, moment=0)
    out = play(stand, rounds=1)
    (status,) = completed(stand, STATUS)
    state(stand, status, one_way_shear="NEEDS_ENGINEER", punching="NEEDS_ENGINEER", flexure="NEEDS_ENGINEER")
    closure(out, "F1", "COMPRESSION")
    assert_decisions(stand, [], input_screens=[])
    assert calls(stand, RESIZE) == []


def test_zero_attempts_closes_open_footing(tmp_path: Path) -> None:
    stand = singleton(tmp_path, basis={ATTEMPTS: (0, None)})
    out = play(stand, rounds=int(stand.number(ATTEMPTS)))
    kept = closure_rows(stand, closure(out, "F1", "ATTEMPTS_EXHAUSTED"))
    (plan,) = completed(stand, PLAN)
    assert kept == {"harness.footing_dims/1": rows(stand, plan)["F1"]}
    assert out["design"] is out["status"] is None
    assert_decisions(stand, [], input_screens=[])
    assert [step.name for step in stand.steps("calc")] == [PLAN]


def _batch_inputs(stand: Stand, call: dict[str, JsonValue]) -> list[dict[str, Any]]:
    if "batch" in call:
        return cast(list[dict[str, Any]], stand.store.payload(ref(call["batch"]))["items"])
    return cast(list[dict[str, Any]], call["items"])


def _open_inputs(stand: Stand, name: str, field: str, expected: list[set[str]], producer: str) -> None:
    records = [ref(call[field]) for call in calls(stand, name)]
    assert [set(rows(stand, value)) for value in records] == expected
    assert set(records) <= set(completed(stand, producer))


def _assert_copies(stand: Stand, calc_id: str) -> None:
    """Q23 and §4.4.7 K1-K2. Each copy preserves its selected source rows."""
    for call, result in zip(calls(stand, calc_id), completed(stand, calc_id), strict=True):
        base = rows(stand, call["base"])
        extra = rows(stand, call["extra"])
        latest = base | extra
        ids = call["ids"]
        assert isinstance(ids, list)
        assert ids
        assert rows(stand, result) == {str(footing): latest[str(footing)] for footing in ids}


def test_rounds_pass_open_footings_only(tmp_path: Path) -> None:
    # Uplift closes before layout. The low positive force sizes at the minimum below 2c + db (L1).
    # F3 passes immediately. The two service moments put the first passing grid sizes one and two steps away.
    cover = 100.0
    step = BASIS_VALUES[PLAN_STEP][0]
    assert isinstance(step, int | float)
    basis: dict[str, tuple[JsonValue, str | None]] = {
        PLAN_MIN: (step, "mm"),
        "durability.cover_footing_mm": (cover, "mm"),
    }
    loads = [(0.0, 0.0), (5.0, 0.0), (SERVICE, 0.0), (SERVICE, MOMENT), (SERVICE, LONGER_BEARING_FAILURE)]
    stand = build_stand(
        tmp_path / "mixed",
        subjects=subjects_payload(*(subject(f"F{i}", f"J{i}", f"C{i}") for i in range(1, len(loads) + 1))),
        reactions=reactions_payload(
            *(
                row
                for i, (service, moment) in enumerate(loads, 1)
                for row in (
                    reaction_row(f"J{i}", "S1", fz=service, my=moment),
                    reaction_row(f"J{i}", "U1", fz=FACTORED),
                )
            )
        ),
        basis=basis,
    )
    assert initial(stand.basis, loads[1][0])[0] <= 2 * cover + stand.number("reinforcement.bar_diameter_mm")
    out = play(stand, rounds=3)
    checked = [{"F3", "F4", "F5"}, {"F4", "F5"}, {"F5"}]
    _open_inputs(stand, LAYOUT, "dims", [checked[0] | {"F2"}, *checked[1:]], DIM_COPY)
    _open_inputs(stand, STATUS, "design", checked, DESIGN_COPY)
    _open_inputs(stand, RESIZE, "dims", checked[1:], DIM_COPY)
    status_results = completed(stand, STATUS)
    assert [set(rows(stand, result)) for result in status_results] == checked
    for name in (DIM_COPY, DESIGN_COPY, STATUS_COPY):
        _assert_copies(stand, name)
    for check_id in FOOTING_CHECK_IDS:
        batches = [_batch_inputs(stand, call) for call in calls(stand, check_id)]
        assert [sorted(item["subject"]["id"] for item in batch) for batch in batches] == [
            sorted(ids) for ids in checked
        ]
        for batch, call in zip(batches, calls(stand, STATUS), strict=True):
            design = ref(call["design"])
            design_rows = list(rows(stand, design))
            for item in batch:
                row_index = design_rows.index(item["subject"]["id"])
                for side in ("Lx_mm", "Ly_mm"):
                    record, _, pointer = ref(item["inputs"][side]).partition("#")
                    assert record == design
                    assert pointer == f"/footings/{row_index}/{side}"
                for value in item["inputs"].values():
                    if isinstance(value, dict) and "$ref" in value:
                        record, _, pointer = ref(value).partition("#")
                        if pointer.startswith("/footings/"):
                            assert record == design
                            assert pointer.startswith(f"/footings/{row_index}/")

    assert_decisions(
        stand, [rule("enlarge_plan", "bearing_only")] * (len(checked[1]) + len(checked[2])), input_screens=[]
    )
    assert len(stand.steps("decide_many")) == len(checked) - 1
    once = enlarged(stand, initial(stand.basis))
    twice = enlarged(stand, once)
    assert_resize(
        stand, index=0, actions={"F4": "enlarge_plan", "F5": "enlarge_plan"}, expected={"F4": once, "F5": once}
    )
    assert_resize(stand, index=1, actions={"F5": "enlarge_plan"}, expected={"F5": twice})
    early = closure_rows(stand, closure(out, "F1", "UPLIFT"))
    narrow = closure_rows(stand, closure(out, "F2", "WIDTH_TOO_SMALL"))
    assert set(early) == {"harness.footing_dims/1"}
    assert set(narrow) == {"harness.footing_dims/1", "harness.footing_design/1"}
    assert early["harness.footing_dims/1"] == rows(stand, completed(stand, PLAN)[0])["F1"]
    assert narrow["harness.footing_design/1"] == rows(stand, completed(stand, LAYOUT)[0])["F2"]
    assert narrow["harness.footing_design/1"]["reason"] == "WIDTH_TOO_SMALL"

    assembled = {}
    for name, copy in (("design", DESIGN_COPY), ("status", STATUS_COPY)):
        assert ref(out[name]) in completed(stand, copy)
        assembled[name] = rows(stand, out[name])
        assert set(assembled[name]) == checked[0]
    for (footing, expected), last in zip(
        (("F3", initial(stand.basis)), ("F4", once), ("F5", twice)), status_results, strict=True
    ):
        state(stand, last, footing)
        kept = closure_rows(stand, closure(out, footing, None))
        assert assembled["status"][footing] == kept["harness.footing_status/1"] == rows(stand, last)[footing]
        assert assembled["design"][footing] == kept["harness.footing_design/1"]
        assert dims(kept["harness.footing_dims/1"]) == dims(assembled["design"][footing]) == expected

    empty = singleton(tmp_path / "all-closed", service=0)
    out = play(empty, rounds=0)
    closure(out, "F1", "UPLIFT")
    assert (out["design"], out["status"]) == (None, None)
    assert_decisions(empty, [], input_screens=[])
    assert [step.name for step in empty.steps("calc")] == [PLAN]

    narrow_only = singleton(tmp_path / "all-narrow", basis=basis, service=loads[1][0], moment=0)
    out = play(narrow_only, rounds=1)
    closure(out, "F1", "WIDTH_TOO_SMALL")
    assert (out["design"], out["status"]) == (None, None)
    assert_decisions(narrow_only, [], input_screens=[])
    assert [step.name for step in narrow_only.steps("calc")] == [PLAN, DIM_COPY, LAYOUT]
