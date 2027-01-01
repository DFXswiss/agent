"""Which fields of the model fallback the hub accepts, from the last desired state (`GET /v1/device/state`;
KOR-50, ADR-081 sections 5 and 6).

`api(desired, version)`: the hub accepts the fields of ADR-081 (`model_fallback.api >= version`):
`wait_until`/`dfx_choice` of `session_transition` and the session failure reason
`model_quota_exhausted` (1), the cause `github_quota` of `session_wait` (3, `operations.pipeline`). An older hub has no
`model_fallback`; the runner then sends none of them (the hub would refuse them).

`child_login(desired)`: the hub's schedule of the continuations of a subagent's turn a refused login ended
(`model_fallback.child_login`, contracts/changes/CHILD-LOGIN-RETRY.md, ADR-820 section 4), carried out by `model.retry`
towards a hub that sends no `retry` (`continuations`).

`logs_read(desired, task_id)`: the hub's mark that the task has read production logs (`logs_read` of an entry of the
task, ADR-775 section 3) - read by the runner's check of an order outside the permitted provider families
(`model.ordered.outside`: DFX access), never for a choice.

`continuations(desired)`: the hub's schedule of the continuations after a refusal of the model provider
(`model_fallback.retry`, ADR-4686), carried out by `model.retry`.

Nothing else is read here any more (KONZEPT E-73, ADR-818 section 10): the owner's access preference, the fallback
settings and the task's consent of a session's entry, and the stand-ins for a session the hub does not list yet,
decided the access on this device. The hub decides it now and sends the result as the session's access order
(`model.orders`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

CONTINUATIONS_API = 6
"""`model_fallback.api` of a hub that sends the schedule `retry` (`continuations`)."""


def api(desired: Mapping[str, Any] | None, version: int = 1) -> bool:
    found = None if desired is None else desired.get("model_fallback")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= version


@dataclass(frozen=True)
class Continuations:
    """The hub's schedule of the continuations after a refusal of the model provider (`continuations`)."""

    waits: tuple[tuple[float, float], ...]
    """Per attempt the seconds after the refusal and the seconds the sessions are spread over; the last one repeats."""
    attempts: Mapping[str, int]
    """The error class of the refused turn -> how many continuations it gets."""
    worked: float
    """A continuation whose turn ran at least this many seconds starts the count anew."""
    answer: float
    """How long one continuation on an access is waited for before the next one on the same access starts."""
    refused: float
    """How long a refusal on an access holds the continuations of the other sessions on it."""
    within: Mapping[str, float] = field(default_factory=dict)
    """The error class -> how many seconds after the first of its refusals the platform goes on; the largest one bounds
    the refusals of all classes together. Empty from a hub that bounds them by their number alone."""


def _seconds(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise ValueError("seconds")
    return float(value)


def continuations(desired: Mapping[str, Any] | None) -> Continuations | None:
    """`model_fallback.retry` of the desired state (ADR-4686); None from a hub before it and for a malformed one, the
    schedule this device had before then holds."""
    if not api(desired, CONTINUATIONS_API):
        return None
    try:
        found = (desired or {})["model_fallback"]["retry"]
        waits = tuple((_seconds(step["after_s"]), _seconds(step["spread_s"])) for step in found["waits"])
        attempts = {str(name): int(_seconds(count)) for name, count in found["attempts"].items()}
        worked = _seconds(found["worked_s"])
        answer, refused = _seconds(found["pace"]["answer_s"]), _seconds(found["pace"]["refused_s"])
        within = {str(name): _seconds(bound) for name, bound in found.get("within_s", {}).items()}
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return Continuations(waits, attempts, worked, answer, refused, within) if waits else None


CHILD_LOGIN_WAITS = 9
CHILD_LOGIN_WAIT_S = 3600
"""The contract's bounds of `child_login.backoff_s` (`contracts/api/device-state.response.json`)."""


def child_login(desired: Mapping[str, Any] | None) -> tuple[float, ...]:
    """The seconds before each continuation of a subagent's turn a refused login ended, as the hub orders them; their
    number is the number of continuations. Empty without the field (an older hub, no device state yet) and for a value
    the contract does not allow: this device has no schedule of its own and continues no such turn."""
    found = None if desired is None else desired.get("model_fallback")
    given = found.get("child_login") if isinstance(found, Mapping) else None
    waits = given.get("backoff_s") if isinstance(given, Mapping) else None
    if not isinstance(waits, list) or not 1 <= len(waits) <= CHILD_LOGIN_WAITS:
        return ()
    if not all(isinstance(s, int) and not isinstance(s, bool) and 0 <= s <= CHILD_LOGIN_WAIT_S for s in waits):
        return ()
    return tuple(float(seconds) for seconds in waits)


def logs_read(desired: Mapping[str, Any] | None, task_id: str) -> bool:
    """The hub marks the task as one that has read production logs (`logs_read` true on an entry of `sessions` of the
    task, ADR-775 section 3): the hub derives it from its record of the log queries, which survives the task's close,
    the runner's wipe of a closed task and a move to another device. Any entry of the task counts, so a session the hub
    does not list yet follows its siblings."""
    listed = None if desired is None else desired.get("sessions")
    return any(
        isinstance(item, Mapping) and item.get("task_id") == task_id and item.get("logs_read") is True
        for item in (listed if isinstance(listed, list) else [])
    )
