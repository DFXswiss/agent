"""`subagent.finished` ping (RUN-11 extension point `<area>/subagent_finished.py:NOTIFY`, 05-runner.md section 13):
the parent session learns content-free that a turn of a child session, or the child, ended (`ref` = child session ID;
ADR-088 section 1); the result is read with `get_subagent_result`. Sent through `send.send_ping`, stored with
`FinishedPing.wake` (false for the end of a child whose VM moved: it never wakes); an idle main session is woken for it
(`wake.expect`, 05-runner.md section 9). An end the hub listed before this device handled it has its ping already
(`same_end.told`)."""

from __future__ import annotations

from typing import Any

from agent_runner.pings import same_end, wake
from agent_runner.pings.send import send_ping
from agent_runner.subagents.extensions import FinishedPing


async def notify(context: Any, ping: FinishedPing) -> None:
    if await same_end.told(context, ping):
        return
    parent, child = ping.parent_session_id, ping.child_session_id
    await send_ping(parent, ping.kind, None, child, ping.ping_id, context=context, wake=ping.wake)
    await wake.expect(context, parent, ping.ping_id, ping.kind, child)


NOTIFY = notify
