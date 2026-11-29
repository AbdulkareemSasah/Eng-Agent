"""Mutation scope guards: spec sections named in the plans must be listed in [tool.eng-gate] r1_modules (plan 0014 T10; amendment B-601, decision D-46; spec 0014 section 9)."""

import tomllib
from pathlib import Path, PurePosixPath

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = PACKAGE_ROOT / "pyproject.toml"

# Spec 0014 section 9: "mutation testing on adapters/idea/_errors.py, _stub.py, _verdicts.py, _loads.py and _reconcile.py (R1)".
SPEC_0014_SECTION_9 = (
    "src/eng_harness/adapters/idea/_errors.py",
    "src/eng_harness/adapters/idea/_stub.py",
    "src/eng_harness/adapters/idea/_verdicts.py",
    "src/eng_harness/adapters/idea/_loads.py",
    "src/eng_harness/adapters/idea/_reconcile.py",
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
