"""Build check of a Sasaah server (plan 0002 T6b; spec 0002 section 4.3.4, AC9, AC10).

A mismatch is `ServerCheck(ok=False)` with the first reason, never an exception (the engine stops the run). No units.
Revit extensions (plan 0011 T4; spec 0011 section 4.3): code-toolset hatch names, destructive-toolset reason,
`revit_connection_status` ping and catalog version.
Sap2000 extension (lane 9b; spec 0018 section 4.1): when the section launches through
`uv run --project <checkout>` or names the installed entry point inside a checkout's `.venv`, the
checkout HEAD and `uv.lock` hash are compared with the pin at preflight.
Safe extension (lane 12; spec 0017 section 4.1): the same checkout comparison, and the run-path
status facts of `safe_get_server_info` (connected, pinned server version, no forbidden toolset enabled).
"""

import hashlib
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eng_contract.canonical import payload_sha256
from mcp import types

from eng_harness.ports import ServerCheck
from eng_harness.servers._config import BuildPin, _flag_value

# Hidden by the required start options; `csi_db_tables_apply` is always listed (S12-G7), tolerated, never callable.
# IDEA: `idea_run_script` is hidden by `--disable-script` (spec 0014 section 4.3 item 4).
_HATCH = re.compile(r"csi_(run_script|invoke|object_\w+)|idea_run_script")
# Spec 0011 section 4.3 item 5: code toolset on when any of these MCP names is listed.
_REVIT_CODE_TOOLS = frozenset(
    {
        "revit_send_code_to_revit",
        "revit_compile_and_run",
        "revit_dev_hot_run",
        "revit_dev_hot_unload",
        "revit_dev_hot_sessions",
        "revit_run_baked_tool",
        "revit_list_baked_tools",
    }
)
_CSI_STATUS_TOOLS = frozenset({"csi_status", "idea_status"})
_IDEA_STATICA_STATUS_TOOL = "idea_get_server_info"  # spec 0020 section 4.3: backend facts come from this tool
_SAFE_STATUS_TOOL = "safe_get_server_info"  # spec 0017 section 4.3: connected, version and toolsets come from here
_SAFE_FORBIDDEN_TOOLSETS = frozenset({"plans", "view", "host_design"})  # spec 0017 section 4.1 rule 3
_REVIT_STATUS_TOOL = "revit_connection_status"
_DESTRUCTIVE_REASON = "destructive toolset disabled in Revit (`bridgeToolsets`)"


@dataclass(frozen=True)
class BuildExpectation:
    """What an adapter allowlist pins about the server build (header of spec 4.5.1)."""

    sasaah_commit: str
    also_tested_commits: tuple[str, ...]
    tool_fingerprint: str  # over the tools that list `product` (spec 0008 4.1)
    tool_names: frozenset[str]  # every allowlisted tool of `product`, whatever its route
    product: str  # the product the allowlist was loaded for
    status_tool: str = "csi_status"  # status tool the build check calls (spec 0014 AC3: idea_status)
    # Spec 0011 section 4.3 item 4: when missing tools equal this set, the reason names bridgeToolsets.
    destructive_tools: frozenset[str] = frozenset()
    # Spec 0020 section 4.3: the IDEA route, its backend identifier, and the tools refused on that route
    # (unsupported or not served); a listed refused or unknown tool fails the IDEA check.
    route: str | None = None
    expected_backend: str | None = None
    refused_names: frozenset[str] = frozenset()


@dataclass(frozen=True)
class GenericExpectation:
    """What a generic profile pins about its server (spec 0022 sections 4.2, 4.3).

    `server_commit` is the owner commit; a third-party pin carries no commit (`None`). `version` is the pinned
    `serverInfo` version in both variants. There is no executable pin (a Python server has none) and no status-tool
    flag check (each profiled server reports status its own way).
    """

    server_commit: str | None  # the owner commit; None for a third-party pin, which has no commit
    version: str  # the pinned serverInfo version, owner or third-party
    tool_fingerprint: str  # over the profiled tools
    tool_names: frozenset[str]  # every profiled tool
    uv_lock_sha256: str | None = None  # the owner uv.lock hash; None for a third-party pin


@dataclass(frozen=True)
class Observed:
    """Facts read off a started server; `tools` is name to schema, `status` is the status-tool reply."""

    exe_sha256: str
    server_info: types.Implementation | None
    tools: Mapping[str, Any]
    status: Mapping[str, Any]


