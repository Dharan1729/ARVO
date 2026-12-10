"""Alert lifecycle state machine (docs/04 §4.10, PRD J3 / FR-R1).

The table below is the single source of truth: the API enforces it and exposes it at
``GET /alerts/lifecycle`` so the UI never hard-codes transitions.
"""
from __future__ import annotations

from dataclasses import dataclass

# Operational desk roles that triage and route alerts.
_DESK = ("MONITORING_OFFICER", "GIS_ANALYST")


@dataclass(frozen=True)
class Rule:
    to: str
    roles: tuple[str, ...]          # ADMIN is always allowed in addition
    requires_reason: bool = False
    label: str = ""


TRANSITIONS: dict[str, tuple[Rule, ...]] = {
    "NEW": (
        Rule("TRIAGED", _DESK, label="Desk triage"),
        Rule("MERGED", _DESK, label="Merge as duplicate"),
    ),
    "TRIAGED": (
        Rule("DISMISSED", _DESK + ("REVIEWER",), requires_reason=True, label="Dismiss (reason)"),
        Rule("NEEDS_HIRES", _DESK, label="Request high-res imagery"),
        Rule("ASSIGNED_FIELD", _DESK, label="Assign field verification"),
        Rule("MERGED", _DESK, label="Merge as duplicate"),
    ),
    "NEEDS_HIRES": (
        Rule("TRIAGED", _DESK, label="Hi-res evidence attached"),
        Rule("MERGED", _DESK, label="Merge as duplicate"),
    ),
    "ASSIGNED_FIELD": (
        Rule("FIELD_VERIFIED", ("FIELD_INSPECTOR", "MONITORING_OFFICER"), label="Field visit done"),
    ),
    "FIELD_VERIFIED": (
        Rule("NO_ENCROACHMENT", ("REVIEWER",), label="No encroachment"),
        Rule("AUTHORISED_WORK", ("REVIEWER",), label="Authorised work"),
        Rule("SUSPECTED_ENCROACHMENT", ("REVIEWER",), label="Suspected encroachment"),
    ),
    "SUSPECTED_ENCROACHMENT": (
        Rule("REFERRED", ("REVIEWER", "MONITORING_OFFICER"), label="Refer to authority"),
    ),
    "REFERRED": (
        Rule("ACTION_RECORDED", ("REVIEWER", "MONITORING_OFFICER"), label="Record action taken"),
    ),
    "ACTION_RECORDED": (Rule("CLOSED", ("REVIEWER",), label="Close case"),),
    "NO_ENCROACHMENT": (Rule("CLOSED", ("REVIEWER",), label="Close case"),),
    "AUTHORISED_WORK": (Rule("CLOSED", ("REVIEWER",), label="Close case"),),
    "DISMISSED": (Rule("CLOSED", ("REVIEWER", "MONITORING_OFFICER"), label="Close"),),
    "CLOSED": (Rule("REOPENED", _DESK, requires_reason=False, label="Reopen (new change at same location)"),),
    "REOPENED": (
        Rule("TRIAGED", _DESK, label="Desk triage"),
        Rule("MERGED", _DESK, label="Merge as duplicate"),
    ),
    "MERGED": (),
}

DISMISS_REASONS = ("CLOUD_SHADOW", "MISREGISTRATION", "SEASONAL_WATER", "AGRI_CYCLE", "AUTHORISED_WORK",
                   "BOUNDARY_ERROR", "PRE_EXISTING", "OTHER")

# Statuses after which the alert no longer needs action (used for "open alert" counts & ageing).
RESOLVED = ("DISMISSED", "MERGED", "CLOSED", "NO_ENCROACHMENT", "AUTHORISED_WORK")
ALL_STATUSES = tuple(TRANSITIONS.keys())
SEVERITY_ORDER = ("HIGH", "MEDIUM", "LOW", "INFO")


def find_rule(from_status: str, to_status: str) -> Rule | None:
    return next((r for r in TRANSITIONS.get(from_status, ()) if r.to == to_status), None)


def allowed_for(from_status: str, roles: list[str]) -> list[Rule]:
    admin = "ADMIN" in roles
    return [r for r in TRANSITIONS.get(from_status, ()) if admin or set(r.roles) & set(roles)]


def as_table() -> dict:
    return {
        "transitions": {s: [{"to": r.to, "roles": ["ADMIN", *r.roles], "requires_reason": r.requires_reason,
                             "label": r.label} for r in rules] for s, rules in TRANSITIONS.items()},
        "dismiss_reasons": list(DISMISS_REASONS),
        "resolved_statuses": list(RESOLVED),
        "severity_order": list(SEVERITY_ORDER),
    }
