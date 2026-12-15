"""The isolated footing design workflow (spec 0010 sections 4.2, 4.7 and 4.8; plan 0010 T9).

Purpose: `isolated_footing_design` (version 3: the etabs-mcp re-pin and the SAFE stage wiring of plan 0010 T11)
with its input and output models and the design basis fields of
spec 0010 section 4.7; steps 1 to 13, the engineer review and the sign-off. The ETABS model is only read, through
the composed `etabs_read_model_state` tool (spec 0016 section 4.10) and the joint reactions; step 14 runs the
`footing_safe_cross_check` child block when `safe.cross_check` is `loads_and_analysis` and a SAFE model is given, and
`safe` carries its equilibrium result or null with `safe_status`, `safe_reason` and `safe_warnings` the stage outcome
(spec 0010 section 6). Units: none here; the calcs and the tool port hold them. Errors: the step
errors of the ctx calls reach the engine unchanged; `not_analysed` and `seismic_out_of_scope` escalate, unknown
cases re-ask bounded by `attempts.cases`, and a `.FDB` primary model is gap FG-2 before any server call.
"""

from enum import StrEnum
from typing import Any

from eng_contract.quantity import Quantity
from eng_contract.refs import Ref
from eng_contract.verdicts import VerdictStatus
from pydantic import BaseModel, ConfigDict, Field

from eng_harness.block import FieldSpec, ModelFile, workflow
from eng_harness.ctx import ApprovalKind, Preview, PreviewItem
from eng_harness.errors import NotImplementedGap
from eng_harness.workflows.isolated_footing._block import (
    CHECK_BASE_IDS,
    DesignIsolatedFootingInput,
    FootingClosure,
    design_isolated_footing,
)
from eng_harness.workflows.isolated_footing._points import (
    FIX_STRATEGY_POLICY,
    REVIEW_POLICY,
    FootingAction,
    FootingFailureState,
    FootingFixStrategyPoint,
    FootingReviewAction,
    FootingReviewPoint,
    FootingReviewState,
)
from eng_harness.workflows.isolated_footing._safe import FootingSafeInput, FootingSafeOutput, footing_safe_cross_check

__all__ = [
    "BASIS_FIELDS",
    "ETABS_BUILD",
    "FIX_STRATEGY_POLICY",
    "REVIEW_POLICY",
    "SAFE_BUILD",
    "CodePack",
    "DesignIsolatedFootingInput",
    "DesignIsolatedFootingOutput",
    "FootingAction",
    "FootingCases",
    "FootingFailureState",
    "FootingFixStrategyPoint",
    "FootingInput",
    "FootingOutput",
    "FootingReviewAction",
    "FootingReviewPoint",
    "FootingReviewState",
    "FootingSafeInput",
    "FootingSafeOutput",
    "SafeCrossCheck",
    "SeismicCategory",
    "SpecialSystem",
    "design_isolated_footing",
    "footing_safe_cross_check",
    "isolated_footing_design",
]

ETABS_BUILD = "cfa7b2b0b660bb182163efa8787a02d141de4961"
"""The etabs-mcp build the workflow runs against (the pin of `adapters/etabs_mcp/_allowlist.toml`)."""

SAFE_BUILD = "9fd287cba10718f2b159771a1d44533da87c0aa8"
"""The safe-mcp build the SAFE stage runs against (the pin of `adapters/safe_mcp/_allowlist.toml`)."""


class CodePack(StrEnum):
    """The basis choice `design.code_pack` (spec 0010 4.7)."""

    ACI318_14 = "aci318_14"
    SBC304_2018 = "sbc304_2018"


class SeismicCategory(StrEnum):
    """The basis choice `seismic.design_category` (spec 0010 4.7)."""

    A = "a"
    B = "b"
    C = "c"
    D = "d"
    E = "e"
    F = "f"


class SafeCrossCheck(StrEnum):
    """The basis choice `safe.cross_check` (spec 0010 4.7)."""

    OFF = "off"
    LOADS_AND_ANALYSIS = "loads_and_analysis"


class SpecialSystem(StrEnum):
    """The basis choice `seismic.special_system` (spec 0010 4.7)."""

    YES = "yes"
    NO = "no"


def _quantity(path: str, label: str, unit: str) -> FieldSpec:
    return FieldSpec(path=path, kind="quantity", label=label, unit=unit)


