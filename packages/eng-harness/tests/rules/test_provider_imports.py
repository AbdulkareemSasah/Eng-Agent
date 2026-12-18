"""Import isolation of the provider layer (spec 0009 AC45 as amended by B-645).

Plan 0009 T10b; a regression test written after its base.
"""

import ast
from pathlib import Path

import eng_harness

ROOT = Path(eng_harness.__file__).parent
ALLOWED_IMPORTERS = {
    "pydantic_ai": {"providers/_llm.py"},
    "keyring": {"providers/_credentials.py"},
}
HTTPX2_IMPORTER_PREFIX = "providers/"
HTTPX2_CLIENT_MODULE = "providers/_http.py"
REQUIRED_MODULES = ("providers/_llm.py", "providers/_credentials.py", "providers/_http.py", "providers/_factory.py")
FORBIDDEN_FOR_PROVIDERS = ("eng_harness.engine", "eng_harness.journal", "eng_harness.ports")


def _imported_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def _names_async_client(func: ast.expr) -> bool:
    if isinstance(func, ast.Attribute):
        return func.attr == "AsyncClient"
    return isinstance(func, ast.Name) and func.id == "AsyncClient"


def _client_constructions(path: Path) -> int:
    """Count calls of `X.AsyncClient(...)` or a bare `AsyncClient(...)` in the module."""
    return sum(
        1
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and _names_async_client(node.func)
    )


def _sources() -> dict[str, set[str]]:
    return {path.relative_to(ROOT).as_posix(): _imported_names(path) for path in ROOT.rglob("*.py")}


def _is_under(name: str, package: str) -> bool:
    return name == package or name.startswith(package + ".")


def test_isolation() -> None:
    sources = _sources()
    for module in REQUIRED_MODULES:
        assert module in sources, f"{module} must exist (the test is not vacuous)"
    for package, allowed in ALLOWED_IMPORTERS.items():
        importers = {rel for rel, names in sources.items() if any(_is_under(n, package) for n in names)}
        assert importers == allowed, f"{package} is imported by {sorted(importers)}"
    httpx2_importers = {rel for rel, names in sources.items() if any(_is_under(n, "httpx2") for n in names)}
    assert httpx2_importers, "httpx2 must be imported by the provider layer (the test is not vacuous)"
    assert HTTPX2_CLIENT_MODULE in httpx2_importers, f"{HTTPX2_CLIENT_MODULE} must import httpx2"
    for rel in sorted(httpx2_importers):
        assert rel.startswith(HTTPX2_IMPORTER_PREFIX), f"httpx2 is imported by {rel}"
    constructions = {rel: _client_constructions(ROOT / rel) for rel in sources}
    assert constructions[HTTPX2_CLIENT_MODULE] >= 1, f"{HTTPX2_CLIENT_MODULE} must construct AsyncClient"
    for rel, count in constructions.items():
        if rel != HTTPX2_CLIENT_MODULE:
            assert count == 0, f"{rel} constructs AsyncClient"
    for rel, names in sources.items():
        if rel.startswith("providers/"):
            for name in names:
                assert not any(_is_under(name, bad) for bad in FORBIDDEN_FOR_PROVIDERS), f"{rel} imports {name}"
