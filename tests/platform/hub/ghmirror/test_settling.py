"""The settling time of the mirror's comparison (follow-up of ADR-2032 S3a, `agent_hub.ghmirror.compare`), on a real
PostgreSQL: only `mirror_behind` and `core_behind` that a delivery in flight explains are held; a held difference is
counted when it outlasts the settling time and counted `settled` when it returns to `equal` first; every other
difference is counted at once; the held rows are found when their hold runs out, whatever the walk's position, and
stay correct under a rebuild, a rolled-back page, a second process and a row gone underneath. Every test ends with the
check of the running totals (`conftest.totals_hold`), `held` among them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.ghmirror import compare, figures, projector, rebuild, totals
from agent_hub.pulls import github_app, reader
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.support import (
    Connection,
    Sent,
    counts,
    deliver,
    double,
    one,
    project_all,
    pull,
    retotal,
    stored,
)
from tests.platform.hub.ghmirror.test_compare import core_pull, core_repo

NOW = FIXED_NOW
SETTLE = compare.SETTLE
MIRROR_AT = 2000
"""GitHub's time of the mirror's fact of pull request 12 (epoch seconds), delivered at `NOW`."""


def ts(moment: datetime) -> int:
    """GitHub's time of a change as the double takes it: whole epoch seconds."""
    return int(moment.timestamp())


def seen(moment: datetime) -> datetime:
    """`moment` as GitHub's whole seconds."""
    return datetime.fromtimestamp(ts(moment), UTC)


def mirrored(writer: Connection) -> None:
    """The mirror holds pull request 12 of the invented repository, its fact of `MIRROR_AT`, delivered at `NOW` (so
    `gh_pull.written_at` is `NOW`)."""
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", MIRROR_AT))], NOW)


def reader_row(owner: Connection, *, changed: datetime, read: datetime, **change: Any) -> UUID:
    """The reader's row of pull request 12: GitHub's time of its change `changed`, its read at `read`."""
    hooked = core_repo(owner, "invented-org/mirror")
    found = core_pull(owner, hooked, 12, ts(changed), **change)
    owner.execute("UPDATE hub.core_pull SET read_at = %s WHERE id = %s", (read, found))
    return found


def page(writer: Connection, at: datetime, size: int = compare.PAGE) -> int:
    with writer.transaction():
        return compare.compare_page(writer, "pull", at, size)


def due(writer: Connection, at: datetime, limit: int = compare.DUE_LIMIT) -> int:
    with writer.transaction():
        return compare.due_page(writer, at, limit)


def result(writer: Connection, key: UUID) -> tuple[str, list[str], datetime | None, datetime]:
    query = "SELECT cause, fields, held_since, since FROM hub.gh_compare WHERE id = %s"
    cause, fields, held, since = one(writer, query, key)
    return str(cause), list(fields), held, since


def compared(writer: Connection) -> dict[tuple[str, str], int]:
    """The comparison's counts of `hub.gh_count`: its differences and its settled ones."""
    return {key: value for key, value in counts(writer).items() if key[0] in ("pull", "review", compare.SETTLED)}


def total(writer: Connection, figure: str, label: str, name: str) -> int:
    found = writer.execute(
        "SELECT count FROM hub.gh_total WHERE figure = %s AND label = %s AND name = %s", (figure, label, name)
    ).fetchone()
    return 0 if found is None else int(found[0])


def held_behind(writer: Connection, owner: Connection, at: datetime = NOW) -> UUID:
    """A `mirror_behind` held at `at`: the reader read a change of 10 seconds before `at` that the mirror lacks."""
    mirrored(writer)
    key = reader_row(owner, changed=at - timedelta(seconds=10), read=at, draft=True)
    page(writer, at)
    assert result(writer, key)[:3] == ("mirror_behind", ["draft"], at)
    return key


def test_the_settling_time_is_the_reader_s_reconciliation_and_two_reads() -> None:
    """The settling time of the module docstring: the reconciliation's interval, one page read and one full read of at
    most the client's timeout each, and the reader's pass; it covers the mirror's path (GitHub's 10 s for a delivery,
    the projector's pass); one constant, no setting."""
    reconciled = github_app.RECONCILE_SECONDS + 2 * github_app.TIMEOUT_SECONDS + reader.PASS_SECONDS
    assert compare.SETTLE_MAX_SECONDS == reconciled == 101.0
    assert compare.SETTLE_MAX_SECONDS >= 10 + projector.PASS_SECONDS
    assert compare.SETTLE == timedelta(seconds=101)
    assert compare.HELD == {"mirror_behind", "core_behind"}


