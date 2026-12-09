"""Who triggered an operation or a session (ADR-083 section 2; KOR-46) - for the audit only (KONZEPT E-70, ADR-636).

`triggered_by` of `hub.operation` and `hub.session` is the person whose instruction the row follows from: for an
operation the acting user the runner stamped on the turn (`POST /v1/device/operations`; for a typed turn the attached
writer, a guess), for a main session the author of the prompt it was created for, for a child session the triggering
person of the `subagent.request` that created it - for a request of a typed turn that is the attached writer as the
runner reported it, kept on the child's row and in its `session.requested` audit row for the audit only: the child
itself takes no person from it (the runner's `acting.stamp`, `subagents.turns.passed_on`). That person decides no
right: a session acts as the agent of its task, so what it may read and use follows from the task owner and the task's
workgroup (ADR-636, which replaces the intersection of KOR-45).

`None` is returned when the turn had several authors or none, when an older runner sent no attribution, and for an
unknown ID; the audit then names no person.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]


def operation_trigger(connection: Connection, operation_id: UUID | str) -> UUID | None:
    """The one person who triggered the operation; None when there is no single known person (module docstring)."""
    row = connection.execute("SELECT triggered_by FROM hub.operation WHERE id = %s", (operation_id,)).fetchone()
    return None if row is None else row[0]


def session_trigger(connection: Connection, session_id: UUID | str) -> UUID | None:
    """The one person who triggered the session; None when there is no single known person (module docstring)."""
    row = connection.execute("SELECT triggered_by FROM hub.session WHERE id = %s", (session_id,)).fetchone()
    return None if row is None else row[0]
