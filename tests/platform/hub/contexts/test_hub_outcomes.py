"""U-HUB-contexts (ADR-1316 work package P8, first slice): the hub derives the outcome of every covered link from its
own reader's state and keeps it beside the booked outcome with the kind of their difference, while the switch
`pr_outcomes_compare` is on (`agent_hub.tasks.hub_outcomes`, the job `contexts.pr_outcomes_compare`). It books nothing.

Red on the old state: the hub had no outcome of its own for any link; the only outcome was the device's report of its
read at GitHub (`POST /v1/device/pr-outcomes`) or the watch's booking of a merge, and nothing could tell how the two
paths differ before P8 switches the outcomes to the hub's state.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import jobs
from agent_hub.features import PR_OUTCOMES_COMPARE, Switches
from agent_hub.tasks import hub_outcomes
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG, sealed
from tests.platform.hub.contexts.test_pr_links import post as device_link
from tests.platform.hub.contexts.test_pr_watch import item, report
from tests.platform.hub.contexts.test_pr_watch_pull import CoreOrg, bound, core_org

__all__ = ["core_org"]

MERGED_AT = datetime(2026, 12, 23, 9, 30, 15, tzinfo=UTC)
CLOSED_AT = datetime(2026, 12, 23, 9, 45, 0, tzinfo=UTC)
NIL = (None, None)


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
        (("merged", None), ("merged", MERGED_AT), "time"),  # no time of the reader is never the same
    ],
)
def test_the_kind_of_a_difference(hub: Any, booked: Any, kind: str) -> None:
    assert hub_outcomes.kind_of(hub, booked) == kind
    assert kind in hub_outcomes.KINDS


def test_a_row_of_a_link_that_is_not_covered_compares_nothing() -> None:
    wg, task = UUID(int=1), UUID(int=2)
    assert hub_outcomes.compared((wg, 1, TAG, None, None, None, None, None, None)) is None
    found = hub_outcomes.compared((wg, 1, TAG, task, "merged", MERGED_AT, None, None, None))
    assert found == hub_outcomes.Compared(wg, 1, TAG, task, ("merged", MERGED_AT), NIL, "hub_ahead")


def test_recording_nothing_sends_no_statement() -> None:
    connection = SimpleNamespace(execute=lambda *_: pytest.fail("no statement for an empty window"))
    hub_outcomes.record(connection, [], MERGED_AT)  # type: ignore[arg-type]


def test_the_job_is_registered() -> None:
    job = jobs.JOBS[4]
    assert (job.name, job.interval_seconds, job.run) == ("contexts.pr_outcomes_compare", 300.0, hub_outcomes.sweep)


# ------------------------------------------------------------------------------------------------- the job


def context_of(checkpoints: Checkpoints, *, on: bool = True) -> Any:
    hub = checkpoints.outbox.hub
    switches = Switches("local", frozenset({PR_OUTCOMES_COMPARE}) if on else frozenset())
    return SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=switches))


def kept(checkpoints: Checkpoints) -> list[dict[str, Any]]:
    columns = (
        "tag, kind, hub_outcome, hub_at, booked_outcome, booked_at, hub_since, kind_since, changed_at, task_id::text"
    )
    rows = checkpoints.outbox.desk.rows(f"SELECT {columns} FROM hub.pr_link_outcome_compare ORDER BY tag")
    names = [name.strip().split("::")[0] for name in columns.split(",")]
    return [dict(zip(names, row, strict=True)) for row in rows]


def github(checkpoints: Checkpoints, state: str, at: datetime | None) -> None:
    """The reader's row of the scene's pull request moves to `state` at GitHub's `at`."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_pull SET state = %s, merged_at = %s, closed_at = %s",
        state,
        at if state == "merged" else None,
        at if state in ("merged", "closed") else None,
    )


