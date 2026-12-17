"""Replay, crash matrix and hash-seed determinism of the footing workflow (plan 0010 T13; spec 0010 AC32).

One uninterrupted run of the shipped `isolated_footing_design` with the SAFE stage on, over scripted
ETABS and SAFE fake hosts whose answers are stored records (the stand of `workflow.footing`), is the
reference. A worker process runs it and ends itself with `os._exit` at a crash point (plan 0001 T19
pattern): after a journal event is committed (progress sink), or after a host call has returned and
been noted in the ledger file but before its result is journaled (the answering host wrapper). A
second process resumes the run over the same workspace, store and ledger file, with the same
answers, and must reach the same schedule: compared are the schedule and equilibrium payloads with
result ids stripped (a resumed process draws fresh ids for the steps it runs live), the step
identities, and the writes the host applied — no write twice under one `op_id`.

`test_replay` resumes the recorded journal committed under `tests/data/journals/footing/` (made by
`record_fixture` below, once, never by a test). `test_hash_seed` runs the whole workflow in two
subprocesses with `PYTHONHASHSEED` 0 and 1 and compares the schedule bytes. All values are the
synthetic stand values of `workflow.footing` and `tests/data/footing/safe-model.json`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from eng_contract.canonical import payload_sha256
from eng_contract.envelope import SuccessEnvelope, make_success
from eng_contract.ids import Clock, FixedClock, SeededIdSource
from eng_contract.store import LocationClass, ResultStore, Workspace
from fakes.ports import ENVELOPE, FakeHost
from helpers.run_process import run_process
from pydantic import JsonValue
from structural_codes.pack import Registry as PackRegistry
from workflow.footing.conftest import (
    ETABS_TOOLS,
    SAFE_TOOLS,
    WORKFLOW_BASIS,
    Stand,
    build_stand,
    reaction_row,
    reactions_payload,
    script_state,
    state_parts,
    store_part,
    subject,
    subjects_payload,
)
from workflow.footing.test_workflow import CASES_ANSWER

from eng_harness._calc._approvals import ApprovalsFile
from eng_harness._calc._code_packs import FOOTING_CHECK_IDS, CodePackRoute
from eng_harness._calc._port import CalcSettings, HarnessCalcPort
from eng_harness._kinds import HARNESS_KINDS
from eng_harness.basis import StoreBasisPort
from eng_harness.block import Registry, discover
from eng_harness.calcs import REGISTRY
from eng_harness.calcs.footing.layout import BASIS_FIELDS as LAYOUT_FIELDS
from eng_harness.calcs.footing.plan_size import BASIS_FIELDS as PLAN_FIELDS
from eng_harness.calcs.footing.resize import BASIS_FIELDS as RESIZE_FIELDS
from eng_harness.calcs.footing.schedule import BASIS_FIELDS as SCHEDULE_FIELDS
from eng_harness.decisions import Cascade, LabelStore
from eng_harness.decisions._points import discover as discover_points
from eng_harness.decisions._policy import DecisionSettings
from eng_harness.engine import (
    Engine,
    EnginePorts,
    EngineSettings,
    PermissionMode,
    RunOutcome,
    RunRequest,
    RunStatus,
    rule_guard,
)
from eng_harness.engine._steps import op_id
from eng_harness.journal import Event, EventType, JournalReader
from eng_harness.ports import (
    ApprovalAnswer,
    ApprovalRequest,
    HostInstance,
    HostModelState,
    InputAnswer,
    InputRequest,
    Reconciliation,
    RunClass,
    SavedModel,
    UnitsState,
)

T = EventType
CRASH_EXIT = 77
WORKER_TIMEOUT = 600
"""Seconds a worker or hash-seed subprocess may run before it is killed and the test fails, never a hang."""
HOUR_MS = 3_600_000
LEDGER = "host-ledger.jsonl"
HOST_STATE = "host-state.json"
"""The surviving host's session file: the live models, bindings, units and instances of `AnswerHost`."""
RUN_INFO = "run.json"
OUTCOME = "outcome.json"
FIXTURE = Path(__file__).resolve().parents[1] / "data" / "journals" / "footing"
PACKAGE = Path(__file__).resolve().parents[2]
START_MS = 1_700_000_000_000
LANES = min(8, os.cpu_count() or 4)
"""Crash-matrix lanes: each lane's worker and resume run in their own processes, so lanes truly
run in parallel (an in-process resume would serialise on the GIL whatever the lane count)."""
_SAFE_MODEL_ID = "mdl_01ARZ3NDEKTSV4RRFFQ69G5FAV"
"""The SAFE model id of the scripted write envelopes; every process registers the same id for the SAFE model."""
_RES = re.compile(r"res_[0-9A-HJKMNP-TV-Z]+")


@dataclass(frozen=True)
class Crash:
    """Where a worker dies: after the journal event `seq`, or after host call number `call`."""

    point: str
    seq: int | None = None
    call: int | None = None


class CrashSink:
    """A progress sink that ends the process once the event at the target sequence is committed."""

    def __init__(self, crash: Crash | None) -> None:
        self._crash = crash

    def emit(self, event: Event) -> None:
        if self._crash is not None and self._crash.seq == event.seq:
            os._exit(CRASH_EXIT)


def read_ledger(root: Path) -> list[dict[str, Any]]:
    """The host calls noted across every process of the run in `root`, in order."""
    path = root / LEDGER
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _expected_tools(reference: list[dict[str, Any]], crash: Crash) -> list[str]:
    """The resumed ledger's tool sequence for `crash` over the uninterrupted `reference` ledger.

    Spec 0001 4.5.1 step 7: a read in flight is rerun (a worker that died after the read's ledger
    entry was written but before its step completed causes exactly one rerun of that read on
    resume); a write in flight is reconciled, never repeated. So exactly one extra copy of call
    `crash.call` is expected, inserted right after it, if and only if the crash is `after_effect`
    and that reference entry is a read. Every other crash leaves the sequence unchanged.
    """
    tools = [entry["tool"] for entry in reference]
    if (
        crash.point == "after_effect"
        and crash.call is not None
        and 1 <= crash.call <= len(reference)
        and reference[crash.call - 1].get("effect") == "read"
    ):
        tools.insert(crash.call, tools[crash.call - 1])
    return tools


