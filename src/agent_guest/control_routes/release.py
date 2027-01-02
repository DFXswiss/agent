"""Control action ``release`` (ADR-5806 step 4, guest change SUBAGENT-FINAL-ARCHIVE; ``POST /v1/sessions/{id}/control
{"action": "release"}``, routed by ``control_routes/sessions.py``).

A subagent started with ``final_archive`` keeps its directories after its end until the runner took its final export
(``SessionManager.saved``). The runner then seals that export on the host, or it takes none and records why, and tells
the guest with this action that nothing on the guest is needed of the session any more
(``SessionManager.release``): the next run of the cleanup job removes its directories, harness file, meta file and user
without the grace time of an export. Its rows in the journal database stay, as after every removal by the cleanup.
``409 state_conflict`` for a session that has not ended or is no subagent, ``404 not_found`` for one the guest does not
know; a session released or removed before answers ``{}`` again. Without the action an ended subagent leaves by the
rules of a main session: ``SAVED_GRACE_SECONDS`` after its export (under disk pressure ``PRESSURE_SETTLE_SECONDS``),
``RETENTION_SECONDS`` after its end in any case. The guest decides nothing here: the end was ordered by the hub or the
parent, and the release is the runner's report that it carried the end's archive out. The module has no routes.
"""

from __future__ import annotations

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.routing import Route


def release(context: ControlContext, session_id: str) -> None:
    sessions.manager(context).release(session_id)


CONTROL_ACTIONS = {"release": release}
ROUTES: list[Route] = []
