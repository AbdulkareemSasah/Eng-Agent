"""Server, command-line tool and host-program sections of `harness.toml` (spec 0002 section 4.2).

Spec 0006 owns where the file is found and its `[engine]` section; this module reads only `[servers.*]`,
`[cli_tools.*]` and `[host_programs.*]`. All timeouts are whole seconds and have no default (process 11 section 9).
"""

import ipaddress
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator, model_validator

_FORBIDDEN_ARGS = ("--enable-script", "--enable-generic-invoke", "--allow-attached-writes", "--read-only")
_ADAPTER_ONLY_ARGS = ("--call-timeout-sec", "--audit-log")
_ADAPTER_ONLY_ENV = "SASAAH_CSI_CALL_TIMEOUT_SEC"
_CSI_ADAPTER = "sasaah-csi-mcp"
_ETABS_ADAPTER = "etabs-mcp"  # spec 0016 section 4.2
_ETABS_PRODUCT = "ETABS"  # the one product the etabs-mcp server drives (spec 0016 section 4.2)
# The three server timeouts travel in `args`, never as section keys, so no server default ever governs a run
# (spec 0016 section 4.2 rule 1).
_ETABS_TIMEOUT_FLAGS = ("--timeout-fast", "--timeout-normal", "--timeout-long")
_SAFE_ADAPTER = "safe-mcp"  # spec 0017 section 4.1
_SAFE_PRODUCT = "SAFE"  # the one product the safe-mcp server drives (spec 0017 section 4.1)
_SAP2000_ADAPTER = "sap2000-mcp"  # spec 0018 section 4.1
_SAP2000_PRODUCT = "SAP2000"  # the one product the sap2000-mcp server drives (spec 0018 section 4.1)
_GENERIC_ADAPTER = "generic-mcp"  # spec 0022 section 4.2: one adapter for every non-CSI server
_DXF_PROFILE = "dxf_mcp"  # the packaged profile stem whose server is dxf-mcp (B-990)
_IDEA_ADAPTER = "sasaah-idea-mcp"  # spec 0014 section 4.2
_IDEA_ROUTES = ("native", "rest")
_IDEA_ARG = "--disable-script"  # the one argument the section may carry; the adapter adds the rest from the keys
# The three aliases of each server option (E/IdeaModels.cs:441-452): the adapter sets options by argument only.
_IDEA_ENV_PREFIXES = ("SASAAH_IDEA_", "SASAH_IDEA_", "IDEA_")
_IDEA_STATICA_ADAPTER = "idea-statica-mcp"  # spec 0020 section 4.2
_IDEA_STATICA_PRODUCT = "IDEA"  # the one product the idea-statica-mcp server drives (spec 0020 section 4.2)
_IDEA_STATICA_ROUTES = ("legacy21", "rest")  # `auto` is refused: a run names the backend it tested (spec 0020 4.2)
# The three server timeouts travel in `args`, never as section keys, so no server default ever governs a run.
_IDEA_STATICA_TIMEOUT_FLAGS = ("--timeout-fast", "--timeout-normal", "--timeout-long")
_IDEA_STATICA_REFUSED_TOOLSETS = frozenset({"view"})  # not served (spec 0020 section 4.4, Q4)
_IDEA_STATICA_ENV_PREFIXES = ("ENG_", "IDEA_")  # every option is passed by argument, never by environment
_REVIT_ADAPTER = "sasaah-revit-mcp"  # spec 0011 section 4.2
_REVIT_FORBIDDEN_ARGS = (
    "--enable-send-code",
    "--enable-adaptive-bake",
    "--cache-send-code-bodies",
    "--toolsets",
    "--pipe-name",
    "--bridge-timeout-ms",
    "--disable-send-code",
    "--disable-adaptive-bake",
    "--no-cache-send-code-bodies",
)
_REVIT_MCP_ADAPTER = "revit-mcp"  # spec 0019 section 4.2
_REVIT_MCP_PRODUCT = "Revit"  # the one product the revit-mcp server drives (spec 0019 section 4.2)
# Flags a revit-mcp section must never carry in `args` (spec 0019 section 4.2 rules 3 and 4): the adapter adds the
# attach mode, the instance, the toolsets, the workspace and the plans folder from the section, and a live run never
# lists unverified tools. The server has neither --call-timeout-sec nor --audit-log (refused for every adapter).
_REVIT_MCP_FORBIDDEN_ARGS = (
    "--host-mode",
    "--host-instance",
    "--toolsets",
    "--workspace",
    "--plans-dir",
    "--include-unverified",
)
# The server-side timeouts travel in `args`, never as section keys, so no server default ever governs a run.
_REVIT_MCP_TIMEOUT_FLAGS = ("--timeout-fast", "--timeout-normal", "--timeout-long")
# Every ENG_* and REVIT_MCP_* name is a server option set by argument, never by the environment (spec 0019 section 4.2).
_REVIT_MCP_FORBIDDEN_ENV = ("ENG_", "REVIT_MCP_")
# The CSI products a server section can name (spec 0008 4.1, spec 0012 4.3);
# the adapter's profile registry holds the same names.
KNOWN_PRODUCTS = ("ETABS", "SAFE", "SAP2000")
# Substrings that mark an escape-hatch tool name (script, generic invoke, table write); the full deny list is the
# allowlist's (spec 0002 section 4.5.1).
_ESCAPE_MARKERS = ("script", "invoke", "eval", "tables_apply")


class ConfigError(Exception):
    """A configuration key is missing, invalid or forbidden; raised before any run.

    Attributes:
        key: Dotted path of the offending key, or the file name when the file itself is unusable.
    """

    def __init__(self, key: str, message: str) -> None:
        super().__init__(f"{key}: {message}")
        self.key = key


def _absolute(value: str) -> str:
    if not (PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()):
        raise ValueError("path must be absolute")
    return value


