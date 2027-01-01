"""The session types of the second agent program a device runs only with the feature `program.sessions` (ADR-1027
section 13, ADR-544 "Both agent programs", ADR-320 section 1).

Both the first and the second program run every session type. Two of them need more of a device than the program's
runtime (`agent_hub.agents.combinations.RUNTIME_FEATURES`), which an older runner lacks:

- a **window** of the agent tool (KONZEPT E-56): a main session of a task without any prompt, which waits in its
  terminal for the person. The second program has its terminal since the guest change `CHANGE`, so the entry of such a
  session in the device state names it as `guest_change` (`FIELDS` of `agent_hub.agents.session_decisions`): the runner
  starts the session only in a VM whose guest holds the change and fails the start visibly otherwise;
- the **hosted orchestrator**: its runner opens the record of the second program of an organization of its owner.

`agent_hub.scheduler.load.with_type` therefore places such a session only on a device that announced
`agent_hub.device.features.PROGRAM_SESSIONS`; without one it waits with `combination_unavailable` (`device_runtime`)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.profiles.model import ORCHESTRATOR

Connection = psycopg.Connection[Any]
CHANGE = "SECOND-PROGRAM-TERMINAL"
"""The guest contract change that gives the second program its terminal
(`src/agent_guest/contract_changes/SECOND-PROGRAM-TERMINAL.json`)."""
WINDOW, HOSTED = "window", "hosted"
TYPES_SQL = (
    "SELECT t.id, CASE WHEN t.agent_profile->>'name' = %s THEN 'hosted' ELSE 'window' END FROM hub.task t"
    " WHERE t.id = ANY(%s::uuid[]) AND (t.agent_profile->>'name' = %s"
    " OR NOT EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = t.id AND e.kind = 'prompt'))"
)
"""The tasks of `types`: per task a probe of its primary key and one of the partial index `event_task_prompt`."""


def types(connection: Connection, tasks: Sequence[UUID | str]) -> dict[str, str]:
    """`WINDOW` or `HOSTED` of each task among `tasks` whose main sessions are of one of the two types (module
    docstring), by its ID; no entry for every other task, and no read without tasks."""
    if not tasks:
        return {}
    return {str(row[0]): str(row[1]) for row in kept.rows(connection, types_read(tasks))}


def types_read(tasks: Sequence[UUID | str]) -> kept.Read:
    """The read of `types`."""
    return kept.Read(TYPES_SQL, (ORCHESTRATOR, uuid_array(tasks), ORCHESTRATOR))
