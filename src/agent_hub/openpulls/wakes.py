"""Whether a wake of the guard helps, what it names, and how often it is given (ADR-1517 section 10).

**The next step** (`known`). The hub already works out who acts next on every open pull request and stores it every few
seconds (`hub.core_pull_shown`, `agent_hub.coordinator.nextstore`). The guard reads that row by its key instead of
deciding again, and only where it still describes the pull request: the time of the newest change it was worked out from
is the one the pull request has now. Without such a row nothing is known, and the guard orders as it did before, with
the general text.

**Who has it** (`holder`): `PERSON` when only a person can take it - the merge of a release into `main`, the merge of a
head no rule lets the hub merge - and `RUNS` while something runs for the pull request or the hub leads it: its checks,
GitHub's merge state, a merge in the queue, an operation or a review. A session can do nothing about the first, and is
not disturbed for the second; the guard counts a run that has not ended for `store.REPEAT_AFTER` as lost.

**Its name** (`step`): one word of `STEPS`, the first open fact in the order the work has. The order keeps it
(`hub.core_pull_order.next_step`), the notice says it in words (`agent_hub.notices.pull.NEXT`).

**Whose** (`own`). All of this holds only for pull requests the platform's own logins opened (`OWN_AUTHORS`). One of any
other author keeps the rules it had: a notice or start every `store.REPEAT_AFTER`, with the general text and no limit.

**How often** (`given`). A state is the open step of a pull request since the task last did something about it: since
the newest input of a person to the task, or since the task last moved the head, whichever is later. A head somebody
else moved starts no new state while the same step is open. The guard gives `MAX_WAKES` wakes per state and then records
the order `limit` once, with the step nobody took. While that is the newest order of the pull request, the attention
record of the idle task is `blocked/pulls_unfinished` (`limited`, `agent_hub.attention.store`), so a person sees it.

This module imports nothing of the guard, since the attention record reads `limited`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.pulls.unchanged import unchanged

Connection = psycopg.Connection[Any]
MAX_WAKES = 2
"""The wakes of one state (module docstring), as many as the supervision's (`agent_hub.supervision.rules.MAX_WAKES`)."""
OWN_AUTHORS = frozenset({"taprootfreakai", "dfx-agent[bot]"})
"""The logins, in lower case, under which the platform's sessions and its app open pull requests (`own`)."""
LIMIT = "limit"
"""The kind of the order that records that the wakes of a state are used up."""
MOVES = ("created", "pushed", "resolved_conflicts", "rebased")
"""The roles of a task's link that move the head (`agent_hub.supervision.facts.HEAD_ROLES`; a test keeps both equal)."""
PERSON, RUNS = "person", "runs"
NO_CHANGE, MERGE = "no_change", "merge"
_OPEN_FACTS = (
    "superseded",
    "conflict",
    "checks_red",
    "review1_defects",
    "review2_defects",
    "review1_missing",
    "review2_missing",
    "checks_none",
    "checks_running",
    "merge_state",
    "draft",
    "release",
)
"""The facts of `agent_hub.pulls.shown.BLOCKERS` in the order in which they are worked on."""
STEPS = (NO_CHANGE, *_OPEN_FACTS, MERGE)
"""Every word of `hub.core_pull_order.next_step`: a head without a change, the first open fact, or the merge itself."""
_RUNNING = ("running", "ordered", "waiting")
"""The kinds of the field `work` behind which something runs (`agent_hub.coordinator.nextstep.KINDS`)."""


@dataclass(frozen=True)
class Known:
    """The stored next step of an open pull request (module docstring)."""

    actor: str
    """Who acts next (`agent_hub.pulls.shown.NEXT`)."""
    kind: str
    """The kind of its field `work`."""
    blockers: Sequence[str] = ()
    unchanged: bool = False
    """The head adds nothing to its base."""


_KNOWN = (
    "SELECT s.next, s.work ->> 'kind', s.blockers, " + unchanged("p") + " FROM hub.core_pull_shown s"
    " JOIN hub.core_pull p ON p.id = s.pull_id"
    " WHERE s.pull_id = %s AND s.changed_at = coalesce(p.changed_at, p.read_at)"
)


