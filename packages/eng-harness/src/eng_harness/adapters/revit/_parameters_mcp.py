"""Typed parameter references and role matching for revit-mcp (plan 0019 T5; spec 0019 §4.8, AC16, AC28).

A reference is exactly one of ``{"guid": ...}``, ``{"builtin": ...}`` or ``{"name": ...}`` (the server's
``parse_parameter_ref`` shape). Guid and builtin references resolve directly and are language-independent.
A name reference resolves against the prior read: it must match exactly one parameter on each target and
that parameter must be writable; zero or several matches, or a read-only match, is `INVALID_ARGUMENT`
with `field: parameter`. A resolved name reference records a language-dependence warning.

The family role map is the `[servers.revit.parameters.<family>]` table of spec 0011 §4.8, loaded unchanged
by `load_role_map` from `_parameters`. A role becomes a typed reference by precedence guid, then builtin,
then name. For reads, `match_role_parameter` finds the one parameter a role names on a target; a role
with no match is `unmapped` and the state reader leaves its outputs out with an info issue.

Writability: the server's parameter records carry no writable flag (the fake-mode replies and
`docs/tools.md` show `key`, `name`, `storage`, `value`, `unit` only), so the writable check applies when
a record reports read-only (`is_read_only` / `read_only`) or not writable (`is_writable` / `writable`).

Units: none here (references only). Errors: `ContractError` `INVALID_ARGUMENT` (`field: parameter`).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from eng_contract.errors import ContractError, ContractWarning, ErrorCode, WarningCode
from eng_contract.issues import ModelIssue, Severity
from eng_contract.verdicts import Subject, SubjectKind

from eng_harness.adapters.revit._parameters import ROLE_NAMES, ParameterRole, RoleMap, load_role_map

__all__ = [
    "ROLE_NAMES",
    "ParameterRole",
    "ResolvedParameter",
    "RoleMap",
    "load_role_map",
    "match_role_parameter",
    "parameter_ref_for_role",
    "resolve_parameter_ref",
    "role_subject",
    "typed_parameter_ref",
    "unmapped_role_issue",
]

_REF_KEYS = ("guid", "builtin", "name")


@dataclass(frozen=True, slots=True)
class ResolvedParameter:
    """One resolved reference: the wire ref, the language warning for a name ref, and the matched records."""

    ref: dict[str, str]
    warning: ContractWarning | None
    matched: tuple[Mapping[str, Any], ...]


def _invalid(message: str) -> ContractError:
    return ContractError(ErrorCode.INVALID_ARGUMENT, message, field="parameter", retryable=False)


def typed_parameter_ref(raw: Any) -> dict[str, str]:
    """Validate one typed parameter reference; raise `INVALID_ARGUMENT` (`field: parameter`) on any other shape."""
    if not isinstance(raw, Mapping) or set(raw) not in ({"guid"}, {"builtin"}, {"name"}):
        raise _invalid('parameter must be {"guid": ...}, {"builtin": ...} or {"name": ...}')
    key = next(iter(raw))
    value = raw[key]
    if not isinstance(value, str) or not value:
        raise _invalid(f"parameter.{key} must be a non-empty string")
    return {key: value}


def parameter_ref_for_role(role: ParameterRole) -> dict[str, str]:
    """The typed reference a role entry names: its guid when set, else its builtin, else its display name."""
    if role.guid:
        return {"guid": role.guid}
    if role.builtin:
        return {"builtin": role.builtin}
    return {"name": role.name}


def _record_key(record: Mapping[str, Any], *fields: str) -> str | None:
    for name in fields:
        value = record.get(name)
        if isinstance(value, str) and value:
            return value
    return None


def _matches(record: Mapping[str, Any], ref: Mapping[str, str]) -> bool:
    """True when one read parameter record is the parameter `ref` names (guid/builtin by any id field, name by name)."""
    kind, wanted = next(iter(ref.items()))
    if kind == "name":
        return _record_key(record, "name", "key") == wanted
    return wanted in {
        _record_key(record, "guid", "key"),
        _record_key(record, "builtin", "builtInParameter", "key"),
    }


def _is_writable(record: Mapping[str, Any]) -> bool:
    """False only when the record reports read-only or not writable; the server usually reports neither."""
    if record.get("is_read_only") is True or record.get("read_only") is True:
        return False
    return not (record.get("is_writable") is False or record.get("writable") is False)


def resolve_parameter_ref(
    ref: Mapping[str, Any],
    targets: Sequence[Sequence[Mapping[str, Any]]],
) -> ResolvedParameter:
    """Resolve `ref` for a write against the prior read (`targets`: one parameter list per target).

    Guid and builtin references resolve directly with no target check. A name reference must match
    exactly one writable parameter on each target; zero or several matches anywhere, or a read-only
    match, raises `INVALID_ARGUMENT` with `field: parameter` before any call. A resolved name
    reference carries the language-dependence warning.
    """
    typed = typed_parameter_ref(ref)
    kind, wanted = next(iter(typed.items()))
    if kind != "name":
        return ResolvedParameter(typed, None, ())
    if not targets:
        raise _invalid(f"name-based parameter reference {wanted!r} has no prior read to resolve against")
    matched: list[Mapping[str, Any]] = []
    for index, parameters in enumerate(targets):
        found = [record for record in parameters if _matches(record, typed)]
        if not found:
            raise _invalid(f"name-based parameter reference {wanted!r} matches no parameter on target {index}")
        if len(found) > 1:
            raise _invalid(
                f"name-based parameter reference {wanted!r} matches {len(found)} parameters on target {index}"
            )
        if not _is_writable(found[0]):
            raise _invalid(f"name-based parameter reference {wanted!r} is read-only on target {index}")
        matched.append(found[0])
    warning = ContractWarning(
        code=WarningCode.HOST_WARNING,
        message=(
            f"name-based parameter reference {wanted!r} depends on the Revit UI language; "
            "prefer a guid or builtin reference"
        ),
        field="parameter",
    )
    return ResolvedParameter(typed, warning, tuple(matched))


def match_role_parameter(
    role: ParameterRole,
    parameters: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """The one parameter on a target that a role names, or `None` when the role is unmapped on that target.

    A guid or builtin role matches by id fields; a name-only role matches by display name and is
    unmapped when zero or several parameters carry that name.
    """
    ref = parameter_ref_for_role(role)
    found = [record for record in parameters if _matches(record, ref)]
    if len(found) != 1:
        return None
    return found[0]


def unmapped_role_issue(family: str, role_name: str, subject: Subject) -> ModelIssue:
    """The info issue recorded when a mapped role has no matching parameter (spec 0019 §4.8)."""
    return ModelIssue(
        severity=Severity.INFO,
        code="PARAMETER_ROLE_UNMAPPED",
        subject=subject,
        message=f"role {role_name!r} of family {family!r} matched no parameter; its outputs are left out",
    )


def role_subject(family: str, role_name: str) -> Subject:
    """The model subject of one family role, for unmapped-role issues."""
    return Subject(kind=SubjectKind.MODEL, id=f"{family}.{role_name}")
