"""Ready of a pull request outside the core repositories, decided by the hub from its own read and its records
(docs/platform/pull-request-records.md, "The hub acts outside the core repositories"; check H3e of
`agent_hub.operations.readying`), behind the switch `pull_records_outside_hub` (`outside_read.acting`).

The hub keeps no row of `hub.core_pull` for such a pull request: its row of `hub.pull_record_pull`
(`agent_hub.records.outside`) names the head and the task as the session's device named them, its review records name
Review 1 and Review 2 of a head, and the hub's own read in the pass of the reader (`agent_hub.records.outside_read`)
names whether it is open, its node ID, the head GitHub names, whether it is a draft, the state of the checks of that
head, whether GitHub can merge it, whether the trusted `.github/pr-guard.json` of the default branch lets the A38 guard
set Ready (`lifecycle.auto_ready`) and a person's draft hold (`automerge.rules.draft_hold.ready_hold`, read for the
account the operation acts as with `hold_for`, so no second reader of the hold exists). No device reads anything for
it.

`kept` answers only for a pull request the hub keeps outside the core repositories: the switches are on, the
organization is the one of the installation the hub reads with and that installation reaches the repository
(`reached`: `github_access.Scope.org_id` and `Scope.reaches`, from memory, before any statement), the organization does
not list the repository (`outside.LISTED`) and a row of it exists (`READY`); otherwise None, and the check answers
`not_coordinated` exactly as before. The reasons, in the order they are checked (`reason`):

- `not_own`: the row names another task than the session's;
- `guard_sets_ready`: the trusted guard configuration lets the A38 guard set Ready, so the guard keeps it;
- `facts_unavailable`: the hub has no read of the row's head younger than `FRESH`, the configuration did not read, the
  read names no draft, a person's draft hold does not read, or the writer has not settled a Ready of an earlier head
  (`IN_FLIGHT`);
- `not_open`, `stale_head`: the pull request is closed, or the session asks for another head than the row keeps;
- `draft_hold`: a person's `convert_to_draft` newer than a person's Ready;
- `waits_for`, `earlier_open`: the pull request waits for a person (`agent_hub.personwaits`), or the line `Merge order`
  of its text names an earlier pull request the hub keeps as open (`agent_hub.automerge.holds`);
- `no_change_yet`: the head changes no file against its base, by the hub's read;
- `review1_missing`: no Review 1 record of the row's head without a merge blocker, a record carried over to it included
  (ADR-2930), as for Review 2;
- `review2_defects`, `review2_missing`: the Review 2 record of the head names a merge blocker, or there is none; the
  Review 2 model is no condition, since the hub reads no approval policy outside the list;
- `merge_blockers`: the row counts open merge blockers of the head;
- `no_checks`: the head has no check run and no status at all although a workflow runs for it, which is never green;
- `ci_unread`: it has none, and GitHub did not say whether it can show one (`agent_hub.records.outside_ci`). Where
  GitHub says that it can show none, because Actions is off or no workflow runs for the pull request, the two review
  records stand in for the checks, and where Actions is off the guard of `guard_sets_ready`, a workflow as well, is not
  waited for (ADR-695, addendum of 2027-01-02);
- `checks_not_green`: the checks of the head are not `success`;
- `conflict`, `mergeability_unknown`: GitHub cannot merge it, or has not computed it yet.

Accepted, check H3e marks the row (`MARK`: the head, the operation, the account and the time) and the hub's own writer
marks it ready outside the request path (`agent_hub.records.outside_write`); the device writes nothing. A Ready the
writer has not settled (`IN_FLIGHT`) is never replaced: one at the same head counts as this one's mark. A refusal a
newer read may change (`READ_DECIDES`) makes the row due for the reader's next pass (`DUE_NOW`), so a Ready asked on a
quiet row is decided within a minute or two, not half an hour (Review 2 of #2549).

Statements (ADR-1191, one pull request each): `outside.LISTED` (`core_repo_listed_name`), `READY` (the row by
`pull_record_pull_key` and its two review records of the head by their unique indexes), for an accepted one
`MARK` and for a refusal of `READ_DECIDES` `DUE_NOW` (each the row by its primary key).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

from agent_hub import personwaits
from agent_hub.automerge import holds
from agent_hub.automerge.rules import draft_hold
from agent_hub.records import outside, outside_ci, outside_read

FRESH = timedelta(seconds=3 * outside_read.READ_SECONDS)
"""How old the hub's read of a pull request may be for a decision on it: three periods of the read."""
FACTS_UNAVAILABLE = "facts_unavailable"
NO_CHECKS = "no_checks"
"""The head has no check run and no status at all (`outside_read._checks` names `none`) although a workflow runs for it:
never counted as green. Where GitHub can show no check (`outside_ci.stands`) the review records stand in for it."""
CI_UNREAD = "ci_unread"
"""The head has no check, and GitHub did not say whether it can show one (`outside_ci.UNREAD`): it waits."""
REASONS = (
    "guard_sets_ready",
    "merge_blockers",
    NO_CHECKS,
    CI_UNREAD,
    "checks_not_green",
    "conflict",
    "mergeability_unknown",
)
"""The reasons of this module beyond those of the core repositories (`readying.REASONS` holds every one)."""
_COLUMNS: LiteralString = (
    "SELECT p.id, p.head_sha, p.task_id, p.open_blockers, p.state, p.facts, p.read_at, "
    + outside.BLOCKERS_1
    + ", "
    + outside.BLOCKERS_2
    + ", p.ready_head, p.ready_operation, p.ready_actor, p.ready_outcome, p.ready_at, p.org_id, p.repo, p.number,"
    " " + holds.OUTSIDE + ", " + personwaits.WAITS + " FROM hub.pull_record_pull p"
)
READY: LiteralString = _COLUMNS + " WHERE p.org_id = %s AND p.repo = %s AND p.number = %s"
"""The row of the pull request (`pull_record_pull_key`) with its head, task, open merge blockers and the hub's read, the
merge blockers of the Review 1 and Review 2 that decide for that head (`outside.BLOCKERS_1`, also one carried over to
it; null without a record), its Ready and whether an earlier pull request its text names is open (`holds.OUTSIDE`) and
whether it waits for a person (`personwaits.WAITS`)."""
HELD: LiteralString = _COLUMNS + " WHERE p.id = %s FOR NO KEY UPDATE OF p SKIP LOCKED"
"""`READY` of one row by its primary key, held to the end of the writer's claim; none while another process holds it
(`agent_hub.records.outside_write`)."""
IN_FLIGHT = ("claimed", "unconfirmed", "compare", "reverting")
"""The outcomes of a Ready the hub's writer has not settled yet (`agent_hub.records.outside_write`): claimed and
perhaps written, waiting for its comparison, or on its way back to draft. A later Ready never replaces it (`MARK`),
since its revert to draft would be lost (Review 1 of #2549)."""
_IN_FLIGHT: LiteralString = "'claimed', 'unconfirmed', 'compare', 'reverting'"
MARK: LiteralString = (
    "UPDATE hub.pull_record_pull SET ready_head = %(head)s, ready_operation = %(operation)s, ready_actor = %(actor)s,"
    " ready_at = %(now)s, ready_outcome = NULL, updated_at = %(now)s"
    " WHERE id = %(id)s AND ready_operation IS DISTINCT FROM %(operation)s"
    " AND (ready_outcome IS NULL OR ready_outcome NOT IN (" + _IN_FLIGHT + ")) RETURNING id"
)
"""The Ready check H3e accepted, on the row by its primary key, once per operation; never over a Ready `IN_FLIGHT`."""
DUE_NOW: LiteralString = (
    "UPDATE hub.pull_record_pull SET read_due_at = GREATEST(%(now)s, read_at + %(fast)s)"
    " WHERE id = %(id)s AND read_due_at > GREATEST(%(now)s, read_at + %(fast)s)"
)
"""A refusal the hub's read decides (`READ_DECIDES`) makes the row due for the reader's next pass, never sooner than
`outside_read.READ_SECONDS` after its last read (Review 2 of #2549); by its primary key, and only `read_due_at`, which
keeps no version of the row. A row not read yet is due already and stays as it is."""
READ_DECIDES = frozenset(
    {
        FACTS_UNAVAILABLE,
        "guard_sets_ready",
        "not_open",
        "draft_hold",
        holds.EARLIER_OPEN,
        holds.NO_CHANGE_YET,
        NO_CHECKS,
        CI_UNREAD,
        "checks_not_green",
        "conflict",
        "mergeability_unknown",
    }
)
"""The reasons a newer read of the hub may change (`DUE_NOW`); the others - the task, the head the session names, the
records and the writer - no read changes."""


