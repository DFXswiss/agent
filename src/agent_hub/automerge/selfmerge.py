"""The hub merges every finished pull request by itself (switch `hub_self_merge`; KONZEPT E-60, supplement of
2026-12-24; docs/pull-request-lifecycle.md, "The hub merges by itself").

While the switch is on:

- **No class is needed.** A head in no class of ADR-1276 merges once every other condition holds, exactly as under a
  person's merge order (ADR-1433): `conditions.Conditions.self_merge`, set wherever the hub reads a link's or a
  request's conditions (`agent_hub.automerge.store`, `agent_hub.mergepolicy.engine`, `agent_hub.prflow.facts`). The
  class stays in the facts and in the audit as information.
- **A finished draft leaves draft by itself.** The hub's own pass (`agent_hub.automerge.hubdecide`) also decides drafts
  and keeps the Ready it wants (`agent_hub.automerge.store`, "Ready"), so no device's report is needed for it.
- **A draft somebody works on stays a draft** (`worked_on`): the author's task reported the pull request finished only
  once no session of a task that works on it is scheduled, starts or works, and no prompt of such a task waits for its
  delivery. A new commit starts the conditions anew, since both reviews name exactly one head.
- **Review 2 follows the merge** where the organization's setting for the repository and the base says so
  (`review2_after`, `agent_hub.automerge.mergerules`; ADR-1153, amendments of 2026-12-24 and 2026-12-26): such a pull
  request merges once Review 1 is clean and the light checks are green at its head. Its clean Review 1 says that the
  work is finished, so a session that still works - it runs Review 2 - holds nothing there. The merge leaves the
  obligation of ADR-1153 decision 4 (`agent_hub.tasks.obligations`) on the task until Review 2 exists.

What holds a merge back stays as it is: a person's draft hold, the setting `off` of a link, the merge freeze, the
workgroup's switch and every condition of `conditions.CHECKS` but the class.

`bind` keeps the switch for the parts that have no switches of their own at hand, set at the hub's start
(`agent_hub.app`); `on` reads it, from memory.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import mergerules
from agent_hub.features import HUB_SELF_MERGE

Connection = psycopg.Connection[Any]
OWNING_ROLES = ("created", "adopted", "pushed", "rebased", "resolved_conflicts", "asked")
"""The roles by which a task works on a pull request, as `agent_hub.merging.requests.OWNING_ROLES` (which reaches this
module through the assessor; `tests/platform/hub/automerge/test_selfmerge.py` keeps both equal)."""

_BOUND = [False]
"""The switch `hub_self_merge` of this process (`bind`)."""


def bind(switches: Any) -> None:
    """Keep the switch `hub_self_merge` of the hub's features (`on`); at the hub's start and in tests."""
    _BOUND[0] = bool(switches.enabled(HUB_SELF_MERGE))


def on() -> bool:
    """Whether the switch `hub_self_merge` is on in this process (`bind`); no statement."""
    return _BOUND[0]


def review2_after(facts: Mapping[str, Any] | None, base: str) -> bool:
    """Whether Review 2 follows the hub's merge of a pull request into `base` (module docstring), by the setting as the
    statement that read its kept `facts` found it (`holds.FACTS`, `mergerules.FACT`): only while the switch is on, and
    never without facts."""
    return on() and mergerules.follows(facts, base)


BUSY = ("scheduling", "starting", "working")
"""The states of a task one of whose sessions waits for a device, starts or works (`agent_hub.sessions.derive`)."""
_WORKING_ON = (
    " FROM hub.core_pull_task wt JOIN hub.task t ON t.id = wt.task_id WHERE wt.repo_id = {repo}"
    " AND wt.number = {number} AND (wt.source = 'title' OR wt.role IN ("
    + ", ".join(f"'{role}'" for role in OWNING_ROLES)
    + "))"
)
"""The tasks that work on the pull request: linked by its title or in a working role, never by a read or a comment
(`agent_hub.merging.requests.OWN`)."""
WORKED_ON = "EXISTS (SELECT 1" + _WORKING_ON + " AND t.state IN (" + ", ".join(f"'{state}'" for state in BUSY) + "))"
"""A session works on the pull request (`{repo}`, `{number}`), by the pull request's own links alone
(`core_pull_task_pull`)."""
_WORKED_ON = "SELECT " + WORKED_ON.format(repo="%(repo)s", number="%(number)s")
_NEWEST_SESSIONS = (
    "SELECT s.id FROM (SELECT DISTINCT wt.task_id"
    + _WORKING_ON.format(repo="%(repo)s", number="%(number)s")
    + " AND t.state <> 'closed') w CROSS JOIN LATERAL (SELECT m.id FROM hub.session m WHERE m.task_id = w.task_id"
    " AND m.depth = 0 ORDER BY m.created_at DESC, m.id DESC LIMIT 1) s"
)
"""The newest main session of every open task that works on the pull request, which holds what of the task's prompts
is still to be delivered."""


def worked_on(connection: Connection, repo_id: UUID, number: int) -> bool:
    """Whether somebody still works on the pull request (module docstring): a session of a task that works on it is
    active, or a prompt of such a task is not delivered yet."""
    from agent_hub.sessions import prompts  # noqa: PLC0415 - the sessions area reaches this package through its imports

    pull = {"repo": repo_id, "number": number}
    busy = connection.execute(_WORKED_ON, pull).fetchone()
    if busy is None or bool(busy[0]):
        return True
    sessions = [row[0] for row in connection.execute(_NEWEST_SESSIONS, pull).fetchall()]
    return any(routed.pending for routed in prompts.routing_of(connection, sessions).values())
