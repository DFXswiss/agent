"""The claim of a start outside the permitted model access (ADR-775 section 3, LOKI-02).

While the hub sends `outside_claims` in the desired state (it may place sessions of one task on several devices and
holds a login at the log store), the device asks the hub before a session starts or resumes on an access outside the
permitted one (an ordered DFX access, `model.ordered.outside`): `POST /v1/device/loki/claim` with the session and the
position of the device's outbox at that moment (`sync.outbox.head`), so the hub holds the claim until it has applied
a transition of the session the device wrote after it - an older report that reaches the hub later does not count.
The hub grants
it under the lock of the log query's admission, or refuses it because the task read production logs - a query on
another device this device has not heard of yet. Without `outside_claims` nothing is asked (`NOT_NEEDED`): with one
device per task this device's own mark of a query closes the window.

`claim` answers `GRANTED`, `READ` (the task read production logs: the order is refused, `access_refused` `logs_read`)
or `UNANSWERED` (no hub, a transport error or a refusal of the hub): nothing leaves the permitted access on a guess,
and the start or resume is tried again (`model.access.ClaimUnanswered`, `sessions.start`, `prompts.resume`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.orgs.db import session as store_session
from agent_runner.sync import outbox
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/loki/claim"
NOT_NEEDED = "not_needed"
GRANTED = "granted"
READ = "read"
UNANSWERED = "unanswered"


def needed(desired: Mapping[str, Any] | None) -> bool:
    """The hub asks for claims (`outside_claims` in the desired state, module docstring)."""
    return isinstance(desired, Mapping) and isinstance(desired.get("outside_claims"), Mapping)


async def claim(context: Any, desired: Mapping[str, Any] | None, session_id: str) -> str:
    """The hub's answer to the claim of a start or resume of `session_id` outside the permitted access (module
    docstring)."""
    if not needed(desired):
        return NOT_NEEDED
    sync = None if context is None else runtime(context)
    if sync is None:
        return UNANSWERED
    async with store_session(context.pool) as conn:
        position = await outbox.head(conn)
    try:
        answer = await sync.client.request("POST", TARGET, {"session_id": session_id, "position": position})
    except (HubTransportError, HubRefusal):
        return UNANSWERED
    granted = answer.get("granted") if isinstance(answer, Mapping) else None
    if granted is True:
        return GRANTED
    return READ if granted is False else UNANSWERED
