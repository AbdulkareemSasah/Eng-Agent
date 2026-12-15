"""ETABS edit kinds: canonical argument models and host-argument builders (plan 0016 T5; spec 0016 §4.6).

Units: canonical in (`thickness_mm`, `w_kN_m`, `q_kPa`, ...); the server documents the same boundary
units (the `kN_m_C` token), so values pass through unchanged, never converted by hand. The `model`
key never goes to the host; neither do `op_id`, `dry_run` or `confirm` (the port adds those).
Errors: `ContractError` `INVALID_ARGUMENT` for an item with neither a name nor a label reference, or
with both; a direction or shape the server does not serve is passed through and the server's
`NOT_SUPPORTED_BY_VERSION` is never retried or re-expressed (AC13).
"""

# Canonical field names stay lowercase (N815; the task allows no new noqa): the builders map
# them to the server's documented unit-suffixed wire names (e_mpa to `e_MPa`, w1_kn_m to `w1_kN_m).

from collections.abc import Callable
from typing import Literal

from eng_contract.errors import ContractError, ErrorCode
from eng_contract.kinds.model import CombinationItem, CombinationType, LoadDirection, MaterialType, PatternType
from eng_contract.params import ParamModel, eng_param
from eng_contract.quantity import Quantity
from pydantic import Field, JsonValue

from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._toolport import Binding, Builder

__all__ = ["EDIT_BUILDERS", "EDIT_MODELS"]

_BOUNDS_SOURCE = "spec 0016 section 5: the bound of the canonical quantity"
_ANGLE_SOURCE = "spec 0016 section 5: a local-axis angle is within a full turn"

_PATTERN = {  # contract pattern type to the server's full pattern-type enum (spec 0016 section 4.6)
    PatternType.DEAD: "dead",
    PatternType.SUPERIMPOSED_DEAD: "super_dead",
    PatternType.LIVE: "live",
    PatternType.ROOF_LIVE: "roof_live",
    PatternType.WIND: "wind",
    PatternType.SEISMIC: "seismic",
    PatternType.SNOW: "snow",
    PatternType.OTHER: "other",
}
_COMBO = {  # contract combination type to the server's full combination-type enum
    CombinationType.LINEAR_ADD: "linear_add",
    CombinationType.ENVELOPE: "envelope",
    CombinationType.ABSOLUTE_ADD: "absolute_add",
    CombinationType.SRSS: "srss",
    CombinationType.RANGE: "range_add",
}
_MATERIAL = {  # contract material type to the server's type name (Tendon/Aluminum/ColdFormed stay server-side)
    MaterialType.CONCRETE: "Concrete",
    MaterialType.STEEL: "Steel",
    MaterialType.REBAR: "Rebar",
    MaterialType.OTHER: "Other",
}


class LabelRef(ParamModel):
    """An explicit `{label, story}` reference to a host object."""

    label: str = Field(min_length=1)
    story: str = Field(min_length=1)


class _Placed(ParamModel):
    """An object addressed by name or by label reference, never neither and never both."""

    model: str
    name: str | None = None
    label_ref: LabelRef | None = None


class _Named(ParamModel):
    """A definition addressed by name."""

    model: str
    name: str


def _qty(value: Quantity | float | None) -> float | None:
    """A canonical quantity as a plain float; `None` stays `None` (units already match the wire)."""
    if value is None:
        return None
    return float(value.value) if isinstance(value, Quantity) else float(value)


def _target(model: _Placed, tool: str) -> dict[str, JsonValue]:
    """The host identity of `model`: its name or its label reference."""
    if model.name is not None and model.label_ref is not None:
        raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} takes a name or a label_ref, not both", field="name")
    if model.label_ref is not None:
        return {"label_ref": {"label": model.label_ref.label, "story": model.label_ref.story}}
    if model.name is not None:
        return {"name": model.name}
    raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} takes a name or a label_ref", field="name")


def _kept(item: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """`item` without the unset (`None`) fields; the server merges what is sent (§11.3 field-merge rule)."""
    return {key: value for key, value in item.items() if value is not None}


class DefineFrameSectionsArgs(_Named):
    """`etabs_define_frame_sections`: rectangular or circular (other shapes stay `NOT_SUPPORTED_BY_VERSION`)."""

    shape: str = Field(min_length=1)
    material: str = Field(min_length=1)
    b_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    d_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    diameter_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    wall_thickness_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    tf_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    tf_bot_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    tw_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    b_bot_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    fillet_radius_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)