class AnswerHost(FakeHost):
    """The footing fake hosts with answers by (tool, call number) and a ledger file across processes.

    Every answer is a stored record built once by the worker and named in `run.json`; the n-th call
    of a tool in any process takes the n-th answer, counted in the ledger file, so a resuming
    process answers exactly the calls the dead one did not journal. The ledger entry is written
    before the crash exit, so a call cut off after its effect reconciles `applied` from the file.
    """

    def __init__(
        self,
        store: ResultStore,
        ids: SeededIdSource,
        clock: Clock,
        root: Path,
        answers: dict[str, list[tuple[str, dict[str, JsonValue]]]],
        crash: Crash | None,
    ) -> None:
        super().__init__([*ETABS_TOOLS, *SAFE_TOOLS], ids, clock)
        self._store, self._answers, self._root, self._crash = store, answers, root, crash
        self._state_loaded = False

    def _persist_state(self) -> None:
        """Write the host's live session to `HOST_STATE` in `root`, atomically (a surviving host across a crash)."""
        payload: dict[str, Any] = {
            "models": {key: state.model_dump(mode="json") for key, state in self.models.items()},
            "bound": dict(self.bound),
            "units": {key: state.model_dump(mode="json") for key, state in self.units.items()},
            "instances": {
                program: [instance.model_dump(mode="json") for instance in group]
                for program, group in self.instances.items()
            },
            "epochs": dict(self.epochs),
            "saved": [saved.model_dump(mode="json") for saved in self.saved],
        }
        temporary = self._root / f"{HOST_STATE}.tmp"
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(temporary, self._root / HOST_STATE)

    def _load_persisted(self) -> bool:
        """Reload the surviving host's session from `HOST_STATE`; false when the file is absent (legacy fixture)."""
        path = self._root / HOST_STATE
        if not path.exists():
            return False
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.models = {key: HostModelState.model_validate(state) for key, state in payload["models"].items()}
        self.bound = {str(key): str(value) for key, value in payload["bound"].items()}
        self.units = {key: UnitsState.model_validate(state) for key, state in payload["units"].items()}
        self.instances = defaultdict(
            list,
            {
                program: [HostInstance.model_validate(instance) for instance in group]
                for program, group in payload["instances"].items()
            },
        )
        self.epochs = defaultdict(int, payload["epochs"])
        self.saved = [SavedModel.model_validate(saved) for saved in payload["saved"]]
        self._state_loaded = True
        return True

    def add_model(self, model_key: str, instance: HostInstance, *, units: str = "unit-system-a") -> None:
        """Register a model; the SAFE model keeps the fixture model id in every process (host-state check)."""
        super().add_model(model_key, instance, units=units)
        if model_key == "footing.FDB":
            self.models[model_key] = self.models[model_key].model_copy(update={"model_id": _SAFE_MODEL_ID})
        self._persist_state()

    async def working_copy(self, model_key: str, folder: Path) -> str:
        """Open the working copy, keeping the fixture model id the scripted write envelopes carry."""
        copy_key = await super().working_copy(model_key, folder)
        if model_key == "footing.FDB":
            self.models[copy_key] = self.models[copy_key].model_copy(update={"model_id": _SAFE_MODEL_ID})
        self._persist_state()
        return copy_key

    async def save(self, model_key: str, role: str) -> SavedModel:
        """Save as `FakeHost.save` does (it does not mutate `models`); persist that unchanged live state."""
        saved = await super().save(model_key, role)
        self._persist_state()
        return saved

    async def restore(self, model_key: str, saved: SavedModel) -> HostInstance:
        """Restore as `FakeHost.restore` does, then persist the restored live state."""
        instance = await super().restore(model_key, saved)
        self._persist_state()
        return instance

    def crash(self, host_key: str) -> None:
        """Crash as `FakeHost.crash` does, then persist the crashed live state."""
        super().crash(host_key)
        self._persist_state()

    async def call(self, tool: str, args: Mapping[str, JsonValue], *, op_id: str, model: str | None) -> ENVELOPE:
        info = await self.describe(tool)
        entries = self._answers.get(tool, [])
        prior = [e for e in read_ledger(self._root) if e["tool"] == tool]
        if entries:
            record_id, summary = entries[min(len(prior), len(entries) - 1)]
            result = make_success(self._store.get(record_id), summary)
        else:
            result = self._success(tool)
        if result.ok:
            self._succeeded.add(op_id)
            if info.effect == "write" and model in self.models:
                state = self.models[model]
                if state.loaded and state.revision is not None:
                    n = state.revision + 1
                    self.models[model] = state.model_copy(update={"revision": n, "fingerprint": f"fp{n}"})
        self._persist_state()
        entry = {
            "tool": tool,
            "args": dict(args),
            "op_id": op_id,
            "model": model,
            "effect": info.effect,
            "ok": result.ok,
            "result": result.model_dump(mode="json"),
        }
        with (self._root / LEDGER).open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")
        if self._crash is not None and self._crash.call == len(read_ledger(self._root)):
            os._exit(CRASH_EXIT)
        return result

    async def reconcile(self, tool: str, args: Mapping[str, JsonValue], op_id: str) -> Reconciliation:
        for entry in read_ledger(self._root):
            if entry["op_id"] == op_id and entry["ok"]:
                return Reconciliation(outcome="applied", result=SuccessEnvelope.model_validate(entry["result"]))
        return Reconciliation(outcome="not_applied")

    async def model_state(self, model_key: str, instance_id: str) -> HostModelState:
        """A `@copy` key this process never opened: its state from the ledger writes every process noted.

        Only for a root with no persisted session (the recorded fixture): a reloaded session is authoritative
        and never synthesizes a copy `working_copy` has not opened in the surviving host.
        """
        source = model_key.removesuffix("@copy")
        if (
            not self._state_loaded
            and model_key.endswith("@copy")
            and source in self.models
            and self.bound.get(model_key) != instance_id
        ):
            writes = [
                e for e in read_ledger(self._root) if e["ok"] and e["effect"] == "write" and e["model"] == model_key
            ]
            return self.models[source].model_copy(
                update={"loaded": True, "revision": len(writes), "fingerprint": f"fp{len(writes)}"}
            )
        return await super().model_state(model_key, instance_id)

    async def read_units(self, model_key: str, instance_id: str) -> UnitsState:
        if model_key not in self.units:
            if self._state_loaded:
                return UnitsState(loaded=False, ok=True, present=None, expected="unit-system-a")
            origin = model_key.removesuffix("@copy")
            if origin in self.units:
                return self.units[origin]
            return UnitsState(loaded=False, ok=True, present=None, expected="unit-system-a")
        return await super().read_units(model_key, instance_id)


