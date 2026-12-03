"""Block-code rules for the footing workflow and its companions (spec 0010 AC2)."""

import ast
import importlib.util
from collections.abc import Callable
from pathlib import Path

from eng_harness.rules import footing as rules
from eng_harness.workflows import isolated_footing


def _edit_cycle_helpers() -> tuple[Callable[[ast.AST], list[int]], Callable[[], Callable[[str], list[str]]]]:
    spec = importlib.util.spec_from_file_location(
        "edit_cycle_module_rules", Path(__file__).with_name("test_edit_cycle_modules.py")
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._literals, module._scan


def test_modules_follow_block_rules() -> None:
    folder = Path(isolated_footing.__file__).resolve().parent
    source = (folder / "__init__.py").read_text(encoding="utf-8")
    assert any(
        isinstance(node, ast.AsyncFunctionDef) and node.name == "isolated_footing_design"
        for node in ast.parse(source).body
    ), "isolated_footing_design is missing from its specified module"

    literals, load_scan = _edit_cycle_helpers()
    scan = load_scan()
    for path in (*sorted(folder.glob("*.py")), Path(rules.__file__)):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        assert scan(source) == [], path.name
        assert literals(tree) == [], path.name
        calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        assert calls.isdisjoint({"open", "input", "print"}), path.name