@dataclass(frozen=True)
class CheckoutObserved:
    """Facts read off a revit-mcp or sap2000-mcp checkout (spec 0019 section 4.3, spec 0018 section 4.1):
    HEAD, the uv.lock hash and, for revit-mcp, the Revit years."""

    head: str | None  # `git rev-parse HEAD`; None without a `.git` or when git cannot answer
    lock_sha256: str | None  # SHA-256 of `uv.lock`; None when the file cannot be read
    years: frozenset[str]  # stems of `src/revit_mcp/versions/*.toml`: the Revit years the checkout supports


def _strip(node: Any, names: bool = False) -> Any:
    """Drop `description` and `title` members holding a string; `names` marks a `properties` object."""
    if isinstance(node, list):
        return [_strip(item) for item in node]
    if not isinstance(node, dict):
        return node
    return {
        key: _strip(value, key == "properties" and not names)
        for key, value in node.items()
        if names or not (key in ("description", "title") and isinstance(value, str))
    }


def tool_list_fingerprint(schemas: Mapping[str, Any]) -> str:
    """SHA-256 (hex) over the tools sorted by name, each with its description-free input schema (canonical JSON)."""
    return payload_sha256([{"name": n, "input_schema": _strip(schemas[n])} for n in sorted(schemas)])


def _missing_reason(missing: list[str], want: BuildExpectation) -> str:
    """Reason for missing allowlisted tools; Revit destructive-only misses name bridgeToolsets (spec 0011 §4.3)."""
    if want.destructive_tools and frozenset(missing) == want.destructive_tools:
        return _DESTRUCTIVE_REASON
    return f"allowlisted tool {', '.join(missing)} is not listed"


def _idea_statica_failures(want: BuildExpectation, status: Mapping[str, Any]) -> list[tuple[bool, str]]:
    """IDEA rows of spec 0020 section 4.3 items 2 and 4, read off the server-info reply envelope.

    The backend must hold as recorded for the connected route; the verified flags, discovered versions,
    capabilities, license and server version are recorded (read here) but not required — zero tools are
    verified at the pin, so `verified: false` never fails the check.
    """
    raw = status.get("data")
    data: Mapping[str, Any] = raw if isinstance(raw, Mapping) else status
    backend = data.get("backend")
    failures = [
        (
            not (isinstance(backend, str) and backend != ""),
            "idea_get_server_info backend is missing",
        ),
        (
            want.expected_backend is not None and isinstance(backend, str) and backend != want.expected_backend,
            f"idea_get_server_info backend {backend!r} is not the recorded route backend {want.expected_backend!r}",
        ),
        (
            "verified" in data and not isinstance(data.get("verified"), bool),
            "idea_get_server_info verified flag is not a boolean",
        ),
        (
            "server_version" in data and not isinstance(data.get("server_version"), str),
            "idea_get_server_info server_version is not a string",
        ),
    ]
    return failures


def _safe_failures(pin: BuildPin, status: Mapping[str, Any]) -> list[tuple[bool, str]]:
    """SAFE rows of spec 0017 sections 4.1 and 4.9, read off the `safe_get_server_info` reply envelope:
    the server is connected, reports the pinned version, and enables no forbidden toolset."""
    raw = status.get("data")
    data: Mapping[str, Any] = raw if isinstance(raw, Mapping) else status
    pinned = pin.server_info_version or pin.version
    toolsets = data.get("enabled_toolsets")
    forbidden = (
        sorted(_SAFE_FORBIDDEN_TOOLSETS & {item.lower() for item in toolsets if isinstance(item, str)})
        if isinstance(toolsets, list)
        else []
    )
    return [
        (data.get("server_name") != "safe-mcp", f"safe_get_server_info server_name is {data.get('server_name')!r}"),
        (data.get("connected") is not True, "safe_get_server_info connected is not true"),
        (
            pinned is not None and data.get("server_version") != pinned,
            f"safe_get_server_info server_version is {data.get('server_version')!r}, not the pinned {pinned!r}",
        ),
        (not isinstance(toolsets, list), "safe_get_server_info enabled_toolsets is not a list"),
        (bool(forbidden), f"safe_get_server_info enables the forbidden toolset(s): {', '.join(forbidden)}"),
    ]