def known(connection: Connection, pull_id: UUID) -> Known | None:
    """The stored next step of the pull request, None without one of its present state (by two primary keys)."""
    row = connection.execute(_KNOWN, (pull_id,)).fetchone()
    return None if row is None else Known(str(row[0]), str(row[1]), tuple(row[2]), bool(row[3]))


def own(author: str | None) -> bool:
    """Whether the rules of this module hold for a pull request of `author` (`hub.core_pull.author`)."""
    return author is not None and author.lower() in OWN_AUTHORS


def holder(found: Known | None) -> str | None:
    """Who has the next step instead of a session of the task (module docstring), None when a session has it."""
    if found is None:
        return None
    if found.actor == PERSON or found.kind == "owner":
        return PERSON
    return RUNS if found.kind in _RUNNING else None


def step(found: Known | None) -> str | None:
    """The word of the next step (`STEPS`), None when nothing is known."""
    if found is None:
        return None
    if found.unchanged and "superseded" not in found.blockers:
        return NO_CHANGE
    return next((fact for fact in _OPEN_FACTS if fact in found.blockers), MERGE)


_MOVED_BY = ", ".join(f"'{role}'" for role in MOVES)
_GIVEN = (
    "SELECT count(*) FILTER (WHERE o.kind <> 'limit' AND o.next_step IS NOT DISTINCT FROM %(step)s::text),"
    " (array_agg(o.kind ORDER BY o.ordered_at DESC, o.id DESC))[1] = 'limit' FROM hub.core_pull_order o"
    " WHERE o.repo_id = %(repo)s AND o.number = %(number)s AND o.task_id = %(task)s"
    " AND o.kind IN ('notice', 'start', 'limit') AND o.ordered_at > COALESCE(GREATEST({person},"
    " (SELECT max(m.at) FROM hub.core_pull_task m WHERE m.repo_id = %(repo)s AND m.number = %(number)s"
    f" AND m.task_id = %(task)s AND m.role IN ({_MOVED_BY}))), '-infinity'::timestamptz)"
)
"""By the index `core_pull_order_head` on repository and number, and `core_pull_task_pull` for the links."""


def given(connection: Connection, repo_id: UUID, number: int, task_id: UUID, word: str | None) -> tuple[int, bool]:
    """`(wakes, limited)`: the wakes the task got for the open step `word` in the present state, and whether the newest
    order of that state is the `limit` (module docstring)."""
    from agent_hub.attention.store import person_input  # noqa: PLC0415 - the attention record reads this module

    named = {"repo": repo_id, "number": number, "task": task_id, "step": word}
    row = connection.execute(_GIVEN.format(person=person_input("%(task)s")), named).fetchone()
    return (0, False) if row is None else (int(row[0]), row[1] is True)


def limited(task: str, person: str) -> str:
    """The SQL condition that the guard gave up waking the task `task` (an SQL expression) for one of its open pull
    requests and nothing happened since: the order `limit` is the newest one of the pull request, later than the newest
    input of a person `person` (`agent_hub.attention.store.person_input`), and the task did not move the head after it.
    It asks for one row in the order of the partial index `core_pull_order_limit`, so it reads the task's own rows only
    (as the other lookups of the attention record do)."""
    return (
        "(SELECT true FROM hub.core_pull_order l JOIN hub.core_pull lp ON lp.repo_id = l.repo_id"
        f" AND lp.number = l.number AND lp.state = 'open' WHERE l.task_id = {task} AND l.kind = 'limit'"
        f" AND l.ordered_at > COALESCE({person}, '-infinity'::timestamptz)"
        " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_order n WHERE n.repo_id = l.repo_id AND n.number = l.number"
        " AND n.task_id = l.task_id AND n.kind IN ('notice', 'start', 'limit') AND n.ordered_at > l.ordered_at)"
        " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_task lt WHERE lt.repo_id = l.repo_id AND lt.number = l.number"
        f" AND lt.task_id = l.task_id AND lt.role IN ({_MOVED_BY}) AND lt.at > l.ordered_at)"
        " ORDER BY l.ordered_at DESC LIMIT 1) IS NOT NULL"
    )
