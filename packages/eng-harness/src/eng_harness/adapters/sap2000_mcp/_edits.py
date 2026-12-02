"""SAP2000 batched edits with op_id, dry_run, typed read-back and server-side reconcile.

Plan 0018 T5; spec 0018 section 4.6, AC12, AC13, AC16. Every write runs `dry_run`
first with the journaled `op_id` and then applies with the same `op_id` (spec 0018
section 4.6); no call carries a `target` (the server binds its instance at startup).
The dry-run envelope is stored and referenced from the apply result's summary. A
dry_run failure sends nothing and ledgers nothing; a timed-out apply wedges the host
until `reconcile` stores the server's report (see `_reconcile`). Reconciliation of a
write the server never journaled is `not_applied`. `supports_reconcile` is true for
every edit tool. Units: canonical in, the server's own boundary units out (the two
match, so values pass through unchanged). Errors: `INVALID_ARGUMENT` for a tool
outside the edit set; `NOT_SUPPORTED_BY_VERSION` is never retried or re-expressed.
"""

from collections.abc import Callable, Mapping
from typing import Any, Literal, cast

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import Clock, IdSource, Timestamp
from eng_contract.kinds.model import CombinationType, LoadDirection, MaterialType, PatternType
from eng_contract.params import ParamModel, eng_param
from eng_contract.refs import Ref
from eng_contract.store import ResultStore
from pydantic import Field, JsonValue, model_validator

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.adapters._args import validate_call
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope, parse_reply
from eng_harness.adapters._errors import ErrorReply, HostHealth
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters._toolport import AdapterToolPort, Binding, Builder, Decision, HostCaller
from eng_harness.adapters.sap2000_mcp import sap2000_mcp_allowlist
from eng_harness.adapters.sap2000_mcp._errors import SapErrorMapper, parse_sap_error_reply
from eng_harness.adapters.sap2000_mcp._reconcile import SapReconciler
from eng_harness.errors import NotImplementedGap, ToolFailed
from eng_harness.ports import Reconciliation, ServerCheck
from eng_harness.servers import CallEffect, ServersConfig

__all__ = [
    "EDIT_BUILDERS",
    "EDIT_MODELS",
    "EDIT_TOOLS",
    "GAPS",
    "READBACK_GAPS",
    "SapToolPort",
    "preset_booleans",
    "tool_allowlist",
]

_PATTERN = {  # contract pattern type to the server's LoadPatternType (spec 0018 section 4.6)
    PatternType.DEAD: "dead",
    PatternType.SUPERIMPOSED_DEAD: "super_dead",
    PatternType.LIVE: "live",
    PatternType.ROOF_LIVE: "roof_live",
    PatternType.WIND: "wind",
    PatternType.SEISMIC: "quake",
    PatternType.SNOW: "snow",
    PatternType.OTHER: "other",
}
_COMBO = {  # contract combination type to the server's ComboType (spec 0018 section 4.6)
    CombinationType.LINEAR_ADD: "linear_add",
    CombinationType.ENVELOPE: "envelope",
    CombinationType.ABSOLUTE_ADD: "abs_add",
    CombinationType.SRSS: "srss",
    CombinationType.RANGE: "range_add",
}
_MATERIAL = {  # contract material type to the server's MaterialType (Tendon/Aluminum/ColdFormed stay server-side)
    MaterialType.CONCRETE: "concrete",
    MaterialType.STEEL: "steel",
    MaterialType.REBAR: "rebar",
    MaterialType.OTHER: "other",
}
_DIRECTION = {  # contract load direction to the server's direction name (spec 0018 section 4.6)
    LoadDirection.GRAVITY: "gravity",
    LoadDirection.GLOBAL_X: "x",
    LoadDirection.GLOBAL_Y: "y",
    LoadDirection.GLOBAL_Z: "z",
    LoadDirection.LOCAL_1: "local1",
    LoadDirection.LOCAL_2: "local2",
    LoadDirection.LOCAL_3: "local3",
}
PresetName = Literal["fixed", "pinned", "roller_z", "free"]
"""The server's closed restraint presets (the documented `RestraintPreset`)."""

_PRESETS: dict[str, tuple[bool, bool, bool, bool, bool, bool]] = {
    "fixed": (True, True, True, True, True, True),
    "pinned": (True, True, True, False, False, False),
    "roller_z": (False, False, True, False, False, False),
    "free": (False, False, False, False, False, False),
}
"""Preset name to six restraint booleans (the server's documented mapping)."""

FrameLoadKind = Literal["distributed", "point"]
"""Canonical frame-load family (the server names the kind with its distance mode)."""

FrameDistanceMode = Literal["relative", "absolute"]
"""Canonical frame-load positioning (the server names the kind with its family)."""

_FRAME_LOAD_KIND: dict[tuple[str, str], str] = {
    ("distributed", "relative"): "frame_distributed_relative",
    ("distributed", "absolute"): "frame_distributed_absolute",
    ("point", "relative"): "frame_point_relative",
    ("point", "absolute"): "frame_point_absolute",
}
"""Canonical (kind, distance mode) to the server's load-kind string."""

GAPS: dict[str, str] = {
    "mass_source_readback": ("mass-source definitions have no typed list reader, so the write cannot be read back"),
    "function_readback": ("function definitions have no typed list reader, so the write cannot be read back"),
}
"""Gap id to message (spec 0018 section 6: edits with no typed read-back)."""

READBACK_GAPS: dict[str, str] = {
    "sap_define_mass_source": "mass_source_readback",
    "sap_define_functions": "function_readback",
}
"""Edit tool to gap id (spec 0018 section 6); the write is refused before anything is sent."""

_DELETE_READBACK_GAPS: dict[str, str] = {
    "cable_section": "cable_section_readback",
    "tendon_section": "tendon_section_readback",
    "solid_property": "solid_property_readback",
    "link_property": "link_property_readback",
    "function": "function_readback",
    "mass_source": "mass_source_readback",
    "joint_pattern": "joint_pattern_readback",
    "generalized_displacement": "generalized_displacement_readback",
}
"""Deleted definition kind to gap id (no typed list reads the kind back)."""

GAPS.update(
    {
        gap_id: f"{kind} definitions have no typed list reader, so the delete cannot be read back"
        for kind, gap_id in _DELETE_READBACK_GAPS.items()
        if gap_id not in GAPS
    }
)


def preset_booleans(preset: str) -> tuple[bool, bool, bool, bool, bool, bool]:
    """The six restraint booleans of a preset name.

    Raises:
        ContractError: `INVALID_ARGUMENT` for a preset the server does not serve.
    """
    try:
        return _PRESETS[preset]
    except KeyError:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT, f"unknown restraint preset {preset!r}", field="preset"
        ) from None


