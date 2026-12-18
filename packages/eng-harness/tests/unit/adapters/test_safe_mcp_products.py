"""SAFE product resolution through the safe-mcp loader (plan 0017 T1; spec 0017 AC2, section 4.1)."""

import pytest
from eng_contract.errors import ContractError, ErrorCode

from eng_harness.adapters.safe_mcp._loader import safe_product_of_model


@pytest.mark.parametrize(
    "model",
    [
        "footing.FDB",
        "footing.fdb",
        "/data/footing.fdb",
        "C:\\Projects\\Tower\\raft.Fdb",
    ],
)
def test_product_by_extension(model: str) -> None:
    """AC2: `.FDB` is SAFE, whatever the case and the path separator; any other extension is
    `INVALID_ARGUMENT` (`field: model`) before any call."""
    found = safe_product_of_model(model)
    assert found.name == "SAFE"
    assert found.model_extensions == (".FDB",)
    for other in ("model.EDB", "frame.SDB", "model.XYZ"):
        with pytest.raises(ContractError) as error:
            safe_product_of_model(other)
        assert error.value.detail.code is ErrorCode.INVALID_ARGUMENT
        assert error.value.detail.field == "model"
