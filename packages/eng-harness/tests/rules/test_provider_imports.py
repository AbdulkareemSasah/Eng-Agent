"""Import isolation of the provider layer (spec 0009 AC45; plan 0009 T10b, a regression test written after its base)."""

import ast
from pathlib import Path

import eng_harness

ROOT = Path(eng_harness.__file__).parent
ALLOWED_IMPORTERS = {
    "pydantic_ai": {"providers/_llm.py"},
    "keyring": {"providers/_credentials.py"},
    "httpx2": {"providers/_http.py", "providers/_jev_format.py"},
}
FORBIDDEN_FOR_PROVIDERS = ("eng_harness.engine", "eng_harness.journal", "eng_harness.ports")


def _imported_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def _sources() -> dict[str, set[str]]:
    return {path.relative_to(ROOT).as_posix(): _imported_names(path) for path in ROOT.rglob("*.py")}


def _is_under(name: str, package: str) -> bool:
    return name == package or name.startswith(package + ".")


def test_isolation() -> None:
    sources = _sources()
    for module in {m for paths in ALLOWED_IMPORTERS.values() for m in paths} | {"providers/_factory.py"}:
        assert module in sources, f"{module} must exist (the test is not vacuous)"
    for package, allowed in ALLOWED_IMPORTERS.items():
        importers = {rel for rel, names in sources.items() if any(_is_under(n, package) for n in names)}
        assert importers == allowed, f"{package} is imported by {sorted(importers)}"
    for rel, names in sources.items():
        if rel.startswith("providers/"):
            for name in names:
                assert not any(_is_under(name, bad) for bad in FORBIDDEN_FOR_PROVIDERS), f"{rel} imports {name}"
