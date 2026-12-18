"""Writers of `harness.toml` for the desktop interface's setup pages (eng-ui linking item 4; ADR-0009).

Purpose: change one section of `harness.toml` at a time (a `[servers.<name>]` section, `[providers.decision]` or
`[providers.llm]`, `[decisions] local_only`, `[engine] engineer` or `default_mode`, `[model_servers]`) and nothing else,
safely:

1. The new file is validated by the harness's own models before it is saved: `HarnessConfig` (unknown sections are
   refused, as the harness refuses them when it reads), the servers model of spec 0002 (with lane 18's
   `[model_servers]`) and the providers model of spec 0009.
2. It is written by the in-house TOML writer, re-parsed with `tomllib` and compared with the intended data, and every
   section the writer was not asked to change is compared with the file as it was read: an unrelated section is never
   altered or dropped.
3. A write is refused when the file changed on disk since it was read (`SettingsConflictError`).
4. The previous file is kept as `harness.toml.bak` (each write). Because the writer does not keep comments, every
   time it replaces a file it did not write (no writer marker) that file is kept whole: `harness.toml.orig` the first
   time, then `harness.toml.orig.2`, `.orig.3` and so on; no copy is ever overwritten.
5. The file is flushed to disk and then replaced atomically (`os.replace` of a temporary file in the same folder, on
   Windows and POSIX).

Secrets never enter the file. Provider keys go to the system credential store through
`eng_harness.providers.KeyringCredentialStore` (spec 0009 section 4.4), named by the provider's `key_ref`. A server
secret's value goes to the same store under `server/<section>/<variable>`; this file records only its name, in the
section's `secret_env`, written by `save_server_secret_name` / `remove_server_secret_name`, and the harness reads
the value back at launch. A generic-mcp section's tool declaration (`save_server_declared_tool`) is written as
`[servers.<name>.declared_tools.<tool>]` with its `effect` and `confirm` only when it is not looser than the
packaged profile's declaration of the same tool: a looser one is refused here, and one found in a hand-written
file is ignored with a warning when the profile is merged. A section's `tool_fingerprint_pin` (the fingerprint
`pin_fingerprint` writes through `save_server_fingerprint_pin`) likewise holds only a hash, never a secret.

For v1 this module also writes the release of a decision point from shadow mode (`[decisions.shadow_released.<point>]`,
basis `owner`, with the engineer's written record) and a point's stricter-only policy override
(`[decisions.point_policies.<point>]`): a release still has to pass the existing release verification at each run, and
an override that loosens the workflow's policy is refused here and ignored with a warning when found in a file.

Units: none. Errors: `SettingsRefusedError` (invalid result, unsupported value, a server secret, a missing section),
`SettingsConflictError` (the file changed since it was read); file-system `OSError` is left alone.
"""

import hashlib
import os
import re
import tomllib
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from eng_contract.errors import ContractError
from pydantic import ValidationError

from eng_harness import _toml
from eng_harness.decisions._policy import DecisionPolicy, PointPolicyOverride, looser_fields
from eng_harness.providers import load_providers_config
from eng_harness.runs import HarnessConfig
from eng_harness.servers import ConfigError, servers_config

MARKER = "# Written by eng_harness.settings; the engineer's original file is kept as harness.toml.orig."
_SERVER_TABLES = ("servers", "cli_tools", "host_programs", "model_servers")


class SettingsRefusedError(Exception):
    """A change that is not saved: the result does not validate, holds a value the writer refuses, or a secret."""


class SettingsConflictError(Exception):
    """The file changed on disk since it was read; read it again and repeat the change."""


@dataclass(frozen=True)
class SettingsFile:
    """`harness.toml` as read: its parsed tables and the SHA-256 of its bytes (`""` when the file does not exist)."""

    path: Path
    data: Mapping[str, Any]
    sha256: str


def read_settings(path: Path) -> SettingsFile:
    """Read `path` for a later change; a missing file reads as empty.

    Raises:
        SettingsRefusedError: the file is not valid TOML or not UTF-8.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return SettingsFile(path, {}, "")
    try:
        data = tomllib.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise SettingsRefusedError(f"cannot read {path.name}: {error}") from error
    return SettingsFile(path, data, hashlib.sha256(raw).hexdigest())


def save_server(
    current: SettingsFile, name: str, section: Mapping[str, Any], *, secret_env: Collection[str] = ()
) -> SettingsFile:
    """Add or replace `[servers.<name>]` with `section` (plain `env` only).

    Raises:
        SettingsRefusedError: `secret_env` names a variable (secrets go through `save_server_secret_name` and the
            credential store; the names are not repeated in the message), or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    if secret_env:
        raise SettingsRefusedError(
            "server secrets go through save_server_secret_name and the credential store, not through save_server: "
            "this file records secret variable names only, never their values"
        )
    return _change(current, ("servers", name), dict(section))