@dataclass
class Case:
    """One replay case: the workspace of `root`, its scripted answers and its fake engineer."""

    root: Path
    workspace: Workspace
    store: ResultStore
    clock: FixedClock
    ids: SeededIdSource
    basis_ref: str
    run_id: str
    etabs_file: Path
    safe_file: Path
    answers: dict[str, list[tuple[str, dict[str, JsonValue]]]]
    host: AnswerHost
    approvals: Any = field(
        default_factory=lambda: __import__("fakes.ports", fromlist=["FakeApprovalPort"]).FakeApprovalPort()
    )
    inputs: Any = field(default_factory=lambda: __import__("fakes.ports", fromlist=["FakeInputPort"]).FakeInputPort())
    labels: list[LabelStore] = field(default_factory=list)


def _pattern_row(joint: str, case: str, **kw: Any) -> dict[str, Any]:
    row = reaction_row(joint, case, fz=float(kw.pop("fz")))
    row["case"] = {"case": case, "case_type": "load_pattern", "step": None}
    for name, value in kw.items():
        row[name] = value
    return row


def _answers_for(stand_base: Stand) -> dict[str, list[tuple[str, dict[str, JsonValue]]]]:
    """Script every ETABS and SAFE answer of one run as stored records, in call order per tool."""
    from eng_contract.envelope import HostInfo, Provenance

    fixture = json.loads((PACKAGE / "tests" / "data" / "footing" / "safe-model.json").read_text(encoding="utf-8"))
    answers: dict[str, list[tuple[str, dict[str, JsonValue]]]] = {}

    def add(tool: str, record_id: str, summary: dict[str, JsonValue] | None = None) -> None:
        answers.setdefault(tool, []).append((record_id, summary or {}))

    def write_record(tool: str, revision: int) -> str:
        producer = Provenance(
            tool="test/footing",
            tool_version="1",
            inputs={},
            started_at=stand_base.clock.now(),
            duration_ms=0,
            host=HostInfo(program="SAFE", version="22.0.0", model_id=_SAFE_MODEL_ID, model_revision=revision),
        )
        return stand_base.store.put("harness.run_output/1", {"value": {"tool": tool, "ok": True}}, producer).result_id

    # SAFE answers (the prepared model of the T11 fixture; writes bump the copy revision in order).
    points = store_part(stand_base, "harness.model_points/1", fixture["safe_points"])
    loads = store_part(stand_base, "model.load_set/1", fixture["safe_load_set"])
    before = store_part(stand_base, "harness.joint_loads/1", {"axes": "global", "loads": []})
    after = store_part(stand_base, "harness.joint_loads/1", fixture["written_loads"])
    status = store_part(
        stand_base,
        "harness.csi_model_status/1",
        {
            "units": "kN_m_C",
            "locked": False,
            "object_counts": {"points": 2},
            "program_version": "22.0.0",
            "file_name": "footing.FDB",
        },
    )
    add("safe_read_model_state", status, {"points": points, "loads": loads, "joint_loads": before})
    add("safe_read_model_state", status, {"points": points, "loads": loads, "joint_loads": after})
    for revision, tool in enumerate(
        ("safe_assign_joint_loads", "safe_define_load_combinations", "safe_save_model", "safe_run_analysis"), start=1
    ):
        add(tool, write_record(tool, revision))
    add(
        "safe_get_analysis_status",
        store_part(stand_base, "harness.safe_analysis_status/1", fixture["analysis_status"]),
    )
    add(
        "safe_get_soil_pressures",
        store_part(stand_base, "harness.safe_soil_pressures/1", fixture["soil_pressures"]),
    )
    add(
        "safe_get_base_reactions",
        store_part(stand_base, "harness.base_reactions/1", fixture["base_reactions"]),
    )
    return answers


def build_case(root: Path, crash: Crash | None) -> Case:
    """Build the case in `root`: stored basis, ETABS answers, SAFE answers, models and the fake hosts."""
    fixture = json.loads((PACKAGE / "tests" / "data" / "footing" / "safe-model.json").read_text(encoding="utf-8"))
    combined = reactions_payload(
        reaction_row("J1", "S1", fz=576.0, my=50.0),
        reaction_row("J1", "U1", fz=800.0),
        *fixture["pattern_reactions"],
    )
    base = build_stand(
        root,
        subjects=subjects_payload(subject()),
        reactions=combined,
        basis={**WORKFLOW_BASIS, "safe.cross_check": ("loads_and_analysis", None)},
    )
    etabs_file = root / "tower.EDB"
    etabs_file.write_bytes(b"synthetic ETABS model")
    safe_file = root / "footing.FDB"
    safe_file.write_bytes(b"synthetic SAFE model")
    answers = _answers_for(base)
    # ETABS answers: the composed state carries the prepared load set (patterns DEAD/LIVE, combos S1/U1).
    rows = cast(dict[str, Any], combined)
    parts = state_parts((("C1", "J1", 400.0, 400.0, 0.0, 0.0),), ("S1", "U1"))
    parts["loads"] = fixture["etabs_load_set"]
    base.hosts.append(FakeHost(ETABS_TOOLS, base.ids, base.clock))  # the scripting target of `script_state`
    refs = script_state(base, etabs_file.name, parts, analysed=True, cases=("S1", "U1"))
    # script_state scripts through the stand host; re-point its records into the answer table instead.
    guard = base.hosts[-1].outcomes["etabs_get_analysis_status"][0]
    state_answer = base.hosts[-1].outcomes["etabs_read_model_state"][0]
    assert isinstance(guard, SuccessEnvelope)
    assert isinstance(state_answer, SuccessEnvelope)
    answers["etabs_get_analysis_status"] = [(guard.result_id, {})]
    answers["etabs_read_model_state"] = [(state_answer.result_id, refs)]
    answers["etabs_get_joint_reactions"] = [(store_part(base, "forces.joint_reactions/1", rows), {})]
    host = AnswerHost(base.store, base.ids, base.clock, root, answers, crash)
    host.add_model(
        etabs_file.name,
        HostInstance(instance_id="etabs-1", pid=4242, process_started_at=base.clock.now(), program="ETABS"),
    )
    host.add_model(
        safe_file.name,
        HostInstance(instance_id="safe-1", pid=4243, process_started_at=base.clock.now(), program="SAFE"),
    )
    case = Case(
        root=root,
        workspace=base.workspace,
        store=base.store,
        clock=base.clock,
        ids=base.ids,
        basis_ref=base.basis_ref,
        run_id=base.run_id,
        etabs_file=etabs_file,
        safe_file=safe_file,
        answers=answers,
        host=host,
    )
    info = {
        "run_id": case.run_id,
        "basis_ref": case.basis_ref,
        "answers": {tool: [[rec, summary] for rec, summary in rows_] for tool, rows_ in answers.items()},
    }
    (root / RUN_INFO).write_text(json.dumps(info), encoding="utf-8")
    return case