class DefineAreaSectionsArgs(_Named):
    """`etabs_define_area_sections`: slab or wall (deck and ribbed geometry stay `NOT_SUPPORTED_BY_VERSION`)."""

    section_kind: str = Field(min_length=1)
    material: str = Field(min_length=1)
    thickness_mm: float = eng_param(
        unit="mm", gt=0, bounds_source=_BOUNDS_SOURCE, ref_capable=True, engineering_quantity=True
    )
    shell_type: str | None = None
    slab_type: str | None = None
    wall_type: str | None = None
    one_way_load: bool | None = None


class DefineMaterialsArgs(_Named):
    """`etabs_define_materials`: the server enforces the per-type design values (N-1).

    Every value the server requires explicitly per material type is carried here (and only
    sent when set): concrete needs `fc_mpa`, `is_lightweight`, `fcs_factor_ratio` (the wire
    `fcs_factor`), the curve types
    and strains and `friction_angle_deg`; steel and rebar need `fy_mpa`, `fu_mpa`, the expected
    strengths and their curve strains; every type needs `thermal_expansion`. The server refuses
    a missing one by name and never invents it, so the presets stay the caller's to supply.
    `thermal_expansion` is per degC on the wire and declares no unit: the platform has no
    per-degree quantity kind, so a bare reference cannot carry (or be checked against) one.
    """

    material_type: MaterialType
    e_mpa: float = eng_param(unit="MPa", ref_capable=True, engineering_quantity=True)
    poisson_ratio: float = eng_param(unit="1", ref_capable=True, engineering_quantity=True)
    unit_weight_kn_m3: float = eng_param(unit="kN/m3", ref_capable=True, engineering_quantity=True)
    thermal_expansion: float | None = eng_param(default=None, ref_capable=True, engineering_quantity=True)
    fy_mpa: float | None = eng_param(default=None, unit="MPa", ref_capable=True, engineering_quantity=True)
    fu_mpa: float | None = eng_param(default=None, unit="MPa", ref_capable=True, engineering_quantity=True)
    efy_mpa: float | None = eng_param(default=None, unit="MPa", ref_capable=True, engineering_quantity=True)
    efu_mpa: float | None = eng_param(default=None, unit="MPa", ref_capable=True, engineering_quantity=True)
    fc_mpa: float | None = eng_param(default=None, unit="MPa", ref_capable=True, engineering_quantity=True)
    is_lightweight: bool | None = None
    fcs_factor_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    ss_type: str | None = None
    sshys_type: str | None = None
    strain_at_fc_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    strain_ultimate_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    strain_hardening_ratio: float | None = eng_param(
        default=None, unit="1", ref_capable=True, engineering_quantity=True
    )
    strain_at_max_stress_ratio: float | None = eng_param(
        default=None, unit="1", ref_capable=True, engineering_quantity=True
    )
    strain_rupture_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    friction_angle_deg: float | None = eng_param(default=None, unit="deg", ref_capable=True, engineering_quantity=True)
    use_caltrans_ss_defaults: bool | None = None


class DefineFrameSectionReinforcementArgs(ParamModel):
    """`etabs_define_frame_section_reinforcement`: only the sent fields merge (§11.3 field-merge rule)."""

    model: str
    section_name: str
    design_type: Literal["beam", "column"]
    bar_size_long: str | None = None
    bar_size_corn: str | None = None
    bar_size_conf: str | None = None
    cover_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    top_cover_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    bot_cover_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    spacing_conf_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    top_i_area_mm2: float | None = eng_param(default=None, unit="mm2", ref_capable=True, engineering_quantity=True)
    top_j_area_mm2: float | None = eng_param(default=None, unit="mm2", ref_capable=True, engineering_quantity=True)
    bot_i_area_mm2: float | None = eng_param(default=None, unit="mm2", ref_capable=True, engineering_quantity=True)
    bot_j_area_mm2: float | None = eng_param(default=None, unit="mm2", ref_capable=True, engineering_quantity=True)
    reinf_config: str | None = None
    is_spiral: bool | None = None
    is_designed: bool | None = None
    rebar_mat_long: str | None = None
    rebar_mat_conf: str | None = None
    num_bars_2dir: int | None = Field(default=None, ge=0)
    num_bars_3dir: int | None = Field(default=None, ge=0)
    num_bars_circ: int | None = Field(default=None, ge=0)


class DefineLoadPatternsArgs(_Named):
    """`etabs_define_load_patterns`: create or update (full-row writes, OQ-G8)."""

    pattern_type: PatternType
    self_weight_ratio: float = eng_param(unit="1", ref_capable=True, engineering_quantity=True)
    add_analysis_case: bool | None = None