def save_server_enabled(current: SettingsFile, name: str, enabled: bool) -> SettingsFile:
    """Switch `[servers.<name>]` on or off: `enabled = false` leaves the section out of runs, doctor and server
    tests as if absent; switching it on removes the key (the default is on, so no `enabled = true` is written).

    Raises:
        SettingsRefusedError: there is no such section, or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    servers = current.data.get("servers")
    if not isinstance(servers, Mapping) or name not in servers:
        raise SettingsRefusedError(f"there is no server section {name!r}")
    if not isinstance(enabled, bool):
        raise SettingsRefusedError("enabled: a true/false switch")
    return _change(current, ("servers", name, "enabled"), None if enabled else False)


_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FINGERPRINT = re.compile(r"^[0-9a-f]{64}$")


def _server_section(current: SettingsFile, name: str) -> Mapping[str, Any]:
    servers = current.data.get("servers")
    section = servers.get(name) if isinstance(servers, Mapping) else None
    if not isinstance(section, Mapping):
        raise SettingsRefusedError(f"there is no server section {name!r}")
    return section


def _secret_names(section: Mapping[str, Any]) -> list[str]:
    stored = section.get("secret_env")
    return [item for item in stored if isinstance(item, str)] if isinstance(stored, list | tuple) else []


def save_server_secret_name(current: SettingsFile, name: str, variable: str) -> SettingsFile:
    """Record `variable` in `[servers.<name>] secret_env` (the name only; its value lives in the credential store).

    Raises:
        SettingsRefusedError: there is no such section, the name is not a variable name, it is already a plain
            `env` variable of the section, or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    section = _server_section(current, name)
    if not isinstance(variable, str) or not _ENV_NAME.fullmatch(variable):
        raise SettingsRefusedError(f"{variable!r}: not a valid variable name for a server secret")
    env = section.get("env")
    plain = {key.upper() for key in env} if isinstance(env, Mapping) else set()
    if variable.upper() in plain:
        raise SettingsRefusedError(
            f"{variable} is already a plain variable of server {name!r} (in env): "
            "a variable is either plain or secret, never both"
        )
    names = _secret_names(section)
    if variable not in names:
        names.append(variable)
    return _change(current, ("servers", name, "secret_env"), names)


def remove_server_secret_name(current: SettingsFile, name: str, variable: str) -> SettingsFile:
    """Remove `variable` from `[servers.<name>] secret_env` (the stored value is deleted through the store).

    Raises:
        SettingsRefusedError: there is no such section, the variable is not one of its secret names, or the
            result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    section = _server_section(current, name)
    names = _secret_names(section)
    if variable not in names:
        raise SettingsRefusedError(f"{variable!r} is not a secret variable of server {name!r}")
    kept = [item for item in names if item != variable]
    return _change(current, ("servers", name, "secret_env"), kept or None)


def save_server_fingerprint_pin(current: SettingsFile, name: str, fingerprint: str) -> SettingsFile:
    """Write `tool_fingerprint_pin` on `[servers.<name>]`: the fingerprint its live tool list was read with.

    Raises:
        SettingsRefusedError: there is no such section, the fingerprint is not a SHA-256 hex digest, or the
            result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    _server_section(current, name)
    if not isinstance(fingerprint, str) or not _FINGERPRINT.fullmatch(fingerprint):
        raise SettingsRefusedError("tool_fingerprint_pin: a SHA-256 hex digest (64 lower-case hex characters)")
    return _change(current, ("servers", name, "tool_fingerprint_pin"), fingerprint)


_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


