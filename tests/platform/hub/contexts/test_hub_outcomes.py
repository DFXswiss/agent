"""U-HUB-contexts (ADR-1316 work package P8, first slice): the hub derives the outcome of every covered link from its
own reader's state and keeps it beside the booked outcome with the kind of their difference, while the switch
`pr_outcomes_compare` is on (`agent_hub.tasks.hub_outcomes`, the job `contexts.pr_outcomes_compare`). It books nothing.

Red on the old state: the hub had no outcome of its own for any link; the only outcome was the device's report of its
read at GitHub (`POST /v1/device/pr-outcomes`) or the watch's booking of a merge, and nothing could tell how the two
paths differ before P8 switches the outcomes to the hub's state.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import jobs
from agent_hub.contexts.watch import BOUND_S
from agent_hub.db.pool import transaction
from agent_hub.features import PR_OUTCOMES_COMPARE, Switches
from agent_hub.pulls.device_pull import FRESH_S
from agent_hub.tasks import hub_outcomes
from agent_hub.tasks.hub_outcomes import Prior, Row, Seen
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_watch import item, report, scene
from tests.platform.hub.contexts.test_pr_watch_pull import HEAD, CoreOrg, bound, core_org, core_repo, named, tied
from tests.platform.hub.orgs.support import new_id

__all__ = ["core_org"]

MERGED_AT = datetime(2026, 12, 23, 9, 30, 15, tzinfo=UTC)
CLOSED_AT = datetime(2026, 12, 23, 9, 45, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)
NIL = (None, None)
WG, TASK, OTHER_TASK = UUID(int=1), UUID(int=2), UUID(int=3)
KEY = (WG, 1, TAG)
THIRD = "T" * 42 + "A"
"""The tag of a third link of the scene's task (its sealed body names pull request 18; nothing reads it)."""


@pytest.fixture(autouse=True)
def fresh_cursors() -> Iterator[None]:
    """Every test starts its passes at the first watch row (`hub_outcomes.CURSORS` is per hub process)."""
    hub_outcomes.CURSORS.clear()
    yield
    hub_outcomes.CURSORS.clear()


# ------------------------------------------------------------------------------------------------- the pure parts


@pytest.mark.parametrize(
    ("state", "expected"),
    [("merged", ("merged", MERGED_AT)), ("closed", ("closed", CLOSED_AT)), ("open", NIL)],
)
def test_the_hubs_outcome_of_a_core_pull_request(state: str, expected: tuple[Any, Any]) -> None:
    assert hub_outcomes.hub_outcome(state, MERGED_AT, CLOSED_AT) == expected


@pytest.mark.parametrize(
    ("hub", "booked", "kind"),
    [
        (NIL, NIL, "same"),
        (NIL, ("merged", MERGED_AT), "booked_ended"),
        (("merged", MERGED_AT), NIL, "hub_ahead"),
        (("closed", CLOSED_AT), NIL, "hub_ahead"),
        (("merged", MERGED_AT), ("closed", MERGED_AT), "differs"),
        (("merged", MERGED_AT), ("merged", MERGED_AT.replace(microsecond=123000)), "same"),  # the device's milliseconds
        (("merged", MERGED_AT), ("merged", MERGED_AT + timedelta(minutes=3)), "time"),  # the watch's time of the read
        (("merged", None), ("merged", MERGED_AT), "time"),
        (("merged", None), ("merged", None), "time"),  # no time of the reader is never the same
    ],
)
def test_the_kind_of_a_difference(hub: Any, booked: Any, kind: str) -> None:
    assert hub_outcomes.kind_of(hub, booked) == kind
    assert kind in hub_outcomes.KINDS


def test_the_cursor_starts_before_every_watch_row() -> None:
    """`epoch` is an `integer`: its smallest value, the nil workgroup and the empty tag sort before any key."""
    start: tuple[UUID, int, str] = hub_outcomes.START
    assert start == (UUID(int=0), -(2**31), "")


def prior(**changes: Any) -> Prior:
    found = Prior(
        task_id=TASK,
        kind="hub_ahead",
        covered=True,
        left_reason=None,
        hub=("merged", MERGED_AT),
        booked=NIL,
        booked_seen_at=None,
        hub_changed_at=MERGED_AT,
        hub_since=MERGED_AT,
        kind_since=MERGED_AT,
        changed_at=MERGED_AT,
    )
    return replace(found, **changes)


def seen_of(state: str | None = "merged", *, opened: bool = True, **changes: Any) -> Seen:
    found = Seen(
        key=KEY,
        task_id=TASK,
        open=opened,
        state=state,
        merged_at=MERGED_AT,
        closed_at=MERGED_AT,
        changed_at=NOW,
        booked=NIL,
        booked_seen_at=None,
        prior=None,
        watched=state,  # the device's watch reported the hub's state (`hub_outcomes.seen_end`)
        as_of=NOW,  # the reader read the row at the pass's time (`hub_outcomes.current`)
    )
    return replace(found, **changes)


