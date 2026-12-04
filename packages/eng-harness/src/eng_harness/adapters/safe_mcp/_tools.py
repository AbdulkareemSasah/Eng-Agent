"""The SAFE `ToolPort` serving the composed read (plan 0017 T13; spec 0017 §4.10, AC9).

`SafeToolPort` serves the adapter-local `safe_read_model_state` beside the port (the CSI `_local` pattern in
`adapters/csi/_tools.py`): the read composes the T5 state reader over the role that serves the `call` class, with
no `target`, no ledger and no `op_id`. Serving the allowlisted writes and result reads through the port is plan
task T14, which extends this module. Errors: `INVALID_ARGUMENT` for a tool outside the served set.
"""

from collections.abc import Mapping
from typing import Any

from eng_contract.envelope import Envelope, SuccessEnvelope, make_failure
from eng_contract.errors import ContractError
from eng_contract.ids import Clock, IdSource
from eng_contract.store import ResultStore
from pydantic import JsonValue

from eng_harness.adapters._allowlist import Allowlist
from eng_harness.adapters._args import validate_call
from eng_harness.adapters._descriptors import ToolDescriptor
from eng_harness.adapters._envelope import make_envelope
from eng_harness.adapters._ledger import WriteLedger
from eng_harness.adapters._toolport import AdapterToolPort, HostCaller, ModelBinder
from eng_harness.adapters.safe_mcp import safe_mcp_allowlist
from eng_harness.adapters.safe_mcp._read_state_tool import READ_TOOLS, ModelArgs
from eng_harness.errors import ToolFailed
from eng_harness.ports import ServerCheck
from eng_harness.servers import CallEffect, ServersConfig

__all__ = ["SafeToolPort", "tool_allowlist"]

_Obj = Mapping[str, JsonValue]


def _local(name: str, args_model: str) -> ToolDescriptor:
    return ToolDescriptor(
        name=name, kind="read", timeout_class="call", effect="read",
        action="plain", args_model=args_model, units="none", confirm="never",
        products=("SAFE",),
    )  # fmt: skip


LOCAL_TOOLS = (  # adapter-local (spec 0017 §4.10): not in the server's tool list, so not in the allowlist file
    _local("safe_read_model_state", "ModelArgs"),
)


def tool_allowlist() -> Allowlist:
    """The packaged safe-mcp allowlist reduced to the adapter-local composed read (T14 serves the rest)."""
    full = safe_mcp_allowlist()
    return full.model_copy(update={"tools": (*LOCAL_TOOLS,)})


class SafeToolPort(AdapterToolPort):
    """`AdapterToolPort` serving the adapter-local composed read (T14 adds the writes and result reads)."""

    def __init__(
        self, *, binder: ModelBinder, config: ServersConfig, server: str, caller: HostCaller,
        store: ResultStore, ledger: WriteLedger, clock: Clock, ids: IdSource, check: ServerCheck,
        **wiring: Any,
    ) -> None:  # fmt: skip
        super().__init__(
            allowlist=tool_allowlist(), config=config, server=server, caller=caller,
            binder=binder, store=store, ledger=ledger, clock=clock, ids=ids, check=check,
            arg_models={"ModelArgs": ModelArgs},
            **wiring,
        )  # fmt: skip

    async def call(self, tool: str, args: _Obj, *, op_id: str, model: str | None) -> Envelope:
        """As `AdapterToolPort.call`; the composed read stores each part as its own result.

        Raises:
            ContractError: `INVALID_ARGUMENT` for a tool outside the served set.
        """
        try:
            descriptor = self._find(tool)
            return await self._read_parts(descriptor, args, model)
        except (ContractError, ToolFailed) as error:
            return make_failure(error.detail)

    async def _read_dump(self, tool: str, arguments: dict[str, Any], effect: CallEffect) -> dict[str, Any]:
        """A read on the role that serves the `call` class, as its dumped result.

        Error replies stay in the dump: the composed read maps them itself through the T5 reader, whose
        parser nests the safe-mcp code under `error` (spec 0017 §4.7). A lost session raises `ToolFailed`
        to `call`, which stores it as the failure envelope.
        """
        section = self._config.servers[self._server]
        role = next(name for name, item in section.roles.items() if "call" in item.classes)
        result = await self._caller.call(self._server, role, tool, arguments, effect)
        return result.model_dump(by_alias=True, mode="json")

    async def _read_parts(self, descriptor: ToolDescriptor, args: _Obj, model: str | None) -> Envelope:
        """An adapter-local read: each part stored as its own result, the last one answers (`_read_state_tool`)."""
        section = self._config.servers[self._server]
        self._health.check(section.host_key)  # a wedged host gets nothing until the engine has reconciled
        started, began = self._clock.now(), self._clock.now_ms()
        validated = validate_call(ModelArgs, args, source=self._store, current_revision=self._binder.revision)
        binding = await self._binder.binding(section.host_key, model, descriptor)
        *others, (_, kind, payload) = await READ_TOOLS[descriptor.name](self._read_dump, self._ids)

        def put(kind: str, payload: dict[str, JsonValue], summary: dict[str, JsonValue]) -> SuccessEnvelope:
            return make_envelope(
                self._store, tool=f"{self._allowlist.adapter}/{descriptor.name}", kind=kind, payload=payload,
                summary=summary, reply={}, check=self._check, host=binding.host, inputs=validated.inputs,
                started_at=started, duration_ms=self._clock.now_ms() - began,
            )  # fmt: skip

        refs: dict[str, JsonValue] = {key: put(part, body, {}).result_id for key, part, body in others}
        return put(kind, payload, refs)