class DefineLoadCombinationsArgs(_Named):
    """`etabs_define_load_combinations`: replace is not atomic (§4.6 reconciliation)."""

    combo_type: CombinationType
    items: list[CombinationItem] = Field(min_length=1)
    replace: bool = True


class DefineAutoSeismicArgs(_Named):
    """`etabs_define_auto_seismic`: full-row writes; unset fields take the server's documented defaults."""

    code: str | None = None
    bot_story: str | None = None
    top_story: str | None = None
    ecc_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    ie: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    cd: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    k_exp: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)


class DefineAutoWindArgs(_Named):
    """`etabs_define_auto_wind`: full-row writes; unset fields take the server's documented defaults."""

    code: str | None = None
    bot_story: str | None = None
    top_story: str | None = None
    exposure: str | None = None
    angle_deg: float | None = eng_param(
        default=None,
        unit="deg",
        ge=-360,
        le=360,
        bounds_source=_ANGLE_SOURCE,
        ref_capable=True,
        engineering_quantity=True,
    )


class MassSourcePatternItem(ParamModel):
    """One mass-source pattern multiplier."""

    pattern: str
    multiplier: float


class DefineMassSourceArgs(_Named):
    """`etabs_define_mass_source`."""

    is_default: bool | None = None
    include_lateral: bool | None = None
    include_vertical: bool | None = None
    lump_at_stories: bool | None = None
    load_patterns: list[MassSourcePatternItem] | None = None


class AssignFrameSectionsArgs(_Placed):
    """`etabs_assign_frame_sections` (the section is checked against the state first)."""

    section: str


class AssignAreaSectionsArgs(_Placed):
    """`etabs_assign_area_sections`."""

    section: str


class AssignFrameLoadsArgs(_Placed):
    """`etabs_assign_frame_loads`: distributed or point with an explicit direction (H-G2 is closed)."""

    load_pattern: str
    kind: Literal["distributed", "point"] = "distributed"
    load_type: Literal["force", "moment"] = "force"
    direction: LoadDirection = LoadDirection.GRAVITY
    distance_mode: Literal["relative", "absolute"] = "relative"
    dist1_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    dist2_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    dist1_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    dist2_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    w1_kn_m: float | None = eng_param(default=None, unit="kN/m", ref_capable=True, engineering_quantity=True)
    w2_kn_m: float | None = eng_param(default=None, unit="kN/m", ref_capable=True, engineering_quantity=True)
    p_kn: float | None = eng_param(default=None, unit="kN", ref_capable=True, engineering_quantity=True)
    m_knm: float | None = eng_param(default=None, unit="kN.m", ref_capable=True, engineering_quantity=True)
    csys: str | None = None
    replace: bool = True


class AssignAreaLoadsArgs(_Placed):
    """`etabs_assign_area_loads` (default gravity, the documented API code 10)."""

    load_pattern: str
    q_kpa: float = eng_param(unit="kPa", ref_capable=True, engineering_quantity=True)
    direction: LoadDirection = LoadDirection.GRAVITY
    csys: str | None = None
    replace: bool = True


class AssignJointLoadsArgs(_Placed):
    """`etabs_assign_joint_loads` (forces in `_kN`, moments in `_kNm`)."""

    load_pattern: str
    fx_kn: float | None = eng_param(default=None, unit="kN", ref_capable=True, engineering_quantity=True)
    fy_kn: float | None = eng_param(default=None, unit="kN", ref_capable=True, engineering_quantity=True)
    fz_kn: float | None = eng_param(default=None, unit="kN", ref_capable=True, engineering_quantity=True)
    mx_knm: float | None = eng_param(default=None, unit="kN.m", ref_capable=True, engineering_quantity=True)
    my_knm: float | None = eng_param(default=None, unit="kN.m", ref_capable=True, engineering_quantity=True)
    mz_knm: float | None = eng_param(default=None, unit="kN.m", ref_capable=True, engineering_quantity=True)
    csys: str | None = None
    replace: bool = True


class AssignRestraintsArgs(_Placed):
    """`etabs_assign_restraints`: a preset or six booleans (the server prefers the values when both are sent)."""

    preset: Literal["fixed", "pinned", "roller", "free"] | None = None
    values: list[bool] | None = Field(default=None, min_length=6, max_length=6)


class AssignFrameLocalAxesArgs(_Placed):
    """`etabs_assign_frame_local_axes`."""

    angle_deg: float = eng_param(
        unit="deg", ge=-360, le=360, bounds_source=_ANGLE_SOURCE, ref_capable=True, engineering_quantity=True
    )


