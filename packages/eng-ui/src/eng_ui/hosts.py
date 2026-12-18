"""Find the engineering programs installed on this computer, read only.

On Windows the programs' uninstall entries in the registry are read (``winreg``, standard library): display name,
version and install folder. Nothing is written, no program is started and no harness file is touched. On another
system, or when the registry cannot be read, the scan finds nothing and says so.

Which program each server drives comes from ADR-0037 (one standalone server per host program); AutoCAD has none,
since ``dxf-mcp`` reads DXF files without it.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Protocol

UNINSTALL_KEYS = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
)

# program, display-name pattern, server that drives it ("" when none)
PROGRAMS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("ETABS", re.compile(r"^(?:CSI\s+)?ETABS\b", re.IGNORECASE), "etabs-mcp"),
    ("SAFE", re.compile(r"^(?:CSI\s+)?SAFE\b"), "safe-mcp"),
    ("SAP2000", re.compile(r"^(?:CSI\s+)?SAP2000\b", re.IGNORECASE), "sap2000-mcp"),
    ("Revit", re.compile(r"^(?:Autodesk\s+)?Revit\s+\d{4}$", re.IGNORECASE), "revit-mcp"),
    ("AutoCAD", re.compile(r"^(?:Autodesk\s+)?AutoCAD\s+\d{4}\b(?!.*\bLanguage Pack\b)", re.IGNORECASE), ""),
    ("IDEA StatiCa", re.compile(r"^IDEA\s+StatiCa\b", re.IGNORECASE), "idea-statica-mcp"),
)

_YEAR_OR_VERSION = re.compile(r"\b(\d{2,4}(?:\.\d+)*)\b")


class Registry(Protocol):
    """What the scan needs from the registry, so a test can stand in for it."""

    def roots(self) -> tuple[Any, ...]: ...
    def open(self, key: Any, sub_key: str) -> Any: ...
    def count(self, key: Any) -> int: ...
    def child(self, key: Any, index: int) -> str: ...
    def value(self, key: Any, name: str) -> object: ...
    def close(self, key: Any) -> None: ...


class WinRegistry:
    """``Registry`` over the ``winreg`` module (or any object with its names)."""

    def __init__(self, module: Any) -> None:
        self._m = module

    def roots(self) -> tuple[Any, ...]:
        return (self._m.HKEY_LOCAL_MACHINE, self._m.HKEY_CURRENT_USER)

    def open(self, key: Any, sub_key: str) -> Any:
        return self._m.OpenKey(key, sub_key)

    def count(self, key: Any) -> int:
        return int(self._m.QueryInfoKey(key)[0])

    def child(self, key: Any, index: int) -> str:
        return str(self._m.EnumKey(key, index))

    def value(self, key: Any, name: str) -> object:
        return self._m.QueryValueEx(key, name)[0]

    def close(self, key: Any) -> None:
        self._m.CloseKey(key)


@dataclass(frozen=True)
class Found:
    program: str
    version: str
    path: str
    server: str


def system_registry() -> Registry | None:
    """The Windows registry, or ``None`` on a system without one."""
    try:
        module = importlib.import_module("winreg")
    except ImportError:
        return None
    return WinRegistry(module)


def _text(reg: Registry, key: Any, name: str) -> str:
    try:
        value = reg.value(key, name)
    except OSError:
        return ""
    return value.strip() if isinstance(value, str) else ""


def _entries(reg: Registry) -> Iterator[tuple[str, str, str]]:
    for hive in reg.roots():
        for path in UNINSTALL_KEYS:
            try:
                root = reg.open(hive, path)
            except OSError:
                continue
            try:
                for index in range(reg.count(root)):
                    try:
                        sub = reg.open(root, reg.child(root, index))
                    except OSError:
                        continue
                    try:
                        yield (
                            _text(reg, sub, "DisplayName"),
                            _text(reg, sub, "DisplayVersion"),
                            _text(reg, sub, "InstallLocation"),
                        )
                    finally:
                        reg.close(sub)
            finally:
                reg.close(root)


def match(display_name: str, display_version: str, location: str) -> Found | None:
    """The program an uninstall entry belongs to, or ``None`` when it is none of the supported ones."""
    for program, pattern, server in PROGRAMS:
        if pattern.search(display_name):
            version = display_version
            if not version:
                years = _YEAR_OR_VERSION.findall(display_name)
                version = years[-1] if years else ""
            return Found(program, version, location, server)
    return None


def scan(reg: Registry | None) -> tuple[Found, ...]:
    """Every supported program the registry lists, once per program and version, sorted."""
    if reg is None:
        return ()
    found: dict[tuple[str, str], Found] = {}
    for name, version, location in _entries(reg):
        hit = match(name, version, location)
        if hit is not None:
            found.setdefault((hit.program, hit.version), hit)
    return tuple(sorted(found.values(), key=lambda f: (f.program, f.version)))
