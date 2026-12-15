"""Server-info facts and the served-set fingerprint of idea-statica-mcp (plan 0020 T3a; spec 0020 section 4.3).

`parse_server_info` reads one `idea_get_server_info` data payload (backend, selected version, verified flag,
discovered versions, capabilities, license) as recorded by the build check; a malformed payload is a
`HOST_ERROR` (`UNEXPECTED_REPLY`), never a guessed default. `served_fingerprint` computes the tool-list
fingerprint over exactly the tools a route load serves.
"""

from collections.abc import Mapping
from typing import Any

from eng_contract.errors import ContractError, ErrorCode
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.servers._buildcheck import tool_list_fingerprint

__all__ = ["DiscoveredVersion", "ServerInfo", "parse_server_info", "parse_server_info_reply", "served_fingerprint"]

_TOOL = "idea_get_server_info"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class DiscoveredVersion(_Model):
    """One locally discovered IDEA StatiCa installation of the server-info reply."""

    version: str = Field(min_length=1)
    backend: str = Field(min_length=1)
    install_dir: str = Field(min_length=1)
    verified: StrictBool
    is_fallback: StrictBool
    warning: str | None = None


class ServerInfo(_Model):
    """The `idea_get_server_info` data payload at the pinned commit (spec 0020 section 4.3 item 2)."""

    server_name: str = Field(min_length=1)
    server_version: str = Field(min_length=1)
    python_version: str = Field(min_length=1)
    host_mode: str = Field(min_length=1)
    enabled_toolsets: list[str]
    backend: str = Field(min_length=1)
    selected_version: str | None = None
    verified: StrictBool
    discovered_versions: list[DiscoveredVersion]
    capabilities: dict[str, StrictBool]
    license: str = Field(min_length=1)


def _unexpected(field: str) -> ContractError:
    """`HOST_ERROR` (`UNEXPECTED_REPLY`) for an unusable server-info payload, never a bare error."""
    return ContractError(
        ErrorCode.HOST_ERROR,
        f"{_TOOL}: the server_info field {field} is not usable",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        field=field,
    )


def parse_server_info(data: Mapping[str, Any]) -> ServerInfo:
    """Validate one server-info data payload; `HOST_ERROR` (`UNEXPECTED_REPLY`) when it is not usable."""
    try:
        return ServerInfo.model_validate(data)
    except ValidationError as error:
        details = error.errors()
        loc = details[0].get("loc") if details else None
        raise _unexpected(str(loc[0]) if loc else "data") from error


def parse_server_info_reply(reply: Mapping[str, Any]) -> ServerInfo:
    """Validate a full server reply envelope (or bare data) of `idea_get_server_info`."""
    data = reply.get("data", reply)
    if not isinstance(data, Mapping):
        raise _unexpected("data")
    return parse_server_info(data)


def served_fingerprint(allowlist: Allowlist, schemas: Mapping[str, Any]) -> str:
    """The tool-list fingerprint over exactly the served set of this (route) load.

    Raises:
        ValueError: A served tool has no schema in `schemas`; the fingerprint is never taken over a subset.
    """
    missing = sorted(allowlist.tool_names - schemas.keys())
    if missing:
        raise ValueError(f"{_TOOL}: no schema for served tool(s) {', '.join(missing)}")
    return tool_list_fingerprint({name: schemas[name] for name in allowlist.tool_names})