def written(item: Seen) -> tuple[str | None, Row]:
    """The decision of a link whose row is written: its compared kind and the row."""
    decision = hub_outcomes.decide(item, NOW)
    assert decision.row is not None
    return decision.kind, decision.row


def test_a_new_link_is_written_and_counted() -> None:
    kind, row = written(seen_of())
    assert (kind, row.kind, row.covered, row.left_reason, row.counted) == ("hub_ahead", "hub_ahead", True, None, True)
    assert (row.hub_changed_at, row.hub_since, row.kind_since, row.changed_at) == (NOW,) * 4


def test_a_link_never_covered_or_already_left_is_neither_compared_nor_written() -> None:
    assert hub_outcomes.decide(seen_of(None), NOW) == hub_outcomes.NOTHING
    assert hub_outcomes.decide(seen_of(opened=False), NOW) == hub_outcomes.NOTHING
    closed = prior(covered=False, left_reason="closed")
    assert hub_outcomes.decide(seen_of(opened=False, prior=closed), NOW) == hub_outcomes.NOTHING
    gone = prior(covered=False, left_reason="reader")
    assert hub_outcomes.decide(seen_of(None, opened=False, prior=gone), NOW) == hub_outcomes.NOTHING


def test_an_unchanged_link_is_compared_and_not_written() -> None:
    """Not written, and still named for the booking: the comparison's row stays while the booking is behind."""
    decision = hub_outcomes.decide(seen_of(prior=prior()), NOW)
    assert decision == hub_outcomes.Decision("hub_ahead", None, (KEY, ("merged", MERGED_AT)), NIL)


@pytest.mark.parametrize(
    ("changes", "book"),
    [
        ({}, (KEY, ("merged", MERGED_AT))),  # hub_ahead
        ({"booked": ("merged", MERGED_AT)}, None),  # same
        ({"booked": ("merged", MERGED_AT + timedelta(minutes=3))}, (KEY, ("merged", MERGED_AT))),  # time
        ({"booked": ("closed", MERGED_AT)}, (KEY, ("merged", MERGED_AT))),  # differs
        ({"state": "open", "booked": ("closed", CLOSED_AT)}, (KEY, NIL)),  # booked_ended: reopened
        ({"state": "open", "booked": ("merged", MERGED_AT)}, None),  # a merge is final: the reader is behind
        ({"state": "closed", "booked": ("merged", MERGED_AT)}, None),  # likewise
        ({"own_open": False}, None),  # an adopted link of a closed task
        ({"merged_at": None}, None),  # a merge without GitHub's time: nothing to book it at
        ({"opened": False, "prior": "kept"}, None),  # the last comparison of a link whose task closed
        # ADR-2032: an end waits until the device's watch reported it, so the device saw it before the booking takes
        # the link out of its assignment; a new time of the booked end and a reopen wait for nothing
        ({"watched": "clean"}, None),
        ({"watched": None}, None),
        ({"state": "closed", "closed_at": CLOSED_AT, "watched": "clean"}, None),
        ({"state": "closed", "closed_at": CLOSED_AT, "watched": "closed"}, (KEY, ("closed", CLOSED_AT))),
        ({"watched": "clean", "booked": ("merged", MERGED_AT + timedelta(minutes=3))}, (KEY, ("merged", MERGED_AT))),
        ({"state": "open", "watched": "closed", "booked": ("closed", CLOSED_AT)}, (KEY, NIL)),
        # nor when no device's watch can report the end (`hub_outcomes.unwatched`): the device the assignment names
        # cannot open the link, or no report for more than `BOUND_S`; a missing time of the newest report waits
        ({"watched": "clean", "watch_reason": "unopened", "polled_at": NOW}, (KEY, ("merged", MERGED_AT))),
        ({"watched": "clean", "watch_reason": "pending", "polled_at": NOW}, None),
        ({"watched": "clean", "polled_at": NOW - timedelta(seconds=BOUND_S + 1)}, (KEY, ("merged", MERGED_AT))),
        ({"watched": "clean", "polled_at": NOW - timedelta(seconds=BOUND_S)}, None),
        ({"watched": "clean", "polled_at": None}, None),
        ({"watched": "clean", "watch_reason": "unopened", "as_of": None}, None),
        # only from a current reader's row (`hub_outcomes.current`): served, at most FRESH_S old, not older than the
        # booked end
        ({"as_of": None}, None),
        ({"as_of": NOW - timedelta(seconds=FRESH_S + 1)}, None),
        ({"as_of": NOW - timedelta(seconds=FRESH_S)}, (KEY, ("merged", MERGED_AT))),
        ({"state": "open", "booked": ("closed", CLOSED_AT), "booked_seen_at": NOW + timedelta(seconds=1)}, None),
        ({"state": "open", "booked": ("closed", CLOSED_AT), "booked_seen_at": NOW}, (KEY, NIL)),
    ],
)
def test_which_links_a_pass_names_for_the_booking(changes: dict[str, Any], book: Any) -> None:
    """ADR-1316 P8, second slice (`Decision.book`, `bookable`): a covered link of an open task whose kind is not `same`,
    never over a booked merge the hub does not show. Red on the first slice: no decision named a booking."""
    changes = dict(changes)
    opened = changes.pop("opened", True)
    if changes.pop("prior", None) == "kept":
        changes["prior"] = prior()
    state = changes.pop("state", "merged")
    assert hub_outcomes.decide(seen_of(state, opened=opened, **changes), NOW).book == book


