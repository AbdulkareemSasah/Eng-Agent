"""The generic ToolPort over a reviewed server profile (plan 0022 T3 and T4; spec 0022 sections 4.2, 4.5, 4.6).

Purpose: serve every profiled tool of a generic-mcp server with no canonical argument model: validate arguments
against the server's own `inputSchema` from the live `tools/list`, pass validated values through unchanged, send
`confirm: true` only under an approval, journal a write before sending it, and settle a lost write through the
declared reconcile tool with read-back through the declared read-back tool. Errors: `INVALID_ARGUMENT` for a tool
outside the profile or arguments the schema refuses (with the failing path, before any journal entry or send);
`INTERNAL` when the ledger cannot be written (nothing is sent); `HOST_ERROR` with the server's code for an error
reply on the call path; reconcile and read-back map through the T4 error table (`_errors.py`). Units: none (no
conversion on the generic path).
"""

import logging
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, NoReturn, Protocol

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import Envelope, LiteralInput, make_failure
from eng_contract.errors import ContractError, ErrorCode, ErrorDetail
from eng_contract.ids import Clock, IdSource, Timestamp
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
from eng_harness.adapters.generic_mcp._errors import GenericErrorMapper, parse_generic_error_reply
from eng_harness.adapters.generic_mcp._profile import GenericProfile, ProfileTool, path_like_params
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
        """Send one tool call and return the raw reply (a host error reply is returned, not raised)."""


_OUTCOME = Literal["applied", "not_applied", "partial", "unknown"]
"""The outcomes a reconcile report decides between (spec 0022 section 4.5)."""

_TIMEOUTS = frozenset({ErrorCode.TIMEOUT_NO_EFFECT, ErrorCode.TIMEOUT_UNKNOWN_OUTCOME})
"""Reads that time out reconcile to `unknown` (spec 0022 section 4.5, as in `adapters/_toolport.py`)."""


def _mapped(detail: ErrorDetail) -> ContractError:
    """The contract error carrying `detail`, raised from the reconcile and read-back paths."""
    extra = {
        name: value
        for name in ("incident_id", "host_code", "host_method", "precondition", "hint", "field", "op_id")
        if (value := getattr(detail, name)) is not None
    }
    return ContractError(detail.code, detail.message, retryable=detail.retryable, **extra)


def _bad(reconcile_tool: str, message: str) -> NoReturn:
    """Raise `HOST_ERROR` (`UNEXPECTED_REPLY`) for a reconcile report outside the documented shape."""
    raise ContractError(
        ErrorCode.HOST_ERROR,
        f"{reconcile_tool}: {message}",
        retryable=False,
        host_code="UNEXPECTED_REPLY",
        host_method=reconcile_tool,
    )


def _report(
    reconcile_tool: str, tool: str, op_id: str, body: Mapping[str, Any]
) -> tuple[_OUTCOME, tuple[str, ...], dict[str, JsonValue]]:
    """The outcome, missing items and evidence of a reconcile report body; `UNEXPECTED_REPLY` without them."""
    data = body.get("data")
    if not isinstance(data, dict):
        _bad(reconcile_tool, "the reconcile reply carries no data object")
    status = data.get("status")
    value: dict[str, JsonValue] = {"tool": tool, **data, "op_id": op_id}
    if status == "applied":
        return "applied", (), value
    if status == "not_applied":
        return "not_applied", (), value
    if status == "unknown":
        return "unknown", (), value
    if status == "partial":
        raw = data.get("missing_items")
        if not isinstance(raw, list):
            _bad(reconcile_tool, "the reconcile reply carries missing items outside the documented shape")
        missing: list[str] = []
        for item in raw:
            if isinstance(item, str):
                missing.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                missing.append(item["name"])
            else:
                _bad(reconcile_tool, f"a missing item is outside the documented shape: {item!r}")
        return "partial", tuple(missing), value
    _bad(reconcile_tool, f"the reconcile reply carries an unknown status: {status!r}")


