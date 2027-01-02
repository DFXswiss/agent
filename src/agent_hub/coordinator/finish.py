"""What holds a finished pull request (ADR-3371): why the hub does not take it out of draft, or does not merge it.

The hub itself makes a finished pull request Ready and merges it (`agent_hub.automerge.hubdecide`,
`agent_hub.prflow.ready`, the merge executor). The coordinator's step `done` waits for that. `hold_of` names what keeps
the hub from it, by the functions auto-merge decides with (`agent_hub.automerge.conditions.holding` on the facts of
`agent_hub.prflow.facts`), so the coordinator never waits for something the hub does not do:

- a hold a session can remove (`conditions.SESSION_ENDS`): the machine orders exactly that job;
- a hold only a person ends (`machine.PERSON_HOLDS`): the author is no admin, a release or another base the hub does not
  merge into, a fork, a protected path, a person's draft hold, missing approvals, a check a link names that did not
  pass; also a link of the pull request a person set `off` (`SET_OFF`), and a workgroup without a merge account or a
  hub that hands no merge to its executor (`NO_ACCOUNT`); and before the merge what auto-merge waits for when every
  condition holds: the organization's merge freeze (`FROZEN`), merge constraints of the workgroup the executor cannot
  pass (`UNJUDGED`) and an organization its writer cannot write for (`NO_EXECUTOR`);
- an earlier pull request of the line `Merge order` that is still open (`machine.EARLIER_OPEN`), and the quiet time of
  a link (`machine.QUIET_TIME`): both end by themselves, and the hub's own time starts then. Only a ring of open pull
  requests that name each other never does (`in_ring`): its newest one the hub leads gets the job to correct its text
  (`machine.MERGE_RING`), also when a person holds its merge, and the others go on waiting; one that may never reach
  `done`, where that job comes, is passed over;
- a link of exactly this head whose merge the hub stopped after refusals (`machine.MERGE_STOPPED`), while no other link
  is left to merge it: a session's job, with the reason of the merge executor. A person's cancel of the last request,
  also a first one, is that person's decision (`SET_OFF`). A merge request that waits, runs or just ended is no hold,
  but the machine counts it (`merging_of`, `machine.Facts.merging`);
- a head that changes no file against its base (`machine.NO_CHANGE_YET`): only the session's next push ends it;
- None: nothing holds it, or only something the hub waits for itself (`_judged`), so its next step is due.

It reads the hub's own records only, in the background job `coordinator.sweep`, and nothing at GitHub.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import MISSING, fields, replace
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

import psycopg

from agent_hub.automerge import conditions, holds, hubfacts, orders, selfmerge
from agent_hub.automerge.rules.paths import RULES_NONE
from agent_hub.mergepolicy import constraints
from agent_hub.merging import conditions as merge_conditions
from agent_hub.merging import policy
from agent_hub.merging.requests import OPEN_LINK, off_at, settings_of
from agent_hub.pulls.unchanged import known

from . import machine, store

SET_OFF, NO_ACCOUNT = "set_off", "no_merge_account"
FROZEN, UNJUDGED, NO_EXECUTOR = "frozen", "constraints_unjudged", "executor_unavailable"
_BY_ITSELF = (machine.EARLIER_OPEN, machine.NO_CHANGE_YET, machine.QUIET_TIME)
"""The holds neither a person nor a job ends."""
_BY_GITHUB = ("guard", "not_mergeable")
"""What GitHub also reports while only an approval is missing: the hold behind them is looked for as well."""
CHANGES_BY, CHANGES_UNREAD = "changes_by", "changes_unread"
"""The kept facts of a build that say which reviews request changes, by GitHub's ID, and that it could not read them
(ADR-3371, amended); a build without either names neither."""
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
    + " IS NOT NULL), t.wg_id, p.org_id,"
    " EXISTS (SELECT 1 FROM hub.merge_freeze z WHERE z.org_id = p.org_id AND z.frozen),"
    " (SELECT COALESCE(jsonb_agg(q.conditions), '[]'::jsonb) FROM "
    + settings_of("p.repo_id", "p.number")
    + " q WHERE q.setting <> 'off'),"
    " COALESCE((SELECT g.github_approvals FROM hub.wg_merge_constraints g WHERE g.wg_id = t.wg_id), 0)"
    " FROM hub.core_pull p, hub.task t WHERE p.repo_id = %s AND p.number = %s AND t.id = %s"
)
"""Whether a person set a link of the pull request `off`, whether the task's workgroup has a merge account
(`automerge.store.Link.blocker`), whether a person's merge order covers it, the workgroup and the organization, whether
its merges are frozen (`merging.freeze.frozen`), the conditions of every link of the pull request
(`merging.requests.settings_of`) and the approvals the workgroup's merge constraints ask for."""
_CHECKS = (
    "SELECT c.kind, c.name, c.status, c.conclusion FROM hub.core_pull p LEFT JOIN hub.core_pull_facts f"
    " ON f.repo_id = p.repo_id AND f.number = p.number JOIN hub.core_check c ON c.repo_id = p.repo_id"
    " AND c.head_sha IN (p.head_sha, f.merge_sha) AND c.kind IN ('check_run', 'status')"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""The checks of the head and of its merge commit (`hubfacts.kept_many`), read only when a link names checks
(`_named`)."""
_STATES: LiteralString = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task st JOIN hub.pr_involvement si ON si.id = st.id"
    " JOIN hub.auto_merge_state s ON s.wg_id = si.wg_id AND s.epoch = si.epoch AND s.tag = si.tag"
    " WHERE st.repo_id = p.repo_id AND st.number = p.number AND "
)
"""A link of the pull request has a state of auto-merge that the rest of the condition names."""
_MERGING = (
    "SELECT m.state, m.reason, m.at, m.origin IN ('owner', 'coordinator') OR "
    + _STATES
    + "s.state = 'waiting' AND s.facts_key IS NOT NULL AND textcat('auto-', s.ordered::text) = m.idempotency_key), "
    + _STATES
    + "s.state = 'stopped' AND s.head_sha = p.head_sha), EXISTS (SELECT 1 FROM "
    + OPEN_LINK.format(repo="p.repo_id", number="p.number")
    + ") FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN LATERAL (SELECT q.state, q.reason, q.head_sha, q.origin, q.idempotency_key,"
    " COALESCE(q.ended_at, q.created_at) AS at FROM hub.merge_request q WHERE q.org_id = p.org_id"
    " AND q.repo = lower(r.full_name) AND q.number = p.number"
    " ORDER BY q.created_at DESC, q.id DESC LIMIT 1) m ON m.head_sha = p.head_sha"
    " WHERE p.repo_id = %s AND p.number = %s"
)
"""The newest merge request of the pull request where it is of its present head, the first row of `merge_request_newest`
- its state, its reason and when it ended -, whether its cancel would be a person's, whether the hub stopped the merge
of a link at this head and whether a link is left that auto-merge would take (`OPEN_LINK`). A cancel by a person counts
against the head as a refusal, whose facts the link keeps (`automerge.store._against_head`), or is of a request no
link's state names (`requests.OWNER`, `requests.COORDINATOR`), which only a person cancels: the hub stops those of
auto-merge alone (`automerge.store._stopped`). After the hub's own stop the link keeps no facts and is ordered
again."""
RING_MAX = 200
"""The most pull requests one page of `_NAMED_BY` starts at, and the most it reads from there on; `_named_by` reads on
until it has all of them."""
_NAMED_BY = (
    "WITH RECURSIVE named(number) AS (SELECT s.number FROM hub.core_pull s WHERE s.repo_id = %(repo)s"
    " AND s.number = ANY(%(start)s::integer[]) AND s.state = 'open' UNION SELECT e.number FROM named d"
    " JOIN hub.core_pull_facts f ON f.repo_id = %(repo)s AND f.number = d.number"
    " CROSS JOIN LATERAL jsonb_array_elements_text(" + holds.NAMED + ") n"
    " JOIN hub.core_pull e ON e.repo_id = f.repo_id AND e.number = n::integer AND e.state = 'open')"
    " SELECT d.number, ARRAY(SELECT n::integer FROM jsonb_array_elements_text("
    + holds.NAMED
    + ") n), "
    + store.led("%(repo)s", "d.number")
    + ", NOT ("
    + known("p")
    + " OR coalesce(f.facts ->> 'fork' = 'true', false))"
    + " FROM (SELECT s.number FROM hub.core_pull s WHERE s.repo_id = %(repo)s AND s.number = ANY(%(start)s::integer[])"
    f" AND s.state = 'open' UNION (SELECT number FROM named LIMIT {RING_MAX})) d"
    " JOIN hub.core_pull p ON p.repo_id = %(repo)s AND p.number = d.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
)
"""One page of the open pull requests of `start`, those their texts name as earlier ones, those these name, and so on,
each once: every open one of `start`, and at most `RING_MAX` found from there. Of each its number, the numbers its own
text names (at most `holds.NUMBERS_MAX`), whether the hub leads it, and whether nothing may keep its steps from `done`
for ever: a head without a change gets no job (`unchanged.known`), and a fork's waits for light checks the hub does not
start (`machine.FORK_HEAD`). By the unique keys `(repo_id, number)`."""


class Held(NamedTuple):
    """The answer of `hold_of`: whether the hub could read it, what holds the pull request, and whether that hold keeps
    a draft from the hub's own Ready but not from the one its session requests (`_asks`)."""

    read: bool
    hold: str | None = None
    session_ready: bool = False


def _judged(found: conditions.Facts, kept: Mapping[str, Any]) -> conditions.Facts:
    """The facts a hold is named by. Migrations nobody judged yet - no status, a pending one, or one the build could not
    read - are no defect of the branch, and reviews the build could not read are no request for changes, so neither is a
    hold: the hub waits for them itself. So it does for changed files it does not know (`conditions.FILES_UNREAD`): it
    reads them again, and what stays unread ends in the job `not_merged`. The merge still waits for all of them
    (`conditions.CHECKS`)."""
    if found.migrations != "failure" or kept.get(hubfacts.MIGRATIONS_UNREAD) is True:
        found = replace(found, migrations="success")
    if not conditions.files_known(found):
        found = replace(found, rules_files=RULES_NONE, protected=False)
    return replace(found, changes_requested=False) if kept.get(CHANGES_UNREAD) is True else found


def unfit(kept: Mapping[str, Any]) -> bool:
    """The migrations of the head do not fit the tip of its base (`machine.Facts.unfit`), as `_judged` reads them: one
    the build could not read or nobody judged yet is no defect of the branch."""
    return kept.get("migrations") == "failure" and kept.get(hubfacts.MIGRATIONS_UNREAD) is not True


def requests_of(kept: Mapping[str, Any]) -> tuple[int, ...] | None:
    """The requests for changes that stand (`machine.Facts.requests`), None when the build could not read them."""
    if kept.get(CHANGES_UNREAD) is True:
        return None
    if kept.get("changes_requested") is not True:
        return ()
    return tuple(int(one) for one in kept.get(CHANGES_BY) or (machine.UNNAMED,))


def _named(
    connection: psycopg.Connection[Any], repo_id: UUID, number: int, names: tuple[str, ...], kept: Mapping[str, Any]
) -> str:
    """The state of the checks the links name (`hubfacts.named_checks`, by the `kept` facts of the head); one that runs
    holds nothing."""
    if not names:
        return "none"
    rows = connection.execute(_CHECKS, (repo_id, number)).fetchall()
    state = hubfacts.named_checks(names, hubfacts.Kept(repo_id, number, "", dict(kept), True, tuple(rows)))
    return "success" if state == "pending" else state


def hold_of(
    connection: psycopg.Connection[Any],
    task_id: UUID,
    repo_id: UUID,
    number: int,
    base: str,
    *,
    kept: Mapping[str, Any],
) -> Held:
    """What holds the pull request (module docstring), unread while the hub has no usable facts of its head; `kept` the
    facts of the head the coordinator read."""
    from agent_hub.prflow.facts import FactsAssessor  # noqa: PLC0415 - the flow reads the coordinator's light checks

    whole = kept.keys() >= _NEEDED and all(kept.get(name) is not None for name in _READ)
    usable = FactsAssessor().read(connection, repo_id, number, base) if whole else None
    row = None if usable is None else connection.execute(_SET, (repo_id, number, task_id)).fetchone()
    if usable is None or row is None:
        return Held(read=False)
    off, account, ordered, wg, org, frozen, stored, approvals = row
    asked = merge_conditions.strictest(stored)
    given = replace(
        asked,
        github_approvals=max(asked.github_approvals, approvals),
        merge_order=ordered,
        self_merge=selfmerge.on(),
        review2_after=usable.after,
    )
    named = _named(connection, repo_id, number, given.checks, usable.kept)
    facts = replace(_judged(usable.facts, usable.kept), named_checks=named)
    hold = conditions.holding(facts, given, usable.now)
    if hold in _BY_GITHUB:
        hold = conditions.holding(replace(facts, guard="success", mergeable=True), given, usable.now)
    text_first = hold in conditions.SESSION_ENDS and hold != machine.CHANGES_REQUESTED
    if not text_first and facts.earlier_open is not False and in_ring(connection, repo_id, number):
        return Held(read=True, hold=machine.MERGE_RING)  # whatever else holds it: the others wait for its text
    if hold in conditions.SESSION_ENDS:  # of requested changes the machine orders each job first (`machine._finished`)
        ready = hold == machine.CHANGES_REQUESTED and _asks(facts, usable.kept)
        return Held(read=True, hold=hold, session_ready=ready)
    if off or not (account and policy.hands_over()):
        hold = SET_OFF if off else NO_ACCOUNT
    elif hold == "draft_hold" and facts.draft_hold != "held":
        hold = None  # the reader has not read who set the draft yet
    elif hold not in machine.PERSON_HOLDS and hold not in _BY_ITSELF:
        hold = None if facts.draft is not False else _handed(connection, wg, org, frozen=frozen)
    return Held(read=True, hold=hold, session_ready=hold in machine.PERSON_HOLDS and _asks(facts, usable.kept))


def _asks(facts: conditions.Facts, kept: Mapping[str, Any]) -> bool:
    """A Ready of the draft its session requests is not refused for what the pull request waits for or for who set it
    back to draft (`operations.readying.refusal_of`; the reviews, the rows and the summary are there, else nothing gets
    here). That rule asks for none of the merge's conditions. Who acts for the session is known only at its request: a
    draft one account alone holds may be the session's own, so the rule decides on it then."""
    fact = kept.get(hubfacts.READY_HOLD)
    beside = fact.get("else") if isinstance(fact, Mapping) else fact
    return facts.draft is not False and conditions.waits(facts) is None and beside == "none"


def merging_of(connection: psycopg.Connection[Any], repo_id: UUID, number: int) -> dict[str, Any]:
    """What the newest merge request of a finished head no hold keeps from its merge adds to the facts of the machine
    (module docstring), each with the request's reason as `merge_code`: `merging` while it waits or runs; the hold
    `SET_OFF` once it was cancelled, by a person or while no link is left that auto-merge would take; the hold
    `MERGE_STOPPED` where the hub stopped the merge of a link at this head and no such link is left; else `merge_ended`,
    when it ended, None without a request of this head."""
    found = connection.execute(_MERGING, (repo_id, number)).fetchone()
    state, code, at, persons, stopped, left = found or (None, None, None, False, False, False)
    if state in ("queued", "running"):
        return {"merging": True, "merge_code": code}
    if state == "cancelled" and (persons or not left):
        return {"hold": SET_OFF, "merge_code": code}
    if stopped and not left:
        return {"hold": machine.MERGE_STOPPED, "merge_code": code}
    return {"merge_ended": at, "merge_code": code}


def _named_by(
    connection: psycopg.Connection[Any], repo_id: UUID, number: int
) -> dict[int, tuple[list[int], bool, bool]]:
    """Every open pull request `_NAMED_BY` finds from `number` on, whatever their count: the numbers its text names,
    whether the hub leads it and whether nothing may keep it from `done` for ever. Each page starts at up to `RING_MAX`
    numbers no page answered yet, `number` or named ones, and answers at least these, a closed one by leaving it out:
    what is sent is bounded, a page holds at most twice as many, and the reads end."""
    found: dict[int, tuple[list[int], bool, bool]] = {}
    answered: set[int] = set()  # in `found`, or known to be not open
    left = {number}
    while left:
        start = sorted(left)[:RING_MAX]
        rows = connection.execute(_NAMED_BY, {"repo": repo_id, "start": start}).fetchall()
        page = {one: (names, leads, ends) for one, names, leads, ends in rows}
        found.update(page)
        named = {name for names, _leads, _ends in page.values() for name in names}
        answered.update(start, page)
        if len(page) < RING_MAX:  # below its limit, so all from `start` on: a named one it does not hold is not open
            answered |= named
        left = (left | named) - answered
    return found


def in_ring(connection: psycopg.Connection[Any], repo_id: UUID, number: int) -> bool:
    """Whether the pull request `number`, which waits for an earlier one, is the one that ends a ring of open pull
    requests naming each other as earlier ones: the newest of the ring the hub leads (module docstring), one that may
    never reach `done` only where every other may not either, since the job comes in that step. Each of them finds the
    same one, so no two correct their texts at once. The facts of every one are those the hold `earlier_open` is
    decided by (`holds.FACTS`)."""
    found = _named_by(connection, repo_id, number)
    namers: dict[int, list[int]] = {}
    for one, (names, _leads, _ends) in found.items():
        for name in names:
            namers.setdefault(name, []).append(one)
    ring, left = {number}, [number]
    while left:  # every one of them is named by `number` in the end: those that name it back are the ring
        more = set(namers.get(left.pop(), ())) - ring
        ring |= more
        left.extend(more)
    led = [(ends, one) for one, (_names, leads, ends) in found.items() if one in ring and (leads or one == number)]
    return len(ring) > 1 and number == max(led)[1]


def _handed(connection: psycopg.Connection[Any], wg: UUID, org: UUID, *, frozen: bool) -> str | None:
    """Why auto-merge hands no merge of the workgroup to the executor now (`automerge.store._hand_over`), None when it
    does. Of a draft nobody asks it: its next step is Ready, which waits for none of these."""
    if frozen:
        return FROZEN
    if wg not in constraints.judged(connection, (wg,)):
        return UNJUDGED
    writable = policy.hand_over_orgs()  # from memory
    return None if writable is None or str(org).lower() in writable else NO_EXECUTOR
