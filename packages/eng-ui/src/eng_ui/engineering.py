"""Read models of what the agent did to the engineering model and what came out of it, as the engineer sees it during
and after a run. Each type mirrors a harness record so the linked gateway is a translation, not a new design:

- member changes: ``harness.model_diff/1`` (per property before/after/unit) and the write tools' ``change_set``
- analysis: ``harness.analysis_summary/1`` (governing drift per direction against ``limits.drift_ratio``), SAFE soil
  pressures and displacements, host messages (``etabs_get_analysis_messages``, ``revit_get_model_warnings``)
- design: ``eng_contract.verdicts.Verdict`` (check id ``<pack>.<clause_token>.<name>``, demand, capacity, ratio,
  status) per member, and ``eng_contract.trace.Trace`` (inputs, cited constants, steps with formula and source)
- provenance: ``basis.design_basis/1`` fields (value, unit, source, confirmed, citation) and the result lineage
- programs: model status per host (revision, fingerprint, dirty) and the ETABS to SAFE to Revit hand-offs
  (``safe_import_etabs_reactions``, ``harness.frame_element_map/1``)
- revisions: ``model_saved`` events (role working copy, revision, pre-analysis, baseline, promoted)
- gates: ``approval_requested``, ``check_enforced`` (invariants 1 to 10), ``run_escalated``
- quantities and schedules: Revit quantities, ``harness.footing_schedule/1``, column types
- alternatives: the options of a decision point (``footing_fix_strategy``) with their measures
- agent team: the leader's plan, the executor's sub-tasks and results, the leader's review
- usage: tokens per model call, priced by the engineer's own price list (providers are free, so are prices)

Every number in the demo is demo data. Units are SI: mm, m, kN, kN.m, MPa, kPa, m3, kg.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class CheckStatus(StrEnum):
    """``eng_contract.verdicts`` statuses."""

    PASSED = "pass"
    FAILED = "fail"
    NOT_APPLICABLE = "not_applicable"
    NEEDS_ENGINEER = "needs_engineer"
    ERROR = "error"


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


@dataclass(frozen=True)
class MemberChange:
    """One property of one member, before and after the run's writes."""

    member: str  # the host's label, as in the model preview
    member_kind: str  # column, beam, slab, footing, load
    prop: str  # section, material, load, size
    before: str
    after: str
    unit: str = ""
    kind: ChangeKind = ChangeKind.CHANGED
    by: str = "agent"  # "agent" for the run's writes, "engineer" for edits found in the model (D-1 diff)
    step_id: str = ""


@dataclass(frozen=True)
class MemberResult:
    """The governing design ratio of one member after the run, and before it when the member was designed then."""

    member: str
    member_kind: str
    story: str
    section: str
    ratio: float | None  # demand over capacity of the governing check; None when not designed
    status: CheckStatus
    check_id: str = ""
    combo: str = ""
    ratio_before: float | None = None
    ratio_limit: float | None = None  # the limit the ratio is measured against, as given; None when none was given


@dataclass(frozen=True)
class DriftRow:
    story: str
    direction: str  # X or Y
    ratio: float  # interstory drift over story height
    limit: float  # the design basis value ``limits.drift_ratio``
    limit_ref: str  # where the limit comes from (basis field and its citation)
    ratio_before: float | None = None
    status: CheckStatus | None = None  # as the harness gave it; never worked out here from ratio and limit


@dataclass(frozen=True)
class LimitRow:
    """A response quantity against its limit: displacement, settlement, soil pressure, deflection."""

    quantity: str  # displacement, settlement, soil_pressure, deflection
    location: str
    value: float
    limit: float
    unit: str
    limit_ref: str
    program: str = ""
    combo: str = ""
    ratio: float | None = None  # as given with the row; never worked out here
    status: CheckStatus | None = None  # as given with the row; never worked out here


@dataclass(frozen=True)
class CalcValue:
    """An input or a cited constant of a calculation."""

    symbol: str
    value: str
    unit: str
    source: str  # "model:<result>", "basis:<field>", "code:<clause>", "engineer:<name>"


@dataclass(frozen=True)
class CalcStep:
    """One line of the calculation: the formula, the numbers put into it, the result, and its clause."""

    symbol: str
    formula: str
    substituted: str
    value: str
    unit: str
    source: str = ""