class AddFrameItem(ParamModel):
    """One `sap_add_frames` item: by joints or by coordinates, never mixed."""

    name: str | None = None
    by: Literal["points", "coords"] = "points"
    point1: str | None = None
    point2: str | None = None
    start: list[float] | None = None
    end: list[float] | None = None
    section: str = Field(min_length=1)
    csys: str = "Global"

    @model_validator(mode="after")
    def _mode(self) -> AddFrameItem:
        """Exactly one addressing mode with complete coordinates."""
        if self.by == "points":
            if self.point1 is None or self.point2 is None:
                raise ValueError("by 'points' needs point1 and point2")
            if self.start is not None or self.end is not None:
                raise ValueError("by 'points' takes no start/end")
        elif (self.start is None or len(self.start) != 3) or (self.end is None or len(self.end) != 3):
            raise ValueError("by 'coords' needs start and end with 3 coordinates each")
        elif self.point1 is not None or self.point2 is not None:
            raise ValueError("by 'coords' takes no point1/point2")
        return self


class AddFramesInput(ParamModel):
    """`sap_add_frames`: batched frame creation with deterministic host names from the op_id."""

    model: str
    items: list[AddFrameItem] = Field(min_length=1)


class AddAreaItem(ParamModel):
    """One `sap_add_areas` item: by corner joints or by corner coordinates, never mixed."""

    name: str | None = None
    by: Literal["points", "coords"] = "points"
    points: list[str] | list[list[float]] = Field(min_length=3, max_length=100)
    section: str = Field(min_length=1)
    csys: str = "Global"

    @model_validator(mode="after")
    def _mode(self) -> AddAreaItem:
        """The points match the addressing mode with complete coordinates."""
        if self.by == "points":
            if not all(isinstance(point, str) for point in self.points):
                raise ValueError("by 'points' needs joint names")
        elif not all(isinstance(point, list) and len(point) == 3 for point in self.points):
            raise ValueError("by 'coords' needs 3 coordinates per corner")
        return self


class AddAreasInput(ParamModel):
    """`sap_add_areas`: batched area creation with deterministic host names from the op_id."""

    model: str
    items: list[AddAreaItem] = Field(min_length=1)


class MaterialItem(ParamModel):
    """One `sap_define_materials` item (the server enforces the per-type design values)."""

    name: str = Field(min_length=1)
    material_type: MaterialType
    elastic_modulus_mpa: float = eng_param(unit="MPa")
    poisson_ratio: float = eng_param(unit="1")
    thermal_coeff_per_c: float = eng_param(unit="degC")
    unit_weight_kn_m3: float = eng_param(unit="kN/m3")
    fc_mpa: float | None = eng_param(default=None, unit="MPa")
    fy_mpa: float | None = eng_param(default=None, unit="MPa")
    fu_mpa: float | None = eng_param(default=None, unit="MPa")
    efy_mpa: float | None = eng_param(default=None, unit="MPa")
    efu_mpa: float | None = eng_param(default=None, unit="MPa")
    color: int | None = None
    notes: str | None = None


class DefineMaterialsInput(ParamModel):
    """`sap_define_materials`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[MaterialItem] = Field(min_length=1)


class FrameShapeItem(ParamModel):
    """One frame-section shape: its kind with the dimensions that kind needs (the server validates)."""

    kind: str = Field(min_length=1)
    depth_mm: float | None = eng_param(default=None, unit="mm")
    width_mm: float | None = eng_param(default=None, unit="mm")
    diameter_mm: float | None = eng_param(default=None, unit="mm")
    outside_diameter_mm: float | None = eng_param(default=None, unit="mm")
    wall_thickness_mm: float | None = eng_param(default=None, unit="mm")
    flange_thickness_mm: float | None = eng_param(default=None, unit="mm")
    web_thickness_mm: float | None = eng_param(default=None, unit="mm")
    top_flange_width_mm: float | None = eng_param(default=None, unit="mm")
    top_flange_thickness_mm: float | None = eng_param(default=None, unit="mm")
    bottom_flange_width_mm: float | None = eng_param(default=None, unit="mm")
    bottom_flange_thickness_mm: float | None = eng_param(default=None, unit="mm")
    flange_width_mm: float | None = eng_param(default=None, unit="mm")
    horizontal_leg_thickness_mm: float | None = eng_param(default=None, unit="mm")
    vertical_leg_thickness_mm: float | None = eng_param(default=None, unit="mm")
    area_mm2: float | None = eng_param(default=None, unit="mm2")
    shear_area_2_mm2: float | None = eng_param(default=None, unit="mm2")
    shear_area_3_mm2: float | None = eng_param(default=None, unit="mm2")
    torsion_mm4: float | None = eng_param(default=None, unit="mm4")
    i22_mm4: float | None = eng_param(default=None, unit="mm4")
    i33_mm4: float | None = eng_param(default=None, unit="mm4")
    s22_mm3: float | None = eng_param(default=None, unit="mm3")
    s33_mm3: float | None = eng_param(default=None, unit="mm3")
    z22_mm3: float | None = eng_param(default=None, unit="mm3")
    z33_mm3: float | None = eng_param(default=None, unit="mm3")
    r22_mm: float | None = eng_param(default=None, unit="mm")
    r33_mm: float | None = eng_param(default=None, unit="mm")
    design_type: str | None = None


class FrameSectionItem(ParamModel):
    """One `sap_define_frame_sections` item."""

    name: str = Field(min_length=1)
    material: str = Field(min_length=1)
    shape: FrameShapeItem
    color: int | None = None
    notes: str | None = None


class DefineFrameSectionsInput(ParamModel):
    """`sap_define_frame_sections`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[FrameSectionItem] = Field(min_length=1)


class AreaSectionItem(ParamModel):
    """One `sap_define_area_sections` item: shell, plane or asolid with its fields."""

    kind: Literal["shell", "plane", "asolid"]
    name: str = Field(min_length=1)
    material: str = Field(min_length=1)
    shell_type: str | None = None
    membrane_thickness_mm: float | None = eng_param(default=None, unit="mm")
    bending_thickness_mm: float | None = eng_param(default=None, unit="mm")
    material_angle_deg: float | None = eng_param(default=None, unit="deg")
    include_drilling_dof: bool | None = None
    plane_type: str | None = None
    thickness_mm: float | None = eng_param(default=None, unit="mm")
    incompatible_modes: bool | None = None
    arc_angle_deg: float | None = eng_param(default=None, unit="deg")
    csys: str | None = None
    color: int | None = None
    notes: str | None = None


class DefineAreaSectionsInput(ParamModel):
    """`sap_define_area_sections`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[AreaSectionItem] = Field(min_length=1)


class LoadPatternItem(ParamModel):
    """One `sap_define_load_patterns` item."""

    name: str = Field(min_length=1)
    pattern_type: PatternType
    self_weight_multiplier_ratio: float = eng_param(default=0.0, unit="1")
    add_analysis_case: bool = False


class DefineLoadPatternsInput(ParamModel):
    """`sap_define_load_patterns`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[LoadPatternItem] = Field(min_length=1)


class CaseLoadItem(ParamModel):
    """One static case load (the server validates the referenced pattern)."""

    load_type: Literal["load_pattern", "accel"] | None = None
    load_name: str = Field(min_length=1)
    scale_factor_ratio: float | None = eng_param(default=None, unit="1")