def _choice(path: str, label: str, choices: tuple[str, ...]) -> FieldSpec:
    return FieldSpec(path=path, kind="choice", label=label, choices=choices)


def _count(path: str, label: str) -> FieldSpec:
    return FieldSpec(path=path, kind="count", label=label)


BASIS_FIELDS: tuple[FieldSpec, ...] = (
    _choice("design.code_pack", "Code pack of the checks", ("aci318_14", "sbc304_2018")),
    _choice("seismic.design_category", "Seismic design category", ("a", "b", "c", "d", "e", "f")),
    _choice("seismic.special_system", "Whether a special seismic system is used", ("yes", "no")),
    _quantity("foundation.allowable_bearing_pressure_kPa", "Allowable bearing pressure", "kPa"),
    _choice("foundation.allowable_bearing_kind", "Whether the allowable pressure is gross or net", ("gross", "net")),
    _quantity("foundation.soil_unit_weight_kN_m3", "Unit weight of the soil above the footing", "kN/m3"),
    _quantity("foundation.soil_depth_above_footing_mm", "Depth of soil above the footing", "mm"),
    _quantity("foundation.surcharge_kPa", "Surcharge on the soil above the footing", "kPa"),
    _quantity("materials.concrete_unit_weight_kN_m3", "Unit weight of concrete", "kN/m3"),
    _quantity("materials.concrete_fc_MPa", "Concrete compressive strength", "MPa"),
    _quantity("materials.rebar_fy_MPa", "Reinforcement yield strength", "MPa"),
    _choice(
        "materials.concrete_class",
        "Concrete class",
        ("normalweight", "lightweight", "sand_lightweight"),
    ),
    _choice("materials.rebar_coating", "Rebar coating", ("uncoated", "epoxy", "zinc_epoxy_dual")),
    _quantity("durability.cover_footing_mm", "Concrete cover of footings", "mm"),
    _quantity("limits.ratio_limit_ratio", "Limit of the host design ratio", "1"),
    _quantity("foundation.min_plan_dimension_mm", "Smallest accepted plan size", "mm"),
    _quantity("foundation.max_plan_dimension_mm", "Largest accepted plan size", "mm"),
    _quantity("foundation.plan_increment_mm", "Plan size increment", "mm"),
    _choice("foundation.plan_shape", "Footing plan shape", ("square", "equal_projection")),
    _quantity("foundation.min_depth_mm", "Smallest accepted footing depth", "mm"),
    _quantity("foundation.max_depth_mm", "Largest accepted footing depth", "mm"),
    _quantity("foundation.depth_increment_mm", "Footing depth increment", "mm"),
    _choice("foundation.reaction_point", "Reaction point of the footing", ("top_of_footing", "base_of_footing")),
    _quantity("foundation.min_clear_distance_mm", "Smallest accepted clear distance", "mm"),
    _quantity("reinforcement.bar_diameter_mm", "Bar diameter", "mm"),
    _quantity("reinforcement.max_spacing_mm", "Largest accepted bar spacing", "mm"),
    _quantity("reinforcement.min_spacing_mm", "Smallest accepted bar spacing", "mm"),
    _quantity("reinforcement.spacing_increment_mm", "Bar spacing increment", "mm"),
    _choice("reinforcement.bottom_layer", "Bottom reinforcement layer", ("x_bottom", "y_bottom")),
    _quantity("compare.angle_deg", "Comparison tolerance of angles", "deg"),
    _quantity("compare.length_mm", "Comparison tolerance of lengths", "mm"),
    _quantity("checks.equilibrium_relative_tolerance_ratio", "Relative tolerance of the equilibrium check", "1"),
    _count("attempts.footing_rounds", "Sizing rounds before the run stops"),
    _count("attempts.cases", "Attempts to name existing load cases"),
    _choice("safe.cross_check", "SAFE cross-check", ("off", "loads_and_analysis")),
)
"""The final list of spec 0010 4.7; no value, bound or default (spec 0004 Q8)."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FootingInput(_Model):
    """The model file (an `.EDB`; its base name is the model key) and the optional SAFE model (T11)."""

    model: ModelFile
    safe_model: ModelFile | None = None


class FootingOutput(_Model):
    """What the run delivers: the schedule, the evidence, the review outcome and the closures (Q35)."""

    schedule: Ref | None
    verdict_sets: list[Ref]
    rounds: int
    safe: Ref | None
    accepted: bool
    signed: bool
    closures: list[FootingClosure]
    safe_status: str | None = None
    safe_reason: str | None = None
    safe_warnings: list[str] = Field(default_factory=list)


class FootingCases(_Model):
    """The engineer's answer of step 6: the case lists and the early triple L, h, s (Q34)."""

    service_cases: list[str]
    factored_cases: list[str]
    L: Quantity
    h: Quantity
    s: Quantity