@pytest.mark.parametrize("cause", ["repository_unknown", "not_projected", "projection", "tie", "ended"])
def test_every_cause_that_is_not_held_is_counted_at_once(cause: str) -> None:
    """Also when called with an explanation, and also for a row that was held: the hold ends and the cause counts."""
    assert compare.settle("pull", None, cause, True, NOW) == (None, (NOW.date(), "pull", cause))
    held = ("mirror_behind", ("draft",), NOW - timedelta(seconds=5))
    assert compare.settle("pull", held, cause, True, NOW) == (None, (held[2].date(), "pull", cause))


def test_the_rule_of_a_held_cause() -> None:
    later = NOW + timedelta(seconds=30)
    held = ("mirror_behind", ("draft",), NOW)
    assert compare.settle("pull", None, "mirror_behind", True, NOW) == (NOW, None)  # a hold starts
    assert compare.settle("pull", None, "mirror_behind", False, NOW) == (None, (NOW.date(), "pull", "mirror_behind"))
    assert compare.settle("pull", held, "core_behind", True, later) == (NOW, None)  # goes on across the held causes
    assert compare.settle("pull", held, "mirror_behind", False, later) == (None, (NOW.date(), "pull", "mirror_behind"))
    assert compare.settle("pull", held, "equal", False, later) == (None, (NOW.date(), "settled", "pull"))
    at_end = NOW + SETTLE
    assert compare.settle("pull", held, "mirror_behind", True, at_end) == (NOW, None)  # not longer than it yet
    after = at_end + timedelta(microseconds=1)
    assert compare.settle("pull", held, "mirror_behind", True, after) == (None, (NOW.date(), "pull", "mirror_behind"))
    counted = ("mirror_behind", ("draft",), None)
    assert compare.settle("pull", counted, "mirror_behind", True, later) == (None, None)  # counted once already
    assert compare.settle("pull", counted, "core_behind", True, later) == (later, None)  # a new difference is held
    assert compare.settle("pull", counted, "equal", True, later) == (None, None)


def test_a_held_difference_that_returns_to_equal_is_counted_settled(writer: Connection, owner: Connection) -> None:
    key = held_behind(writer, owner)
    assert compared(writer) == {}  # held, not counted
    assert total(writer, "held", "pull", "mirror_behind") == 1
    assert total(writer, "difference", "pull", "mirror_behind") == 1
    edited = gh.pull_request(double(), pull(12, draft=True), "edited", ts(NOW - timedelta(seconds=10)))
    deliver(writer, [Sent("pull_request", edited)], NOW + timedelta(seconds=5))  # the delivery in flight arrives
    page(writer, NOW + timedelta(seconds=30))
    assert result(writer, key)[:3] == ("equal", [], None)
    assert compared(writer) == {("settled", "pull"): 1}
    assert total(writer, "held", "pull", "mirror_behind") == 0
    assert total(writer, "count", "settled", "pull") == 1
    shown = figures.measure(writer, NOW + timedelta(seconds=30))
    assert (shown.held, shown.settled, shown.found) == ((), (("pull", 1),), ())


def test_a_held_difference_that_outlasts_the_settling_time_is_counted(writer: Connection, owner: Connection) -> None:
    key = held_behind(writer, owner)
    assert due(writer, NOW + SETTLE) == 0  # not longer than the settling time yet
    assert result(writer, key)[2] == NOW
    assert due(writer, NOW + SETTLE + timedelta(seconds=1)) == 1
    cause, fields, held, since = result(writer, key)
    assert (cause, fields, held, since) == ("mirror_behind", ["draft"], None, NOW)  # `since` stays: the cause is kept
    assert compared(writer) == {("pull", "mirror_behind"): 1}
    assert one(writer, "SELECT day FROM hub.gh_count WHERE outcome = 'pull'")[0] == NOW.date()
    assert total(writer, "held", "pull", "mirror_behind") == 0
    page(writer, NOW + timedelta(minutes=5))  # the walk comes back: counted once, not again
    assert compared(writer) == {("pull", "mirror_behind"): 1}


