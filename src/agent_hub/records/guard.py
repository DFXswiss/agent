"""The one rule by which a review record counts at the head the hub keeps (ADR-4405).

A review record gets its place at a head in two ways: the verdict names the head the hub keeps
(`agent_hub.operations.review_records`), or it was given before the hub kept that head and the hub takes the head later
(`agent_hub.records.unseen`). Both ask `refused` here, with what the pull request's row says at that moment, so a
record the verdict of the same moment would not get stored never counts by the second way either:

1. the task that gives it may give one: a core pull request is linked to it (`not_reviewer`); outside the core
   repositories the row belongs to it or an admin of the organization owns it now (`giver`, `other_task`);
2. the head adds something to its base, as far as the hub knows (`no_change_yet`);
3. no review record of the run counts at the head already (`review_recorded`).

`core` and `outside` read the three for the two kinds of pull requests, each by a key or one bounded index range.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, LiteralString, Protocol
from uuid import UUID

from agent_hub.automerge import admins
from agent_hub.pulls.unchanged import NO_CHANGE_YET, known
from agent_hub.records import store

LINKED: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.repo_id = p.repo_id AND ct.number = p.number"
    " AND ct.task_id = %(task)s)"
)
"""Whether the task has a link of the core pull request `p`, in any role (`core_pull_task_pull`)."""
PULL: LiteralString = (
    "SELECT p.head_sha, " + LINKED + ", " + known("p") + " FROM hub.core_pull p"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.org_id = %(org)s"
)
"""The kept head of a core pull request, whether the task has a link of it (key `core_pull_repo_id_number_key`, then the
links of the pull request by `core_pull_task_pull`) and, last, whether the head adds nothing to its base, by the
reader's count or the kept facts (`agent_hub.pulls.unchanged.known`)."""


def refused(*, giver: str | None, unchanged: bool, recorded: Callable[[], bool]) -> str | None:
    """The reason a review record does not count at a head (module docstring, in this order), None when it does.
    `giver`: the reason its task may give none; `recorded` is asked last and only when nothing else refuses."""
    if giver is not None:
        return giver
    if unchanged:
        return NO_CHANGE_YET
    return "review_recorded" if recorded() else None


def core(connection: Any, pull: Sequence[Any], repo: UUID, number: int, *, head: str, run: int | None) -> str | None:
    """`refused` for a core pull request, whose row `pull` is as `PULL` reads it (the head first, then the link, the
    change last). What the row knows of its own head says nothing about another `head`. A record of a kind without runs
    (`run` None) is never recorded already."""
    return refused(
        giver=None if pull[1] else "not_reviewer",
        unchanged=pull[0] == head and bool(pull[-1]),
        recorded=lambda: run is not None and store.review_recorded(connection, repo, number, head, run) is not None,
    )


class OutsidePull(Protocol):
    """What the rule reads of the row of a pull request outside the core repositories (`outside.Held`)."""

    @property
    def id(self) -> UUID: ...

    @property
    def task(self) -> UUID: ...

    def no_change(self, head: str) -> bool: ...


@dataclass(frozen=True)
class Giver:
    """Whether a task may give the review record of a pull request outside the core repositories (`giver`)."""

    refused: str | None
    admin: UUID | None = None
    """The admin of the organization who owns the task, when the pull request belongs to another one."""


def giver(connection: Any, pull: OutsidePull, *, org: UUID, task: UUID | None) -> Giver:
    """The task of the row gives its record, and a task an admin of the organization owns now (`admins.OWNER`)."""
    if pull.task == task:
        return Giver(None)
    row = connection.execute(admins.OWNER, (task, org)).fetchone()
    return Giver("other_task") if row is None else Giver(None, row[0])


def outside(connection: Any, pull: OutsidePull, given: Giver, head: str, run: int) -> str | None:
    """`refused` for a pull request outside the core repositories: a head the hub's newest read found without a changed
    file is one also while the row keeps another head."""
    return refused(
        giver=given.refused,
        unchanged=pull.no_change(head),
        recorded=lambda: store.review_recorded_outside(connection, pull.id, head, run) is not None,
    )