def save_server_declared_tool(current: SettingsFile, name: str, tool: str, effect: str, confirm: str) -> SettingsFile:
    """Declare one tool of a generic-mcp server: write `[servers.<name>.declared_tools.<tool>]`.

    Only a generic-mcp section may carry declarations (every other adapter's allowlist is packaged and
    reviewed). For a tool the packaged profile already declares the declaration must not be looser
    (`read` may become `write`, never the reverse; `confirm` may only become stricter), or it is refused
    in words and nothing is written; the packaged profile file itself is never edited. A tool the profile
    does not know is written as declared and becomes served with that effect and confirm. An escape-hatch
    name is refused.

    Raises:
        SettingsRefusedError: there is no such section, the adapter is not generic-mcp, the tool name,
            effect or confirm is not one the harness accepts, the declaration loosens the profile, or the
            result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    from importlib import resources

    from eng_harness.adapters._allowlist import _DENY, _MARKERS
    from eng_harness.adapters.generic_mcp._profile import (
        CONFIRM_ORDER,
        GenericProfileError,
        declared_stricter,
        load_profile,
    )
    from eng_harness.servers import DeclaredToolConfig

    section = _server_section(current, name)
    adapter = section.get("adapter")
    if adapter != "generic-mcp":
        raise SettingsRefusedError(
            f"server {name!r} ({adapter}) takes no tool declaration here: only a generic-mcp server declares "
            "tools in harness.toml (every other adapter's allowlist is packaged and reviewed; a change to it "
            "is a reviewed edit to its profile file)"
        )
    if not isinstance(tool, str) or not _TOOL_NAME.fullmatch(tool):
        raise SettingsRefusedError(f"{tool!r}: not a tool name (a lower-case name starting with a letter)")
    if _DENY.fullmatch(tool) or any(marker in tool for marker in _MARKERS):
        raise SettingsRefusedError(f"{tool} is an escape hatch and is never served")
    if effect not in ("read", "write"):
        raise SettingsRefusedError("effect: read or write")
    if confirm not in CONFIRM_ORDER:
        raise SettingsRefusedError(f"confirm: one of {', '.join(CONFIRM_ORDER)}")
    profile_name = section.get("profile")
    profile = None
    if isinstance(profile_name, str) and profile_name:
        try:
            text = (
                resources.files("eng_harness.adapters.generic_mcp")
                .joinpath(f"profiles/{profile_name}.toml")
                .read_text(encoding="utf-8")
            )
            profile = load_profile(text, f"profiles/{profile_name}.toml")
        except (OSError, GenericProfileError) as error:
            raise SettingsRefusedError(
                f"server {name!r} names profile {profile_name!r}, which is not a packaged profile: "
                f"cannot check the declaration against it ({error})"
            ) from error
    if profile is not None:
        try:
            known = profile.descriptor(tool)
        except KeyError:
            known = None
        declaration = DeclaredToolConfig.model_validate({"effect": effect, "confirm": confirm})
        if known is not None and not declared_stricter(known, declaration):
            raise SettingsRefusedError(
                f"{tool} is declared by the profile as {known.effect} with confirm "
                f"{known.confirm or ('never' if known.effect == 'read' else 'approved')}: a declaration in "
                "harness.toml can only make it stricter (read may become write, confirm may only rise), "
                "never looser"
            )
    return _change(
        current,
        ("servers", name, "declared_tools", tool),
        {"effect": effect, "confirm": confirm},
    )


_ARGS_TOOLSETS = ("etabs-mcp", "safe-mcp", "sap2000-mcp")  # their sections carry `--toolsets` in `args`
_FIELD_TOOLSETS = ("revit-mcp", "idea-statica-mcp")  # their launchers build `--toolsets` from the `toolsets` key


def save_server_toolsets(current: SettingsFile, name: str, toolsets: Collection[str]) -> SettingsFile:
    """Write the toolsets `[servers.<name>]` serves, the way its adapter keeps them.

    `core` always stays on: it is put first when the choice does not name it. An args adapter
    (`etabs-mcp`, `safe-mcp`, `sap2000-mcp`, and a generic-mcp section carrying `--toolsets`) has its
    `--toolsets` argument rewritten; a field adapter (`revit-mcp`, `idea-statica-mcp`) has its `toolsets`
    key rewritten. The configuration's own validation still refuses what it refuses (for example `plans`
    on etabs-mcp), and that refusal is this error's message.

    Raises:
        SettingsRefusedError: there is no such section, the adapter keeps no toolsets in `harness.toml`, or
            the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    servers = current.data.get("servers")
    section = servers.get(name) if isinstance(servers, Mapping) else None
    if not isinstance(section, Mapping):
        raise SettingsRefusedError(f"there is no server section {name!r}")
    chosen = _chosen_toolsets(toolsets)
    adapter = section.get("adapter")
    args = section.get("args")
    stored_args = [arg for arg in args if isinstance(arg, str)] if isinstance(args, list | tuple) else []
    if adapter in _ARGS_TOOLSETS or (adapter == "generic-mcp" and _has_toolsets_flag(stored_args)):
        return _change(current, ("servers", name, "args"), _args_with_toolsets(stored_args, chosen))
    if adapter in _FIELD_TOOLSETS:
        return _change(current, ("servers", name, "toolsets"), chosen)
    raise SettingsRefusedError(
        f"server {name!r} ({adapter}) has no toolsets setting: its tools are not chosen by toolsets in harness.toml"
    )