@dataclass(frozen=True)
class Kept:
    """A row of `READY` (or `HELD`)."""

    id: UUID
    head_sha: str
    task_id: UUID
    blockers: int
    state: str | None
    facts: Mapping[str, Any] | None
    read_at: datetime | None
    review1: int | None
    review2: int | None
    ready_head: str | None
    ready_operation: UUID | None
    ready_actor: int | None
    ready_outcome: str | None
    ready_at: datetime | None
    org_id: UUID
    repo: str
    number: int
    earlier_open: bool
    waits_for: bool


def kept_of(row: Any) -> Kept:
    """The `Kept` of a row of `READY` or `HELD`."""
    return Kept(
        id=UUID(str(row[0])),
        head_sha=str(row[1]),
        task_id=UUID(str(row[2])),
        blockers=int(row[3]),
        state=row[4],
        facts=row[5] if isinstance(row[5], Mapping) else None,
        read_at=row[6],
        review1=None if row[7] is None else int(row[7]),
        review2=None if row[8] is None else int(row[8]),
        ready_head=row[9],
        ready_operation=row[10],
        ready_actor=None if row[11] is None else int(row[11]),
        ready_outcome=row[12],
        ready_at=row[13],
        org_id=UUID(str(row[14])),
        repo=str(row[15]),
        number=int(row[16]),
        earlier_open=row[17] is True,
        waits_for=row[18] is True,
    )


