"""Column workflow, rule and point source restrictions (spec 0013 AC2; spec 0001 4.1.2).

The scan is the one of the edit-cycle module test (the scan of `test_block_modules.py`, no numeric literal except an
integer index, a `len` comparison and the integer `version=` of a declaration, no `while`, no I/O call).
"""

import ast
import importlib.util
from pathlib import Path
from types import ModuleType

SRC = Path(__file__).resolve().parents[2] / "src" / "eng_harness"


def _edit_cycle_scan() -> ModuleType:
    """`test_edit_cycle_modules.py`, loaded by path (importing it by name would make mypy see it twice)."""
    spec = importlib.util.spec_from_file_location(
        "edit_cycle_scan", Path(__file__).with_name("test_edit_cycle_modules.py")
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_modules_follow_block_rules() -> None:
    scan = _edit_cycle_scan()
    folder = SRC / "workflows" / "column_design"
    required = {"__init__.py", "_cycle.py", "_points.py", "_requests.py"}
    assert required <= {path.name for path in folder.glob("*.py")}, "column workflow modules are missing"
    for path in [*sorted(folder.glob("*.py")), SRC / "rules" / "column_design.py"]:
        source = path.read_text(encoding="utf-8")
        found = scan._scan()(source)
        assert found == [], (path.name, found)
        tree = ast.parse(source)
        assert scan._literals(tree) == [], path.name
        calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        assert calls & scan.IO_CALLS == set(), path.name