class AssignFrameEndOffsetsArgs(_Placed):
    """`etabs_assign_frame_end_offsets` (`auto_offset` is always explicit)."""

    auto_offset: bool
    length1_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    length2_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    rz: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)


class AssignFrameReleasesArgs(_Placed):
    """`etabs_assign_frame_releases`: six release booleans at each end."""

    releases_i: list[bool] = Field(min_length=6, max_length=6)
    releases_j: list[bool] = Field(min_length=6, max_length=6)
    start_value: list[float] | None = Field(default=None, min_length=6, max_length=6)
    end_value: list[float] | None = Field(default=None, min_length=6, max_length=6)


class AssignFrameInsertionPointsArgs(_Placed):
    """`etabs_assign_frame_insertion_points`."""

    cardinal_point: int = Field(ge=1, le=11)
    csys: str | None = None
    mirror2: bool | None = None
    offset1_mm: list[float] | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    offset2_mm: list[float] | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    stiff_transform: bool | None = None


class AssignAreaInsertionPointsArgs(_Placed):
    """`etabs_assign_area_insertion_points`."""

    cardinal_point: str | None = None
    coord_sys: str | None = None
    offset1_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    offset2_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    offset3_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    transform: bool | None = None


class AssignFrameModifiersArgs(_Placed):
    """`etabs_assign_frame_modifiers`: eight stiffness/mass/weight modifiers."""

    area_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    shear2_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    shear3_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    torsion_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    i22_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    i33_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    mass_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    weight_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)


class AssignAreaModifiersArgs(_Placed):
    """`etabs_assign_area_modifiers`: ten stiffness/mass/weight modifiers."""

    f11_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    f12_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    f22_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    m11_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    m12_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    m22_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    v13_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    v23_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    mass_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)
    weight_ratio: float | None = eng_param(default=None, unit="1", ref_capable=True, engineering_quantity=True)


class AssignDiaphragmsArgs(_Placed):
    """`etabs_assign_diaphragms`."""

    object_type: Literal["point", "area"]
    diaphragm: str


class AssignGroupsArgs(_Placed):
    """`etabs_assign_groups`."""

    object_type: Literal["point", "frame", "area", "link"]
    group: str
    remove: bool = False


class AssignPierLabelsArgs(_Placed):
    """`etabs_assign_pier_labels`."""

    object_type: Literal["area", "frame"] = "area"
    pier: str


class AssignSpandrelLabelsArgs(_Placed):
    """`etabs_assign_spandrel_labels`."""

    object_type: Literal["area", "frame"] = "area"
    spandrel: str


class MoveObjectsArgs(_Placed):
    """`etabs_move_objects`; an area move deletes and re-adds, then re-assigns springs (declared by the tool)."""

    object_type: Literal["point", "frame", "area"]
    dx_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    dy_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)
    dz_mm: float | None = eng_param(default=None, unit="mm", ref_capable=True, engineering_quantity=True)


class DeleteObjectsArgs(_Placed):
    """`etabs_delete_objects` (`confirm: true`, action `delete`)."""

    object_type: Literal["point", "frame", "area", "link", "tendon"]


class DeleteDefinitionsArgs(_Named):
    """`etabs_delete_definitions` (`confirm: true`, action `delete`)."""

    kind: Literal[
        "material",
        "frame_section",
        "area_section",
        "tendon_section",
        "link_property",
        "spring_property",
        "load_pattern",
        "load_case",
        "load_combination",
        "response_spectrum",
        "diaphragm",
        "group",
        "pier_label",
        "spandrel_label",
    ]


class DeleteLoadsArgs(_Placed):
    """`etabs_delete_loads` (`confirm: true`, action `delete`)."""

    object_type: Literal["point", "frame", "area", "tendon"]
    load_pattern: str
    load_kind: Literal["all", "force", "distributed", "point", "uniform"] = "all"


_Args = dict[str, JsonValue]


def _builder[M: ParamModel](cls: type[M], build: Callable[[M, Binding], _Args]) -> Builder:
    def run(model: ParamModel, descriptor: ToolDescriptor, binding: Binding) -> _Args:
        if not isinstance(model, cls):
            raise TypeError(f"{descriptor.name} builds from {cls.__name__}, not {type(model).__name__}")
        return build(model, binding)

    return run


def _pattern(model: DefineLoadPatternsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    "name": model.name,
                    "pattern_type": _PATTERN[model.pattern_type],
                    "self_weight_ratio": _qty(model.self_weight_ratio),
                    "add_analysis_case": model.add_analysis_case,
                }
            )
        ]
    }