def _status_failures(
    want: BuildExpectation, status: Mapping[str, Any], pin: BuildPin | None = None
) -> list[tuple[bool, str]]:
    """Status-tool checks: CSI/IDEA flags, Revit ping_status and catalog_version (spec 0011 §4.3 item 6),
    or the safe-mcp server-info facts (lane 12, spec 0017 section 4.9)."""
    if want.status_tool == _IDEA_STATICA_STATUS_TOOL:
        return _idea_statica_failures(want, status)
    if want.status_tool == _SAFE_STATUS_TOOL:
        return _safe_failures(pin or BuildPin(), status)
    if want.status_tool in _CSI_STATUS_TOOLS:
        flags = [f for f in ("read_only", "script_enabled") if status.get(f) is not False]
        return [(bool(flags), f"{want.status_tool} {' and '.join(flags)} is not false")]
    if want.status_tool == _REVIT_STATUS_TOOL:
        catalog = status.get("catalog_version")
        return [
            (status.get("ping_status") != "ok", f"{want.status_tool} ping_status is not ok"),
            (
                not (isinstance(catalog, str) and catalog != ""),
                f"{want.status_tool} catalog_version is missing",
            ),
        ]
    return []


def check_build(
    server: str, pin: BuildPin, want: BuildExpectation, seen: Observed, minimum: str = "", *, product: str
) -> ServerCheck:
    """Compare a started server with the build its adapter was tested with (spec 4.3.4 items 1 to 5).

    `minimum` is the workflow's minimum Sasaah commit ("" for none), met by the allowlist's or a tested commit.
    `product` is the server's product: the expectation must have been loaded for it (a SAFE server is never checked
    against the ETABS fingerprint). The result is `ok`, or not `ok` with the first reason.
    """
    fingerprint = tool_list_fingerprint({n: s for n, s in seen.tools.items() if n in want.tool_names})
    version = seen.server_info.version if seen.server_info else None
    missing = sorted(want.tool_names - seen.tools.keys())
    hatch = sorted(n for n in seen.tools if _HATCH.fullmatch(n) or n in _REVIT_CODE_TOOLS)
    tested = (want.sasaah_commit, *want.also_tested_commits)
    # IDEA-statica pins (spec 0020 section 4.3): the standalone fields hold the commit and version; the
    # config normalizes them onto the shared fields, and an unnormalized pin reads the same values here.
    idea_statica = want.status_tool == _IDEA_STATICA_STATUS_TOOL
    pin_commit = pin.server_commit or pin.sasaah_commit
    pin_version = pin.server_info_version or (pin.version if idea_statica else None)
    extra = sorted(set(seen.tools) - want.tool_names) if idea_statica else []
    refused_extra = [name for name in extra if name in want.refused_names]
    extra_reason = (
        f"unsupported tool {', '.join(refused_extra)} is listed on route {want.route}"
        if refused_extra
        else f"unknown tool {', '.join(extra)} is listed"
    )
    try:
        addin_hashes = tuple(hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in pin.addin_paths)
    except OSError:
        addin_hashes = ()
    failures = [
        (addin_hashes != pin.addin_sha256, "add-in SHA-256 differs from the pinned build or cannot be read"),
        (want.product != product, f"the allowlist is for {want.product}, the server's product is {product}"),
        # A Python server pins no executable (spec 0016 section 4.2, ADR-0037): without a pin the hash never fails.
        (
            pin.exe_sha256 is not None and seen.exe_sha256 != pin.exe_sha256,
            "executable SHA-256 differs from the pinned build",
        ),
        # A listed refused/unknown tool is named first for IDEA-statica (spec 0020 section 4.3 item 3):
        # it is the barrier against serving a tool the connected version does not implement.
        (bool(extra), extra_reason),
        (pin_version not in (None, version), "serverInfo version is not the pinned one"),
        (pin_commit != want.sasaah_commit, "the pinned Sasaah commit is not the allowlist's commit"),
        (idea_statica and not pin.uv_lock_sha256, "uv_lock_sha256 is not recorded in the pin"),
        (bool(minimum) and minimum not in tested, "the workflow's minimum build was not tested with the allowlist"),
        (bool(missing), _missing_reason(missing, want)),
        (bool(hatch), f"{', '.join(hatch)} is listed: the start options failed"),
        (fingerprint != want.tool_fingerprint, "tool-list fingerprint differs from the allowlist's"),
        *_status_failures(want, seen.status, pin),
    ]
    reason = next((why for failed, why in failures if failed), None)
    # The etabs-mcp pin carries no executable (spec 0016 section 4.2, ADR-0037); the commit is normalized onto the
    # shared field at config load, and only a caller that bypasses the config ever sees these empty.
    # The IDEA-statica label is "<commit[:12]>+<lock[:12]>" (spec 0020 section 4.3 item 5).
    if idea_statica:
        build = f"{(pin_commit or '')[:12]}+{(pin.uv_lock_sha256 or '')[:12]}"
    else:
        build = f"{(pin.sasaah_commit or '')[:12]}+{seen.exe_sha256[:12]}"
    return ServerCheck(
        server=server,
        build=build,
        min_build=minimum,
        fingerprint=fingerprint,
        expected_fingerprint=want.tool_fingerprint,
        ok=reason is None,
        reason=reason,
    )


