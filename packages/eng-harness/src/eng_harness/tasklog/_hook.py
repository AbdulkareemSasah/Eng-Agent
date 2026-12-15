"""Assembly, installation and verification of the task-log pre-push hook (spec 0015 §4.7, AC35; ADR-0034 D5, D6).

`build_hook_text` assembles the shipped pre-push hook at call time from a fixed header and footer plus the live
source files of `_pushconf.py` and `_scope.py` next to this module, holding no stored copy of either.
`install_hook` writes the installed form into `core.hooksPath` (when configured) or the repository's common
hooks directory, refusing to overwrite a foreign pre-push hook. The installed form keeps the shipped body
under a header that is valid as both POSIX sh and Python and binds the interpreter that ran `install-hook`,
because on the owner's Windows machine `python3` on PATH may not resolve to a working interpreter.
"""

import hashlib
import os
import sys
from pathlib import Path

from eng_harness.tasklog._worktree import _git

__all__ = [
    "HookInstallError",
    "build_hook_text",
    "build_installed_hook_text",
    "hook_in_place_reason",
    "install_hook",
    "installed_hook_sha256",
    "is_hook_in_place",
    "resolve_hook_path",
    "shipped_hook_sha256",
]

_HOOK_FILENAME = "pre-push"
_HOOKS_DIRNAME = "hooks"
_HOOK_FILE_MODE = 0o755
_GIT_SUCCESS_CODE = 0
_PUSHCONF_FILENAME = "_pushconf.py"
_SCOPE_FILENAME = "_scope.py"

_HOOK_HEADER = '''#!/usr/bin/env python3
"""Self-contained task-log pre-push hook (spec 0015 §4.7, AC35; ADR-0034 D5, D6)."""

import sys
'''

_BEGIN_PUSHCONF_MARKER = "# --- BEGIN EMBEDDED _pushconf.py ---"
_END_PUSHCONF_MARKER = "# --- END EMBEDDED _pushconf.py ---"
_BEGIN_SCOPE_MARKER = "# --- BEGIN EMBEDDED _scope.py ---"
_END_SCOPE_MARKER = "# --- END EMBEDDED _scope.py ---"

_HOOK_FOOTER = '''# --- BEGIN HOOK ENTRYPOINT ---

_HOOK_EXIT_OK = 0
_HOOK_EXIT_REFUSED = 1
_HOOK_LINE_FIELDS = 4
_HOOK_LOCAL_OID_INDEX = 1
_HOOK_REMOTE_REF_INDEX = 2
_HOOK_REMOTE_OID_INDEX = 3
_FALLBACK_GUARDED_REFS = frozenset({"refs/heads/build/v1", "refs/heads/main"})
_ZERO_OID_CHARS = frozenset({"0"})


def _is_zero_oid(oid: str) -> bool:
    """Return whether `oid` is an all-zero Git object identifier."""
    return bool(oid) and set(oid) <= _ZERO_OID_CHARS


def _guarded_refs() -> frozenset[str]:
    """Read the guarded integration branch from the user-level push file only; fail closed on any error."""
    try:
        push_cfg = read_push_file(default_push_file())
    except PushFileError:
        return _FALLBACK_GUARDED_REFS
    return frozenset({f"refs/heads/{push_cfg.integration_branch.strip()}"})


def _hook_commits_for_update(repo: Path, local_oid: str, remote_oid: str) -> list[str] | None:
    """List every commit pushed by `remote_oid..local_oid`, refusing non-fast-forward or unreadable ranges."""
    if _is_zero_oid(remote_oid):
        rev_proc = _run_git(repo, "rev-list", local_oid)
    else:
        if local_oid == remote_oid:
            return []
        anc_proc = _run_git(repo, "merge-base", "--is-ancestor", remote_oid, local_oid)
        if anc_proc.returncode != _GIT_SUCCESS_CODE:
            return None
        rev_proc = _run_git(repo, "rev-list", f"{remote_oid}..{local_oid}")
    if rev_proc.returncode != _GIT_SUCCESS_CODE:
        return None
    try:
        text = rev_proc.stdout.decode("ascii")
    except UnicodeDecodeError:
        return None
    return [line.strip() for line in text.splitlines() if line.strip()]


def _hook_main() -> int:
    """Enforce ADR-0034 D5 on every pushed update targeting a guarded integration ref."""
    repo = Path.cwd()
    guarded = _guarded_refs()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != _HOOK_LINE_FIELDS:
            sys.stderr.write("pre-push refused: malformed ref update line\\n")
            return _HOOK_EXIT_REFUSED
        local_oid = parts[_HOOK_LOCAL_OID_INDEX]
        remote_ref = parts[_HOOK_REMOTE_REF_INDEX]
        remote_oid = parts[_HOOK_REMOTE_OID_INDEX]
        if remote_ref not in guarded:
            continue
        if _is_zero_oid(local_oid):
            sys.stderr.write(f"pre-push refused: deleting guarded ref {remote_ref} is not allowed\\n")
            return _HOOK_EXIT_REFUSED
        commits = _hook_commits_for_update(repo, local_oid, remote_oid)
        if commits is None:
            sys.stderr.write(f"pre-push refused: non-fast-forward or unreadable range on {remote_ref}\\n")
            return _HOOK_EXIT_REFUSED
        for commit in commits:
            violation = inspect_commit_scope(repo, commit)
            if violation is not None:
                path_part = f" path={violation.path}" if violation.path is not None else ""
                sys.stderr.write(
                    f"pre-push refused: non-log-only commit {violation.commit} on {remote_ref}"
                    f" ({violation.reason}{path_part})\\n"
                )
                return _HOOK_EXIT_REFUSED
    return _HOOK_EXIT_OK


if __name__ == "__main__":
    raise SystemExit(_hook_main())
'''


