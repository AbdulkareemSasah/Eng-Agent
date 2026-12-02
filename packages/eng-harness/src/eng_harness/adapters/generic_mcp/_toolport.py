"""The generic ToolPort over a reviewed server profile (plan 0022 T3; spec 0022 sections 4.2, 4.5).

Purpose: serve every profiled tool of a generic-mcp server with no canonical argument model: validate arguments
against the server's own `inputSchema` from the live `tools/list`, pass validated values through unchanged, send
`confirm: true` only under an approval, and journal a write before sending it. Errors: `INVALID_ARGUMENT` for a tool
outside the profile or arguments the schema refuses (with the failing path, before any journal entry or send);
`INTERNAL` when the ledger cannot be written (nothing is sent); `HOST_ERROR` with the server's code for an error
reply (the T4 error table interprets these codes). Units: none (no conversion on the generic path).
"""

import logging
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, LiteralInput, make_failure
from eng_contract.errors import ContractError, ErrorCode
from eng_contract.ids import Clock, IdSource
from eng_contract.mcp import RawToolReply, extract_raw_reply
from eng_contract.refs import Ref
from eng_contract.store import ResultStore
from jsonschema.protocols import Validator
from jsonschema.validators import validator_for
from mcp import types
from pydantic import JsonValue

from eng_harness.adapters._args import HostTarget
from eng_harness.adapters._envelope import make_envelope, parse_reply
from eng_harness.adapters._ledger import LedgerEntry, WriteLedger
from eng_harness.adapters.generic_mcp._profile import GenericProfile, ProfileTool
from eng_harness.ctx import Preview, PreviewItem
from eng_harness.errors import ToolFailed
from eng_harness.ports import Reconciliation, ServerCheck, ToolInfo
from eng_harness.servers import CallEffect, ServersConfig

__all__ = ["GenericToolPort"]

_LOG = logging.getLogger(__name__)
_SESSION = "session"  # the harness class of kind-session tools; fast and normal map to the call role
_CALL = "call"
_LONG = "long"
_TIMEOUT_CLASS = {"fast": _CALL, "normal": _CALL, "long": _LONG}  # spec 0022 section 4.2 rule 3


class HostCaller(Protocol):
    """The session side; `ServerManager` satisfies it."""

    async def call(
        self, server: str, role: str, tool: str, arguments: Mapping[str, Any], effect: CallEffect
    ) -> types.CallToolResult:
        """Send one tool call and return the raw reply."""


def _field_path(path: Iterable[str | int]) -> str | None:
    """The contract field path of a schema failure (`limit`, `items[0]`); `None` at the root (spec 0022 AC4)."""
    field = ""
    for part in path:
        field += f"[{part}]" if isinstance(part, int) else (f".{part}" if field else str(part))
    return field or None


def _host_error(tool: str, raw: RawToolReply) -> ContractError:
    """`HOST_ERROR` with the server's code for an `isError` reply of the documented envelope shape.

    The T4 error table interprets these codes; T3 only carries them (spec 0022 section 4.6).
    """
    body = raw.json_texts[0] if len(raw.json_texts) == 1 else None
    error = body.get("error") if isinstance(body, dict) else None
    fields = error if isinstance(error, dict) else {}
    code = fields.get("code")
    message = fields.get("message")
    retryable = fields.get("retryable")
    text = message if isinstance(message, str) and message else "\n".join(raw.texts)
    return ContractError(
        ErrorCode.HOST_ERROR,
        text or f"{tool} failed without a message",
        retryable=retryable is True,
        host_code=str(code)[:200] if isinstance(code, str) and code else "UNEXPECTED_REPLY",
    )


