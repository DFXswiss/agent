"""Why a measurement of a subscription gave no reading (05-runner.md section 10.6, ADR-1892 section 6d).

The hub lists a subscription only once its measurement has an outcome, so a poller that got no reading says why: one
outbox item `quota {owner_id, [subscription_id, family], failure: <cause>, fetched_at}`. Only towards a hub that takes
it (`accepted`: `subscriptions.outcomes` of the desired state; an older hub would refuse the item form). A refused login
is no failure here: it keeps its own form (`unavailable: true`).

The causes: `rate_limited` (the usage endpoint's `429`), `unreachable` (no connection, a timeout), `provider_error`
(another status), `invalid_answer` (a document out of form), `no_windows` (a document without a window), `unopened` (the
record does not open on this device), `no_login` (the record holds no login).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.sessions.records import time_text

RATE_LIMITED = "rate_limited"
UNREACHABLE = "unreachable"
PROVIDER_ERROR = "provider_error"
INVALID_ANSWER = "invalid_answer"
NO_WINDOWS = "no_windows"
UNOPENED = "unopened"
NO_LOGIN = "no_login"


def accepted(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes failures and the addresses of the records this device measures (module docstring)."""
    found = None if desired is None else desired.get("subscriptions")
    return isinstance(found, Mapping) and found.get("outcomes") is True


def failure(base: Mapping[str, Any], cause: str, now: float) -> dict[str, Any]:
    """The item of a failed measurement of the record `base` names."""
    return {**base, "failure": cause, "fetched_at": time_text(now)}
