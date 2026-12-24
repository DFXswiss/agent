"""Ready of a pull request outside the core repositories, decided by the hub from its records (docs/platform/
pull-request-records.md, "Light checks, Ready and the prompts outside the core repositories"; check H3e of
`agent_hub.operations.readying`), behind the switch `pull_records_all_repositories` (`outside.on`).

The hub keeps no reader of such a repository: its row of `hub.pull_record_pull` (`agent_hub.records.outside`) names the
head and the task as the session's device named them, and its review records name Review 1 and Review 2 of a head. What
the hub cannot read itself, the device of the session that asks for Ready reads at GitHub in its pre-check of
`github.update_pull_request` and names in the clear beside the target (`ready_target.outside`, `ReadyOutside`): whether
the pull request is open, the state of the checks of its head as `github.get_checks` reports it, whether GitHub can
merge it (`mergeable`), its draft events newest first (at most `EVENTS_MAX`; null when the timeline did not read or
holds more) and whether the trusted `.github/pr-guard.json` of the default branch lets the A38 guard set Ready
(`lifecycle.auto_ready`; null when it did not read). They are facts, never a decision: the hub reads the draft events by
its own rule of ADR-1905 (`automerge.rules.draft_hold.ready_hold` with `hold_for`, the account the operation acts as
holding nothing), so no second reader of the hold exists.

`decide` answers only for a pull request the hub keeps outside the core repositories: the switch is on, the
organization does not list the repository (`outside.LISTED`) and a row of it exists (`READY`); otherwise None, and the
check answers `not_coordinated` exactly as before. The reasons, in the order they are checked (`REASONS`):

- `not_own`: the row names another task than the session's;
- `guard_sets_ready`: the trusted guard configuration lets the A38 guard set Ready, so the guard keeps it;
- `facts_unavailable`: the device named no facts (an older runner), the configuration or the timeline did not read, or
  a person's draft event does not read;
- `not_open`, `stale_head`: the pull request is closed, or the device read another head than the row keeps;
- `draft_hold`: a person's `convert_to_draft` newer than a person's Ready;
- `review1_missing`: no Review 1 record of the row's head without a merge blocker;
- `review2_defects`, `review2_missing`: the Review 2 record of the head names a merge blocker, or there is none; the
  Review 2 model is no condition, since the hub reads no guard configuration outside the list;
- `merge_blockers`: the row counts open merge blockers of the head;
- `checks_not_green`: the checks of the head are not `success`;
- `conflict`, `mergeability_unknown`: GitHub cannot merge it, or has not computed it yet.

Accepted, the hub answers the device to write the Ready itself at exactly the row's head (writer `device`): the hub's
own writer writes only where the organization's App is installed, which never holds outside the list. Nothing is
recorded for it, and the device writes nothing without that answer.

One statement besides `outside.LISTED` (`core_repo_listed_name`): `READY`, the row by `pull_record_pull_key` and its
two review records of the head by `pull_record_outside_review`.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, LiteralString
from uuid import UUID

from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.automerge.rules import draft_hold
from agent_hub.records import outside

DEVICE = "device"
"""The writer of an accepted Ready outside the core repositories: the device of the session that asked for it."""
EVENTS_MAX = 30
"""The most draft events the device names; a timeline with more is named null (`facts_unavailable`)."""
REASONS = (
    "guard_sets_ready",
    "merge_blockers",
    "checks_not_green",
    "conflict",
    "mergeability_unknown",
)
"""The reasons of this module beyond those of the core repositories (`readying.REASONS` holds every one)."""
READY: LiteralString = (
    "SELECT p.head_sha, p.task_id, p.open_blockers,"
    " (SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = p.head_sha"
    " AND r.kind = 'review' AND r.run = 1),"
    " (SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = p.head_sha"
    " AND r.kind = 'review' AND r.run = 2)"
    " FROM hub.pull_record_pull p WHERE p.org_id = %s AND p.repo = %s AND p.number = %s"
)
"""The row of the pull request (`pull_record_pull_key`) with its head, task and open merge blockers, and the merge
blockers of its Review 1 and Review 2 record of that head (each one probe of `pull_record_outside_review`; null
without a record)."""

Login = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,39}(\[bot\])?$")]
TIME = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z$"
"""The time of a draft event as GitHub names it (`created_at`)."""
Time = Annotated[str, StringConstraints(pattern=TIME)]


class DraftEvent(Strict):
    """One draft event of the timeline as GitHub names it (`ready_for_review` or `convert_to_draft`): the actor's type,
    ID and login and the time, each null where GitHub names none."""

    event: Literal["ready_for_review", "convert_to_draft"]
    actor_type: Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{1,32}$")] | None
    actor_id: Annotated[int, Field(ge=1, le=2**53)] | None
    login: Login | None
    at: Time | None


class ReadyOutside(Strict):
    """The facts the device read at GitHub for a Ready outside the core repositories (module docstring)."""

    open: bool
    checks: Literal["success", "pending", "failure", "none"]
    mergeable: bool | None
    draft_events: Annotated[list[DraftEvent], Field(max_length=EVENTS_MAX)] | None
    auto_ready: bool | None


def _timeline(events: list[DraftEvent]) -> list[dict[str, Any]]:
    """The draft events as GitHub's timeline names them, newest first, for `draft_hold.ready_hold`."""
    return [
        {
            "event": event.event,
            "actor": {"type": event.actor_type, "id": event.actor_id, "login": event.login},
            "created_at": event.at,
        }
        for event in events
    ]


