"""Mutation scope guards: the modules spec sections name must be in [tool.eng-gate] r1_modules.

Plan 0014 T10, plan 0011 T16, plan 0008 T10, plan 0012 T8, plan 0017 T12 and plan 0019 T15; amendment B-601,
decision D-46; spec 0014 section 9, spec 0011 section 9, spec 0008 section 9, spec 0012 section 9, spec 0017
section 9 and spec 0019 section 9.
"""

import tomllib
from pathlib import Path, PurePosixPath

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = PACKAGE_ROOT / "pyproject.toml"

# Spec 0014 section 9: "mutation testing on adapters/idea/_errors.py, _stub.py, _verdicts.py, _loads.py and
# _reconcile.py (R1)".
SPEC_0014_SECTION_9 = (
    "src/eng_harness/adapters/idea/_errors.py",
    "src/eng_harness/adapters/idea/_stub.py",
    "src/eng_harness/adapters/idea/_verdicts.py",
    "src/eng_harness/adapters/idea/_loads.py",
    "src/eng_harness/adapters/idea/_reconcile.py",
)

# Spec 0002 section 9: "mutation testing on `adapters/_errors.py`, `adapters/csi/_errors.py`,
# `adapters/csi/_reconcile.py`, `adapters/_args.py`, `servers/_buildcheck.py`, `servers/_hostlock.py` and
# `servers/_guard.py` (R1)".
SPEC_0002_SECTION_9 = (
    "src/eng_harness/adapters/_errors.py",
    "src/eng_harness/adapters/csi/_errors.py",
    "src/eng_harness/adapters/csi/_reconcile.py",
    "src/eng_harness/adapters/_args.py",
    "src/eng_harness/servers/_buildcheck.py",
    "src/eng_harness/servers/_hostlock.py",
    "src/eng_harness/servers/_guard.py",
)

# Spec 0011 section 9: "mutation testing on adapters/revit/_errors.py, _reconcile.py, _edits.py, _units.py and
# calcs/frame_element_map.py (R1)".
SPEC_0011_SECTION_9 = (
    "src/eng_harness/adapters/revit/_errors.py",
    "src/eng_harness/adapters/revit/_reconcile.py",
    "src/eng_harness/adapters/revit/_edits.py",
    "src/eng_harness/adapters/revit/_units.py",
    "src/eng_harness/calcs/frame_element_map.py",
)

# Spec 0008 section 9: "mutation testing on `products/_safe_loads.py`, `_tables.py` and the SAFE reconcile rules (R1)".
# The SAFE reconcile rules are in adapters/csi/_reconcile.py; that module is not listed here because plan 0002 T24
# adds it to r1_modules (plan 0008 T10), so the guard does not name it until that task has landed.
SPEC_0008_SECTION_9 = (
    "src/eng_harness/adapters/csi/products/_safe_loads.py",
    "src/eng_harness/adapters/csi/_tables.py",
)

# Spec 0012 section 9: "mutation testing on `products/_sap2000.py` and the add-frame reconcile rule (R1)".
# The add-frame reconcile rule is in adapters/csi/_reconcile.py; that module is not listed here because plan 0002 T24
# adds it to r1_modules (plan 0012 T8), so the guard does not name it until that task has landed.
SPEC_0012_SECTION_9 = ("src/eng_harness/adapters/csi/products/_sap2000.py",)

# Spec 0017 section 9: "mutation testing on `adapters/safe_mcp/_edits.py`, `_reconcile.py` and the read-back
# rules (R1)". The read-back rules are not a module of their own; plan 0017 T12 names the two modules only.
SPEC_0017_SECTION_9 = (
    "src/eng_harness/adapters/safe_mcp/_edits.py",
    "src/eng_harness/adapters/safe_mcp/_reconcile.py",
)

# Spec 0019 section 9: "mutation testing on `_errors_mcp.py`, `_edits_mcp.py`, `_units_mcp.py` and
# `_reconcile_mcp.py` (R1)".
SPEC_0019_SECTION_9 = (
    "src/eng_harness/adapters/revit/_errors_mcp.py",
    "src/eng_harness/adapters/revit/_edits_mcp.py",
    "src/eng_harness/adapters/revit/_units_mcp.py",
    "src/eng_harness/adapters/revit/_reconcile_mcp.py",
)


def _r1_modules() -> list[str]:
    with PYPROJECT.open("rb") as handle:
        data = tomllib.load(handle)
    modules = data["tool"]["eng-gate"]["r1_modules"]
    assert isinstance(modules, list)
    return [str(item) for item in modules]


def test_spec_0014_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0014_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"


def test_spec_0002_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0002_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"


def test_spec_0011_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0011_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"


def test_spec_0008_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0008_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"


def test_spec_0012_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0012_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"


def test_spec_0017_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0017_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"


def test_spec_0019_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0019_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"


# Spec 0020 section 9 (plan 0020 T11): mutation testing on the idea-statica-mcp R1 modules
# `adapters/idea_statica_mcp/_errors.py`, `_verdicts.py`, `_loads.py`, `_calculate.py`, `_reconcile.py` and
# `_session_ops.py`.
SPEC_0020_SECTION_9 = (
    "src/eng_harness/adapters/idea_statica_mcp/_errors.py",
    "src/eng_harness/adapters/idea_statica_mcp/_verdicts.py",
    "src/eng_harness/adapters/idea_statica_mcp/_loads.py",
    "src/eng_harness/adapters/idea_statica_mcp/_calculate.py",
    "src/eng_harness/adapters/idea_statica_mcp/_reconcile.py",
    "src/eng_harness/adapters/idea_statica_mcp/_session_ops.py",
)


def test_spec_0020_section_9_modules_in_r1() -> None:
    r1 = _r1_modules()
    for module in SPEC_0020_SECTION_9:
        assert (PACKAGE_ROOT / module).is_file(), f"{module} does not exist"
        matching = [glob for glob in r1 if PurePosixPath(module).full_match(glob)]
        assert matching, f"{module} is not matched by any [tool.eng-gate] r1_modules glob: {r1}"
