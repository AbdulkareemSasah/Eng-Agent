"""Revit-MCP structured reply envelopes (plan 0019 T3; spec 0019 AC5)."""

from typing import Any

import pytest
from eng_contract.errors import ContractError, ErrorCode, WarningCode


def test_parse_envelope() -> None:
    from eng_harness.adapters.revit._replies_mcp import parse_revit_mcp_reply

    host: dict[str, Any] = {
        "program": "Revit",
        "version": "2026",
        "pid": 14340,
        "addin_version": "0.1.0",
        "document": "tower.rvt",
        "model_id": "mdl_01M9X4EJDKD3VYVCWA40YA17SA",
        "model_revision": 41,
        "unknown_host_member": "ignored",
    }
    structured: dict[str, Any] = {
        "ok": True,
        "kind": "revit.model_status/1",
        "summary": {"connected": True, "model_revision": 41, "dirty": False},
        "data": {"connected": True, "model_id": host["model_id"], "document": "tower.rvt"},
        "complete": True,
        "warnings": [{"code": "HOST_WARNING", "message": "sample warning", "field": "name"}],
        "provenance": {
            "tool": "revit-mcp/revit_get_model_status",
            "tool_version": "1.0.0rc1",
            "host": host,
            "started_at": "2026-12-15T15:17:02.008969Z",
            "duration_ms": 0,
            "unknown_provenance_member": True,
        },
        "unknown_envelope_member": "ignored",
    }
    parsed = parse_revit_mcp_reply({"structuredContent": structured, "isError": False})

    assert parsed.kind == "revit.model_status/1"
    assert parsed.summary == structured["summary"]
    assert parsed.data == structured["data"]
    assert parsed.complete is True
    assert parsed.raw_error is None
    assert len(parsed.warnings) == 1
    assert parsed.warnings[0].code is WarningCode.HOST_WARNING
    assert parsed.warnings[0].field == "name"
    assert parsed.provenance is not None
    assert parsed.provenance.tool == "revit-mcp/revit_get_model_status"
    assert parsed.provenance.tool_version == "1.0.0rc1"
    assert parsed.provenance.host.program == "Revit"
    assert parsed.provenance.host.model_revision == 41
    assert "unknown_envelope_member" in parsed.unknown_members
    assert "unknown_host_member" in parsed.unknown_members

    # Write replies carry the document object in provenance.host (pinned server, fake mode observed):
    # the parser keeps its title.
    host["document"] = {
        "title": "tower.rvt",
        "path": "C:\\models\\tower.rvt",
        "model_id": host["model_id"],
        "active": True,
        "dirty": False,
    }
    structured["provenance"]["host"] = host
    parsed_write = parse_revit_mcp_reply({"structuredContent": structured, "isError": False})
    assert parsed_write.provenance is not None
    assert parsed_write.provenance.host.document == "tower.rvt"

    # A parsed success carries its data object through `require_data`.
    assert parsed.require_data("revit_get_model_status") == structured["data"]


def test_require_data_without_data_is_a_bad_reply() -> None:
    """`require_data` on a reply with no data object (and no error) is HOST_ERROR, field `data`."""
    from eng_harness.adapters.revit._replies_mcp import ParsedRevitMcpReply

    parsed = ParsedRevitMcpReply(None, None, None, None, (), None, None, ())
    with pytest.raises(ContractError) as refused:
        parsed.require_data("revit_get_model_status")
    assert refused.value.detail.code is ErrorCode.HOST_ERROR
    assert refused.value.detail.host_code == "UNEXPECTED_REPLY"
    assert refused.value.detail.field == "data"
