"""Argument models of the workflow tools of idea-statica-mcp (plan 0020 T3a; spec 0020 sections 4.4, 4.11).

One `ParamModel` per workflow tool, named as the allowlist's `args_model` and bounded as the server's input
schema at the pinned commit (`tests/fakes/idea_statica/schemas.json`). `confirm`, `dry_run` and `op_id` are
never caller fields: the tool port adds them when it builds a host call, and `confirm` is set true only under
an approval (`with_confirm`, AC4). Units: load-effect forces are the server boundary units kN and kN.m.
Errors: pydantic `ValidationError` (extra fields forbidden).
"""

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from eng_contract.params import ParamModel, ParamSpec
from pydantic import ConfigDict, Field, JsonValue

__all__ = [
    "ARGS_MODELS",
    "TOOL_MODELS",
    "ApplyJointLoadsInput",
    "CheckModelInput",
    "CloseProjectInput",
    "DeleteLoadEffectsInput",
    "GetCheckResultsInput",
    "GetJointLinkInput",
    "GetModelStatusInput",
    "GetServerInfoInput",
    "JointLink",
    "JointLinkMemberMapEntry",
    "JointLinkSource",
    "JointLinkSourceMeta",
    "JointMemberRule",
    "ListConnectionsInput",
    "ListLoadEffectsInput",
    "LoadEffectItem",
    "LoadEffectRefItem",
    "OpenProjectInput",
    "ReconcileOperationInput",
    "RunCalculationInput",
    "SaveProjectAsInput",
    "SaveProjectInput",
    "SetJointLinkInput",
    "SetLoadEffectsInput",
    "model_payload",
    "with_confirm",
]

_GUID = r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$"


class OpenProjectInput(ParamModel):
    """`idea_open_project`: the project file to open (inside the run folder, enforced by the session layer)."""

    path: str = Field(min_length=1)


class CloseProjectInput(ParamModel):
    """`idea_close_project`: no caller fields; dirty close confirms through `with_confirm` only."""


class SaveProjectInput(ParamModel):
    """`idea_save_project`: no caller fields; confirm and op_id are added by the port under approval."""


class SaveProjectAsInput(ParamModel):
    """`idea_save_project_as`: the new destination file (never the open path, enforced by the session layer)."""

    path: str = Field(min_length=1)


class GetModelStatusInput(ParamModel):
    """`idea_get_model_status`: takes no parameters."""


class GetServerInfoInput(ParamModel):
    """`idea_get_server_info`: takes no parameters."""


class CheckModelInput(ParamModel):
    """`idea_check_model`: optionally restrict the integrity checks to one connection."""

    connection_id: str | None = Field(default=None, min_length=1)


class LoadEffectItem(ParamModel):
    """One `idea_set_load_effects` item: member-end internal forces in kN and kN.m, stored as given.

    The attributes are snake_case; the server's fixed unit-suffixed wire names (`n_kN`, `mx_kNm`, ...)
    are the pydantic aliases, so serialization by alias keeps the wire payload byte-identical.
    """

    model_config = ConfigDict(populate_by_name=True)

    connection_id: str = Field(pattern=_GUID)
    load_effect_name: str
    member_id: int = Field(gt=0)
    position: float = Field(ge=0, le=1)
    n_kn: float = Field(alias="n_kN", json_schema_extra=ParamSpec(unit="kN"))
    qy_kn: float = Field(alias="qy_kN", json_schema_extra=ParamSpec(unit="kN"))
    qz_kn: float = Field(alias="qz_kN", json_schema_extra=ParamSpec(unit="kN"))
    mx_knm: float = Field(alias="mx_kNm", json_schema_extra=ParamSpec(unit="kN.m"))
    my_knm: float = Field(alias="my_kNm", json_schema_extra=ParamSpec(unit="kN.m"))
    mz_knm: float = Field(alias="mz_kNm", json_schema_extra=ParamSpec(unit="kN.m"))
    abs_position: float = 0.0
    force_in: int = 0


class SetLoadEffectsInput(ParamModel):
    """`idea_set_load_effects`: the load effects to add or replace (dry_run/op_id added by the port)."""

    items: list[LoadEffectItem] = Field(min_length=1)


class ListLoadEffectsInput(ParamModel):
    """`idea_list_load_effects`: paged load effects, optionally filtered."""

    active_only: bool | None = None
    connection_id: str | None = Field(default=None, min_length=1)
    limit: int = Field(default=200, ge=1, le=5000)
    name_contains: str | None = Field(default=None, min_length=1)
    offset: int = Field(default=0, ge=0)


class LoadEffectRefItem(ParamModel):
    """One `idea_delete_load_effects` item: a connection plus the effect id or exact name to delete."""

    connection_id: str = Field(pattern=_GUID)
    load_effect_id: int | None = Field(default=None, gt=0)
    load_effect_name: str | None = None


class DeleteLoadEffectsInput(ParamModel):
    """`idea_delete_load_effects`: destructive; confirm is added by the port under approval only."""

    items: list[LoadEffectRefItem] = Field(min_length=1)


class JointMemberRule(ParamModel):
    """A member-matching rule for a typical connection (server `JointMemberRule`)."""

    idea_member: int = Field(gt=0)
    frame: str | None = None
    material_type: str | None = None
    position: float | None = Field(default=None, ge=0, le=1)
    role: str | None = None
    section: str | None = None
    side: Literal["A", "B"] | None = None