def _mismatch(body: Mapping[str, Any]) -> str | None:
    """The mismatch marker of a read-back body: the outside change wins over the server's issues, else none."""
    warnings = body.get("warnings")
    if isinstance(warnings, list) and any(
        isinstance(entry, dict) and entry.get("code") == "MODEL_CHANGED_OUTSIDE" for entry in warnings
    ):
        return "MODEL_CHANGED_OUTSIDE"
    data = body.get("data")
    issues = data.get("issues") if isinstance(data, dict) else None
    if isinstance(issues, list) and len(issues) > 0:
        return "issues"
    return None


def _fully_absolute(value: str) -> bool:
    """Whether `value` is an absolute path with a drive (never a UNC or drive-relative spelling)."""
    if value.startswith(("\\\\", "//")):
        return False
    window = PureWindowsPath(value)
    if os.name == "nt":
        return window.drive.endswith(":") and window.is_absolute()
    return Path(value).is_absolute()


def check_path_value(tool: str, field: str, value: str, roots: Sequence[Path]) -> None:
    """Refuse one declared path argument outside `roots` (B-990, spec 0022 section 4.7).

    The value must be absolute, must not be a UNC path, and must resolve (following symlinks and `..`)
    inside one of the allowed roots: the run folder and the harness workspace. Relative paths, other
    drives and `..` escapes are refused the same way, with `field` naming the argument.

    Raises:
        ContractError: `INVALID_ARGUMENT` naming the tool and the argument.
    """
    if not _fully_absolute(value):
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            f"{tool}: parameter {field!r} must be an absolute path inside the run folder or the workspace",
            field=field,
        )
    resolved = Path(value).resolve(strict=False)
    if not any(resolved.is_relative_to(root) for root in roots):
        raise ContractError(
            ErrorCode.INVALID_ARGUMENT,
            f"{tool}: parameter {field!r} must be an absolute path inside the run folder or the workspace",
            field=field,
        )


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
    """The `ToolPort` calls of one generic-mcp server section over its reviewed profile (spec 0022 AC3 to AC10).

    A lost write is settled through the write's declared reconcile tool with its report stored as evidence; an
    `unknown` is escalated to the owner and never resent. The declared read-back tool shows the state a write
    left, with a mismatch marked; with no declared read-back tool the read-back runs at the next `check_model`.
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
        allowed_roots: Iterable[Path] = (),
    ) -> None:
        """Wire the port; `ValueError` when a profiled tool has no input schema or an unusable one.

        `allowed_roots` are the folders a declared path argument may resolve inside (B-990): the run
        folder and the harness workspace, passed by `build_ports`. With no roots the gate fails closed:
        a present declared path argument is refused exactly as one outside the roots is, while tools
        without path arguments keep working; the production lazy port always passes both roots.
        """
        self._profile, self._target = profile, target
        self._config, self._server = config, server
        self._caller, self._store, self._ledger = caller, store, ledger
        self._clock, self._ids, self._check = clock, ids, check
        self._allowed_roots = tuple(Path(root).resolve(strict=False) for root in allowed_roots)
        roles = config.servers[server].roles
        self._errors = GenericErrorMapper(ids)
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
            # B-990 (spec 0022 section 4.7): a path-like parameter the profile does not declare is refused
            # here, where the validators are built from the live schemas, so a new server tool cannot
            # arrive ungated.
            for param in path_like_params(schema):
                if param not in tool.path_params:
                    raise ContractError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"{tool.name}: parameter {param!r} is a path in its inputSchema but is not"
                        " declared in path_params",
                        field=param,
                    )
            properties = schema.get("properties")
            self._inject_op_id[tool.name] = (
                tool.op_id_param is not None and isinstance(properties, dict) and tool.op_id_param in properties
            )
            # The section's single-topology rule guarantees one role serving every class (spec 0022 section 4.3).
            wanted = _SESSION if tool.kind == "session" else _TIMEOUT_CLASS[tool.timeout_class]
            self._roles[tool.name] = next(name for name, role in roles.items() if wanted in role.classes)
        self._readback: dict[str, tuple[str, frozenset[str]]] = {}
        for tool in profile.tools:
            if tool.readback_tool is None:
                continue
            accepted = schemas[tool.readback_tool].get("properties") or ()
            self._readback[tool.name] = (tool.readback_tool, frozenset(accepted))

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
        return self._checked(entry, merged)

    def _gate_paths(self, entry: ProfileTool, args: Mapping[str, Any]) -> None:
        """Every declared path argument present must resolve inside the allowed roots (B-990).

        Strings, and strings inside arrays, are checked; other values (a `style_profile` object) pass
        to schema validation. With no allowed roots the gate fails closed: `check_path_value` against
        the empty roots refuses every present string path, exactly as a path outside the roots.
        Runs before any journal entry or send, in `call`, `preview`, `reconcile` and `read_back`
        alike (all reach it through `_checked`).

        Raises:
            ContractError: `INVALID_ARGUMENT` with `field` naming the argument; nothing is sent.
        """
        for param in entry.path_params:
            if param not in args:
                continue
            value = args[param]
            values = value if isinstance(value, (list, tuple)) else [value]
            for item in values:
                if isinstance(item, str):
                    check_path_value(entry.name, param, item, self._allowed_roots)

    def _checked(self, entry: ProfileTool, args: dict[str, Any]) -> dict[str, Any]:
        """`args` against the tool's live `inputSchema`; `INVALID_ARGUMENT` with the failing path, nothing sent."""
        self._gate_paths(entry, args)
        try:
            failures = sorted(
                self._validators[entry.name].iter_errors(args), key=lambda error: [str(part) for part in error.path]
            )
        except Exception as error:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT, f"{entry.name}: its inputSchema cannot be resolved: {error}"
            ) from error
        if failures:
            raise ContractError(
                ErrorCode.INVALID_ARGUMENT, f"{entry.name}: {failures[0].message}", field=_field_path(failures[0].path)
            )
        return args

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
        """True for a write tool with a declared reconcile tool: a lost call of it can be decided (spec 0022 AC8)."""
        try:
            entry = self._profile.descriptor(tool)
        except KeyError:
            return False
        return entry.effect == "write" and entry.reconcile_tool is not None

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        """Decide whether the call with `op_id` took effect (spec 0022 section 4.5, AC8).

        The declared reconcile tool is called with the journaled `op_id` and its report (`applied`, `partial`
        with the missing items, `not_applied`, `unknown`) is stored as the reconciliation evidence; an `unknown`
        is escalated to the owner and never resent. A reconcile of an `op_id` the server never journaled is
        `not_applied`. A reconcile read that times out is `unknown`. `args` are validated with the journaled
        `op_id`, but only the `op_id` is sent.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the profile or without a reconciler, the
                validation errors of `args`, the mapped host failure, and `HOST_ERROR` (`UNEXPECTED_REPLY`)
                for a report outside the documented shape.
        """
        entry = self._find(tool)
        if entry.effect != "write" or entry.reconcile_tool is None:
            raise ContractError(ErrorCode.INVALID_ARGUMENT, f"{entry.name} has no reconciler", field="tool")
        self._validated(entry, dict(args), op_id)
        started, began = self._clock.now(), self._clock.now_ms()
        try:
            result = await self._caller.call(
                self._server,
                self._roles[entry.reconcile_tool],
                entry.reconcile_tool,
                {"op_id": op_id},
                CallEffect.READ,
            )
        except ToolFailed as error:
            if error.detail.code not in _TIMEOUTS:
                raise
            return self._store_outcome(
                entry,
                op_id,
                "unknown",
                (),
                {"tool": entry.name, "op_id": op_id, "status": "unknown", "read_failed": error.detail.code.value},
                started,
                began,
            )
        dumped = result.model_dump(by_alias=True, mode="json")
        if (reply := parse_generic_error_reply(dumped)) is not None:
            if reply.code == "NOT_FOUND":
                return self._store_outcome(
                    entry,
                    op_id,
                    "not_applied",
                    (),
                    {
                        "tool": entry.name,
                        "op_id": op_id,
                        "status": "not_applied",
                        "reason": f"no journal entry for op_id {op_id!r}",
                    },
                    started,
                    began,
                )
            detail = self._errors.map(reply, effect=CallEffect.READ, tool=entry.reconcile_tool, op_id=op_id)
            if detail.code not in _TIMEOUTS:
                raise _mapped(detail)
            return self._store_outcome(
                entry,
                op_id,
                "unknown",
                (),
                {"tool": entry.name, "op_id": op_id, "status": "unknown", "read_failed": detail.code.value},
                started,
                began,
            )
        outcome, missing, value = _report(entry.reconcile_tool, entry.name, op_id, parse_reply(dumped))
        return self._store_outcome(entry, op_id, outcome, missing, value, started, began)

    async def read_back(self, tool: str, args: Mapping[str, JsonValue]) -> Envelope | None:
        """The state a write left, read through the declared read-back tool (spec 0022 section 4.5, AC9).

        The write arguments are narrowed to the read-back tool's own arguments and validated against its
        schema; the reply is stored as evidence and a mismatch (the server's issues, or the drawing changed
        outside) is marked in the summary. `None` when the profile declares no read-back tool: the read-back
        runs at the next `check_model`. A read-back lost in flight returns its failure instead of raising.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the profile and the validation errors of `args`.
        """
        entry = self._find(tool)
        backed = self._readback.get(entry.name)
        if backed is None:
            return None
        read_tool, accepted = backed
        narrowed = self._checked(
            self._profile.descriptor(read_tool),
            {key: value for key, value in dict(args).items() if key in accepted},
        )
        started, began = self._clock.now(), self._clock.now_ms()
        try:
            result = await self._caller.call(self._server, self._roles[read_tool], read_tool, narrowed, CallEffect.READ)
        except ToolFailed as error:
            return make_failure(error.detail)
        dumped = result.model_dump(by_alias=True, mode="json")
        if (reply := parse_generic_error_reply(dumped)) is not None:
            return make_failure(self._errors.map(reply, effect=CallEffect.READ, tool=read_tool, op_id=""))
        body = parse_reply(dumped)
        mismatch = _mismatch(body)
        return make_envelope(
            self._store,
            tool=f"{self._profile.adapter}/{entry.name}",
            kind="harness.run_output/1",
            payload={"value": body},
            summary={} if mismatch is None else {"mismatch": mismatch},
            reply={},
            check=self._check,
            host=None,
            inputs={name: LiteralInput(literal=value) for name, value in narrowed.items()},
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )

    def _store_outcome(
        self,
        entry: ProfileTool,
        op_id: str,
        outcome: _OUTCOME,
        missing: tuple[str, ...],
        value: dict[str, JsonValue],
        started: Timestamp,
        began: int,
    ) -> Reconciliation:
        """The reconciliation of `op_id` with the report stored as evidence."""
        stored = make_envelope(
            self._store,
            tool=f"{self._profile.adapter}/{entry.name}",
            kind="harness.run_output/1",
            payload={"value": value},
            summary={},
            reply={},
            check=self._check,
            host=None,
            inputs={"op_id": LiteralInput(literal=op_id)},
            started_at=started,
            duration_ms=self._clock.now_ms() - began,
        )
        return Reconciliation(
            outcome=outcome,
            missing=missing,
            evidence=(Ref.model_validate({"$ref": stored.result_id}),),
        )