class GenericToolPort:
    """The `ToolPort` calls of one generic-mcp server section over its reviewed profile (spec 0022 AC3 to AC7).

    Reconcile and read-back arrive in T4: `supports_reconcile` is false, `reconcile` raises `INVALID_ARGUMENT`
    and `read_back` is `None` until then.
    """

    def __init__(
        self,
        *,
        profile: GenericProfile,
        schemas: Mapping[str, Any],
        target: HostTarget,
        config: ServersConfig,
        server: str,
        caller: HostCaller,
        store: ResultStore,
        ledger: WriteLedger,
        clock: Clock,
        ids: IdSource,
        check: ServerCheck,
    ) -> None:
        """Wire the port; `ValueError` when a profiled tool has no input schema or an unusable one."""
        self._profile, self._target = profile, target
        self._config, self._server = config, server
        self._caller, self._store, self._ledger = caller, store, ledger
        self._clock, self._ids, self._check = clock, ids, check
        roles = config.servers[server].roles
        self._validators: dict[str, Validator] = {}
        self._inject_op_id: dict[str, bool] = {}
        self._roles: dict[str, str] = {}
        for tool in profile.tools:
            schema = schemas.get(tool.name)
            if not isinstance(schema, dict):
                raise ValueError(f"{tool.name}: the live tools/list names no inputSchema for it")
            try:
                self._validators[tool.name] = validator_for(schema)(schema, format_checker=None)
            except Exception as error:
                raise ValueError(f"{tool.name}: its inputSchema is not usable: {error}") from error
            properties = schema.get("properties")
            self._inject_op_id[tool.name] = (
                tool.op_id_param is not None and isinstance(properties, dict) and tool.op_id_param in properties
            )
            # The section's single-topology rule guarantees one role serving every class (spec 0022 section 4.3).
            wanted = _SESSION if tool.kind == "session" else _TIMEOUT_CLASS[tool.timeout_class]
            self._roles[tool.name] = next(name for name, role in roles.items() if wanted in role.classes)

    def unreleased_tools(self) -> dict[str, str]:
        """No unreleased tools: a reviewed profile serves every tool it declares (spec 0022 section 4.2)."""
        return {}

    def _find(self, tool: str) -> ProfileTool:
        try:
            return self._profile.descriptor(tool)
        except KeyError:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{tool} is not profiled", field="tool") from None

    async def describe(self, tool: str) -> ToolInfo:
        """The tool's info; `ContractError` `INVALID_ARGUMENT` for a tool outside the profile (spec 0022 AC3)."""
        entry = self._find(tool)
        return ToolInfo(
            name=entry.name,
            effect=entry.effect,
            action="plain",
            host_key=self._config.servers[self._server].host_key,
            model_param=None,
            engineering_params=(),
        )

    async def call(
        self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None, approved: bool = False
    ) -> Envelope:
        """Call `tool`; a write is journaled before the send, `confirm: true` only under an approval.

        `model` is accepted for the `ToolPort` shape and ignored: the generic path binds no model.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the profile; nothing is sent.
        """
        entry = self._find(tool)
        try:
            return await self._call(entry, dict(args), op_id, approved)
        except (ContractError, ToolFailed) as error:
            detail = error.detail
            if (
                isinstance(error, ToolFailed)
                and detail.code is ErrorCode.TIMEOUT_UNKNOWN_OUTCOME
                and detail.op_id is None
            ):
                detail = detail.model_copy(update={"op_id": op_id})
            return make_failure(detail)

    def _validated(self, entry: ProfileTool, args: dict[str, Any], op_id: str | None) -> dict[str, Any]:
        """The arguments with the journaled `op_id`, checked against the tool's live `inputSchema` (spec 0022 AC4).

        `op_id` of `None` (the preview, which journals nothing) skips the injection. The schema's own draft
        applies with fallback 2020-12, format checking is off, and no remote reference is resolved (ADR-0006).

        Raises:
            ContractError: `INVALID_ARGUMENT` with the failing path; nothing is journaled or sent.
        """
        merged = dict(args)
        if op_id is not None and entry.op_id_param is not None and self._inject_op_id[entry.name]:
            merged[entry.op_id_param] = op_id
        try:
            failures = sorted(
                self._validators[entry.name].iter_errors(merged), key=lambda error: [str(part) for part in error.path]
            )
        except Exception as error:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT, f"{entry.name}: its inputSchema cannot be resolved: {error}"
            ) from error
        if failures:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT, f"{entry.name}: {failures[0].message}", field=_field_path(failures[0].path)
            )
        return merged

    def _journal(self, entry: ProfileTool, validated: Mapping[str, Any], op_id: str) -> None:
        """Append the write's ledger entry before the send; a ledger failure sends nothing (spec 0022 AC7).

        The hash covers the validated arguments with the journaled `op_id`, not the approval's `confirm`.

        Raises:
            ContractError: `INTERNAL` with an incident id when the entry cannot be made durable.
        """
        try:
            self._ledger.append(
                LedgerEntry(
                    op_id=op_id,
                    tool=entry.name,
                    args_sha256=payload_sha256(dict(validated)),
                    target=self._target,
                    pre_image_ref=None,
                    sent_at=self._clock.now(),
                )
            )
        except OSError as error:
            incident = self._ids.new_ulid()
            _LOG.error("write ledger failed", extra={"incident_id": incident, "tool": entry.name})
            raise ContractError(
                ErrorCode.INTERNAL, f"{entry.name} not sent, ledger: {error}", incident_id=incident
            ) from error

    async def _call(self, entry: ProfileTool, args: dict[str, Any], op_id: str, approved: bool) -> Envelope:
        started, began = self._clock.now(), self._clock.now_ms()
        validated = self._validated(entry, args, op_id)
        effect = CallEffect.WRITE if entry.effect == "write" else CallEffect.READ
        if effect is CallEffect.WRITE:
            self._journal(entry, validated, op_id)
        sent = dict(validated)
        if approved and entry.confirm != "never":
            sent["confirm"] = True
        else:
            sent.pop("confirm", None)
        result = await self._caller.call(self._server, self._roles[entry.name], entry.name, sent, effect)
        dumped = result.model_dump(by_alias=True, mode="json")
        if (raw := extract_raw_reply(dumped)).is_error:
            raise _host_error(entry.name, raw)
        reply = parse_reply(dumped)
        return make_envelope(
            self._store,
            tool=f"{self._profile.adapter}/{entry.name}",
            kind="harness.run_output/1",
            payload={"value": reply},
            summary={},
            reply=reply,
            check=self._check,
            host=None,
            inputs={name: LiteralInput(literal=value) for name, value in sent.items()},
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )

    async def preview(self, tool: str, args: Mapping[str, JsonValue]) -> Preview:
        """The validated arguments as a stored preview item, for an approval; nothing is journaled or sent."""
        entry = self._find(tool)
        validated = self._validated(entry, dict(args), None)
        started, began = self._clock.now(), self._clock.now_ms()
        stored = make_envelope(
            self._store,
            tool=f"{self._profile.adapter}/{entry.name}",
            kind="harness.run_output/1",
            payload={"value": validated},
            summary={},
            reply={},
            check=self._check,
            host=None,
            inputs={name: LiteralInput(literal=value) for name, value in validated.items()},
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )
        ref = Ref.model_validate({"$ref": stored.result_id})
        item = PreviewItem(id=entry.name, label=f"{entry.name}: host", refs=(ref,))
        return Preview(items=(item,), models=(), diff_ref=None)

    def supports_reconcile(self, tool: str) -> bool:
        """False until T4 wires the reconcile tool: no lost write is decided yet (spec 0022 section 4.5)."""
        return False

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        """Decide whether the call with `op_id` took effect; T3 has no reconciler, so every tool refuses.

        `args` and `op_id` are accepted for the `ToolPort` shape and ignored.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the profile or without a reconciler.
        """
        entry = self._find(tool)
        raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{entry.name} has no reconciler", field="tool")

    async def read_back(self, tool: str, args: Mapping[str, JsonValue]) -> Envelope | None:
        """The state a write left; `None` until T4 wires the read-back tools (spec 0022 section 4.5).

        `args` is accepted for the `ToolPort` shape and ignored.
        """
        self._find(tool)
        return None