def reached(scope: Any, org: UUID, repo: str) -> bool:
    """Whether the hub reads `repo` of `org` here (module docstring): `org` is the organization of the installation's
    `scope` (`Scope.org_id`) and the installation reaches `repo` as GitHub last reported it (`Scope.reaches`); False
    without a scope. From memory, no statement."""
    return scope is not None and str(org) == str(scope.org_id) and bool(scope.reaches(repo))


def kept(connection: Any, org: UUID, repo: str, number: int, switches: Any, *, scope: Any) -> Kept | None:
    """The row of the pull request with its review records of the head (`READY`) while the hub acts outside the core
    repositories: the switches on, the repository of the installation's organization and reached by it (`reached`,
    with the installation's `scope`), not listed for the organization; None otherwise."""
    if switches is None or not outside_read.acting(switches) or not reached(scope, org, repo):
        return None
    if outside.listed(connection, org, repo) is not None:
        return None
    found = connection.execute(READY, (org, repo.lower(), number)).fetchone()
    return None if found is None else kept_of(found)


def mark(connection: Any, row: Kept, *, head: str, operation: UUID, actor: int | None, now: datetime) -> bool:
    """Mark the Ready check H3e accepted on the row (`MARK`); whether it was marked now (once per operation). A Ready
    `IN_FLIGHT` at exactly `head` already carries this one out: it counts as marked, with no statement, and keeps its
    outcome (Review 1 of #2549); `reason` refuses one at another head before."""
    if row.ready_outcome in IN_FLIGHT and row.ready_head == head:
        return True
    params = {"id": row.id, "head": head, "operation": operation, "actor": actor, "now": now}
    return connection.execute(MARK, params).fetchone() is not None


