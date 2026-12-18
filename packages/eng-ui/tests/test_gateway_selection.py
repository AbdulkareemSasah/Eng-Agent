"""Choosing the gateway (ADR-0002): the demo by default, the real one only on request, and the demo app never needing
the harness, though eng-harness is a declared dependency. These tests run with eng_harness unimportable (conftest)."""

import ast
import re
import tomllib
from pathlib import Path

import pytest
from nicegui.testing.user import User

import eng_ui
from eng_ui import app
from eng_ui.demo import DemoGateway
from eng_ui.gateways import GatewayUnavailableError, select_gateway

pytestmark = pytest.mark.anyio

SRC = Path(eng_ui.__file__).parent
PYPROJECT = SRC.parents[1] / "pyproject.toml"


def _imports_harness(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "eng_harness" for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "eng_harness":
            return True
    return False


def test_only_the_harness_link_imports_the_harness() -> None:
    found = {p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py") if _imports_harness(p)}
    assert found == {"harness_link.py"}


def test_the_harness_is_not_importable_in_these_tests() -> None:
    with pytest.raises(ImportError):
        __import__("eng_harness")


async def test_the_demo_app_starts_without_the_harness(user: User) -> None:
    await user.open("/")
    await user.should_see(marker="top-bar")


def test_the_gateway_option_is_automatic_by_default() -> None:
    assert app.parse_args([]).gateway is None  # no fixed default: eng_ui.launch.choose_start decides (lane 15)
    assert isinstance(select_gateway("demo"), DemoGateway)


def test_the_harness_and_the_contract_are_declared_dependencies() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    names = {re.split(r"[\s;\[<>=!~]", d, maxsplit=1)[0] for d in project["project"]["dependencies"]}
    assert {"eng-harness", "eng-contract"} <= names
    assert "harness" not in project["project"].get("optional-dependencies", {})
    sources = project["tool"]["uv"]["sources"]
    assert sources["eng-harness"] == {"workspace": True}
    assert sources["eng-contract"] == {"workspace": True}


def test_the_real_gateway_without_the_harness_installed_is_a_clear_refusal() -> None:
    with pytest.raises(GatewayUnavailableError) as caught:
        select_gateway("harness")
    text = str(caught.value)
    assert "eng-harness" in text
    assert "uv sync" in text
    assert "--extra" not in text


def test_an_unknown_gateway_is_refused() -> None:
    with pytest.raises(GatewayUnavailableError, match="unknown gateway"):
        select_gateway("nope")


def test_main_says_so_without_a_traceback(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A workspace holding harness.toml makes the plan harness, so main tries the real gateway (unavailable here)
    # and stops with a clear message. ENG_UI_HOME stays under tmp_path: the owner's app data is never read.
    workspace = tmp_path / "job"
    workspace.mkdir()
    (workspace / "harness.toml").write_text('name = "test"\n', encoding="utf-8")
    monkeypatch.setenv("ENG_WORKSPACE", str(workspace))
    monkeypatch.setenv("ENG_UI_HOME", str(tmp_path / "ui-home"))
    with pytest.raises(SystemExit) as stopped:
        app.main(["--gateway", "harness", "--browser"])
    assert stopped.value.code == 2
    err = capsys.readouterr().err
    assert "eng-harness" in err
    assert "Traceback" not in err
