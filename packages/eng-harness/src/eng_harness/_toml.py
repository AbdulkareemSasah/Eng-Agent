"""A small TOML writer for `harness.toml` (lane 22 item 4; ADR-0009, Proposed: no TOML-writing dependency).

Purpose: write the value types `harness.toml` holds (tables, strings, integers, finite floats, booleans and arrays
of those scalars) and refuse anything else instead of guessing. The caller re-parses the text with `tomllib` and
compares it with what it meant to write. Units: none. Errors: `TomlValueError` for a value it does not write.
"""

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

_BARE = re.compile(r"^[A-Za-z0-9_-]+$")
_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


class TomlValueError(ValueError):
    """A value the writer does not handle; `key` is its dotted key."""

    def __init__(self, key: str, message: str) -> None:
        super().__init__(f"{key}: {message}")
        self.key = key


def dumps(data: Mapping[str, Any]) -> str:
    """The TOML text of `data`: scalar keys of a table first, then its sub-tables under `[dotted.header]` lines.

    Raises:
        TomlValueError: a value that is not a table, string, integer, finite float, boolean or an array of scalars of
            one of those types (an empty array is written as `[]`).
    """
    lines: list[str] = []
    _table(lines, (), data)
    return "\n".join(lines).strip("\n") + "\n"


def _table(lines: list[str], path: tuple[str, ...], table: Mapping[str, Any]) -> None:
    scalars = [(k, v) for k, v in table.items() if not isinstance(v, Mapping)]
    tables = [(k, v) for k, v in table.items() if isinstance(v, Mapping)]
    if path and (scalars or not tables):
        lines.extend(["", f"[{'.'.join(_key(part) for part in path)}]"])
    for key, value in scalars:
        lines.append(f"{_key(key)} = {_value('.'.join((*path, key)), value)}")
    for key, value in tables:
        _table(lines, (*path, key), value)


def _key(key: object) -> str:
    if not isinstance(key, str):
        raise TomlValueError(repr(key), "a key must be a string")
    return key if _BARE.fullmatch(key) else _string(key)


def _value(key: str, value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TomlValueError(key, "only finite floats are written")
        return repr(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
        items = list(value)
        kinds = {type(item) for item in items}
        if len(kinds) > 1 or any(isinstance(item, Mapping | Sequence) and not isinstance(item, str) for item in items):
            raise TomlValueError(key, "an array holds scalars of one type only")
        return "[" + ", ".join(_value(key, item) for item in items) + "]"
    raise TomlValueError(key, f"a value of type {type(value).__name__} is not written")


def _string(text: str) -> str:
    out = []
    for char in text:
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'