class JointLinkMemberMapEntry(ParamModel):
    """One member mapping of a joint link (server `JointLinkMemberMapEntry`)."""

    beam_segment_id: int = Field(gt=0)
    direction: Annotated[tuple[float, float, float], Field(min_length=3, max_length=3)]
    frame: str = Field(min_length=1)
    idea_member: int = Field(gt=0)
    bearing: bool = False
    position: float = Field(default=1.0, ge=0, le=1)


class JointLinkSourceMeta(ParamModel):
    """Primary source joint metadata of a joint link (server `JointLinkSourceMeta`)."""

    joint: str = ""
    model_path: str = ""
    product: str = ""
    version: str = ""


class JointLinkSource(ParamModel):
    """One source joint of a joint link (server `JointLinkSource`)."""

    joint: str = Field(min_length=1)
    member_map: list[JointLinkMemberMapEntry] = Field(min_length=1)
    bundle_path: str = ""
    bundle_sha256: str | None = None


class JointLink(ParamModel):
    """The `sasaah.idea-link/1` sidecar linking a project to ETABS joint bundle(s) (server `JointLink`)."""

    schema_: str = Field(alias="schema")
    idea_file: str = Field(min_length=1)
    connection_id: str = Field(min_length=1)
    member_map: list[JointLinkMemberMapEntry] = Field(min_length=1)
    combo_filter: list[str] | None = None
    created_utc: str = ""
    effect_count: int = Field(default=0, ge=0)
    last_sync_utc: str = ""
    member_rules: list[JointMemberRule] | None = None
    screening: bool = True
    source: JointLinkSourceMeta | None = None
    sources: list[JointLinkSource] | None = None
    typical: bool | None = None


class SetJointLinkInput(ParamModel):
    """`idea_set_joint_link`: store the sidecar for one connection (destructive; confirm by the port)."""

    connection_id: str = Field(min_length=1)
    link: JointLink


class GetJointLinkInput(ParamModel):
    """`idea_get_joint_link`: optionally verify the stored sidecar belongs to one connection."""

    connection_id: str | None = Field(default=None, min_length=1)


class ApplyJointLoadsInput(ParamModel):
    """`idea_apply_joint_loads`: apply linked bundle loads to one connection (no caller confirm field)."""

    connection_id: str = Field(min_length=1)
    bundle_paths: list[str] | None = Field(default=None, min_length=1)
    combos: list[str] | None = None
    member_rules: list[JointMemberRule] | None = None
    screening: bool | None = None


class RunCalculationInput(ParamModel):
    """`idea_run_calculation`: only `connection_ids` and `wait`; the server takes no `op_id` (AC11)."""

    connection_ids: list[str] | None = Field(default=None, min_length=1, max_length=500)
    wait: bool = True


class GetCheckResultsInput(ParamModel):
    """`idea_get_check_results`: optionally restrict the host verdicts to one connection."""

    connection_id: str | None = Field(default=None, min_length=1)


class ReconcileOperationInput(ParamModel):
    """`idea_reconcile_operation`: probe the outcome of one write by its server `op_id`."""

    op_id: str = Field(min_length=1, max_length=200)


class ListConnectionsInput(ParamModel):
    """`idea_list_connections`: paged connections, optionally filtered by name."""

    limit: int = Field(default=200, ge=1, le=5000)
    name_contains: str | None = Field(default=None, min_length=1)
    offset: int = Field(default=0, ge=0)


TOOL_MODELS: dict[str, type[ParamModel]] = {  # workflow tool -> its argument model
    "idea_open_project": OpenProjectInput,
    "idea_close_project": CloseProjectInput,
    "idea_save_project": SaveProjectInput,
    "idea_save_project_as": SaveProjectAsInput,
    "idea_get_model_status": GetModelStatusInput,
    "idea_get_server_info": GetServerInfoInput,
    "idea_check_model": CheckModelInput,
    "idea_set_load_effects": SetLoadEffectsInput,
    "idea_list_load_effects": ListLoadEffectsInput,
    "idea_delete_load_effects": DeleteLoadEffectsInput,
    "idea_set_joint_link": SetJointLinkInput,
    "idea_get_joint_link": GetJointLinkInput,
    "idea_apply_joint_loads": ApplyJointLoadsInput,
    "idea_run_calculation": RunCalculationInput,
    "idea_get_check_results": GetCheckResultsInput,
    "idea_reconcile_operation": ReconcileOperationInput,
    "idea_list_connections": ListConnectionsInput,
}
ARGS_MODELS: dict[str, type[ParamModel]] = {cls.__name__: cls for cls in TOOL_MODELS.values()}


def model_payload(model: ParamModel) -> dict[str, JsonValue]:
    """A model's host payload: its set fields as JSON, with unset optionals dropped (server defaults apply)."""
    payload = model.model_dump(mode="json", by_alias=True)
    return {key: value for key, value in payload.items() if value is not None}


def with_confirm(arguments: Mapping[str, Any], *, approved: bool) -> dict[str, Any]:
    """Copy `arguments` with `confirm` true only when the call carries an approval (AC4, section 4.11).

    Pure: the input mapping is never mutated, and an unapproved call carries no `confirm` key at all,
    whatever the caller put there.
    """
    payload = dict(arguments)
    if approved:
        payload["confirm"] = True
    else:
        payload.pop("confirm", None)
    return payload