class LoadCaseItem(ParamModel):
    """One `sap_define_load_cases` item (the server validates the referenced patterns and cases)."""

    name: str = Field(min_length=1)
    case_type: Literal[
        "linear_static", "nonlinear_static", "modal_eigen", "modal_ritz", "response_spectrum", "buckling"
    ]
    loads: list[CaseLoadItem] | None = None
    initial_case: str | None = None
    geometric_nonlinearity: str | None = None
    max_modes: int | None = None
    min_modes: int | None = None
    num_modes: int | None = None
    modal_case: str | None = None
    modal_combination: str | None = None
    directional_combination: str | None = None
    damping_ratio: float | None = eng_param(default=None, unit="1")


class DefineLoadCasesInput(ParamModel):
    """`sap_define_load_cases`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[LoadCaseItem] = Field(min_length=1)


class ComboComponent(ParamModel):
    """One combination component: a case or a combo with its scale factor."""

    kind: Literal["case", "combo"]
    name: str = Field(min_length=1)
    scale_factor_ratio: float = eng_param(unit="1")


class LoadCombinationItem(ParamModel):
    """One `sap_define_load_combinations` item (the server validates the referenced cases)."""

    name: str = Field(min_length=1)
    combo_type: CombinationType
    components: list[ComboComponent] = Field(min_length=1)


class DefineLoadCombinationsInput(ParamModel):
    """`sap_define_load_combinations`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[LoadCombinationItem] = Field(min_length=1)


class ConstraintDofs(ParamModel):
    """Explicit constraint booleans (the server names them ux..rz)."""

    ux: bool = False
    uy: bool = False
    uz: bool = False
    rx: bool = False
    ry: bool = False
    rz: bool = False


class ConstraintItem(ParamModel):
    """One `sap_define_constraints` item (the server validates the constraint type and csys)."""

    name: str = Field(min_length=1)
    constraint_type: str = Field(min_length=1)
    axis: str | None = None
    dofs: ConstraintDofs | None = None
    csys: str | None = None
    tolerance_mm: float | None = eng_param(default=None, unit="mm")


class DefineConstraintsInput(ParamModel):
    """`sap_define_constraints`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[ConstraintItem] = Field(min_length=1)


class GroupItem(ParamModel):
    """One `sap_define_groups` item."""

    name: str = Field(min_length=1)
    color: int | None = None
    for_selection: bool | None = None
    for_section_cut: bool | None = None
    for_steel_design: bool | None = None
    for_concrete_design: bool | None = None
    for_static_nl_active_stage: bool | None = None
    for_auto_seismic_output: bool | None = None
    for_auto_wind_output: bool | None = None
    for_mass_and_weight: bool | None = None


class DefineGroupsInput(ParamModel):
    """`sap_define_groups`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[GroupItem] = Field(min_length=1)


class CoordinateSystemItem(ParamModel):
    """One `sap_define_coordinate_systems` item."""

    name: str = Field(min_length=1)
    origin_x_mm: float | None = eng_param(default=None, unit="mm")
    origin_y_mm: float | None = eng_param(default=None, unit="mm")
    origin_z_mm: float | None = eng_param(default=None, unit="mm")
    rz_deg: float | None = eng_param(default=None, unit="deg")
    ry_deg: float | None = eng_param(default=None, unit="deg")
    rx_deg: float | None = eng_param(default=None, unit="deg")


class DefineCoordinateSystemsInput(ParamModel):
    """`sap_define_coordinate_systems`: create or replace (the server's default keeps conflicts)."""

    model: str
    items: list[CoordinateSystemItem] = Field(min_length=1)


class MassSourceLoadItem(ParamModel):
    """One mass-source pattern multiplier."""

    load_pattern: str = Field(min_length=1)
    multiplier_ratio: float = eng_param(unit="1")


class MassSourceItem(ParamModel):
    """One `sap_define_mass_source` item (no typed read-back: section 6 gap)."""

    name: str = Field(min_length=1)
    from_elements: bool | None = None
    from_additional_masses: bool | None = None
    from_loads: bool | None = None
    is_default: bool | None = None
    loads: list[MassSourceLoadItem] | None = None


class DefineMassSourceInput(ParamModel):
    """`sap_define_mass_source`: refused before sending (no typed read-back)."""

    model: str
    items: list[MassSourceItem] = Field(min_length=1)


class FunctionItem(ParamModel):
    """One `sap_define_functions` item (no typed read-back: section 6 gap)."""

    name: str = Field(min_length=1)
    function_kind: str = Field(min_length=1)
    damping_ratio: float | None = eng_param(default=None, unit="1")
    points: list[dict[str, float]] | None = None


class DefineFunctionsInput(ParamModel):
    """`sap_define_functions`: refused before sending (no typed read-back)."""

    model: str
    items: list[FunctionItem] = Field(min_length=1)


class DeleteDefinitionItem(ParamModel):
    """One `sap_delete_definitions` item (the server validates the definition kind)."""

    kind: str = Field(min_length=1)
    name: str = Field(min_length=1)


class DeleteDefinitionsInput(ParamModel):
    """`sap_delete_definitions`: the destructive delete across definition families."""

    model: str
    items: list[DeleteDefinitionItem] = Field(min_length=1)


class FrameSectionAssignItem(ParamModel):
    """One `sap_assign_frame_sections` item."""

    name: str = Field(min_length=1)
    section: str = Field(min_length=1)


class AssignFrameSectionsInput(ParamModel):
    """`sap_assign_frame_sections`: read back through the matching frame list."""

    model: str
    items: list[FrameSectionAssignItem] = Field(min_length=1)


class AreaSectionAssignItem(ParamModel):
    """One `sap_assign_area_sections` item."""

    name: str = Field(min_length=1)
    section: str = Field(min_length=1)


class AssignAreaSectionsInput(ParamModel):
    """`sap_assign_area_sections`: read back through the matching area list."""

    model: str
    items: list[AreaSectionAssignItem] = Field(min_length=1)


class RestraintDofs(ParamModel):
    """Explicit 6-DOF joint restraint flags."""

    u1: bool = False
    u2: bool = False
    u3: bool = False
    r1: bool = False
    r2: bool = False
    r3: bool = False


class RestraintItem(ParamModel):
    """One `sap_assign_restraints` item: a preset or explicit dofs, never neither and never both."""

    joint: str = Field(min_length=1)
    preset: PresetName | None = None
    dofs: RestraintDofs | None = None


class AssignRestraintsInput(ParamModel):
    """`sap_assign_restraints`: read back through the matching joint list."""

    model: str
    items: list[RestraintItem] = Field(min_length=1)


class JointLoadItem(ParamModel):
    """One `sap_assign_joint_loads` item (unset components default to zero, as the server does)."""

    joint: str = Field(min_length=1)
    load_pattern: str = Field(min_length=1)
    f1_kn: float | None = eng_param(default=None, unit="kN")
    f2_kn: float | None = eng_param(default=None, unit="kN")
    f3_kn: float | None = eng_param(default=None, unit="kN")
    m1_knm: float | None = eng_param(default=None, unit="kN.m")
    m2_knm: float | None = eng_param(default=None, unit="kN.m")
    m3_knm: float | None = eng_param(default=None, unit="kN.m")
    csys: str = "Global"
    replace: bool = True