@dataclass(frozen=True)
class CalcTrace:
    """``eng_contract.trace.Trace`` as the engineer reads it, one per check of one member."""

    trace_id: str
    check_id: str
    clause: str
    title: str
    subject: str
    inputs: tuple[CalcValue, ...]
    constants: tuple[CalcValue, ...]
    steps: tuple[CalcStep, ...]
    demand: str
    capacity: str
    ratio: float | None
    status: CheckStatus | None  # None when the harness gave no status for this trace
    assumptions: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()  # declared gaps of the check (``G-n``): what it does not cover
    messages: tuple[str, ...] = ()  # the calculation's own messages (such as an unconfirmed clause), as written


@dataclass(frozen=True)
class Verdict:
    """``eng_contract.verdicts.Verdict``: one check of one member."""

    check_id: str
    code: str  # the code pack: "ACI 318-14", "SBC 304-2018"
    clause: str
    title: str
    subject: str
    demand: float | None
    capacity: float | None
    unit: str
    ratio: float | None
    status: CheckStatus
    combo: str = ""
    trace_id: str = ""
    note: str = ""  # why it needs the engineer, or what is not applicable
    source: str = "code_pack"  # "code_pack" or "host": a host verdict is the program's own, not checked by a pack
    ratio_limit: float | None = None  # the payload's limit for this ratio, copied; None when the payload gave none


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class HostMessage:
    """A message of an engineering program: an analysis warning, a Revit warning, a failure record."""

    program: str
    severity: Severity
    text: str
    subject: str = ""
    code: str = ""
    step_id: str = ""


@dataclass(frozen=True)
class ToolCall:
    """One call to a server tool, as the oplog and the journal keep it. Arguments and results are redacted the same way
    the audit log is."""

    call_id: str
    at: datetime
    server: str
    tool: str
    effect: str  # none, read, write
    ms: int
    ok: bool
    arguments: str  # JSON
    result: str  # JSON, cut at the envelope's summary size
    step_id: str = ""
    role: str = ""  # the agent role that made the call: leader or executor
    dry_run: bool = False


@dataclass(frozen=True)
class ProgramState:
    """One engineering program in the run: the model it holds, and whether it agrees with the model it was fed from."""

    program: str
    server: str
    model_file: str
    revision: int | None
    fingerprint: str
    connected: bool
    in_sync: bool
    synced_from: str = ""  # "ETABS revision 7" for SAFE reactions, "ETABS revision 7" for the Revit map
    note: str = ""
    dirty: bool = False


class RevisionRole(StrEnum):
    """``model_saved`` roles."""

    BASELINE = "baseline"
    REVISION = "revision"
    WORKING_COPY = "working_copy"
    PRE_ANALYSIS = "pre_analysis"
    PROMOTED = "promoted"
    RESTORED = "restored"


@dataclass(frozen=True)
class ModelRevision:
    revision: int
    role: RevisionRole
    at: datetime
    program: str
    fingerprint: str
    file_sha256: str
    note: str = ""
    changes: int = 0  # member properties changed against the revision before

    @property
    def restorable(self) -> bool:
        return self.role in (RevisionRole.BASELINE, RevisionRole.REVISION, RevisionRole.PRE_ANALYSIS)


class SourceKind(StrEnum):
    """Where a value of the run came from (``basis.design_basis/1`` ``source`` and the result lineage)."""

    ENGINEER = "engineer"
    CODE = "code"
    MODEL = "model"
    TEMPLATE = "template"
    LLM = "llm"
    RULE = "rule"


@dataclass(frozen=True)
class Assumption:
    """A value the run rests on, with where it came from, who confirmed it, and how sure the source was."""

    name: str
    value: str
    unit: str
    source: SourceKind
    detail: str  # the citation, the result reference, or the engineer and time
    confirmed: bool
    confidence: float | None = None  # only a model or an LLM gives one
    used_by: tuple[str, ...] = ()  # step ids


class GateKind(StrEnum):
    APPROVAL = "approval"  # the engineer approved a change set before a write
    INVARIANT = "invariant"  # a safety invariant the engine enforced (check after write, units, one driver per host)
    ESCALATION = (
        "escalation"  # the engine stopped and asked (attempts exhausted, units mismatch, model changed outside)
    )
    LIMIT = "limit"  # a basis limit the agent stopped at (attempt bound, ratio limit)
    ALWAYS_ASK = "always_ask"  # a decision point the engineer always takes


