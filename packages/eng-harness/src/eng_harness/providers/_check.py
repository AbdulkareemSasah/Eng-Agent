"""The provider check of spec 0009 AC47: one fixed synthetic request per built provider (lane 22 item 4).

Purpose: the check `python -m eng_harness.providers check` makes, as a call the desktop interface can make too. The
request holds two literal options and an empty state, no project data. A result is a tier and a status: `ok`, a
`ProviderErrorCode` value or `failed`, never a body, header, key or endpoint. Its live use is local-test only (spec 0009
section 4.4). Units: none. Errors: none; a provider failure is a status.
"""

import asyncio
from typing import NamedTuple, cast

from eng_harness.decisions.interfaces import (
    DecisionProvider,
    LLMProvider,
    ProviderError,
    ProviderOption,
    ProviderRequest,
)
from eng_harness.providers._factory import ProviderBuild

_CHECK_POINT_VERSION = 1
_CHECK_OPTIONS = (
    ProviderOption(value="one", label="One"),
    ProviderOption(value="two", label="Two"),
)


class ProviderCheck(NamedTuple):
    """One provider's check: its tier (`decision` or `llm`), its status and whether it passed."""

    tier: str
    status: str
    passed: bool


def _check_request() -> ProviderRequest:
    return ProviderRequest(
        request_id="provider-check",
        point="provider-check",
        point_version=_CHECK_POINT_VERSION,
        options=_CHECK_OPTIONS,
        state={},
    )


async def _check_provider(
    tier: str, provider: DecisionProvider | LLMProvider, request: ProviderRequest
) -> tuple[str, bool]:
    try:
        if tier == "decision":
            await cast(DecisionProvider, provider).choose(request)
        else:
            await cast(LLMProvider, provider).decide(request)
    except ProviderError as error:
        return error.code.value, False
    except AssertionError:
        return "ok", True
    except Exception:
        return "failed", False
    return "ok", True


async def check_build(build: ProviderBuild) -> list[ProviderCheck]:
    """The check of each built provider, decision first; an absent tier is skipped (no call is made)."""
    checks: list[ProviderCheck] = []
    for tier, provider in (("decision", build.decision), ("llm", build.llm)):
        if provider is None:
            continue
        status, passed = await _check_provider(tier, provider, _check_request())
        checks.append(ProviderCheck(tier, status, passed))
    return checks


def check_providers(build: ProviderBuild) -> list[ProviderCheck]:
    """`check_build` in a new event loop (call it from a thread that runs none, as `eng_harness.runs` says)."""
    return asyncio.run(check_build(build))


__all__ = ["ProviderCheck", "check_build", "check_providers"]
