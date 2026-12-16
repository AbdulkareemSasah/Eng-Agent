"""The real gateway: the screens over eng-harness's public surface (ADR-0002, Proposed; docs/linking.md).

This is the only module of eng-ui that imports eng_harness, and it is imported only when the real gateway is chosen
(`eng_ui.gateways.select_gateway("harness")`). Each method it serves translates harness records into the screens'
types and designs nothing; every other method still refuses through `NotLinkedGateway`, naming itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from importlib import resources
from pathlib import Path

from eng_harness.block import WorkflowDef, discover
from eng_harness.templates import TemplateRepository

from eng_ui.gateway import WorkflowOption
from eng_ui.not_linked import NotLinkedGateway


def _shipped_templates() -> tuple[str, ...]:
    """Every shipped template as ``NAME@VERSION``; the harness reads shipped templates only (spec 0004 Q22 interim)."""
    shipped = Path(str(resources.files("eng_harness.templates") / "shipped"))
    repo = TemplateRepository(shipped, shipped.parent / "user")
    return tuple(f"{t.meta.name}@{t.meta.version}" for t in repo.list())


class LinkedGateway(NotLinkedGateway):
    """`HarnessGateway` over eng-harness. Served so far: `workflows` (docs/linking.md item 3)."""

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