def hold(facts: ReadyOutside, own: int | None) -> str | None:
    """A person's draft hold as the hub reads it for a core pull request (`draft_hold.ready_hold`, `hold_for`): `none`,
    `held` or `unavailable` for the account `own` the operation acts as; a timeline that did not read is
    `unavailable`."""
    events = None if facts.draft_events is None else _timeline(facts.draft_events)
    return draft_hold.hold_for(draft_hold.ready_hold(events), own)


def kept(connection: Any, org: UUID, repo: str, number: int, switches: Any) -> tuple[Any, ...] | None:
    """The row of the pull request with its review records of the head (`READY`) while the hub keeps it outside the
    core repositories: the switch on, the repository not listed for the organization; None otherwise."""
    if switches is None or not outside.on(switches) or outside.listed(connection, org, repo) is not None:
        return None
    found = connection.execute(READY, (org, repo.lower(), number)).fetchone()
    return None if found is None else tuple(found)


def reason(
    row: tuple[Any, ...], facts: ReadyOutside | None, *, head_sha: str, task: UUID, own: int | None
) -> str | None:
    """The reason the hub refuses Ready of the kept row `row` (`READY`) at `head_sha`, None when it allows it (module
    docstring)."""
    kept_head, kept_task, blockers, review1, review2 = row
    if UUID(str(kept_task)) != task:
        return "not_own"
    if facts is not None and facts.auto_ready is True:
        return "guard_sets_ready"
    if facts is None or facts.auto_ready is None:
        return "facts_unavailable"
    moved = "not_open" if not facts.open else "stale_head" if str(kept_head) != head_sha else None
    if moved is not None:
        return moved
    found = _hold_reason(facts, own) or _review_reason(review1, review2)
    if found is not None:
        return found
    return _merge_reason(int(blockers), facts)


def _hold_reason(facts: ReadyOutside, own: int | None) -> str | None:
    held = hold(facts, own)
    if held == "held":
        return "draft_hold"
    return None if held == "none" else "facts_unavailable"


def _review_reason(review1: int | None, review2: int | None) -> str | None:
    if review1 is None or review1 > 0:
        return "review1_missing"
    if review2 is not None and review2 > 0:
        return "review2_defects"
    return "review2_missing" if review2 is None else None


def _merge_reason(blockers: int, facts: ReadyOutside) -> str | None:
    if blockers > 0:
        return "merge_blockers"
    if facts.checks != "success":
        return "checks_not_green"
    if facts.mergeable is None:
        return "mergeability_unknown"
    return None if facts.mergeable else "conflict"