class HookInstallError(Exception):
    """Installing or resolving the pre-push hook was refused (foreign hook or unreadable git directory)."""


def build_hook_text() -> str:
    """Assemble the shipped pre-push hook text at call time from `_pushconf.py` and `_scope.py` (spec 0015 §4.7)."""
    pkg_dir = Path(__file__).parent
    pushconf_src = (pkg_dir / _PUSHCONF_FILENAME).read_text(encoding="utf-8").strip()
    scope_src = (pkg_dir / _SCOPE_FILENAME).read_text(encoding="utf-8").strip()
    return "\n".join(
        [
            _HOOK_HEADER.rstrip("\n"),
            "",
            _BEGIN_PUSHCONF_MARKER,
            pushconf_src,
            _END_PUSHCONF_MARKER,
            "",
            _BEGIN_SCOPE_MARKER,
            scope_src,
            _END_SCOPE_MARKER,
            "",
            _HOOK_FOOTER.lstrip("\n"),
        ]
    )


def shipped_hook_sha256() -> str:
    """Return the lowercase SHA-256 hex digest of the shipped pre-push hook text."""
    return hashlib.sha256(build_hook_text().encode("utf-8")).hexdigest()


_UNSAFE_INTERPRETER_CHARS = frozenset({'"', "$", "`", "\\", "\n", "\r"})
"""Characters that cannot sit safely in the installed header's POSIX-sh double-quoted strings."""

_INSTALLED_FIRST_LINE = "#!/bin/sh"
"""First line of the installed form: Git for Windows runs the hook through its `sh` (plan 0015 T8h)."""

_POLYGLOT_OPEN_LINE = "''':'"
"""Second line of the installed form: a no-op for `sh`, the opening of a string literal for Python."""

_POLYGLOT_CLOSE_LINE = "'''"
"""Last header line of the installed form: closes the Python string literal the header rode in on."""


def _interpreter_text(executable: str) -> str:
    """Return `executable` written with forward slashes, refusing characters unsafe in the sh header.

    Raises:
        HookInstallError: the converted path is empty or holds a double quote, dollar sign, backtick,
            backslash (after conversion) or newline.
    """
    converted = executable.replace("\\", "/") if os.name == "nt" else executable
    if not converted or _UNSAFE_INTERPRETER_CHARS.intersection(converted):
        raise HookInstallError(
            f"refused: the interpreter path {executable!r} cannot be recorded safely in the pre-push hook"
        )
    return converted


def _installed_header_lines(interpreter: str) -> list[str]:
    """The polyglot header lines binding `interpreter` (already validated) for POSIX sh and Python."""
    return [
        _INSTALLED_FIRST_LINE,
        _POLYGLOT_OPEN_LINE,
        (
            f'if [ ! -f "{interpreter}" ]; then echo "eng-harness task log: the pre-push hook\'s interpreter '
            f'{interpreter} is gone; run install-hook again" >&2; exit 1; fi'
        ),
        f'exec "{interpreter}" "$0" "$@"',
        _POLYGLOT_CLOSE_LINE,
    ]


def build_installed_hook_text(interpreter: str | None = None) -> str:
    """Assemble the installed form of the shipped hook: the shipped body under a polyglot header.

    The header is valid both as POSIX sh and as Python: `sh` runs `:` then `exec`s the interpreter that
    ran `install-hook` (`sys.executable`, with forward slashes) on the hook file itself with git's
    arguments and stdin, while Python reads the header lines as a string literal (plan 0015 T8h).

    Raises:
        HookInstallError: the interpreter path cannot sit safely in the sh double-quoted strings.
    """
    bound = _interpreter_text(sys.executable if interpreter is None else interpreter)
    body = build_hook_text().split("\n", 1)[1]
    return "\n".join(_installed_header_lines(bound)) + "\n" + body


def _parse_installed_hook_text(text: str) -> tuple[str, str] | None:
    """Return `(interpreter, shipped body)` when `text` is an installed form, else None.

    The interpreter is the one recorded identically in the header's three double-quoted uses; the body
    is everything after the header, compared by the caller against the shipped body.
    """
    lines = text.split("\n")
    if len(lines) < 6 or lines[0] != _INSTALLED_FIRST_LINE or lines[1] != _POLYGLOT_OPEN_LINE:
        return None
    if lines[4] != _POLYGLOT_CLOSE_LINE:
        return None
    exec_prefix = 'exec "'
    exec_suffix = '" "$0" "$@"'
    if not (lines[3].startswith(exec_prefix) and lines[3].endswith(exec_suffix)):
        return None
    interpreter = lines[3][len(exec_prefix) : -len(exec_suffix)]
    if not interpreter or _UNSAFE_INTERPRETER_CHARS.intersection(interpreter):
        return None
    if lines[2] != _installed_header_lines(interpreter)[2]:
        return None
    return interpreter, "\n".join(lines[5:])


