"""The section `pings` of `GET /v1/device/state` (03-api.md section 6.1, ADR-027 section 4): the undelivered
`session_ping` rows of the sessions that run on the device and have not ended, as
`{ping_id, session_id, kind, level, ref, created_at}` (`agent_hub.notifications.pings.listed`). Every kind and every
session has its share of a full page; the wakes the hub gave up and the pings of sessions that hold their prompts get
the room that is left, and the last part of a full page goes through all that wait, so none is hidden for good while
nobody acknowledges the page (`pings.undelivered_read`). The runner delivers each to its session and reports
`ping.delivered` through the outbox, which marks the row delivered.

The page is read once per request, ahead of the providers. Only when it leaves pings out and its turn changes, at most
about once per `pings.TURN_SECONDS`, the hub stores the turn after the read (`StateRequest.after`)."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from typing import Any

from agent_hub.db import kept
from agent_hub.device.state import Section, StateRequest
from agent_hub.notifications.pings import keep_turn, listed, next_turn, undelivered_read


def provide(request: StateRequest) -> Mapping[str, Any]:
    """The field `pings` for the device of `request`."""
    rows = kept.rows(request.connection, undelivered_read(request.device_id, request.now))
    turn = next_turn(rows, request.now)
    if turn is not None:
        request.after.append(partial(keep_turn, device_id=request.device_id, turn=turn))
    return {"pings": listed(rows)}


SECTION = Section(fields=("pings",), provide=provide, ahead=lambda r: (undelivered_read(r.device_id, r.now),))