def _combo(model: DefineLoadCombinationsArgs) -> _Args:
    parts: list[JsonValue] = [
        {
            "name": item.case.case,
            "factor": item.scale_ratio,
            "kind": "combo" if item.case.case_type.value == "load_combination" else "case",
        }
        for item in model.items
    ]
    return {
        "items": [
            {
                "name": model.name,
                "combo_type": _COMBO[model.combo_type],
                "replace": model.replace,
                "components": parts,
            }
        ]
    }


def _material(model: DefineMaterialsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    "name": model.name,
                    "material_type": _MATERIAL[model.material_type],
                    "e_MPa": _qty(model.e_mpa),
                    "poisson_ratio": _qty(model.poisson_ratio),
                    "unit_weight_kN_m3": _qty(model.unit_weight_kn_m3),
                    "thermal_expansion": _qty(model.thermal_expansion),
                    "fy_MPa": _qty(model.fy_mpa),
                    "fu_MPa": _qty(model.fu_mpa),
                    "efy_MPa": _qty(model.efy_mpa),
                    "efu_MPa": _qty(model.efu_mpa),
                    "fc_MPa": _qty(model.fc_mpa),
                    "is_lightweight": model.is_lightweight,
                    "fcs_factor": _qty(model.fcs_factor_ratio),
                    "ss_type": model.ss_type,
                    "sshys_type": model.sshys_type,
                    "strain_at_fc_ratio": _qty(model.strain_at_fc_ratio),
                    "strain_ultimate_ratio": _qty(model.strain_ultimate_ratio),
                    "strain_hardening_ratio": _qty(model.strain_hardening_ratio),
                    "strain_at_max_stress_ratio": _qty(model.strain_at_max_stress_ratio),
                    "strain_rupture_ratio": _qty(model.strain_rupture_ratio),
                    "friction_angle_deg": _qty(model.friction_angle_deg),
                    "use_caltrans_ss_defaults": model.use_caltrans_ss_defaults,
                }
            )
        ]
    }


def _frame_section(model: DefineFrameSectionsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    "name": model.name,
                    "shape": model.shape,
                    "material": model.material,
                    "b_mm": _qty(model.b_mm),
                    "d_mm": _qty(model.d_mm),
                    "diameter_mm": _qty(model.diameter_mm),
                    "wall_thickness_mm": _qty(model.wall_thickness_mm),
                    "tf_mm": _qty(model.tf_mm),
                    "tf_bot_mm": _qty(model.tf_bot_mm),
                    "tw_mm": _qty(model.tw_mm),
                    "b_bot_mm": _qty(model.b_bot_mm),
                    "fillet_radius_mm": _qty(model.fillet_radius_mm),
                }
            )
        ]
    }


def _area_section(model: DefineAreaSectionsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    "name": model.name,
                    "section_kind": model.section_kind,
                    "material": model.material,
                    "thickness_mm": _qty(model.thickness_mm),
                    "shell_type": model.shell_type,
                    "slab_type": model.slab_type,
                    "wall_type": model.wall_type,
                    "one_way_load": model.one_way_load,
                }
            )
        ]
    }


def _reinforcement(model: DefineFrameSectionReinforcementArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    "section_name": model.section_name,
                    "design_type": model.design_type,
                    "bar_size_long": model.bar_size_long,
                    "bar_size_corn": model.bar_size_corn,
                    "bar_size_conf": model.bar_size_conf,
                    "cover_mm": _qty(model.cover_mm),
                    "top_cover_mm": _qty(model.top_cover_mm),
                    "bot_cover_mm": _qty(model.bot_cover_mm),
                    "spacing_conf_mm": _qty(model.spacing_conf_mm),
                    "top_i_area_mm2": _qty(model.top_i_area_mm2),
                    "top_j_area_mm2": _qty(model.top_j_area_mm2),
                    "bot_i_area_mm2": _qty(model.bot_i_area_mm2),
                    "bot_j_area_mm2": _qty(model.bot_j_area_mm2),
                    "reinf_config": model.reinf_config,
                    "is_spiral": model.is_spiral,
                    "is_designed": model.is_designed,
                    "rebar_mat_long": model.rebar_mat_long,
                    "rebar_mat_conf": model.rebar_mat_conf,
                    "num_bars_2dir": model.num_bars_2dir,
                    "num_bars_3dir": model.num_bars_3dir,
                    "num_bars_circ": model.num_bars_circ,
                }
            )
        ]
    }


