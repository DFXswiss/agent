"""Outbox item `session_release` (ADR-631 sections 3 and 6): the device's answer to the release request of a main
session (`releasing`, `cutting` or `busy`).

`device:session`: the session must run on the pushing device, else `404 not_found` / `403 forbidden` (as for
`session_wait`); an impossible device time `at` is `request_invalid`. A hub of this release lists no release request
(its device state sends no `capacity_move`), so a runner sends no such item to it; an answer that still arrives finds
no request to settle and changes nothing, as an answer the hub of ADR-631 receives after its request was over (section
3 step 5). The settlement of a request - the mark `release_requested`, the held-back prompts and operations - comes
with that hub (ADR-631 implementation step 3).
"""

from __future__ import annotations

from agent_hub.outbox.base import ItemContext, moment, session_on_device
from agent_hub.outbox.bodies import SessionReleaseBody


def handle(item: ItemContext, body: SessionReleaseBody) -> None:
    """Check the answer's device time and that the session runs on the pushing device (module docstring)."""
    moment(body.at)
    session_on_device(item, body.session_id)
