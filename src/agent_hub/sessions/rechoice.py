"""The hub chooses the agent program of a task again that found no model access (ADR-1027 section 5, amendment of
2026-12-29).

A task that names no combination gets the program the hub chooses among the accesses of both programs
(`agent_hub.agents.choice`). While nobody has an access nothing is there to choose from, and the task gets the first
program. A login of either program continues it all the same (`agent_hub.sessions.model_kinds.CHOSEN_AGAIN`), and
`choose_again` makes the choice anew before the next main session of the task is created: by the hub after a login
(`agent_hub.sessions.retry.start`), by the platform's own attempt (`agent_hub.sessions.recovery.start`) and by a
person's follow-up (`agent_hub.tasks.service.add_prompt`).

- It is the choice of a new task of the owner at that moment: the same rules, among the accesses there are now.
- It holds only for a task whose program the hub chose (`by_hub`), that never worked and that has a main session which
  failed for want of an access. The trigger `task_combination_fixed` refuses every other change of a combination. What a
  person, an admin or a named model decided stays, and so does the program of a task with a conversation.
- It asks nothing about which access the hub had chosen the program for: an own subscription of the first program alone
  leaves no key (`hub.task_combination.access_key`), one of the second does, so a rule by the key would treat them
  differently.
- The role model the hub stored for the program (`hub.task.model_by_role`, ADR-1012 section 4) is chosen again with it;
  a task with a model a person chose keeps both.
- An owner who prefers DFX access is left with the combination there is: no login of theirs serves the task then.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from agent_hub.agents import choice, combinations, session_types
from agent_hub.agents.combinations import Combination
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT, TASK_HANDLING
from agent_hub.handling import settings as handling_settings
from agent_hub.profiles.model import ORCHESTRATOR
from agent_hub.scheduler import settings
from agent_hub.sessions import model_kinds
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
OPEN_SQL = (
    "SELECT h.handling, h.model_id, h.analysis IS NOT NULL OR COALESCE(h.agent_profile->>'name', '') = %s,"
    " (SELECT u.model_access FROM hub.user_settings u WHERE u.user_id = h.owner_id),"
    " c.agent_program, c.provider_family, c.access_kind, c.access_key"
    " FROM hub.task h JOIN hub.task_combination c ON c.task_id = h.id WHERE h.id = %s AND "
    + model_kinds.CHOSEN_AGAIN
    + " AND EXISTS (SELECT 1 FROM hub.session f WHERE f.task_id = h.id AND f.depth = 0 AND f.state = 'failed'"
    " AND f.state_reason = ANY(%s))"
)
"""The task when the hub chooses its program again (module docstring), else no row: its handling and model, whether it
gets no role model (an analysis, a hosted orchestrator), its owner's access preference and its combination."""
STORE_SQL = (
    "UPDATE hub.task_combination SET agent_program = %s, provider_family = %s, access_kind = %s, access_key = %s"
    " WHERE task_id = %s"
)


def choose_again(connection: Connection, task: TaskRow, now: datetime) -> None:
    """Choose the combination and the role model of the locked task again when they are open (module docstring), before
    the next main session is created and placed; a task for which the hub chooses the same writes nothing."""
    known = settings.access()
    if known is None or not known.features.enabled(MULTI_AGENT):
        return
    row = connection.execute(OPEN_SQL, (ORCHESTRATOR, task.id, list(model_kinds.REASONS))).fetchone()
    if row is None or not model_kinds.of_both(row[3]):
        return
    handling, model, special = row[:3]
    asked = choice.Asked(
        task.owner_id,
        task.org_id,
        task.wg_id,
        known.root_key,
        now,
        admin_on=known.features.enabled(ADMIN_PRIVATE_ACCESSES),
        window=session_types.types(connection, [task.id]).get(str(task.id)) == session_types.WINDOW,
        handling=None if special else handling,
    )
    found = choice.decide(connection, asked, combinations.FULL_PROGRAMS)
    chosen = (found.program, found.family, found.kind, found.access)
    if chosen != tuple(row[4:]):
        connection.execute(STORE_SQL, (*chosen, task.id))
    role = None if special else _role_model(connection, task, handling, found, known)
    if role != model:
        connection.execute(
            "UPDATE hub.task SET model_id = %s, model_by_role = %s WHERE id = %s", (role, role is not None, task.id)
        )


def _role_model(
    connection: Connection, task: TaskRow, handling: str, pinned: Combination, known: settings.AccessSettings
) -> str | None:
    """The role model of the task's handling where `pinned` allows it, as a new task gets it
    (`agent_hub.handling.task.start_model`)."""
    if not known.features.enabled(TASK_HANDLING):
        return None
    return handling_settings.fits(
        known.catalog, pinned, handling_settings.role_model(connection, task.org_id, handling)
    )
