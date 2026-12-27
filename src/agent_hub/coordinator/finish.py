"""What holds a finished pull request (ADR-3371): why the hub does not take it out of draft, or does not merge it.

The hub itself makes a finished pull request Ready and merges it (`agent_hub.automerge.hubdecide`,
`agent_hub.prflow.ready`, the merge executor). The coordinator's step `done` waits for that. `hold_of` names what keeps
the hub from it, by the functions auto-merge decides with (`agent_hub.automerge.conditions.holding` on the facts of
`agent_hub.prflow.facts`), so the coordinator never waits for something the hub does not do:

- a hold a session can remove (`conditions.SESSION_ENDS`): the machine orders exactly that job;
- a hold only a person ends (`machine.PERSON_HOLDS`): the author is no admin, a release or another base the hub does not
  merge into, a fork, a protected path, a person's draft hold, missing approvals; also a link of the pull request a
  person set `off` (`SET_OFF`), and a workgroup without a merge account or a hub that hands no merge to its executor
  (`NO_ACCOUNT`);
- an earlier pull request of the line `Merge order` that is still open (`machine.EARLIER_OPEN`);
- None: nothing holds it, or only something the hub waits for itself, so its next step is due.

It reads the hub's own records only, in the background job `coordinator.sweep`, and nothing at GitHub.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import MISSING, fields
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import conditions, orders, selfmerge
from agent_hub.merging import policy
from agent_hub.merging.requests import off_at

from . import machine

SET_OFF, NO_ACCOUNT = "set_off", "no_merge_account"
_KEYS = frozenset({"head_key", "facts_key", "named_checks", "criteria"})
"""The facts `hubfacts.facts_of` adds itself."""
_NEEDED = frozenset(item.name for item in fields(conditions.Facts) if item.default is MISSING) - _KEYS
"""The kept facts a decision needs; a row without one of them decides nothing."""
_READ = ("head_release", "migration_files", "wording", "merge_methods")
"""The kept facts whose condition fails closed while a build did not read them: a merge waits then, but nobody holds it,
so a row without one of them decides nothing here either."""
_LINKS = 10
"""The newest task links of the pull request whose merge order counts (`hubdecide.ROWS_PER_PULL`)."""
_SET = (
    "SELECT " + off_at("o", "p.repo_id", "p.number") + ","
    " EXISTS (SELECT 1 FROM hub.auto_merge_release w JOIN hub.credential c ON c.id = w.identity_id"
    " JOIN hub.github_enablement e ON e.identity_id = c.id AND e.wg_id = w.wg_id WHERE w.wg_id = t.wg_id AND w.enabled"
    " AND c.kind = 'github' AND c.owner_kind = 'org' AND c.owner_id = p.org_id),"
    " EXISTS (SELECT 1 FROM (SELECT ct.id FROM hub.core_pull_task ct WHERE ct.repo_id = p.repo_id"
    f" AND ct.number = p.number ORDER BY ct.at DESC LIMIT {_LINKS}) ct JOIN hub.pr_involvement i ON i.id = ct.id"
    " JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " JOIN hub.task lt ON lt.id = l.task_id WHERE "
    + orders.COVERING.format(link="l", task="lt")
    + " IS NOT NULL) FROM hub.core_pull p, hub.task t WHERE p.repo_id = %s AND p.number = %s AND t.id = %s"
)
"""Whether a person set a link of the pull request `off`, whether the task's workgroup has a merge account
(`automerge.store.Link.blocker`) and whether a person's merge order covers it."""


def hold_of(
    connection: psycopg.Connection[Any],
    task_id: UUID,
    repo_id: UUID,
    number: int,
    base: str,
    *,
    kept: Mapping[str, Any],
) -> tuple[bool, str | None]:
    """`(True, what holds the pull request)` (module docstring), or `(False, None)` while the hub has no usable facts of
    its head; `kept` the facts of the head the coordinator read."""
    from agent_hub.prflow.facts import FactsAssessor  # noqa: PLC0415 - the flow reads the coordinator's light checks

    whole = kept.keys() >= _NEEDED and all(kept.get(name) is not None for name in _READ)
    usable = FactsAssessor().read(connection, repo_id, number, base) if whole else None
    row = None if usable is None else connection.execute(_SET, (repo_id, number, task_id)).fetchone()
    if usable is None or row is None:
        return False, None
    off, account, ordered = row
    given = conditions.Conditions(merge_order=ordered, self_merge=selfmerge.on(), review2_after=usable.after)
    hold = conditions.holding(usable.facts, given, usable.now)
    if hold in conditions.SESSION_ENDS:
        return True, hold
    if off or not (account and policy.hands_over()):
        return True, SET_OFF if off else NO_ACCOUNT
    if hold == "draft_hold" and usable.facts.draft_hold != "held":
        return True, None  # the reader has not read who set the draft yet
    return True, hold if hold in machine.PERSON_HOLDS or hold == machine.EARLIER_OPEN else None