def due_now(connection: Any, row: Kept, found: str | None, now: datetime) -> None:
    """Make the row due for the reader's next pass when the hub's read decides the refusal `found` (`DUE_NOW`)."""
    if found in READ_DECIDES:
        params = {"id": row.id, "now": now, "fast": timedelta(seconds=outside_read.READ_SECONDS)}
        connection.execute(DUE_NOW, params)


def fresh(row: Kept, now: datetime) -> Mapping[str, Any] | None:
    """The hub's read of the row when it is younger than `FRESH` and names the row's head; None otherwise."""
    if row.facts is None or row.read_at is None or row.read_at <= now - FRESH:
        return None
    return row.facts if row.facts.get("head_sha") == row.head_sha else None


def reason(row: Kept, *, head_sha: str, task: UUID, own: int | None, now: datetime) -> str | None:
    """The reason the hub refuses Ready of the kept row at `head_sha` for the session's `task` acting as `own`, None
    when it allows it (module docstring)."""
    if row.task_id != task:
        return "not_own"
    facts = fresh(row, now)
    found = _guard_reason(facts)
    if found is not None or facts is None:
        return found or FACTS_UNAVAILABLE
    return (
        _moved(row, head_sha, facts)
        or _hold_reason(facts, own)
        or _wait_reason(row, facts)
        or _review_reason(row.review1, row.review2)
        or _merge_reason(row.blockers, facts)
    )


def _guard_reason(facts: Mapping[str, Any] | None) -> str | None:
    if facts is not None and facts.get("auto_ready") is True:
        # the guard is a workflow as well: where Actions is off it never sets Ready
        off = outside_ci.stands(facts) and facts.get(outside_ci.KEY) == outside_ci.ACTIONS_OFF
        return None if off else "guard_sets_ready"
    return FACTS_UNAVAILABLE if facts is None or facts.get("auto_ready") is not False else None


def _moved(row: Kept, head_sha: str, facts: Mapping[str, Any]) -> str | None:
    if row.state != "open":
        return "not_open"
    if row.head_sha != head_sha:
        return "stale_head"
    if row.ready_outcome in IN_FLIGHT and row.ready_head != head_sha:
        return FACTS_UNAVAILABLE  # the writer has not settled a Ready of an earlier head yet: ask again in a minute
    return None if facts.get("draft") is True else FACTS_UNAVAILABLE


def _hold_reason(facts: Mapping[str, Any], own: int | None) -> str | None:
    held = draft_hold.hold_for(facts.get("ready_hold"), own)
    if held == "held":
        return "draft_hold"
    return None if held == "none" else FACTS_UNAVAILABLE


def _wait_reason(row: Kept, facts: Mapping[str, Any]) -> str | None:
    if row.waits_for:
        return holds.WAITS_FOR
    if row.earlier_open:
        return holds.EARLIER_OPEN
    return holds.NO_CHANGE_YET if facts.get(holds.NO_CHANGE_YET) is True else None


def _review_reason(review1: int | None, review2: int | None) -> str | None:
    if review1 is None or review1 > 0:
        return "review1_missing"
    if review2 is not None and review2 > 0:
        return "review2_defects"
    return "review2_missing" if review2 is None else None


def no_checks(facts: Mapping[str, Any]) -> str:
    """Why a head without any check is not finished: `NO_CHECKS` while a check may still come, `CI_UNREAD` while GitHub
    did not say whether it can show one."""
    return CI_UNREAD if str(facts.get(outside_ci.KEY)).startswith(outside_ci.UNREAD) else NO_CHECKS


def _merge_reason(blockers: int, facts: Mapping[str, Any]) -> str | None:
    if blockers > 0:
        return "merge_blockers"
    checks = facts.get("checks")
    if checks == "none" and not outside_ci.stands(facts):
        return no_checks(facts)
    if checks not in ("success", "none"):
        return "checks_not_green"
    mergeable = facts.get("mergeable")
    if mergeable == "clean":
        return None
    return "conflict" if mergeable == "conflict" else "mergeability_unknown"
