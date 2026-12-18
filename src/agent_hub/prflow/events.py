"""The fold of GitHub's events and the hub's reconciliation into one view per pull request (ADR-1661 §3).

GitHub delivers a webhook at least once, in no fixed order, and sometimes not at all. The hub therefore never acts on
an event alone: `fold` takes one event into a `View` and says what it did, and `reconcile` takes the reader's snapshot
(`agent_hub.pulls.reader`, ADR-1137 section 3), which wins over every event it is newer than. The rules:

- **duplicate**: a delivery ID the view saw (`View.seen`, the last `SEEN_LIMIT`) changes nothing. The webhook route
  already refuses a stored delivery ID (`agent_hub.webhooks.routes`, `409 id_conflict`); the fold repeats the rule for
  a redelivery that reached the hub on another path.
- **stale**: a pull request event older than the view's time (`View.at`) changes no field: GitHub's `updated_at` of a
  later event already holds the newer state.
- **old_head**: a check, status, workflow run or comment of another head than the view's changes nothing; it only
  belonged to a head the pull request left.
- **head_moved**: a newer pull request event with another head; the view keeps the head it left (`previous_head`),
  so the planner cancels that head's runs, and counts it in `left`, so a head the branch returns to and leaves again
  gets a new cancel.
- **tied**: a pull request event with exactly the view's time whose state differs from the view's (another head, or
  the same head with another draft state, labels or base) changes no field and marks the view `tied`. GitHub's
  `updated_at` counts whole seconds, so the order of the two is unknown; the planner plans nothing for a tied view
  (`plan.plan`), and the next reconciliation or a newer event decides. The view never acts on a guess.
- **recovered**: a snapshot newer than the view that differs from it - events were lost, and the snapshot repairs the
  view. A snapshot older than the view is `ahead` (the event was newer than the last read) and changes nothing. A
  snapshot of exactly the view's second is no proof by its time alone: it repairs the view or clears `tied` only when
  its read began (`View.read_at`) after the newest pull request event of the view arrived at the hub
  (`View.arrived_at`). An earlier read (or one at an unknown time) may hold the state before that event, so it never
  changes the state or its time and never clears `tied`: one that agrees with the view is `in_sync` and takes only the
  snapshot's `conflict`, which only a snapshot carries and which GitHub judged for exactly this head; one that differs
  is `tied` and marks the view `tied`. A snapshot of a later second always decides and clears `tied`.
- **arrival**: a pull request event of a later second than the view takes its own receipt as the view's arrival
  (`View.arrived_at`), also when the view's arrival was unknown; one of the view's second keeps the later of both,
  and an unknown receipt of either makes it unknown.
- **reopened**: a pull request event or snapshot that shows an open pull request the view held closed starts a new
  open cycle (`View.cycle`), so the planner gives the reopened pull request new CI attempts on the same head.

Labels are compared as a set: GitHub lists them in no fixed order, so another order is the same state.

A pull request event carries the whole state (`parse` requires every field of it). So the final views of the same
deliveries in any order either agree in every field but `seen`, `version`, `touched`, `previous_head`, `left`,
`arrived_at`, `cycle` and the order of `labels`, or are both `tied` and plan nothing until the reconciliation.
`previous_head` names the head the view left last in arrival order: which intermediate head gets a `ci_cancel` may
differ, never the head
the view ends on, and GitHub's canceller ends the runs of an older head on every push anyway. `cycle` counts the
reopens the view saw: a close that arrived after its reopen is stale, so the view never held it closed, and the
planner neither cancelled for it nor needs a new attempt.

`parse` checks every field of an event before it enters a view (hostile input); a field out of form refuses the whole
event with `OutOfForm`, which names the field, so nothing of it is folded. Times must carry a time zone and may lie at
most `MAX_SKEW` in the future.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal

KINDS = frozenset({"pull_request", "issue_comment", "check_run", "check_suite", "workflow_run", "status", "push"})
"""The events that reach a view; `push` only moves a view through its pull request event, so it counts as a touch."""
STATES = frozenset({"open", "closed", "merged"})
SEEN_LIMIT = 256
"""How many delivery IDs a view keeps for the duplicate rule; GitHub's redeliveries come within hours."""
LEFT_LIMIT = 256
"""How many left heads a view keeps (`View.left`); a pull request that moves its head more often may miss the cancel
of a head it returns to after that many moves, which GitHub's canceller of an older head covers anyway."""
MAX_SKEW = timedelta(minutes=5)
MAX_LABELS = 100
MAX_LABEL_CHARS = 50