def test_an_open_booking_is_booked_over_only_from_a_row_read_since_the_comparison_kept_it() -> None:
    """`hub_outcomes.current` for a booked open state, which has no time of its own: a reopen reported since the last
    pass (the comparison still keeps the booked close) changed at a time the pass does not know, so nothing is booked;
    once kept, the reader's row must be read since the pass that wrote the comparison. Red before: a reader's row that
    still showed the close was booked over the reported reopen."""
    closed = ("closed", CLOSED_AT)

    def book(**changes: Any) -> Any:
        return hub_outcomes.decide(seen_of("closed", closed_at=CLOSED_AT, **changes), NOW).book

    assert book(prior=prior(booked=closed)) is None
    kept_open = prior(changed_at=NOW - timedelta(seconds=10))
    assert book(prior=kept_open, as_of=NOW - timedelta(seconds=11)) is None
    assert book(prior=kept_open, as_of=NOW - timedelta(seconds=10)) == (KEY, closed)


def test_only_a_time_changes_keeps_the_kind_since() -> None:
    """`time` stays `time` when the booked time moves: the kind is not new, the comparison changed."""
    before = prior(kind="time", booked=("merged", MERGED_AT + timedelta(minutes=2)))
    _kind, row = written(seen_of(prior=before, booked=("merged", MERGED_AT + timedelta(minutes=5))))
    assert (row.kind, row.kind_since, row.changed_at, row.counted) == ("time", MERGED_AT, NOW, False)
    assert row.hub_since == MERGED_AT  # the hub's outcome and its time did not change


def test_a_new_hub_time_of_the_same_outcome_is_a_new_hub_since() -> None:
    """Closed, reopened, closed again: the same outcome at a new time is a new end of the hub's state."""
    before = prior(hub=("closed", CLOSED_AT))
    later = CLOSED_AT + timedelta(hours=1)
    _kind, row = written(seen_of("closed", prior=before, closed_at=later))
    assert (row.hub, row.hub_since, row.hub_changed_at, row.changed_at) == (("closed", later), NOW, NOW, NOW)
    assert (row.kind, row.kind_since) == ("hub_ahead", MERGED_AT)


def test_a_change_of_a_booked_time_or_a_task_is_a_change() -> None:
    booked_before = prior(kind="time", booked=("merged", MERGED_AT))
    _kind, row = written(seen_of(prior=booked_before, booked=("merged", MERGED_AT + timedelta(seconds=1))))
    assert row.changed_at == NOW
    _kind, row = written(seen_of(prior=prior(task_id=OTHER_TASK)))
    assert (row.task_id, row.changed_at) == (TASK, NOW)


def test_a_new_time_the_booking_was_seen_alone_is_a_change() -> None:
    """The same booked end at the same time, seen again later (`outcome_seen_at`): the kind stays, the row changes."""
    before = prior(kind="same", booked=("merged", MERGED_AT), booked_seen_at=MERGED_AT)
    kind, row = written(seen_of(prior=before, booked=("merged", MERGED_AT), booked_seen_at=NOW))
    assert (kind, row.booked_seen_at, row.changed_at, row.kind_since, row.counted) == (
        "same",
        NOW,
        NOW,
        MERGED_AT,
        False,
    )


def test_a_link_whose_task_closed_is_compared_once_more() -> None:
    """The usual end: the report books the outcome and closes the task; the last comparison is counted."""
    kind, row = written(seen_of(opened=False, prior=prior(), booked=("merged", MERGED_AT)))
    assert (kind, row.kind, row.covered, row.left_reason, row.counted) == ("same", "same", False, "closed", True)


def test_a_link_that_left_with_the_reader_is_compared_once_more_when_the_reader_is_back() -> None:
    gone = prior(covered=False, left_reason="reader")
    kind, row = written(seen_of("closed", opened=False, prior=gone, booked=("merged", MERGED_AT)))
    assert (kind, row.covered, row.left_reason, row.counted) == ("differs", False, "closed", True)


