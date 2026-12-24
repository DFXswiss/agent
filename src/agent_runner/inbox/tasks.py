"""Daemon task `inbox` (05-runner.md section 2.3): pulls every 30 s and on request - the `events` hint, a stored key
(`pull.keys_stored`), a scope the verified logs add (`pull.scopes_added`), a workgroup given during a pull - and after a
failed or blocked pull, of any caller, on the retry series (`pull.Inbox.loop`; the list is the module docstring of
`agent_runner.inbox.pull`, "The pull does not wait for a hint").

The task ends at once on a device that is not enrolled.
"""

from __future__ import annotations

from typing import Any

from agent_runner.inbox.pull import inbox_for
from agent_runner.registry import TaskSpec


async def run_inbox(context: Any) -> None:
    inbox = inbox_for(context)
    if inbox is None:
        context.log.write("runner.inbox not_enrolled\n")
        context.log.flush()
        return
    await inbox.loop(context.stopping)


TASKS = [TaskSpec("inbox", run_inbox)]
