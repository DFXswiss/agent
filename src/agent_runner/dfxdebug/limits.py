"""How often and how many `dfx.debug` queries run (ADR-110 section 6; the runner's pre-check).

Every query signs in at the DFX API with the owner's Debug account and may return up to 10 000 production rows, so the
runner bounds the queries of one sign-in - the task owner's, over every session of the owner on this device, whether a
session asks through the tool `dfx_debug` or through `request_operation`: at most `MAX_RUNNING` admitted queries open
at once and at most `MAX_PER_MINUTE` admitted in the last `WINDOW_SECONDS`. The admission is the shared one of a task
owner's credential (`credentials.owner_bounds`); this module sets the bounds and words the refusals (E-05).
"""

from __future__ import annotations

from typing import Any

from agent_runner.credentials import owner_bounds

TYPE = "dfx.debug"
MAX_RUNNING = 2
MAX_PER_MINUTE = 20
WINDOW_SECONDS = owner_bounds.WINDOW_SECONDS
RUNNING = (
    f"At most {MAX_RUNNING} DFX debug queries of the task owner run at once; wait for the open ones to finish, then"
    " ask again."
)
TOO_MANY = (
    f"At most {MAX_PER_MINUTE} DFX debug queries of the task owner per minute; wait a minute, then ask again, and"
    " prefer fewer queries with count aggregates or a larger limit."
)
BOUND = owner_bounds.Bound(TYPE, MAX_RUNNING, MAX_PER_MINUTE, RUNNING, TOO_MANY)
LOCK = owner_bounds.lock(TYPE)


async def check(context: Any, operation: Any, session: Any) -> None:
    """Admit the operation, or refuse it when the owner's admitted queries already reach a bound."""
    await owner_bounds.admit(context, operation, session, BOUND)