def _shipped_body() -> str:
    """The shipped hook text after its first line: the body both the shipped and installed forms carry."""
    return build_hook_text().split("\n", 1)[1]


def _is_our_hook(data: bytes) -> bool:
    """Return whether `data` is the shipped text or an installed form carrying exactly the shipped body."""
    if data == build_hook_text().encode("utf-8"):
        return True
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    parsed = _parse_installed_hook_text(text)
    return parsed is not None and parsed[1] == _shipped_body()


def resolve_hook_path(repo: Path) -> Path:
    """Resolve the pre-push hook path: `core.hooksPath` when configured, else `<git-common-dir>/hooks/pre-push`."""
    hooks_cfg = _git(repo, "config", "--get", "core.hooksPath")
    configured = hooks_cfg.stdout.strip()
    if hooks_cfg.returncode == _GIT_SUCCESS_CODE and configured:
        hooks_path = Path(configured)
        if not hooks_path.is_absolute():
            toplevel = _git(repo, "rev-parse", "--show-toplevel")
            base = (
                Path(toplevel.stdout.strip())
                if toplevel.returncode == _GIT_SUCCESS_CODE and toplevel.stdout.strip()
                else repo
            )
            hooks_path = (base / hooks_path).resolve()
        return hooks_path / _HOOK_FILENAME

    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    common_dir = common.stdout.strip()
    if common.returncode != _GIT_SUCCESS_CODE or not common_dir:
        raise HookInstallError(f"cannot resolve git common directory for {repo}")
    return Path(common_dir) / _HOOKS_DIRNAME / _HOOK_FILENAME


def install_hook(repo: Path) -> Path:
    """Write the installed pre-push hook for `repo`, refusing to overwrite a foreign hook (spec 0015 §4.7).

    The installed form binds the running interpreter (`sys.executable`, with forward slashes); re-running
    `install-hook` over our own hook — the shipped text or an installed form of the same body — rewrites
    it in that form, while any other existing hook is refused.
    """
    hook_path = resolve_hook_path(repo)
    installed = build_installed_hook_text().encode("utf-8")
    if hook_path.exists() or hook_path.is_symlink():
        if hook_path.is_file() and not hook_path.is_symlink():
            try:
                existing = hook_path.read_bytes()
            except OSError as error:
                raise HookInstallError(f"refused: cannot read existing pre-push hook at {hook_path}") from error
            if _is_our_hook(existing):
                hook_path.write_bytes(installed)
                hook_path.chmod(_HOOK_FILE_MODE)
                return hook_path
        raise HookInstallError(f"refused: existing foreign pre-push hook at {hook_path}")
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_bytes(installed)
    hook_path.chmod(_HOOK_FILE_MODE)
    return hook_path


def hook_in_place_reason(repo: Path) -> str | None:
    """Return why the pre-push hook for `repo` is not in place, or None when it is in place (spec 0015 AC35).

    In place means exactly an installed form whose body equals the current shipped body and whose
    recorded interpreter exists; on POSIX the hook must also be executable (Git for Windows does not
    use the exec bit there).
    """
    try:
        hook_path = resolve_hook_path(repo)
    except HookInstallError:
        return "the pre-push hook path cannot be resolved; run install-hook again"
    if not hook_path.is_file() or hook_path.is_symlink():
        return "the shipped pre-push hook is not installed; run install-hook again"
    if sys.platform != "win32" and not os.access(hook_path, os.X_OK):
        return "the pre-push hook is not executable; run install-hook again"
    try:
        text = hook_path.read_bytes().decode("utf-8")
    except OSError, UnicodeDecodeError:
        return "the installed pre-push hook cannot be read; run install-hook again"
    parsed = _parse_installed_hook_text(text)
    if parsed is None or parsed[1] != _shipped_body():
        return "the installed pre-push hook differs from the shipped hook; run install-hook again"
    if not Path(parsed[0]).is_file():
        return f"the pre-push hook's interpreter {parsed[0]} is gone; run install-hook again"
    return None


def is_hook_in_place(repo: Path) -> bool:
    """Return whether the installed pre-push hook for `repo` is an installed form of the shipped hook (AC35)."""
    return hook_in_place_reason(repo) is None


def installed_hook_sha256(repo: Path) -> str | None:
    """Return the SHA-256 hex digest of the installed pre-push hook file, or None when it cannot be read."""
    try:
        hook_path = resolve_hook_path(repo)
    except HookInstallError:
        return None
    if not hook_path.is_file() or hook_path.is_symlink():
        return None
    try:
        data = hook_path.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()
