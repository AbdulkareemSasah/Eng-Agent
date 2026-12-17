from types import SimpleNamespace
from typing import Any

import pytest

from eng_ui import hosts
from eng_ui.hosts import Found, WinRegistry, match, scan


class FakeWinreg:
    """Stands in for ``winreg``: keys are paths, a missing key raises OSError like the real module."""

    def __init__(self, tree: dict[str, dict[str, dict[str, object]]]) -> None:
        self.tree = tree  # hive\\uninstall path -> sub key -> values
        self.closed = 0

    def open_key(self, key: str, sub: str) -> str:
        path = f"{key}\\{sub}"
        root = next((p for p in self.tree if path == p), None)
        if root is not None:
            return path
        parent, _, name = path.rpartition("\\")
        if parent in self.tree and name in self.tree[parent]:
            return path
        raise OSError(path)

    def query_info_key(self, key: str) -> tuple[int, int, int]:
        return (len(self.tree[key]), 0, 0)

    def enum_key(self, key: str, index: int) -> str:
        return list(self.tree[key])[index]

    def query_value_ex(self, key: str, name: str) -> tuple[object, int]:
        parent, _, sub = key.rpartition("\\")
        values = self.tree[parent][sub]
        if name not in values:
            raise OSError(name)
        return (values[name], 1)

    def close_key(self, key: Any) -> None:
        self.closed += 1

    def module(self) -> SimpleNamespace:
        """The fake under the names the real module uses."""
        return SimpleNamespace(
            HKEY_LOCAL_MACHINE="HKLM",
            HKEY_CURRENT_USER="HKCU",
            OpenKey=self.open_key,
            QueryInfoKey=self.query_info_key,
            EnumKey=self.enum_key,
            QueryValueEx=self.query_value_ex,
            CloseKey=self.close_key,
        )


UNINSTALL = r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
WOW = r"HKCU\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"


def test_scan_reads_the_uninstall_entries() -> None:
    module = FakeWinreg(
        {
            UNINSTALL: {
                "{etabs}": {
                    "DisplayName": "ETABS 22",
                    "DisplayVersion": "22.1.0",
                    "InstallLocation": r"C:\CSI\ETABS 22",
                },
                "{revit}": {"DisplayName": "Autodesk Revit 2024", "InstallLocation": r"C:\Autodesk\Revit 2024"},
                "{acad-lp}": {"DisplayName": "AutoCAD 2024 Language Pack - English"},
                "{word}": {"DisplayName": "Microsoft Word", "DisplayVersion": "16"},
                "{broken}": {"DisplayName": 5},
                "{empty}": {},
            },
            WOW: {
                "{etabs-dup}": {"DisplayName": "CSI ETABS", "DisplayVersion": "22.1.0", "InstallLocation": "x"},
                "{idea}": {"DisplayName": "IDEA StatiCa 24.0", "DisplayVersion": "24.0.3"},
            },
        }
    )
    found = scan(WinRegistry(module.module()))
    assert found == (
        Found("ETABS", "22.1.0", r"C:\CSI\ETABS 22", "etabs-mcp"),
        Found("IDEA StatiCa", "24.0.3", "", "idea-statica-mcp"),
        Found("Revit", "2024", r"C:\Autodesk\Revit 2024", "revit-mcp"),
    )
    assert module.closed > 0


class StaleWinreg(FakeWinreg):
    """Lists a sub key that is gone by the time it is opened, as when a program is uninstalled during the scan."""

    def enum_key(self, key: str, index: int) -> str:
        return "{not-there}"


def test_a_missing_sub_key_is_skipped() -> None:
    assert scan(WinRegistry(StaleWinreg({UNINSTALL: {"{gone}": {}}}).module())) == ()


@pytest.mark.parametrize(
    ("name", "version", "expected"),
    [
        ("SAFE 22", "", ("SAFE", "22", "safe-mcp")),
        ("SAP2000 25", "25.0.0", ("SAP2000", "25.0.0", "sap2000-mcp")),
        ("AutoCAD 2025 - English", "", ("AutoCAD", "2025", "")),
        ("IDEA StatiCa", "", ("IDEA StatiCa", "", "idea-statica-mcp")),
    ],
)
def test_match(name: str, version: str, expected: tuple[str, str, str]) -> None:
    hit = match(name, version, "")
    assert hit is not None
    assert (hit.program, hit.version, hit.server) == expected


@pytest.mark.parametrize(
    "name", ["Safe Exam Browser", "Revit Interoperability for Inventor", "AutoCAD 2024 Language Pack"]
)
def test_no_false_matches(name: str) -> None:
    assert match(name, "", "") is None


def test_no_registry_finds_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert scan(None) == ()

    def missing(name: str) -> object:
        raise ImportError(name)

    monkeypatch.setattr(hosts, "importlib", SimpleNamespace(import_module=missing))
    assert hosts.system_registry() is None
    monkeypatch.setattr(hosts, "importlib", SimpleNamespace(import_module=lambda name: FakeWinreg({}).module()))
    registry = hosts.system_registry()
    assert registry is not None
    assert scan(registry) == ()