def reopen(root: Path, generation: int) -> Case:
    """Reopen the case of `root` as a new process would: same workspace and answers, new ids and clock."""
    info = json.loads((root / RUN_INFO).read_text(encoding="utf-8"))
    clock = FixedClock(START_MS + generation * HOUR_MS, 1)
    ids = SeededIdSource(f"footing-generation-{generation}".encode(), clock)
    workspace = Workspace(root=root / "workspace", classification=LocationClass.LOCAL)
    store = ResultStore(workspace, HARNESS_KINDS, ids, clock)
    answers: dict[str, list[tuple[str, dict[str, JsonValue]]]] = {
        tool: [(str(rec), cast(dict[str, JsonValue], summary)) for rec, summary in rows]
        for tool, rows in info["answers"].items()
    }
    host = AnswerHost(store, ids, clock, root, answers, None)
    if not host._load_persisted():
        # A root with no persisted session (the recorded fixture): open the two originals as a fresh host would.
        host.add_model(
            "tower.EDB",
            HostInstance(instance_id="etabs-1", pid=4242, process_started_at=clock.now(), program="ETABS"),
        )
        host.add_model(
            "footing.FDB",
            HostInstance(instance_id="safe-1", pid=4243, process_started_at=clock.now(), program="SAFE"),
        )
    return Case(
        root=root,
        workspace=workspace,
        store=store,
        clock=clock,
        ids=ids,
        basis_ref=str(info["basis_ref"]),
        run_id=str(info["run_id"]),
        etabs_file=root / "tower.EDB",
        safe_file=root / "footing.FDB",
        answers=answers,
        host=host,
    )


def engine_for(case: Case, crash: Crash | None) -> Engine:
    """The shipped-workflow engine of the case: real calc port and cascade, crashing progress sink."""
    route = CodePackRoute(
        PackRegistry.discover(),
        case.store,
        max_items=10_000,
        run_class=RunClass.TRIAL,
        clock=case.clock,
        ids=case.ids,
        allowed=frozenset(FOOTING_CHECK_IDS),
    )
    calc = HarnessCalcPort(
        REGISTRY,
        ApprovalsFile.model_validate({"schema": 1, "approvals": [], "withdrawn": []}),
        case.store,
        CalcSettings(max_items=10_000),
        RunClass.TRIAL,
        case.clock,
        case.ids,
        basis_fields={
            "harness.footing_plan_size": PLAN_FIELDS,
            "harness.footing_layout": LAYOUT_FIELDS,
            "harness.footing_resize": RESIZE_FIELDS,
            "harness.footing_schedule": SCHEDULE_FIELDS,
        },
        code_packs=route,
    )
    settings = DecisionSettings()
    labels = LabelStore(case.workspace.root.parent, settings, case.clock, case.ids)
    case.labels.append(labels)
    cascade = Cascade(
        discover_points(),
        settings,
        labels,
        clock=case.clock,
        monotonic=time.monotonic,
        rule_guard=rule_guard,
        max_concurrent_decisions=EngineSettings().max_concurrent_decisions,
    )
    ports = EnginePorts(
        tool=case.host,
        host=case.host,
        calc=calc,
        basis=StoreBasisPort(case.store),
        approvals=case.approvals,
        inputs=case.inputs,
        decision=cascade,
        progress=CrashSink(crash),
    )
    return Engine(
        case.workspace, Registry(discover().blocks), ports, case.store, EngineSettings(), case.clock, case.ids
    )


def _choose(shown: InputRequest, option: str) -> InputAnswer:
    props: dict[str, Any] = cast(dict[str, Any], shown.fields_schema["properties"])
    choices = {name: option for name, prop in props.items() if "enum" in prop and option in prop["enum"]}
    return InputAnswer(
        request_id=shown.request_id, shown_sha256=shown.fields_schema_sha256, choices=choices, by="engineer:test"
    )


def _first_option(shown: InputRequest) -> str:
    props: dict[str, Any] = cast(dict[str, Any], shown.fields_schema["properties"])
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("enum"):
            return str(prop["enum"][0])
    raise AssertionError(f"no choice field on {shown.kind}")


