"""The full current state of a session after the hub refused one of its transitions (HOT-44).

A `session_transition` the hub refuses (`rejected`, for example `request_invalid` when its state machine does not
allow the step) leaves the hub with a state the session no longer has: the web shows a wrong state and the task looks
stuck. The runner therefore reports the session's **full current state** once more, as a `session_transition` with
`resync: true` behind the items already written. The hub takes it from every state that has not begun to end
(`agent_hub.sessions.derive.resync_step`), so a refused transition never leaves the hub's state wrong for good.

`body(...)` builds that item from the local row (`runner.session`), in the caller's transaction:

- a refused body that names null for one of `RESET_FIELDS` and still names the session's current state, a final one
  included: the same body without those fields and with no `resync` added. A hub rolled back to one that does not take
  null refuses such a transition as a whole, also a queued `stopped` or `failed`, which nothing else would report
  again, and before the next device state says so (`RESETS`): what the hub said last does not count here;
- otherwise nothing for an unknown session, for a refused item that already was such a report (no loop: the hub refused
  the full state itself, for example because it ends the session; one refused with a null is sent once more without
  it), and for a session that has ended here (`stopped`, `failed`): its final transition is in the outbox already and
  the hub takes it from every state that has not ended;
- the refused body itself with `resync` when it still names the session's current state (its reason, wait and model
  fields stay as reported); otherwise the current state with the device time now and no reason;
- null for the model and the agent version only to a hub that takes it (`RESETS`), as in every other transition
  (`sessions.records.transition_body`), and never in answer to a refused null. So a refusal is answered at most once
  with a null and the answers end.

Several refusals of one session in a push give one report (`Pusher` keeps the sessions of the push).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

SESSION_TRANSITION = "session_transition"
FINAL = frozenset({"stopped", "failed"})
RESETS = "transition_resets"
"""The field of the device state with which a hub says (`true`) that null for one of `RESET_FIELDS` of a
`session_transition` means "none any more"; a field left out always means "unchanged". A hub that does not send it
refuses such a transition (`request_invalid`), so the runner leaves the fields out for it."""
RESET_FIELDS = ("agent_version", "model_id")


def time_text(seconds: float) -> str:
    """`2026-11-21T12:00:00.000Z` (contracts `time`) of a Unix time."""
    value = datetime.fromtimestamp(seconds, UTC)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def without_nulls(found: Mapping[str, Any]) -> dict[str, Any]:
    """The body of a `session_transition` without the `RESET_FIELDS` that are null, as every hub takes it."""
    return {name: value for name, value in found.items() if value is not None or name not in RESET_FIELDS}


async def body(
    conn: AsyncConnection[Any], refused: Mapping[str, Any], wall: float, resets: bool = False
) -> dict[str, Any] | None:
    """The `session_transition` body that follows the refused one, None when there is nothing to report (module
    docstring). `resets`: the hub said last that it takes null for `RESET_FIELDS` (`RESETS`)."""
    session_id = refused.get("session_id")
    plain = without_nulls(refused)
    null = len(plain) < len(refused)
    if not isinstance(session_id, str) or (refused.get("resync") is True and not null):
        return None
    cur = await conn.execute(
        "SELECT state, vm_id, model_access, model_id, claude_session_id IS NOT NULL FROM runner.session WHERE id = %s",
        (session_id,),
    )
    row = await cur.fetchone()
    if row is not None and null and refused.get("state") == row[0]:
        return plain
    if row is None or row[0] in FINAL:
        return None
    state, vm_id, model_access, model_id, has_claude = row
    if refused.get("state") == state:
        found = dict(refused)
    else:
        found = {"session_id": session_id, "state": state, "reason": None, "at": time_text(wall)}
        if model_access is not None:
            found |= {"model_access": model_access, "model_id": model_id}
        if has_claude:
            found["claude_session_id_present"] = True
        if "agent_version" in refused:
            found["agent_version"] = refused["agent_version"]
    if null or not resets:
        found = without_nulls(found)
    if vm_id is not None:
        found["vm_id"] = vm_id
    found["resync"] = True
    return found
