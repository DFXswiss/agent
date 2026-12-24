"""U-HUB-contexts (ADR-1316 work package P8, second slice): while the switch `pr_outcomes_book` is on, the comparison's
pass books the hub's own outcome of a covered link (`agent_hub.tasks.hub_booking`), and the device's report of a link
the hub booked is counted per day as agreeing or differing instead of written (`agent_hub.tasks.completion.report`)
while the link stays covered, and taken again once it left coverage, except over a merge the hub booked. While it is
off, the device's report books as before.

Red on the first slice: the hub booked nothing from its own state - every outcome of a session's link came from the
device's report or the watch's booking of a merge at its own time of the read - and a device's report always overwrote
the link's outcome.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts.watch import BOUND_S
from agent_hub.crypto.encoding import format_time
from agent_hub.features import PR_OUTCOMES_BOOK, PR_OUTCOMES_COMPARE, Switches
from agent_hub.pulls.device_pull import FRESH_S
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion, hub_booking, hub_outcomes, obligations
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_hub_outcomes import CLOSED_AT, MERGED_AT, booked, close_task, github, task_of
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_outcomes import idle
from tests.platform.hub.contexts.test_pr_watch_pull import CoreOrg, bound, core_org
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org"]

TARGET = "/v1/device/pr-outcomes"


@pytest.fixture(autouse=True)
def fresh_cursors() -> Iterator[None]:
    """Every test starts its passes at the first watch row (`hub_outcomes.CURSORS` is per hub process)."""
    hub_outcomes.CURSORS.clear()
    yield
    hub_outcomes.CURSORS.clear()


def context_of(checkpoints: Checkpoints, *, book: bool = True, compare: bool = True) -> Any:
    """A job context with the comparison and the booking each on or off."""
    hub = checkpoints.outbox.hub
    on = frozenset(name for name, wanted in ((PR_OUTCOMES_COMPARE, compare), (PR_OUTCOMES_BOOK, book)) if wanted)
    return SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=Switches("local", on)))


def link_of(checkpoints: Checkpoints) -> tuple[Any, Any, Any]:
    desk = checkpoints.outbox.desk
    [row] = desk.rows("SELECT outcome, outcome_at, outcome_seen_at FROM hub.pr_link WHERE tag = %s", TAG)
    return row[0], row[1], row[2]


def booking_of(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    rows = checkpoints.outbox.desk.rows("SELECT outcome, outcome_at, booked_at FROM hub.pr_link_outcome_booking")
    return [tuple(row) for row in rows]


def reports_counted(checkpoints: Checkpoints) -> dict[str, int]:
    rows = checkpoints.outbox.desk.rows("SELECT kind, items FROM hub.pr_link_outcome_report_day")
    return {str(row[0]): int(row[1]) for row in rows}


def device_report(checkpoints: Checkpoints, session: str, outcome: str, at: datetime) -> dict[str, Any]:
    """The device reports the link's outcome through the route (the test hub has every switch on)."""
    checkpoints.outbox.hub.clock.advance(1)
    body = {"items": [{"session_id": session, "epoch": 1, "tag": TAG, "outcome": outcome, "at": format_time(at)}]}
    status, found = error(checkpoints.client().post(TARGET, json=body))
    assert status == 200, found
    return dict(found)