def _seismic(model: DefineAutoSeismicArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    "name": model.name,
                    "code": model.code,
                    "bot_story": model.bot_story,
                    "top_story": model.top_story,
                    "ecc_ratio": _qty(model.ecc_ratio),
                    "ie": _qty(model.ie),
                    "cd": _qty(model.cd),
                    "k_exp": _qty(model.k_exp),
                }
            )
        ]
    }


def _wind(model: DefineAutoWindArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    "name": model.name,
                    "code": model.code,
                    "bot_story": model.bot_story,
                    "top_story": model.top_story,
                    "exposure": model.exposure,
                    "angle_deg": _qty(model.angle_deg),
                }
            )
        ]
    }


def _mass_source(model: DefineMassSourceArgs) -> _Args:
    patterns: list[JsonValue] | None = (
        None
        if model.load_patterns is None
        else [{"pattern": item.pattern, "multiplier": item.multiplier} for item in model.load_patterns]
    )
    return {
        "items": [
            _kept(
                {
                    "name": model.name,
                    "is_default": model.is_default,
                    "include_lateral": model.include_lateral,
                    "include_vertical": model.include_vertical,
                    "lump_at_stories": model.lump_at_stories,
                    "load_patterns": patterns,
                }
            )
        ]
    }


def _section_assign(model: AssignFrameSectionsArgs | AssignAreaSectionsArgs, binding: Binding) -> _Args:
    return {"items": [{**_target(model, "assign"), "section": model.section}]}


def _frame_load(model: AssignFrameLoadsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_frame_loads"),
                    "load_pattern": model.load_pattern,
                    "kind": model.kind,
                    "load_type": model.load_type,
                    "direction": model.direction.value,
                    "distance_mode": model.distance_mode,
                    "dist1_ratio": _qty(model.dist1_ratio),
                    "dist2_ratio": _qty(model.dist2_ratio),
                    "dist1_mm": _qty(model.dist1_mm),
                    "dist2_mm": _qty(model.dist2_mm),
                    "w1_kN_m": _qty(model.w1_kn_m),
                    "w2_kN_m": _qty(model.w2_kn_m),
                    "p_kN": _qty(model.p_kn),
                    "m_kNm": _qty(model.m_knm),
                    "csys": model.csys,
                    "replace": model.replace,
                }
            )
        ]
    }


def _area_load(model: AssignAreaLoadsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_area_loads"),
                    "load_pattern": model.load_pattern,
                    "q_kPa": _qty(model.q_kpa),
                    "direction": model.direction.value,
                    "csys": model.csys,
                    "replace": model.replace,
                }
            )
        ]
    }


def _joint_load(model: AssignJointLoadsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_joint_loads"),
                    "load_pattern": model.load_pattern,
                    "fx_kN": _qty(model.fx_kn),
                    "fy_kN": _qty(model.fy_kn),
                    "fz_kN": _qty(model.fz_kn),
                    "mx_kNm": _qty(model.mx_knm),
                    "my_kNm": _qty(model.my_knm),
                    "mz_kNm": _qty(model.mz_knm),
                    "csys": model.csys,
                    "replace": model.replace,
                }
            )
        ]
    }


def _restraints(model: AssignRestraintsArgs) -> _Args:
    values: list[JsonValue] | None = None if model.values is None else [bool(value) for value in model.values]
    return {"items": [_kept({**_target(model, "etabs_assign_restraints"), "preset": model.preset, "values": values})]}


def _axes(model: AssignFrameLocalAxesArgs) -> _Args:
    return {"items": [{**_target(model, "etabs_assign_frame_local_axes"), "angle_deg": _qty(model.angle_deg)}]}


def _offsets(model: AssignFrameEndOffsetsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_frame_end_offsets"),
                    "auto_offset": model.auto_offset,
                    "length1_mm": _qty(model.length1_mm),
                    "length2_mm": _qty(model.length2_mm),
                    "rz": _qty(model.rz),
                }
            )
        ]
    }


def _releases(model: AssignFrameReleasesArgs) -> _Args:
    start: list[JsonValue] | None = None if model.start_value is None else [float(value) for value in model.start_value]
    end: list[JsonValue] | None = None if model.end_value is None else [float(value) for value in model.end_value]
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_frame_releases"),
                    "releases_i": [bool(value) for value in model.releases_i],
                    "releases_j": [bool(value) for value in model.releases_j],
                    "start_value": start,
                    "end_value": end,
                }
            )
        ]
    }


