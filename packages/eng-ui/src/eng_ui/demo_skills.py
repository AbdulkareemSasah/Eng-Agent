"""Demo skills: the owner's eng-skills repository as installed skills, adding skills from a folder or a file, links
to workflows and roles, checks, and which skill each demo run loaded.

The names, descriptions, categories, section headings, line counts and file sizes are the repository's at commit
``c8ce35d``; the demo holds each skill's outline, not its text. A folder added from this computer is read for real and
in place (only read, never copied or installed). Fetching a repository is the harness's work once linked.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from eng_ui.gateway import GatewayError, InstalledProgram, ServerEntry, WorkflowOption
from eng_ui.skills import (
    NAME,
    SKILL_FILE,
    IssueLevel,
    LoadOutcome,
    LoadReason,
    SkillDoc,
    SkillFile,
    SkillIssue,
    SkillLoad,
    SkillReadError,
    SkillRole,
    SkillSourceKind,
    SkillView,
    check,
    content_version,
    discover,
    mentioned,
    parse,
    read_file,
    read_folder,
    read_text,
)

ENG_SKILLS = "https://github.com/AbdulkareemSasah/eng-skills"
ENG_SKILLS_COMMIT = "c8ce35d"
_REPO = re.compile(
    r"^(?:https?://github\.com/)?(?P<owner>[A-Za-z0-9-]{1,39})/(?P<repo>[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?"
    r"(?:@(?P<ref>[A-Za-z0-9._/-]{1,100}))?$"
)
Log = Callable[[str, str, str, str], None]


@dataclass(frozen=True)
class _Seed:
    category: str
    name: str
    description: str
    lines: int
    size: int
    headings: tuple[str, ...]
    servers: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()
    references: tuple[tuple[str, int], ...] = ()
    roles: tuple[SkillRole, ...] = (SkillRole.EXECUTOR,)
    workflows: tuple[str, ...] = ()
    enabled: bool = True


_BOTH = (SkillRole.LEADER, SkillRole.EXECUTOR)
_SEEDS = (
    _Seed(
        "01-general",
        "eng-workflow",
        "Entry point and ground rules for every structural engineering job of this user (ETABS / SAFE / SAP2000 "
        "models, foundations, AutoCAD/DXF sheets, calculation notes). Use at the start of any new structural project "
        "or whenever the user asks to model, analyse, design, draw or write a note in a civil-projects folder. Arabic "
        "triggers - مودل ايتاب, سيف, قواعد, نوتة حسابية, لوحات اوتوكاد, مشروع جديد.",
        80,
        7834,
        ("سير العمل والقواعد العامة للمشاريع الإنشائية", "الترتيب الافتراضي للمشروع", "قواعد ثابتة", "الأدوات"),
        ("dxf-mcp", "etabs-mcp", "idea-statica-mcp", "safe-mcp", "sap2000-mcp", "sasaah-csi-mcp"),
        ("ETABS", "SAFE", "SAP2000", "AutoCAD"),
        (("references/mcp-quirks.md", 18207),),
        roles=_BOTH,
    ),
    _Seed(
        "02-modeling",
        "model-etabs-design",
        "Analyse and design an RC ETABS model economically with the user's fixed section menu (columns "
        "20x45/55/65/75, beams 20x60, hordi 33, hidden beams depth 33). Use when the user says حلل وصمم, اعط لكل عنصر "
        "حقه, اختار المقاطع المناسبة, صمم الاعمدة, or asks to check beams/columns/deflection in ETABS.",
        62,
        5537,
        ("التحليل والتصميم في ETABS", "قائمة المقاطع الافتراضية", "إعدادات التصميم", "خطوات العمل"),
        programs=("ETABS",),
        workflows=("model_edit_cycle", "column_design"),
    ),
    _Seed(
        "02-modeling",
        "model-etabs-from-dxf",
        "Build an ETABS model of an RC villa/building from the user's prepared DXF files, copying a previous project "
        "as template, using dxf-mcp and etabs-mcp. Use when the user says ارسم مودل ايتاب من ملف ال"
        "dxf, خذ القالب من مشروع, اضف الدور الاول, ارسم الدرج, or gives DXF layers like dxf-columns / dxf-beams.",
        69,
        7257,
        ("بناء مودل ETABS من DXF", "المدخلات المتوقعة من المستخدم", "طبقات DXF", "أسلوب النمذجة", "الأحمال والتراكيب"),
        ("dxf-mcp", "etabs-mcp"),
        ("ETABS", "SAFE"),
    ),
    _Seed(
        "02-modeling",
        "model-safe-foundations",
        "Size, draw and check isolated/edge/combined footings - draw them in the ETABS model, build the SAFE footing "
        "model with safe-mcp, check soil pressure and punching, reinforce, then push the final sizes back to ETABS. "
        "Use when the user says ارسم القواعد, صمم القواعد, مودل سيف للقواعد, مقاومة التربة, شدادات, or asks for a "
        "footing table.",
        59,
        6406,
        ("القواعد: ETABS ثم SAFE ثم ETABS", "المدخلات", "طريقة التصميم", "قواعد الأبعاد", "مودل SAFE للقواعد"),
        ("safe-mcp",),
        ("ETABS", "SAFE"),
        workflows=("isolated_footing_design",),
    ),
    _Seed(
        "02-modeling",
        "model-safe-slabs",
        "Build and check SAFE slab models (one per floor, exported from ETABS) for moments, punching and "
        "short/long-term deflection, matching ETABS combos. Use when the user says مودل سيف للسقف, بلاطة كل دور, "
        "التشوه طويل المدى, long term deflection, LTD, الاختراق في البلاطة, or asks to check slab reinforcement in "
        "SAFE.",
        32,
        3081,
        ("بلاطات SAFE والترخيم", "البناء", "الترخيم طويل المدى", "القراءة"),
        programs=("ETABS", "SAFE"),
    ),
    _Seed(
        "02-modeling",
        "model-sap-water-tank",
        "Model and design RC water tanks (circular/rectangular, buried or above ground) in SAP2000 with sap2000-mcp "
        "per ACI 350, worst-case loading, plus the screenshot list for the note. Use when the user says خزان, مودل ساب "
        "للخزان, SAP2000 tank, or asks to design a ground/buried tank.",
        45,
        3330,
        ("خزانات المياه في SAP2000", "مبادئ المستخدم", "الإعداد", "الصور المطلوبة للنوتة", "الرسم"),
        ("sap2000-mcp",),
        ("SAP2000",),
    ),
    _Seed(
        "02-modeling",
        "model-steel-connections",
        "Design steel connections (column bases, knee/apex of portal frames) from ETABS forces in IDEA StatiCa 21.1 "
        "via idea-statica-mcp, or in RAM Connection, and file the reports per project. Use when the user says "
        "الوصلات, idea statica, base plate, RAM Connection, or asks to check/export connection reports for steel "
        "sheds/hangars.",
        37,
        3189,
        ("الوصلات المعدنية", "مبادئ المستخدم", "IDEA عبر API", "مصائد الواجهة", "RAM Connection 2023"),
        ("idea-statica-mcp",),
        ("ETABS", "IDEA StatiCa"),
    ),
    _Seed(
        "03-drawing",
        "cad-structural-sheets",
        "Draw structural AutoCAD/DXF sheets (footings, columns, beams per level with cantilever table, slabs, tanks, "
        "details, general notes) from the designed ETABS/SAFE models with dxf-mcp, following the user's CAD "
        "templates, XARAB Arabic text and rebar notation; also refit sheets into a new title block. Use when the user "
        "says ارسم لوحة, لوحة القواعد, لوحة الاعمدة, لوحة الجسور, جدول الكمرات, تفصيلة, dxf, اوتوكاد, or "
        "اللوحة/الإطار.",
        62,
        7150,
        ("لوحات الأوتوكاد الإنشائية", "قبل الرسم", "اللوحات المعتادة لمشروع فيلا", "قواعد المحتوى", "النص العربي"),
        ("dxf-mcp",),
        ("ETABS", "SAFE", "AutoCAD"),
        (("references/xarab-and-accoreconsole.md", 2351),),
    ),
    _Seed(
        "04-documents",
        "note-calculation-note",
        "Build a submission-ready English structural calculation note (Word) from the finished ETABS/SAFE/SAP models, "
        "using the user's templates in Perfect Calculation Note, with every result shown as an original program "
        "screenshot and only checks written. Use when the user says النوتة الحسابية, calculation note, جهز النوتة, "
        "عبي الصور, or asks to match an office reference note.",
        53,
        6712,
        ("النوتة الحسابية", "القالب", "القواعد الصارمة", "التنسيق", "الصور", "التسليم"),
        programs=("ETABS", "SAFE", "SAP2000"),
        references=(("references/capture-tricks.md", 1877),),
    ),
    _Seed(
        "04-documents",
        "note-quantity-takeoff",
        "Produce a contractor quantity takeoff (BOQ) workbook in Excel from structural drawings (concrete, rebar, "
        "structural steel, blocks), lean and assertive, Arabic, A4 printable, with stock-length cutting for steel. "
        "Use when the user says حساب كميات, جدول كميات, QTO, BOQ, or asks to price/quantify a design.",
        34,
        2793,
        ("حساب الكميات", "البدء", "المحتوى", "الأسلوب", "التسعير"),
        enabled=False,
    ),
)
_ENTRY = "eng-workflow"
# the other skills each SKILL.md names, read from the repository (the outline does not carry them)
_RELATED = {
    _ENTRY: tuple(s.name for s in _SEEDS if s.name != _ENTRY),
    "model-etabs-design": (_ENTRY, "model-safe-foundations"),
    "model-etabs-from-dxf": (_ENTRY, "model-etabs-design", "model-safe-foundations"),
    "model-sap-water-tank": (_ENTRY, "cad-structural-sheets"),
    "cad-structural-sheets": (_ENTRY, "model-safe-foundations"),
}


def _render(doc: SkillDoc) -> str:
    """A SKILL.md as text: its front matter, then its body."""
    head = "\n".join(f"{k}: {v}" for k, v in doc.fields)
    return f"---\n{head}\n---\n\n{doc.body}"


def _outline(seed: _Seed) -> SkillDoc:
    """The seed's front matter and section headings; the text stays in the repository."""
    body = "\n".join(
        (
            *(f"## {h}" for h in seed.headings),
            "",
            *(f"- {r}" for r, _ in seed.references),
            "",
            "demo: this is the skill's outline. Add the eng-skills folder from this computer to read the full text.",
        )
    )
    return SkillDoc(
        name=seed.name,
        description=seed.description,
        body=body,
        fields=(("name", seed.name), ("description", seed.description)),
        servers=seed.servers,
        programs=seed.programs,
        links=tuple(r for r, _ in seed.references),
        headings=seed.headings,
        lines=seed.lines,
    )