def answer(case: Case, shown: InputRequest | ApprovalRequest) -> InputAnswer | ApprovalAnswer:
    """The engineer's answer to a pause, the same in every process of the run."""
    if isinstance(shown, ApprovalRequest):
        return ApprovalAnswer(
            request_id=shown.request_id, shown_sha256=shown.shown_sha256, decision="approve", by="engineer:test"
        )
    if shown.kind == "engine.in_flight":
        seen = {payload_sha256([case.run_id, e["op_id"]])[:32] for e in read_ledger(case.root)}
        return _choose(shown, "applied" if shown.request_id.removeprefix("inf_") in seen else "not_applied")
    props: dict[str, Any] = cast(dict[str, Any], shown.fields_schema["properties"])
    if "service_cases" in props:
        return InputAnswer(
            request_id=shown.request_id,
            shown_sha256=shown.fields_schema_sha256,
            values=dict(CASES_ANSWER),
            by="engineer:test",
        )
    enums = [prop.get("enum", []) for prop in props.values() if isinstance(prop, dict)]
    options = {option for enum in enums for option in enum}
    for wanted in ("accept", "enlarge_plan"):
        if wanted in options:
            return _choose(shown, wanted)
    return _choose(shown, _first_option(shown))


async def drive(case: Case, crash: Crash | None, *, resume: bool) -> RunOutcome:
    """Start (or resume) the shipped run and answer every pause until it ends or stops."""
    engine = engine_for(case, crash)
    try:
        if resume:
            outcome = await engine.resume(case.run_id)
        else:
            outcome = await engine.start(
                RunRequest(
                    workflow="isolated_footing_design",
                    input={"model": str(case.etabs_file), "safe_model": str(case.safe_file)},
                    basis_ref=case.basis_ref,
                    run_class=RunClass.TRIAL,
                    mode=PermissionMode.WORK_ON_COPY,
                    run_id=case.run_id,
                )
            )
        settled: set[str] = set()
        for _ in range(80):
            if outcome.status is RunStatus.NEEDS_ENGINEER:
                open_requests = [
                    r
                    for r in case.inputs.presented
                    if isinstance(r, InputRequest) and r.kind == "engine.in_flight" and r.request_id not in settled
                ]
                if not open_requests:
                    return outcome
                shown = open_requests[-1]
                case.inputs.script(shown.request_id, answer(case, shown))
                settled.add(shown.request_id)
                outcome = await engine.resume(case.run_id)
                continue
            if outcome.status is not RunStatus.PAUSED:
                return outcome
            request_id = outcome.pending[0]
            shown_any = next(
                (r for r in [*case.approvals.presented, *case.inputs.presented] if r.request_id == request_id), None
            )
            assert shown_any is not None, request_id
            answered = answer(case, shown_any)
            if isinstance(shown_any, ApprovalRequest):
                case.approvals.script(shown_any.request_id, answered)
            else:
                case.inputs.script(shown_any.request_id, answered)
            outcome = await engine.resume(case.run_id)
        raise AssertionError(f"the run did not end: {outcome}")
    finally:
        for labels in case.labels:
            labels.close()
        case.labels.clear()


def _stripped(value: Any) -> Any:
    """The payload with result ids replaced (whole strings and `res_...#/pointer` refs), across processes."""
    if isinstance(value, str):
        return _RES.sub("res_*", value)
    if isinstance(value, list):
        return [_stripped(item) for item in value]
    if isinstance(value, dict):
        return {key: _stripped(item) for key, item in value.items()}
    return value


def projection(case: Case, outcome: RunOutcome) -> dict[str, Any]:
    """What a resumed run must match: status, review outcome, schedule and equilibrium payloads."""
    output = outcome.output
    schedule = equilibrium = None
    if output is not None:
        schedule_ref = getattr(output, "schedule", None)
        if schedule_ref is not None:
            schedule = _stripped(case.store.payload(schedule_ref.ref))
        safe_ref = getattr(output, "safe", None)
        if safe_ref is not None:
            equilibrium = _stripped(case.store.payload(safe_ref.ref))
    return {
        "status": outcome.status.value,
        "accepted": getattr(output, "accepted", None),
        "signed": getattr(output, "signed", None),
        "rounds": getattr(output, "rounds", None),
        "schedule": schedule,
        "equilibrium": equilibrium,
    }


def run_worker(root: Path, crash: Crash | None) -> None:
    """The worker body: build the case and start the run; it ends at `crash`, or normally with none."""
    case = build_case(root, crash)
    outcome = asyncio.run(drive(case, crash, resume=False))
    assert crash is None, "the worker passed its crash point"
    assert outcome.status is RunStatus.COMPLETED, outcome


def resume_run(root: Path) -> None:
    """Resume the run of `root` in this process and write its outcome projection beside it."""
    case = reopen(root, generation=1)
    outcome = asyncio.run(drive(case, None, resume=True))
    (root / OUTCOME).write_text(
        json.dumps({"status": outcome.status.value, "projection": projection(case, outcome)}), encoding="utf-8"
    )


def hash_seed_run(root: Path, out: Path) -> None:
    """One uninterrupted run for the hash-seed test; writes the schedule payload bytes to `out`."""
    case = build_case(root, None)
    outcome = asyncio.run(drive(case, None, resume=False))
    assert outcome.status is RunStatus.COMPLETED, outcome
    schedule = case.store.payload(cast("Any", outcome.output).schedule.ref)
    out.write_bytes(json.dumps(schedule, sort_keys=True).encode("utf-8") + b"\n")


def record_fixture(scratch: Path) -> None:
    """Record the replay fixture: one uninterrupted run in `scratch`, copied to FIXTURE with its output."""
    case = build_case(scratch, None)
    outcome = asyncio.run(drive(case, None, resume=False))
    assert outcome.status is RunStatus.COMPLETED, outcome
    resumed = reopen(scratch, generation=1)
    replayed = asyncio.run(drive(resumed, None, resume=True))
    assert replayed.status is RunStatus.COMPLETED, replayed
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    FIXTURE.mkdir(parents=True)
    shutil.copytree(scratch / "workspace", FIXTURE / "workspace")
    shutil.copy(scratch / RUN_INFO, FIXTURE / RUN_INFO)
    shutil.copy(scratch / LEDGER, FIXTURE / LEDGER)
    if (scratch / HOST_STATE).exists():
        shutil.copy(scratch / HOST_STATE, FIXTURE / HOST_STATE)
    shutil.copy(scratch / "tower.EDB", FIXTURE / "tower.EDB")
    shutil.copy(scratch / "footing.FDB", FIXTURE / "footing.FDB")
    expected = json.dumps(projection(resumed, replayed), indent=2, sort_keys=True)
    (FIXTURE / "expected.json").write_text(expected + "\n", encoding="utf-8")
    for sidecar in FIXTURE.glob("workspace/runs/run_*/journal.sqlite-*"):
        sidecar.unlink()
    for lock in FIXTURE.glob("workspace/runs/run_*/run.lock"):
        lock.unlink()