def test_a_link_whose_reader_state_is_gone_leaves_with_its_last_values() -> None:
    decision = hub_outcomes.decide(seen_of(None, prior=prior()), NOW)
    row = decision.row
    assert decision.kind is None
    assert row is not None
    assert (row.kind, row.covered, row.left_reason, row.hub) == ("hub_ahead", False, "reader", ("merged", MERGED_AT))
    assert (row.changed_at, row.counted) == (NOW, False)


def test_nothing_is_written_or_read_without_a_row() -> None:
    connection = SimpleNamespace(execute=lambda *_: pytest.fail("no statement without a row"))
    hub_outcomes.record(connection, [], NOW)  # type: ignore[arg-type]
    assert hub_outcomes.window_rows(connection, []) == []  # type: ignore[arg-type]


def test_the_job_is_registered() -> None:
    job = jobs.JOBS[4]
    assert (job.name, job.interval_seconds, job.run) == ("contexts.pr_outcomes_compare", 300.0, hub_outcomes.sweep)


# ------------------------------------------------------------------------------------------------- the job


class Clock:
    """The hub's clock, counting its reads."""

    def __init__(self, clock: Any) -> None:
        self.clock, self.reads = clock, 0

    def __call__(self) -> datetime:
        self.reads += 1
        found: datetime = self.clock()
        return found


def context_of(checkpoints: Checkpoints, *, on: bool = True) -> Any:
    hub = checkpoints.outbox.hub
    switches = Switches("local", frozenset({PR_OUTCOMES_COMPARE}) if on else frozenset())
    return SimpleNamespace(pool=hub.pool, clock=Clock(hub.clock), config=SimpleNamespace(features=switches))


COLUMNS = (
    "tag, task_id, kind, covered, left_reason, hub_outcome, hub_at, booked_outcome, booked_at, booked_seen_at,"
    " hub_changed_at, hub_since, kind_since, changed_at"
)


def kept(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    rows = checkpoints.outbox.desk.rows(f"SELECT {COLUMNS} FROM hub.pr_link_outcome_compare ORDER BY tag")
    names = [name.strip() for name in COLUMNS.split(",")]
    return [dict(zip(names, row, strict=True)) for row in rows]


def counted(checkpoints: Checkpoints) -> dict[str, int]:
    rows = checkpoints.outbox.desk.rows("SELECT kind, changes FROM hub.pr_link_outcome_compare_day")
    return {str(row[0]): int(row[1]) for row in rows}


def cycle(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = checkpoints.outbox.desk.rows("SELECT job, started_at, completed_at FROM hub.pr_link_outcome_compare_cycle")
    return [tuple(row) for row in rows]


def github(checkpoints: Checkpoints, state: str, at: datetime | None, number: int = 17) -> None:
    """The reader's row of a pull request moves to `state` at GitHub's `at`, read at the hub's time (`read_at`, from
    which the database moves the row's `changed_at`)."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = %s, merged_at = %s, closed_at = %s, read_at = %s WHERE number = %s",
        state,
        at if state == "merged" else None,
        at if state in ("merged", "closed") else None,
        checkpoints.outbox.hub.clock(),
        number,
    )


def booked(checkpoints: Checkpoints, outcome: str | None, at: datetime | None, tag: str = TAG) -> None:
    """The link's booked outcome, as a device's report or the watch's booking leaves it."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link SET outcome = %s, outcome_at = %s, outcome_seen_at = %s WHERE tag = %s",
        outcome,
        at,
        None if outcome is None else checkpoints.outbox.hub.clock(),
        tag,
    )


def close_task(checkpoints: Checkpoints, task: str) -> None:
    checkpoints.outbox.desk.execute(
        "UPDATE hub.task SET state = 'closed', status = 'completed', closed_at = now() WHERE id = %s", task
    )


def task_of(checkpoints: Checkpoints, tag: str = TAG) -> tuple[str, str]:
    [(task, session)] = checkpoints.outbox.desk.rows("SELECT task_id, session_id FROM hub.pr_link WHERE tag = %s", tag)
    return str(task), str(session)


def sweep(context: Any) -> dict[str, Any]:
    done = hub_outcomes.sweep(context)
    assert done is not None
    figures = {"walked": done.walked, "compared": done.compared, "written": done.written, "left": done.left}
    return {**figures, "cut": done.cut, **done.kinds}


@without_auto_fix
def test_a_link_from_open_to_its_booked_end_and_the_close_of_its_task(
    checkpoints: Checkpoints, core_org: CoreOrg, caplog: pytest.LogCaptureFixture
) -> None:
    """Open on both sides, merged on GitHub before anything is booked, then the usual end: the report books the merge
    and closes the task in one transaction, so the link leaves coverage - and is compared once more, its final kind
    counted; then it is written no more. A pass that changes nothing writes nothing; each complete cycle is kept."""
    caplog.set_level("INFO", logger="agent_hub.contexts")
    bound(checkpoints, core_org)
    task, _session = task_of(checkpoints)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    first = clock()
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 0, "cut": False, "same": 1}
    assert caplog.messages[-1] == (
        "contexts.pr_outcomes_compare walked=1 compared=1 written=1 left=0 booked=0 cut=0 same=1 hub_ahead=0"
        " booked_ended=0 differs=0 time=0"
    )
    [row] = kept(checkpoints)
    assert (row["task_id"], row["kind"], row["covered"], row["hub_outcome"]) == (UUID(task), "same", True, None)
    assert (row["hub_since"], row["kind_since"], row["changed_at"]) == (first,) * 3
    assert cycle(checkpoints) == [("contexts.pr_outcomes_compare", first, first)]
    clock.advance(300)
    second = clock()
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 0, "left": 0, "cut": False, "same": 1}
    assert kept(checkpoints)[0]["changed_at"] == first  # compared, nothing changed, nothing written
    assert cycle(checkpoints) == [("contexts.pr_outcomes_compare", second, second)]

    clock.advance(300)
    merged_seen = clock()
    github(checkpoints, "merged", MERGED_AT)
    assert sweep(context)["hub_ahead"] == 1
    [row] = kept(checkpoints)
    assert (row["kind"], row["hub_outcome"], row["hub_at"], row["hub_since"]) == (
        "hub_ahead",
        "merged",
        MERGED_AT,
        merged_seen,
    )
    assert row["hub_changed_at"] is not None

    clock.advance(300)
    closed_seen = clock()
    booked(checkpoints, "merged", MERGED_AT)
    close_task(checkpoints, task)
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 1, "cut": False, "same": 1}
    [row] = kept(checkpoints)
    assert (row["kind"], row["covered"], row["left_reason"], row["changed_at"]) == (
        "same",
        False,
        "closed",
        closed_seen,
    )
    assert (row["booked_outcome"], row["booked_at"], row["booked_seen_at"]) == ("merged", MERGED_AT, closed_seen)
    assert (row["hub_since"], row["kind_since"]) == (merged_seen, closed_seen)
    assert counted(checkpoints) == {"same": 2, "hub_ahead": 1}  # the difference that resolved stays counted
    clock.advance(300)
    assert sweep(context) == {"walked": 1, "compared": 0, "written": 0, "left": 0, "cut": False}
    assert kept(checkpoints)[0]["changed_at"] == closed_seen