class AssignJointLoadsInput(ParamModel):
    """`sap_assign_joint_loads`: read back through `sap_get_assigned_loads`."""

    model: str
    items: list[JointLoadItem] = Field(min_length=1)


class FrameLoadItem(ParamModel):
    """One `sap_assign_frame_loads` item (the server validates the fields the kind needs)."""

    frame: str = Field(min_length=1)
    load_pattern: str = Field(min_length=1)
    kind: FrameLoadKind = "distributed"
    distance_mode: FrameDistanceMode = "relative"
    direction: LoadDirection = LoadDirection.GRAVITY
    value1_kn_m: float | None = eng_param(default=None, unit="kN/m")
    value2_kn_m: float | None = eng_param(default=None, unit="kN/m")
    start_ratio: float | None = eng_param(default=None, unit="1")
    end_ratio: float | None = eng_param(default=None, unit="1")
    start_mm: float | None = eng_param(default=None, unit="mm")
    end_mm: float | None = eng_param(default=None, unit="mm")
    value_kn: float | None = eng_param(default=None, unit="kN")
    distance_ratio: float | None = eng_param(default=None, unit="1")
    distance_mm: float | None = eng_param(default=None, unit="mm")
    csys: str = "Global"
    replace: bool = True


class AssignFrameLoadsInput(ParamModel):
    """`sap_assign_frame_loads`: read back through `sap_get_assigned_loads`."""

    model: str
    items: list[FrameLoadItem] = Field(min_length=1)


class AreaLoadItem(ParamModel):
    """One `sap_assign_area_loads` item."""

    area: str = Field(min_length=1)
    load_pattern: str = Field(min_length=1)
    direction: LoadDirection = LoadDirection.GRAVITY
    value_kpa: float = eng_param(unit="kPa")
    csys: str = "Global"
    replace: bool = True


class AssignAreaLoadsInput(ParamModel):
    """`sap_assign_area_loads`: read back through `sap_get_assigned_loads`."""

    model: str
    items: list[AreaLoadItem] = Field(min_length=1)


class FrameAxesItem(ParamModel):
    """One `sap_assign_frame_local_axes` item."""

    name: str = Field(min_length=1)
    angle_deg: float = eng_param(unit="deg")


class AssignFrameLocalAxesInput(ParamModel):
    """`sap_assign_frame_local_axes`: read back through the frame details."""

    model: str
    items: list[FrameAxesItem] = Field(min_length=1)


class AreaAxesItem(ParamModel):
    """One `sap_assign_area_local_axes` item."""

    name: str = Field(min_length=1)
    angle_deg: float = eng_param(unit="deg")


class AssignAreaLocalAxesInput(ParamModel):
    """`sap_assign_area_local_axes`: read back through the area details."""

    model: str
    items: list[AreaAxesItem] = Field(min_length=1)


_Args = dict[str, JsonValue]