def observe_checkout(checkout: Path) -> CheckoutObserved:
    """Read a revit-mcp checkout: HEAD through git (only with a `.git`), the uv.lock hash and the supported years."""
    head: str | None = None
    if (checkout / ".git").exists():
        argv = ["git", "-C", str(checkout), "rev-parse", "HEAD"]
        try:
            done = subprocess.run(argv, capture_output=True, text=True, check=True)  # noqa: S603  # B-739: read-only git
        except OSError, subprocess.SubprocessError:
            head = None
        else:
            head = done.stdout.strip()
    try:
        lock: str | None = hashlib.sha256((checkout / "uv.lock").read_bytes()).hexdigest()
    except OSError:
        lock = None
    years = frozenset(item.stem for item in (checkout / "src" / "revit_mcp" / "versions").glob("*.toml"))
    return CheckoutObserved(head=head, lock_sha256=lock, years=years)


def check_revit_mcp_build(
    server: str,
    pin: BuildPin,
    want: BuildExpectation,
    seen: Observed,
    checkout: CheckoutObserved,
    *,
    year: int | None = None,
) -> ServerCheck:
    """Compare a started revit-mcp server and its checkout with the pin (spec 0019 section 4.3, AC3).

    Items 1 and 2 read the checkout: HEAD equals the pinned commit and the uv.lock hash equals the pinned hash. The
    shared checks of spec 0002 section 4.3.4 (serverInfo version, listed tools, fingerprint) follow. `year` is the
    attached Revit year (known once a model is bound); its `src/revit_mcp/versions/<year>.toml` must exist. The
    first cause is the reason. `build` is "<commit[:12]>+<lock sha256[:12]>". No executable is checked: a Python
    server pins none (ADR-0037).
    """
    base = check_build(server, pin, want, seen, product=want.product)
    failures = [
        (checkout.head is None, "the checkout has no .git, so its HEAD cannot be read (spec 0019 section 4.2 rule 5)"),
        (checkout.head != pin.server_commit, "checkout HEAD differs from the pinned commit"),
        (checkout.lock_sha256 != pin.uv_lock_sha256, "uv.lock SHA-256 differs from the pinned build or cannot be read"),
    ]
    reason = next((why for failed, why in failures if failed), base.reason)
    if reason is None and year is not None and str(year) not in checkout.years:
        supported = ", ".join(sorted(checkout.years)) or "none"
        reason = f"no src/revit_mcp/versions/{year}.toml in the checkout (supported Revit years: {supported})"
    build = f"{(pin.server_commit or '')[:12]}+{(pin.uv_lock_sha256 or '')[:12]}"
    return base.model_copy(update={"build": build, "ok": reason is None, "reason": reason})


