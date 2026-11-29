"""Availability of the workflow catalog that `search` consults (spec 0015 section 4.5.1, AC16).

Purpose: `catalog_status` reports `available` only when the workflow registry module can be located, and
`unavailable` otherwise, so `search` records the true state of the catalog in this build.
Errors: none; a broken parent package reads as `unavailable`.
"""

import importlib.util
from typing import Literal

__all__ = ["catalog_status"]

_REGISTRY_MODULE = "eng_harness.workflows.registry"
"""The module of the workflow registry whose absence makes the catalog unavailable (spec 0015 section 4.5.1)."""


def catalog_status() -> Literal["available", "unavailable"]:
    """`available` when the workflow registry module can be found in this build, else `unavailable`."""
    try:
        spec = importlib.util.find_spec(_REGISTRY_MODULE)
    except ImportError:
        return "unavailable"
    return "available" if spec is not None else "unavailable"
