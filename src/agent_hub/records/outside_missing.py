"""The open pull requests outside the core repositories a task created and the hub keeps no row of
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories").

A device names the head of a created pull request only when its task pushed, rebased or created the branch through the
platform (`agent_runner.contexts.involvement.head_of`), and a runner before that rule named none for a branch that was
only created. Such a pull request had a link with its name (`hub.pr_link_pull`) and no row of `hub.pull_record_pull`, so
the hub neither read it nor took its reviews into account. This module gives it the row in the background: the reader
calls `fill` after its own reads (`agent_hub.pulls.reader`), with the same client and the same budget
(`outside_read.BUDGET`), and it reads at most one such pull request per pass.

**When.** The registration is the event: after its commit it makes the next pass look (`outside_created.tell`), so the
row follows within seconds. The look every `LOOK_SECONDS` is only the safety net, for example for a read GitHub refused.

**Which pull request.** The row carries the task of the creation, and with it the proof that the pull request comes from
an admin (`agent_hub.automerge.admins.OUTSIDE`). A repository's name and a number do not prove that GitHub's pull
request is the one the task created: another repository may have the name by now and a pull request of that number. So a
row is made only with proof, and none without it:

- the registration named GitHub's ID of the created pull request (`hub.pull_record_created`), and GitHub's answer names
  the same one (`_proven`). GitHub gives an ID once, so the one of a reused name or of another actor has another;
- the repository still has the name the registration is of: GitHub answers for a renamed or transferred one under its
  new name, which the answer tells;
- the hub knows of no other repository that took the name since the creation (`hub.covered_repo.name_taken_at`).

Only a creation counts that the device named itself (`source` `device`, role `created`) within `SINCE`, in a repository
the installation reaches and the organization does not list. GitHub's answer names the head, and only an open pull
request gets the row: with the workgroup, the task, the time and the operation of its creation (`outside.note`), exactly
as the registration would have written it, so every later registration still wins. The next pass of the reader then
reads it as any other row. Nothing else is written, and no row that exists is changed.

Statement: `MISSING`, once per event and at most once in `LOOK_SECONDS` without one; `outside.NOTE` under the audit lock
for a row that is made.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.audit.chain import wait_audit_lock
from agent_hub.db.pool import transaction
from agent_hub.records import outside, outside_created, outside_hold, outside_read

LOG = logging.getLogger("agent_hub.records")
LOOK_SECONDS = 600.0
"""How often the hub looks for such pull requests without an event: the safety net (module docstring, "When")."""
SINCE = timedelta(days=30)
"""How old the creation of such a pull request may be."""
LIMIT = 100
"""The most pull requests one look finds (`MISSING`), the newest first."""
DONE_MAX = 4096
"""The memory bound of `Missing.done`: at the bound it is emptied, which costs only reads again."""
MISSING: LiteralString = (
    "SELECT n.repo, n.number, i.wg_id, i.task_id, i.id, i.at, c.pull_id FROM hub.pr_involvement i"
    " JOIN hub.pull_record_created c ON c.operation_id = i.id"
    " JOIN hub.pr_link_pull n ON n.wg_id = i.wg_id AND n.epoch = i.epoch AND n.tag = i.tag AND n.org_id = c.org_id"
    " WHERE i.role = 'created' AND i.created_at > %(since)s AND n.org_id = %(org)s AND n.source = 'device'"
    " AND COALESCE(n.state, 'open') = 'open'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = n.org_id AND r.full_name = n.repo"
    " AND r.unlisted_at IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.covered_repo o WHERE o.org_id = n.org_id AND o.full_name = n.repo"
    " AND o.name_taken_at >= i.at)"
    " AND NOT EXISTS (SELECT 1 FROM hub.pull_record_pull p WHERE p.org_id = n.org_id AND p.repo = n.repo"
    " AND p.number = n.number) ORDER BY i.created_at DESC, i.id DESC LIMIT %(limit)s"
)
"""The created pull requests of one organization without a row and with GitHub's ID of the creation, the newest first:
one range of `pr_involvement_created`, each ID and each name by its primary key, each repository by
`core_repo_listed_name` and `covered_repo_name`, and each row by `pull_record_pull_key`."""
QUERY = outside_read.query(repository=" nameWithOwner", pull=" fullDatabaseId")
"""`outside_read.QUERY` with the repository's present name and GitHub's ID of the pull request (`_proven`)."""


class Missing:
    """What this process knows of such pull requests, from memory."""

    def __init__(self) -> None:
        self.looked: datetime | None = None
        self.waiting: deque[Any] = deque()
        """The rows of the last look that were not read yet."""
        self.done: set[UUID] = set()
        """The creations GitHub answered for, by their operation, so a closed pull request is not read again at each
        look; not by name and number, which two creations may share."""

    def look(self, context: Any, scope: Any, now: datetime) -> None:
        """Ask `MISSING` after an event (`outside_created.DUE`) or once `LOOK_SECONDS` passed, and keep the rows the
        installation reaches. A look that fails is made again by the next pass."""
        recent = self.looked is not None and now - self.looked < timedelta(seconds=LOOK_SECONDS)
        if not outside_created.DUE.take() and recent:
            return
        self.looked = None
        params = {"org": UUID(str(scope.org_id)), "since": now - SINCE, "limit": LIMIT + len(self.done)}
        with transaction(context.pool) as connection:
            rows = connection.execute(MISSING, params).fetchall()
        self.looked = now
        self.waiting = deque(row for row in rows if row[4] not in self.done and scope.reaches(str(row[0])))


STATE = Missing()
"""The state of this process (`fill`; tests make their own)."""


def _proven(data: Any, repo: str, pull_id: int) -> bool:
    """Whether GitHub's answer names the pull request with the ID `pull_id`, in the repository that has the name `repo`
    now (module docstring, "Which pull request"); false for an answer that does not tell."""
    repository = data.get("repository") if isinstance(data, Mapping) else None
    pull = repository.get("pullRequest") if isinstance(repository, Mapping) else None
    if not isinstance(repository, Mapping) or not isinstance(pull, Mapping):
        return False
    name = repository.get("nameWithOwner")
    return isinstance(name, str) and name.lower() == repo and pull.get("fullDatabaseId") == str(pull_id)


async def fill(
    context: Any, client: Any, scope: Any, state: Missing = STATE, budget: outside_read.Budget = outside_read.BUDGET
) -> int:
    """Read the next pull request without a row and give it one while it is open and proven to be the one the task
    created (module docstring); the number of rows made. Nothing under the conditions of `outside_read.read_due`. A rate
    limit ends the pass as there, and the pull request stays the next one."""
    if client is None or scope is None or not outside_read.acting_in(context) or not scope.known:
        return 0
    now = context.clock()
    state.look(context, scope, now)
    if not state.waiting or budget.room(now) == 0:
        return 0
    repo, number, wg, task, operation, at, pull_id = state.waiting[0]
    budget.spend(now)
    data = await outside_read.ask(client, scope, str(repo), int(number), QUERY)
    state.waiting.popleft()
    if not isinstance(data, Mapping):
        return 0  # GitHub did not answer for it: the next look finds it again
    found, facts = outside_read.facts_of(data, str(repo), int(number))
    if len(state.done) >= DONE_MAX:
        state.done.clear()
    state.done.add(operation)
    if not _proven(data, str(repo), int(pull_id)):
        LOG.warning("records.outside_missing repo=%s number=%d is not the created pull request", repo, number)
        return 0
    if found != "open" or facts is None:
        return 0
    with outside_hold.announced(context.pool) as connection:
        wait_audit_lock(connection)  # before the row, as in a registration (`outside.note`)
        made = outside.note(
            connection,
            org=UUID(str(scope.org_id)),
            wg=wg,
            task=task,
            pull=(str(repo), int(number)),
            head=str(facts["head_sha"]),
            at=at,
            now=now,
            by=operation,
        )
    return int(made)