def standalone_checkout(command: str, args: tuple[str, ...]) -> Path | None:
    """The checkout a standalone-server section launches from, if it names one.

    The `--project` value in `args` when present (`uv run --project <checkout> <server>`); otherwise,
    when `command` is a file inside a virtual environment folder named `.venv` (its `Scripts` folder on
    Windows or `bin` on POSIX) whose parent folder holds a `.git` entry and a `uv.lock` file, that
    parent folder — the installed entry point inside a checkout (for example
    `<checkout>/.venv/Scripts/safe-mcp.exe`) gets the same HEAD and `uv.lock` comparison as `--project`.
    Otherwise `None`: a tool installed elsewhere has no checkout to compare, so only the shared checks
    run. The path is resolved before walking up; nothing is executed. The venv interpreter itself
    (`python`, `pythonw`, `uv`) is not an entry point: a section run through `sys.executable` names
    no server checkout by its command.
    """
    value = _flag_value(args, "--project")
    if value:
        return Path(value)
    if not command:
        return None
    resolved = Path(command).resolve()
    if not resolved.is_file():
        return None
    stem = resolved.stem.lower()
    if stem == "uv" or stem.startswith("python"):
        return None
    scripts, venv = resolved.parent, resolved.parent.parent
    if scripts.name.lower() not in {"scripts", "bin"} or venv.name.lower() != ".venv":
        return None
    checkout = venv.parent
    if (checkout / ".git").exists() and (checkout / "uv.lock").is_file():
        return checkout
    return None


# Lane 20: the fail-closed checkout comparison of the remaining owner-pinned adapters. A section
# launching through `uv run --project <checkout>` or naming a server entry point in a checkout's
# `.venv` (`Scripts`/`bin`) must name a checkout whose HEAD and `uv.lock` match the pin; a section
# run through an interpreter (`python*`/`uv` without `--project`, as the test fakes are) names no
# server checkout by its command, so preflight keeps the shared checks and the doctor only warns.
INTERPRETER_CHECKOUT_DETAIL = "checkout not checked: the section runs an interpreter, not a server entry point"
CHECKOUT_NOT_FOUND_REASON = (
    "the checkout cannot be found for the pinned build "
    "(no --project, and the command is not an entry point in a checkout .venv with .git and uv.lock)"
)


def _command_stem(command: str) -> str:
    """The command's file stem, lowercased (`etabs-mcp.exe` to `etabs-mcp`, `python` to `python`)."""
    name = command.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    return name.rsplit(".", 1)[0] if "." in name else name


def is_interpreter_command(command: str, args: tuple[str, ...]) -> bool:
    """Whether a section runs an interpreter itself (`python*`/`uv` without `--project`)."""
    if _flag_value(args, "--project"):
        return False
    stem = _command_stem(command)
    return stem == "uv" or stem.startswith("python")


def _is_venv_entry_point(command: str) -> bool:
    """Whether `command` sits in a `.venv` folder's `Scripts`/`bin` folder (an entry point's shape)."""
    parts = [part.lower() for part in command.replace("\\", "/").split("/") if part not in ("", ".")]
    return len(parts) >= 3 and parts[-2] in {"scripts", "bin"} and parts[-3] == ".venv"


def requires_standalone_checkout(command: str, args: tuple[str, ...]) -> bool:
    """Whether a section must name a checkout: it carries `--project`, or its command is a server
    entry point in a `.venv` folder. An interpreter command and a plain installed-package command
    (outside any `.venv`) require none, as `standalone_checkout` finds none for them either."""
    if _flag_value(args, "--project"):
        return True
    if is_interpreter_command(command, args):
        return False
    return _is_venv_entry_point(command)


def checkout_pin_reason(commit: str | None, lock: str | None, observed: CheckoutObserved) -> str | None:
    """The first checkout-versus-pin mismatch reason (the safe-mcp texts), or `None` on a match."""
    if observed.head is None:
        return "the checkout has no .git, so its HEAD cannot be read"
    if observed.head != commit:
        return "checkout HEAD differs from the pinned commit"
    if observed.lock_sha256 != lock:
        return "uv.lock SHA-256 differs from the pinned build or cannot be read"
    return None


