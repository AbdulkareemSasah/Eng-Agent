"""The real gateway: the screens over eng-harness's public surface (ADR-0002, Proposed; docs/linking.md).

This is the only module of eng-ui that imports eng_harness, and it is imported only when the real gateway is chosen
(`eng_ui.gateways.select_gateway("harness")`). Each method it serves translates harness records into the screens'
types and designs nothing; every other method still refuses through `NotLinkedGateway`, naming itself.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import ClassVar

from eng_harness import runs
from eng_harness.block import WorkflowDef, discover
from eng_harness.templates import TemplateRepository

from eng_ui.gateway import GatewayError, PermissionMode, StopMode, WorkflowOption
from eng_ui.not_linked import NotLinkedGateway


def _shipped_templates() -> tuple[str, ...]:
    """Every shipped template as ``NAME@VERSION``; the harness reads shipped templates only (spec 0004 Q22 interim)."""
    shipped = Path(str(resources.files("eng_harness.templates") / "shipped"))
    repo = TemplateRepository(shipped, shipped.parent / "user")
    return tuple(f"{t.meta.name}@{t.meta.version}" for t in repo.list())


def _harness_maps(mode: PermissionMode) -> bool:
    """True when the harness runs this interface mode; it refuses dry run, since each of its permission modes writes."""
    try:
        runs.interface_run_settings(mode.value)
    except runs.RunRefusedError:
        return False
    return True


class LinkedGateway(NotLinkedGateway):
    """`HarnessGateway` over eng-harness. Served so far: `workspace`, `workflows` (docs/linking.md item 3),
    `stop_modes` and `request_stop` (item 1, over `eng_harness.runs`)."""

    STOP_ORIGIN: ClassVar[runs.StopOrigin] = "interface"  # who asks, in stop.json (spec 0006 4.4.8)

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        """``environ`` names the workspace (``ENG_WORKSPACE``) as for the command line; the process's by default."""
        self._environ = dict(os.environ if environ is None else environ)
        self._services = runs.production_services()  # the command line's collaborators: the same clock and ids

    def workspace(self) -> str:
        try:
            return str(runs.open_workspace(self._environ).root)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc

    def run_modes(self) -> tuple[PermissionMode, ...]:
        """The interface's run modes the harness maps to a permission mode and run class (ADR-0007, Proposed)."""
        return tuple(m for m in PermissionMode if _harness_maps(m))

    def stop_modes(self) -> tuple[StopMode, ...]:
        """The harness pauses a run at its next safe point (spec 0006 4.4.8); it has no cancel."""
        return (StopMode.PAUSE,)

    def request_stop(self, run_id: str, mode: StopMode) -> None:
        """Ask the run to pause at its next safe point; the harness writes ``stop.json`` only while the run is live."""
        if mode is not StopMode.PAUSE:
            raise GatewayError("the harness cannot cancel a run; pause it at a safe point instead")
        try:
            workspace = runs.open_workspace(self._environ)
            outcome = runs.request_stop(workspace, run_id, self._services.clock, by=self.STOP_ORIGIN)
        except (runs.RunRefusedError, runs.ConfigError, runs.ContractError) as exc:
            raise GatewayError(str(exc)) from exc
        if outcome is runs.StopOutcome.NOT_RUNNING:
            raise GatewayError("the run is not running, so there is nothing to pause")

    def workflows(self) -> Sequence[WorkflowOption]:
        """The shipped workflows of the harness registry, each offered with every shipped template.

        The harness names a workflow and describes it; it holds no separate title, so the name is the title. Which
        template fits which workflow is not recorded in the harness, so every shipped template is offered, the first
        one first; the harness checks the template against the workflow when the run starts.
        """
        templates = _shipped_templates()
        return [
            WorkflowOption(
                workflow_id=wf.name,
                template_id=templates[0] if templates else "",
                title=wf.name,
                server=", ".join(sorted(wf.min_server_builds)),
                templates=templates,
                description=wf.description,
            )
            for wf in discover().blocks
            if isinstance(wf, WorkflowDef)
        ]
