"""ETABS model-state reader and fingerprint (plan 0016 T4; spec 0016 sections 4.5, AC9, AC11, AC12).

Reads the eight neutral kinds and the host status through the single role, paging every list to the
end at the server maximum (`limit` 5000, spec Q2: no truncation rule applies). The server binds one
instance at startup, so `read` takes no target and no model path (spec 4.3). Errors: `ContractError`
`HOST_ERROR` (`UNEXPECTED_REPLY`) for a reply without its rows.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from eng_contract.canonical import canonical_json, payload_sha256
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.issues import ModelIssue
from pydantic import BaseModel

from eng_harness.adapters.etabs_mcp._replies import (
    EtabsStatus,
    area_placements,
    data_of,
    detail_items,
    etabs_status,
    frame_placements,
    grids,
    joint_restraints,
    load_set,
    materials,
    names_of,
    page_items,
    parse_etabs_reply,
    sections,
    stories,
)
from eng_harness.servers import CallEffect

__all__ = ["EtabsStateReader", "StateRead", "fingerprint"]

_PAGE_LIMIT = 5000  # spec 4.5 Q2: page to the end at the server maximum; no truncation rule applies

HostCall = Callable[[str, dict[str, Any], CallEffect], Awaitable[Mapping[str, Any]]]


def _ordered(value: object) -> object:
    """`value` with each list of objects sorted by canonical text; other lists keep order."""
    if isinstance(value, dict):
        return {key: _ordered(item) for key, item in value.items()}
    if isinstance(value, list):
        items = [_ordered(item) for item in value]
        if items and all(isinstance(item, dict) for item in items):
            return sorted(items, key=canonical_json)
        return items
    return value


def fingerprint(sections: Mapping[str, object], object_counts: Mapping[str, int]) -> str:
    """SHA-256 of the canonical JSON of the host `sections` as read, lists ordered, plus `object_counts`.

    The sections are the host rows as read; the file's save time is not part of it (spec 4.5).
    """
    return payload_sha256({"sections": _ordered(sections), "object_counts": dict(object_counts)})


@dataclass(frozen=True)
class StateRead:
    """One model-state read: the eight neutral payloads by kind, the host status and the fingerprint."""

    payloads: dict[str, BaseModel]
    status: EtabsStatus
    fingerprint: str
    issues: tuple[ModelIssue, ...] = field(default_factory=tuple)


class EtabsStateReader:
    """Reads the model-state set through `call` on the single role of the etabs-mcp server."""

    def __init__(self, *, call: HostCall) -> None:
        self._call = call

    async def read(self) -> StateRead:
        """Read the bound instance: status, every list to the end, details, then the neutral mapping."""
        status = etabs_status(data_of(await self._invoke("etabs_get_model_status", {})))
        story_rows = await self._paged("etabs_list_stories", {})
        grid_rows = await self._paged("etabs_list_grids", {})
        joint_rows = await self._paged("etabs_list_joints", {})
        frame_rows = await self._paged("etabs_list_frames", {})
        frame_details = await self._details("etabs_get_frame_details", names_of(frame_rows))
        area_rows = await self._paged("etabs_list_areas", {})
        area_details = await self._details("etabs_get_area_details", names_of(area_rows))
        frame_section_rows = await self._paged("etabs_list_frame_sections", {})
        area_section_rows = await self._paged("etabs_list_area_sections", {})
        material_rows = await self._paged("etabs_list_materials", {})
        pattern_rows = await self._paged("etabs_list_load_patterns", {})
        case_rows = await self._paged("etabs_list_load_cases", {})
        combo_rows = await self._paged("etabs_list_load_combinations", {})
        assigned = {
            kind: await self._paged("etabs_get_assigned_loads", {"object_type": kind})
            for kind in ("point", "frame", "area")
        }

        issues: list[ModelIssue] = []
        grid_system, grid_issues = grids(grid_rows)
        found_sections = sections(frame_section_rows, area_section_rows, frame_details)
        found_materials, material_issues = materials(material_rows)
        found_loads, load_issues = load_set(pattern_rows, combo_rows, assigned)
        issues.extend(grid_issues)
        issues.extend(material_issues)
        issues.extend(load_issues)
        payloads: dict[str, BaseModel] = {
            "model.stories/1": stories(story_rows),
            "model.grid_system/1": grid_system,
            "model.frame_placements/1": frame_placements(frame_rows, frame_details),
            "model.area_placements/1": area_placements(area_rows, area_details, found_sections.area_sections),
            "model.sections/1": found_sections,
            "model.materials/1": found_materials,
            "model.load_set/1": found_loads,
            "model.joint_restraints/1": joint_restraints(joint_rows),
        }
        host = {
            "stories": story_rows,
            "grids": grid_rows,
            "joints": joint_rows,
            "frames": frame_rows,
            "frame_details": frame_details,
            "frame_sections": frame_section_rows,
            "areas": area_rows,
            "area_details": area_details,
            "area_sections": area_section_rows,
            "materials": material_rows,
            "patterns": pattern_rows,
            "cases": case_rows,
            "combos": combo_rows,
            "assigned": assigned,
        }
        return StateRead(payloads, status, fingerprint(host, status.object_counts), tuple(issues))

    async def _invoke(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        raw = await self._call(tool, arguments, CallEffect.READ)
        return parse_etabs_reply(dict(raw)).body

    async def _paged(self, tool: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        offset = 0
        while True:
            items, truncated = page_items(
                await self._invoke(tool, {**arguments, "offset": offset, "limit": _PAGE_LIMIT})
            )
            rows.extend(items)
            if not truncated:
                return rows
            if not items:
                raise ContractError(
                    ErrorCode.HOST_ERROR,
                    f"{tool}: the host truncated a page without rows",
                    retryable=False,
                    host_code="UNEXPECTED_REPLY",
                    host_method=tool,
                )
            offset += len(items)

    async def _details(self, tool: str, names: list[str]) -> list[dict[str, Any]]:
        if not names:
            return []
        return detail_items(await self._invoke(tool, {"names": names}))
