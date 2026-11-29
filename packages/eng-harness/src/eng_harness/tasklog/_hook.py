"""Assembly, installation and verification of the task-log pre-push hook (spec 0015 §4.7, AC35; ADR-0034 D5, D6).

`build_hook_text` assembles the shipped pre-push hook at call time from a fixed header and footer plus the live
source files of `_pushconf.py` and `_scope.py` next to this module, holding no stored copy of either.
`install_hook` writes it into `core.hooksPath` (when configured) or the repository's common hooks directory,
refusing to overwrite a foreign pre-push hook.
"""

import hashlib
import os
from pathlib import Path

from eng_harness.tasklog._worktree import _git

__all__ = [
    "HookInstallError",
    "build_hook_text",
    "install_hook",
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
    """Write the shipped pre-push hook for `repo`, refusing to overwrite a different existing hook (spec 0015 §4.7)."""
    hook_path = resolve_hook_path(repo)
    shipped = build_hook_text().encode("utf-8")
    if hook_path.exists() or hook_path.is_symlink():
        if hook_path.is_file() and not hook_path.is_symlink():
            try:
                existing = hook_path.read_bytes()
            except OSError as error:
                raise HookInstallError(f"refused: cannot read existing pre-push hook at {hook_path}") from error
            if existing == shipped:
                hook_path.chmod(_HOOK_FILE_MODE)
                return hook_path
        raise HookInstallError(f"refused: existing foreign pre-push hook at {hook_path}")
    hook_path.parent.mkdir(parents=True, exist_ok=True)
    hook_path.write_bytes(shipped)
    hook_path.chmod(_HOOK_FILE_MODE)
    return hook_path


def is_hook_in_place(repo: Path) -> bool:
    """Return whether the installed pre-push hook for `repo` equals the shipped hook text (spec 0015 AC35)."""
    try:
        hook_path = resolve_hook_path(repo)
    except HookInstallError:
        return False
    if not hook_path.is_file() or hook_path.is_symlink():
        return False
    if not os.access(hook_path, os.X_OK):
        return False
    try:
        return hook_path.read_bytes() == build_hook_text().encode("utf-8")
    except OSError:
        return False
