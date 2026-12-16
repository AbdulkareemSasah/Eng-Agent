"""`eng_harness.providers.check_providers`: the provider check of spec 0009 AC47 as a public call (lane 22 item 4).

The same check as `python -m eng_harness.providers check`: one fixed synthetic request per built provider, a status
per tier and nothing else (no body, header, key or endpoint).
"""

from typing import Any, cast

from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode, ProviderInfo
from eng_harness.providers import ProviderBuild, ProviderCheck, check_providers
from unit.providers.test_factory import _CheckResult, _DecisionStub, _LlmStub


def _info(name: str, batch: bool) -> ProviderInfo:
    return ProviderInfo(provider=name, model="model", version="version", is_local=True, supports_batch=batch)


class _Failing(_DecisionStub):
    async def choose(self, request: object) -> Any:
        self.requests.append(request)
        raise ProviderError(ProviderErrorCode.TIMEOUT)


def test_check_providers_makes_one_synthetic_call_per_built_provider() -> None:
    decision, llm = _DecisionStub(_info("decision", True)), _LlmStub(_info("llm", False))
    checks = check_providers(cast(ProviderBuild, _CheckResult(decision, llm)))
    assert checks == [ProviderCheck("decision", "ok", True), ProviderCheck("llm", "ok", True)]
    assert (len(decision.requests), len(llm.requests)) == (1, 1)


def test_check_providers_reports_the_error_code_only_and_skips_an_absent_tier() -> None:
    failing = _Failing(_info("decision", True))
    build = cast(ProviderBuild, _CheckResult(failing, cast(_LlmStub, None)))
    assert check_providers(build) == [ProviderCheck("decision", ProviderErrorCode.TIMEOUT.value, False)]