def test_a_mirror_behind_is_counted_at_once_when_no_delivery_in_flight_explains_it(
    writer: Connection, owner: Connection
) -> None:
    """The reader's change is older than the settling time and the projector has projected every stored delivery."""
    mirrored(writer)
    key = reader_row(owner, changed=NOW - timedelta(minutes=10), read=NOW, draft=True)
    page(writer, NOW)
    assert result(writer, key)[:3] == ("mirror_behind", ["draft"], None)
    assert compared(writer) == {("pull", "mirror_behind"): 1}


@pytest.mark.parametrize(
    ("arrived", "held"),
    [
        (timedelta(minutes=-9), True),  # within one settling time after the change: it may carry it
        (timedelta(seconds=-499), True),  # exactly one settling time after the change (10 min - 101 s)
        (timedelta(minutes=-1), False),  # arrived later than one settling time after the change: it cannot
    ],
)
def test_a_waiting_delivery_explains_an_older_change_only_up_to_one_settling_time_after_it(
    writer: Connection, owner: Connection, arrived: timedelta, held: bool
) -> None:
    mirrored(writer)
    changed = NOW - timedelta(minutes=10)
    key = reader_row(owner, changed=changed, read=NOW, draft=True)
    waiting = gh.event_payload("check_run", double())
    stored(writer, Sent("check_run", waiting), seen(changed) + timedelta(minutes=10) + arrived)  # arrives, waits
    assert one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'")[0] == 1  # not projected
    page(writer, NOW)
    assert (result(writer, key)[2] is not None) is held
    assert compared(writer) == ({} if held else {("pull", "mirror_behind"): 1})


@pytest.mark.parametrize(
    ("read", "reconciled", "held"),
    [
        (NOW - timedelta(seconds=60), None, True),  # the reader has not read since the delivery arrived
        (NOW - timedelta(seconds=60), NOW - timedelta(seconds=30), True),  # nor reconciled since
        (NOW + timedelta(seconds=5), None, False),  # it read after the arrival and still holds the older fact
        (NOW - timedelta(seconds=60), NOW + timedelta(seconds=5), False),  # a reconciliation started after it
    ],
)
def test_a_core_behind_is_held_only_while_the_reader_has_not_seen_the_delivery(
    writer: Connection, owner: Connection, read: datetime, reconciled: datetime | None, held: bool
) -> None:
    mirrored(writer)  # the mirror's fact of 2000, delivered at NOW
    key = reader_row(owner, changed=datetime.fromtimestamp(1500, UTC), read=read, labels=["other"])
    owner.execute("UPDATE hub.core_repo SET reconciled_at = %s", (reconciled,))
    page(writer, NOW + timedelta(seconds=10))
    assert result(writer, key)[0] == "core_behind"
    assert (result(writer, key)[2] is not None) is held
    assert compared(writer) == ({} if held else {("pull", "core_behind"): 1})


def test_a_held_row_that_turns_to_a_cause_that_is_not_held_is_counted_at_once(
    writer: Connection, owner: Connection
) -> None:
    key = held_behind(writer, owner)
    same = datetime.fromtimestamp(MIRROR_AT, UTC)
    owner.execute("UPDATE hub.core_pull SET updated_at = %s WHERE id = %s", (same, key))
    page(writer, NOW + timedelta(seconds=30))  # the same time on both sides: a defect of a projection
    assert result(writer, key)[:3] == ("projection", ["draft"], None)
    assert compared(writer) == {("pull", "projection"): 1}
    assert (total(writer, "held", "pull", "mirror_behind"), total(writer, "held", "pull", "projection")) == (0, 0)


def test_a_held_row_whose_explanation_ends_is_counted_before_its_settling_time_ran_out(
    writer: Connection, owner: Connection
) -> None:
    key = held_behind(writer, owner)  # the reader's change 10 s before NOW
    page(writer, NOW + timedelta(seconds=60))  # still younger than the settling time: the hold goes on
    assert result(writer, key)[2] == NOW
    page(writer, NOW + timedelta(seconds=95))  # the change is older than 101 s now and nothing waits
    assert result(writer, key)[:3] == ("mirror_behind", ["draft"], None)
    assert compared(writer) == {("pull", "mirror_behind"): 1}


