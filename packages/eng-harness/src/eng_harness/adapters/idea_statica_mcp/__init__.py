"""IDEA StatiCa adapter data (spec 0020 section 4.4): the per-route allowlist and its refusals."""

from importlib.resources import files

from eng_contract.errors import ContractError, ErrorCode

from eng_harness.adapters._allowlist import Allowlist, load_allowlist
from eng_harness.adapters._descriptors import ToolDescriptor

__all__ = ["idea_statica_mcp_allowlist", "refuse_tool"]


def idea_statica_mcp_allowlist(route: str | None = None) -> Allowlist:
    """Load the packaged idea-statica-mcp allowlist; raises `AllowlistError` when it is invalid.

    With `route` (`legacy21` or `rest`) only that route's served tools are returned, under the route's
    pinned fingerprint over its served set. With no route, every served entry is returned (classification).
    """
    text = files("eng_harness.adapters.idea_statica_mcp").joinpath("_allowlist.toml").read_text(encoding="utf-8")
    source = "idea_statica_mcp/_allowlist.toml"
    if route is not None:
        return load_allowlist(text, source, route=route, product="IDEA")
    loaded = load_allowlist(text, source, route="legacy21", product="IDEA")
    catalog = loaded._catalog or loaded.tools
    full = loaded.model_copy(update={"tools": catalog})
    full._listed = frozenset()
    full._route = None
    full._catalog = ()
    full._product = "IDEA"
    return full


def refuse_tool(allowlist: Allowlist, name: str) -> ToolDescriptor:
    """The served descriptor of `name`, or the refusal a call to it gets without anything sent (AC2).

    A tool the pinned coverage marks unsupported on this load's route is refused with
    `NOT_SUPPORTED_BY_VERSION` naming the recorded reason. A not-served (view) name and any unknown name
    are refused with `INVALID_ARGUMENT` and `field: tool`.
    """
    try:
        return allowlist.descriptor(name)
    except KeyError:
        pass
    route = allowlist.route
    for entry in allowlist.unsupported:
        if entry.tool == name and (route is None or route in entry.routes):
            routes = ", ".join(entry.routes)
            raise ContractError(
                ErrorCode.NOT_SUPPORTED_BY_VERSION,
                f"{name} is not supported on IDEA StatiCa {routes}: {entry.reason}",
                retryable=False,
                field="tool",
                received=name,
                hint=entry.reason,
            ) from None
    for view_entry in allowlist.not_served:
        if view_entry.tool == name and (route is None or route in view_entry.routes):
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT,
                f"{name} is not served by this adapter: {view_entry.reason}",
                retryable=False,
                field="tool",
                received=name,
                hint=view_entry.reason,
            ) from None
    raise ContractError(
        ErrorCode.INVALID_ARGUMENT,
        f"unknown tool {name}: not in the idea-statica-mcp allowlist",
        retryable=False,
        field="tool",
        received=name,
    )
