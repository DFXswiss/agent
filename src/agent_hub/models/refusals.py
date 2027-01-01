"""The one schedule of the continuations after a refusal of the model provider (ADR-4686).

A turn the provider refused (a rate limit, an overload, a server error; a refused sign-in of a subagent) is continued
by the platform. The hub decides when and how often: `WAITS` names per attempt the seconds after the refusal and the
seconds the sessions are spread over, the last one repeated; `BOUNDS` how long the platform goes on per error class;
`WORKED` how long a continued turn must have run to start the count anew; `ANSWER` and `REFUSED` how the sessions on one
access share one answer after a rate limit instead of asking one by one. The device state carries it to the runner
(`body`, `model_fallback.retry`), which continues the turns of its sessions by it (`agent_runner.model.retry`), and the
hub continues by it what no runner continues (`agent_hub.sessions.model_wake`).
"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.models.limits import DEFER, LONGEST_WAIT

WAITS = ((10, 60), (180, 180), (600, 600), (900, 900))
"""Per attempt `(after, spread)` in seconds: a refusal that passes at once costs seconds, one that lasts is asked again
every 15 to 30 minutes. The spread is as long as the wait from the second attempt on, so the sessions one refusal
stopped at the same moment never start again together."""
BOUNDS = {
    "rate_limit": LONGEST_WAIT,
    "overloaded": timedelta(days=1),
    "server_error": timedelta(days=1),
    "authentication_failed": LONGEST_WAIT,
}
"""How long the platform goes on per error class: the longest limit of a subscription; a day of an overload or a server
error, after which a person has to look at it; as long as for a limit for a refused sign-in, so a subagent and its
waiting instructions outlast the days until the person who was told signs in again. The runner starts such a turn
earlier once its gateway holds another credential (`agent_runner.model.retry`). Each class is judged by the refusals of
its own that no other class interrupts."""
LONGEST = max(BOUNDS.values())
"""How long the platform goes on after refusals of different classes together, so classes that take turns end too."""
WORKED = timedelta(seconds=900)
"""A continued turn that ran this long had the provider's answers again: the next refusal is a new one."""

ANSWER = timedelta(seconds=60)
"""How long one continuation after a rate limit is waited for before the next session on the same access starts."""
REFUSED = DEFER
"""How long a refusal on an access holds the continuations of the other sessions on it: the time a rate limit defers
the access for new placements."""


def attempts(bound: timedelta) -> int:
    """How many continuations fill `bound` with the mean of each wait. The number alone bounds no time, because a
    provider may name a longer wait for each: `body` orders the bound itself as well (`within_s`)."""
    means = [after + spread / 2 for after, spread in WAITS]
    return len(WAITS) + math.ceil((bound.total_seconds() - sum(means)) / means[-1])


def body() -> dict[str, Any]:
    """`model_fallback.retry` of the device state."""
    return {
        "waits": [{"after_s": after, "spread_s": spread} for after, spread in WAITS],
        "attempts": {error: attempts(bound) for error, bound in BOUNDS.items()},
        "within_s": {error: int(bound.total_seconds()) for error, bound in BOUNDS.items()},
        "worked_s": int(WORKED.total_seconds()),
        "pace": {"answer_s": int(ANSWER.total_seconds()), "refused_s": int(REFUSED.total_seconds())},
    }


def spread(session: UUID, at: datetime, seconds: float) -> timedelta:
    """The part of `seconds` that belongs to the session's refusal of `at`: always the same for the same refusal."""
    digest = hashlib.sha256(f"spread:{session}:{at.timestamp()}".encode()).digest()
    return timedelta(seconds=round(seconds * int.from_bytes(digest[:4]) / 2**32, 3))


def wait(session: UUID, at: datetime, attempt: int) -> timedelta:
    """The wait of the session after its refusal of `at` before the continuation number `attempt` (0 the first)."""
    after, seconds = WAITS[min(attempt, len(WAITS) - 1)]
    return timedelta(seconds=after) + spread(session, at, seconds)