_OK = (VerdictStatus.PASS, VerdictStatus.NOT_APPLICABLE)
"""Verdicts that need no exception item on the sign-off preview."""


async def _payload(ctx: Any, ref: Ref, pointer: str = "") -> Any:
    """The decoded payload of a stored result."""
    return (await ctx.read(ref, pointer)).data


def _summary_ref(value: object) -> Ref:
    """A summary reference as a `Ref`."""
    return Ref.model_validate({"$ref": value})


async def _seismic_out_of_scope(ctx: Any) -> bool:
    """Whether the basis seismic scope stops the run before any sizing (spec 0010 4.8 step 4)."""
    category = ctx.basis.choice("seismic.design_category", SeismicCategory)
    if category in (SeismicCategory.D, SeismicCategory.E, SeismicCategory.F):
        return True
    return ctx.basis.choice("seismic.special_system", SpecialSystem) is SpecialSystem.YES


async def _verdict_sets(ctx: Any, refs: list[Ref]) -> list[tuple[Ref, list[Any]]]:
    """Each verdict set with its verdicts, in block order."""
    return [(ref, await _payload(ctx, ref, "/verdicts")) for ref in refs]


@workflow(
    name="isolated_footing_design",
    version=3,
    description="Design isolated footings under the columns of an analysed ETABS model: size, check, decide, schedule.",
    min_server_builds={"etabs_mcp": ETABS_BUILD, "safe_mcp": SAFE_BUILD},
    basis_fields=BASIS_FIELDS,
    copy_on_open=True,
)
async def isolated_footing_design(ctx: Any, inp: FootingInput) -> FootingOutput:
    """Steps 1 to 13, the engineer review and the sign-off (spec 0010 4.8)."""
    if inp.model.suffix.lower() != ".edb":
        raise NotImplementedGap("a SAFE model as the primary input is not implemented", evidence=("FG-2",))
    model = inp.model.name
    guard = await ctx.tool("etabs_get_analysis_status", {"model": model})
    if not (await _payload(ctx, guard.ref))["value"]["data"]["has_results"]:
        await ctx.escalate("not_analysed", ())
    if await _seismic_out_of_scope(ctx):
        await ctx.escalate("seismic_out_of_scope", ())
    state = await ctx.tool("etabs_read_model_state", {"model": model})
    parts = {key: _summary_ref(value) for key, value in state.summary.items()}
    loads = await _payload(ctx, parts["loads"])
    reactions = await ctx.tool(
        "etabs_get_joint_reactions",
        {
            "model": model,
            "cases": [row["name"] for row in loads["patterns"]],
            "combos": [row["name"] for row in loads["combinations"]],
        },
    )
    subjects = await ctx.calc(
        "harness.footing_subjects",
        {
            "placements": parts["frames"],
            "sections": parts["sections"],
            "reactions": reactions.ref,
            "basis": ctx.basis.record_ref(),
        },
    )
    known = {row["case"]["case"] for row in await _payload(ctx, reactions.ref, "/rows")}
    async for _ in ctx.attempts(ctx.basis.count("attempts.cases")):
        asked = await ctx.ask(FootingCases, title="Footing cases and early dimensions")
        given = asked.answer
        if all(case in known for case in (*given.service_cases, *given.factored_cases)):
            break
    pack = str(ctx.basis.choice("design.code_pack", CodePack))
    out = await ctx.block(
        design_isolated_footing,
        DesignIsolatedFootingInput(
            subjects=subjects.ref,
            reactions=reactions.ref,
            service_cases=asked.ref,
            factored_cases=asked.ref,
            check_ids={base: f"{pack}:{base}" for base in CHECK_BASE_IDS},
            engineer_plan=asked.field_ref("L"),
            engineer_depth=asked.field_ref("h"),
            engineer_spacing=asked.field_ref("s"),
        ),
    )
    schedule = None
    if out.design is not None and out.status is not None:
        ids = [row["id"] for row in await _payload(ctx, out.design, "/footings")]
        if ids:
            filtered = await ctx.calc(
                "harness.footing_rows_subjects", {"base": subjects.ref, "extra": subjects.ref, "ids": ids}
            )
            sets = await _verdict_sets(ctx, list(out.verdict_sets))
            scheduled = await ctx.calc(
                "harness.footing_schedule",
                {
                    "subjects": filtered.ref,
                    "design": out.design,
                    "status": out.status,
                    "closures": [
                        {"id": closure.id, "reason": closure.reason}
                        for closure in out.closures
                        if closure.id in ids and closure.reason is not None
                    ],
                    "verdict_sets": [
                        {"id": verdict["subject"]["id"], "result": ref.ref}
                        for ref, verdicts in sets
                        for verdict in verdicts
                        if verdict["subject"]["id"] in ids
                    ],
                    "decisions": [
                        {"id": decision.id, "decision": str(decision.choice)}
                        for decision in out.decisions
                        if decision.id in ids
                    ],
                    "basis": ctx.basis.record_ref(),
                },
            )
            schedule = scheduled.ref
    safe_ref = None
    safe_status: str | None = None
    safe_reason: str | None = None
    safe_warnings: list[str] = []
    if ctx.basis.choice("safe.cross_check", SafeCrossCheck) is SafeCrossCheck.LOADS_AND_ANALYSIS and (
        inp.safe_model is not None
    ):
        safe_out = await ctx.block(
            footing_safe_cross_check,
            FootingSafeInput(
                model=inp.safe_model.name,
                subjects=subjects.ref,
                reactions=reactions.ref,
                etabs_load_set=parts["loads"],
                service_cases=asked.field_ref("service_cases"),
                factored_cases=asked.field_ref("factored_cases"),
            ),
        )
        safe_ref = safe_out.equilibrium
        safe_status = safe_out.status
        safe_reason = safe_out.reason
        safe_warnings = list(safe_out.warnings)
    counts: dict[str, list[str]] = {}
    for closure in out.closures:
        counts.setdefault(closure.status, []).append(closure.id)
    review = await ctx.decide(
        "footing_review",
        FootingReviewAction,
        FootingReviewState(
            counts=tuple(f"{status} {len(footings)}" for status, footings in sorted(counts.items())),
            refs=(schedule,) if schedule is not None else (),
        ),
        (),
        REVIEW_POLICY,
    )
    if review.choice is FootingReviewAction.REJECT:
        return FootingOutput(
            schedule=schedule,
            verdict_sets=list(out.verdict_sets),
            rounds=out.rounds,
            safe=safe_ref,
            accepted=False,
            signed=False,
            closures=list(out.closures),
            safe_status=safe_status,
            safe_reason=safe_reason,
            safe_warnings=safe_warnings,
        )
    items: list[PreviewItem] = []
    for label, ref in (("Footing schedule", schedule), ("Footing design", out.design), ("Footing status", out.status)):
        if ref is not None:
            items.append(PreviewItem(id=f"out_{len(items)}", label=label, refs=(ref,)))
    found: list[str] = []
    for _, verdicts in await _verdict_sets(ctx, list(out.verdict_sets)):
        for verdict in verdicts:
            if VerdictStatus(verdict["status"]) in _OK:
                continue
            found.append(str(verdict["status"]))
            subject = verdict["subject"]
            items.append(
                PreviewItem(
                    id=f"exc_{len(found)}",
                    label=f"{subject['kind']} {subject['id']} {verdict['check_id']} {verdict['status']}",
                    refs=(),
                )
            )
    approval = await ctx.approve(
        "Sign off the footing design", Preview(items=tuple(items), diff_ref=None, models=()), kind=ApprovalKind.SIGN_OFF
    )
    return FootingOutput(
        schedule=schedule,
        verdict_sets=list(out.verdict_sets),
        rounds=out.rounds,
        safe=safe_ref,
        accepted=True,
        signed=approval.approved,
        closures=list(out.closures),
        safe_status=safe_status,
        safe_reason=safe_reason,
        safe_warnings=safe_warnings,
    )
