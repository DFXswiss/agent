"""Control action ``purge`` (ADR-735; ``POST /v1/sessions/{id}/control {"action": "purge"}``, routed by
``control_routes/sessions.py``).

The runner wipes a closed task from its device and asks the guest to remove what is left of each ended session of the
task at once (``SessionManager.purge``: directories, harness file, meta file, user - the removal of the ADR-539
cleanup, without waiting for its grace time). ``409 state_conflict`` for a session that has not ended, ``503
unavailable`` when its user could not be removed (the runner asks again). The module has no routes.
"""

from __future__ import annotations

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.routing import HttpError, Route


def purge(context: ControlContext, session_id: str) -> None:
    if not sessions.manager(context).purge(session_id):
        raise HttpError("unavailable")


CONTROL_ACTIONS = {"purge": purge}
ROUTES: list[Route] = []
