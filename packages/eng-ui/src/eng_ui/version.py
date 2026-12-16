"""This copy's version, from the installed package."""

from __future__ import annotations

from importlib import metadata


def app_version() -> str:
    try:
        return metadata.version("eng-ui")
    except metadata.PackageNotFoundError:
        return "unknown"
