"""The api.sock op of the tool ``get_reference`` (``reference.py``, ADR-2944).

* op ``reference.reader {session_id}`` -> ``{depth, profile: object | null, switches: [string]}`` - what the start
  request of the session says about who reads the rules; the API process filters the reference with it. Nothing is
  written: the answer is text of the image, so there is no journal record and no audit row.

An unknown session answers ``not_found``, malformed arguments ``request_invalid``.
"""

from __future__ import annotations

from typing import Any

from agent_guest import sessions
from agent_guest.control import ControlContext
from agent_guest.state import StateError


def reader(context: ControlContext, args: dict[str, Any]) -> dict[str, Any]:
    session_id = args.get("session_id")
    if set(args) != {"session_id"} or not isinstance(session_id, str):
        raise StateError("request_invalid")
    manager = sessions.manager(context)
    depth = manager.depth(session_id)
    if depth is None:
        raise StateError("not_found")
    return {
        "depth": depth,
        "profile": manager.profile(session_id),
        "switches": sorted(manager.rule_switches(session_id)),
    }


API_OPS = {"reference.reader": reader}
