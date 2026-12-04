"""Load the packaged safe-mcp allowlist and resolve SAFE model files (plan 0017 T1; spec 0017 4.1, 4.3).

The product map is data, not branches: resolution reuses the CSI product registry (`product_of_model`),
which holds the extension map, pinned to the `SAFE` server product. This module names no product branch
and no model extension, so the shared-module product scan stays green (spec 0008 AC2).
"""

from importlib.resources import files

from eng_harness.adapters._allowlist import Allowlist, load_allowlist
from eng_harness.adapters.csi.products import ProductProfile, product_of_model

__all__ = ["safe_mcp_allowlist", "safe_product_of_model"]

_SAFE_PRODUCT = "SAFE"  # the one product the safe-mcp server drives (spec 0017 section 4.1)


def safe_mcp_allowlist() -> Allowlist:
    """Load the packaged safe-mcp allowlist; raises `AllowlistError` when it is invalid."""
    text = files("eng_harness.adapters.safe_mcp").joinpath("_allowlist.toml").read_text(encoding="utf-8")
    return load_allowlist(text, "safe_mcp/_allowlist.toml")


def safe_product_of_model(model: str) -> ProductProfile:
    """The `SAFE` profile of a model file; `INVALID_ARGUMENT` (`field: model`) for anything but `.FDB`.

    Args:
        model: The model file name or path; either path separator and any letter case of the extension.

    Raises:
        ContractError: `INVALID_ARGUMENT` for an unknown extension, or for a model of another product.
    """
    return product_of_model(model, _SAFE_PRODUCT)