def booked(checkpoints: Checkpoints, outcome: str | None, at: datetime | None) -> None:
    """The link's booked outcome, as a device's report or the watch's booking leaves it."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.pr_link SET outcome = %s, outcome_at = %s, outcome_seen_at = %s WHERE tag = %s",
        outcome,
        at,
        None if outcome is None else checkpoints.outbox.hub.clock(),
        TAG,
    )


@without_auto_fix
def test_the_hubs_outcome_is_kept_beside_the_booked_one(
    checkpoints: Checkpoints, core_org: CoreOrg, caplog: pytest.LogCaptureFixture
) -> None:
    """A covered link through its life: open on both sides, merged on GitHub before anything is booked, then booked
    with GitHub's time, then with another time; each change is one write, an unchanged pass writes nothing, and the
    times the hub saw its outcome and the kind are kept across passes."""
    caplog.set_level("INFO", logger="agent_hub.contexts")
    _repo_id, _updated = bound(checkpoints, core_org)
    clock, context = checkpoints.outbox.hub.clock, context_of(checkpoints)
    first = clock()
    assert hub_outcomes.sweep(context) == {"same": 1}
    [row] = kept(checkpoints)
    assert (row["tag"], row["kind"], row["hub_outcome"], row["booked_outcome"]) == (TAG, "same", None, None)
    assert (row["hub_since"], row["kind_since"], row["changed_at"]) == (first, first, first)
    assert caplog.messages[-1] == "contexts.pr_outcomes_compare same=1 hub_ahead=0 booked_ended=0 differs=0 time=0"
    clock.advance(60)
    assert hub_outcomes.sweep(context) == {"same": 1}
    assert kept(checkpoints)[0]["changed_at"] == first  # nothing changed, nothing written

    clock.advance(60)
    merged_seen = clock()
    github(checkpoints, "merged", MERGED_AT)
    assert hub_outcomes.sweep(context) == {"hub_ahead": 1}
    [row] = kept(checkpoints)
    assert (row["kind"], row["hub_outcome"], row["hub_at"], row["booked_outcome"]) == (
        "hub_ahead",
        "merged",
        MERGED_AT,
        None,
    )
    assert (row["hub_since"], row["kind_since"], row["changed_at"]) == (merged_seen, merged_seen, merged_seen)

    clock.advance(60)
    booked(checkpoints, "merged", MERGED_AT + timedelta(minutes=2))  # the watch's booking at its time of the read
    assert hub_outcomes.sweep(context) == {"time": 1}
    clock.advance(60)
    same_seen = clock()
    booked(checkpoints, "merged", MERGED_AT.replace(microsecond=0))  # the device brings GitHub's time
    assert hub_outcomes.sweep(context) == {"same": 1}
    [row] = kept(checkpoints)
    assert (row["kind"], row["booked_outcome"], row["booked_at"]) == ("same", "merged", MERGED_AT)
    # the hub's outcome did not change since it was first seen; the kind did
    assert (row["hub_since"], row["kind_since"], row["changed_at"]) == (merged_seen, same_seen, same_seen)


@without_auto_fix
def test_differences_of_outcome_and_a_reopen_are_kinds_of_their_own(
    checkpoints: Checkpoints, core_org: CoreOrg
) -> None:
    bound(checkpoints, core_org)
    context = context_of(checkpoints)
    github(checkpoints, "merged", MERGED_AT)
    booked(checkpoints, "closed", MERGED_AT)
    assert hub_outcomes.sweep(context) == {"differs": 1}
    github(checkpoints, "open", None)  # reopened on GitHub, still booked as ended
    assert hub_outcomes.sweep(context) == {"booked_ended": 1}
    booked(checkpoints, None, None)  # the device reports the reopen: the link's outcome is cleared
    assert hub_outcomes.sweep(context) == {"same": 1}
    github(checkpoints, "closed", CLOSED_AT)
    assert hub_outcomes.sweep(context) == {"hub_ahead": 1}
    assert kept(checkpoints)[0]["hub_at"] == CLOSED_AT


@without_auto_fix
def test_nothing_runs_while_the_switch_is_off(checkpoints: Checkpoints, core_org: CoreOrg) -> None:
    bound(checkpoints, core_org)
    assert hub_outcomes.sweep(context_of(checkpoints, on=False)) == {}
    assert kept(checkpoints) == []


@without_auto_fix
@pytest.mark.parametrize(
    "change",
    [
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now()",
        "UPDATE hub.core_repo SET read_failure = 'rate_limited', read_failure_at = now()",
        "UPDATE hub.core_repo SET coordinated = false",
        "UPDATE hub.pr_link_watch SET number = number + 1",  # a pull request the records do not tie to the task
        "UPDATE hub.task SET state = 'closed', status = 'completed', closed_at = now()",
        "UPDATE hub.pr_link SET session_id = NULL, linked_by = task_id",  # a person's link, which no device reports
    ],
)
def test_a_link_outside_the_covered_conditions_is_not_compared(
    checkpoints: Checkpoints, core_org: CoreOrg, change: str
) -> None:
    """The conditions under which the watch serves the reader's state: no stale reader, no untied pull request, no
    closed task and no person's link; no device fallback and no read (ADR-1316 section 5)."""
    bound(checkpoints, core_org)
    checkpoints.outbox.desk.execute(change)
    assert hub_outcomes.sweep(context_of(checkpoints)) == {}
    assert kept(checkpoints) == []


@without_auto_fix
def test_a_pass_walks_the_watch_rows_in_windows(
    checkpoints: Checkpoints, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows of `PAGE` watch rows by their primary key, the next one after the last row of the window, also when the
    window held no covered link; at most `MAX_PAGES` of them, the rest in the next pass."""
    bound(checkpoints, core_org)
    task = str(checkpoints.outbox.desk.rows("SELECT task_id FROM hub.pr_link WHERE tag = %s", TAG)[0][0])
    session = str(checkpoints.outbox.desk.rows("SELECT session_id FROM hub.pr_link WHERE tag = %s", TAG)[0][0])
    assert device_link(checkpoints, session, tag=OTHER, sealed=sealed(task, f"device:{session}", tag=OTHER))[0] == 200
    assert report(checkpoints, item("clean", key=None, tag=OTHER))[0] == 200  # a watch row with no core pull request
    monkeypatch.setattr(hub_outcomes, "PAGE", 1)
    assert hub_outcomes.sweep(context_of(checkpoints)) == {"same": 1}
    assert [row["tag"] for row in kept(checkpoints)] == [TAG]
    monkeypatch.setattr(hub_outcomes, "MAX_PAGES", 1)
    [(first,)] = checkpoints.outbox.desk.rows("SELECT tag FROM hub.pr_link_watch ORDER BY wg_id, epoch, tag LIMIT 1")
    expected = {"same": 1} if first == TAG else {}
    assert hub_outcomes.sweep(context_of(checkpoints)) == expected  # one window only