@without_auto_fix
def test_a_booked_close_against_the_hubs_merge_is_compared_when_the_task_closes(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    bound(checkpoints, core_org)
    task, _session = task_of(checkpoints)
    context = context_of(checkpoints)
    github(checkpoints, "merged", MERGED_AT)
    assert sweep(context)["hub_ahead"] == 1
    booked(checkpoints, "closed", MERGED_AT)
    close_task(checkpoints, task)
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 1, "cut": False, "differs": 1}
    assert (kept(checkpoints)[0]["kind"], counted(checkpoints)) == ("differs", {"hub_ahead": 1, "differs": 1})


@without_auto_fix
def test_a_link_that_left_with_the_reader_gets_its_last_comparison_when_the_reader_is_back(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """`hub_ahead`; the reader throttles, so the row leaves with `reader`; meanwhile the merge is booked against the
    hub's close and the task closes; the reader is back: the next pass compares once more and counts the `differs`."""
    bound(checkpoints, core_org)
    task, _session = task_of(checkpoints)
    context = context_of(checkpoints)
    github(checkpoints, "closed", CLOSED_AT)
    assert sweep(context)["hub_ahead"] == 1
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now()"
    )
    assert sweep(context) == {"walked": 1, "compared": 0, "written": 1, "left": 1, "cut": False}
    assert (kept(checkpoints)[0]["left_reason"], kept(checkpoints)[0]["kind"]) == ("reader", "hub_ahead")
    booked(checkpoints, "merged", MERGED_AT)
    close_task(checkpoints, task)
    assert sweep(context) == {"walked": 1, "compared": 0, "written": 0, "left": 0, "cut": False}  # still throttled
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reader_reset_at = NULL"
    )
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 1, "cut": False, "differs": 1}
    [row] = kept(checkpoints)
    assert (row["kind"], row["covered"], row["left_reason"]) == ("differs", False, "closed")
    assert counted(checkpoints) == {"hub_ahead": 1, "differs": 1}
    assert sweep(context) == {"walked": 1, "compared": 0, "written": 0, "left": 0, "cut": False}