def _chosen_toolsets(toolsets: Collection[str]) -> list[str]:
    """The choice as written: `core` first (it always stays on), then the rest once, in the order given."""
    chosen = ["core"]
    for item in toolsets:
        if not isinstance(item, str):
            raise SettingsRefusedError(f"toolset {item!r}: a name, not a {type(item).__name__}")
        name = item.strip()
        if name and name.lower() != "core" and name not in chosen:
            chosen.append(name)
    return chosen


def _has_toolsets_flag(args: Sequence[str]) -> bool:
    return any(arg == "--toolsets" or arg.startswith("--toolsets=") for arg in args)


def _args_with_toolsets(args: Sequence[str], chosen: Sequence[str]) -> list[str]:
    """`args` with its `--toolsets` value (either spelling) replaced by `chosen`; appended when absent."""
    value = ",".join(chosen)
    out: list[str] = []
    found = False
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--toolsets":
            out += ["--toolsets", value]
            found = True
            index += 2 if index + 1 < len(args) and not args[index + 1].startswith("--") else 1
        elif arg.startswith("--toolsets="):
            out.append(f"--toolsets={value}")
            found = True
            index += 1
        else:
            out.append(arg)
            index += 1
    if not found:
        out += ["--toolsets", value]
    return out


def remove_server(current: SettingsFile, name: str) -> SettingsFile:
    """Remove `[servers.<name>]`.

    Raises:
        SettingsRefusedError: there is no such section, or the result does not validate (a `[model_servers]` entry
            still names it).
        SettingsConflictError: the file changed since `current` was read.
    """
    if name not in current.data.get("servers", {}):
        raise SettingsRefusedError(f"there is no server section {name!r}")
    return _change(current, ("servers", name), None)


def save_model_servers(current: SettingsFile, model_servers: Mapping[str, str]) -> SettingsFile:
    """Replace `[model_servers]` (model key to server section name, lane 18); an empty mapping removes the table.

    Raises:
        SettingsRefusedError: a name is not one of the server sections, or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    return _change(current, ("model_servers",), dict(model_servers) or None)


def save_provider(current: SettingsFile, role: Literal["decision", "llm"], section: Mapping[str, Any]) -> SettingsFile:
    """Add or replace `[providers.<role>]`; its key is never in the file, only the `key_ref` that names it.

    Raises:
        SettingsRefusedError: the result does not validate (spec 0009 refuses a key or any field it does not know).
        SettingsConflictError: the file changed since `current` was read.
    """
    return _change(current, ("providers", role), dict(section))


def remove_provider(current: SettingsFile, role: Literal["decision", "llm"]) -> SettingsFile:
    """Remove `[providers.<role>]`; the stored key stays in the credential store until it is deleted there.

    Raises:
        SettingsRefusedError: there is no such section.
        SettingsConflictError: the file changed since `current` was read.
    """
    if role not in current.data.get("providers", {}):
        raise SettingsRefusedError(f"there is no provider section {role!r}")
    return _change(current, ("providers", role), None)


def save_local_only(current: SettingsFile, local_only: bool) -> SettingsFile:
    """Set `[decisions] local_only` (spec 0009: only local providers are consulted when true).

    Raises:
        SettingsConflictError: the file changed since `current` was read.
    """
    return _change(current, ("decisions", "local_only"), local_only)


def save_shadow_release(current: SettingsFile, point: str, point_version: int, record: str) -> SettingsFile:
    """Release `point` from shadow mode: write `[decisions.shadow_released.<point>]` with basis `owner`.

    The record is the engineer's written reason and is kept with the release; a blank one is refused in words and
    nothing is written. The release still has to pass the existing release verification at each run.

    Raises:
        SettingsRefusedError: a blank record, a bad point version or point name, or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    if not isinstance(point, str) or not point.strip():
        raise SettingsRefusedError("point: the name of a decision point")
    if not isinstance(record, str) or not record.strip():
        raise SettingsRefusedError("write why this point may leave shadow mode: the record is kept with the release")
    if type(point_version) is not int or point_version < 1:
        raise SettingsRefusedError(f"point_version: {point_version!r} is not a point version (1 or more)")
    return _change(
        current,
        ("decisions", "shadow_released", point),
        {"point_version": point_version, "basis": "owner", "record": record.strip()},
    )