def _kept(item: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """`item` without the unset (`None`) fields; the server merges what is sent."""
    return {key: value for key, value in item.items() if value is not None}


def _builder[M: ParamModel](cls: type[M], build: Callable[[M, Binding], _Args]) -> Builder:
    def run(model: ParamModel, descriptor: ToolDescriptor, binding: Binding) -> _Args:
        if not isinstance(model, cls):
            raise TypeError(f"{descriptor.name} builds from {cls.__name__}, not {type(model).__name__}")
        return build(model, binding)

    return run


def _point(coords: list[float]) -> dict[str, JsonValue]:
    """A canonical `[x, y, z]` triple as the server's `Point3DSpec`."""
    return {"x_mm": coords[0], "y_mm": coords[1], "z_mm": coords[2]}


def _add_frame(item: AddFrameItem) -> dict[str, JsonValue]:
    """One frame item by joints or by coordinates (the validator fixed the mode)."""
    if item.by == "points":
        point1, point2 = cast(str, item.point1), cast(str, item.point2)
        return _kept(
            {
                "by": "points",
                "name": item.name,
                "point1": {"name": point1},
                "point2": {"name": point2},
                "section": item.section,
            }
        )
    start, end = cast(list[float], item.start), cast(list[float], item.end)
    return _kept(
        {
            "by": "coords",
            "name": item.name,
            "start": _point(start),
            "end": _point(end),
            "section": item.section,
            "csys": item.csys,
        }
    )


def _add_area(item: AddAreaItem) -> dict[str, JsonValue]:
    """One area item by corner joints or by corner coordinates (the validator fixed the mode)."""
    if item.by == "points":
        points: list[JsonValue] = [{"name": point} for point in item.points if isinstance(point, str)]
    else:
        points = [_point(point) for point in item.points if isinstance(point, list)]
    sent: dict[str, JsonValue] = {"by": item.by, "points": points, "section": item.section}
    if item.by == "coords":
        sent["csys"] = item.csys
    if item.name is not None:
        sent["name"] = item.name
    return sent


def _material(item: MaterialItem) -> dict[str, JsonValue]:
    """One material item with canonical units as the wire's suffixed names (pass-through values)."""
    return _kept(
        {
            "name": item.name,
            "material_type": _MATERIAL[item.material_type],
            "elastic_modulus_MPa": item.elastic_modulus_mpa,
            "poisson_ratio": item.poisson_ratio,
            "thermal_coeff_per_C": item.thermal_coeff_per_c,
            "unit_weight_kN_m3": item.unit_weight_kn_m3,
            "fc_MPa": item.fc_mpa,
            "fy_MPa": item.fy_mpa,
            "fu_MPa": item.fu_mpa,
            "efy_MPa": item.efy_mpa,
            "efu_MPa": item.efu_mpa,
            "color": item.color,
            "notes": item.notes,
        }
    )


def _frame_shape(shape: FrameShapeItem) -> dict[str, JsonValue]:
    """One frame-section shape: its kind with the set dimensions (the server validates the kind)."""
    return _kept(
        {
            "kind": shape.kind,
            "depth_mm": shape.depth_mm,
            "width_mm": shape.width_mm,
            "diameter_mm": shape.diameter_mm,
            "outside_diameter_mm": shape.outside_diameter_mm,
            "wall_thickness_mm": shape.wall_thickness_mm,
            "flange_thickness_mm": shape.flange_thickness_mm,
            "web_thickness_mm": shape.web_thickness_mm,
            "top_flange_width_mm": shape.top_flange_width_mm,
            "top_flange_thickness_mm": shape.top_flange_thickness_mm,
            "bottom_flange_width_mm": shape.bottom_flange_width_mm,
            "bottom_flange_thickness_mm": shape.bottom_flange_thickness_mm,
            "flange_width_mm": shape.flange_width_mm,
            "horizontal_leg_thickness_mm": shape.horizontal_leg_thickness_mm,
            "vertical_leg_thickness_mm": shape.vertical_leg_thickness_mm,
            "area_mm2": shape.area_mm2,
            "shear_area_2_mm2": shape.shear_area_2_mm2,
            "shear_area_3_mm2": shape.shear_area_3_mm2,
            "torsion_mm4": shape.torsion_mm4,
            "i22_mm4": shape.i22_mm4,
            "i33_mm4": shape.i33_mm4,
            "s22_mm3": shape.s22_mm3,
            "s33_mm3": shape.s33_mm3,
            "z22_mm3": shape.z22_mm3,
            "z33_mm3": shape.z33_mm3,
            "r22_mm": shape.r22_mm,
            "r33_mm": shape.r33_mm,
            "design_type": shape.design_type,
        }
    )


def _frame_section(item: FrameSectionItem) -> dict[str, JsonValue]:
    """One frame-section item."""
    return _kept(
        {
            "name": item.name,
            "material": item.material,
            "shape": _frame_shape(item.shape),
            "color": item.color,
            "notes": item.notes,
        }
    )


def _area_section(item: AreaSectionItem) -> dict[str, JsonValue]:
    """One area-section item: shell, plane or asolid with its fields."""
    return _kept(
        {
            "kind": item.kind,
            "name": item.name,
            "material": item.material,
            "shell_type": item.shell_type,
            "membrane_thickness_mm": item.membrane_thickness_mm,
            "bending_thickness_mm": item.bending_thickness_mm,
            "material_angle_deg": item.material_angle_deg,
            "include_drilling_dof": item.include_drilling_dof,
            "plane_type": item.plane_type,
            "thickness_mm": item.thickness_mm,
            "incompatible_modes": item.incompatible_modes,
            "arc_angle_deg": item.arc_angle_deg,
            "csys": item.csys,
            "color": item.color,
            "notes": item.notes,
        }
    )


def _pattern(item: LoadPatternItem) -> dict[str, JsonValue]:
    """One load-pattern item with the contract type mapped to the server enum."""
    return {
        "name": item.name,
        "pattern_type": _PATTERN[item.pattern_type],
        "self_weight_multiplier_ratio": item.self_weight_multiplier_ratio,
        "add_analysis_case": item.add_analysis_case,
    }


def _case_load(load: CaseLoadItem) -> dict[str, JsonValue]:
    """One static case load, unset fields dropped."""
    return _kept(
        {"load_type": load.load_type, "load_name": load.load_name, "scale_factor_ratio": load.scale_factor_ratio}
    )


def _case(item: LoadCaseItem) -> dict[str, JsonValue]:
    """One load-case item (the server validates the referenced patterns and cases)."""
    return _kept(
        {
            "name": item.name,
            "case_type": item.case_type,
            "loads": None if item.loads is None else [_case_load(load) for load in item.loads],
            "initial_case": item.initial_case,
            "geometric_nonlinearity": item.geometric_nonlinearity,
            "max_modes": item.max_modes,
            "min_modes": item.min_modes,
            "num_modes": item.num_modes,
            "modal_case": item.modal_case,
            "modal_combination": item.modal_combination,
            "directional_combination": item.directional_combination,
            "damping_ratio": item.damping_ratio,
        }
    )


def _combo(item: LoadCombinationItem) -> dict[str, JsonValue]:
    """One load-combination item with the contract type mapped to the server enum."""
    return {
        "name": item.name,
        "combo_type": _COMBO[item.combo_type],
        "components": [
            {"kind": component.kind, "name": component.name, "scale_factor_ratio": component.scale_factor_ratio}
            for component in item.components
        ],
    }


def _constraint(item: ConstraintItem) -> dict[str, JsonValue]:
    """One constraint item (the server validates the constraint type)."""
    dofs: dict[str, JsonValue] | None = None
    if item.dofs is not None:
        dofs = {
            "ux": item.dofs.ux,
            "uy": item.dofs.uy,
            "uz": item.dofs.uz,
            "rx": item.dofs.rx,
            "ry": item.dofs.ry,
            "rz": item.dofs.rz,
        }
    return _kept(
        {
            "name": item.name,
            "constraint_type": item.constraint_type,
            "axis": item.axis,
            "dofs": dofs,
            "csys": item.csys,
            "tolerance_mm": item.tolerance_mm,
        }
    )


def _group(item: GroupItem) -> dict[str, JsonValue]:
    """One group item."""
    return _kept(
        {
            "name": item.name,
            "color": item.color,
            "for_selection": item.for_selection,
            "for_section_cut": item.for_section_cut,
            "for_steel_design": item.for_steel_design,
            "for_concrete_design": item.for_concrete_design,
            "for_static_nl_active_stage": item.for_static_nl_active_stage,
            "for_auto_seismic_output": item.for_auto_seismic_output,
            "for_auto_wind_output": item.for_auto_wind_output,
            "for_mass_and_weight": item.for_mass_and_weight,
        }
    )


def _coord_sys(item: CoordinateSystemItem) -> dict[str, JsonValue]:
    """One coordinate-system item."""
    return _kept(
        {
            "name": item.name,
            "origin_x_mm": item.origin_x_mm,
            "origin_y_mm": item.origin_y_mm,
            "origin_z_mm": item.origin_z_mm,
            "rz_deg": item.rz_deg,
            "ry_deg": item.ry_deg,
            "rx_deg": item.rx_deg,
        }
    )


def _delete(item: DeleteDefinitionItem) -> dict[str, JsonValue]:
    """One delete item (the server validates the definition kind)."""
    return {"kind": item.kind, "name": item.name}


def _restraint(item: RestraintItem) -> dict[str, JsonValue]:
    """One restraint item: a preset string or explicit dofs, never neither and never both."""
    if item.preset is not None and item.dofs is not None:
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT, "sap_assign_restraints takes a preset or dofs, not both", field="preset"
        )
    if item.preset is not None:
        return {"joint": {"name": item.joint}, "preset": item.preset}
    if item.dofs is not None:
        return {
            "joint": {"name": item.joint},
            "dofs": {
                "u1": item.dofs.u1,
                "u2": item.dofs.u2,
                "u3": item.dofs.u3,
                "r1": item.dofs.r1,
                "r2": item.dofs.r2,
                "r3": item.dofs.r3,
            },
        }
    raise ContractError(ErrorCode.INVALID_ARGUMENT, "sap_assign_restraints takes a preset or dofs", field="joint")


def _joint_load(item: JointLoadItem) -> dict[str, JsonValue]:
    """One joint-load item (unset components are explicit zeros, as the server defaults them)."""
    return {
        "kind": "joint_force",
        "joint": {"name": item.joint},
        "load_pattern": item.load_pattern,
        "f1_kN": 0.0 if item.f1_kn is None else item.f1_kn,
        "f2_kN": 0.0 if item.f2_kn is None else item.f2_kn,
        "f3_kN": 0.0 if item.f3_kn is None else item.f3_kn,
        "m1_kNm": 0.0 if item.m1_knm is None else item.m1_knm,
        "m2_kNm": 0.0 if item.m2_knm is None else item.m2_knm,
        "m3_kNm": 0.0 if item.m3_knm is None else item.m3_knm,
        "csys": item.csys,
        "replace": item.replace,
    }