def test_a_hold_goes_on_across_the_two_held_causes_and_changed_fields(writer: Connection, owner: Connection) -> None:
    key = held_behind(writer, owner)
    owner.execute(
        "UPDATE hub.core_pull SET updated_at = %s, read_at = %s, labels = '{other}' WHERE id = %s",
        (datetime.fromtimestamp(1500, UTC), NOW - timedelta(seconds=60), key),
    )
    page(writer, NOW + timedelta(seconds=30))
    assert result(writer, key)[:3] == ("core_behind", ["draft", "labels"], NOW)
    assert (total(writer, "held", "pull", "mirror_behind"), total(writer, "held", "pull", "core_behind")) == (0, 1)
    assert compared(writer) == {}


def test_the_held_rows_are_found_when_their_hold_runs_out_whatever_the_walk_s_position(
    writer: Connection, owner: Connection
) -> None:
    mirrored(writer)
    hooked = core_repo(owner, "invented-org/mirror")
    first = core_pull(owner, hooked, 12, ts(NOW - timedelta(seconds=10)), draft=True)
    for number in (20, 21, 22):  # rows after it, which the walk reaches next
        core_pull(owner, hooked, number, 2000)
    assert page(writer, NOW, size=1) == 1
    assert result(writer, first)[2] == NOW
    page(writer, NOW + timedelta(seconds=30), size=1)
    position = one(writer, "SELECT after_id FROM hub.gh_position WHERE name = 'compare_pull'")[0]
    assert position is not None and UUID(str(position)) != first  # the walk has moved past the held row
    assert due(writer, NOW + SETTLE + timedelta(seconds=1)) == 1
    assert result(writer, first)[2] is None
    assert compared(writer)[("pull", "mirror_behind")] == 1


def test_a_pass_decides_at_most_due_limit_held_rows_the_oldest_first(writer: Connection, owner: Connection) -> None:
    mirrored(writer)
    hooked = core_repo(owner, "invented-org/mirror")
    keys = []
    for offset, number in ((0, 12), (20, 13), (40, 14)):  # 13 and 14 are not projected: seeded as held below
        keys.append(core_pull(owner, hooked, number, 2000))
        writer.execute(
            "INSERT INTO hub.gh_compare (id, subject, cause, fields, since, held_since)"
            " VALUES (%s, 'pull', 'mirror_behind', '{draft}', %s, %s)",
            (keys[-1], NOW + timedelta(seconds=offset), NOW + timedelta(seconds=offset)),
        )
    retotal(writer)
    later = NOW + timedelta(seconds=40) + SETTLE + timedelta(seconds=1)
    assert due(writer, later, limit=2) == 2
    assert [result(writer, key)[2] is None for key in keys] == [True, True, False]
    assert due(writer, later, limit=2) == 1
    assert due(writer, later, limit=2) == 0


def test_a_held_row_whose_pull_request_is_gone_is_counted_when_its_hold_runs_out(writer: Connection) -> None:
    """The reader's row deleted underneath, or created again under a new ID: the hold ran out unexplained."""
    gone = UUID("01a2a000-0000-7000-8000-0000000000e1")
    writer.execute(
        "INSERT INTO hub.gh_compare (id, subject, cause, fields, since, held_since)"
        " VALUES (%s, 'pull', 'core_behind', '{labels}', %s, %s)",
        (gone, NOW, NOW),
    )
    retotal(writer)
    assert due(writer, NOW + SETTLE + timedelta(seconds=1)) == 1
    assert result(writer, gone)[:3] == ("core_behind", ["labels"], None)
    assert compared(writer) == {("pull", "core_behind"): 1}
    assert due(writer, NOW + timedelta(hours=1)) == 0  # decided once


def test_a_hold_is_counted_on_the_utc_day_it_began(writer: Connection, owner: Connection) -> None:
    before_midnight = datetime(2026, 11, 21, 23, 59, 30, tzinfo=UTC)
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", MIRROR_AT))], before_midnight)
    key = reader_row(owner, changed=before_midnight - timedelta(seconds=10), read=before_midnight, draft=True)
    page(writer, before_midnight)
    assert due(writer, before_midnight + SETTLE + timedelta(seconds=1)) == 1
    assert result(writer, key)[2] is None
    assert one(writer, "SELECT day, outcome, name FROM hub.gh_count WHERE outcome = 'pull'") == (
        before_midnight.date(),
        "pull",
        "mirror_behind",
    )


def test_a_rolled_back_page_holds_nothing(writer: Connection, owner: Connection) -> None:
    mirrored(writer)
    key = reader_row(owner, changed=NOW - timedelta(seconds=10), read=NOW, draft=True)
    with writer.transaction(force_rollback=True):
        assert compare.compare_page(writer, "pull", NOW) == 1
        assert total(writer, "held", "pull", "mirror_behind") == 1
    assert writer.execute("SELECT 1 FROM hub.gh_compare WHERE id = %s", (key,)).fetchone() is None
    assert total(writer, "held", "pull", "mirror_behind") == 0