@dataclass(frozen=True)
class GateEvent:
    at: datetime
    kind: GateKind
    title: str
    reason: str
    outcome: str  # "passed", "approved by eng", "stopped", "waiting"
    step_id: str = ""
    stopped: bool = False  # the agent stopped here for the engineer


class Actor(StrEnum):
    LEADER = "leader"
    EXECUTOR = "executor"
    ENGINE = "engine"
    ENGINEER = "engineer"
    HOST = "host"


@dataclass(frozen=True)
class TimelineEntry:
    at: datetime
    actor: Actor
    title: str
    ms: int  # how long it took; 0 for an instant
    step_id: str = ""
    waiting: bool = False  # time spent waiting on the engineer
    title_ar: str = ""  # the step's Arabic title when the harness declares one (lane 22)


class HandoffKind(StrEnum):
    PLAN = "plan"  # the leader's plan
    SUBTASK = "subtask"  # the leader hands a task to an executor
    RESULT = "result"  # the executor's result
    REVIEW = "review"  # the leader's review: accepted, or sent back with a reason


@dataclass(frozen=True)
class Handoff:
    at: datetime
    kind: HandoffKind
    from_actor: Actor
    to_actor: Actor
    model: str  # provider name of the model that wrote it
    title: str
    body: str
    step_id: str = ""
    accepted: bool | None = None  # for a review


@dataclass(frozen=True)
class QuantityRow:
    group: str  # concrete, reinforcement, formwork
    item: str  # columns, beams, slabs, footings
    quantity: float
    unit: str
    source: str  # the tool that measured it
    quantity_before: float | None = None


@dataclass(frozen=True)
class ScheduleRow:
    """A row of a section or reinforcement schedule (column types, footing schedule)."""

    mark: str
    member_kind: str
    size: str  # 500x500 or 2200x2200x600, in mm
    longitudinal: str  # 8T20, or bottom T16@150 both ways
    transverse: str  # T10@150, or ""
    count: int
    concrete: str  # C28
    source: str  # "calc" when the code pack sized it, "engineer" when the engineer set it
    at_bound: bool = False  # the size reached a basis bound


@dataclass(frozen=True)
class Alternative:
    """One option of a decision point, with what it costs and what it gives."""

    key: str
    title: str
    summary: str
    concrete_m3: float
    steel_kg: float
    max_ratio: float
    note: str = ""
    suggested: bool = False  # the agent's suggestion; the engineer chooses
    chosen: bool = False


@dataclass(frozen=True)
class Alternatives:
    point: str  # the decision point
    title: str
    options: tuple[Alternative, ...]
    decided_by: str = ""  # "" while open


@dataclass(frozen=True)
class TaskLogEntry:
    """ADR-0034 task log: what the agent searched, did not find, did instead, or hit."""

    at: datetime
    kind: str  # searched, not_found, did_instead, problem, handoff
    text: str
    gap_id: str = ""
    blocking: bool = False


@dataclass(frozen=True)
class CheckCounts:
    """How many checks of one verdict set ended in each status, as the harness counted them (its own ``counts``)."""

    counts: tuple[tuple[CheckStatus, int], ...]  # one entry per status, in the harness's order
    source: str = ""  # which result the counts belong to, when a run holds more than one

    @property
    def total(self) -> int:
        """The sum of the harness's own counts; the verdicts themselves are never counted again."""
        return sum(n for _, n in self.counts)

    def of(self, status: CheckStatus) -> int:
        return next((n for s, n in self.counts if s is status), 0)