def _frame_load(item: FrameLoadItem) -> dict[str, JsonValue]:
    """One frame-load item with the kind mapped from its family and distance mode."""
    return _kept(
        {
            "kind": _FRAME_LOAD_KIND[(item.kind, item.distance_mode)],
            "frame": {"name": item.frame},
            "load_pattern": item.load_pattern,
            "direction": _DIRECTION[item.direction],
            "value1_kN_m": item.value1_kn_m,
            "value2_kN_m": item.value2_kn_m,
            "start_ratio": item.start_ratio,
            "end_ratio": item.end_ratio,
            "start_mm": item.start_mm,
            "end_mm": item.end_mm,
            "value_kN": item.value_kn,
            "distance_ratio": item.distance_ratio,
            "distance_mm": item.distance_mm,
            "csys": item.csys,
            "replace": item.replace,
        }
    )


def _area_load(item: AreaLoadItem) -> dict[str, JsonValue]:
    """One area-load item."""
    return {
        "kind": "area_uniform",
        "area": {"name": item.area},
        "load_pattern": item.load_pattern,
        "direction": _DIRECTION[item.direction],
        "value_kPa": item.value_kpa,
        "csys": item.csys,
        "replace": item.replace,
    }


EDIT_MODELS: dict[str, type[ParamModel]] = {
    model.__name__: model
    for model in (
        AddFramesInput, AddAreasInput, DefineMaterialsInput, DefineFrameSectionsInput,
        DefineAreaSectionsInput, DefineLoadPatternsInput, DefineLoadCasesInput, DefineLoadCombinationsInput,
        DefineConstraintsInput, DefineGroupsInput, DefineCoordinateSystemsInput, DefineMassSourceInput,
        DefineFunctionsInput, DeleteDefinitionsInput, AssignFrameSectionsInput, AssignAreaSectionsInput,
        AssignRestraintsInput, AssignJointLoadsInput, AssignFrameLoadsInput, AssignAreaLoadsInput,
        AssignFrameLocalAxesInput, AssignAreaLocalAxesInput,
    )
}  # fmt: skip
EDIT_BUILDERS: dict[str, Builder] = {
    "sap_add_frames": _builder(AddFramesInput, lambda m, b: {"items": [_add_frame(i) for i in m.items]}),
    "sap_add_areas": _builder(AddAreasInput, lambda m, b: {"items": [_add_area(i) for i in m.items]}),
    "sap_define_materials": _builder(DefineMaterialsInput, lambda m, b: {"items": [_material(i) for i in m.items]}),
    "sap_define_frame_sections": _builder(
        DefineFrameSectionsInput, lambda m, b: {"items": [_frame_section(i) for i in m.items]}
    ),
    "sap_define_area_sections": _builder(
        DefineAreaSectionsInput, lambda m, b: {"items": [_area_section(i) for i in m.items]}
    ),
    "sap_define_load_patterns": _builder(
        DefineLoadPatternsInput, lambda m, b: {"items": [_pattern(i) for i in m.items]}
    ),
    "sap_define_load_cases": _builder(DefineLoadCasesInput, lambda m, b: {"items": [_case(i) for i in m.items]}),
    "sap_define_load_combinations": _builder(
        DefineLoadCombinationsInput, lambda m, b: {"items": [_combo(i) for i in m.items]}
    ),
    "sap_define_constraints": _builder(
        DefineConstraintsInput, lambda m, b: {"items": [_constraint(i) for i in m.items]}
    ),
    "sap_define_groups": _builder(DefineGroupsInput, lambda m, b: {"items": [_group(i) for i in m.items]}),
    "sap_define_coordinate_systems": _builder(
        DefineCoordinateSystemsInput, lambda m, b: {"items": [_coord_sys(i) for i in m.items]}
    ),
    "sap_define_mass_source": _builder(
        DefineMassSourceInput,
        lambda m, b: {"items": [i.model_dump(mode="json", exclude_none=True) for i in m.items]},
    ),
    "sap_define_functions": _builder(
        DefineFunctionsInput,
        lambda m, b: {"items": [i.model_dump(mode="json", exclude_none=True) for i in m.items]},
    ),
    "sap_delete_definitions": _builder(DeleteDefinitionsInput, lambda m, b: {"items": [_delete(i) for i in m.items]}),
    "sap_assign_frame_sections": _builder(
        AssignFrameSectionsInput, lambda m, b: {"items": [{"name": i.name, "section": i.section} for i in m.items]}
    ),
    "sap_assign_area_sections": _builder(
        AssignAreaSectionsInput, lambda m, b: {"items": [{"name": i.name, "section": i.section} for i in m.items]}
    ),
    "sap_assign_restraints": _builder(AssignRestraintsInput, lambda m, b: {"items": [_restraint(i) for i in m.items]}),
    "sap_assign_joint_loads": _builder(
        AssignJointLoadsInput, lambda m, b: {"items": [_joint_load(i) for i in m.items]}
    ),
    "sap_assign_frame_loads": _builder(
        AssignFrameLoadsInput, lambda m, b: {"items": [_frame_load(i) for i in m.items]}
    ),
    "sap_assign_area_loads": _builder(AssignAreaLoadsInput, lambda m, b: {"items": [_area_load(i) for i in m.items]}),
    "sap_assign_frame_local_axes": _builder(
        AssignFrameLocalAxesInput,
        lambda m, b: {"items": [{"name": i.name, "angle_deg": i.angle_deg} for i in m.items]},
    ),
    "sap_assign_area_local_axes": _builder(
        AssignAreaLocalAxesInput,
        lambda m, b: {"items": [{"name": i.name, "angle_deg": i.angle_deg} for i in m.items]},
    ),
}


EDIT_TOOLS = frozenset({  # the section 4.6 edit tools; T6 adds the analysis, result and design readers
    "sap_add_frames", "sap_add_areas", "sap_define_materials", "sap_define_frame_sections",
    "sap_define_area_sections", "sap_define_load_patterns", "sap_define_load_cases",
    "sap_define_load_combinations", "sap_define_constraints", "sap_define_groups",
    "sap_define_coordinate_systems", "sap_define_mass_source", "sap_define_functions",
    "sap_delete_definitions", "sap_assign_frame_sections", "sap_assign_area_sections",
    "sap_assign_restraints", "sap_assign_joint_loads", "sap_assign_frame_loads",
    "sap_assign_area_loads", "sap_assign_frame_local_axes", "sap_assign_area_local_axes",
})  # fmt: skip
_TIMEOUTS = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
_READ_LIMIT = 5000  # the server maximum (service/read.py MAX_LIMIT): read-back pages stop at the end
_NO_NAME_FILTER = frozenset(
    {
        "sap_list_coordinate_systems",  # the server filters by `csys_type`, not `names` (tools/read.py)
    }
)
_DELETE_LISTS: dict[str, str] = {  # definition kind to the typed list that proves its absence
    "coordinate_system": "sap_list_coordinate_systems",
    "material": "sap_list_materials",
    "frame_section": "sap_list_frame_sections",
    "area_section": "sap_list_area_sections",
    "load_pattern": "sap_list_load_patterns",
    "load_case": "sap_list_load_cases",
    "load_combination": "sap_list_load_combinations",
    "constraint": "sap_list_constraints",
    "group": "sap_list_groups",
    "section_cut": "sap_list_section_cuts",
}
_DESTRUCTIVE = frozenset({"sap_delete_definitions"})  # the edit tools whose input takes server-side confirm