def _loopback_url(value: str) -> str:
    """Return `value` when it is a plain http(s) URL without credentials whose host is loopback (spec 0014 AC1)."""
    try:
        parts = urlsplit(value)
        host = parts.hostname
        _ = parts.port  # reading it validates the port: a ValueError is the refusal
    except ValueError as error:
        raise ValueError(f"service_url is not a valid URL: {error}") from error
    if (
        parts.scheme not in ("http", "https")
        or host is None
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError("service_url must be an http or https URL with a host and no credentials")
    if host != "localhost":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("service_url must point at a loopback host (127.0.0.1, ::1 or localhost)")
    return value


Seconds = Annotated[int, Field(strict=True, ge=1)]  # unit: s


def _flag_value(args: tuple[str, ...], flag: str) -> str | None:
    """The value of `--flag value` or `--flag=value` in server `args`; `None` when absent or bare."""
    for index, arg in enumerate(args):
        if arg == flag and index + 1 < len(args) and not args[index + 1].startswith("--"):
            return args[index + 1]
        if arg.startswith(flag + "="):
            return arg.partition("=")[2]
    return None


def _flag_present(args: tuple[str, ...], flag: str) -> bool:
    """Whether server `args` carry `--flag`, bare or with a value."""
    return flag in args or any(arg.startswith(flag + "=") for arg in args)


# Single-value flags every standalone section may carry at most once (lane 13): this validator reads
# the first occurrence while a server's argparse takes the last, so a repeat could smuggle a
# different value (attach mode, a plans toolset) past the per-adapter checks below. `--allow-dir` is
# the exception on revit-mcp, whose server appends each occurrence (the doctor reads them all).
_REPEATED_FLAG_GUARD = (
    "--toolsets",
    "--host-mode",
    "--host-instance",
    "--workspace",
    "--plans-dir",
    "--allow-dir",
    "--timeout-fast",
    "--timeout-normal",
    "--timeout-long",
)


def _refuse_repeated_flags(args: tuple[str, ...], flags: Sequence[str]) -> None:
    """Refuse more than one occurrence of any `flags` entry in `args`, in either spelling."""
    for flag in flags:
        if sum(1 for arg in args if arg == flag or arg.startswith(flag + "=")) > 1:
            raise ValueError(f"args must not repeat {flag} (the validator reads the first, argparse the last)")


def _idea_statica_args(args: tuple[str, ...]) -> None:
    """Refuse every argument but the three server timeouts, each with a whole number of seconds (spec 0020 4.2).

    The launcher builds the toolsets, host mode, workspace and constants, so `args` may not carry them: the server
    would ignore an unknown argument with only a warning.
    """
    index = 0
    while index < len(args):
        name, equals, inline = args[index].partition("=")
        if name not in _IDEA_STATICA_TIMEOUT_FLAGS:
            raise ValueError(
                f"argument {name} is not permitted for {_IDEA_STATICA_ADAPTER}: only the --timeout-* flags "
                "(the launcher builds the other options)"
            )
        if equals:
            value, index = inline, index + 1
        elif index + 1 < len(args) and not args[index + 1].startswith("--"):
            value, index = args[index + 1], index + 2
        else:
            raise ValueError(f"argument {name} needs a value")
        if not value.isdigit():
            raise ValueError(f"argument {name} needs a whole number of seconds")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReleaseMarked(_Model):
    """Release mark of an allowlist or `[cli_tools.*]` entry (spec 0002 section 4.5.1, AC38).

    `unreleased` is a project-lane tool not yet through the release lane (ADR-0026); it needs `release_record`, the
    repository-relative path of its gap report or session record, which a `released` entry must not carry.
    """

    release: Literal["released", "unreleased"] = "released"
    release_record: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _release_consistent(self) -> Self:
        if (self.release == "unreleased") != (self.release_record is not None):
            raise ValueError("release_record is required exactly when release is unreleased")
        path = PureWindowsPath(self.release_record or "")  # also splits on "/"
        if path.anchor or ".." in path.parts:
            raise ValueError("release_record must be a repository-relative path")
        return self


_STANDALONE_ADAPTERS = (
    _ETABS_ADAPTER,
    _SAFE_ADAPTER,
    _SAP2000_ADAPTER,
    _IDEA_STATICA_ADAPTER,
    _REVIT_MCP_ADAPTER,
)  # one shared pin, no per-adapter commit field
# Flags a safe-mcp section must never carry in `args` (spec 0017 section 4.1: runs close what they started,
# keep the server backup on, and never address an instance the run did not launch).
_SAFE_FORBIDDEN_ARGS = (
    "--allow-replace-model",
    "--keep-host-on-exit",
    "--no-backup",
    "--host-instance",
    "--no-include-unverified",
)
# The server-side timeouts travel in `args`, never as section keys, so no server default ever governs a run.
_SAFE_TIMEOUT_FLAGS = ("--timeout-fast", "--timeout-normal", "--timeout-long")
# Toolsets the harness never enables (spec 0017 section 4.1 rule 3: sequencing lives in the harness engine).
_SAFE_REFUSED_TOOLSETS = frozenset({"plans", "view", "host_design"})
# Flags a sap2000-mcp section must never carry in `args` (spec 0018 section 4.1 rule 3: runs launch what they
# close, keep the server backup on, and never address an instance the run did not launch or the engineer's own;
# `--allow-classical-ini-preset` would let the server rewrite the owner's SAP2000 ini at launch).
_SAP2000_FORBIDDEN_ARGS = (
    "--allow-replace-model",
    "--keep-host-on-exit",
    "--no-backup",
    "--host-instance",
    "--allow-view-on-attached",
    "--allow-classical-ini-preset",
    "--no-include-unverified",
)
# The server-side timeouts travel in `args`, never as section keys, so no server default ever governs a run.
_SAP2000_TIMEOUT_FLAGS = ("--timeout-fast", "--timeout-normal", "--timeout-long")
# Toolsets the harness never enables (spec 0018 section 4.1 rule 3: sequencing lives in the harness engine;
# the design toolset is served, unlike on safe-mcp).
_SAP2000_REFUSED_TOOLSETS = frozenset({"plans", "view"})


class BuildPin(_Model):
    """Pinned server build (spec section 4.3.4).

    The Sasaah servers pin `sasaah_commit` and `exe_sha256`. An `etabs-mcp`, `safe-mcp`, `sap2000-mcp`,
    `revit-mcp` or `idea-statica-mcp` section pins `server_commit` (the standalone-server repository commit),
    `uv_lock_sha256` and `version` instead (spec 0016 section 4.2, spec 0017 section 4.1, spec 0019 section 4.2,
    spec 0020 section 4.2; a Python server has no executable hash, ADR-0037):
    the section validator normalizes the commit and version onto the shared fields the build check
    and doctor read.
    """

    sasaah_commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    exe_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    server_commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    uv_lock_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    version: str | None = Field(default=None, min_length=1)
    server_info_version: str | None = None
    addin_sha256: tuple[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")], ...] = ()
    addin_paths: tuple[str, ...] = Field(default=(), validate_default=True)

    @field_validator("addin_paths")
    @classmethod
    def _addin_paths_check(cls, value: tuple[str, ...], info: ValidationInfo) -> tuple[str, ...]:
        for path in value:
            _absolute(path)
        sha = info.data.get("addin_sha256", ())
        if len(sha) != len(value):
            raise ValueError("addin_paths and addin_sha256 must have equal lengths")
        return value


class RoleConfig(_Model):
    """One server process: the timeout classes it serves and its server-wide call timeout (s)."""

    classes: tuple[str, ...] = Field(min_length=1)
    call_timeout_s: Seconds


class DeclaredToolConfig(_Model):
    """One `[servers.<name>.declared_tools.<tool>]` declaration (lane 18 D5, v1).

    The engineer's own declaration of one tool of a generic-mcp server, merged onto the packaged
    profile only in the safer direction (see `adapters.generic_mcp._profile.merge_declared_tools`).
    """

    effect: Literal["read", "write"]
    confirm: Literal["never", "owned", "approved", "host_dialog"] | None = None


class ServerConfig(_Model):
    """One `[servers.<name>]` section."""

    adapter: str
    # The reviewed server profile (spec 0022 section 4.3): required for generic-mcp, refused for other
    # adapters. Declared before `args`/`env` so their validators can refuse a dxf-mcp section's own
    # `--allow-dir`/`DXF_ALLOWED_DIRS` (B-990); the launcher owns the server's confinement.
    profile: str | None = Field(default=None, validate_default=True)
    command: str
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = Field(default_factory=dict)
    # Names of environment variables whose values live in the credential store, never in this file (lane 18 D4);
    # a name here must not also be a key of `env`.
    secret_env: tuple[str, ...] = Field(default=(), validate_default=True)
    # The engineer's pin of this server's tool-list fingerprint; when set it replaces the packaged
    # allowlist/profile fingerprint in the build check and in doctor's tool-list rows (lane 18 D4).
    tool_fingerprint_pin: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    # The engineer's tool declarations for a generic-mcp section (lane 18 D5, v1): merged onto the
    # packaged profile only in the safer direction; every other adapter's allowlist is packaged and
    # reviewed, so the key is refused there.
    declared_tools: Mapping[Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")], DeclaredToolConfig] = Field(
        default_factory=dict, validate_default=True
    )
    toolsets: tuple[str, ...] = Field(default=(), validate_default=True)
    client_grace_s: Seconds
    max_restarts_per_run: int = Field(default=1, ge=0)  # software setting
    shutdown_grace_s: Seconds = 10  # software setting, s
    build: BuildPin
    host_key: str
    # spec 0019 section 4.2: the revit-mcp checkout the build check reads (HEAD and uv.lock); revit-mcp only
    checkout: str | None = Field(default=None, validate_default=True)
    pipe_name: str | None = Field(default=None, validate_default=True)
    # The host product (spec 0008 4.1): required for CSI; defaults to IDEA or Revit for their adapters.
    # A generic-mcp section names no product (the profile names the server).
    product: str = Field(default="", validate_default=True)
    mcp_mode: str = "legacy"  # spec section 11 Q3
    # spec 0002 section 4.2 rule 5; a non-boolean is a ConfigError; validated when absent too (the IDEA rule below)
    audit_log: bool = Field(default=True, strict=True, validate_default=True)
    # The engineer's on/off switch: a section with `enabled = false` is left out of a run, the doctor and a
    # server test as if absent (no start, no routing, no preflight); the key is absent whenever it is on.
    enabled: bool = Field(default=True, strict=True, validate_default=True)
    route: str | None = None  # spec 0002 section 4.2 rule 5; the allowlist load checks it (AC41), IDEA's values here
    roles: Mapping[str, RoleConfig] = Field(min_length=1)
    service_url: str | None = None  # spec 0014 section 4.2: IDEA only, loopback, passed as --service-url
    idea_dir: str | None = None  # spec 0014 section 4.2: IDEA only, absolute, passed as --idea-dir
    # spec 0020 section 4.2: idea-statica-mcp only; an absolute install directory or a version, as --host-instance
    # spec 0019 section 4.2: revit-mcp only either; there a Revit process id (a positive integer as a string)
    host_instance: str | None = None
    # spec 0019 section 4.2 rule 3: revit-mcp only; an absolute path, passed as --workspace
    workspace: str | None = None
    # spec 0011 §4.8: `[servers.revit.parameters.<family>]` role map; other adapters must omit it
    parameters: Mapping[str, Mapping[str, Mapping[str, Any]]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _default_product(cls, data: object) -> object:
        if isinstance(data, dict) and "product" not in data:
            if data.get("adapter") in (_REVIT_ADAPTER, _REVIT_MCP_ADAPTER):
                return {**data, "product": "Revit"}
            if data.get("adapter") == _ETABS_ADAPTER:
                return {**data, "product": _ETABS_PRODUCT}
            if data.get("adapter") == _SAFE_ADAPTER:
                return {**data, "product": _SAFE_PRODUCT}
            if data.get("adapter") == _SAP2000_ADAPTER:
                return {**data, "product": _SAP2000_PRODUCT}
            if data.get("adapter") == _IDEA_STATICA_ADAPTER:
                return {**data, "product": _IDEA_STATICA_PRODUCT}
        return data

    @field_validator("command")
    @classmethod
    def _command_absolute(cls, value: str) -> str:
        return _absolute(value)

    @field_validator("profile")
    @classmethod
    def _profile_generic(cls, value: str | None, info: ValidationInfo) -> str | None:
        if info.data.get("adapter") == _GENERIC_ADAPTER:
            if not value:
                raise ValueError("profile is required for generic-mcp (profiles/<name>.toml)")
            if re.fullmatch(r"[a-z][a-z0-9_]*", value) is None:
                raise ValueError("profile must be a file stem (profiles/<name>.toml)")
            return value
        if value is not None:
            raise ValueError("profile is only for generic-mcp")
        return value

    @field_validator("declared_tools")
    @classmethod
    def _declared_tools_generic(
        cls, value: Mapping[str, DeclaredToolConfig], info: ValidationInfo
    ) -> Mapping[str, DeclaredToolConfig]:
        if value and info.data.get("adapter") != _GENERIC_ADAPTER:
            raise ValueError(
                "declared_tools is only for generic-mcp (other adapters' allowlists are packaged and reviewed)"
            )
        return value

    @field_validator("checkout")
    @classmethod
    def _checkout_revit_mcp(cls, value: str | None, info: ValidationInfo) -> str | None:
        if info.data.get("adapter") == _REVIT_MCP_ADAPTER:
            if value is None:
                raise ValueError("checkout is required for revit-mcp (the build check reads its HEAD and uv.lock)")
            return _absolute(value)
        if value is not None:
            raise ValueError("checkout is only for revit-mcp")
        return value

    @field_validator("pipe_name")
    @classmethod
    def _pipe_name_revit(cls, value: str | None, info: ValidationInfo) -> str | None:
        if info.data.get("adapter") == _REVIT_ADAPTER and (not value or not value.strip()):
            raise ValueError("pipe_name is required for Revit")
        return value

    @field_validator("product")
    @classmethod
    def _product_known(cls, value: str, info: ValidationInfo) -> str:
        adapter = info.data.get("adapter")
        if adapter == _GENERIC_ADAPTER:
            if value:
                raise ValueError(f"product is refused for {_GENERIC_ADAPTER} (the profile names the server)")
            return ""
        if adapter == _IDEA_ADAPTER:
            if value and value != "IDEA":
                raise ValueError(f"unknown product {value!r} for {_IDEA_ADAPTER}; omit product or use 'IDEA'")
            return "IDEA"
        if adapter == _REVIT_ADAPTER:
            if value != "Revit":
                raise ValueError(f"product must be 'Revit', not {value!r}")
            return "Revit"
        if adapter == _REVIT_MCP_ADAPTER:
            if value != _REVIT_MCP_PRODUCT:
                raise ValueError(f"product must be 'Revit' for {_REVIT_MCP_ADAPTER}, not {value!r}")
            return _REVIT_MCP_PRODUCT
        if adapter == _ETABS_ADAPTER:
            if value != _ETABS_PRODUCT:
                raise ValueError(f"unknown product {value!r} for {_ETABS_ADAPTER}; omit product or use 'ETABS'")
            return _ETABS_PRODUCT
        if adapter == _SAFE_ADAPTER:
            if value != _SAFE_PRODUCT:
                raise ValueError(f"unknown product {value!r} for {_SAFE_ADAPTER}; omit product or use 'SAFE'")
            return _SAFE_PRODUCT
        if adapter == _SAP2000_ADAPTER:
            if value != _SAP2000_PRODUCT:
                raise ValueError(f"unknown product {value!r} for {_SAP2000_ADAPTER}; omit product or use 'SAP2000'")
            return _SAP2000_PRODUCT
        if adapter == _IDEA_STATICA_ADAPTER:
            if value != _IDEA_STATICA_PRODUCT:
                raise ValueError(f"unknown product {value!r} for {_IDEA_STATICA_ADAPTER}; omit product or use 'IDEA'")
            return _IDEA_STATICA_PRODUCT
        if not value:
            raise ValueError("product is required")
        if value not in KNOWN_PRODUCTS:
            raise ValueError(f"unknown product {value!r}; one of {', '.join(KNOWN_PRODUCTS)}")
        return value

    @field_validator("build")
    @classmethod
    def _build_revit(cls, value: BuildPin, info: ValidationInfo) -> BuildPin:
        if info.data.get("adapter") == _REVIT_ADAPTER and (not value.addin_paths or not value.addin_sha256):
            raise ValueError("build.addin_paths and build.addin_sha256 are required for Revit")
        return value

    @field_validator("args")
    @classmethod
    def _args_allowed(cls, value: tuple[str, ...], info: ValidationInfo) -> tuple[str, ...]:
        adapter = info.data.get("adapter")
        for arg in value:
            name = arg.split("=", 1)[0]
            if name in _FORBIDDEN_ARGS or name in _ADAPTER_ONLY_ARGS:
                raise ValueError(f"argument {name} is forbidden (set by the adapter only or enables an escape hatch)")
            if adapter == _SAFE_ADAPTER and name in _SAFE_FORBIDDEN_ARGS:
                raise ValueError(f"argument {name} is forbidden for {_SAFE_ADAPTER} (spec 0017 section 4.1)")
            if adapter == _SAP2000_ADAPTER and name in _SAP2000_FORBIDDEN_ARGS:
                raise ValueError(f"argument {name} is forbidden for {_SAP2000_ADAPTER} (spec 0018 section 4.1)")
            # The IDEA server ignores unknown arguments with only a warning, so a typo would pass silently (4.2 rule 4).
            if adapter == _IDEA_ADAPTER and arg != _IDEA_ARG:
                raise ValueError(
                    f"argument {arg} is not permitted for {_IDEA_ADAPTER}: only {_IDEA_ARG}; "
                    "the folder and the service URL come from the idea_dir and service_url keys"
                )
            if adapter == _REVIT_ADAPTER and name in _REVIT_FORBIDDEN_ARGS:
                raise ValueError(f"argument {name} is forbidden (adapter-only or enables an escape hatch)")
            if adapter == _REVIT_MCP_ADAPTER and name in _REVIT_MCP_FORBIDDEN_ARGS:
                raise ValueError(f"argument {name} is forbidden for {_REVIT_MCP_ADAPTER} (spec 0019 section 4.2)")
            # B-990: the launcher adds `--allow-dir` for the run folder and workspace itself; a dxf-mcp
            # section may not widen or replace its own confinement through `args`.
            if adapter == _GENERIC_ADAPTER and info.data.get("profile") == _DXF_PROFILE and name == "--allow-dir":
                raise ValueError(
                    "argument --allow-dir is forbidden in args for dxf-mcp "
                    "(the launcher adds --allow-dir for the run folder and workspace)"
                )
            if adapter == _ETABS_ADAPTER and name == "--allow-replace-model":
                raise ValueError(
                    "argument --allow-replace-model is forbidden "
                    "(an open, create or close on an attached host stays host_owned, spec 0016 section 4.8)"
                )
        if adapter in (*_STANDALONE_ADAPTERS, _GENERIC_ADAPTER):
            guard = tuple(
                flag for flag in _REPEATED_FLAG_GUARD if adapter != _REVIT_MCP_ADAPTER or flag != "--allow-dir"
            )
            _refuse_repeated_flags(value, guard)
        if adapter == _ETABS_ADAPTER:
            toolsets = _flag_value(value, "--toolsets")
            if not toolsets:
                # Without --toolsets the server default enables the plans toolset, which the harness never serves.
                raise ValueError("args must contain --toolsets (the server default enables the plans toolset)")
            if "plans" in {item.strip().lower() for item in toolsets.split(",")}:
                raise ValueError("args must not enable the plans toolset (sequencing lives in the harness engine)")
            if _flag_present(value, "--host-instance") and _flag_value(value, "--host-mode") == "launch":
                raise ValueError("args must not carry --host-instance in launch mode (attach by pid only)")
            for flag in _ETABS_TIMEOUT_FLAGS:
                if not _flag_present(value, flag):
                    raise ValueError(f"args must contain {flag} (no server default ever governs a run)")
        if adapter == _SAFE_ADAPTER:
            toolsets = _flag_value(value, "--toolsets")
            if not toolsets:
                # Without --toolsets the server default enables the plans toolset, which the harness never serves.
                raise ValueError("args must contain --toolsets (the server default enables the plans toolset)")
            refused = _SAFE_REFUSED_TOOLSETS & {item.strip().lower() for item in toolsets.split(",")}
            if refused:
                raise ValueError(f"args must not enable the {sorted(refused)[0]} toolset (the harness never serves it)")
            if _flag_value(value, "--host-mode") != "launch":
                # The server default attaches; attach is for the owner's hand sessions only and never runs.
                raise ValueError("args must contain --host-mode launch (attach never appears in harness.toml)")
            for flag in _SAFE_TIMEOUT_FLAGS:
                if not _flag_present(value, flag):
                    raise ValueError(f"args must contain {flag} (no server default ever governs a run)")
            if "--include-unverified" not in value:
                # The server lists only verified tools without it, and no safe-mcp tool is verified
                # at the pinned commit, so a section without the flag gets an empty tools/list and
                # every run stops at the build check (lane 12, proved against the installed server).
                raise ValueError(
                    "args must contain --include-unverified (the server lists only verified tools "
                    "without it, and none is verified at the pinned commit)"
                )
        if adapter == _SAP2000_ADAPTER:
            toolsets = _flag_value(value, "--toolsets")
            if not toolsets:
                # Without --toolsets the server default enables the plans toolset, which the harness never serves.
                raise ValueError("args must contain --toolsets (the server default enables the plans toolset)")
            refused = _SAP2000_REFUSED_TOOLSETS & {item.strip().lower() for item in toolsets.split(",")}
            if refused:
                raise ValueError(f"args must not enable the {sorted(refused)[0]} toolset (the harness never serves it)")
            if _flag_value(value, "--host-mode") != "launch":
                # The server default attaches; attach is for the owner's hand sessions only and never runs.
                raise ValueError("args must contain --host-mode launch (attach never appears in harness.toml)")
            for flag in _SAP2000_TIMEOUT_FLAGS:
                if not _flag_present(value, flag):
                    raise ValueError(f"args must contain {flag} (no server default ever governs a run)")
            if "--include-unverified" not in value:
                # The server lists only verified tools without it, and no sap2000-mcp tool is verified
                # at the pinned commit, so a section without the flag gets an empty tools/list and
                # every run stops at the build check (lane 9b, observed on the real server).
                raise ValueError(
                    "args must contain --include-unverified (the server lists only verified tools "
                    "without it, and none is verified at the pinned commit)"
                )
        if adapter == _IDEA_STATICA_ADAPTER:
            _idea_statica_args(value)
        if adapter == _GENERIC_ADAPTER:
            toolsets = _flag_value(value, "--toolsets")
            if toolsets is not None and "plans" in {item.strip().lower() for item in toolsets.split(",")}:
                raise ValueError("args must not enable the plans toolset (sequencing lives in the harness engine)")
        if adapter == _REVIT_MCP_ADAPTER:
            for flag in _REVIT_MCP_TIMEOUT_FLAGS:
                if not _flag_present(value, flag):
                    raise ValueError(f"args must contain {flag} (no server default ever governs a run)")
        return value

    @field_validator("env")
    @classmethod
    def _env_allowed(cls, value: Mapping[str, str], info: ValidationInfo) -> Mapping[str, str]:
        names = {key.upper(): item for key, item in value.items()}  # Windows env names are case-insensitive
        if len(names) != len(value):
            raise ValueError("env names that differ only in case collide on Windows (SASAAH_CSI_DISABLE_SCRIPT check)")
        if "SASAAH_CSI_ENABLE_SCRIPT" in names:
            raise ValueError("SASAAH_CSI_ENABLE_SCRIPT is forbidden")
        if names.get("SASAAH_CSI_DISABLE_SCRIPT", "true").lower() != "true":
            raise ValueError("SASAAH_CSI_DISABLE_SCRIPT must be true")
        if _ADAPTER_ONLY_ENV in names:
            raise ValueError(f"{_ADAPTER_ONLY_ENV} is set by the adapter only")
        adapter = info.data.get("adapter")
        # B-990: `DXF_ALLOWED_DIRS` is the env spelling of the launcher-owned `--allow-dir` confinement.
        if adapter == _GENERIC_ADAPTER and info.data.get("profile") == _DXF_PROFILE and "DXF_ALLOWED_DIRS" in names:
            raise ValueError(
                "env DXF_ALLOWED_DIRS is forbidden for dxf-mcp "
                "(the launcher adds --allow-dir for the run folder and workspace)"
            )
        if adapter == _IDEA_ADAPTER:
            for name in names:
                if name.startswith(_IDEA_ENV_PREFIXES):
                    raise ValueError(f"{name} is forbidden for {_IDEA_ADAPTER} (an alias of a server option)")
        if adapter == _SAFE_ADAPTER:
            # Every ENG_* name is a CLI-over-env-over-default server option (safe_mcp/config.py); the adapter
            # sets options by argument only, exactly like the IDEA rule above.
            for name in names:
                if name.startswith("ENG_") or name == "SAFE_MCP_FAKE_HOST":
                    raise ValueError(f"{name} is forbidden for {_SAFE_ADAPTER} (an alias of a server option)")
        if adapter == _SAP2000_ADAPTER:
            # Every ENG_* name is a CLI-over-env-over-default server option (sap2000_mcp/config.py); the
            # adapter sets options by argument only, exactly like the IDEA rule above.
            for name in names:
                if name.startswith("ENG_"):
                    raise ValueError(f"{name} is forbidden for {_SAP2000_ADAPTER} (an alias of a server option)")
        if adapter == _IDEA_STATICA_ADAPTER:
            for name in names:
                if name.startswith(_IDEA_STATICA_ENV_PREFIXES):
                    raise ValueError(f"{name} is forbidden for {_IDEA_STATICA_ADAPTER} (an alias of a server option)")
        if adapter == _REVIT_MCP_ADAPTER:
            for name in names:
                if name.startswith(_REVIT_MCP_FORBIDDEN_ENV):
                    raise ValueError(f"{name} is forbidden for {_REVIT_MCP_ADAPTER} (a server option, set by argument)")
        if adapter == _REVIT_ADAPTER:
            for name in names:
                if name.startswith("SASAAH_MCP_"):
                    raise ValueError(f"{name} is forbidden for {_REVIT_ADAPTER} (adapter-only)")
        return value

    @field_validator("secret_env")
    @classmethod
    def _secret_env_names(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        seen: set[str] = set()
        for name in value:
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is None:
                raise ValueError(f"secret_env name {name!r} is not a valid environment variable name")
            if name.upper() in seen:
                raise ValueError(f"secret_env name {name!r} is listed twice")
            seen.add(name.upper())
        return value

    @model_validator(mode="after")
    def _secret_env_not_in_env(self) -> Self:
        plain = {key.upper() for key in self.env}  # Windows env names are case-insensitive
        for name in self.secret_env:
            if name.upper() in plain:
                raise ValueError(
                    f"{name} is listed in both env and secret_env: a variable is either plain (in env) "
                    "or secret (its value in the credential store), never both"
                )
        return self

    @field_validator("toolsets")
    @classmethod
    def _toolsets_allowed(cls, value: tuple[str, ...], info: ValidationInfo) -> tuple[str, ...]:
        for name in value:
            if any(marker in name.lower() for marker in _ESCAPE_MARKERS):
                raise ValueError(f"toolset {name} includes an escape hatch")
        if info.data.get("adapter") == _GENERIC_ADAPTER and any(name.lower() == "plans" for name in value):
            raise ValueError(f"toolset plans is forbidden for {_GENERIC_ADAPTER} (sequencing lives in the engine)")
        if info.data.get("adapter") == _IDEA_STATICA_ADAPTER:
            for name in value:
                if name.lower() in _IDEA_STATICA_REFUSED_TOOLSETS:
                    raise ValueError(f"toolset {name} is forbidden for {_IDEA_STATICA_ADAPTER} (not served)")
        if info.data.get("adapter") == _REVIT_ADAPTER and value:
            raise ValueError("toolsets is forbidden for Revit (the allowlist is the filter)")
        if info.data.get("adapter") == _ETABS_ADAPTER and any(name.lower() == "plans" for name in value):
            raise ValueError("toolset plans is forbidden for etabs-mcp (sequencing lives in the harness engine)")
        if info.data.get("adapter") == _REVIT_MCP_ADAPTER and not value:
            # Absent --toolsets the server default enables plans, which the harness never serves (B-761).
            raise ValueError("toolsets is required for revit-mcp: the launcher always passes --toolsets")
        if info.data.get("adapter") == _REVIT_MCP_ADAPTER and any(name.lower() == "plans" for name in value):
            raise ValueError("toolset plans is forbidden for revit-mcp (sequencing lives in the harness engine)")
        if info.data.get("adapter") == _SAFE_ADAPTER:
            for name in value:
                if name.lower() in _SAFE_REFUSED_TOOLSETS:
                    raise ValueError(f"toolset {name} is forbidden for safe-mcp (the harness never serves it)")
        if info.data.get("adapter") == _SAP2000_ADAPTER:
            for name in value:
                if name.lower() in _SAP2000_REFUSED_TOOLSETS:
                    raise ValueError(f"toolset {name} is forbidden for sap2000-mcp (the harness never serves it)")
        return value

    @field_validator("audit_log")
    @classmethod
    def _audit_log_unsupported(cls, value: bool, info: ValidationInfo) -> bool:
        if value and info.data.get("adapter") in (
            _IDEA_ADAPTER,
            _ETABS_ADAPTER,
            _SAFE_ADAPTER,
            _SAP2000_ADAPTER,
            _IDEA_STATICA_ADAPTER,
            _REVIT_MCP_ADAPTER,
        ):
            raise ValueError(
                f"audit_log must be false for {info.data.get('adapter')}: the server has no --audit-log option"
            )
        return value

    @field_validator("route")
    @classmethod
    def _idea_route(cls, value: str | None, info: ValidationInfo) -> str | None:
        if info.data.get("adapter") == _IDEA_ADAPTER and value not in _IDEA_ROUTES:
            raise ValueError(f"route must be one of {', '.join(_IDEA_ROUTES)} for {_IDEA_ADAPTER}")
        if info.data.get("adapter") == _IDEA_STATICA_ADAPTER and value not in _IDEA_STATICA_ROUTES:
            raise ValueError(
                f"route must be one of {', '.join(_IDEA_STATICA_ROUTES)} for {_IDEA_STATICA_ADAPTER} (auto is refused)"
            )
        return value

    @field_validator("roles")
    @classmethod
    def _roles_check(cls, value: Mapping[str, RoleConfig], info: ValidationInfo) -> Mapping[str, RoleConfig]:
        adapter = info.data.get("adapter")
        if adapter == _IDEA_ADAPTER and tuple(value) != ("main",):
            raise ValueError(f"{_IDEA_ADAPTER} needs the single topology: exactly one role, named main")
        if adapter == _ETABS_ADAPTER:
            if tuple(value) != ("main",):
                raise ValueError(f"{_ETABS_ADAPTER} needs the single topology: exactly one role, named main")
            if set(value["main"].classes) != {"session", "call", "long"}:
                raise ValueError(
                    f"{_ETABS_ADAPTER} needs the single topology: "
                    "the main role serves the session, call and long classes"
                )
        if adapter == _SAFE_ADAPTER:
            if tuple(value) != ("main",):
                raise ValueError(f"{_SAFE_ADAPTER} needs the single topology: exactly one role, named main")
            if set(value["main"].classes) != {"session", "call", "long"}:
                raise ValueError(
                    f"{_SAFE_ADAPTER} needs the single topology: "
                    "the main role serves the session, call and long classes"
                )
        if adapter == _SAP2000_ADAPTER:
            if tuple(value) != ("main",):
                raise ValueError(f"{_SAP2000_ADAPTER} needs the single topology: exactly one role, named main")
            if set(value["main"].classes) != {"session", "call", "long"}:
                raise ValueError(
                    f"{_SAP2000_ADAPTER} needs the single topology: "
                    "the main role serves the session, call and long classes"
                )
        if adapter == _REVIT_MCP_ADAPTER:
            if tuple(value) != ("main",):
                raise ValueError(f"{_REVIT_MCP_ADAPTER} needs the single topology: exactly one role, named main")
            if set(value["main"].classes) != {"session", "call", "long"}:
                raise ValueError(
                    f"{_REVIT_MCP_ADAPTER} needs the single topology: "
                    "the main role serves the session, call and long classes"
                )
        if adapter == _GENERIC_ADAPTER:
            if tuple(value) != ("main",):
                raise ValueError(f"{_GENERIC_ADAPTER} needs the single topology: exactly one role, named main")
            if set(value["main"].classes) != {"session", "call", "long"}:
                raise ValueError(
                    f"{_GENERIC_ADAPTER} needs the single topology: "
                    "the main role serves the session, call and long classes"
                )
        if adapter == _IDEA_STATICA_ADAPTER:
            if tuple(value) != ("main",):
                raise ValueError(f"{_IDEA_STATICA_ADAPTER} needs the single topology: exactly one role, named main")
            if set(value["main"].classes) != {"session", "call", "long"}:
                raise ValueError(
                    f"{_IDEA_STATICA_ADAPTER} needs the single topology: "
                    "the main role serves the session, call and long classes"
                )
        if adapter == _REVIT_ADAPTER:
            if set(value) != {"read", "write"}:
                raise ValueError("Revit requires read and write roles")
            if set(value["read"].classes) != {"session", "call"} or value["write"].classes != ("attended",):
                raise ValueError("invalid Revit role classes")
            classes = [item for role in value.values() for item in role.classes]
            if len(classes) != len(set(classes)):
                raise ValueError("a timeout class cannot be served twice")
        return value

    @field_validator("service_url")
    @classmethod
    def _service_url_loopback(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        if info.data.get("adapter") == _IDEA_STATICA_ADAPTER and info.data.get("route") == "legacy21":
            raise ValueError("service_url is refused for route legacy21 (the bridge has no REST service)")
        if info.data.get("adapter") not in (_IDEA_ADAPTER, _IDEA_STATICA_ADAPTER):
            raise ValueError(f"service_url is only for {_IDEA_ADAPTER} and {_IDEA_STATICA_ADAPTER}")
        return _loopback_url(value)

    @field_validator("idea_dir")
    @classmethod
    def _idea_dir_absolute(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        if info.data.get("adapter") != _IDEA_ADAPTER:
            raise ValueError(f"idea_dir is only for {_IDEA_ADAPTER}")
        return _absolute(value)

    @field_validator("host_instance")
    @classmethod
    def _host_instance_check(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        if info.data.get("adapter") == _REVIT_MCP_ADAPTER:
            if not (value.isascii() and value.isdigit()) or int(value) <= 0:
                raise ValueError("host_instance must be a positive integer (a Revit process id) for revit-mcp")
            return value
        if info.data.get("adapter") != _IDEA_STATICA_ADAPTER:
            raise ValueError(f"host_instance is only for {_IDEA_STATICA_ADAPTER}")
        if not value.strip():
            raise ValueError("host_instance must be an install directory or a version")
        if "/" in value or "\\" in value:  # a directory is absolute; a version is a bare number
            return _absolute(value)
        return value

    @field_validator("workspace")
    @classmethod
    def _workspace_revit_mcp(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        if info.data.get("adapter") != _REVIT_MCP_ADAPTER:
            raise ValueError(f"workspace is only for {_REVIT_MCP_ADAPTER}")
        return _absolute(value)

    @model_validator(mode="after")
    def _idea_section(self) -> Self:
        if self.adapter != _IDEA_ADAPTER:
            return self
        if self.route is None:
            raise ValueError(f"route is required for {_IDEA_ADAPTER}: one of {', '.join(_IDEA_ROUTES)}")
        if self.route == "rest" and self.service_url is None:
            raise ValueError("service_url is required for route rest")
        if _IDEA_ARG not in self.args:
            raise ValueError(f"args must contain {_IDEA_ARG}")
        return self

    @model_validator(mode="after")
    def _idea_statica_section(self) -> Self:
        """The idea-statica-mcp rules of spec 0020 section 4.2: a route, the toolsets the launcher passes, and the three
        server timeouts in `args` (the launcher builds every other option)."""
        if self.adapter != _IDEA_STATICA_ADAPTER:
            return self
        if self.route is None:
            routes = ", ".join(_IDEA_STATICA_ROUTES)
            raise ValueError(f"route is required for {_IDEA_STATICA_ADAPTER}: one of {routes}")
        if not self.toolsets:
            raise ValueError(
                f"toolsets is required for {_IDEA_STATICA_ADAPTER}: the launcher passes them as --toolsets"
            )
        for flag in _IDEA_STATICA_TIMEOUT_FLAGS:
            if not _flag_present(self.args, flag):
                raise ValueError(f"args must contain {flag} (no server default ever governs a run)")
        return self

    @model_validator(mode="after")
    def _csi_disables_scripts(self) -> Self:
        if self.adapter == _CSI_ADAPTER and "--disable-script" not in self.args:
            raise ValueError("args must contain --disable-script")
        return self

    @model_validator(mode="after")
    def _revit_parameters(self) -> Self:
        """Role map is Revit-only (both Revit adapters); the 0011 §4.8 / AC33 rules run through `_parameters`."""
        if self.parameters and self.adapter not in (_REVIT_ADAPTER, _REVIT_MCP_ADAPTER):
            raise ValueError("parameters is only for the Revit adapter")
        if self.adapter in (_REVIT_ADAPTER, _REVIT_MCP_ADAPTER) and self.parameters:
            from eng_harness.adapters.revit._parameters import load_role_map

            load_role_map(self.parameters, key="servers.revit.parameters")
        return self

    @model_validator(mode="after")
    def _standalone_build(self) -> Self:
        """The standalone-server build pin (specs 0016, 0017, 0018, 0019 and 0020, AC1).

        An `etabs-mcp`, `safe-mcp`, `sap2000-mcp`, `revit-mcp` or `idea-statica-mcp` section names
        `server_commit`, `uv_lock_sha256` and
        `version`, never the Sasaah or add-in fields; other adapters name `sasaah_commit` and `exe_sha256`,
        never the standalone fields. The server commit and version are normalized onto the shared fields
        the build check and doctor read. A `generic-mcp` section names the owner triple or the version alone
        (spec 0022 section 4.3 rule 4; `_generic_build`).
        """
        if self.adapter == _GENERIC_ADAPTER:
            return self._generic_build()
        build = self.build
        if self.adapter not in _STANDALONE_ADAPTERS:
            if build.server_commit is not None or build.uv_lock_sha256 is not None or build.version is not None:
                raise ValueError(
                    "build.server_commit, build.uv_lock_sha256 and build.version "
                    "are only for etabs-mcp, safe-mcp, sap2000-mcp, revit-mcp, idea-statica-mcp and generic-mcp"
                )
            if build.sasaah_commit is None:
                raise ValueError("build.sasaah_commit is required")
            if build.exe_sha256 is None:
                raise ValueError("build.exe_sha256 is required")
            return self
        missing = [name for name in ("server_commit", "uv_lock_sha256", "version") if getattr(build, name) is None]
        if missing:
            raise ValueError(f"build fields required for {self.adapter}: {', '.join(missing)}")
        if (
            build.sasaah_commit is not None
            or build.exe_sha256 is not None
            or build.server_info_version is not None
            or build.addin_paths
            or build.addin_sha256
        ):
            raise ValueError(
                "build.sasaah_commit, build.exe_sha256, build.server_info_version and build add-ins "
                f"are refused for {self.adapter}"
            )
        return self.model_copy(
            update={
                "build": build.model_copy(
                    update={"sasaah_commit": build.server_commit, "server_info_version": build.version}
                )
            }
        )

    def _generic_build(self) -> Self:
        """The generic-mcp build pin (spec 0022 section 4.3 rule 4): the owner triple, or the version alone.

        An owner server pins `server_commit`, `uv_lock_sha256` and `version` (a Python server has no executable
        hash, ADR-0037); a third-party server pins only the reported `serverInfo` version beside the profile's
        fingerprint, with no owner commit. The commit and version are normalized onto the shared fields the
        build check and doctor read.
        """
        build = self.build
        if build.version is None:
            raise ValueError("build.version is required for generic-mcp")
        if build.server_commit is None and build.uv_lock_sha256 is None:
            if (
                build.sasaah_commit is not None
                or build.exe_sha256 is not None
                or build.server_info_version is not None
                or build.addin_paths
                or build.addin_sha256
            ):
                raise ValueError(
                    "build.sasaah_commit, build.exe_sha256, build.server_info_version and build add-ins "
                    "are refused for a third-party generic-mcp pin"
                )
            return self.model_copy(update={"build": build.model_copy(update={"server_info_version": build.version})})
        missing = [name for name in ("server_commit", "uv_lock_sha256") if getattr(build, name) is None]
        if missing:
            raise ValueError(f"build fields required for generic-mcp: {', '.join(missing)}")
        if (
            build.sasaah_commit is not None
            or build.exe_sha256 is not None
            or build.server_info_version is not None
            or build.addin_paths
            or build.addin_sha256
        ):
            raise ValueError(
                "build.sasaah_commit, build.exe_sha256, build.server_info_version and build add-ins "
                "are refused for generic-mcp"
            )
        return self.model_copy(
            update={
                "build": build.model_copy(
                    update={"sasaah_commit": build.server_commit, "server_info_version": build.version}
                )
            }
        )


class BuildArtifact(_Model):
    """A cached command-line executable pinned by SHA-256."""

    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("path")
    @classmethod
    def _path_absolute(cls, value: str) -> str:
        return _absolute(value)


class CliToolConfig(ReleaseMarked):
    """One `[cli_tools.<name>]` section; `timeout_s` is required."""

    shell: str
    script: str
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    timeout_s: Seconds
    build_artifacts: tuple[BuildArtifact, ...] = ()

    @field_validator("shell", "script")
    @classmethod
    def _path_absolute(cls, value: str) -> str:
        return _absolute(value)


class HostProgramConfig(_Model):
    """One `[host_programs.<name>]` section: executables that identify host instances."""

    executables: tuple[str, ...] = Field(min_length=1)
    install_dirs: tuple[str, ...] = ()

    @field_validator("install_dirs")
    @classmethod
    def _dirs_absolute(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            _absolute(item)
        return value


class ServersConfig(_Model):
    """The server, tool and host-program sections of `harness.toml`."""

    servers: Mapping[str, ServerConfig] = Field(default_factory=dict)
    cli_tools: Mapping[str, CliToolConfig] = Field(default_factory=dict)
    host_programs: Mapping[str, HostProgramConfig] = Field(default_factory=dict)
    # `[model_servers]`: model key -> server section name (lane 18, docs/build/proposals/multi-server-runs.md);
    # an override of the extension routing `build_ports` applies in a multi-section run.
    model_servers: Mapping[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _servers_consistent(self) -> Self:
        """One host key per server, one build pin per executable (spec 0008 AC1); `ConfigError` names the later key."""
        host_keys: dict[str, str] = {}
        pins: dict[PureWindowsPath, tuple[str, BuildPin]] = {}  # Windows paths compare without case and separator
        # One section per adapter (and product) in a run (lane 18): two sections of one adapter are not
        # specified. The CSI adapter serves several products as distinct sections (spec 0008 AC1), so the
        # product distinguishes them; every other adapter names one product, so its name alone decides.
        adapters: dict[tuple[str, str], str] = {}
        for name, server in self.servers.items():
            if not server.enabled:
                continue  # switched off: left out as if absent, so it cannot collide with a live section
            other = host_keys.setdefault(server.host_key, name)
            if other != name:
                raise ConfigError(
                    f"servers.{name}.host_key", f"host key {server.host_key!r} is also used by servers.{other}"
                )
            first, pin = pins.setdefault(PureWindowsPath(server.command), (name, server.build))
            if pin != server.build:
                raise ConfigError(
                    f"servers.{name}.build", f"the build pin differs from servers.{first}, the same executable"
                )
            earlier = adapters.setdefault((server.adapter, server.product), name)
            if earlier != name and len(self.servers) > 1:
                raise ConfigError(f"servers.{name}.adapter", "two sections of one adapter in one run are not specified")
        for model_key, section_name in self.model_servers.items():
            if section_name not in self.servers:
                names = ", ".join(self.servers) or "none"
                raise ConfigError(
                    f"model_servers.{model_key}",
                    f"model server section {section_name!r} is not one of the server sections ({names})",
                )
        return self

    def unreleased_tools(self) -> dict[str, str]:
        """`{name: release_record}` of the unreleased `[cli_tools.*]` entries (AC38); empty when there are none."""
        return {
            n: t.release_record for n, t in self.cli_tools.items() if t.release_record and t.release == "unreleased"
        }

    def host_program(self, product: str) -> HostProgramConfig:
        """The `[host_programs.<product in lower case>]` entry; `ConfigError` (`key` names it) when there is none."""
        name = product.lower()
        if name not in self.host_programs:
            raise ConfigError(f"host_programs.{name}", "no host program entry for this product")
        return self.host_programs[name]


def load_servers_config(path: Path) -> ServersConfig:
    """Load and validate the server sections of a `harness.toml`.

    Args:
        path: The file; other top-level sections (such as `[engine]`) are ignored.

    Returns:
        The immutable configuration.

    Raises:
        ConfigError: The file cannot be read or parsed, or a key is missing, invalid or forbidden; `key` names it.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(path.name, f"cannot read harness.toml: {error}") from error
    return servers_config(data)


def servers_config(data: Mapping[str, Any]) -> ServersConfig:
    """`load_servers_config` over tables already parsed; a `ConfigError` names the dotted key."""
    try:
        return ServersConfig.model_validate({k: data[k] for k in ServersConfig.model_fields if k in data})
    except ValidationError as error:
        first = error.errors()[0]
        key = ".".join(str(part) for part in first["loc"])
        raise ConfigError(key, first["msg"].removeprefix("Value error, ")) from error
