"""Skills: folders of instructions for the language-model tier, shaped like the owner's eng-skills repository.

A skill is a folder holding ``SKILL.md`` (a front matter with ``name`` and ``description``, then the instructions) and,
optionally, reference files the instructions point to (``references/<file>``). The description says when to use the
skill; its Arabic phrases are the triggers the engineer types.

This module reads and checks skills and holds their view models. It only reads: it never installs a skill anywhere and
never writes into a program's or a user's skills folder (AGENTS.md A9, A21). The harness does not load skills yet
(docs/linking.md item 19): which skill a run loads, when and why, is what the screens show over demo data.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path, PurePosixPath

from eng_ui.hosts import PROGRAMS as HOST_PROGRAMS

SKILL_FILE = "SKILL.md"
MAX_SKILL_BYTES = 256 * 1024  # a SKILL.md larger than this is refused
MAX_FILE_BYTES = 1024 * 1024  # a reference file larger than this is listed but not shown
MAX_FILES = 200  # files in one skill folder
MAX_DEPTH = 4  # how deep a folder is searched for skills
DESCRIPTION_LIMIT = 1024  # what a skill's description may hold before the model's list of skills cuts it
BODY_LINES_LIMIT = 500  # a longer SKILL.md should move detail into reference files
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
PROGRAM_NAMES = tuple(name for name, _, _ in HOST_PROGRAMS)
_SERVER = re.compile(r"\b[a-z0-9]+(?:-[a-z0-9]+)*-mcp\b")
_ARABIC = re.compile(r"[\u0600-\u06ff](?:[ \u0600-\u06ffA-Za-z0-9]*[\u0600-\u06ffA-Za-z0-9])?")
_LINK = re.compile(r"\breferences/[^\s)\]`'\"<>]+")
_HEADING = re.compile(r"^#{1,3}\s+(.+?)\s*$")
_BLOCK = (">", "|", ">-", "|-", ">+", "|+")
_SKIPPED_DIRS = {"node_modules", "__pycache__"}


class SkillReadError(ValueError):
    """A skill that cannot be read: no SKILL.md, too large, too many files, a path that leaves the folder."""


class SkillSourceKind(StrEnum):
    FOLDER = "folder"  # a folder on this computer, read in place
    FILE = "file"  # one SKILL.md, uploaded or picked
    REPO = "repo"  # a repository, fetched by the harness at a commit


class SkillRole(StrEnum):
    """Who may load a skill: the leader (plans, hands out work, reviews) or the executors (do the steps)."""

    LEADER = "leader"
    EXECUTOR = "executor"


class IssueLevel(StrEnum):
    ERROR = "error"  # the skill cannot be enabled
    WARNING = "warning"  # it can, but something it needs is missing here


class LoadReason(StrEnum):
    LINKED = "linked"  # linked to the run's workflow
    TRIGGER = "trigger"  # the goal or the engineer's words matched a trigger
    MENTIONED = "mentioned"  # a skill already loaded points to it
    ENGINEER = "engineer"  # the engineer asked for it


class LoadOutcome(StrEnum):
    LOADED = "loaded"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class SkillIssue:
    level: IssueLevel
    code: str  # a label key under ``skillissue.``
    detail: str = ""


@dataclass(frozen=True)
class SkillFile:
    path: str  # relative to the skill's folder, with forward slashes
    size: int


@dataclass(frozen=True)
class SkillDoc:
    """What one SKILL.md says."""

    name: str
    description: str
    body: str
    fields: tuple[tuple[str, str], ...] = ()
    frontmatter: bool = True
    servers: tuple[str, ...] = ()  # MCP servers the text names
    programs: tuple[str, ...] = ()  # engineering programs the text names
    links: tuple[str, ...] = ()  # reference files the text points to
    headings: tuple[str, ...] = ()
    lines: int = 0

    @property
    def triggers(self) -> tuple[str, ...]:
        return triggers(self.description)


@dataclass(frozen=True)
class SkillView:
    """An installed skill as the screens show it."""

    name: str
    description: str
    category: str  # the folder that holds the skill's folder, such as ``02-modeling``; "" when none
    source_kind: SkillSourceKind
    source: str  # the folder, the file's name, or the repository
    version: str  # the commit for a repository, a hash of the files otherwise
    added_at: datetime
    doc: SkillDoc
    files: tuple[SkillFile, ...] = ()
    related: tuple[str, ...] = ()  # installed skills its text names
    enabled: bool = False
    roles: tuple[SkillRole, ...] = (SkillRole.EXECUTOR,)
    workflows: tuple[str, ...] = ()  # the workflows it is linked to; none means any workflow may load it on a trigger
    issues: tuple[SkillIssue, ...] = ()
    outline: bool = False  # the demo holds the skill's outline, not its text

    @property
    def errors(self) -> tuple[SkillIssue, ...]:
        return tuple(i for i in self.issues if i.level is IssueLevel.ERROR)

    @property
    def warnings(self) -> tuple[SkillIssue, ...]:
        return tuple(i for i in self.issues if i.level is IssueLevel.WARNING)

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


@dataclass(frozen=True)
class SkillLoad:
    """One time a run loaded (or would have loaded and skipped) a skill, as the harness will journal it."""

    run_id: str
    at: datetime
    skill: str
    version: str
    role: SkillRole
    step_id: str
    reason: LoadReason
    detail: str  # the trigger that matched, the skill that pointed to it, or why it was skipped
    outcome: LoadOutcome = LoadOutcome.LOADED


# ---- reading ---------------------------------------------------------------------------------------------------------
def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(i for i in items if i))


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _frontmatter(text: str) -> tuple[tuple[tuple[str, str], ...], str, bool]:
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return (), text, False
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
    if not end:
        return (), text, False
    fields: list[list[str]] = []
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t" and fields:  # a folded or continued value
            fields[-1][1] = f"{fields[-1][1]} {line.strip()}".strip()
            continue
        key, sep, value = line.partition(":")
        if sep and key.strip():
            value = value.strip()
            fields.append([key.strip(), "" if value in _BLOCK else value])
    body = "\n".join(lines[end + 1 :]).lstrip("\n")
    return tuple((k, _unquote(v)) for k, v in fields), body, True


def triggers(description: str) -> tuple[str, ...]:
    """The Arabic phrases of a description, in order: what the engineer types to call the skill."""
    return _unique(m.group(0).strip() for m in _ARABIC.finditer(description))


def parse(text: str) -> SkillDoc:
    """Read one SKILL.md. Never fails: what is missing becomes an issue when the skill is checked."""
    text = text.replace("\r\n", "\n").lstrip("\ufeff")
    fields, body, has = _frontmatter(text)
    values = dict(fields)
    named = f"{values.get('description', '')}\n{body}"  # servers and programs named anywhere in the file
    return SkillDoc(
        name=values.get("name", "").strip(),
        description=values.get("description", "").strip(),
        body=body,
        fields=fields,
        frontmatter=has,
        servers=_unique(m.group(0) for m in _SERVER.finditer(named)),
        programs=tuple(p for p in PROGRAM_NAMES if re.search(rf"\b{re.escape(p)}\b", named)),
        links=_unique(m.group(0).rstrip(".,;:") for m in _LINK.finditer(body)),
        headings=tuple(m.group(1) for line in body.split("\n") if (m := _HEADING.match(line))),
        lines=len(text.splitlines()),
    )


def mentioned(doc: SkillDoc, names: Iterable[str]) -> tuple[str, ...]:
    """The other skills whose names the text uses."""
    return tuple(n for n in sorted(names) if n != doc.name and re.search(rf"(?<![a-z0-9-]){re.escape(n)}\b", doc.body))


def _visible(name: str) -> bool:
    return not name.startswith(".") and name not in _SKIPPED_DIRS


def discover(root: Path) -> tuple[Path, ...]:
    """The skill folders at or under ``root``: the folder itself when it holds a SKILL.md, otherwise every folder below
    it, ``MAX_DEPTH`` levels deep at most, that holds one. Symbolic links are not followed."""
    if (root / SKILL_FILE).is_file():
        return (root,)
    found: list[Path] = []
    for here, dirs, files in os.walk(root, followlinks=False):
        depth = len(Path(here).relative_to(root).parts)
        dirs[:] = sorted(d for d in dirs if _visible(d)) if depth < MAX_DEPTH else []
        if SKILL_FILE in files and Path(here) != root:
            found.append(Path(here))
            dirs[:] = []  # a skill's own folders are its references, not more skills
    return tuple(sorted(found))


def list_files(folder: Path) -> tuple[SkillFile, ...]:
    """Every file of a skill, SKILL.md first. Hidden folders and symbolic links are left out."""
    found: list[SkillFile] = []
    for here, dirs, files in os.walk(folder, followlinks=False):
        dirs[:] = sorted(d for d in dirs if _visible(d))
        for name in sorted(files):
            path = Path(here) / name
            if name.startswith(".") or path.is_symlink():
                continue
            found.append(SkillFile(path.relative_to(folder).as_posix(), path.stat().st_size))
            if len(found) > MAX_FILES:
                raise SkillReadError(f"{folder}: more than {MAX_FILES} files")
    return tuple(sorted(found, key=lambda f: (f.path != SKILL_FILE, f.path)))


def read_file(folder: Path, relative: str) -> str:
    """One file of a skill, as text. Refuses a path that leaves the folder, a link, and a file too large to show."""
    parts = PurePosixPath(relative).parts
    if not parts or ".." in parts or PurePosixPath(relative).is_absolute():
        raise SkillReadError(f"{relative}: not a file of this skill")
    path = folder.joinpath(*parts)
    if path.is_symlink() or not path.is_file():
        raise SkillReadError(f"{relative}: not a file of this skill")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise SkillReadError(f"{relative}: too large to show")
    data = path.read_bytes()
    if b"\0" in data:
        raise SkillReadError(f"{relative}: not a text file")
    return data.decode("utf-8", errors="replace")


def read_text(data: bytes, where: str) -> str:
    if len(data) > MAX_SKILL_BYTES:
        raise SkillReadError(f"{where}: {SKILL_FILE} is larger than {MAX_SKILL_BYTES // 1024} KB")
    return data.decode("utf-8", errors="replace")


def read_folder(folder: Path) -> tuple[SkillDoc, tuple[SkillFile, ...], str]:
    """A skill folder's SKILL.md, its files, and a version: a hash of what the files hold."""
    skill = folder / SKILL_FILE
    if not skill.is_file():
        raise SkillReadError(f"{folder}: no {SKILL_FILE}")
    doc = parse(read_text(skill.read_bytes(), str(folder)))
    files = list_files(folder)
    digest = hashlib.sha256()
    for f in files:
        digest.update(f.path.encode())
        digest.update(str(f.size).encode())
        if f.size <= MAX_FILE_BYTES:
            digest.update((folder / f.path).read_bytes())
    return doc, files, digest.hexdigest()[:12]


