"""How often and how many `loki.query` queries run (ADR-440 section 5; the runner's pre-check).

Every query reads the production logs on the owner's Loki login, so the runner bounds the queries of one login - the
task owner's, over every session of the owner on this device: at most `MAX_RUNNING` admitted queries open at once and
at most `MAX_PER_MINUTE` admitted in the last `WINDOW_SECONDS`. The admission is the shared one of a task owner's
credential (`credentials.owner_bounds`, the same as `dfx.debug`'s); this module sets the bounds and words the refusals
(E-05).
"""

from __future__ import annotations

from typing import Any

from agent_runner.credentials import owner_bounds

TYPE = "loki.query"
MAX_RUNNING = 2
MAX_PER_MINUTE = 20
WINDOW_SECONDS = owner_bounds.WINDOW_SECONDS
RUNNING = (
    f"At most {MAX_RUNNING} log queries of the task owner run at once; wait for the open ones to finish, then ask"
    " again."
)
TOO_MANY = (
    f"At most {MAX_PER_MINUTE} log queries of the task owner per minute; wait a minute, then ask again, and prefer"
    " fewer queries with a narrower selector or a larger limit."
)
BOUND = owner_bounds.Bound(TYPE, MAX_RUNNING, MAX_PER_MINUTE, RUNNING, TOO_MANY)
LOCK = owner_bounds.lock(TYPE)


async def check(context: Any, operation: Any, session: Any) -> None:
    """Admit the operation, or refuse it when the owner's admitted queries already reach a bound."""
    await owner_bounds.admit(context, operation, session, BOUND)