def remove_shadow_release(current: SettingsFile, point: str) -> SettingsFile:
    """Return `point` to shadow mode: remove its `[decisions.shadow_released.<point>]` entry.

    Raises:
        SettingsRefusedError: the point has no release, or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    decisions = current.data.get("decisions")
    released = decisions.get("shadow_released") if isinstance(decisions, Mapping) else None
    if not isinstance(released, Mapping) or point not in released:
        raise SettingsRefusedError(f"point {point!r} has no release to remove: it is already in shadow mode")
    return _change(current, ("decisions", "shadow_released", point), None)


def save_point_policy(
    current: SettingsFile,
    point: str,
    override: Mapping[str, Any] | PointPolicyOverride,
    base: DecisionPolicy,
) -> SettingsFile:
    """Write the stricter-only policy override `[decisions.point_policies.<point>]` over the workflow's `base`.

    Only fields that make the point stricter (or keep it) are written: `require_engineer` may go false to true,
    a tier (`model`, `llm`) may be turned off, `min_confidence` may only rise within [0.85, 1.0], and the timeouts
    may change within their bounds. An override that loosens `base` is refused in words and nothing is written; an
    empty override removes the point's entry.

    Raises:
        SettingsRefusedError: a looser field, a value out of bounds, or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    if not isinstance(point, str) or not point.strip():
        raise SettingsRefusedError("point: the name of a decision point")
    if not isinstance(base, DecisionPolicy):
        raise SettingsRefusedError("base: the workflow's policy for the point")
    try:
        chosen = (
            override
            if isinstance(override, PointPolicyOverride)
            else PointPolicyOverride.model_validate(dict(override))
        )
    except (ValidationError, TypeError, ValueError) as error:
        raise SettingsRefusedError(f"invalid point policy override: {error}") from error
    if looser := looser_fields(base, chosen):
        raise SettingsRefusedError(
            f"point policy override of {point!r} loosens {', '.join(looser)}: "
            "a policy override can only make the point stricter than the workflow's policy"
        )
    return _change(
        current,
        ("decisions", "point_policies", point),
        chosen.model_dump(exclude_none=True) or None,
    )


def save_engineer(current: SettingsFile, engineer: str | None) -> SettingsFile:
    """Set `[engine] engineer`, the name proposed to the engineer on approval pages; `None` removes the key.

    This writes the engineer's own configuration file and grants nothing by itself: the name is only proposed, and
    every answer still carries the name the engineer gives.

    Raises:
        SettingsRefusedError: a name `HarnessConfig` refuses (empty or longer than 100 characters), or the result does
            not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    if engineer is not None and not isinstance(engineer, str):
        raise SettingsRefusedError("engine.engineer: a name or nothing")
    return _change(current, ("engine", "engineer"), engineer)


def save_default_mode(current: SettingsFile, mode: str) -> SettingsFile:
    """Set `[engine] default_mode` to one of the values `EngineSection` accepts: `work_on_copy`, `approve_each_write`
    or `autonomous_logged`; any other value is refused and nothing is written.

    This writes the engineer's own configuration file and grants nothing by itself: the permission mode of a run is
    still resolved and checked when the run starts, as for a hand-written file. The key is only the default the command
    line takes when `--mode` is not given, and the engine enforces the run's mode (in every mode a delete, a save over
    an original and an always-ask tool still ask). The interface does not read the key: its runs take their mode from
    `eng_harness.runs.interface_run_settings` (ADR-0007).

    Raises:
        SettingsRefusedError: a value `EngineSection` does not accept (also `None`, which would remove the key), or the
            result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    if not isinstance(mode, str):
        raise SettingsRefusedError(f"engine.default_mode: not a permission mode: {mode!r}")
    return _change(current, ("engine", "default_mode"), mode)


