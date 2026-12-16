"""Choosing the gateway behind the screens (ADR-0002, Proposed): the demo by default, the real one on request.

The real gateway lives in `eng_ui.harness_link`, the only module that imports eng_harness. It is imported here only
when it is chosen, so the demo app runs without the optional `harness` extra.
"""

from __future__ import annotations

import importlib
import importlib.util

from eng_ui.demo import DemoGateway
from eng_ui.demo_system import Scanner
from eng_ui.gateway import HarnessGateway

GATEWAYS = ("demo", "harness")
DEFAULT_GATEWAY = "demo"
EXTRA_HINT = (
    "the real gateway needs the optional extra eng-ui[harness]; start it with "
    "`uv run --package eng-ui --extra harness eng-ui --gateway harness`"
)


class GatewayUnavailableError(Exception):
    """The chosen gateway cannot be built here; the message says why and what to do."""


def select_gateway(name: str, *, scanner: Scanner | None = None) -> HarnessGateway:
    """The gateway called ``name``: ``demo`` (in memory, every value marked demo) or ``harness`` (the real one)."""
    if name == "demo":
        return DemoGateway(scanner=scanner)
    if name == "harness":
        if importlib.util.find_spec("eng_harness") is None:
            raise GatewayUnavailableError(EXTRA_HINT)
        try:
            link = importlib.import_module("eng_ui.harness_link")
        except ImportError as exc:
            raise GatewayUnavailableError(f"{EXTRA_HINT} ({exc})") from None
        gateway: HarnessGateway = link.LinkedGateway(scanner=scanner)
        return gateway
    raise GatewayUnavailableError(f"unknown gateway {name!r}: choose one of {', '.join(GATEWAYS)}")
