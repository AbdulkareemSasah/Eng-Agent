"""`read_model_state`: read a model's state through its program, on a working copy, writing nothing (lane 22).

Purpose: the conversation's `read_model` tool runs this workflow so that a read on a host program goes through the
engine's own path: the server section, the host lock, the working copy (`copy_on_open`) and the journal, never around
them. One read step through the adapter's own read tool; no write, no approval, no sign-off. The model's parts come
back as the stored results the adapter wrote (stories, frames, areas, loads, ...).
Decided for v1, owner may change. Units: none. Errors: the engine's own (a refused run, a host that cannot open the
copy).
"""

from typing import Any

from pydantic import BaseModel, ConfigDict

from eng_harness.block import ModelFile, workflow

READ_TOOLS = {
    "sasaah-csi-mcp": ("csi_open_model", "csi_read_model_state"),
    "etabs-mcp": ("", "etabs_read_model_state"),
    "safe-mcp": ("", "safe_read_model_state"),
}
"""The open step (empty when the engine opens the copy itself) and the read tool of each server section adapter."""


class ReadModelInput(BaseModel):
    """The model file (absolute path; its base name is the model key) and its server section's adapter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: ModelFile
    adapter: str


class ReadModelOutput(BaseModel):
    """Each part of the model's state and the stored result that holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    parts: dict[str, str]


@workflow(
    name="read_model_state",
    version=2,
    description="Read a model's state through its program, on a working copy; nothing is written.",
    copy_on_open=True,
    internal=True,
)
async def read_model_state(ctx: Any, inp: ReadModelInput) -> ReadModelOutput:
    """Open the working copy (where the adapter needs a call for it) and read the model's state once."""
    opening, reading = READ_TOOLS[inp.adapter]
    key = inp.model.name
    if opening:
        await ctx.tool(opening, {"model": key})
    result = await ctx.tool(reading, {"model": key})
    return ReadModelOutput(parts={str(name): str(ref) for name, ref in result.summary.items()})
