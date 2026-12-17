"""The Revit update started from the app (lane 15): its Revit file and column design reach the harness's start."""

from pathlib import Path

from eng_harness.testing import write_kit_config

from eng_ui.gateway import PermissionMode
from eng_ui.harness_link import LinkedGateway


def test_the_revit_update_says_what_it_still_needs(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    write_kit_config(root)
    etabs = root / "villa.EDB"
    etabs.write_bytes(b"synthetic")
    revit = root / "villa.rvt"
    revit.write_bytes(b"synthetic")
    gw = LinkedGateway({"ENG_WORKSPACE": str(root)})

    def refusal(**inputs: str) -> str:
        return gw.start_refusal("column_revit_update", "", str(etabs), PermissionMode.PRODUCTION, {}, [], inputs=inputs)

    assert refusal() == "give the Revit model file"
    assert refusal(second_model_file=str(revit)) == "choose the column design to update"
    assert "is not an accepted column design" in refusal(
        second_model_file=str(revit), from_run="run_01ARZ3NDEKTSV4RRFFQ69G5FAV"
    )
    assert not (root / "results").exists() or not any((root / "results").iterdir())  # a check stores nothing
