"""Outbox item `session_release` (ADR-631 sections 3 and 6): the device's answer to the release request of a main
session (`releasing`, `cutting` or `busy`).

`device:session`: the session must run on the pushing device, else `404 not_found` / `403 forbidden` (as for
`session_wait`); an impossible device time `at` is `request_invalid`. The answer settles the session's mark
`release_requested` (`agent_hub.capacity.marks.settle`): the first answer of a request is recorded; `busy` clears an
open mark, so the held-back prompts go to the session and the task's operations are accepted again; `releasing` and
`cutting` keep the mark until the session ends. An answer without a request, or a second one, changes nothing.
"""

from __future__ import annotations

from agent_hub.capacity import marks
from agent_hub.outbox.base import ItemContext
from agent_hub.outbox.bodies import SessionReleaseBody


def handle(item: ItemContext, body: SessionReleaseBody) -> None:
    """Settle the mark of the session (module docstring)."""
    marks.settle(item, body)
