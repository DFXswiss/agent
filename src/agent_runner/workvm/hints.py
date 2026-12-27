"""WebSocket hints of the work VM area (`<area>/hints.py:HANDLERS`; 03-api.md section 6.2). Neither carries content or
is ever trusted; a malformed one is ignored.

- `browser {session_id}` (docs/platform/spec/13-work-vm.md section 13.6): someone watches the session's platform
  browser, so the runner starts its live picture (`browser_live.LiveStreams.start`) unless it already streams it. A
  session without an open browser session on this device is ignored, and a stream ends by itself at most 10 s after the
  hub's lease ended (`409 not_watched`).
- `work.call {placement_id}` (ML-18): the session's device opened the calls stream of a work VM placed here, so this
  device joins its end (`agent_runner.workvm.calls.Calls.join`). A placement this device holds no VM for is ignored; who
  calls is proven on the stream, by the source's signature over the call key."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from agent_runner.sync.hints import at_once
from agent_runner.workvm.placed_target import existing_placed_target
from agent_runner.workvm.service import browsers_for

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


async def watch(context: Any, hint: Mapping[str, object]) -> None:
    session_id = hint.get("session_id")
    if not isinstance(session_id, str) or _UUID_RE.fullmatch(session_id) is None:
        return
    browsers = browsers_for(context)
    if browsers is not None and browsers.live is not None:
        await browsers.live.start(session_id)


@at_once
async def join_calls(context: Any, hint: Mapping[str, object]) -> None:
    """It only starts the task that joins, so it never waits behind a hint that asks a store, the hub or a guest: the
    source waits for this end no longer than the hub's time for the pairing."""
    placement = hint.get("placement_id")
    if not isinstance(placement, str) or _UUID_RE.fullmatch(placement) is None:
        return
    target = existing_placed_target(context)
    if target is not None:
        target.calls.join(placement)


HANDLERS: dict[str, Callable[..., Any]] = {"browser": watch, "work.call": join_calls}
