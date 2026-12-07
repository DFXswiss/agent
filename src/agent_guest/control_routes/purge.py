"""Control action ``purge`` (ADR-735; ``POST /v1/sessions/{id}/control {"action": "purge"}``, routed by
``control_routes/sessions.py``).

The runner wipes a closed task from its device and asks the guest to remove what is left of each ended session of the
task at once (``SessionManager.purge``: directories, harness file, meta file, user - the removal of the ADR-539
cleanup, without waiting for its grace time - and the session's rows in the journal database). ``409 state_conflict``
for a session that has not ended, ``404 not_found`` for one the guest does not know (also once purged), ``503
unavailable`` with ``detail.cause`` ``journal_unacked`` (the runner has not acknowledged every journal record of the
session yet: nothing was removed) or ``user_left`` (its user could not be removed): the runner asks again. The draft
pull-request cache of the session's task (``draftpr.settled``) is dropped with it. The module has no routes.
"""

from __future__ import annotations

from agent_guest import draftpr, sessions
from agent_guest.control import ControlContext
from agent_guest.routing import HttpError, Route


def purge(context: ControlContext, session_id: str) -> None:
    manager = sessions.manager(context)
    task_id = manager.task_id(session_id)
    left = manager.purge(session_id)
    if left is not None:
        raise HttpError("unavailable", cause=left)
    if task_id is not None:
        found = draftpr.settled(context)
        found.difference_update([pair for pair in list(found) if pair[0] == task_id])


CONTROL_ACTIONS = {"purge": purge}
ROUTES: list[Route] = []
