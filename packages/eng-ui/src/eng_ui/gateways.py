"""Choosing the gateway behind the screens (ADR-0002): the demo, or the real one when the start plan names it.

The real gateway lives in `eng_ui.harness_link`, the only module that imports eng_harness. It is imported here only
when it is chosen, so the demo app never loads the harness, though eng-harness is a declared dependency.
"""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import Mapping

from eng_ui.demo import DemoGateway
from eng_ui.demo_system import Scanner
from eng_ui.gateway import HarnessGateway

GATEWAYS = ("demo", "harness")
DEFAULT_GATEWAY = "demo"
HARNESS_HINT = (
    "the real gateway needs eng-harness, a dependency of eng-ui that is not installed here; install it with "
    "`uv sync --package eng-ui`, then start `uv run --package eng-ui eng-ui --gateway harness`"
)


class GatewayUnavailableError(Exception):
    """The chosen gateway cannot be built here; the message says why and what to do."""


def select_gateway(
    name: str, *, scanner: Scanner | None = None, environ: Mapping[str, str] | None = None
) -> HarnessGateway:
    """The gateway called ``name``: ``demo`` (in memory, every value marked demo) or ``harness`` (the real one).

    ``environ`` is passed to the LinkedGateway, so ``ENG_WORKSPACE`` in it names the workspace folder without
    relying on the user's shell; the process's environ is used when it is None.
    """
    if name == "demo":
        return DemoGateway(scanner=scanner)
    if name == "harness":
        if importlib.util.find_spec("eng_harness") is None:
            raise GatewayUnavailableError(HARNESS_HINT)
        try:
            link = importlib.import_module("eng_ui.harness_link")
        except ImportError as exc:
            raise GatewayUnavailableError(f"{HARNESS_HINT} ({exc})") from None
        gateway: HarnessGateway = link.LinkedGateway(environ=environ, scanner=scanner)
        return gateway
    raise GatewayUnavailableError(f"unknown gateway {name!r}: choose one of {', '.join(GATEWAYS)}")
