"""Writers of `harness.toml` for the desktop interface's setup pages (eng-ui linking item 4; ADR-0009, Proposed).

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
`eng_harness.providers.KeyringCredentialStore` (spec 0009 section 4.4), named by the provider's `key_ref`. Server
secrets are not supported yet: the harness launches servers with `env` from this file only, so a variable marked
secret is refused, never written and never logged.

Not here: the release of a decision point from shadow mode (`[decisions] shadow_released`). Spec 0005 makes creating a
`ShadowRelease` a non-goal and says no release exists in phase 1, so a release record is not written by this module.

Units: none. Errors: `SettingsRefusedError` (invalid result, unsupported value, a server secret, a missing section),
`SettingsConflictError` (the file changed since it was read); file-system `OSError` is left alone.
"""

import hashlib
import os
import tomllib
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from eng_contract.errors import ContractError
from pydantic import ValidationError

from eng_harness import _toml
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
        SettingsRefusedError: `secret_env` names a variable (server secrets are not supported yet; the names are not
            repeated in the message), or the result does not validate.
        SettingsConflictError: the file changed since `current` was read.
    """
    if secret_env:
        raise SettingsRefusedError(
            "server secrets are not supported yet: the harness reads server variables from harness.toml only"
        )
    return _change(current, ("servers", name), dict(section))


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
        for part in path[: depth - 1]:
            parent = parent[part]
        key = path[depth - 1]
        if isinstance(parent.get(key), Mapping) and not parent[key]:
            parent.pop(key)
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
    "save_default_mode",
    "save_engineer",
    "save_local_only",
    "save_model_servers",
    "save_provider",
    "save_server",
]
