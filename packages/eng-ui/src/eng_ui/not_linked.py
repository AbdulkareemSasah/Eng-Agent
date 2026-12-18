"""The gateway the real one starts from: every method of the port refuses, naming itself, until it is linked.

Generated once from `eng_ui.gateway.HarnessGateway`; a test checks that it keeps every method of the port. Nothing
here invents a value: a method that is not linked raises `GatewayError`, which the screen shows as is.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from eng_ui.engineering import Budget, BudgetPeriod, Price, RunEngineering, TeamPreset, TeamView, UsageRecord
from eng_ui.gateway import (
    AboutView,
    AgentReply,
    ApprovalView,
    AuditEntry,
    BasisSection,
    Capabilities,
    Confirm,
    ConnectionView,
    DecisionsView,
    DoctorRow,
    GatewayError,
    InputRequestView,
    InstalledProgram,
    LastRun,
    ModelOption,
    Notice,
    NotifyPrefs,
    PermissionMode,
    PointPolicy,
    Preview,
    PreviewSummary,
    Profile,
    ProviderDraft,
    ProviderPreset,
    ProviderRefusedError,
    ProviderRole,
    ProviderView,
    RunDetail,
    RunProposal,
    RunSummary,
    ServerDraft,
    ServerEntry,
    ServerStatus,
    SettingsView,
    SetupState,
    StopMode,
    ToolEffect,
    WorkflowOption,
)
from eng_ui.projects import ProjectFile, ProjectView
from eng_ui.skills import SkillLoad, SkillRole, SkillSourceKind, SkillView

NOT_LINKED = "not linked to the harness yet"


def not_linked(method: str) -> GatewayError:
    """The refusal of a method the real gateway does not serve yet."""
    return GatewayError(f"{method}: {NOT_LINKED}")


class NotLinkedGateway:
    """Every method of `HarnessGateway`, each refusing with `not_linked`; the real gateway overrides them one by one."""

    def workspace(self) -> str:
        raise not_linked("workspace")

    def workspace_fallback_reason(self) -> str:
        return ""

    def workflows(self) -> Sequence[WorkflowOption]:
        raise not_linked("workflows")

    def runs(self) -> Sequence[RunSummary]:
        raise not_linked("runs")

    def run(self, run_id: str) -> RunDetail | None:
        raise not_linked("run")

    def approval(self, request_id: str) -> ApprovalView | None:
        raise not_linked("approval")

    def input_request(self, request_id: str) -> InputRequestView | None:
        raise not_linked("input_request")

    def audit(self, run_id: str | None = None) -> Sequence[AuditEntry]:
        raise not_linked("audit")

    def settings(self) -> SettingsView:
        raise not_linked("settings")

    def design_basis(self, workflow_id: str, template_id: str) -> Sequence[BasisSection]:
        raise not_linked("design_basis")

    def report_html(self, run_id: str) -> str:
        raise not_linked("report_html")

    def previews(self, run_id: str | None = None) -> Sequence[PreviewSummary]:
        raise not_linked("previews")

    def preview(self, preview_id: str) -> Preview | None:
        raise not_linked("preview")

    def start_run(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        confirmed: Sequence[str],
        inputs: Mapping[str, str] | None = None,
    ) -> str:
        raise not_linked("start_run")

    def propose_run(self, text: str, answers: Mapping[str, str]) -> RunProposal:
        raise not_linked("propose_run")

    def last_run(self, workflow_id: str = "") -> LastRun | None:
        raise not_linked("last_run")

    def converse(self, conversation_id: str, text: str, open_models: Sequence[str] = ()) -> AgentReply:
        raise not_linked("converse")

    def deliver(self, draft_name: str, target: str) -> str:
        raise not_linked("deliver")

    def run_summary(self, run_id: str, lang: str = "") -> AgentReply:
        raise not_linked("run_summary")

    def start_refusal(
        self,
        workflow_id: str,
        template_id: str,
        model_file: str,
        mode: PermissionMode,
        basis: dict[str, str],
        confirmed: Sequence[str],
        inputs: Mapping[str, str] | None = None,
    ) -> str:
        raise not_linked("start_refusal")

    def run_modes(self) -> tuple[PermissionMode, ...]:
        raise not_linked("run_modes")

    def stop_modes(self) -> tuple[StopMode, ...]:
        raise not_linked("stop_modes")

    def request_stop(self, run_id: str, mode: StopMode) -> None:
        raise not_linked("request_stop")

    def resume(self, run_id: str) -> None:
        raise not_linked("resume")

    def retry_step(self, run_id: str, step_id: str) -> None:
        raise not_linked("retry_step")

    def take_over(self, run_id: str, step_id: str) -> None:
        raise not_linked("take_over")

    def answer_approval(self, request_id: str, *, shown_sha256: str, approve: bool, reason: str, engineer: str) -> None:
        raise not_linked("answer_approval")

    def answer_input(self, request_id: str, values: dict[str, str], engineer: str, *, shown_sha256: str) -> None:
        raise not_linked("answer_input")

    def attach_file(self, request_id: str, field: str, name: str, data: bytes) -> None:
        raise not_linked("attach_file")

    def answer_reconcile(self, run_id: str, step_id: str, *, applied: bool, engineer: str) -> None:
        raise not_linked("answer_reconcile")

    def sign_off(self, run_id: str, engineer: str, exceptions: dict[str, str], *, shown_sha256: str) -> None:
        raise not_linked("sign_off")

    def set_default_mode(self, mode: PermissionMode) -> None:
        raise not_linked("set_default_mode")

    def open_workspace(self, path: str) -> None:
        raise not_linked("open_workspace")

    def profile(self) -> Profile:
        raise not_linked("profile")

    def save_profile(self, name: str, role: str) -> None:
        raise not_linked("save_profile")

    def setup_state(self) -> SetupState:
        raise not_linked("setup_state")

    def finish_setup(self) -> None:
        raise not_linked("finish_setup")

    def doctor(self) -> Sequence[DoctorRow]:
        raise not_linked("doctor")

    def servers(self) -> Sequence[ServerEntry]:
        raise not_linked("servers")

    def server(self, name: str) -> ServerEntry | None:
        raise not_linked("server")

    def save_server(self, draft: ServerDraft, *, new: bool) -> None:
        raise not_linked("save_server")

    def reveal_server_args(self, name: str) -> tuple[str, ...]:
        raise not_linked("reveal_server_args")

    def remove_server(self, name: str) -> None:
        raise not_linked("remove_server")

    def set_server_enabled(self, name: str, enabled: bool) -> None:
        raise not_linked("set_server_enabled")

    def set_server_secret(self, name: str, variable: str, value: str) -> None:
        raise not_linked("set_server_secret")

    def delete_server_secret(self, name: str, variable: str) -> None:
        raise not_linked("delete_server_secret")

    def test_server(self, name: str) -> ServerEntry:
        raise not_linked("test_server")

    def declare_tool(self, name: str, tool: str, effect: ToolEffect, confirm: Confirm) -> None:
        raise not_linked("declare_tool")

    def set_server_toolsets(self, name: str, toolsets: Sequence[str]) -> None:
        raise not_linked("set_server_toolsets")

    def pin_fingerprint(self, name: str) -> None:
        raise not_linked("pin_fingerprint")

    def check_servers(self) -> Sequence[ServerStatus]:
        raise not_linked("check_servers")

    def programs(self) -> Sequence[InstalledProgram]:
        raise not_linked("programs")

    def scan_programs(self) -> Sequence[InstalledProgram]:
        raise not_linked("scan_programs")

    def notices(self) -> Sequence[Notice]:
        raise not_linked("notices")

    def mark_read(self, notice_id: str | None = None) -> None:
        raise not_linked("mark_read")

    def notify_prefs(self) -> NotifyPrefs:
        raise not_linked("notify_prefs")

    def set_notify_prefs(self, prefs: NotifyPrefs) -> None:
        raise not_linked("set_notify_prefs")

    def providers(self) -> Sequence[ProviderView]:
        raise not_linked("providers")

    def save_provider(self, draft: ProviderDraft, *, new: bool) -> None:
        raise not_linked("save_provider")

    def remove_provider(self, name: str) -> None:
        raise not_linked("remove_provider")

    def set_key(self, provider: str, key: str) -> None:
        raise not_linked("set_key")

    def delete_key(self, provider: str) -> None:
        raise not_linked("delete_key")

    def test_provider(self, name: str) -> ProviderView:
        raise not_linked("test_provider")

    def provider_presets(self) -> Sequence[ProviderPreset]:
        raise not_linked("provider_presets")

    def list_provider_models(self, name: str, refresh: bool = False) -> Sequence[ModelOption]:
        raise ProviderRefusedError("not_implemented", f"list_provider_models: {NOT_LINKED}")

    def decisions(self) -> DecisionsView:
        raise not_linked("decisions")

    def assign_role(self, role: ProviderRole, provider: str) -> None:
        raise not_linked("assign_role")

    def set_local_only(self, local_only: bool) -> None:
        raise not_linked("set_local_only")

    def set_point_policy(self, policy: PointPolicy) -> None:
        raise not_linked("set_point_policy")

    def release_point(self, point: str, record: str) -> None:
        raise not_linked("release_point")

    def return_to_shadow(self, point: str) -> None:
        raise not_linked("return_to_shadow")

    def run_engineering(self, run_id: str) -> RunEngineering:
        raise not_linked("run_engineering")

    def restore_revision(self, run_id: str, revision: int, engineer: str) -> None:
        raise not_linked("restore_revision")

    def usage(self, since: datetime | None = None, run_id: str | None = None) -> Sequence[UsageRecord]:
        raise not_linked("usage")

    def prices(self) -> Sequence[Price]:
        raise not_linked("prices")

    def set_price(self, price: Price) -> None:
        raise not_linked("set_price")

    def clear_price(self, provider: str) -> None:
        raise not_linked("clear_price")

    def budget(self) -> Budget:
        raise not_linked("budget")

    def set_budget(self, budget: Budget) -> None:
        raise not_linked("set_budget")

    def period_start(self, period: BudgetPeriod) -> datetime:
        raise not_linked("period_start")

    def team(self) -> TeamView:
        raise not_linked("team")

    def set_team(self, preset: TeamPreset, executors: Sequence[str], *, review: bool) -> None:
        raise not_linked("set_team")

    def skills(self) -> Sequence[SkillView]:
        raise not_linked("skills")

    def skill(self, name: str) -> SkillView | None:
        raise not_linked("skill")

    def skill_file(self, name: str, path: str) -> str:
        raise not_linked("skill_file")

    def add_skill(self, kind: SkillSourceKind, location: str, data: bytes | None = None) -> Sequence[SkillView]:
        raise not_linked("add_skill")

    def set_skill_enabled(self, name: str, enabled: bool) -> None:
        raise not_linked("set_skill_enabled")

    def set_skill_links(self, name: str, workflows: Sequence[str], roles: Sequence[SkillRole]) -> None:
        raise not_linked("set_skill_links")

    def remove_skill(self, name: str) -> None:
        raise not_linked("remove_skill")

    def validate_skill(self, name: str) -> SkillView:
        raise not_linked("validate_skill")

    def validate_skills(self) -> Sequence[SkillView]:
        raise not_linked("validate_skills")

    def skill_loads(self, run_id: str | None = None, skill: str | None = None) -> Sequence[SkillLoad]:
        raise not_linked("skill_loads")

    def projects(self) -> Sequence[ProjectView]:
        raise not_linked("projects")

    def project(self, project_id: str) -> ProjectView | None:
        raise not_linked("project")

    def active_project(self) -> ProjectView | None:
        raise not_linked("active_project")

    def create_project(self, name: str, folder: str) -> str:
        raise not_linked("create_project")

    def open_project(self, project_id: str) -> None:
        raise not_linked("open_project")

    def link_project_file(self, project_id: str, path: str) -> None:
        raise not_linked("link_project_file")

    def add_project_file(self, project_id: str, name: str, data: bytes) -> ProjectFile:
        raise not_linked("add_project_file")

    def unlink_project_file(self, project_id: str, path: str) -> None:
        raise not_linked("unlink_project_file")

    def forget_project(self, project_id: str) -> None:
        raise not_linked("forget_project")

    def capabilities(self) -> Capabilities:
        raise not_linked("capabilities")

    def connection(self) -> ConnectionView:
        raise not_linked("connection")

    def reconnect(self) -> ConnectionView:
        raise not_linked("reconnect")

    def set_offline(self, offline: bool) -> None:
        raise not_linked("set_offline")

    def export_settings(self) -> dict[str, object]:
        raise not_linked("export_settings")

    def import_settings(self, data: dict[str, object]) -> Sequence[str]:
        raise not_linked("import_settings")

    def about(self) -> AboutView:
        raise not_linked("about")
