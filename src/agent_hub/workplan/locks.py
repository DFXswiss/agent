"""The organization's lock of its sprints (ADR-906 section 4; work package WM-07): place 2c of the one lock order
`agent_hub.workitems.store.LOCK_ORDER`.

Every act that changes which tasks a sprint holds or what state a sprint has takes it before the rows of a sprint or
a task: the sprint routes (create, start, complete, archive, unarchive), the fields route for a request that names
`sprint_id` or `parent_id` (`agent_hub.workitems.store.lock_fields`; a sub-task follows its new parent's sprint), and a
board write that settles the sprints of its board (`agent_hub.boards.store`, after the configuration lock). So the
capacity of a sprint is counted as the last such act left it, one sprint per board is active, and a sprint cannot be
completed or archived between a check of the fields route and its commit. A write of any other field takes it not.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

SPRINT_LOCK = 906007
"""The first key of the advisory lock; the second is a hash of the organization's ID."""


def lock_sprints(connection: psycopg.Connection[Any], org: UUID) -> None:
    """The organization's lock of its sprints, held to the end of the transaction."""
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (SPRINT_LOCK, str(org)))