@without_auto_fix
def test_only_the_time_the_booking_was_seen_changes(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """A kept row whose booked end and kind stay while the link's `outcome_seen_at` moves is written with it."""
    bound(checkpoints, core_org)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    github(checkpoints, "merged", MERGED_AT)
    booked(checkpoints, "merged", MERGED_AT)
    assert sweep(context)["same"] == 1
    first = kept(checkpoints)[0]["booked_seen_at"]
    clock.advance(300)
    later = clock()
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link SET outcome_seen_at = %s WHERE tag = %s", later, TAG)
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 0, "cut": False, "same": 1}
    [row] = kept(checkpoints)
    assert (first, row["booked_seen_at"], row["changed_at"], row["kind"]) == (first, later, later, "same")
    assert first != later


@without_auto_fix
def test_a_reopen_and_a_new_close_are_new_ends(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    bound(checkpoints, core_org)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    github(checkpoints, "merged", MERGED_AT)
    booked(checkpoints, "closed", MERGED_AT)
    assert sweep(context)["differs"] == 1
    github(checkpoints, "open", None)  # reopened on GitHub, still booked as ended
    assert sweep(context)["booked_ended"] == 1
    booked(checkpoints, None, None)  # the device reports the reopen: the link's outcome is cleared
    assert sweep(context)["same"] == 1
    clock.advance(300)
    github(checkpoints, "closed", CLOSED_AT)
    assert sweep(context)["hub_ahead"] == 1
    [first] = kept(checkpoints)
    [(changed,)] = checkpoints.outbox.desk.rows("SELECT changed_at FROM hub.core_pull WHERE number = 17")
    assert first["hub_changed_at"] == changed  # the reader row's change when the hub first saw this end
    clock.advance(300)
    github(checkpoints, "closed", CLOSED_AT + timedelta(hours=1))  # reopened and closed again between two passes
    assert sweep(context)["hub_ahead"] == 1
    [row] = kept(checkpoints)
    [(changed,)] = checkpoints.outbox.desk.rows("SELECT changed_at FROM hub.core_pull WHERE number = 17")
    assert (row["hub_at"], row["hub_since"] > first["hub_since"]) == (CLOSED_AT + timedelta(hours=1), True)
    assert (row["hub_changed_at"], row["hub_changed_at"] > first["hub_changed_at"]) == (changed, True)


@without_auto_fix
def test_nothing_runs_while_the_switch_is_off(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    bound(checkpoints, core_org)
    assert hub_outcomes.sweep(context_of(checkpoints, on=False)) is None
    assert (kept(checkpoints), cycle(checkpoints)) == ([], [])


@without_auto_fix
@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now()",
        "UPDATE hub.core_repo SET read_failure = 'rate_limited', read_failure_at = now()",
        "UPDATE hub.core_repo SET read_error = 'forbidden'",
        "UPDATE hub.core_repo SET unlisted_at = now()",
        "UPDATE hub.core_repo SET coordinated = false",
        "UPDATE hub.pr_link_watch SET number = number + 1",  # a pull request the records do not tie to the task
        "UPDATE hub.pr_link SET session_id = NULL, linked_by = task_id",  # a person's link, which nothing books
    ],
)
def test_a_link_outside_the_covered_conditions_is_not_compared(
    checkpoints: Checkpoints, core_org: CoreOrg, change: str
) -> None:
    """The conditions under which the watch serves the reader's state, and the links a session made; no device
    fallback and no read (ADR-1316 section 5)."""
    bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute(change)
    assert sweep(context_of(checkpoints)) == {"walked": 1, "compared": 0, "written": 0, "left": 0, "cut": False}
    assert kept(checkpoints) == []


@without_auto_fix
def test_a_link_whose_reader_state_goes_leaves_coverage_with_its_last_kind(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    bound(checkpoints, core_org)
    context = context_of(checkpoints)
    github(checkpoints, "merged", MERGED_AT)
    assert sweep(context)["hub_ahead"] == 1
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET read_error = 'forbidden'")
    assert sweep(context) == {"walked": 1, "compared": 0, "written": 1, "left": 1, "cut": False}
    [row] = kept(checkpoints)
    assert (row["kind"], row["covered"], row["left_reason"]) == ("hub_ahead", False, "reader")
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET read_error = NULL")  # served again, task open: covered
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 0, "cut": False, "hub_ahead": 1}
    assert (kept(checkpoints)[0]["covered"], kept(checkpoints)[0]["left_reason"]) == (True, None)