def _journal(root: Path) -> tuple[str, list[Event], set[tuple[str, str, str]]]:
    """The run id, the events and the step identities of the run in `root` (`@` housekeeping aside)."""
    run_dir = next((root / "workspace" / "runs").glob("run_*"))
    reader = JournalReader(run_dir)
    try:
        return (
            run_dir.name,
            reader.events(),
            {(s.path, s.kind, s.name) for s in reader.steps() if not s.path.startswith("@")},
        )
    finally:
        reader.close()


def _writes(root: Path) -> list[tuple[str, str, str | None]]:
    """The writes the host applied in `root`, as (tool, arguments, model) sorted; no op_id repeats."""
    done = [e for e in read_ledger(root) if e["effect"] == "write" and e["ok"]]
    assert len({e["op_id"] for e in done}) == len(done), "a write was applied twice under one op_id"
    return sorted((e["tool"], str(sorted(e["args"].items())), e["model"]) for e in done)


def _matrix(root: Path) -> dict[tuple[str, int], Crash]:
    """The crash points of every step of the uninterrupted run in `root`, from its journal and ledger."""
    run_id, events, _ = _journal(root)
    calls = {e["op_id"]: n for n, e in enumerate(read_ledger(root), start=1)}
    cases: dict[tuple[str, int], Crash] = {}
    for event in events:
        if event.type is not T.STEP_STARTED:
            continue
        assert event.path is not None
        assert event.attempt is not None
        ended = next(
            e
            for e in events
            if e.path == event.path and e.attempt == event.attempt and e.type in (T.STEP_COMPLETED, T.STEP_FAILED)
        )
        points = {
            "before_started": Crash("before_started", seq=event.seq - 1),
            "after_started": Crash("after_started", seq=event.seq),
            "after_completed": Crash("after_completed", seq=ended.seq),
        }
        call = calls.get(op_id(run_id, event.path, event.attempt))
        if call is not None:
            points["after_effect"] = Crash("after_effect", call=call)
        for name, crash in points.items():
            cases.setdefault((name, crash.seq if crash.seq is not None else -(crash.call or 0)), crash)
    return cases


def _run_script(args: list[str], what: str) -> subprocess.CompletedProcess[str]:
    """Run this file as a script in a fresh interpreter, bounded; a timeout fails, never hangs."""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PACKAGE / "tests") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        return run_process(
            [sys.executable, str(Path(__file__).resolve()), *args],
            cwd=PACKAGE,
            env=env,
            timeout=WORKER_TIMEOUT,
        )
    except subprocess.TimeoutExpired as timed_out:
        raise AssertionError(f"{what} did not end within {WORKER_TIMEOUT} seconds (killed)") from timed_out


def _spawn_worker(root: Path, crash: Crash | None) -> int:
    """Run the worker in a process of its own and wait for it to end, bounded; return its exit code.

    The worker is this file executed by a fresh interpreter, started by path: a multiprocessing
    spawn target is pickled by the module name pytest happened to import this test file under,
    which depends on what else was collected and which the child may be unable to import — on
    that failure the unbounded `join()` waited for ever. A script path needs no module name.
    """
    root.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"point": crash.point, "seq": crash.seq, "call": crash.call}) if crash else "null"
    done = _run_script(["worker", str(root), payload], f"the worker for crash {crash}")
    expected = CRASH_EXIT if crash is not None else 0
    assert done.returncode == expected, (
        f"the worker for crash {crash} exited {done.returncode}, expected {expected}:\n"
        f"{(done.stderr or done.stdout)[-3000:]}"
    )
    return done.returncode


def _spawn_resume(root: Path, out: Path) -> None:
    """Resume the run of `root` in a process of its own, bounded, writing the comparison bundle to `out`.

    In a subprocess like the worker: with several hundred crash points an in-process resume
    serialises every lane on the GIL and the matrix takes well over half an hour.
    """
    done = _run_script(["resume", str(root), str(out)], f"the resume of {root}")
    assert done.returncode == 0, (
        f"the resume of {root} exited {done.returncode}:\n{(done.stderr or done.stdout)[-3000:]}"
    )


def _resume_case(root: Path) -> tuple[Case, RunOutcome]:
    """Resume the run of `root` with a fresh engine and ids, as a new process would."""
    case = reopen(root, generation=1)
    return case, asyncio.run(drive(case, None, resume=True))


def resume_bundle(root: Path, out: Path) -> None:
    """Resume the run of `root` and write everything the crash matrix compares, as JSON, to `out`."""
    case, outcome = _resume_case(root)
    bundle = {
        "status": outcome.status.value,
        "projection": projection(case, outcome),
        "identities": sorted([list(s) for s in _journal(root)[2]]),
        "writes": [list(w) for w in _writes(root)],
        "tools": [e["tool"] for e in read_ledger(root)],
    }
    out.write_text(json.dumps(bundle), encoding="utf-8")