def check_etabs_mcp_build(
    server: str,
    pin: BuildPin,
    want: BuildExpectation,
    seen: Observed,
    checkout: CheckoutObserved | None,
    minimum: str = "",
    *,
    product: str | None = None,
    fail_closed: bool = False,
) -> ServerCheck:
    """Compare a started etabs-mcp server and its checkout with the pin (spec 0016 section 4.2).

    With a checkout (`--project`, or the installed entry point inside a checkout's `.venv`), its HEAD
    must equal the pinned commit and its `uv.lock` hash the pinned hash; those causes are named
    first, as in the safe-mcp check. `fail_closed` (a section that must name a checkout but named
    none) fails with `CHECKOUT_NOT_FOUND_REASON`. Without either, only the shared checks of spec
    0002 section 4.3.4 run. `build` is "<commit[:12]>+<lock sha256[:12]>" once a checkout is compared.
    """
    base = check_build(server, pin, want, seen, minimum, product=product or want.product)
    if checkout is None:
        if fail_closed:
            return base.model_copy(update={"ok": False, "reason": CHECKOUT_NOT_FOUND_REASON})
        return base
    commit = pin.server_commit or pin.sasaah_commit
    reason = checkout_pin_reason(commit, pin.uv_lock_sha256, checkout) or base.reason
    build = f"{(commit or '')[:12]}+{(pin.uv_lock_sha256 or '')[:12]}"
    return base.model_copy(update={"build": build, "ok": reason is None, "reason": reason})


def check_idea_statica_mcp_build(
    server: str,
    pin: BuildPin,
    want: BuildExpectation,
    seen: Observed,
    checkout: CheckoutObserved | None,
    minimum: str = "",
    *,
    product: str | None = None,
    fail_closed: bool = False,
) -> ServerCheck:
    """Compare a started idea-statica-mcp server and its checkout with the pin (spec 0020 section 4.3).

    The lane-20 twin of `check_etabs_mcp_build`: with a checkout (`--project`, or the installed
    entry point inside a checkout's `.venv`), its HEAD must equal the pinned commit and its
    `uv.lock` hash the pinned hash, named first as in the safe-mcp check; `fail_closed` fails a
    section that must name a checkout but named none. The IDEA route checks of `check_build`
    (backend, refused/unknown tools) run unchanged.
    """
    base = check_build(server, pin, want, seen, minimum, product=product or want.product)
    if checkout is None:
        if fail_closed:
            return base.model_copy(update={"ok": False, "reason": CHECKOUT_NOT_FOUND_REASON})
        return base
    commit = pin.server_commit or pin.sasaah_commit
    reason = checkout_pin_reason(commit, pin.uv_lock_sha256, checkout) or base.reason
    build = f"{(commit or '')[:12]}+{(pin.uv_lock_sha256 or '')[:12]}"
    return base.model_copy(update={"build": build, "ok": reason is None, "reason": reason})


def sap2000_checkout_path(args: tuple[str, ...], command: str = "") -> Path | None:
    """The checkout a sap2000-mcp section launches from: the `--project` value in its `args`
    (`uv run --project <checkout> sap2000-mcp`, spec 0018 section 4.1), or the checkout holding the
    installed entry point named by `command`; `None` for an installed-package form outside a checkout."""
    return standalone_checkout(command, args)


def check_sap2000_mcp_build(
    server: str,
    pin: BuildPin,
    want: BuildExpectation,
    seen: Observed,
    checkout: CheckoutObserved | None,
    minimum: str = "",
    *,
    product: str | None = None,
) -> ServerCheck:
    """Compare a started sap2000-mcp server and, when the section names a checkout (`--project` or the
    installed entry point inside a checkout's `.venv`), that checkout with the pin (spec 0018 section 4.1).

    With a checkout, its HEAD must equal the pinned commit and its `uv.lock` hash the pinned hash; those causes
    are named first, as in the revit-mcp check. Without one (the installed-package form) only the shared checks
    of spec 0002 section 4.3.4 run. `build` is "<commit[:12]>+<lock sha256[:12]>". No executable is checked:
    a Python server pins none (ADR-0037).
    """
    base = check_build(server, pin, want, seen, minimum, product=product or want.product)
    if checkout is None:
        return base
    commit = pin.server_commit or pin.sasaah_commit
    failures = [
        (
            checkout.head is None,
            "the checkout named by --project has no .git, so its HEAD cannot be read (spec 0018 section 4.1)",
        ),
        (checkout.head != commit, "checkout HEAD differs from the pinned commit"),
        (checkout.lock_sha256 != pin.uv_lock_sha256, "uv.lock SHA-256 differs from the pinned build or cannot be read"),
    ]
    reason = next((why for failed, why in failures if failed), base.reason)
    build = f"{(commit or '')[:12]}+{(pin.uv_lock_sha256 or '')[:12]}"
    return base.model_copy(update={"build": build, "ok": reason is None, "reason": reason})