REPO_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}")
"""`owner/name` in lower case, the form of `hub.core_repo.full_name`."""
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
DELIVERY_RE = re.compile(r"[A-Za-z0-9:._-]{1,80}")
REF_RE = re.compile(r"[A-Za-z0-9._/-]{1,255}")

Outcome = Literal[
    "applied", "duplicate", "stale", "tied", "old_head", "head_moved", "foreign", "recovered", "ahead", "in_sync"
]
PULL_FIELDS = ("state", "draft", "base", "head_ref", "fork", "labels")
"""The fields every pull request event must carry: GitHub sends the whole pull request with each of them."""


class OutOfForm(ValueError):
    """An event out of form; `field` names the field that refused it."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


@dataclass(frozen=True)
class Event:
    """One delivery, reduced to the fields that route it (`agent_hub.webhooks.deliveries.extract`)."""

    delivery: str
    kind: str
    repo: str
    number: int
    at: datetime
    head_sha: str | None = None
    state: str | None = None
    draft: bool | None = None
    base: str | None = None
    head_ref: str | None = None
    fork: bool | None = None
    labels: tuple[str, ...] | None = None
    received_at: datetime | None = None
    """When the delivery arrived at the hub (the hub's clock); None: unknown, so no snapshot of the event's second can
    prove that it was read after the event."""


@dataclass(frozen=True)
class View:
    """What the hub holds of one pull request for the orchestration."""

    repo: str
    number: int
    head_sha: str
    base: str
    head_ref: str
    state: str
    draft: bool
    fork: bool
    labels: tuple[str, ...]
    at: datetime
    """GitHub's time of the newest state the view holds."""
    previous_head: str | None = None
    seen: tuple[str, ...] = ()
    touched: datetime | None = None
    """The newest check, status or comment of the head: the planner reads its facts again."""
    version: int = 0
    tied: bool = False
    """Two pull request events of the view's second disagreed (module docstring, **tied**): the planner waits."""
    conflict: bool = False
    """GitHub reports a merge conflict for exactly this head (the reader's `mergeable` `conflict` while
    `mergeable_current`, ADR-1137 section 3); only a snapshot carries it, an event never does, and an event that moves
    the head or changes the base clears it, since GitHub has not judged the new pair yet."""
    read_at: datetime | None = None
    """For a snapshot: when the reader's read of it began (the hub's clock); None: unknown."""
    arrived_at: datetime | None = None
    """When the newest state the view took in arrived at the hub: the receipt of its newest pull request event
    (applied, moved or tied), or the start of the read of the snapshot that decided it; None: unknown, so no snapshot
    of the view's second can prove that it is newer (module docstring, **recovered**)."""
    cycle: int = 0
    """How often the view saw the pull request reopened (module docstring, **reopened**): the open cycle the planner
    keys its CI attempts with."""
    left: tuple[str, ...] = ()
    """The heads the view left, in arrival order (the newest `LEFT_LIMIT`; `previous_head` is the last): how often the
    branch left a head, so the planner gives a head it returned to and left again a new cancel."""


@dataclass(frozen=True)
class Folded:
    view: View
    outcome: Outcome


def _text(fields: Mapping[str, Any], key: str, pattern: re.Pattern[str], *, required: bool) -> str | None:
    value = fields.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise OutOfForm(key)
    return value


def _time(fields: Mapping[str, Any], key: str, *, now: datetime, required: bool) -> datetime | None:
    """A time with a time zone, at most `MAX_SKEW` in the future."""
    value = fields.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None or value > now + MAX_SKEW:
        raise OutOfForm(key)
    return value


def parse(fields: Mapping[str, Any], *, now: datetime) -> Event:
    """One event from its routed fields, every field checked (module docstring)."""
    delivery = _text(fields, "delivery", DELIVERY_RE, required=True)
    kind = fields.get("kind")
    if kind not in KINDS:
        raise OutOfForm("kind")
    repo = _text(fields, "repo", REPO_RE, required=True)
    number = fields.get("number")
    if type(number) is not int or not 0 < number < 2**31:
        raise OutOfForm("number")
    at = _time(fields, "at", now=now, required=True)
    received_at = _time(fields, "received_at", now=now, required=False)
    assert at is not None  # required above
    state = fields.get("state")
    if state is not None and state not in STATES:
        raise OutOfForm("state")
    draft = fields.get("draft")
    if draft is not None and type(draft) is not bool:
        raise OutOfForm("draft")
    fork = fields.get("fork")
    if fork is not None and type(fork) is not bool:
        raise OutOfForm("fork")
    labels = fields.get("labels")
    if labels is not None:
        if not isinstance(labels, list | tuple) or len(labels) > MAX_LABELS:
            raise OutOfForm("labels")
        if not all(isinstance(label, str) and 0 < len(label) <= MAX_LABEL_CHARS for label in labels):
            raise OutOfForm("labels")
        labels = tuple(labels)
    assert delivery is not None  # required above
    assert repo is not None
    event = Event(
        delivery=delivery,
        kind=str(kind),
        repo=repo,
        number=number,
        at=at,
        head_sha=_text(fields, "head_sha", SHA_RE, required=kind == "pull_request"),
        state=state,
        draft=draft,
        base=_text(fields, "base", REF_RE, required=False),
        head_ref=_text(fields, "head_ref", REF_RE, required=False),
        fork=fork,
        labels=labels,
        received_at=received_at,
    )
    if kind == "pull_request":
        for name in PULL_FIELDS:
            if getattr(event, name) is None:
                raise OutOfForm(name)
    return event


def _seen(view: View, delivery: str) -> tuple[str, ...]:
    return (*view.seen, delivery)[-SEEN_LIMIT:]


def _touch(view: View, event: Event, seen: tuple[str, ...]) -> Folded:
    """A check, status, run or comment: it touches the view of its own head and changes nothing of another one."""
    if event.head_sha is not None and event.head_sha != view.head_sha:
        return Folded(replace(view, seen=seen), "old_head")
    touched = event.at if view.touched is None else max(view.touched, event.at)
    return Folded(replace(view, seen=seen, touched=touched), "applied")


def fold(view: View, event: Event) -> Folded:
    """`event` into `view` (module docstring)."""
    if (event.repo, event.number) != (view.repo, view.number):
        return Folded(view, "foreign")
    if event.delivery in view.seen:
        return Folded(view, "duplicate")
    seen = _seen(view, event.delivery)
    if event.kind != "pull_request":
        return _touch(view, event, seen)
    assert event.head_sha is not None  # `parse` requires it of a pull request event
    if event.at < view.at:
        return Folded(replace(view, seen=seen), "stale")
    moved = event.head_sha != view.head_sha
    candidate = replace(
        view,
        head_sha=event.head_sha,
        state=event.state or view.state,
        draft=view.draft if event.draft is None else event.draft,
        base=event.base or view.base,
        head_ref=event.head_ref or view.head_ref,
        fork=view.fork if event.fork is None else event.fork,
        labels=view.labels if event.labels is None else event.labels,
    )
    arrived = event.received_at if event.at > view.at else _later(view.arrived_at, event.received_at)
    if event.at == view.at and not _same(view, candidate):
        return Folded(replace(view, seen=seen, tied=True, arrived_at=arrived), "tied")
    updated = replace(
        candidate,
        previous_head=view.head_sha if moved else view.previous_head,
        left=_left(view, moved),
        at=event.at,
        seen=seen,
        touched=None if moved else view.touched,
        tied=view.tied and event.at == view.at,
        conflict=view.conflict and not moved and candidate.base == view.base,
        version=view.version + 1,
        arrived_at=arrived,
        cycle=_cycle(view, candidate.state),
    )
    return Folded(updated, "head_moved" if moved else "applied")


def _left(view: View, moved: bool) -> tuple[str, ...]:
    """`View.left` after the view leaves its head (`moved`), bounded by `LEFT_LIMIT`."""
    return (*view.left, view.head_sha)[-LEFT_LIMIT:] if moved else view.left


def _later(known: datetime | None, new: datetime | None) -> datetime | None:
    """The newer of two arrival times of one second; an unknown one makes the result unknown, so it never proves an
    order. An event of a later second takes its own receipt instead (`fold`, module docstring **arrival**)."""
    if known is None or new is None:
        return None
    return max(known, new)


def _cycle(view: View, state: str) -> int:
    """The open cycle after `view` takes in `state`: a reopen starts the next one."""
    return view.cycle + 1 if view.state != "open" and state == "open" else view.cycle


def _same(left: View, right: View) -> bool:
    keys = ("head_sha", "base", "head_ref", "state", "draft", "fork")
    return all(getattr(left, key) == getattr(right, key) for key in keys) and set(left.labels) == set(right.labels)


def _read_after(view: View, snapshot: View) -> bool:
    """The snapshot's read began after the newest state of the view arrived; unknown times prove nothing."""
    return snapshot.read_at is not None and view.arrived_at is not None and snapshot.read_at > view.arrived_at


def _undecided(view: View, snapshot: View) -> Folded:
    """A snapshot of the view's second read before the view's newest state arrived (or at an unknown time): it may
    hold the state before that one, so it changes no field of the state or its time and never clears `tied`. One that
    agrees is `in_sync` and takes the snapshot's `conflict` (GitHub's judgement of exactly this head, which no event
    carries); one that differs is `tied` and ties the view."""
    if _same(view, snapshot):
        return Folded(replace(view, conflict=snapshot.conflict), "in_sync")
    return Folded(replace(view, tied=True), "tied")


def reconcile(view: View | None, snapshot: View) -> Folded:
    """The reader's `snapshot` against the view: a newer snapshot that differs repairs the view (`recovered`); one of
    the view's second decides only when it was read after the view's newest state arrived (module docstring)."""
    if view is None:
        return Folded(replace(snapshot, arrived_at=snapshot.read_at), "recovered")
    if (snapshot.repo, snapshot.number) != (view.repo, view.number):
        return Folded(view, "foreign")
    if snapshot.at < view.at:
        return Folded(view, "ahead")
    if snapshot.at == view.at and not _read_after(view, snapshot):
        return _undecided(view, snapshot)
    arrived = snapshot.read_at if snapshot.at > view.at else _later(view.arrived_at, snapshot.read_at)
    if _same(view, snapshot):
        synced = replace(view, at=snapshot.at, tied=False, conflict=snapshot.conflict, arrived_at=arrived)
        return Folded(synced, "in_sync")
    moved = snapshot.head_sha != view.head_sha
    repaired = replace(
        snapshot,
        previous_head=view.head_sha if moved else view.previous_head,
        left=_left(view, moved),
        seen=view.seen,
        touched=None if moved else view.touched,
        version=view.version + 1,
        tied=False,
        arrived_at=arrived,
        cycle=_cycle(view, snapshot.state),
    )
    return Folded(repaired, "recovered")