def test_expected_tools_allows_only_one_rerun_of_a_cut_read() -> None:
    """Negative controls for `_expected_tools`: only the cut read, rerun exactly once, is allowed."""
    reference: list[dict[str, Any]] = [
        {"tool": "read_a", "effect": "read"},
        {"tool": "read_b", "effect": "read"},
        {"tool": "write_a", "effect": "write"},
        {"tool": "read_c", "effect": "read"},
        {"tool": "write_b", "effect": "write"},
    ]
    tools = [entry["tool"] for entry in reference]

    # A read cut `after_effect` at call 2: exactly one rerun of that read, and no more.
    read_cut = Crash("after_effect", call=2)
    expected_read = ["read_a", "read_b", "read_b", "write_a", "read_c", "write_b"]
    assert _expected_tools(reference, read_cut) == expected_read
    twice_rerun = ["read_a", "read_b", "read_b", "read_b", "write_a", "read_c", "write_b"]
    assert _expected_tools(reference, read_cut) != twice_rerun

    # A write cut `after_effect` at call 3: unchanged, so a repeated write still fails.
    write_cut = Crash("after_effect", call=3)
    assert _expected_tools(reference, write_cut) == tools
    repeated_write = ["read_a", "read_b", "write_a", "write_a", "read_c", "write_b"]
    assert _expected_tools(reference, write_cut) != repeated_write

    # A read that was not the cut call repeated is not allowed, whichever cut it was.
    assert _expected_tools(reference, write_cut) != expected_read
    other_read_rerun = ["read_a", "read_b", "read_b", "write_a", "read_c", "read_c", "write_b"]
    assert _expected_tools(reference, read_cut) != other_read_rerun
    earlier_read_rerun = ["read_a", "read_a", "read_b", "read_b", "write_a", "read_c", "write_b"]
    assert _expected_tools(reference, read_cut) != earlier_read_rerun

    # Every other cut point at a read leaves the reference sequence unchanged.
    for point in ("before_started", "after_started", "after_completed"):
        assert _expected_tools(reference, Crash(point, call=2)) == tools


def test_crash_matrix(tmp_path: Path) -> None:
    """AC32: killed at every step (SAFE stage included), resumed with the same answers: the same schedule."""
    base = tmp_path / "uninterrupted"
    reference_case = build_case(base, None)
    reference = asyncio.run(drive(reference_case, None, resume=False))
    assert reference.status is RunStatus.COMPLETED, reference
    expected = projection(reference_case, reference)
    _, _, identities = _journal(base)
    writes = _writes(base)
    reference_ledger = read_ledger(base)
    tool_sequence = [e["tool"] for e in reference_ledger]
    assert any(name.startswith("safe_") for name in tool_sequence), "the SAFE stage did not run"

    cases = _matrix(base)
    assert {crash.point for crash in cases.values()} == {
        "before_started",
        "after_started",
        "after_effect",
        "after_completed",
    }
    ledger = read_ledger(base)
    assert any(
        crash.call is not None and ledger[crash.call - 1]["tool"].startswith("safe_") for crash in cases.values()
    ), "no crash point falls inside the SAFE stage"

    def run_case(number_key: tuple[int, tuple[str, int], Crash]) -> tuple[tuple[str, int], str | None]:
        number, key, crash = number_key
        root = tmp_path / f"case-{number}"
        out = tmp_path / f"case-{number}-resume.json"
        try:
            assert _spawn_worker(root, crash) == CRASH_EXIT, f"the worker did not reach {key}"
            _spawn_resume(root, out)
            bundle = json.loads(out.read_text(encoding="utf-8"))
            assert bundle["status"] == RunStatus.COMPLETED.value, key
            assert bundle["projection"] == expected, key
            assert {tuple(s) for s in bundle["identities"]} == identities, key
            assert [tuple(w) for w in bundle["writes"]] == writes, key
            assert bundle["tools"] == _expected_tools(reference_ledger, crash), key
        except Exception as failed:
            return key, f"{type(failed).__name__}: {failed}"
        return key, None

    indexed = [(number, key, crash) for number, (key, crash) in enumerate(sorted(cases.items()))]
    with ThreadPoolExecutor(max_workers=LANES) as pool:
        failures = [result for result in pool.map(run_case, indexed) if result[1] is not None]
    assert failures == [], failures


def test_replay(tmp_path: Path) -> None:
    """AC32: the recorded journal of `tests/data/journals/footing` replays without divergence or host calls."""
    root = tmp_path / "fixture"
    shutil.copytree(FIXTURE, root)
    before = [e["tool"] for e in read_ledger(root)]
    case, outcome = _resume_case(root)
    assert outcome.status is RunStatus.COMPLETED, outcome
    expected = json.loads((FIXTURE / "expected.json").read_text(encoding="utf-8"))
    assert projection(case, outcome) == _stripped(expected)
    assert [e["tool"] for e in read_ledger(root)] == before, "the replay called the host"


def test_hash_seed(tmp_path: Path) -> None:
    """AC32: `PYTHONHASHSEED` 0 and 1 give byte-identical schedules (no hash-order dependence)."""
    outputs: list[bytes] = []
    for seed in ("0", "1"):
        root = tmp_path / f"seed{seed}" / "case"  # same folder name: the stand seeds its ids from it
        out = tmp_path / f"schedule-seed{seed}.json"
        root.mkdir(parents=True)
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        env["PYTHONPATH"] = str(PACKAGE / "tests") + os.pathsep + env.get("PYTHONPATH", "")
        code = (
            "import sys; from pathlib import Path; "
            "from replay.test_footing_replay import hash_seed_run; "
            "hash_seed_run(Path(sys.argv[1]), Path(sys.argv[2]))"
        )
        try:
            done = run_process(
                [sys.executable, "-c", code, str(root), str(out)],
                cwd=PACKAGE,
                env=env,
                timeout=WORKER_TIMEOUT,
            )
        except subprocess.TimeoutExpired as timed_out:
            raise AssertionError(
                f"the hash-seed run with seed {seed} did not end within {WORKER_TIMEOUT} seconds (killed)"
            ) from timed_out
        assert done.returncode == 0, (
            f"the hash-seed run with seed {seed} exited {done.returncode}:\n{(done.stderr or done.stdout)[-3000:]}"
        )
        outputs.append(out.read_bytes())
    assert outputs[0] == outputs[1]


def _bumped_copy(root: Path) -> dict[str, Any]:
    """Bump the persisted working copy of `root` by one revision, as an outside hand edit while stopped would."""
    path = root / HOST_STATE
    payload = json.loads(path.read_text(encoding="utf-8"))
    copy = payload["models"]["footing.FDB@copy"]
    assert copy["loaded"] is True
    copy["revision"] += 1
    copy["fingerprint"] = f"fp{copy['revision']}"
    path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    return cast(dict[str, Any], copy)


