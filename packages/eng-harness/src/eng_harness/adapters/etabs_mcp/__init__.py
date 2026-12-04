"""ETABS adapter data (spec 0016 section 4.1)."""

from importlib.resources import files

from eng_harness.adapters._allowlist import Allowlist, load_allowlist

__all__ = ["etabs_mcp_allowlist"]


def etabs_mcp_allowlist() -> Allowlist:
    """Load the packaged etabs-mcp allowlist; raises `AllowlistError` when it is invalid."""
    text = files("eng_harness.adapters.etabs_mcp").joinpath("_allowlist.toml").read_text(encoding="utf-8")
    return load_allowlist(text, "etabs_mcp/_allowlist.toml")
