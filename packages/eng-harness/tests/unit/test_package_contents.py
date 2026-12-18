"""The built wheel holds no test code (plan 0002 T4; spec 0002 AC35)."""

import asyncio
import shutil
import zipfile
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2]


async def _build_wheel(uv: str, out_dir: Path) -> int:
    process = await asyncio.create_subprocess_exec(
        uv,
        "build",
        "--wheel",
        "--out-dir",
        str(out_dir),
        str(PACKAGE_ROOT),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    return await asyncio.wait_for(process.wait(), 300)


def test_fakes_not_shipped(tmp_path: Path) -> None:
    fake = PACKAGE_ROOT / "tests" / "fakes" / "sasaah_csi"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    uv = shutil.which("uv")
    assert uv is not None
    assert asyncio.run(_build_wheel(uv, tmp_path)) == 0
    wheels = list(tmp_path.glob("eng_harness-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as wheel:
        names = wheel.namelist()
    assert any(n.startswith("eng_harness/") for n in names)
    assert not [n for n in names if {"tests", "fakes", "sasaah_csi"} & set(n.split("/"))]


def _built_wheel_names(tmp_path: Path) -> list[str]:
    uv = shutil.which("uv")
    assert uv is not None
    assert asyncio.run(_build_wheel(uv, tmp_path)) == 0
    wheels = list(tmp_path.glob("eng_harness-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as wheel:
        names = wheel.namelist()
    assert any(n.startswith("eng_harness/") for n in names)
    return names


def test_revit_fake_not_shipped(tmp_path: Path) -> None:
    """AC30: the synthetic Revit fake under tests/ is never part of the built wheel."""
    fake = PACKAGE_ROOT / "tests" / "fakes" / "sasaah_revit"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    names = _built_wheel_names(tmp_path)
    assert not [n for n in names if {"tests", "fakes", "sasaah_revit"} & set(n.split("/"))]


def test_idea_fake_not_shipped(tmp_path: Path) -> None:
    fake = PACKAGE_ROOT / "tests" / "fakes" / "sasaah_idea"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    names = _built_wheel_names(tmp_path)
    assert not [n for n in names if {"tests", "fakes", "sasaah_idea"} & set(n.split("/"))]


def test_etabs_fake_not_shipped(tmp_path: Path) -> None:
    """AC18: the synthetic etabs-mcp fake under tests/ is never part of the built wheel."""
    fake = PACKAGE_ROOT / "tests" / "fakes" / "etabs_mcp"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    names = _built_wheel_names(tmp_path)
    # All three components: the shipped adapter package also names etabs_mcp.
    assert not [n for n in names if {"tests", "fakes", "etabs_mcp"} <= set(n.split("/"))]


def test_idea_statica_fake_not_shipped(tmp_path: Path) -> None:
    """AC18: the synthetic idea-statica-mcp fake under tests/ is never part of the built wheel."""
    fake = PACKAGE_ROOT / "tests" / "fakes" / "idea_statica"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    names = _built_wheel_names(tmp_path)
    # All three components: the shipped adapter package also names idea_statica.
    assert not [n for n in names if {"tests", "fakes", "idea_statica"} <= set(n.split("/"))]


def test_sap2000_fake_not_shipped(tmp_path: Path) -> None:
    """AC23: the synthetic sap2000-mcp fake under tests/ is never part of the built wheel."""
    fake = PACKAGE_ROOT / "tests" / "fakes" / "sap2000_mcp"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    names = _built_wheel_names(tmp_path)
    # All three components: the shipped adapter package also names sap2000_mcp.
    assert not [n for n in names if {"tests", "fakes", "sap2000_mcp"} <= set(n.split("/"))]


def test_revit_mcp_no_fakes_shipped(tmp_path: Path) -> None:
    """AC25 (plan 0019 T2): the synthetic revit-mcp fake under tests/ is never part of the built wheel."""
    fake = PACKAGE_ROOT / "tests" / "fakes" / "revit_mcp"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    names = _built_wheel_names(tmp_path)
    assert "eng_harness/adapters/revit/_allowlist_mcp.toml" in names
    # All three components: the shipped adapter package also names revit.
    assert not [n for n in names if {"tests", "fakes", "revit_mcp"} <= set(n.split("/"))]


def test_generic_fake_not_shipped(tmp_path: Path) -> None:
    """AC14 (plan 0022 T2): the synthetic generic-mcp fake under tests/ is never part of the built wheel."""
    fake = PACKAGE_ROOT / "tests" / "fakes" / "generic_mcp"
    assert (fake / "server.py").is_file()
    assert (fake / "schemas.json").is_file()
    assert (fake / "profile.toml").is_file()
    names = _built_wheel_names(tmp_path)
    # All three components: the shipped adapter package also names generic_mcp.
    assert not [n for n in names if {"tests", "fakes", "generic_mcp"} <= set(n.split("/"))]