def test_safe_stage_cuts_180_and_193_resume(tmp_path: Path) -> None:
    """Cuts 180 and 193 resume with the full matrix assertions, from the surviving host's persisted session.

    Cut 180 is `24/10~pre.working_copy.footing.FDB` completed (`model_saved` journaled, copy not yet bound);
    cut 193 is `24/13~pre.save` completed with its `model_saved` not yet journaled. Spot-checked beside them:
    `after_effect` of `safe_assign_joint_loads`, and `after_completed` of `safe_save_model` and
    `safe_run_analysis`. The resumed host is the persisted live session, so the copy is loaded at both cuts.
    """
    base = tmp_path / "uninterrupted"
    reference_case = build_case(base, None)
    reference = asyncio.run(drive(reference_case, None, resume=False))
    assert reference.status is RunStatus.COMPLETED, reference
    expected = projection(reference_case, reference)
    _, events, identities = _journal(base)
    writes = _writes(base)
    reference_ledger = read_ledger(base)
    cases = _matrix(base)
    by_seq = {event.seq: event for event in events}
    assert by_seq[180].path is not None
    assert "working_copy.footing.FDB" in by_seq[180].path
    assert by_seq[193].path is not None
    assert "~pre.save." in by_seq[193].path

    def completed_seq(tool: str) -> int:
        started = next(e for e in events if e.type is T.STEP_STARTED and getattr(e.payload, "name", None) == tool)
        return next(e.seq for e in events if e.path == started.path and e.type is T.STEP_COMPLETED)

    assign_call = next(
        number for number, entry in enumerate(read_ledger(base), start=1) if entry["tool"] == "safe_assign_joint_loads"
    )
    cuts = [
        cases[("after_completed", 180)],
        cases[("after_completed", 193)],
        Crash("after_effect", call=assign_call),
        Crash("after_completed", seq=completed_seq("safe_save_model")),
        Crash("after_completed", seq=completed_seq("safe_run_analysis")),
    ]
    for number, crash in enumerate(cuts):
        root, out = tmp_path / f"cut-{number}", tmp_path / f"cut-{number}-resume.json"
        assert _spawn_worker(root, crash) == CRASH_EXIT, crash
        if crash.seq == 180:
            persisted = json.loads((root / HOST_STATE).read_text(encoding="utf-8"))
            copy = persisted["models"]["footing.FDB@copy"]
            assert copy["loaded"] is True, copy
            assert copy["revision"] == 0, copy
            assert copy["fingerprint"] == "fp0", copy
            assert persisted["bound"]["footing.FDB@copy"] == "safe-1", persisted["bound"]
        _spawn_resume(root, out)
        bundle = json.loads(out.read_text(encoding="utf-8"))
        assert bundle["status"] == RunStatus.COMPLETED.value, crash
        assert bundle["projection"] == expected, crash
        assert {tuple(s) for s in bundle["identities"]} == identities, crash
        assert [tuple(w) for w in bundle["writes"]] == writes, crash
        assert bundle["tools"] == _expected_tools(reference_ledger, crash), crash


def test_external_edit_of_working_copy_escalates(tmp_path: Path) -> None:
    """Negative control: a copy changed while stopped (cut 180, revision bumped) stops with `host_state_mismatch`."""
    root = tmp_path / "case"
    assert _spawn_worker(root, Crash("after_completed", seq=180)) == CRASH_EXIT
    tools_before = [entry["tool"] for entry in read_ledger(root)]
    _bumped_copy(root)
    case, outcome = _resume_case(root)
    assert outcome.status is RunStatus.NEEDS_ENGINEER, outcome
    assert outcome.escalation is not None, outcome
    assert outcome.escalation.reason == "host_state_mismatch", outcome.escalation
    assert "footing.FDB@copy" in outcome.escalation.detail, outcome.escalation
    assert [request.kind for request in case.inputs.presented] == ["engine.host_state"]
    assert [entry["tool"] for entry in read_ledger(root)] == tools_before, "a live tool ran after the edit"


def test_stale_working_copy_at_pre_save_escalates(tmp_path: Path) -> None:
    """Negative control: a copy changed while stopped at cut 193 never reaches `safe_run_analysis`."""
    root = tmp_path / "case"
    assert _spawn_worker(root, Crash("after_completed", seq=193)) == CRASH_EXIT
    tools_before = [entry["tool"] for entry in read_ledger(root)]
    assert "safe_run_analysis" not in tools_before
    _bumped_copy(root)
    _case, outcome = _resume_case(root)
    assert outcome.status is RunStatus.NEEDS_ENGINEER, outcome
    assert outcome.escalation is not None, outcome
    assert outcome.escalation.reason == "host_state_mismatch", outcome.escalation
    assert [entry["tool"] for entry in read_ledger(root)] == tools_before, "the analysis ran on a changed model"


def test_no_working_copy_before_working_copy_step(tmp_path: Path) -> None:
    """Negative control: before `24/10~pre.working_copy` runs, a reopened host does not report the copy as loaded."""
    root = tmp_path / "case"
    assert _spawn_worker(root, Crash("before_started", seq=177)) == CRASH_EXIT
    _, events, _ = _journal(root)
    assert not any(event.path is not None and "working_copy.footing.FDB" in event.path for event in events)
    assert events[-1].seq == 177, events[-1]
    case = reopen(root, generation=1)
    assert "footing.FDB@copy" not in case.host.models
    assert asyncio.run(case.host.locate("footing.FDB@copy")) is None
    assert asyncio.run(case.host.model_state("footing.FDB@copy", "safe-1")).loaded is False


if __name__ == "__main__":
    # The script entries of `_spawn_worker` and `_spawn_resume`: this file run as a script.
    assert sys.argv[1] in ("worker", "resume"), sys.argv
    if sys.argv[1] == "worker":  # `worker <root> <crash-json>`
        _payload = json.loads(sys.argv[3])
        _crash = Crash(_payload["point"], seq=_payload["seq"], call=_payload["call"]) if _payload else None
        run_worker(Path(sys.argv[2]), _crash)
    else:  # `resume <root> <out>`
        resume_bundle(Path(sys.argv[2]), Path(sys.argv[3]))
