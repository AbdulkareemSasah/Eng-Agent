"""Revit-MCP instance pinning through the assembled ports (plan 0019 T14; spec 0019 AC4).

With `host_instance` set, the bound instance reported by `revit_get_server_info` (provenance host
pid) equals it, a second engine on the same instance gets `HOST_LOCKED`, and no switching tool is
on the allowlist. The synthetic fake runs as a real process through the platform launcher and
reports the pinned pid from `FAKE_REVIT_PID`; the test inspector resolves that pid to a fixed
identity (the fake process is real but its reported Revit pid is a test value) and delegates
everything else to the platform inspector.
"""

from pathlib import Path
from typing import Any

import anyio
import pytest
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace

from eng_harness.adapters import build_ports
from eng_harness.adapters.revit import revit_mcp_allowlist
from eng_harness.adapters.revit._replies_mcp import parse_revit_mcp_reply
from eng_harness.servers import CallEffect
from eng_harness.servers._platform import platform_inspector, platform_launcher
from eng_harness.servers._procinfo import ProcessIdentity, ProcessInspector
from workflow.adapters._revit_mcp_case import make_revit_mcp_config

_PINNED_PID = 424242


class _PinnedInspector:
    """The platform inspector, plus a fixed identity for the fake's pinned Revit pid."""

    def __init__(self, inner: ProcessInspector, pid: int) -> None:
        self._inner, self._pid = inner, pid

    def identity(self, pid: int) -> ProcessIdentity | None:
        if pid == self._pid:
            return ProcessIdentity(pid, "fake-revit-start", "Revit.exe")
        return self._inner.identity(pid)

    def alive(self, identity: ProcessIdentity) -> bool:
        return True if identity.pid == self._pid else self._inner.alive(identity)

    def children(self, pid: int) -> list[ProcessIdentity]:
        return self._inner.children(pid)

    def snapshot(self, exe_names: list[str]) -> list[ProcessIdentity]:
        return self._inner.snapshot(exe_names)

    def terminate(self, identity: ProcessIdentity) -> bool:
        return False if identity.pid == self._pid else self._inner.terminate(identity)


def _ports(tmp_path: Path, name: str, lock_dir: Path, *, host_instance: str | None) -> Any:
    from eng_harness._kinds import HARNESS_KINDS

    clock = FixedClock(1_700_000_000_000, 1)
    ids = SeededIdSource(f"revit-mcp-target-{name}".encode(), clock)
    fix = tmp_path / name
    fix.mkdir(parents=True, exist_ok=True)
    source = fix / "tower.rvt"
    source.write_bytes(b"fake-rvt-bytes-original")
    workspace = Workspace(root=tmp_path / f"ws-{name}", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    # The launcher only tracks the server processes it starts; the pinned host identity is the
    # adapters' concern, and the POSIX launcher needs the real inspector.
    platform = platform_inspector()
    inspector = _PinnedInspector(platform, _PINNED_PID)
    return build_ports(
        make_revit_mcp_config(
            tmp_path,
            env_extra={"FAKE_REVIT_PID": str(_PINNED_PID)},
            host_instance=host_instance,
        ),
        workspace,
        store,
        fix / "run",
        clock,
        ids,
        inspector=inspector,
        launcher=platform_launcher(platform),
        lock_dir=lock_dir,
        files={"model": source},
    )


def test_instance_pinned(tmp_path: Path) -> None:
    """AC4: the pinned instance is the reported one; a second engine is locked out; no switch tool exists."""

    async def body() -> None:
        lock_dir = tmp_path / "locks"
        first = _ports(tmp_path, "one", lock_dir, host_instance=str(_PINNED_PID))
        second = _ports(tmp_path, "two", lock_dir, host_instance=str(_PINNED_PID))
        async with first, second:
            result = await first.servers.call("revit", "main", "revit_get_server_info", {}, CallEffect.READ)
            parsed = parse_revit_mcp_reply(result.model_dump(by_alias=True, mode="json"))
            assert parsed.provenance is not None
            assert parsed.provenance.host.pid == _PINNED_PID
            lease = await first.host_port.acquire("revit")
            with pytest.raises(ContractError) as locked:
                await second.host_port.acquire("revit")
            assert locked.value.detail.code is ErrorCode.HOST_LOCKED
            await first.host_port.release(lease)
            # A mismatched pin is refused before any lock is taken.
            wrong = _ports(tmp_path, "three", tmp_path / "locks-wrong", host_instance="999999")
            async with wrong:
                with pytest.raises(ContractError) as refused:
                    await wrong.host_port.acquire("revit")
                assert refused.value.detail.code is ErrorCode.CONFLICT

    anyio.run(body)
    names = revit_mcp_allowlist().tool_names
    assert "revit_set_active_document" not in names
    assert not any("switch" in name or "set_active" in name for name in names)