def test_a_second_comparison_decides_no_held_row(
    migrated_db: HubDatabase, writer: Connection, owner: Connection
) -> None:
    key = held_behind(writer, owner)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other, other.transaction():
        assert other.execute(compare.LOCK).fetchone() == (True,)
        assert due(writer, NOW + timedelta(hours=1)) == 0
    assert result(writer, key)[2] == NOW
    assert due(writer, NOW + timedelta(hours=1)) == 1


def test_a_rebuild_pauses_the_held_rows_and_they_are_decided_after_its_replay(
    writer: Connection, owner: Connection
) -> None:
    """A rebuild clears no row of `hub.gh_compare` and moves no total of it; a held row keeps its `held_since` while
    the comparison pauses and is decided at the first look after the replay, against the rebuilt mirror."""
    key = held_behind(writer, owner)
    before = {figure: total(writer, figure, "pull", "mirror_behind") for figure in ("held", "difference")}
    with writer.transaction():
        rebuild.request(writer, NOW)
    assert due(writer, NOW + timedelta(hours=1)) == 0  # requested: paused
    with writer.transaction():
        projector.project_one(writer, NOW)  # the start: clearing
    assert due(writer, NOW + timedelta(hours=1)) == 0
    assert result(writer, key)[2] == NOW
    assert {figure: total(writer, figure, "pull", "mirror_behind") for figure in before} == before
    project_all(writer, NOW)  # the clearing and the replay to its end
    assert due(writer, NOW + timedelta(hours=1)) == 1  # the rebuilt mirror still lacks the change: counted
    assert result(writer, key)[:3] == ("mirror_behind", ["draft"], None)
    assert compared(writer) == {("pull", "mirror_behind"): 1}


def test_the_check_of_the_totals_counts_the_held_rows_again(writer: Connection, owner: Connection) -> None:
    held_behind(writer, owner)
    with writer.transaction():
        writer.execute(totals.SNAPSHOT)
        assert totals.check(writer) == []
    writer.execute("UPDATE hub.gh_total SET count = count + 1 WHERE figure = 'held'")
    with writer.transaction():
        writer.execute(totals.SNAPSHOT)
        assert totals.check(writer) == [
            {"figure": "held", "label": "pull", "name": "mirror_behind", "total": 2, "rows": 1}
        ]
    retotal(writer)


def test_the_figures_show_the_held_and_the_settled_differences(writer: Connection) -> None:
    writer.execute(
        "INSERT INTO hub.gh_compare (id, subject, cause, fields, since, held_since) VALUES"
        " (gen_random_uuid(), 'pull', 'core_behind', '{labels}', %s, %s),"
        " (gen_random_uuid(), 'pull', 'mirror_behind', '{draft}', %s, NULL)",
        (NOW, NOW, NOW),
    )
    writer.execute(
        "INSERT INTO hub.gh_count (day, outcome, name, count) VALUES (%s, 'settled', 'pull', 7)", (NOW.date(),)
    )
    retotal(writer)
    found = figures.measure(writer, NOW)
    assert found.held == (("pull", "core_behind", 1),)
    assert found.settled == (("pull", 7),)
    assert found.differences == (("pull", "core_behind", 1), ("pull", "mirror_behind", 1))
    assert found.found == ()  # a settled count is no difference found
    shown = found.as_dict()
    assert shown["held"] == [{"subject": "pull", "cause": "core_behind", "count": 1}]
    assert shown["settled"] == [{"subject": "pull", "count": 7}]
    lines = figures.lines(found)
    assert 'agent_hub_github_mirror_differences_held{subject="pull",cause="core_behind"} 1' in lines
    assert 'agent_hub_github_mirror_differences_settled_total{subject="pull"} 7' in lines


def test_a_held_cause_is_refused_by_the_schema_for_every_other_cause(writer: Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match="gh_compare_held_cause"), writer.transaction():
        writer.execute(
            "INSERT INTO hub.gh_compare (id, subject, cause, fields, since, held_since)"
            " VALUES (gen_random_uuid(), 'pull', 'projection', '{draft}', %s, %s)",
            (NOW, NOW),
        )
