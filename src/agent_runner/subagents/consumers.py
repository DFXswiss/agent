"""Inbox consumer of the subagent area (ADR-039; ADR-631 section 7): children on another device than their parent.

The inbox checked E1-E5 (the author device assigned to the workgroup at `lh`) and decrypted the event. The consumer
keeps, as received with the author's verified signing key (`remote.keep`): the `operation.params` of every
`subagent.request` and `subagent.instruct` (a child the hub places here takes its instructions from them), and the
`session.output` events and the `session.status` turn marks of a remote child of this device (its result, and the marks
with which the child's device names the instruction each turn began with, the start mark `remote.mark_accepted`, and
the instruction whose turn it ended, the end mark `remote.mark_ended`). A hook of the child ends no turn here.
Everything else of these kinds is left to the other consumers.
"""

from __future__ import annotations

from agent_runner.inbox.dispatch import Consumer
from agent_runner.subagents import remote

CONSUMERS = [
    Consumer("subagents.remote", frozenset({"operation.params", *remote.EVENT_KINDS}), remote.keep),
]