def _frame_insertion(model: AssignFrameInsertionPointsArgs) -> _Args:
    offset1: list[JsonValue] | None = None if model.offset1_mm is None else [float(value) for value in model.offset1_mm]
    offset2: list[JsonValue] | None = None if model.offset2_mm is None else [float(value) for value in model.offset2_mm]
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_frame_insertion_points"),
                    "cardinal_point": model.cardinal_point,
                    "csys": model.csys,
                    "mirror2": model.mirror2,
                    "offset1_mm": offset1,
                    "offset2_mm": offset2,
                    "stiff_transform": model.stiff_transform,
                }
            )
        ]
    }


def _area_insertion(model: AssignAreaInsertionPointsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_area_insertion_points"),
                    "cardinal_point": model.cardinal_point,
                    "coord_sys": model.coord_sys,
                    "offset1_mm": _qty(model.offset1_mm),
                    "offset2_mm": _qty(model.offset2_mm),
                    "offset3_mm": _qty(model.offset3_mm),
                    "transform": model.transform,
                }
            )
        ]
    }


def _frame_modifiers(model: AssignFrameModifiersArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_frame_modifiers"),
                    "area_ratio": _qty(model.area_ratio),
                    "shear2_ratio": _qty(model.shear2_ratio),
                    "shear3_ratio": _qty(model.shear3_ratio),
                    "torsion_ratio": _qty(model.torsion_ratio),
                    "i22_ratio": _qty(model.i22_ratio),
                    "i33_ratio": _qty(model.i33_ratio),
                    "mass_ratio": _qty(model.mass_ratio),
                    "weight_ratio": _qty(model.weight_ratio),
                }
            )
        ]
    }


def _area_modifiers(model: AssignAreaModifiersArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_assign_area_modifiers"),
                    "f11_ratio": _qty(model.f11_ratio),
                    "f12_ratio": _qty(model.f12_ratio),
                    "f22_ratio": _qty(model.f22_ratio),
                    "m11_ratio": _qty(model.m11_ratio),
                    "m12_ratio": _qty(model.m12_ratio),
                    "m22_ratio": _qty(model.m22_ratio),
                    "v13_ratio": _qty(model.v13_ratio),
                    "v23_ratio": _qty(model.v23_ratio),
                    "mass_ratio": _qty(model.mass_ratio),
                    "weight_ratio": _qty(model.weight_ratio),
                }
            )
        ]
    }


def _diaphragms(model: AssignDiaphragmsArgs) -> _Args:
    return {
        "items": [
            {
                **_target(model, "etabs_assign_diaphragms"),
                "object_type": model.object_type,
                "diaphragm": model.diaphragm,
            }
        ]
    }


def _groups(model: AssignGroupsArgs) -> _Args:
    return {
        "items": [
            {
                **_target(model, "etabs_assign_groups"),
                "object_type": model.object_type,
                "group": model.group,
                "remove": model.remove,
            }
        ]
    }


def _pier(model: AssignPierLabelsArgs) -> _Args:
    return {
        "items": [{**_target(model, "etabs_assign_pier_labels"), "object_type": model.object_type, "pier": model.pier}]
    }


def _spandrel(model: AssignSpandrelLabelsArgs) -> _Args:
    return {
        "items": [
            {
                **_target(model, "etabs_assign_spandrel_labels"),
                "object_type": model.object_type,
                "spandrel": model.spandrel,
            }
        ]
    }


def _move(model: MoveObjectsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_move_objects"),
                    "object_type": model.object_type,
                    "dx_mm": _qty(model.dx_mm),
                    "dy_mm": _qty(model.dy_mm),
                    "dz_mm": _qty(model.dz_mm),
                }
            )
        ]
    }


def _delete_objects(model: DeleteObjectsArgs) -> _Args:
    return {"items": [{**_target(model, "etabs_delete_objects"), "object_type": model.object_type}]}


def _delete_definitions(model: DeleteDefinitionsArgs) -> _Args:
    return {"items": [{"kind": model.kind, "name": model.name}]}


def _delete_loads(model: DeleteLoadsArgs) -> _Args:
    return {
        "items": [
            _kept(
                {
                    **_target(model, "etabs_delete_loads"),
                    "object_type": model.object_type,
                    "load_pattern": model.load_pattern,
                    "load_kind": model.load_kind,
                }
            )
        ]
    }


