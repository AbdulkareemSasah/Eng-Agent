"""IDEA StatiCa gap registry: version-unsupported refusals (plan 0020 T6; spec 0020 AC2, section 4.4)."""

import pytest

from eng_harness.adapters.idea_statica_mcp import idea_statica_mcp_allowlist
from eng_harness.adapters.idea_statica_mcp._gaps import (
    SIGN_CONVERSION_GAP_ID,
    gap_reason,
    raise_sign_conversion_gap,
    refuse_tool,
    unsupported_tools,
)
from eng_harness.errors import NotImplementedGap


def test_version_unsupported_gaps_carry_coverage_reasons() -> None:
    """Section 4.4: unsupported tools raise NotImplementedGap with the recorded gaps.toml reason."""
    legacy = idea_statica_mcp_allowlist("legacy21")
    reason = gap_reason("idea_list_templates", legacy)
    assert reason is not None
    assert "template catalog" in reason
    with pytest.raises(NotImplementedGap) as caught:
        refuse_tool("idea_list_templates", legacy)
    assert "idea_list_templates" in str(caught.value)
    assert caught.value.evidence == ("idea_list_templates",)

    # The same tool is served on rest, so it has no gap there.
    rest = idea_statica_mcp_allowlist("rest")
    assert gap_reason("idea_list_templates", rest) is None
    with pytest.raises(KeyError):
        refuse_tool("idea_list_templates", rest)

    # Every legacy21 refusal is listed; a served tool never is.
    refused = unsupported_tools(legacy)
    assert "idea_export_report" in refused
    assert "idea_set_load_effects" not in refused
    assert "idea_create_connection_from_joint" in refused


def test_sign_conversion_gap_named() -> None:
    """T7a precursor: an ETABS-to-IDEA sign/axis conversion is an explicit NOT_IMPLEMENTED gap."""
    with pytest.raises(NotImplementedGap) as caught:
        raise_sign_conversion_gap()
    assert caught.value.evidence == (SIGN_CONVERSION_GAP_ID,)
    assert "no sign flip" in str(caught.value)