@dataclass(frozen=True)
class RunEngineering:
    """Everything engineering about one run. Empty parts are shown as "nothing yet", never filled in."""

    run_id: str
    changes: tuple[MemberChange, ...] = ()
    members: tuple[MemberResult, ...] = ()
    drifts: tuple[DriftRow, ...] = ()
    limits: tuple[LimitRow, ...] = ()
    verdicts: tuple[Verdict, ...] = ()
    traces: tuple[CalcTrace, ...] = ()
    messages: tuple[HostMessage, ...] = ()
    tool_calls: tuple[ToolCall, ...] = ()
    programs: tuple[ProgramState, ...] = ()
    revisions: tuple[ModelRevision, ...] = ()
    assumptions: tuple[Assumption, ...] = ()
    gates: tuple[GateEvent, ...] = ()
    timeline: tuple[TimelineEntry, ...] = ()
    handoffs: tuple[Handoff, ...] = ()
    quantities: tuple[QuantityRow, ...] = ()
    schedule: tuple[ScheduleRow, ...] = ()
    alternatives: tuple[Alternatives, ...] = ()
    task_log: tuple[TaskLogEntry, ...] = ()
    check_counts: tuple[CheckCounts, ...] = ()  # the harness's counts per verdict set; empty when none were given
    active: Actor | None = None  # who is working now
    integrity: str = ""  # the journal's last chain hash, shortened
    model_id: str = ""


# ---- agent team and usage ------------------------------------------------------------------------------------------
class TeamPreset(StrEnum):
    SINGLE = "single"  # one model plans and does the work
    LEADER_EXECUTOR = "leader_executor"  # a leader plans, hands out tasks and reviews; executors do them


@dataclass(frozen=True)
class TeamView:
    """The agent team on top of the language-model role: the leader is the provider of that role."""

    preset: TeamPreset
    leader: str
    executors: tuple[str, ...] = ()
    review: bool = True  # the leader reviews every executor result before it is used

    def provider_of(self, actor: Actor) -> str:
        if actor is Actor.EXECUTOR and self.preset is TeamPreset.LEADER_EXECUTOR and self.executors:
            return self.executors[0]
        return self.leader


@dataclass(frozen=True)
class Price:
    """The engineer's price for one provider's model, per million tokens. Providers are free, so prices are typed in."""

    provider: str
    model: str
    input_per_mtok: float
    output_per_mtok: float
    currency: str = "USD"


@dataclass(frozen=True)
class UsageRecord:
    """One model call: who made it, for which step, and how many tokens went in and out."""

    at: datetime
    run_id: str
    step_id: str
    role: str  # leader, executor, decision
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    calls: int = 1
    cached_tokens: int = 0  # input tokens the provider read from its prompt cache, as it reported them (lane 22)


class BudgetPeriod(StrEnum):
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


@dataclass(frozen=True)
class Budget:
    limit: float | None = None  # None: no limit
    period: BudgetPeriod = BudgetPeriod.MONTH
    warn_ratio: float = 0.8
    currency: str = "USD"


@dataclass(frozen=True)
class UsageTotal:
    """Tokens and cost of a group of records. ``cost`` sums the priced records; ``unpriced`` counts the others, whose
    cost is unknown, so a total with ``unpriced > 0`` is a lower bound."""

    key: str
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    cost: float = 0.0
    unpriced: int = 0
    cached_tokens: int = 0


def cost_of(record: UsageRecord, prices: dict[str, Price]) -> float | None:
    price = prices.get(record.provider)
    if price is None:
        return None
    return (record.input_tokens * price.input_per_mtok + record.output_tokens * price.output_per_mtok) / 1_000_000


def totals(records: list[UsageRecord], prices: dict[str, Price], key: str) -> list[UsageTotal]:
    """Group the records by one of their fields (``role``, ``provider``, ``model``, ``step_id``, ``run_id``)."""
    grouped: dict[str, UsageTotal] = {}
    for r in records:
        name = str(getattr(r, key))
        t = grouped.get(name, UsageTotal(name))
        cost = cost_of(r, prices)
        grouped[name] = UsageTotal(
            name,
            t.input_tokens + r.input_tokens,
            t.output_tokens + r.output_tokens,
            t.calls + r.calls,
            t.cost + (cost or 0.0),
            t.unpriced + (cost is None),
            t.cached_tokens + r.cached_tokens,
        )
    return sorted(grouped.values(), key=lambda t: (-t.cost, -(t.input_tokens + t.output_tokens), t.key))


def grand_total(records: list[UsageRecord], prices: dict[str, Price]) -> UsageTotal:
    found = totals(records, prices, "run_id")
    return UsageTotal(
        "total",
        sum(t.input_tokens for t in found),
        sum(t.output_tokens for t in found),
        sum(t.calls for t in found),
        sum(t.cost for t in found),
        sum(t.unpriced for t in found),
        sum(t.cached_tokens for t in found),
    )
