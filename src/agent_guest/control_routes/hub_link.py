"""``POST /v1/hub-link`` (03-api.md section 7.1, guest change ``GUEST-HUB-LINK``; ML-06 second part): the runner hands
the single-use code of the session VM's link to the hub; the control process signs in and reports by itself
(``agent_guest.hublink``).

The answer is ``{}`` at once: the sign-in runs beside it, and the runner reads its outcome from the hub. A code whose
``expires_at`` passed is ``400 request_invalid``. The code is never logged, journaled or written. The control
process keeps one ``HubLink`` for its whole life (``context.hub_link``), which stops with it.
"""

from __future__ import annotations

import threading

from agent_guest.control import ControlContext
from agent_guest.hublink import HubLink, parse_time
from agent_guest.routing import HttpError, Request, Response, Route, json_response

_LOCK = threading.Lock()


def linker(context: ControlContext) -> HubLink:
    """The process's one `HubLink`, made at its first code and stopped with the process. Its `helper_ok` is the
    runner's own check of the VM (`agent_runner.vm.lifecycle._ours`): not broken and assigned; the workgroup it is
    assigned to cannot change (``assign`` refuses every other assignment), so the hub's `live` stands for that check."""
    with _LOCK:
        if context.hub_link is None:
            state = context.state
            made = HubLink(lambda: not state.broken and state.assignment is not None)
            context.hub_link = made
            context.on_close(made.stop)
        found: HubLink = context.hub_link
        return found


def hub_link(context: ControlContext, request: Request) -> Response:
    data = request.data
    try:
        linker(context).take(data["code"], data["hub"], parse_time(data["expires_at"]))
    except ValueError:  # the code ended already, or a time of the contract's form that is no date
        raise HttpError("request_invalid") from None
    return json_response({})


ROUTES = [Route("POST", "/v1/hub-link", hub_link, request_schema="guest/hub-link.request.json")]