def _change(current: SettingsFile, path: tuple[str, ...], value: object) -> SettingsFile:
    intended = _with(current.data, path, value)
    _validate(intended)
    try:
        text = f"{MARKER}\n{_toml.dumps(intended)}"
    except _toml.TomlValueError as error:
        raise SettingsRefusedError(f"not written: {error}") from error
    if tomllib.loads(text) != intended:  # the writer's own check: what is read back is what was meant
        raise SettingsRefusedError("not written: the written text does not read back as the intended settings")
    if _without(tomllib.loads(text), path) != _without(current.data, path):
        raise SettingsRefusedError("not written: a section that was not to change would change")
    _replace(current, text)
    return read_settings(current.path)


def _with(data: Mapping[str, Any], path: tuple[str, ...], value: object) -> dict[str, Any]:
    copy = _copy(data)
    table = copy
    for part in path[:-1]:
        child = table.get(part)
        table[part] = child = dict(child) if isinstance(child, Mapping) else {}
        table = child
    if value is None:
        table.pop(path[-1], None)
    else:
        table[path[-1]] = value
    return _prune(copy, path)


def _prune(data: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    """Drop the tables along `path` that the change left empty (an empty `[servers]` is not kept)."""
    for depth in range(len(path) - 1, 0, -1):
        parent = data
        missing = False
        for part in path[: depth - 1]:
            child = parent.get(part)
            if not isinstance(child, dict):
                missing = True  # an earlier depth already dropped this table (an emptied `[decisions]`)
                break
            parent = child
        if missing:
            continue
        key = path[depth - 1]
        if isinstance(parent.get(key), Mapping) and not parent[key]:
            parent.pop(key)  # the tables here are the writer's own copies, never the caller's mappings
    return data


def _without(data: Mapping[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    return _prune(_with(data, path, None), path)


def _copy(data: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _copy(v) if isinstance(v, Mapping) else v for k, v in data.items()}


def _validate(data: Mapping[str, Any]) -> None:
    unknown = sorted(set(data) - set(HarnessConfig.model_fields))
    if unknown:
        raise SettingsRefusedError(f"{unknown[0]}: unknown section")
    try:
        HarnessConfig.model_validate(data)
        servers_config({key: data[key] for key in _SERVER_TABLES if key in data})
        load_providers_config(data.get("providers"))
    except (ConfigError, ContractError) as error:
        raise SettingsRefusedError(str(error)) from error
    except (ValidationError, ValueError) as error:
        raise SettingsRefusedError(f"invalid settings: {error}") from error


def _replace(current: SettingsFile, text: str) -> None:
    path = current.path
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = None
    if (hashlib.sha256(raw).hexdigest() if raw is not None else "") != current.sha256:
        raise SettingsConflictError(f"{path.name} changed on disk since it was read")
    if raw is not None:
        if not raw.decode("utf-8-sig", errors="replace").startswith(MARKER):
            _keep_original(path, raw)  # a hand-written file: keep it whole, never over an earlier copy
        _atomic(path.with_name(path.name + ".bak"), raw)
    _atomic(path, text.encode("utf-8"))


def _keep_original(path: Path, data: bytes) -> None:
    """Keep `data` at the first free name of `harness.toml.orig`, `.orig.2`, `.orig.3`, ...; never over a file.

    The copy is written and flushed under a temporary name, then hard-linked to its name: the link fails when the name
    exists (even one created a moment before), and the next name is tried. Where the file system has no hard links, the
    copy is created at its name with exclusive mode instead, which also fails on an existing name.
    """
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        _flushed(temporary, data)
        number = 1
        while True:
            name = path.with_name(path.name + ".orig" + ("" if number == 1 else f".{number}"))
            try:
                os.link(temporary, name)
            except FileExistsError:
                number += 1
                continue
            except OSError:  # no hard links here (FAT, exFAT, some shares): an exclusive create is never over a file
                try:
                    _flushed(name, data)
                except FileExistsError:
                    number += 1
                    continue
            return
    finally:
        temporary.unlink(missing_ok=True)


def _flushed(path: Path, data: bytes) -> None:
    with path.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())  # durable before it is linked or replaced, not only atomic


def _atomic(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        _flushed(temporary, data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


__all__ = [
    "MARKER",
    "SettingsConflictError",
    "SettingsFile",
    "SettingsRefusedError",
    "read_settings",
    "remove_provider",
    "remove_server",
    "remove_server_secret_name",
    "remove_shadow_release",
    "save_default_mode",
    "save_engineer",
    "save_local_only",
    "save_model_servers",
    "save_point_policy",
    "save_provider",
    "save_server",
    "save_server_enabled",
    "save_server_fingerprint_pin",
    "save_server_secret_name",
    "save_server_toolsets",
    "save_shadow_release",
]