def _seed_view(seed: _Seed, at: datetime) -> SkillView:
    return SkillView(
        name=seed.name,
        description=seed.description,
        category=seed.category,
        source_kind=SkillSourceKind.REPO,
        source=f"{ENG_SKILLS}/tree/{ENG_SKILLS_COMMIT}/{seed.category}/{seed.name}",
        version=ENG_SKILLS_COMMIT,
        added_at=at,
        doc=_outline(seed),
        files=(SkillFile(SKILL_FILE, seed.size), *(SkillFile(p, s) for p, s in seed.references)),
        enabled=seed.enabled,
        roles=seed.roles,
        workflows=seed.workflows,
        outline=True,
    )


class SkillStore:
    """Installed skills, in memory. Issues are worked out on every read, against the servers and programs as they are
    now, so a skill shows a missing server as soon as the server is removed."""

    def __init__(
        self,
        now: datetime,
        servers: Callable[[], Sequence[ServerEntry]],
        programs: Callable[[], Sequence[InstalledProgram]],
        workflows: Callable[[], Sequence[WorkflowOption]],
        log: Log,
        *,
        seed: bool = True,
    ) -> None:
        self._now = now
        self._servers = servers
        self._programs = programs
        self._workflows = workflows
        self._log = log
        self._skills: dict[str, SkillView] = {}
        self._roots: dict[str, Path] = {}  # where a skill added from this computer is read from
        self._read_errors: dict[str, str] = {}
        self._loads: list[SkillLoad] = []
        if seed:  # the demo's skills; the linked gateway starts from the workspace's own (eng_ui.harness_link)
            self._seed()
            self._loads = self._seed_loads()

    # ---- seed -------------------------------------------------------------------------------------------------------
    def _seed(self) -> None:
        at = self._now - timedelta(days=1)
        for seed in _SEEDS:
            self._skills[seed.name] = _seed_view(seed, at)

    def _seed_loads(self) -> list[SkillLoad]:
        now, c = self._now, ENG_SKILLS_COMMIT
        r1 = now - timedelta(minutes=12)
        r2 = now - timedelta(days=1)
        r3 = now - timedelta(hours=2)
        r6 = now - timedelta(days=6)
        leader, executor = SkillRole.LEADER, SkillRole.EXECUTOR
        return [
            SkillLoad("run-demo-1", r1, _ENTRY, c, leader, "s1", LoadReason.LINKED, "demo: every workflow"),
            SkillLoad(
                "run-demo-1",
                r1 + timedelta(minutes=1),
                "model-etabs-design",
                c,
                executor,
                "s2",
                LoadReason.LINKED,
                "demo: linked to model_edit_cycle",
            ),
            SkillLoad(
                "run-demo-1",
                r1 + timedelta(minutes=1, seconds=5),
                "cad-structural-sheets",
                c,
                executor,
                "s2",
                LoadReason.TRIGGER,
                "demo: the goal matched لوحة الاعمدة; not needed for this step",
                LoadOutcome.SKIPPED,
            ),
            SkillLoad("run-demo-2", r2, _ENTRY, c, leader, "s1", LoadReason.LINKED, "demo: every workflow"),
            SkillLoad(
                "run-demo-2",
                r2 + timedelta(minutes=2),
                "model-etabs-design",
                c,
                executor,
                "s3",
                LoadReason.TRIGGER,
                "demo: the goal matched صمم الاعمدة",
            ),
            SkillLoad(
                "run-demo-2",
                r2 + timedelta(minutes=9),
                "note-calculation-note",
                c,
                executor,
                "s5",
                LoadReason.ENGINEER,
                "demo: the engineer asked for the calculation note",
            ),
            SkillLoad("run-demo-3", r3, _ENTRY, c, leader, "s1", LoadReason.LINKED, "demo: every workflow"),
            SkillLoad(
                "run-demo-3",
                r3 + timedelta(seconds=40),
                "model-safe-foundations",
                c,
                executor,
                "s2",
                LoadReason.LINKED,
                "demo: linked to isolated_footing_design",
            ),
            SkillLoad("run-demo-6", r6, _ENTRY, c, leader, "s1", LoadReason.LINKED, "demo: every workflow"),
            SkillLoad(
                "run-demo-6",
                r6 + timedelta(minutes=3),
                "model-safe-foundations",
                c,
                executor,
                "s3",
                LoadReason.LINKED,
                "demo: linked to isolated_footing_design",
            ),
            SkillLoad(
                "run-demo-6",
                r6 + timedelta(minutes=20),
                "cad-structural-sheets",
                c,
                executor,
                "s7",
                LoadReason.MENTIONED,
                "demo: model-safe-foundations points to the footing sheet",
            ),
            SkillLoad(
                "run-demo-6",
                r6 + timedelta(minutes=21),
                "note-quantity-takeoff",
                c,
                executor,
                "s7",
                LoadReason.TRIGGER,
                "demo: the goal matched جدول كميات; the skill is disabled",
                LoadOutcome.SKIPPED,
            ),
        ]

    # ---- reads ------------------------------------------------------------------------------------------------------
    def _view(self, skill: SkillView) -> SkillView:
        folder = Path(skill.source).name if skill.source_kind is SkillSourceKind.FOLDER else ""
        if skill.outline:
            folder = skill.name  # the repository's folder carries the skill's name
        servers = [s.name for s in self._servers()]
        programs = [p.program for p in self._programs()]
        issues = check(skill.doc, folder=folder, files=skill.files, servers=servers, programs=programs)
        if skill.name in self._read_errors:
            issues = (*issues, *self._unreadable(skill.name))
        if skill.outline:
            related = tuple(n for n in _RELATED.get(skill.name, (_ENTRY,)) if n in self._skills)
        else:
            related = mentioned(skill.doc, self._skills)
        return replace(skill, issues=issues, related=related)

    def _unreadable(self, name: str) -> tuple[SkillIssue, ...]:
        return (SkillIssue(IssueLevel.ERROR, "unreadable", self._read_errors[name]),)

    def skills(self) -> Sequence[SkillView]:
        return tuple(self._view(s) for s in sorted(self._skills.values(), key=lambda s: (s.category, s.name)))

    def skill(self, name: str) -> SkillView | None:
        found = self._skills.get(name)
        return None if found is None else self._view(found)

    def _get(self, name: str) -> SkillView:
        found = self.skill(name)
        if found is None:
            raise GatewayError(f"no skill named {name}")
        return found

    def skill_file(self, name: str, path: str) -> str:
        skill = self._get(name)
        if path not in {f.path for f in skill.files}:
            raise GatewayError(f"{path}: not a file of {name}")
        root = self._roots.get(name)
        if root is not None:
            try:
                return read_file(root, path)
            except SkillReadError as exc:
                raise GatewayError(str(exc)) from exc
        if path == SKILL_FILE:
            return _render(skill.doc)
        return f"demo: {path} is kept in {ENG_SKILLS} at {ENG_SKILLS_COMMIT}; add the folder to read it here."

    def skill_loads(self, run_id: str | None = None, skill: str | None = None) -> Sequence[SkillLoad]:
        found = [
            x for x in self._loads if (run_id is None or x.run_id == run_id) and (skill is None or x.skill == skill)
        ]
        return sorted(found, key=lambda x: x.at)

    # ---- changes ----------------------------------------------------------------------------------------------------
    def add_skill(self, kind: SkillSourceKind, location: str, data: bytes | None = None) -> Sequence[SkillView]:
        """Add skills from a folder (read in place), a file (a SKILL.md, picked or uploaded) or a repository. A new
        skill starts disabled: it is instructions to the model, so the engineer reads it before enabling it."""
        location = location.strip()
        if kind is SkillSourceKind.REPO:
            return self._add_repo(location)
        if kind is SkillSourceKind.FILE:
            return (self._add_file(location, data),)
        return self._add_folder(location)

    def _add_repo(self, location: str) -> Sequence[SkillView]:
        match = _REPO.match(location)
        if match is None:
            raise GatewayError("enter a repository as https://github.com/owner/name or owner/name@ref")
        owner, repo = match.group("owner"), match.group("repo")
        if f"{owner}/{repo}".lower() != "abdulkareemsasah/eng-skills":
            raise GatewayError(
                f"demo: fetching {owner}/{repo} is the harness's work once linked; "
                "clone it and add the folder meanwhile"
            )
        at = self._now
        added = []
        for seed in _SEEDS:
            if seed.name not in self._skills:
                self._skills[seed.name] = replace(_seed_view(seed, at), enabled=False)
                added.append(seed.name)
        self._log("", "skills", "event", f"skills synced from {ENG_SKILLS} at {ENG_SKILLS_COMMIT}: {len(added)} added")
        return tuple(self._get(s.name) for s in _SEEDS)

    def _add_file(self, location: str, data: bytes | None) -> SkillView:
        try:
            if data is None:
                path = Path(location).expanduser()
                if not location or not path.is_absolute() or not path.is_file():
                    raise GatewayError(f"no file at {location or '(empty)'}")
                data = path.read_bytes()
            doc = parse(read_text(data, location or SKILL_FILE))
        except SkillReadError as exc:
            raise GatewayError(str(exc)) from exc
        name = self._name_of(doc, location or SKILL_FILE)
        source = Path(location).name or SKILL_FILE
        skill = SkillView(
            name=name,
            description=doc.description,
            category="",
            source_kind=SkillSourceKind.FILE,
            source=source,
            version=content_version(data),
            added_at=self._now,
            doc=doc,
            files=(SkillFile(SKILL_FILE, len(data)),),
        )
        self._install(skill, None)
        return self._get(name)

    def _add_folder(self, location: str) -> Sequence[SkillView]:
        root = Path(location).expanduser()
        if not location or not root.is_absolute():
            raise GatewayError("enter the folder's full path")
        if not root.is_dir():
            raise GatewayError(f"no folder at {location}")
        try:
            folders = discover(root)
            if not folders:
                raise GatewayError(f"no {SKILL_FILE} in {location} or the folders under it")
            read = [(folder, *read_folder(folder)) for folder in folders]
        except SkillReadError as exc:
            raise GatewayError(str(exc)) from exc
        names = [self._name_of(doc, str(folder)) for folder, doc, _, _ in read]
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            raise GatewayError(f"two skills in this folder share a name: {', '.join(twice)}")
        for folder, doc, files, version in read:
            skill = SkillView(
                name=doc.name,
                description=doc.description,
                category=folder.parent.name if folder != root else "",
                source_kind=SkillSourceKind.FOLDER,
                source=str(folder),
                version=version,
                added_at=self._now,
                doc=doc,
                files=files,
            )
            self._install(skill, folder)
        return tuple(self._get(n) for n in names)

    @staticmethod
    def _name_of(doc: SkillDoc, where: str) -> str:
        if not doc.name:
            raise GatewayError(f"{where}: {SKILL_FILE} has no name in its front matter")
        if not NAME.match(doc.name):
            raise GatewayError(f"{where}: {doc.name} is not a valid skill name (lowercase letters, digits, hyphens)")
        return doc.name

    def _install(self, skill: SkillView, root: Path | None) -> None:
        """Add, or update a skill from the same source, keeping whether it is enabled and what it is linked to."""
        old = self._skills.get(skill.name)
        if old is not None and (old.source_kind, old.source) != (skill.source_kind, skill.source):
            raise GatewayError(
                f"a skill named {skill.name} is already installed from {old.source}; remove it first to replace it"
            )
        if old is not None:
            skill = replace(skill, enabled=old.enabled, roles=old.roles, workflows=old.workflows, added_at=old.added_at)
            if self._view(skill).errors:
                skill = replace(skill, enabled=False)
        self._skills[skill.name] = skill
        self._read_errors.pop(skill.name, None)
        if root is None:
            self._roots.pop(skill.name, None)
        else:
            self._roots[skill.name] = root
        verb = "updated" if old is not None else "added"
        self._log("", "skills", "event", f"skill {verb}: {skill.name} ({skill.source_kind.value}, {skill.version})")

    def set_skill_enabled(self, name: str, enabled: bool) -> None:
        skill = self._get(name)
        if enabled and skill.errors:
            codes = ", ".join(i.code for i in skill.errors)
            raise GatewayError(f"{name} has errors ({codes}); fix them and check it again before enabling it")
        self._skills[name] = replace(self._skills[name], enabled=enabled)
        self._log("", "skills", "event", f"skill {'enabled' if enabled else 'disabled'}: {name}")

    def set_skill_links(self, name: str, workflows: Sequence[str], roles: Sequence[SkillRole]) -> None:
        self._get(name)
        known = {w.workflow_id for w in self._workflows()}
        unknown = [w for w in workflows if w not in known]
        if unknown:
            raise GatewayError(f"no workflow named {', '.join(unknown)}")
        if not roles:
            raise GatewayError("choose who may load the skill: the leader, the executors or both")
        self._skills[name] = replace(
            self._skills[name],
            workflows=tuple(dict.fromkeys(workflows)),
            roles=tuple(r for r in SkillRole if r in roles),
        )
        self._log("", "skills", "event", f"skill links saved: {name}")

    def remove_skill(self, name: str) -> None:
        """Takes the skill off the list. Its folder on this computer is left as it is."""
        self._get(name)
        del self._skills[name]
        self._roots.pop(name, None)
        self._read_errors.pop(name, None)
        self._log("", "skills", "event", f"skill removed: {name}")

    def validate_skill(self, name: str) -> SkillView:
        """Read the skill again from where it came from, then check it."""
        self._get(name)
        root = self._roots.get(name)
        if root is not None:
            try:
                doc, files, version = read_folder(root)
            except (SkillReadError, OSError) as exc:
                self._read_errors[name] = str(exc)
            else:
                self._read_errors.pop(name, None)
                self._skills[name] = replace(
                    self._skills[name], doc=doc, description=doc.description, files=files, version=version
                )
                if doc.name != name:
                    self._read_errors[name] = f"its name is now {doc.name or '(none)'}; remove it and add it again"
        checked = self._get(name)
        if checked.errors and checked.enabled:
            self._skills[name] = replace(self._skills[name], enabled=False)
            checked = self._get(name)
        self._log("", "skills", "event", f"skill checked: {name}, {len(checked.errors)} errors")
        return checked

    def validate_skills(self) -> Sequence[SkillView]:
        return tuple(self.validate_skill(s.name) for s in self.skills())