EDIT_MODELS: dict[str, type[ParamModel]] = {
    model.__name__: model
    for model in (
        DefineFrameSectionsArgs, DefineAreaSectionsArgs, DefineMaterialsArgs,
        DefineFrameSectionReinforcementArgs, DefineLoadPatternsArgs, DefineLoadCombinationsArgs,
        DefineAutoSeismicArgs, DefineAutoWindArgs, DefineMassSourceArgs, AssignFrameSectionsArgs,
        AssignAreaSectionsArgs, AssignFrameLoadsArgs, AssignAreaLoadsArgs, AssignJointLoadsArgs,
        AssignRestraintsArgs, AssignFrameLocalAxesArgs, AssignFrameEndOffsetsArgs, AssignFrameReleasesArgs,
        AssignFrameInsertionPointsArgs, AssignAreaInsertionPointsArgs, AssignFrameModifiersArgs,
        AssignAreaModifiersArgs, AssignDiaphragmsArgs, AssignGroupsArgs, AssignPierLabelsArgs,
        AssignSpandrelLabelsArgs, MoveObjectsArgs, DeleteObjectsArgs, DeleteDefinitionsArgs, DeleteLoadsArgs,
    )
}  # fmt: skip
EDIT_BUILDERS: dict[str, Builder] = {
    "etabs_define_frame_sections": _builder(DefineFrameSectionsArgs, lambda m, b: _frame_section(m)),
    "etabs_define_area_sections": _builder(DefineAreaSectionsArgs, lambda m, b: _area_section(m)),
    "etabs_define_materials": _builder(DefineMaterialsArgs, lambda m, b: _material(m)),
    "etabs_define_frame_section_reinforcement": _builder(
        DefineFrameSectionReinforcementArgs, lambda m, b: _reinforcement(m)
    ),
    "etabs_define_load_patterns": _builder(DefineLoadPatternsArgs, lambda m, b: _pattern(m)),
    "etabs_define_load_combinations": _builder(DefineLoadCombinationsArgs, lambda m, b: _combo(m)),
    "etabs_define_auto_seismic": _builder(DefineAutoSeismicArgs, lambda m, b: _seismic(m)),
    "etabs_define_auto_wind": _builder(DefineAutoWindArgs, lambda m, b: _wind(m)),
    "etabs_define_mass_source": _builder(DefineMassSourceArgs, lambda m, b: _mass_source(m)),
    "etabs_assign_frame_sections": _builder(AssignFrameSectionsArgs, _section_assign),
    "etabs_assign_area_sections": _builder(AssignAreaSectionsArgs, _section_assign),
    "etabs_assign_frame_loads": _builder(AssignFrameLoadsArgs, lambda m, b: _frame_load(m)),
    "etabs_assign_area_loads": _builder(AssignAreaLoadsArgs, lambda m, b: _area_load(m)),
    "etabs_assign_joint_loads": _builder(AssignJointLoadsArgs, lambda m, b: _joint_load(m)),
    "etabs_assign_restraints": _builder(AssignRestraintsArgs, lambda m, b: _restraints(m)),
    "etabs_assign_frame_local_axes": _builder(AssignFrameLocalAxesArgs, lambda m, b: _axes(m)),
    "etabs_assign_frame_end_offsets": _builder(AssignFrameEndOffsetsArgs, lambda m, b: _offsets(m)),
    "etabs_assign_frame_releases": _builder(AssignFrameReleasesArgs, lambda m, b: _releases(m)),
    "etabs_assign_frame_insertion_points": _builder(AssignFrameInsertionPointsArgs, lambda m, b: _frame_insertion(m)),
    "etabs_assign_area_insertion_points": _builder(AssignAreaInsertionPointsArgs, lambda m, b: _area_insertion(m)),
    "etabs_assign_frame_modifiers": _builder(AssignFrameModifiersArgs, lambda m, b: _frame_modifiers(m)),
    "etabs_assign_area_modifiers": _builder(AssignAreaModifiersArgs, lambda m, b: _area_modifiers(m)),
    "etabs_assign_diaphragms": _builder(AssignDiaphragmsArgs, lambda m, b: _diaphragms(m)),
    "etabs_assign_groups": _builder(AssignGroupsArgs, lambda m, b: _groups(m)),
    "etabs_assign_pier_labels": _builder(AssignPierLabelsArgs, lambda m, b: _pier(m)),
    "etabs_assign_spandrel_labels": _builder(AssignSpandrelLabelsArgs, lambda m, b: _spandrel(m)),
    "etabs_move_objects": _builder(MoveObjectsArgs, lambda m, b: _move(m)),
    "etabs_delete_objects": _builder(DeleteObjectsArgs, lambda m, b: _delete_objects(m)),
    "etabs_delete_definitions": _builder(DeleteDefinitionsArgs, lambda m, b: _delete_definitions(m)),
    "etabs_delete_loads": _builder(DeleteLoadsArgs, lambda m, b: _delete_loads(m)),
}