def safe_checkout_path(args: tuple[str, ...], command: str = "") -> Path | None:
    """The checkout a safe-mcp section launches from: the `--project` value in its `args`
    (`uv run --project <checkout> safe-mcp`, spec 0017 section 4.1), or the checkout holding the
    installed entry point named by `command`; `None` for an installed-package form outside a checkout."""
    return standalone_checkout(command, args)


def check_safe_mcp_build(
    server: str,
    pin: BuildPin,
    want: BuildExpectation,
    seen: Observed,
    checkout: CheckoutObserved | None,
    minimum: str = "",
    *,
    product: str | None = None,
) -> ServerCheck:
    """Compare a started safe-mcp server and, when the section names a checkout (`--project` or the
    installed entry point inside a checkout's `.venv`), that checkout with the pin (spec 0017 section 4.1).

    With a checkout, its HEAD must equal the pinned commit and its `uv.lock` hash the pinned hash; those causes
    are named first, as in the revit-mcp check. Without one (the installed-package form) only the shared checks
    of spec 0002 section 4.3.4 run. `build` is "<commit[:12]>+<lock sha256[:12]>". No executable is checked:
    a Python server pins none (ADR-0037).
    """
    base = check_build(server, pin, want, seen, minimum, product=product or want.product)
    if checkout is None:
        return base
    commit = pin.server_commit or pin.sasaah_commit
    failures = [
        (
            checkout.head is None,
            "the checkout named by --project has no .git, so its HEAD cannot be read (spec 0017 section 4.1)",
        ),
        (checkout.head != commit, "checkout HEAD differs from the pinned commit"),
        (checkout.lock_sha256 != pin.uv_lock_sha256, "uv.lock SHA-256 differs from the pinned build or cannot be read"),
    ]
    reason = next((why for failed, why in failures if failed), base.reason)
    build = f"{(commit or '')[:12]}+{(pin.uv_lock_sha256 or '')[:12]}"
    return base.model_copy(update={"build": build, "ok": reason is None, "reason": reason})


def check_generic_build(
    server: str,
    want: GenericExpectation,
    seen: Observed,
    checkout: CheckoutObserved | None = None,
    *,
    fail_closed: bool = False,
) -> ServerCheck:
    """Compare a started generic-mcp server with its profile pin (spec 0022 AC11, section 4.3 rule 4).

    A Python server pins no executable and a third-party server pins no commit: only the reported `serverInfo`
    version, the listed profiled tools and the tool-list fingerprint are checked, before any call. A mismatch
    stops the run. The result is `ok`, or not `ok` with the first reason.

    Lane 20: an owner profile (a pinned `server_commit` and `uv_lock_sha256`, as `dxf_mcp.toml`) also
    compares the `--project`/entry-point checkout named by the section: its HEAD must equal the pinned
    commit and its `uv.lock` hash the pinned hash, named first as in the safe-mcp check, fail closed
    when a section that must name a checkout named none. A third-party profile pins no commit
    (ADR-0038 item 4) and keeps today's behaviour, as does an interpreter section.
    """
    fingerprint = tool_list_fingerprint({n: s for n, s in seen.tools.items() if n in want.tool_names})
    version = seen.server_info.version if seen.server_info else None
    missing = sorted(want.tool_names - seen.tools.keys())
    hatch = sorted(n for n in seen.tools if _HATCH.fullmatch(n) or n in _REVIT_CODE_TOOLS)
    failures = [
        (version != want.version, "serverInfo version is not the pinned one"),
        (bool(missing), f"profiled tool {', '.join(missing)} is not listed"),
        (bool(hatch), f"{', '.join(hatch)} is listed: the start options failed"),
        (fingerprint != want.tool_fingerprint, "tool-list fingerprint differs from the profile's"),
    ]
    reason = next((why for failed, why in failures if failed), None)
    if want.server_commit is not None:
        if checkout is not None:
            reason = checkout_pin_reason(want.server_commit, want.uv_lock_sha256, checkout) or reason
        elif fail_closed:
            reason = CHECKOUT_NOT_FOUND_REASON
    return ServerCheck(
        server=server,
        build=f"{(want.server_commit or '')[:12]}+{seen.exe_sha256[:12]}",
        min_build="",
        fingerprint=fingerprint,
        expected_fingerprint=want.tool_fingerprint,
        ok=reason is None,
        reason=reason,
    )
