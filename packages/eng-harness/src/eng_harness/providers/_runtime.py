"""Assembly of the decision runtime (spec 0009 sections 4.1, AC29, AC42, AC48, AC49; plan 0009 T10b; closes gap PR-G1).

The configured providers are built through the factory with the operating-system credential store, and a release of
`shadow_released` is kept only when `verify_releases` accepts it. Each provider that was not built and each dropped
release is reported in the warnings and in the summary the run header records.
"""

from collections.abc import Mapping
from typing import Literal

from eng_contract.ids import SystemClock, SystemIdSource
from eng_contract.store import Workspace
from pydantic import BaseModel, ConfigDict, JsonValue

from eng_harness.decisions import _points
from eng_harness.decisions._policy import DecisionSettings, ShadowRelease, stricter_policy
from eng_harness.decisions.evaluation import EvalStore, ReleaseFinding, verify_releases
from eng_harness.decisions.interfaces import DecisionProvider, LLMProvider, ProviderInfo
from eng_harness.decisions.types import DecisionPolicy
from eng_harness.providers._config import ProvidersConfig
from eng_harness.providers._credentials import KeyringCredentialStore
from eng_harness.providers._factory import ProviderBuild, build_providers


class DecisionRuntime(BaseModel):
    """What the cascade is built with (`model=`, `llm=`), the kept releases, the warnings and the run-header summary."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    model: DecisionProvider | None = None
    llm: LLMProvider | None = None
    releases: Mapping[str, ShadowRelease] = {}
    warnings: tuple[str, ...] = ()
    summary: Mapping[str, JsonValue] = {}


def _verified_releases(
    build: ProviderBuild,
    settings: DecisionSettings,
    workspace: Workspace,
    policies: Mapping[str, DecisionPolicy],
) -> tuple[dict[str, ShadowRelease], list[ReleaseFinding]]:
    """Keep the releases that `verify_releases` accepts; the evaluation store is opened only when there is a release."""
    if not settings.shadow_released:
        return {}, []
    infos: dict[Literal["model", "llm"], ProviderInfo] = {}
    if build.decision is not None:
        infos["model"] = build.decision.info
    if build.llm is not None:
        infos["llm"] = build.llm.info
    versions = {point.name: point.version for point in _points.discover().points}
    effective = {
        name: stricter_policy(policies.get(name, DecisionPolicy()), settings.point_policies.get(name))
        for name in settings.shadow_released
    }
    clock = SystemClock()
    store = EvalStore(workspace.root, clock, SystemIdSource(clock))
    try:
        verified = verify_releases(settings, store, infos, effective, point_versions=versions)
    finally:
        store.close()
    return dict(verified.releases), list(verified.findings)


def assemble_decision_runtime(
    providers_config: ProvidersConfig,
    decision_settings: DecisionSettings,
    workspace: Workspace,
    point_policies: Mapping[str, DecisionPolicy],
) -> DecisionRuntime:
    """Build the configured providers and keep the verified releases; every drop and every failed build is reported."""
    build = build_providers(providers_config, decision_settings, KeyringCredentialStore())
    releases, findings = _verified_releases(build, decision_settings, workspace, point_policies)
    providers: list[JsonValue] = [
        build.summary[tier]
        for tier, config in (("decision", providers_config.decision), ("llm", providers_config.llm))
        if config is not None
    ]
    summary: dict[str, JsonValue] = {
        "providers": providers,
        "released": {point: release.model_dump(mode="json") for point, release in releases.items()},
        "dropped_releases": [{"point": finding.point, "reason": finding.reason} for finding in findings],
    }
    dropped = tuple(
        f"release of point {finding.point} is dropped, the point stays in shadow: {finding.reason}"
        for finding in findings
    )
    return DecisionRuntime(
        model=build.decision,
        llm=build.llm,
        releases=releases,
        warnings=(*build.warnings, *dropped),
        summary=summary,
    )