@without_auto_fix
def test_a_pull_request_tied_to_another_task_is_not_compared(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    core_pull_row(checkpoints, repo_id, 17)
    scene(checkpoints)
    other, _session = checkpoints.outbox.session()
    tied(checkpoints, repo_id, other)
    assert report(checkpoints, item("checking", key=None, reason="pending", pull=named()))[0] == 200
    assert sweep(context_of(checkpoints)) == {"walked": 1, "compared": 0, "written": 0, "left": 0, "cut": False}


@without_auto_fix
def test_an_adopted_link_is_compared_for_the_task_that_watches_it(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """A closed task's link that an open task worked on (`pr_involvement`) is watched for that task, so it stays
    covered, with the watching task kept; the change of the task is a change of the row."""
    repo_id, _updated = bound(checkpoints, core_org)
    task, _session = task_of(checkpoints)
    context = context_of(checkpoints)
    assert sweep(context)["same"] == 1
    adopter, session = checkpoints.outbox.session()
    tied(checkpoints, repo_id, adopter)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT %s, wg_id, epoch, tag, %s, %s, 'pushed', %s, now(), now() FROM hub.pr_link WHERE tag = %s",
        new_id(),
        adopter,
        session,
        "A" * 379,
        TAG,
    )
    close_task(checkpoints, task)
    checkpoints.outbox.hub.clock.advance(300)
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 0, "cut": False, "same": 1}
    [row] = kept(checkpoints)
    assert (row["task_id"], row["covered"], row["changed_at"]) == (UUID(adopter), True, checkpoints.outbox.hub.clock())


@without_auto_fix
def test_a_link_removed_with_its_pull_request_link_takes_its_row_along(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    bound(checkpoints, core_org)
    assert sweep(context_of(checkpoints))["same"] == 1
    checkpoints.outbox.desk.execute("DELETE FROM hub.pr_link WHERE tag = %s", TAG)
    assert kept(checkpoints) == []
    [(found,)] = checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.row_history WHERE table_name = 'pr_link_outcome_compare' AND op = 'delete'"
    )
    assert found == 1  # E-66: the history trigger kept the removed row


@without_auto_fix
def test_the_day_of_a_count_is_the_utc_day(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """Shortly after midnight at UTC+02:00 it is still the day before at UTC: the count goes to the UTC day."""
    bound(checkpoints, core_org)
    task, _session = task_of(checkpoints)
    [(wg,)] = checkpoints.outbox.desk.rows("SELECT wg_id FROM hub.pr_link WHERE tag = %s", TAG)
    late = datetime(2026, 12, 24, 0, 30, tzinfo=timezone(timedelta(hours=2)))
    row = Row((wg, 1, TAG), UUID(task), "same", True, None, NIL, NIL, None, None, late, late, late, True)
    with transaction(checkpoints.outbox.hub.pool) as connection:
        hub_outcomes.record(connection, [row], late)
    [(day,)] = checkpoints.outbox.desk.rows("SELECT day FROM hub.pr_link_outcome_compare_day")
    assert day == date(2026, 12, 23)


def core_pull_row(checkpoints: Checkpoints, repo_id: str, number: int) -> None:
    """An open reader row of pull request `number` (as `test_pr_watch_pull.core_pull` for another number)."""
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'a title', 'someone', false, 'open', 'develop', 'feature', %s, %s, %s, 'waiting', true, false, false, %s,"
        " 'read')",
        new_id(),
        checkpoints.scene.org,
        repo_id,
        number,
        HEAD,
        now,
        now,
        now,
    )


def two_links(checkpoints: Checkpoints, core_org: CoreOrg, *, covered_first: bool, reported_first: str) -> str:
    """Two links of one task, one of them covered: the one that sorts first when `covered_first`; the watch row of
    `reported_first` (`first` or `last` by the primary key) is written first. The tag of the covered link."""
    core_org(str(checkpoints.scene.org))
    repo_id = core_repo(checkpoints)
    task, session = scene(checkpoints)
    assert device_link(checkpoints, session, tag=OTHER, sealed=sealed(task, f"device:{session}", tag=OTHER))[0] == 200
    [(low,)] = checkpoints.outbox.desk.rows(
        "SELECT tag FROM hub.pr_link WHERE tag IN (%s, %s) ORDER BY tag LIMIT 1", TAG, OTHER
    )
    high = OTHER if low == TAG else TAG
    covered = low if covered_first else high
    number = 17 if covered == TAG else 18
    core_pull_row(checkpoints, repo_id, number)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', now())",
        new_id(),
        checkpoints.scene.org,
        repo_id,
        number,
        task,
    )
    for tag in (low, high) if reported_first == "first" else (high, low):
        extra = {"pull": named(number)} if tag == covered else {}
        assert report(checkpoints, item("checking", key=None, reason="pending", tag=tag, **extra))[0] == 200
    return str(covered)


