"""SAP2000 adapter data (spec 0018 section 4.1)."""

from importlib.resources import files

from eng_harness.adapters._allowlist import Allowlist, load_allowlist
from eng_harness.adapters.csi.products import ProductProfile, product_of_model

__all__ = ["sap2000_mcp_allowlist", "sap2000_product_of_model"]

_SAP2000_PRODUCT = "SAP2000"  # the one product the sap2000-mcp server drives (spec 0018 section 4.1)


def sap2000_mcp_allowlist() -> Allowlist:
    """Load the packaged sap2000-mcp allowlist; raises `AllowlistError` when it is invalid."""
    text = files("eng_harness.adapters.sap2000_mcp").joinpath("_allowlist.toml").read_text(encoding="utf-8")
    return load_allowlist(text, "sap2000_mcp/_allowlist.toml")


def sap2000_product_of_model(model: str) -> ProductProfile:
    """The `SAP2000` profile of a model file; `INVALID_ARGUMENT` (`field: model`) for anything but `.SDB`.

    Args:
        model: The model file name or path; either path separator and any letter case of the extension.

    Raises:
        ContractError: `INVALID_ARGUMENT` for an unknown extension, or for a model of another product.
    """
    return product_of_model(model, _SAP2000_PRODUCT)
