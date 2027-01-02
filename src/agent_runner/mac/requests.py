"""Device request `mac.restore` (`<area>/requests.py:HANDLERS`; ADR-325 section 6b): the emergency path as a platform
operation of the controller - a person asks the device that controls a box for its DFU restore.

Only the users in `MAC_OPERATORS` of this device may (anyone else: `failed` `forbidden`, log line
`runner.mac restore_refused`), and only for a box of this device's stock that no task holds. Body `{box}` (the box's
name). Answer `{step: "done", box, state, problem}` once the restore is handed to the erase pass (state `erasing`, or
`failed` with the reason when it could not start); the progress shows in `agent-runner mac list` and the device's
capacity counters. A box that is unknown, held or not cabled for DFU is `failed` `upstream_error`; a hub that gives no
answer to the question before the restore (ADR-4880) is `failed` `upstream_unreachable`, and nothing is erased.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from agent_runner.errors import RunnerError
from agent_runner.mac.service import macs_for
from agent_runner.requests.service import UNREACHABLE, RequestClosed

KIND = "mac.restore"
_BOX_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def _line(flow: Any, text: str) -> None:
    flow.context.log.write(f"runner.mac {text} request_id={flow.id}\n")
    flow.context.log.flush()


async def _fail(flow: Any, code: str) -> None:
    _line(flow, f"restore_failed code={code}")
    await flow.respond({"step": "failed", "code": code}, final=True)


async def restore(flow: Any) -> None:
    if flow.user not in flow.context.config.mac_operators:
        _line(flow, "restore_refused")
        await flow.respond({"step": "failed", "code": "forbidden"}, final=True)
        return
    name = flow.body.get("box")
    if set(flow.body) != {"box"} or not isinstance(name, str) or _BOX_RE.fullmatch(name) is None:
        await _fail(flow, "upstream_error")
        return
    macs = macs_for(flow.context)
    if macs is None:
        await _fail(flow, "upstream_error")
        return
    try:
        await flow.confirm()  # the restore erases the box: not for a request whose agent was revoked since (ADR-4880)
    except RequestClosed as closed:
        if closed.code != UNREACHABLE:
            raise  # the hub serves the request no more and takes no answer to it
        await _fail(flow, "upstream_unreachable")
        return
    try:
        box = await macs.restore(name)
    except RunnerError:
        await _fail(flow, "upstream_error")
        return
    _line(flow, f"restore_started box={name}")
    await flow.respond({"step": "done", "box": box.name, "state": box.state, "problem": box.problem}, final=True)


HANDLERS: dict[str, Callable[..., Any]] = {KIND: restore}
