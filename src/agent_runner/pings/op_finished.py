"""`operation.finished` ping (RUN-07 extension point `<area>/op_finished.py:NOTIFY`, 05-runner.md section 12 step 7):
an operation became final after its MCP call had already returned `pending`; the session learns it content-free
(`ref` = operation ID) and reads the result with `get_operation`. The ping ID is stable per operation
(`send.stable_ping_id`), so a repeated notification is the same ping. Sent through `send.send_ping`; an idle main
session is woken for it (`wake.expect`, 05-runner.md section 9), except for an operation of the class `ask`
(`wake.ASK`)."""

from __future__ import annotations

from typing import Any

from agent_runner.operations.records import Operation
from agent_runner.pings import wake
from agent_runner.pings.send import send_ping, stable_ping_id

KIND = "operation.finished"


async def notify(context: Any, operation: Operation) -> None:
    ping_id = stable_ping_id(KIND, operation.id)
    await send_ping(operation.session_id, KIND, None, operation.id, ping_id, context=context)
    if operation.type not in wake.ASK:
        await wake.expect(context, operation.session_id, ping_id, KIND, operation.id)


NOTIFY = notify