def content_version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


# ---- checking --------------------------------------------------------------------------------------------------------
def check(
    doc: SkillDoc,
    *,
    folder: str = "",
    files: Sequence[SkillFile] = (),
    servers: Iterable[str] = (),
    programs: Iterable[str] = (),
) -> tuple[SkillIssue, ...]:
    """What is wrong with a skill here. ``folder`` is the name of its folder ("" for a single file), ``servers`` the
    servers set up in this workspace and ``programs`` the programs found on this computer."""
    found: list[SkillIssue] = []

    def error(code: str, detail: str = "") -> None:
        found.append(SkillIssue(IssueLevel.ERROR, code, detail))

    def warn(code: str, detail: str = "") -> None:
        found.append(SkillIssue(IssueLevel.WARNING, code, detail))

    if not doc.frontmatter:
        error("no_frontmatter")
    if not doc.name:
        error("no_name")
    elif not NAME.match(doc.name):
        error("bad_name", doc.name)
    elif folder and doc.name != folder:
        error("name_folder", folder)
    if not doc.description:
        error("no_description")
    elif len(doc.description) > DESCRIPTION_LIMIT:
        warn("long_description", str(len(doc.description)))
    elif "use when" not in doc.description.lower() and not doc.triggers:
        warn("no_when")
    if not doc.body.strip():
        warn("empty_body")
    elif doc.lines > BODY_LINES_LIMIT:
        warn("long_body", str(doc.lines))
    paths = {f.path for f in files}
    for link in doc.links:
        if link not in paths:
            error("reference_missing", link)
    have_servers, have_programs = set(servers), set(programs)
    for server in doc.servers:
        if server not in have_servers:
            warn("server_missing", server)
    for program in doc.programs:
        if program not in have_programs:
            warn("program_missing", program)
    return tuple(found)


def category_name(category: str) -> str:
    """``02-modeling`` -> ``modeling``: the folder's name without its ordering number."""
    return re.sub(r"^\d+[-_ ]+", "", category)