def tool_allowlist() -> Allowlist:
    """The packaged sap2000-mcp allowlist reduced to the edit tools of spec 0018 section 4.6."""
    full = sap2000_mcp_allowlist()
    return full.model_copy(update={"tools": tuple(tool for tool in full.tools if tool.name in EDIT_TOOLS)})


def _raised(detail: ErrorDetail) -> ContractError:
    names = ("incident_id", "host_code", "host_method", "precondition")
    extra = {name: value for name in names if (value := getattr(detail, name)) is not None}
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


class SapToolPort(AdapterToolPort):
    """`AdapterToolPort` with dry_run first, the journaled op_id passed through and no `target`."""

    def __init__(
        self, *, binder: Any, config: ServersConfig, server: str, caller: HostCaller,
        store: ResultStore, ledger: WriteLedger, clock: Clock, ids: IdSource, check: ServerCheck,
        errors: SapErrorMapper, reconciler: SapReconciler | None = None, **wiring: Any,
    ) -> None:  # fmt: skip
        self._mapper = errors
        super().__init__(
            allowlist=tool_allowlist(), config=config, server=server, caller=caller, binder=binder,
            store=store, ledger=ledger, clock=clock, ids=ids, check=check, arg_models=EDIT_MODELS,
            builders=dict(EDIT_BUILDERS), health=HostHealth(), errors=errors, reconciler=reconciler,
            **wiring,
        )  # fmt: skip

    async def call(self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None) -> Envelope:
        """As `AdapterToolPort.call`; `NOT_SUPPORTED_BY_VERSION` is surfaced, never retried.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the edit set.
            NotImplementedGap: an edit kind with no typed read-back.
        """
        try:
            return await self._call(self._find(tool), args, op_id, model)
        except (ContractError, ToolFailed) as error:
            return make_failure(error.detail)

    async def _call(
        self, descriptor: ToolDescriptor, args: Mapping[str, JsonValue], op_id: str, model: str | None
    ) -> Envelope:
        if descriptor.name in READBACK_GAPS:
            raise NotImplementedGap(GAPS[READBACK_GAPS[descriptor.name]], evidence=(READBACK_GAPS[descriptor.name],))
        if descriptor.name == "sap_delete_definitions":
            _delete_gap(args)
        section = self._config.servers[self._server]
        self._health.check(section.host_key)  # a wedged host gets nothing until the engine has reconciled
        role = next(name for name, item in section.roles.items() if descriptor.timeout_class in item.classes)
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model],
            args,
            source=self._store,
            current_revision=self._binder.revision,
        )
        binding = await self._binder.binding(section.host_key, model, descriptor)
        sent = self._builders[descriptor.name](validated.model, descriptor, binding)
        host_args: dict[str, JsonValue] = {**sent, "op_id": op_id}
        if descriptor.name in _DESTRUCTIVE:
            host_args["confirm"] = True
        dry = await self._caller.call(
            self._server, role, descriptor.name, {**host_args, "dry_run": True}, CallEffect.READ
        )
        dry_dumped = dry.model_dump(by_alias=True, mode="json")
        if (failure := parse_sap_error_reply(dry_dumped)) is not None:
            raise self._lost(self._map(failure, descriptor, op_id), section.host_key, op_id, bump_epoch=True)
        dry_body = parse_reply(dry_dumped)
        try:
            self._ledger.append(
                LedgerEntry(
                    op_id=op_id,
                    tool=descriptor.name,
                    args_sha256=payload_sha256(dict(args)),
                    target=binding.target,
                    pre_image_ref=binding.pre_image_ref,
                    sent_at=self._clock.now(),
                )
            )
        except OSError as error:
            incident = self._ids.new_ulid()
            raise ContractError(
                ErrorCode.INTERNAL, f"{descriptor.name} not sent, ledger: {error}", incident_id=incident
            ) from error
        result = await self._caller.call(self._server, role, descriptor.name, host_args, CallEffect.WRITE)
        dumped = result.model_dump(by_alias=True, mode="json")
        if (failure := parse_sap_error_reply(dumped)) is not None:
            raise self._lost(self._map(failure, descriptor, op_id), section.host_key, op_id, bump_epoch=True)
        reply = parse_reply(dumped)
        try:
            read_back = await self._read_back(descriptor.name, sent, reply)
        except (ContractError, ToolFailed) as error:
            raise self._lost(error.detail, section.host_key, op_id, bump_epoch=True) from error
        stored = self._stored_dry_run(descriptor, validated, binding, dry_body, started, began)
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind="harness.run_output/1", payload={"value": {**reply, "read_back": read_back}},
            summary={"dry_run": stored.result_id}, reply=reply, check=self._check, host=binding.host,
            inputs=validated.inputs, started_at=started, duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    def _map(self, failure: ErrorReply, descriptor: ToolDescriptor, op_id: str) -> ErrorDetail:
        """The contract error of a host failure reply."""
        return self._mapper.map(failure, effect=CallEffect.WRITE, tool=descriptor.name, op_id=op_id)

    async def _read(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, JsonValue]:
        """A read on the role that serves the `call` class; the sap failure envelope is unwrapped first."""
        role = next(name for name, r in self._config.servers[self._server].roles.items() if "call" in r.classes)
        try:
            result = await self._caller.call(self._server, role, tool, arguments, effect)
        except ToolFailed as error:
            raise _raised(error.detail) from error
        dumped = result.model_dump(by_alias=True, mode="json")
        if (failure := parse_sap_error_reply(dumped)) is not None:
            raise _raised(self._mapper.map(failure, effect=effect, tool=tool, op_id=""))
        return parse_reply(dumped)

    async def _read_back(self, tool: str, sent: dict[str, JsonValue], reply: dict[str, JsonValue]) -> list[JsonValue]:
        """The typed read-back rows of an applied write, labelled by the server reply."""
        data = reply.get("data")
        rows: list[JsonValue] = []
        if not isinstance(data, dict):
            return rows
        if tool in ("sap_add_frames", "sap_assign_frame_sections"):
            rows = await self._listed("sap_list_frames", _written_names(reply))
        elif tool in ("sap_add_areas", "sap_assign_area_sections"):
            rows = await self._listed("sap_list_areas", _written_names(reply))
        elif tool == "sap_assign_restraints":
            rows = await self._listed("sap_list_joints", _written_names(reply))
        elif tool == "sap_define_frame_sections":
            rows = await self._listed("sap_list_frame_sections", _written_names(reply))
        elif tool == "sap_define_area_sections":
            rows = await self._listed("sap_list_area_sections", _written_names(reply))
        elif tool in (
            "sap_define_materials",
            "sap_define_load_patterns",
            "sap_define_load_cases",
            "sap_define_load_combinations",
            "sap_define_constraints",
            "sap_define_groups",
            "sap_define_coordinate_systems",
        ):
            lists = {
                "sap_define_materials": "sap_list_materials",
                "sap_define_load_patterns": "sap_list_load_patterns",
                "sap_define_load_cases": "sap_list_load_cases",
                "sap_define_load_combinations": "sap_list_load_combinations",
                "sap_define_constraints": "sap_list_constraints",
                "sap_define_groups": "sap_list_groups",
                "sap_define_coordinate_systems": "sap_list_coordinate_systems",
            }
            rows = await self._listed(lists[tool], _written_names(reply))
        elif tool in ("sap_assign_joint_loads", "sap_assign_frame_loads", "sap_assign_area_loads"):
            rows = await self._assigned_loads(tool, sent)
        elif tool == "sap_assign_frame_local_axes":
            rows = [await self._details_row("sap_get_frame_details", name) for name in _sent_names(sent)]
        elif tool == "sap_assign_area_local_axes":
            rows = [await self._details_row("sap_get_area_details", name) for name in _sent_names(sent)]
        elif tool == "sap_delete_definitions":
            rows = await self._deleted(sent)
        return rows

    async def _details_row(self, tool: str, name: str) -> JsonValue:
        """One details row: the `data` object of the details envelope, labelled by the server reply."""
        body = await self._read(tool, {"name": name}, CallEffect.READ)
        data = body.get("data")
        return data if isinstance(data, dict) else {}

    async def _listed(self, tool: str, names: list[str]) -> list[JsonValue]:
        """The typed list rows with the written names.

        Tools without a server-side `names` filter (`_NO_NAME_FILTER`) are read
        unfiltered and narrowed here, so every read-back is labelled by the
        written names.
        """
        query: dict[str, Any] = {"limit": _READ_LIMIT}
        if tool not in _NO_NAME_FILTER:
            query["names"] = names
        body = await self._read(tool, query, CallEffect.READ)
        data = body.get("data")
        raw: JsonValue = data.get("items", []) if isinstance(data, dict) else []
        rows: list[JsonValue] = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
        wanted = set(names)
        return [row for row in rows if isinstance(row, dict) and row.get("name") in wanted]

    async def _assigned_loads(self, tool: str, sent: dict[str, JsonValue]) -> list[JsonValue]:
        """The assigned-load rows of every object one assign call wrote."""
        kinds = {
            "sap_assign_joint_loads": "joint",
            "sap_assign_frame_loads": "frame",
            "sap_assign_area_loads": "area",
        }
        kind = kinds[tool]
        rows: list[JsonValue] = []
        for item in _sent_items(sent):
            ref = item.get(kind)
            name = ref.get("name") if isinstance(ref, dict) else ref
            if not isinstance(name, str):
                continue
            body = await self._read(
                "sap_get_assigned_loads", {"object_type": kind, "name": name, "limit": _READ_LIMIT}, CallEffect.READ
            )
            data = body.get("data")
            raw: JsonValue = data.get("items", []) if isinstance(data, dict) else []
            items = [row for row in raw if isinstance(row, dict)] if isinstance(raw, list) else []
            rows.extend(
                row
                for row in items
                if isinstance(row, dict)
                and row.get("object_name") == name
                and row.get("load_pattern") == item.get("load_pattern")
            )
        return rows

    async def _deleted(self, sent: dict[str, JsonValue]) -> list[JsonValue]:
        """The typed-list rows still matching deleted names (empty when the delete read back)."""
        missing: list[JsonValue] = []
        for item in _sent_items(sent):
            kind, name = item.get("kind"), item.get("name")
            if not isinstance(kind, str) or not isinstance(name, str):
                continue
            rows = await self._listed(_DELETE_LISTS[kind], [name])
            missing.extend(row for row in rows if isinstance(row, dict) and row.get("name") == name)
        return missing

    def _stored_dry_run(
        self,
        descriptor: ToolDescriptor,
        validated: Any,
        binding: Any,
        dry_body: dict[str, JsonValue],
        started: Timestamp,
        began: int,
    ) -> SuccessEnvelope:
        """Store the dry-run envelope the apply result references."""
        return make_envelope(
            self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}",
            kind="harness.run_output/1", payload={"value": dry_body}, summary={}, reply=dry_body,
            check=self._check, host=binding.host, inputs=validated.inputs, started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )  # fmt: skip

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        """Decide whether the call `op_id` of `tool` took effect: the server's report is the evidence.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the edit set or without a reconciler,
                the validation errors of `args`, and any host failure other than a timeout.
        """
        descriptor, reconciler = self._find(tool), self._reconciler
        if not isinstance(reconciler, SapReconciler):
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} has no reconciler", field="tool")
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(
            self._models[descriptor.args_model], args, source=self._store, current_revision=_untracked
        )
        lost = await self._lost_write(descriptor, validated.model, args, op_id)
        try:
            decision = await reconciler.decide(lost, self._read, op_id)
        except ContractError as error:
            if error.detail.code not in _TIMEOUTS:
                raise
            decision = Decision(outcome="unknown", evidence={"read_failed": error.detail.code.value})
        stored = self._stored(descriptor, lost, validated.inputs, {"value": decision.evidence}, started, began)
        self._health.reconciled(op_id)
        return Reconciliation(
            outcome=decision.outcome,
            missing=decision.missing,
            evidence=(Ref.model_validate({"$ref": stored.result_id}),),
        )


