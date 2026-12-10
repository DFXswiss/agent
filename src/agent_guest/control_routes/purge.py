"""Control action ``purge`` (ADR-776; ``POST /v1/sessions/{id}/control {"action": "purge"}``, routed by
``control_routes/sessions.py``).

The runner wipes a closed task from its device and asks the guest to remove what is left of each ended session of the
task at once (``SessionManager.purge``: directories, harness file, meta file, user - the removal of the ADR-539
cleanup, without waiting for its grace time - and the session's rows in the journal database). ``409 state_conflict``
for a session that has not ended, ``404 not_found`` for one the guest does not know (also once purged), ``503
unavailable`` with ``detail.cause`` ``journal_unacked`` (the runner has not acknowledged every journal record of the
session yet: nothing was removed), ``user_left`` (its user could not be removed) or ``key_left`` (the kernel keeps
the folder key of the session's directory or staging, ADR-776 section 4): the runner asks again. The draft
pull-request state and cache of the session's task (``draftpr.settled``) are dropped with it: the task the
runner names (``task_id`` of the request), else the one of the session's meta file. The module has no routes.
"""

from __future__ import annotations

from agent_guest import draftpr, sessions
from agent_guest.control import ControlContext
from agent_guest.routing import HttpError, Route


def purge(context: ControlContext, session_id: str, task_id: str | None = None) -> None:
    """``task_id``: the task the runner names (the session's meta file that names it may be gone); else the one the
    meta file names."""
    manager = sessions.manager(context)
    task_id = task_id or manager.task_id(session_id)
    left = manager.purge(session_id, task_id)
    if left is not None:
        raise HttpError("unavailable", cause=left)
    if task_id is not None:
        found = draftpr.settled(context)
        found.difference_update([pair for pair in list(found) if pair[0] == task_id])


CONTROL_ACTIONS = {"purge": purge}
ROUTES: list[Route] = []