@without_auto_fix
def test_a_pass_walks_every_window(
    checkpoints: Checkpoints, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows of `PAGE` watch rows by their primary key, the next one after the last key of the window, also when
    the window held no covered link: a covered link that sorts after an uncovered one is compared in the same pass."""
    covered = two_links(checkpoints, core_org, covered_first=False, reported_first="first")
    monkeypatch.setattr(hub_outcomes, "PAGE", 1)
    done = sweep(context_of(checkpoints))
    assert done == {"walked": 2, "compared": 1, "written": 1, "left": 0, "cut": False, "same": 1}
    assert [row["tag"] for row in kept(checkpoints)] == [covered]


@without_auto_fix
def test_the_next_window_begins_after_the_last_key_of_the_window(
    checkpoints: Checkpoints, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three watch rows in windows of two: the second window holds the third row alone, so every row is walked once."""
    two_links(checkpoints, core_org, covered_first=True, reported_first="first")
    task, session = task_of(checkpoints)
    assert device_link(checkpoints, session, tag=THIRD, sealed=sealed(task, f"device:{session}", tag=THIRD))[0] == 200
    assert report(checkpoints, item("checking", key=None, reason="pending", tag=THIRD))[0] == 200
    monkeypatch.setattr(hub_outcomes, "PAGE", 2)
    assert sweep(context_of(checkpoints))["walked"] == 3


@without_auto_fix
def test_a_window_takes_the_keys_in_their_order(
    checkpoints: Checkpoints, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watch row that sorts last was written first: a window of one key still takes the first key, so the covered
    link that sorts first is compared (`_KEYS` orders by the primary key)."""
    covered = two_links(checkpoints, core_org, covered_first=True, reported_first="last")
    monkeypatch.setattr(hub_outcomes, "PAGE", 1)
    assert sweep(context_of(checkpoints))["same"] == 1
    assert [row["tag"] for row in kept(checkpoints)] == [covered]


@without_auto_fix
def test_a_cut_pass_goes_on_where_it_stopped(
    checkpoints: Checkpoints, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """At most `MAX_PAGES` windows a pass; the next pass goes on after the last key, and after the last watch row the
    pass after it starts over. The complete cycle runs from the pass that began it to the pass that ended it."""
    caplog.set_level("INFO", logger="agent_hub.contexts")
    covered = two_links(checkpoints, core_org, covered_first=False, reported_first="first")
    monkeypatch.setattr(hub_outcomes, "PAGE", 1)
    monkeypatch.setattr(hub_outcomes, "MAX_PAGES", 1)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    began = clock()
    assert sweep(context) == {"walked": 1, "compared": 0, "written": 0, "left": 0, "cut": True}
    assert caplog.messages[-1].startswith(
        "contexts.pr_outcomes_compare walked=1 compared=0 written=0 left=0 booked=0 cut=1 "
    )
    assert cycle(checkpoints) == []
    clock.advance(300)
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 1, "left": 0, "cut": True, "same": 1}
    clock.advance(300)
    ended = clock()
    assert sweep(context) == {"walked": 0, "compared": 0, "written": 0, "left": 0, "cut": False}
    assert cycle(checkpoints) == [("contexts.pr_outcomes_compare", began, ended)]
    clock.advance(300)
    again = clock()  # the next cycle begins with this pass
    assert sweep(context) == {"walked": 1, "compared": 0, "written": 0, "left": 0, "cut": True}
    assert [row["tag"] for row in kept(checkpoints)] == [covered]
    clock.advance(300)
    assert sweep(context) == {"walked": 1, "compared": 1, "written": 0, "left": 0, "cut": True, "same": 1}
    clock.advance(300)
    assert sweep(context)["cut"] is False
    assert cycle(checkpoints) == [("contexts.pr_outcomes_compare", again, clock())]


@without_auto_fix
def test_a_pass_reads_the_clock_once(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    two_links(checkpoints, core_org, covered_first=True, reported_first="first")
    context = context_of(checkpoints)
    sweep(context)
    assert context.clock.reads == 1


@without_auto_fix
def test_a_second_hub_process_neither_waits_nor_writes(
    checkpoints: Checkpoints, core_org: CoreOrg, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="agent_hub.contexts")
    bound(checkpoints, core_org)
    pool = checkpoints.outbox.hub.pool
    with pool.connection() as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (hub_outcomes.LOCK_KEY,))
        holder.commit()
        started = time.monotonic()
        assert hub_outcomes.sweep(context_of(checkpoints)) is None
        assert time.monotonic() - started < 1.0
        holder.execute("SELECT pg_advisory_unlock(%s)", (hub_outcomes.LOCK_KEY,))
        holder.commit()
    assert caplog.messages[-1] == "contexts.pr_outcomes_compare skipped=locked"
    assert (kept(checkpoints), cycle(checkpoints)) == ([], [])
    assert sweep(context_of(checkpoints))["same"] == 1  # the lock was given back
