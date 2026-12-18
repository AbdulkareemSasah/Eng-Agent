"""Contract tests on revit-mcp recordings (plan 0019 T12; spec 0019 AC26).

The folder under `tests/fakes/recorded/revit-mcp-<build>/` is a **synthetic** recording: record mode
ran the owner's scenario (`acceptance/scripts/record_revit_mcp.py`) against the synthetic fake, not
against Revit (see that folder's README). The adapter parses every recorded reply (success through
the T3 envelope parser, the one refused read through the T4 error mapper), the recorded tool list
carries the allowlist fingerprint, and no live `model_id`, path or `op_id` survives sanitizing. A
live recording the owner commits under `acceptance/recordings/` runs through the same checks.
"""

from pathlib import Path

import pytest
from eng_contract.errors import ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from fakes.recorded._host import RecordedHost

from eng_harness.adapters._errors import ErrorReply
from eng_harness.adapters.revit import revit_mcp_allowlist
from eng_harness.adapters.revit._errors_mcp import RevitMcpErrorMapper
from eng_harness.adapters.revit._replies_mcp import parse_revit_mcp_reply
from eng_harness.servers import CallEffect
from eng_harness.servers._buildcheck import tool_list_fingerprint

_PACKAGE = Path(__file__).resolve().parents[2]
_ADAPTER = "revit-mcp"


def _folders() -> list[pytest.ParameterSet]:
    synthetic = [
        pytest.param(path, id=path.name, marks=pytest.mark.synthetic)
        for path in sorted((_PACKAGE / "tests" / "fakes" / "recorded").glob("revit-mcp-*/manifest.json"))
        for path in [path.parent]
    ]
    acceptance = _PACKAGE / "acceptance" / "recordings"
    live = [
        pytest.param(path.parent, id=path.parent.name, marks=pytest.mark.recorded)
        for path in sorted(acceptance.glob("revit-mcp-*/manifest.json"))
    ]
    return synthetic + live


@pytest.fixture(scope="module", params=_folders())
def recording(request: pytest.FixtureRequest) -> RecordedHost:
    return RecordedHost(request.param)


def test_adapter_on_recordings(recording: RecordedHost) -> None:
    """AC26: the adapter reads every recorded reply; the recorded tool list has the allowlist fingerprint."""
    allow = revit_mcp_allowlist()
    assert recording.manifest["adapter"] == _ADAPTER
    schemas = {name: schema for name, schema in recording.tool_schemas.items() if name in allow.tool_names}
    assert schemas, "the recording holds no tools/list for the allowlisted tools"
    assert tool_list_fingerprint(schemas) == recording.manifest["tool_fingerprint"]
    assert recording.manifest["tool_fingerprint"] == allow.tool_fingerprint
    assert recording.calls
    tools = [exchange.tool for exchange in recording.calls]
    assert tools[:2] == ["revit_get_server_info", "revit_get_model_status"]
    assert "revit_check_model" in tools
    assert "revit_reconcile_operation" in tools

    ids = SeededIdSource(b"revit-mcp-recordings", FixedClock(1_700_000_000_000))
    for exchange in recording.calls:
        label = f"{recording.directory.name}: {exchange.seq} {exchange.tool}"
        assert exchange.tool in allow.tool_names, label
        assert exchange.result is not None, (label, exchange.error)
        parsed = parse_revit_mcp_reply(exchange.result)
        if parsed.raw_error is not None:
            assert exchange.result.get("isError"), label
            error = parsed.raw_error
            code_value = error.get("code")
            reply = ErrorReply(
                code=code_value if isinstance(code_value, str) else None,
                message=str(error.get("message") or "failed"),
                data={str(k): v for k, v in error.items() if k not in ("code", "message")},
            )
            detail = RevitMcpErrorMapper(ids).map(reply, effect=CallEffect.READ, tool=exchange.tool, op_id="")
            assert error.get("code") == "NOT_FOUND", label
            assert detail.code is ErrorCode.NOT_FOUND, label
            continue
        assert parsed.kind is not None, label
        assert parsed.provenance is not None, label
        if exchange.tool == "revit_get_server_info":
            assert parsed.provenance.host.pid is not None, label
            instances = (parsed.data or {}).get("instances")
            assert isinstance(instances, list), label
            assert instances, label
            assert parsed.data is not None, label
            assert parsed.data["server_version"] == "1.0.0rc1", label
        elif exchange.tool == "revit_reconcile_operation":
            assert (parsed.data or {}).get("status") in ("applied", "not_applied"), label

    # AC26 sanitizing: the fake's live identity, document name and path never reach the recording.
    for path in sorted(recording.directory.glob("[0-9]*.json")):
        text = path.read_text(encoding="utf-8")
        for leak in ("mdl_fake", "tower.rvt", "C:\\\\models", "C:/models"):
            assert leak not in text, (path.name, leak)
