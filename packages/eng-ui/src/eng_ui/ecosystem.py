"""The parts of the Eng-Agent platform and where each one meets this interface.

The commits are the ones this interface's demo data was read from on 2026-12-16. Once linked, the harness reports the
versions it runs with; the commit column then says which build the interface was checked against.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class PartKind(StrEnum):
    ENGINE = "engine"  # the harness this interface drives
    SERVER = "server"  # an MCP server that drives a program
    LIBRARY = "library"  # runs as a command or a library, no program open
    ADDIN = "addin"  # runs inside a program, started by the engineer there
    CONTENT = "content"  # instructions or code clauses the agent reads


class Link(StrEnum):
    """How far the interface reaches the part today."""

    LINKED = "linked"  # the interface manages it (demo data until the harness is linked)
    SHOWN = "shown"  # its outputs show in the interface; the interface does not start it
    OUTSIDE = "outside"  # used in its program, outside the agent; listed so the whole platform is in one place


@dataclass(frozen=True)
class Part:
    part_id: str
    name: str
    kind: PartKind
    repo: str
    commit: str
    link: Link
    route: str  # where the interface shows it
    program: str = ""  # the program it works with, if any


PARTS: tuple[Part, ...] = (
    Part("eng-harness", "eng-harness", PartKind.ENGINE, "AbdulkareemSasah/Eng-Agent", "f013e7cb", Link.LINKED, "/"),
    Part(
        "structural-codes",
        "structural-codes",
        PartKind.CONTENT,
        "AbdulkareemSasah/Eng-Agent",
        "f013e7cb",
        Link.SHOWN,
        "/workflows",
    ),
    Part(
        "etabs-mcp",
        "etabs-mcp",
        PartKind.SERVER,
        "AbdulkareemSasah/etabs-mcp",
        "cfa7b2b",
        Link.LINKED,
        "/connectors/etabs-mcp",
        "ETABS",
    ),
    Part(
        "safe-mcp",
        "safe-mcp",
        PartKind.SERVER,
        "AbdulkareemSasah/safe-mcp",
        "4e07f75",
        Link.LINKED,
        "/connectors/safe-mcp",
        "SAFE",
    ),
    Part(
        "sap2000-mcp",
        "sap2000-mcp",
        PartKind.SERVER,
        "AbdulkareemSasah/sap2000-mcp",
        "251c68e",
        Link.LINKED,
        "/connectors/sap2000-mcp",
        "SAP2000",
    ),
    Part(
        "revit-mcp",
        "revit-mcp",
        PartKind.SERVER,
        "AbdulkareemSasah/revit-mcp",
        "f07b31e",
        Link.LINKED,
        "/connectors/revit-mcp",
        "Revit",
    ),
    Part(
        "idea-statica-mcp",
        "idea-statica-mcp",
        PartKind.SERVER,
        "AbdulkareemSasah/idea-statica-mcp",
        "e3a3872",
        Link.LINKED,
        "/connectors/idea-statica-mcp",
        "IDEA StatiCa",
    ),
    Part(
        "dxf-mcp",
        "dxf-mcp",
        PartKind.SERVER,
        "AbdulkareemSasah/dxf-mcp",
        "2811d76",
        Link.LINKED,
        "/connectors/dxf-mcp",
        "AutoCAD",
    ),
    Part(
        "eng-skills", "eng-skills", PartKind.CONTENT, "AbdulkareemSasah/eng-skills", "c8ce35d", Link.LINKED, "/skills"
    ),
    Part(
        "sasaah-calc-note",
        "sasaah-calc-note (calcnote)",
        PartKind.LIBRARY,
        "AbdulkareemSasah/sasaah-calc-note",
        "1c7ef78",
        Link.SHOWN,
        "/projects",
        "ETABS, SAFE",
    ),
    Part(
        "sasaah-design-core",
        "sasaah-design-core (sasaah-design)",
        PartKind.LIBRARY,
        "AbdulkareemSasah/sasaah-design-core",
        "0fc14ae",
        Link.OUTSIDE,
        "/ecosystem",
    ),
    Part(
        "sasaah-studio-revit",
        "Sasaah Studio for Revit",
        PartKind.ADDIN,
        "AbdulkareemSasah/sasaah-studio-revit",
        "ae9648a",
        Link.OUTSIDE,
        "/ecosystem",
        "Revit",
    ),
    Part(
        "sasaah-studio-autocad",
        "Sasaah Studio for AutoCAD",
        PartKind.ADDIN,
        "AbdulkareemSasah/sasaah-studio-autocad",
        "780fccf",
        Link.OUTSIDE,
        "/ecosystem",
        "AutoCAD",
    ),
    Part(
        "synapse",
        "Synapse",
        PartKind.ADDIN,
        "AbdulkareemSasah/Synapse",
        "817934c",
        Link.OUTSIDE,
        "/ecosystem",
        "Revit, ETABS",
    ),
    Part(
        "sasaah",
        "Sasaah",
        PartKind.ADDIN,
        "AbdulkareemSasah/Sasaah",
        "0226185",
        Link.OUTSIDE,
        "/ecosystem",
        "Revit, ETABS, SAFE, SAP2000, AutoCAD",
    ),
)


def part(part_id: str) -> Part | None:
    return next((p for p in PARTS if p.part_id == part_id), None)