def _untracked(model_id: str) -> int | None:
    """The revision of no model: the references of a lost write are read for their values, not checked for age."""
    return None


def _delete_gap(args: Mapping[str, JsonValue]) -> None:
    """Raise `NotImplementedGap` for a deleted kind with no typed list reader, before anything is sent."""
    for item in _sent_items(dict(args)):
        kind = item.get("kind")
        if isinstance(kind, str) and (gap_id := _DELETE_READBACK_GAPS.get(kind)) is not None:
            raise NotImplementedGap(GAPS[gap_id], evidence=(gap_id,))


def _written_names(reply: dict[str, JsonValue]) -> list[str]:
    """The host names the apply reply labelled in its change set."""
    data = reply.get("data")
    names: list[str] = []
    if isinstance(data, dict):
        change_set = data.get("change_set")
        if isinstance(change_set, dict):
            for key in ("created", "modified"):
                rows = change_set.get(key)
                if isinstance(rows, list):
                    names.extend(
                        str(row["name"]) for row in rows if isinstance(row, dict) and isinstance(row.get("name"), str)
                    )
    return names


def _sent_items(sent: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    """The host items one call sent."""
    items = sent.get("items")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _sent_names(sent: dict[str, JsonValue]) -> list[str]:
    """The object names one call addressed."""
    return [str(item["name"]) for item in _sent_items(sent) if isinstance(item.get("name"), str)]