def outcome_audits(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    return [(row[0], row[2], row[3]) for row in audit_rows(checkpoints.outbox.desk, "pr.outcome")]


def ended(checkpoints: Checkpoints, state: str, at: datetime) -> None:
    """GitHub's end in the reader's row, and the device's watch reported it (`hub.pr_link_watch.state`): the booking of
    an end waits for that report (ADR-2032, `hub_outcomes.seen_end`)."""
    github(checkpoints, state, at)
    watch_reported(checkpoints, state)


def watch_reported(checkpoints: Checkpoints, state: str) -> None:
    """The device's watch reported the hub's state `state` of the link."""
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link_watch SET state = %s WHERE tag = %s", state, TAG)


# ------------------------------------------------------------------------------------------------- the booking


@without_auto_fix
def test_the_pass_books_the_hubs_merge_once_audited_as_the_hub(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """GitHub's merge in the reader's state, nothing booked: the pass books it at GitHub's time, keeps the booking and
    audits the change with the hub as actor; the next pass finds the same outcome and books nothing."""
    bound(checkpoints, core_org)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    ended(checkpoints, "merged", MERGED_AT)
    now = clock()
    done = hub_outcomes.sweep(context)
    assert done is not None
    assert (done.booked, done.tried, done.kinds["hub_ahead"]) == (1, 1, 1)
    assert link_of(checkpoints) == ("merged", MERGED_AT, now)
    assert booking_of(checkpoints) == [("merged", MERGED_AT, now)]
    assert outcome_audits(checkpoints) == [("hub", TAG, {"epoch": 1, "outcome": "merged"})]
    clock.advance(300)
    again = hub_outcomes.sweep(context)
    assert again is not None
    assert (again.booked, again.tried, again.kinds["same"]) == (0, 0, 1)
    assert len(outcome_audits(checkpoints)) == 1


@without_auto_fix
def test_the_booking_switch_alone_runs_the_pass(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """One switch: with `pr_outcomes_book` on and `pr_outcomes_compare` off the pass runs and books; with both off it
    does not run."""
    bound(checkpoints, core_org)
    ended(checkpoints, "merged", MERGED_AT)
    assert hub_outcomes.sweep(context_of(checkpoints, book=False, compare=False)) is None
    assert booking_of(checkpoints) == []
    now = checkpoints.outbox.hub.clock()
    done = hub_outcomes.sweep(context_of(checkpoints, compare=False))
    assert done is not None
    assert (done.booked, done.tried) == (1, 1)
    assert booking_of(checkpoints) == [("merged", MERGED_AT, now)]


@without_auto_fix
@pytest.mark.parametrize(("state", "at"), [("merged", MERGED_AT), ("closed", CLOSED_AT)])
def test_an_end_is_booked_only_once_the_devices_watch_reported_it(
    checkpoints: Checkpoints, core_org: CoreOrg, state: str, at: datetime
) -> None:
    """ADR-2032: a booked end takes the link out of the watch's assignment, and the device that reads nothing of a
    covered link at GitHub learns the end only there - so the pass books an end only once the link's watch row shows it.
    Red before: the pass booked the reader's end at once, and in about one pass of five before the device's watch had
    seen it, so the device never reported the merge and its review facts."""
    bound(checkpoints, core_org)
    context = context_of(checkpoints)
    github(checkpoints, state, at)
    waiting = hub_outcomes.sweep(context)
    assert waiting is not None
    assert (waiting.booked, waiting.tried, waiting.kinds["hub_ahead"], link_of(checkpoints)[0]) == (0, 0, 1, None)
    watch_reported(checkpoints, state)
    checkpoints.outbox.hub.clock.advance(300)
    github(checkpoints, state, at)  # the reader read the row again: it is current (`hub_outcomes.current`)
    done = hub_outcomes.sweep(context)
    assert done is not None
    assert (done.booked, link_of(checkpoints)[:2]) == (1, (state, at))


@without_auto_fix
@pytest.mark.parametrize("watch", ["unopened", "silent"])
def test_an_end_no_devices_watch_can_report_is_booked_by_the_hub_alone(
    checkpoints: Checkpoints, core_org: CoreOrg, watch: str
) -> None:
    """The task changed its device: the device its assignment names reports that it cannot open the link (`unopened`),
    or no device reports the link for more than `BOUND_S` (`silent`). The hub booked the reopen of the link's booked
    close, so the device's report is held (`completion._HELD`); the pass books the merge from the current reader's row
    alone, and the device's report of the same merge is counted, never written. Red before: the pass waited for a
    watch report no device could make, and the device's report stayed held without bound."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    booked(checkpoints, "closed", CLOSED_AT)
    github(checkpoints, "open", None)  # reopened: the hub books the reopen, which waits for no report
    reopened = hub_outcomes.sweep(context)
    assert reopened is not None
    assert (reopened.booked, link_of(checkpoints)[0], len(booking_of(checkpoints))) == (1, None, 1)
    kept = hub_outcomes.sweep(context)  # the comparison keeps the booked open state (`hub_outcomes.current`)
    assert kept is not None
    assert (kept.booked, kept.kinds["same"]) == (0, 1)
    clock.advance(1)
    if watch == "unopened":
        checkpoints.outbox.desk.execute(
            "UPDATE hub.pr_link_watch SET reason = 'unopened', polled_at = %s WHERE tag = %s", clock(), TAG
        )
    else:
        clock.advance(BOUND_S + 1)
    github(checkpoints, "merged", MERGED_AT)  # the reader's row is current (`hub_outcomes.current`)
    done = hub_outcomes.sweep(context)
    assert done is not None
    assert (done.booked, link_of(checkpoints)[:2]) == (1, ("merged", MERGED_AT))
    device_report(checkpoints, session, "merged", MERGED_AT)
    assert reports_counted(checkpoints) == {"agrees": 1}
    assert [audit[0] for audit in outcome_audits(checkpoints)] == ["hub", "hub"]


@without_auto_fix
def test_a_new_time_of_the_same_outcome_is_booked_unaudited_and_keeps_when_it_was_seen(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """The watch booked the merge at its own time of the read (`time`): the hub's booking takes GitHub's time, keeps
    `outcome_seen_at` and audits nothing, since the outcome did not change."""
    bound(checkpoints, core_org)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    github(checkpoints, "merged", MERGED_AT)
    booked(checkpoints, "merged", MERGED_AT + timedelta(minutes=3))
    seen = link_of(checkpoints)[2]
    clock.advance(60)
    done = hub_outcomes.sweep(context)
    assert done is not None
    assert (done.booked, done.kinds["time"]) == (1, 1)
    assert link_of(checkpoints) == ("merged", MERGED_AT, seen)
    assert outcome_audits(checkpoints) == []


@without_auto_fix
def test_a_reopen_the_hub_shows_is_booked_open_but_never_over_a_merge(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """Booked `closed`, open again in the reader's state: booked open (`outcome` cleared), audited `open`. Booked
    `merged`, shown open or closed: nothing is booked - a merge is final, the reader is behind - while the comparison
    still counts the kind."""
    bound(checkpoints, core_org)
    context = context_of(checkpoints)
    booked(checkpoints, "closed", CLOSED_AT)
    github(checkpoints, "open", None)  # read after the close was booked (`hub_outcomes.current`)
    done = hub_outcomes.sweep(context)
    assert done is not None
    assert (done.booked, done.kinds["booked_ended"]) == (1, 1)
    assert link_of(checkpoints) == (None, None, None)
    assert outcome_audits(checkpoints) == [("hub", TAG, {"epoch": 1, "outcome": "open"})]
    booked(checkpoints, "merged", MERGED_AT)
    for state, at in (("open", None), ("closed", CLOSED_AT)):
        github(checkpoints, state, at)
        found = hub_outcomes.sweep(context)
        assert found is not None
        assert (found.booked, found.tried) == (0, 0)
        assert link_of(checkpoints)[:2] == ("merged", MERGED_AT)


@without_auto_fix
def test_nothing_is_booked_while_the_booking_is_off_or_the_task_is_closed(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    bound(checkpoints, core_org)
    task, _session = task_of(checkpoints)
    github(checkpoints, "merged", MERGED_AT)
    off = hub_outcomes.sweep(context_of(checkpoints, book=False))
    assert off is not None
    assert (off.booked, off.tried, off.kinds["hub_ahead"]) == (0, 0, 1)
    assert (link_of(checkpoints)[0], booking_of(checkpoints)) == (None, [])
    # the task closed between the window's read and the booking: the booking reads it again under the task's lock
    close_task(checkpoints, task)
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection, connection.transaction():
        [(wg,)] = connection.execute("SELECT wg_id FROM hub.pr_link WHERE tag = %s", (TAG,)).fetchall()
        assert not hub_booking.book(connection, (wg, 1, TAG), ("merged", MERGED_AT), hub.clock(), Effects())
    assert (link_of(checkpoints)[0], booking_of(checkpoints), outcome_audits(checkpoints)) == (None, [], [])


@without_auto_fix
def test_a_pass_tries_at_most_book_max(
    checkpoints: Checkpoints, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`BOOK_MAX` bounds the bookings tried in one pass; the rest wait for the next one."""
    bound(checkpoints, core_org)
    monkeypatch.setattr(hub_outcomes, "BOOK_MAX", 0)
    ended(checkpoints, "merged", MERGED_AT)
    done = hub_outcomes.sweep(context_of(checkpoints))
    assert done is not None
    assert (done.booked, done.tried, link_of(checkpoints)[0]) == (0, 0, None)
    monkeypatch.setattr(hub_outcomes, "BOOK_MAX", 1)
    later = hub_outcomes.sweep(context_of(checkpoints))
    assert later is not None
    assert (later.booked, later.tried, link_of(checkpoints)[0]) == (1, 1, "merged")


@without_auto_fix
def test_a_booked_merge_of_a_device_link_waits_for_its_review_facts(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """ADR-1153 as for the watch's booking: the device reads the review facts at the merged head, so the hub's merge
    keeps an idle task open until they arrive - the absence of facts is never taken as clean reviews."""
    bound(checkpoints, core_org)
    task, session = task_of(checkpoints)
    idle(checkpoints, task, session)
    ended(checkpoints, "merged", MERGED_AT)
    done = hub_outcomes.sweep(context_of(checkpoints))
    assert done is not None
    assert done.booked == 1
    [(state,)] = checkpoints.outbox.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)
    assert state != "closed"
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert obligations.waits_for_facts(connection, {UUID(task)}) == {UUID(task)}


@without_auto_fix
def test_a_booking_that_ends_the_last_pull_request_completes_its_task(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """The rule of the task is applied in the booking's transaction: an idle task whose only link the hub books
    `closed` is completed."""
    bound(checkpoints, core_org)
    task, session = task_of(checkpoints)
    idle(checkpoints, task, session)
    ended(checkpoints, "closed", CLOSED_AT)
    done = hub_outcomes.sweep(context_of(checkpoints))
    assert done is not None
    assert done.booked == 1
    [(state,)] = checkpoints.outbox.desk.rows("SELECT state FROM hub.task WHERE id = %s", task)
    assert state == "closed"


@without_auto_fix
def test_the_booking_books_nothing_for_a_gone_link_or_one_booked_otherwise_since(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """A link gone before the booking reads its task books nothing; so does one whose booked outcome is no longer the
    one the pass decided over (`over`: a device's report in between)."""
    bound(checkpoints, core_org)
    hub = checkpoints.outbox.hub
    with hub.pool.connection() as connection, connection.transaction():
        [(wg,)] = connection.execute("SELECT wg_id FROM hub.pr_link WHERE tag = %s", (TAG,)).fetchall()
        gone = (wg, 1, "Z" * 42 + "A")
        assert not hub_booking.book(connection, gone, ("closed", CLOSED_AT), hub.clock(), Effects())
        over = ("closed", CLOSED_AT)
        assert not hub_booking.book(connection, (wg, 1, TAG), ("merged", MERGED_AT), hub.clock(), Effects(), over=over)
    assert (link_of(checkpoints)[0], booking_of(checkpoints), outcome_audits(checkpoints)) == (None, [], [])


# ------------------------------------------------------------------------------------------------- a current row


@without_auto_fix
def test_a_reader_row_older_than_fresh_s_books_nothing_until_it_is_current_again(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """Review 2 of #2242: a reader's row can be behind GitHub while its reader is `ok`, so the pass books only from a
    row read or reconciled at most `FRESH_S` ago (`hub_outcomes.current`); the comparison still counts its kind. A
    complete reconciliation makes the row current again (ADR-1490). Red before: the old row's end was booked."""
    bound(checkpoints, core_org)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    ended(checkpoints, "merged", MERGED_AT)
    clock.advance(FRESH_S + 1)
    old = hub_outcomes.sweep(context)
    assert old is not None
    assert (old.booked, old.tried, old.kinds["hub_ahead"], link_of(checkpoints)[0]) == (0, 0, 1, None)
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", clock())
    current = hub_outcomes.sweep(context)
    assert current is not None
    assert (current.booked, link_of(checkpoints)[:2]) == (1, ("merged", MERGED_AT))


@without_auto_fix
def test_a_reader_row_older_than_a_reported_close_books_no_reopen_over_it(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """Review 2 of #2242: the device reported the close after the reader last read the row, which still shows the pull
    request open - the pass books nothing over the newer report and tries nothing; once the reader read the row again,
    it books what the row shows, as before. Red before: the stale open row was booked as a reopen over the close."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    context = context_of(checkpoints)
    device_report(checkpoints, session, "closed", CLOSED_AT)
    stale = hub_outcomes.sweep(context)
    assert stale is not None
    assert (stale.booked, stale.tried, stale.kinds["booked_ended"]) == (0, 0, 1)
    assert link_of(checkpoints)[:2] == ("closed", CLOSED_AT)
    github(checkpoints, "open", None)  # read again after the report: open at GitHub
    current = hub_outcomes.sweep(context)
    assert current is not None
    assert (current.booked, link_of(checkpoints)) == (1, (None, None, None))


@without_auto_fix
def test_a_reader_row_older_than_a_reported_reopen_books_no_close_over_it(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """Review 2 of #2242: the close is booked and kept by the comparison, then the device reports a reopen; the reader's
    row still shows the close. The pass that finds the reopen books nothing (its time is unknown to the pass), nor the
    next while the row was read before that pass; once read again, the row is booked as before. Red before: the stale
    closed row was booked over the reported reopen."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    context = context_of(checkpoints)
    ended(checkpoints, "closed", CLOSED_AT)
    booked(checkpoints, "closed", CLOSED_AT)
    kept = hub_outcomes.sweep(context)
    assert kept is not None
    assert (kept.booked, kept.kinds["same"]) == (0, 1)
    device_report(checkpoints, session, "open", CLOSED_AT)
    for _ in range(2):
        stale = hub_outcomes.sweep(context)
        assert stale is not None
        assert (stale.booked, stale.tried, stale.kinds["hub_ahead"], link_of(checkpoints)[0]) == (0, 0, 1, None)
    again = CLOSED_AT + timedelta(minutes=5)
    github(checkpoints, "closed", again)  # read again: GitHub closed it again
    current = hub_outcomes.sweep(context)
    assert current is not None
    assert (current.booked, link_of(checkpoints)[:2]) == (1, ("closed", again))


# ------------------------------------------------------------------------------------------------- the device's report


@without_auto_fix
def test_the_report_of_a_booked_link_is_counted_never_written(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """The hub booked the merge: the device's same merge at the same second counts `agrees`, its close and its merge at
    another second count `differs`; the link keeps the hub's outcome and no device audit row is written."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    ended(checkpoints, "merged", MERGED_AT)
    assert hub_outcomes.sweep(context_of(checkpoints)) is not None
    booked_link = link_of(checkpoints)
    device_report(checkpoints, session, "merged", MERGED_AT.replace(microsecond=250000))  # the device's milliseconds
    device_report(checkpoints, session, "closed", CLOSED_AT)
    device_report(checkpoints, session, "merged", MERGED_AT + timedelta(seconds=1))
    assert reports_counted(checkpoints) == {"agrees": 1, "differs": 2}
    assert link_of(checkpoints) == booked_link
    assert [audit[0] for audit in outcome_audits(checkpoints)] == ["hub"]


@without_auto_fix
def test_a_link_the_hub_has_not_booked_takes_the_report_as_before(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    """The fallback while the switch is on: no booking of the link, so the device's report books it and counts
    nothing."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    device_report(checkpoints, session, "closed", CLOSED_AT)
    assert link_of(checkpoints)[:2] == ("closed", CLOSED_AT)
    assert (reports_counted(checkpoints), booking_of(checkpoints)) == ({}, [])
    assert outcome_audits(checkpoints) == [("device", TAG, {"epoch": 1, "outcome": "closed"})]


def throttled(checkpoints: Checkpoints) -> None:
    """The reader of the core repository throttles: the watch no longer serves the reader's state of its links."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now()"
    )


@without_auto_fix
@pytest.mark.parametrize("lost", [False, True])
def test_a_booked_link_that_left_coverage_takes_the_report_again(
    checkpoints: Checkpoints, core_org: CoreOrg, lost: bool
) -> None:
    """The hub booked a reopen; then (`lost`) its reader stops serving the state, the pass writes that the link left
    coverage and books nothing for it any more: the device's merge is taken and audited as the device's, or the task
    would wait for good. Still covered: the same report is only counted, the hub books the merge itself."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    context = context_of(checkpoints)
    booked(checkpoints, "closed", CLOSED_AT)
    github(checkpoints, "open", None)  # read after the close was booked (`hub_outcomes.current`)
    done = hub_outcomes.sweep(context)
    assert done is not None
    assert (done.booked, link_of(checkpoints)[0], len(booking_of(checkpoints))) == (1, None, 1)
    if lost:
        throttled(checkpoints)
        left = hub_outcomes.sweep(context)
        assert left is not None
        assert (left.left, left.booked) == (1, 0)
    device_report(checkpoints, session, "merged", MERGED_AT)
    if lost:
        assert (link_of(checkpoints)[:2], reports_counted(checkpoints)) == (("merged", MERGED_AT), {})
        assert outcome_audits(checkpoints)[-1] == ("device", TAG, {"epoch": 1, "outcome": "merged"})
    else:
        assert (link_of(checkpoints)[:2], reports_counted(checkpoints)) == ((None, None), {"differs": 1})
        assert [audit[0] for audit in outcome_audits(checkpoints)] == ["hub"]


@without_auto_fix
def test_a_merge_the_hub_booked_is_kept_after_the_link_left_coverage(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    """A merge is final: after the link left coverage the device's close is still only counted, never written."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    context = context_of(checkpoints)
    ended(checkpoints, "merged", MERGED_AT)
    assert hub_outcomes.sweep(context) is not None
    throttled(checkpoints)
    left = hub_outcomes.sweep(context)
    assert left is not None
    assert left.left == 1
    device_report(checkpoints, session, "closed", CLOSED_AT)
    assert (link_of(checkpoints)[:2], reports_counted(checkpoints)) == (("merged", MERGED_AT), {"differs": 1})
    assert [audit[0] for audit in outcome_audits(checkpoints)] == ["hub"]


class _Reads:
    """A device view that reads every workgroup and is a member of no organization."""

    orgs: tuple[object, ...] = ()

    def reads_wg(self, _wg: object) -> bool:
        return True


@without_auto_fix
@pytest.mark.parametrize("booking", [False, True])
def test_while_the_switch_is_off_the_report_books_a_booked_link_again(
    checkpoints: Checkpoints, core_org: CoreOrg, booking: bool
) -> None:
    """Off (`booking` false): the device's report writes the link as before, whatever the hub booked, and counts
    nothing; on: the same report is counted and the link keeps the hub's outcome."""
    bound(checkpoints, core_org)
    _task, session = task_of(checkpoints)
    ended(checkpoints, "merged", MERGED_AT)
    assert hub_outcomes.sweep(context_of(checkpoints)) is not None
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    [(device,)] = desk.rows("SELECT device_id FROM hub.session WHERE id = %s", session)
    hub.clock.advance(1)
    closed = completion.Item(session, 1, TAG, "closed", CLOSED_AT)
    view: Any = _Reads()
    with hub.pool.connection() as connection, connection.transaction():
        now = hub.clock()
        answer = completion.report(connection, view, device, [closed], now=now, effects=Effects(), booking=booking)
    assert answer["items"][0]["found"] is True
    if booking:
        assert (link_of(checkpoints)[:2], reports_counted(checkpoints)) == (("merged", MERGED_AT), {"differs": 1})
    else:
        assert (link_of(checkpoints)[:2], reports_counted(checkpoints)) == (("closed", CLOSED_AT), {})
        assert outcome_audits(checkpoints)[-1] == ("device", TAG, {"epoch": 1, "outcome": "closed"})


def test_the_agreement_of_an_item_with_the_booking() -> None:
    """`agrees`: the same outcome, a final one at the same second of GitHub's time (the device's milliseconds do not
    count); open agrees with open."""
    session = str(UUID(int=7))

    def agrees(outcome: str, at: datetime, kept: tuple[Any, Any, Any]) -> bool:
        return completion._agrees(completion.Item(session, 1, TAG, outcome, at), kept)

    assert agrees("merged", MERGED_AT.replace(microsecond=999000), ("merged", MERGED_AT, MERGED_AT))
    assert not agrees("merged", MERGED_AT + timedelta(seconds=1), ("merged", MERGED_AT, MERGED_AT))
    assert not agrees("closed", MERGED_AT, ("merged", MERGED_AT, MERGED_AT))
    assert agrees("open", MERGED_AT, (None, None, None))
    assert not agrees("open", MERGED_AT, ("closed", CLOSED_AT, CLOSED_AT))
    assert not agrees("merged", MERGED_AT, (None, None, None))
