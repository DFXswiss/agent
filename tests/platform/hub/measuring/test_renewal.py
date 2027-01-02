"""The renewal of the rows of develop that are about to be too old (ADR-2852, "The renewal between the nights"), first
the row that turned develop red on 2026-12-31: one run in time, none for a row the night or an open pull request renews,
a bounded number of tries, the rows that need a person, and nothing doubled or half done by two hubs or a restart."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.measuring import jobs, night, place, plan, publish, renewal, rules, settings, sources, store, writer
from agent_hub.measuring import signals as measuring_signals
from agent_hub.notifications import signals as worker
from agent_hub.pulls import handoff, lists, owner, reader, sync
from agent_hub.pulls import store as pulls
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.graphql import Pull
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish as publish_frames
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measuring.test_night import begun
from tests.platform.hub.measuring.test_publish import ran, took
from tests.platform.hub.measuring.test_routes import BLOB, CORE, REFUSED, listed, row, seed, setting, start, stop
from tests.platform.hub.pulls.routes.support import SHA_A, Seed

__all__ = ["seed"]
TESTS, TIMES = "test-results", "response-times"
ROW = "repository/contracts"
RUN = datetime(2026, 12, 28, 0, 20, 48, tzinfo=UTC)
"""The run of the row that turned develop red; three days later it was too old, 40 minutes before the night began."""
RED = RUN + owner.MAX_AGE
FRESH = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
NOON = datetime(2026, 12, 30, 12, 30, tzinfo=UTC)
"""Within the lead time of the row."""
HOUR = timedelta(hours=1)
LEAD = settings.RENEW_HOURS * HOUR
AGED = "UPDATE hub.core_list_row SET at = %(at)s WHERE entry = %(row)s AND branch = 'develop'"
LEADS = "UPDATE hub.measuring_setting SET renew_hours = %(hours)s"
DEVICE, SESSION = UUID(uuid7()), UUID(uuid7())


@pytest.fixture
def core(desk: Desk, seed: Seed) -> str:
    """The measured repository with the row, while every other one is fresh."""
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", CORE)
    seed.run("UPDATE hub.core_list_row SET at = %(at)s", {"at": FRESH})
    row(seed, str(found[0]), TESTS, ROW, at=RUN, duration=71.72, cores=4, result="pass")
    return str(found[0])


@pytest.fixture
def sent(desk: Desk) -> Iterator[publish_frames.MemoryPublisher]:
    recorder = publish_frames.MemoryPublisher()
    previous = publish_frames.set_publisher(recorder)
    yield recorder
    publish_frames.set_publisher(previous)


def told(desk: Desk, sent: publish_frames.MemoryPublisher) -> int:
    """How many frames told the organization's browsers since the last look that other rows need a person."""
    found = [item for item in sent.items() if item.frame == "pulls" and item.data.get("measuring") is True]
    assert all(str(item.audience.id) == desk.scene.org for item in found)
    assert all(item.data == {"org_id": desk.scene.org, "measuring": True} for item in found)
    sent.clear()
    return len(found)


def taken_over(seed: Seed) -> None:
    """The hub reads every list as its head has it now: the one of before, or the one a push changed."""
    for seen in (BLOB, "f" * 40):
        given = {"mark": lists.mark(seen), "seen": seen}
        seed.run("UPDATE hub.core_list SET blob_sha = %(mark)s WHERE seen_sha = %(seen)s", given)


def broken(connection: store.Connection, *_given: Any) -> None:
    connection.execute("SELECT 1 / 0")


def renewed(desk: Desk, now: datetime = NOON, environment: str = night.ENVIRONMENT) -> int:
    config = SimpleNamespace(features=SimpleNamespace(environment=environment))
    return renewal.renew_waiting(SimpleNamespace(pool=desk.hub.pool, clock=lambda: now, config=config))


def runs(desk: Desk) -> list[Any]:
    return desk.fleet.rows("SELECT id, night, started_by, state FROM hub.measuring_run ORDER BY created_at, id")


def rows_of(desk: Desk) -> set[tuple[str, str]]:
    """The rows of the run under way."""
    found = desk.fleet.rows(
        "SELECT r.list, r.entry FROM hub.measuring_row r JOIN hub.measuring_run m ON m.id = r.run_id"
        " WHERE m.ended_at IS NULL"
    )
    return {(item[0], item[1]) for item in found}


def measured(entry: tuple[str, str], at: datetime) -> tuple[str, str]:
    """The line of a row before and after a run in order."""
    name, now = entry[1], f"{at:%Y-%m-%dT%H:%M:%SZ}"
    if entry[0] == TESTS:
        return ran(name, "2026-12-28T00:20:48Z", "pass"), ran(name, now, "pass")
    return took(name, "2026-12-28T00:20:48Z", "10.0"), took(name, now, "12.0")


def finish(desk: Desk, now: datetime, number: int | None = 7, left_out: dict[str, list[str]] | None = None) -> UUID:
    """The run under way measures and enters every row and ends with its pull request, or waits for it without one; its
    commit does not hold the rows `left_out`."""
    with transaction(desk.hub.pool) as connection:
        found = connection.execute("SELECT id FROM hub.measuring_run WHERE ended_at IS NULL").fetchone()
        assert found is not None
        for enters in (False, True):
            for job in store.waiting(connection, 50):
                placed = store.place(connection, job.id, DEVICE, now, SESSION)
                assert placed is not None
                assert store.claim(connection, placed, UUID(uuid7()), now) == "first"
                reports = [
                    store.Report(name, entry, "a line", "pass", 12.0 if name == TIMES else None)
                    for name, entry in store.open_rows(connection, job.id)
                ]
                entered = connection.execute(
                    "SELECT list, entry FROM hub.measuring_row WHERE enter_job_id = %s", (job.id,)
                ).fetchall()
                changes = [store.Change(one[0], one[1], *measured((one[0], one[1]), now)) for one in entered]
                assert bool(changes) is enters
                assert store.finished(connection, placed, reports, now, changes)
            assert store.settle(connection, now) == [found[0]]
        if number is not None:
            again = now + HOUR
            assert store.published(
                connection, found[0], "a" * 40, number, now, text="a text", again=again, left_out=left_out
            )
    return UUID(str(found[0]))


def fail(seed: Seed, now: datetime, reason: str = rules.NO_DEVICE) -> None:
    """The run under way ends without a result."""
    given = {"now": now, "reason": reason}
    seed.run(
        "UPDATE hub.measuring_job SET state = 'unfinished', reason = %(reason)s, ended_at = %(now)s"
        " WHERE ended_at IS NULL",
        given,
    )
    seed.run(
        "UPDATE hub.measuring_run SET state = 'failed', reason = 'nothing_measured', ended_at = %(now)s"
        " WHERE ended_at IS NULL",
        given,
    )


def waiting(desk: Desk, now: datetime) -> list[tuple[str, int, str, int | None]]:
    """The rows that need a person as an event at this moment would store them."""
    with transaction(desk.hub.pool) as connection:
        found = renewal.waiting(connection, UUID(desk.scene.org), LEAD, now)
    return [(one["entry"], one["tries"], one["reason"], one["number"]) for one in found]


def shown(desk: Desk) -> list[tuple[str, str, int | None]]:
    """The rows that need a person as the page shows them."""
    return [(one["entry"], one["reason"], one["number"]) for one in listed(desk)["given_up"]["rows"]]


def test_the_row_of_2026_12_31_is_renewed_before_it_turns_develop_red(desk: Desk, seed: Seed, core: str) -> None:
    lead = RED - LEAD
    assert renewed(desk, lead - timedelta(seconds=1)) == 0
    assert renewed(desk, lead) == 1
    [run] = listed(desk)["runs"]
    assert (run["night"], run["started_by"], run["state"]) == (None, None, "measuring")
    assert run["rows"]["total"] == run["vms"]["waiting"] == 1
    assert rows_of(desk) == {(TESTS, ROW)}
    audit = "SELECT actor_kind, actor_id, target_id, detail FROM hub.audit WHERE action = 'measuring_run.start'"
    assert desk.fleet.rows(audit) == [("hub", None, run["id"], {"reason": "renewal", "rows": 1})]
    finish(desk, lead + HOUR)
    seed.pull(core, 7)
    assert renewed(desk, lead + 2 * HOUR) == 0
    assert shown(desk) == [(ROW, "to_merge", 7)]
    # a person merges it in the course of the day, and the hub reads the list
    seed.run("UPDATE hub.core_pull SET state = 'merged', merged_at = %(at)s", {"at": lead + 9 * HOUR})
    seed.run(AGED, {"at": lead + HOUR, "row": ROW})
    assert renewed(desk, RED) == 0
    assert shown(desk) == []
    old = "SELECT entry FROM hub.core_list_row WHERE branch = 'develop' AND gone_at IS NULL AND at + %s <= %s"
    assert desk.fleet.rows(old, owner.MAX_AGE, RED) == []
    assert len(runs(desk)) == 1


def test_a_row_that_is_too_old_already_is_renewed(desk: Desk, seed: Seed, core: str) -> None:
    """The hub was down in the hours before."""
    assert renewed(desk, datetime(2026, 12, 31, 6, 0, tzinfo=UTC)) == 1


def test_the_night_renews_what_is_in_time_for_it(desk: Desk, seed: Seed, core: str) -> None:
    """Its run may last until its last limit, and a person still has the time to merge it."""
    seed.run(LEADS, {"hours": 48})
    before, start = datetime(2026, 12, 30, 23, 45, tzinfo=UTC), datetime(2026, 12, 31, 1, 0, tzinfo=UTC)
    seed.run(AGED, {"at": start + 36 * HOUR - owner.MAX_AGE, "row": ROW})
    assert renewed(desk, before) == 0
    assert renewed(desk, start) == 0  # the window is open, and the next pass of the night starts its run
    assert begun(desk, start) == 1
    assert renewed(desk, start + HOUR) == 0
    assert [run[1] for run in runs(desk)] == [date(2026, 12, 31)]
    fail(seed, start + HOUR)
    assert renewed(desk, start + HOUR) == 1  # the night did not renew it
    assert (TESTS, ROW) in rows_of(desk)


def test_a_row_the_night_could_renew_too_late_is_not_left_to_it(desk: Desk, seed: Seed, core: str) -> None:
    seed.run(LEADS, {"hours": 48})
    late = datetime(2026, 12, 31, 1, 0, tzinfo=UTC) + 36 * HOUR - timedelta(seconds=1)
    seed.run(AGED, {"at": late - owner.MAX_AGE, "row": ROW})
    assert renewed(desk, datetime(2026, 12, 30, 23, 45, tzinfo=UTC)) == 1


@pytest.mark.parametrize("lead", [4, 24, 48])
@pytest.mark.parametrize(
    "begins",
    [
        datetime(2026, 12, 30, 21, 20, tzinfo=UTC),
        datetime(2027, 3, 27, 21, 20, tzinfo=UTC),
        datetime(2027, 10, 30, 21, 20, tzinfo=UTC),
    ],
    ids=["a day", "the clocks go forward", "the clocks go back"],
)
def test_a_row_that_expires_at_any_hour_of_a_day_gets_its_run(
    desk: Desk, seed: Seed, core: str, begins: datetime, lead: int
) -> None:
    """The walk of ADR-2852, over the night of a day without and with a change of the clocks: from the start of the lead
    time on the row has a run of its own, within the window of the night that of the night, or, when it has more time
    than the night needs, it is left to the night. The runs of the hours before failed; they were for other expiries, so
    they count for nothing. When the clocks go back, the second hour from two o'clock on belongs to the same night."""
    seed.run(LEADS, {"hours": lead})
    seed.run("UPDATE hub.core_list_row SET at = %(at)s", {"at": begins})
    nights: set[date | None] = set()
    for hours in range(24):
        now = begins + hours * HOUR
        due = now + lead * HOUR
        seed.run(AGED, {"at": due - owner.MAX_AGE, "row": ROW})
        clock = now.astimezone(night.ZONE).hour
        assert renewed(desk, now - timedelta(seconds=1)) == 0
        if lead == 48 and (clock >= 14 or clock < night.FROM):
            assert renewed(desk, now) == 0
            continue
        day = night.night(now)
        if day is not None and day not in nights:
            nights.add(day)
            assert renewed(desk, now) == 0
            assert begun(desk, now) == 1
        else:
            assert renewed(desk, now) == 1
        assert (TESTS, ROW) in rows_of(desk)
        fail(seed, now + timedelta(minutes=1))
    assert len(nights) == 1


@pytest.mark.parametrize(
    ("pull", "starts"),
    [
        ({"state": "open"}, 0),
        ({"state": "open", "base": "staging"}, 1),
        ({"state": "closed"}, 1),
        ({"state": "merged", "merged_at": NOON - 0.5 * HOUR}, 0),  # the hub has not read the new list yet
        ({"state": "merged", "merged_at": NOON - 2 * HOUR}, 1),  # the list did not take the row
        (None, 1),
    ],
)
def test_a_row_a_pull_request_of_a_run_renews_gets_no_second_run(
    desk: Desk, seed: Seed, core: str, pull: dict[str, Any] | None, starts: int
) -> None:
    assert begun(desk, datetime(2026, 12, 30, 1, 0, tzinfo=UTC)) == 1
    finish(desk, datetime(2026, 12, 30, 2, 0, tzinfo=UTC))
    if pull is not None:
        seed.pull(core, 7, **pull)
    assert renewed(desk) == starts


def test_a_pull_request_the_hub_has_not_read_yet_counts(desk: Desk, seed: Seed, core: str) -> None:
    assert renewed(desk) == 1
    finish(desk, NOON + HOUR)
    assert renewed(desk, NOON + 1.5 * HOUR) == 0


def test_an_open_pull_request_with_a_result_as_old_renews_nothing(desk: Desk, seed: Seed, core: str) -> None:
    assert begun(desk, datetime(2026, 12, 28, 1, 0, tzinfo=UTC)) == 1
    finish(desk, datetime(2026, 12, 28, 2, 0, tzinfo=UTC))
    seed.pull(core, 7)
    assert renewed(desk, datetime(2026, 12, 30, 14, 30, tzinfo=UTC)) == 1


def test_a_pull_request_that_repairs_the_row_renews_it(desk: Desk, seed: Seed, core: str) -> None:
    repair = {"org_id": seed.org, "repo_id": core, "list": TESTS, "entry": ROW, "number": 9}
    asked = {"asking_task_id": seed.id(), "operation_id": seed.id(), "assigned_at": seed.now}
    seed.insert("entry_repair", {**repair, **asked})
    seed.pull(core, 9)
    assert renewed(desk) == 0
    seed.run("UPDATE hub.core_pull SET state = 'closed'", {})
    assert renewed(desk) == 1


def test_a_run_that_fails_is_repeated_until_the_tries_are_used_up(desk: Desk, seed: Seed, core: str) -> None:
    now = NOON
    for tries in range(1, renewal.TRIES + 1):
        assert renewed(desk, now) == 1
        fail(seed, now + HOUR)
        assert renewed(desk, now + 1.5 * HOUR) == 0  # not at once
        now += 2 * HOUR
        assert waiting(desk, now) == ([(ROW, 3, rules.NO_DEVICE, None)] if tries == renewal.TRIES else [])
    assert renewed(desk, now) == 0
    assert renewed(desk, RED + 6 * HOUR) == 0
    assert len(runs(desk)) == renewal.TRIES
    # another row still has its own tries
    aged = "UPDATE hub.core_list_row SET at = %(at)s WHERE entry = 'long'"
    seed.run(aged, {"at": RUN})
    assert renewed(desk, now) == 1
    assert rows_of(desk) == {(TESTS, "long")}
    # a new result of the row begins a new count
    fail(seed, now)
    seed.run("UPDATE hub.core_list_row SET at = %(at)s WHERE branch = 'develop'", {"at": now})
    assert waiting(desk, now + HOUR) == []
    later = now + owner.MAX_AGE - timedelta(hours=11)
    assert renewed(desk, later) == 1
    assert (TESTS, ROW) in rows_of(desk)


def test_a_try_for_an_earlier_expiry_does_not_count(desk: Desk, seed: Seed, core: str) -> None:
    """A pull request may bring a result from before the runs that failed: they began after it, but for another
    expiry."""
    for tries in range(renewal.TRIES):
        assert renewed(desk, NOON + 2 * tries * HOUR) == 1
        fail(seed, NOON + (2 * tries + 1) * HOUR)
    newer = NOON - HOUR
    seed.run(AGED, {"at": newer, "row": ROW})
    due = newer + owner.MAX_AGE
    assert waiting(desk, due - HOUR) == []
    assert renewed(desk, due - LEAD) == 1
    assert (TESTS, ROW) in rows_of(desk)
    fail(seed, due - LEAD + HOUR)
    with transaction(desk.hub.pool) as connection:
        found = renewal.tried(connection, UUID(desk.scene.org), UUID(core), LEAD, due - HOUR)
    assert found[TESTS, ROW].tries == 1


LATE = datetime(2026, 12, 31, 3, 45, tzinfo=UTC)
"""A quarter to five in Zurich."""


def test_the_night_takes_over_from_a_renewal_without_costing_a_try(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[UUID, str]] = []
    monkeypatch.setattr(night, "hint", lambda device, kind: told.append((device, kind)))
    moved: list[tuple[str, UUID]] = []
    emitted = SimpleNamespace(emit=lambda name, run_id: moved.append((name, run_id)))
    monkeypatch.setattr(night, "signals", emitted)
    seed.run(AGED, {"at": RUN + 2 * HOUR, "row": ROW})
    before = RED - HOUR
    assert renewed(desk, before) == 1
    with transaction(desk.hub.pool) as connection:
        [job] = store.waiting(connection, 50)
        placed = store.place(connection, job.id, DEVICE, before, SESSION)
        assert placed is not None
        assert store.claim(connection, placed, UUID(uuid7()), before) == "first"
    assert begun(desk, LATE - timedelta(minutes=1)) == 0  # until then it may still end by itself
    seed.run("UPDATE hub.core_list SET seen_sha = repeat('f', 40) WHERE list = 'test-results'", {})
    assert begun(desk, LATE) == 0  # the night's own run could not be planned
    assert [run[3] for run in runs(desk)] == ["measuring"]
    seed.run("UPDATE hub.core_list SET seen_sha = %(blob)s", {"blob": BLOB})
    with monkeypatch.context() as patched:
        patched.setattr(night, "append_audit", broken)
        assert begun(desk, LATE) == 0  # neither the end of the renewal nor the night without its audit row
    assert [run[3] for run in runs(desk)] == ["measuring"]
    audit = "SELECT actor_kind, actor_id, target_id, detail FROM hub.audit WHERE action = 'measuring_run.stop'"
    assert desk.fleet.rows(audit) == []
    assert begun(desk, LATE) == 1
    ended = str(runs(desk)[0][0])
    assert desk.fleet.rows(audit) == [("hub", None, ended, {"reason": rules.NIGHT_BEGAN})]
    found = desk.fleet.rows("SELECT night, state, reason, stopped_by FROM hub.measuring_run ORDER BY created_at")
    assert [tuple(run) for run in found] == [
        (None, "failed", rules.NIGHT_BEGAN, None),
        (LATE.date(), "measuring", None, None),
    ]
    assert told == [(DEVICE, "reconcile")]
    assert moved == [(rules.MOVED, runs(desk)[0][0])]  # an open page reads the run again if it stood still
    ends = "SELECT state, reason, left_devices FROM hub.measuring_job WHERE ended_at IS NOT NULL"
    assert [tuple(one) for one in desk.fleet.rows(ends)] == [("unfinished", rules.NIGHT_BEGAN, [DEVICE])]
    assert (TESTS, ROW) in rows_of(desk)
    # the night fails as well: the row still has every one of its tries
    fail(seed, LATE + HOUR)
    now = LATE + HOUR
    for _ in range(renewal.TRIES):
        assert waiting(desk, now) == []
        assert renewed(desk, now) == 1
        fail(seed, now)
        now += HOUR
    assert waiting(desk, now) == [(ROW, 3, rules.NO_DEVICE, None)]


@pytest.mark.parametrize("held", ["by hand", "publishing", "refused"])
def test_the_night_takes_over_from_nothing_else(desk: Desk, seed: Seed, core: str, held: str) -> None:
    """Neither from a run by hand, nor from a pull request the hub is writing, nor for a night it cannot measure."""
    if held == "by hand":
        start(desk, CORE)
    else:
        assert renewed(desk) == 1
    if held == "publishing":
        finish(desk, NOON + HOUR, number=None)
    if held == "refused":
        seed.run(REFUSED, {})
    before = runs(desk)
    assert begun(desk, LATE) == 0
    assert runs(desk) == before


def test_a_run_a_person_stopped_is_not_repeated(desk: Desk, seed: Seed, core: str) -> None:
    assert renewed(desk) == 1
    stop(desk, str(runs(desk)[0][0]))
    seed.run("UPDATE hub.measuring_run SET ended_at = %(at)s", {"at": NOON + HOUR})
    assert renewed(desk, NOON + 3 * HOUR) == 0
    assert waiting(desk, NOON + 3 * HOUR) == [(ROW, 1, "stopped", None)]


@pytest.mark.parametrize("of_the_night", [False, True])
def test_a_row_whose_new_result_waits_for_its_merge_is_named(
    desk: Desk, seed: Seed, core: str, of_the_night: bool
) -> None:
    """With the pull request, before and after the row is too old, whichever run measured it."""
    if of_the_night:
        assert begun(desk, datetime(2026, 12, 30, 1, 0, tzinfo=UTC)) == 1
    else:
        assert renewed(desk, datetime(2026, 12, 30, 0, 30, tzinfo=UTC)) == 1
    measured_at = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
    finish(desk, measured_at)
    named = [(ROW, 0, "to_merge", 7)]
    assert waiting(desk, measured_at) == named  # the hub has not read the pull request yet
    seed.pull(core, 7)
    for now in (NOON, RED, RED + 6 * HOUR):
        assert waiting(desk, now) == named
    seed.run("UPDATE hub.core_pull SET state = 'merged', merged_at = %(at)s", {"at": RED})
    assert waiting(desk, RED) == []  # the list with it is read next
    seed.run("UPDATE hub.core_pull SET state = 'closed', merged_at = NULL", {})
    assert waiting(desk, NOON) == []  # the hub starts another run


def test_a_row_its_pull_request_does_not_hold_is_measured_again(desk: Desk, seed: Seed, core: str) -> None:
    """The run measured it, but the list did not take its line. Once the tries are used up it is named with that
    reason, and not as one that waits for the merge."""
    seed.pull(core, 7)
    now = NOON
    for tries in range(1, renewal.TRIES + 1):
        assert renewed(desk, now) == 1
        finish(desk, now + HOUR, left_out={TESTS: [ROW]})
        now += 2 * HOUR
        given_up = [(ROW, renewal.TRIES, renewal.NOT_TAKEN, None)]
        assert waiting(desk, now) == (given_up if tries == renewal.TRIES else [])
    assert renewed(desk, now) == 0


def test_a_result_nobody_merged_in_time_is_named_with_its_pull_request(desk: Desk, seed: Seed, core: str) -> None:
    for tries in range(renewal.TRIES):
        assert renewed(desk, NOON + 2 * tries * HOUR) == 1
        if tries < renewal.TRIES - 1:
            fail(seed, NOON + (2 * tries + 1) * HOUR)
    measured_at = NOON + 5 * HOUR
    finish(desk, measured_at)
    seed.pull(core, 7)
    old = measured_at + owner.MAX_AGE
    assert waiting(desk, old - timedelta(seconds=1)) == [(ROW, 0, "to_merge", 7)]
    assert waiting(desk, old) == [(ROW, 3, "not_merged", 7)]


def tries_failed(desk: Desk, seed: Seed, count: int) -> datetime:
    """The row is too old in 12 hours by the clock of the hub, and so many runs for it failed; the time now."""
    now = desk.hub.clock()
    seed.run(AGED, {"at": now - 60 * HOUR, "row": ROW})
    for tries in range(count):
        assert renewed(desk, now - (6 - 2 * tries) * HOUR) == 1
        fail(seed, now - (5 - 2 * tries) * HOUR)
    return now


def unfinished(seed: Seed, now: datetime) -> None:
    """Every VM of the run under way has ended without a result, and the hub has not looked at it yet."""
    ends = "UPDATE hub.measuring_job SET state = 'unfinished', reason = 'no_room', ended_at = %(now)s"
    seed.run(f"{ends} WHERE ended_at IS NULL", {"now": now})


def test_the_end_of_the_last_run_names_its_row_at_once(desk: Desk, seed: Seed, core: str) -> None:
    """No pass of the job lies in between, neither here nor in the tests below."""
    now = tries_failed(desk, seed, 2)
    assert renewed(desk, now - 2 * HOUR) == 1
    unfinished(seed, now)
    place.place_waiting(desk.hub.app.state.hub)
    assert shown(desk) == [(ROW, "no_room", None)]


def test_a_stop_names_its_row_at_once(desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher) -> None:
    now = tries_failed(desk, seed, 0)
    assert renewed(desk, now - HOUR) == 1
    sent.clear()
    stop(desk, str(runs(desk)[0][0]))
    assert shown(desk) == [(ROW, "stopped", None)]
    assert told(desk, sent) == 1


def test_a_renewal_no_device_takes_names_its_row_until_its_vm_is_there(
    desk: Desk,
    seed: Seed,
    core: str,
    sent: publish_frames.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    *,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only the time passed until then, which is no event the hub missed. A device that takes the VM and gives it back,
    however often, leaves the row where it is, and so does the start, until the device asks for the source."""
    now = tries_failed(desk, seed, 0)
    assert renewed(desk, now - renewal.PATIENT) == 1
    assert waiting(desk, now - timedelta(seconds=1)) == []
    sent.clear()
    assert renewed(desk, now) == 0
    named = [(ROW, rules.NOT_PLACED, None)]
    assert shown(desk) == named
    assert told(desk, sent) == 1
    hub = desk.hub.app.state.hub
    taken: list[store.Placement] = []

    def takes(_context: Any, job: store.Job, _until: float) -> store.Placement | None:
        with transaction(desk.hub.pool) as connection:
            found = store.place(connection, job.id, DEVICE, now, SESSION)
        assert found is not None
        taken.append(found)
        return found

    with monkeypatch.context() as patched:
        patched.setattr(worker, "queue", lambda work: work(hub))
        patched.setattr(place, "_step", lambda *_given: None)
        assert place.place_waiting(hub) == 0
        assert shown(desk) == named
        patched.setattr(place, "_step", takes)
        for _ in range(3):
            assert place.place_waiting(hub) == 1
            assert renewed(desk, now) == 0  # the job looks right while the VM is placed
            assert shown(desk) == named
            with transaction(desk.hub.pool) as connection:
                assert store.refused(connection, taken[-1], "no_room", now)
            assert shown(desk) == named
        assert place.place_waiting(hub) == 1
        claim = UUID(uuid7())
        with transaction(desk.hub.pool) as connection:
            assert store.claim(connection, taken[-1], claim, now) == "first"
        assert renewed(desk, now) == 0
        assert shown(desk) == named
        assert told(desk, sent) == 0
        with transaction(desk.hub.pool) as connection:
            assert sources.ask(connection, taken[-1], claim, now)["state"] == sources.WAITING
        measuring_signals.on_moved(rules.MOVED, {"job_id": taken[-1].job_id})
    assert shown(desk) == []
    assert told(desk, sent) == 1
    assert renewed(desk, now + timedelta(minutes=5)) == 0
    assert "no event stored" not in caplog.text


def test_a_row_whose_vm_the_hub_gave_up_stays_named_until_the_run_ends(desk: Desk, seed: Seed, core: str) -> None:
    now = tries_failed(desk, seed, 0)
    assert renewed(desk, now - renewal.PATIENT) == 1
    assert waiting(desk, now) == [(ROW, 1, rules.NOT_PLACED, None)]
    unfinished(seed, now)
    assert waiting(desk, now) == [(ROW, 1, rules.NO_DEVICE, None)]
    fail(seed, now)
    assert waiting(desk, now) == []  # the hub starts another run


def test_a_vm_the_hub_gave_up_is_named_so_at_once_while_another_one_goes_on(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub tries that VM no more, whatever the run still waits for."""
    now = tries_failed(desk, seed, 0)
    seed.run(AGED, {"at": now - 60 * HOUR, "row": "long"})
    assert renewed(desk, now - rules.NO_ROOM) == 1
    assert renewed(desk, now) == 0
    assert shown(desk) == [("long", rules.NOT_PLACED, None), (ROW, rules.NOT_PLACED, None)]
    with transaction(desk.hub.pool) as connection:
        rows = {tuple(store.open_rows(connection, job.id)): job.id for job in store.waiting(connection, 50)}
        assert store.place(connection, rows[((TESTS, "long"),)], DEVICE, now, SESSION) is not None
    monkeypatch.setattr(place, "_step", lambda *_given: None)
    assert place.place_waiting(desk.hub.app.state.hub) == 0
    assert shown(desk) == [("long", rules.NOT_PLACED, None), (ROW, rules.NO_DEVICE, None)]


def test_a_run_counts_as_a_try_of_a_row_that_came_along(desk: Desk, seed: Seed, core: str) -> None:
    """It is within the lead time only since the run waits."""
    now = desk.hub.clock()
    began = now - 3 * HOUR
    seed.run(AGED, {"at": began + LEAD - owner.MAX_AGE, "row": "long"})
    seed.run(AGED, {"at": began + LEAD + 2 * HOUR - owner.MAX_AGE, "row": ROW})
    assert renewed(desk, began) == 1
    assert rows_of(desk) == {(TESTS, "long"), (TESTS, ROW)}
    assert waiting(desk, now) == [("long", 1, rules.NOT_PLACED, None), (ROW, 1, rules.NOT_PLACED, None)]


def test_an_old_open_result_hides_no_renewal_that_waits(desk: Desk, seed: Seed, core: str) -> None:
    """The result is too old soon as well, which is why the renewal began."""
    assert begun(desk, datetime(2026, 12, 28, 1, 0, tzinfo=UTC)) == 1
    finish(desk, datetime(2026, 12, 28, 2, 0, tzinfo=UTC))
    seed.pull(core, 7)
    began = datetime(2026, 12, 30, 14, 30, tzinfo=UTC)
    assert renewed(desk, began) == 1
    assert waiting(desk, began + renewal.PATIENT - timedelta(seconds=1)) == [(ROW, 0, "to_merge", 7)]
    assert waiting(desk, began + renewal.PATIENT) == [(ROW, 1, rules.NOT_PLACED, None)]


def test_a_run_by_hand_that_waits_names_no_row(desk: Desk, seed: Seed, core: str) -> None:
    now = tries_failed(desk, seed, 0)
    start(desk, CORE)
    plan.plan_waiting(desk.hub.app.state.hub)
    assert (TESTS, ROW) in rows_of(desk)
    assert waiting(desk, now + 2 * renewal.PATIENT) == []


def test_the_night_takes_a_row_that_waited_for_a_device_off_the_page(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher
) -> None:
    seed.run(AGED, {"at": RUN + 2 * HOUR, "row": ROW})
    assert renewed(desk, RED - HOUR) == 1
    assert renewed(desk, LATE - timedelta(minutes=1)) == 0
    assert shown(desk) == [(ROW, rules.NOT_PLACED, None)]
    sent.clear()
    assert begun(desk, LATE) == 1
    assert shown(desk) == []
    assert told(desk, sent) == 1


@pytest.mark.parametrize("written", [True, False])
def test_the_end_of_the_writing_names_its_row_at_once(
    desk: Desk,
    seed: Seed,
    core: str,
    sent: publish_frames.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    *,
    written: bool,
) -> None:
    def ends(_context: Any, _run: publish.Run) -> tuple[writer.Written, store.LeftOut]:
        if not written:
            raise writer.NotWritten("commit_unverified")
        return writer.Written("a" * 40, 7, "a text"), {}

    now = tries_failed(desk, seed, 2)
    assert renewed(desk, now - 2 * HOUR) == 1
    finish(desk, now - HOUR, number=None)
    monkeypatch.setattr(publish, "_publish", ends)
    sent.clear()
    assert publish.publish_waiting(desk.hub.app.state.hub) == 1
    assert shown(desk) == [(ROW, "to_merge", 7) if written else (ROW, "github_commit_unverified", None)]
    assert told(desk, sent) == 1


def by_delivery(
    connection: Any, number: int, now: datetime, effects: Effects, *, state: str = "merged", base: str = "develop"
) -> None:
    at = f"{now + timedelta(seconds=1):%Y-%m-%dT%H:%M:%SZ}"
    merged = state == "merged"
    pull = {
        "number": number,
        "title": f"Pull {number}",
        "user": {"login": "someone"},
        "draft": False,
        "labels": [],
        "state": "closed" if merged else state,
        "merged": merged,
        "base": {"ref": base, "sha": SHA_A},
        "head": {"ref": f"feature-{number}", "sha": SHA_A},
        "created_at": at,
        "updated_at": at,
        "merged_at": at if merged else None,
        "closed_at": at if merged else None,
    }
    payload = {"action": "edited", "number": number, "repository": {"full_name": CORE}, "pull_request": pull}
    reads = handoff.hand_off_safely(connection, "pull_request", payload, 1, now)
    assert isinstance(reads, handoff.Reads)
    effects.extend(reads.frames)


def by_reader(
    connection: Any, number: int, now: datetime, effects: Effects, *, state: str = "merged", base: str = "develop"
) -> None:
    [repo] = [found for found in pulls.listed(connection) if found.full_name == CORE]
    ended = now if state == "merged" else None
    pull = Pull(
        number=number,
        title=f"Pull {number}",
        author="someone",
        draft=False,
        labels=(),
        state=state,
        base=base,
        head=f"feature-{number}",
        head_sha=SHA_A,
        base_sha=SHA_A,
        merged_by=None if ended is None else "someone",
        created_at=now,
        updated_at=now,
        merged_at=ended,
        closed_at=ended,
        review_decision=None,
        mergeable="UNKNOWN",
        rollup=None,
        comment_count=0,
        comments=(),
        comments_cursor=None,
        checks=(),
        checks_cursor=None,
    )
    pulls.write_pull(connection, repo, pull, pulls.Context(), cause="read", now=now, effects=effects)


Written = Callable[..., None]
WRITERS = pytest.mark.parametrize("written", [by_delivery, by_reader])


def write(desk: Desk, written: Written, number: int, now: datetime, **values: str) -> None:
    """The hub hears of a pull request, commits and then sends what it queued."""
    effects = Effects()
    with transaction(desk.hub.pool) as connection:
        written(connection, number, now, effects, **values)
    effects.flush()


@WRITERS
def test_a_merge_takes_its_rows_off_the_page_at_once(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher, written: Written
) -> None:
    now = tries_failed(desk, seed, 0)
    assert renewed(desk, now - 3 * HOUR) == 1
    finish(desk, now - 2 * HOUR)
    seed.pull(core, 7)
    seed.pull(core, 8)
    assert renewed(desk, now) == 0
    assert shown(desk) == [(ROW, "to_merge", 7)]
    assert told(desk, sent) == 1
    write(desk, written, 8, now)  # one of somebody else
    assert shown(desk) == [(ROW, "to_merge", 7)]
    assert told(desk, sent) == 0
    write(desk, written, 7, now)
    assert shown(desk) == []
    assert told(desk, sent) == 1


@WRITERS
@pytest.mark.parametrize("known", [True, False])
def test_a_pull_request_into_another_base_takes_its_rows_off_the_page_at_once(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher, *, written: Written, known: bool
) -> None:
    """One the hub knew as one into develop, and one it hears of for the first time: neither brings the row there."""
    now = tries_failed(desk, seed, 0)
    assert renewed(desk, now - HOUR) == 1
    finish(desk, now - 0.5 * HOUR)
    if known:
        write(desk, written, 7, now, state="open")
    assert renewed(desk, now) == 0
    assert shown(desk) == [(ROW, "to_merge", 7)]
    assert told(desk, sent) == 1
    write(desk, written, 7, now + timedelta(seconds=2), state="open", base="staging")
    assert shown(desk) == []
    assert told(desk, sent) == 1


@WRITERS
def test_rows_that_cannot_be_stored_leave_the_pull_request_as_it_was_written(
    desk: Desk,
    seed: Seed,
    core: str,
    sent: publish_frames.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    *,
    caplog: pytest.LogCaptureFixture,
    written: Written,
) -> None:
    """Also after an error of the database, which ends a transaction without a savepoint."""
    now = tries_failed(desk, seed, 0)
    assert renewed(desk, now - 3 * HOUR) == 1
    finish(desk, now - 2 * HOUR)
    seed.pull(core, 7)
    assert renewed(desk, now) == 0
    sent.clear()
    with monkeypatch.context() as patched:
        patched.setattr(renewal, "waiting", broken)
        write(desk, written, 7, now)
    assert desk.fleet.rows("SELECT state FROM hub.core_pull WHERE number = 7") == [("merged",)]
    assert "the rows that wait are not stored" in caplog.text
    assert shown(desk) == [(ROW, "to_merge", 7)]
    assert told(desk, sent) == 0
    assert renewed(desk, now) == 0  # the job corrects it
    assert shown(desk) == []
    assert told(desk, sent) == 1


def read_list(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, now: datetime, branch: str = "develop", text: str | None = ""
) -> None:
    """The reader reads the list of the test runs with the row measured `now`; without a `text` it refuses it."""

    async def answer(*_given: Any) -> None:
        return None

    found = SimpleNamespace(text=text, cut=False, entries={}, production="")
    monkeypatch.setattr(reader, "repository_error", lambda _answer: None)
    monkeypatch.setattr(reader, "parse_lists", lambda *_given: [found])
    monkeypatch.setattr(lists, "texts", lambda *_given: "")
    monkeypatch.setattr(lists, "parse", lambda *_given: (lists.Row(ROW, lists.RUN, now, 70.0, 4, "pass"),))
    with transaction(desk.hub.pool) as connection:
        [repo] = [one for one in pulls.listed(connection) if one.full_name == CORE]
    wanted = lists.Wanted(lists.Spec(branch=branch, list=TESTS, path="docs/test-results.csv"), "f" * 40)
    app: Any = SimpleNamespace(graphql=answer)
    assert asyncio.run(reader.Reader(app).read_lists(desk.hub.app.state.hub, repo, (wanted,)))


@pytest.mark.parametrize("branch", ["develop", "staging"])
def test_a_new_list_of_develop_takes_its_rows_off_the_page_at_once(
    desk: Desk,
    seed: Seed,
    core: str,
    sent: publish_frames.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    *,
    branch: str,
) -> None:
    now = tries_failed(desk, seed, 3)
    assert renewed(desk, now) == 0
    named = [(ROW, "no_room", None)]
    assert shown(desk) == named
    sent.clear()
    read_list(desk, monkeypatch, now, branch)
    assert shown(desk) == ([] if branch == "develop" else named)
    assert told(desk, sent) == (1 if branch == "develop" else 0)


PUSHED = "UPDATE hub.core_list SET seen_sha = repeat('f', 40) WHERE branch = 'develop' AND list = 'test-results'"
"""A push changed the list of the test runs, and the hub has not read it yet."""


def test_a_refused_list_names_the_rows_no_run_can_renew_at_once(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = tries_failed(desk, seed, 0)
    seed.run(PUSHED, {})
    sent.clear()
    read_list(desk, monkeypatch, now, text=None)
    assert shown(desk) == [(ROW, plan.LISTS_REFUSED, None)]
    assert told(desk, sent) == 1
    assert renewed(desk, now) == 0
    assert told(desk, sent) == 0
    read_list(desk, monkeypatch, now)  # a push repaired the file
    assert shown(desk) == []
    assert told(desk, sent) == 1


def test_lists_that_stay_unread_name_the_rows_no_run_can_renew(desk: Desk, seed: Seed, core: str) -> None:
    """Not within the time a run waits for its lists: the hub reads them again after every push."""
    seed.run(PUSHED, {})
    begins = RED - LEAD
    assert waiting(desk, begins + plan.LISTS_WITHIN - timedelta(seconds=1)) == []
    assert waiting(desk, begins + plan.LISTS_WITHIN) == [(ROW, 0, plan.LISTS_NOT_READ, None)]
    taken_over(seed)
    assert waiting(desk, begins + plan.LISTS_WITHIN) == []


def test_a_row_the_run_under_way_measures_waits_for_no_list(desk: Desk, seed: Seed, core: str) -> None:
    now = datetime(2026, 12, 30, 1, 0, tzinfo=UTC)
    assert begun(desk, now) == 1
    seed.run(PUSHED, {})
    assert waiting(desk, NOON) == []
    fail(seed, now + HOUR)
    assert waiting(desk, NOON) == [(ROW, 0, plan.LISTS_NOT_READ, None)]


def test_the_heads_the_reader_follows_name_and_take_off_such_rows(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = tries_failed(desk, seed, 0)
    seed.run(PUSHED, {})
    sent.clear()

    def follows(changed: bool) -> int:
        effects = Effects()
        with transaction(desk.hub.pool) as connection:
            renewal.seen(connection, UUID(desk.scene.org), now, changed=changed, effects=effects)
        effects.flush()
        return told(desk, sent)

    with monkeypatch.context() as patched:
        patched.setattr(renewal, "waiting", broken)
        assert follows(False) == 0  # nothing changed and no row waits for a list: nothing is looked at
    assert follows(True) == 1
    assert shown(desk) == [(ROW, plan.LISTS_NOT_READ, None)]
    taken_over(seed)
    assert follows(False) == 1
    assert shown(desk) == []


def test_the_history_keeps_the_setting_without_the_rows(desk: Desk, seed: Seed, core: str) -> None:
    """The rows change with every run and may be many; the lists and the runs they come from keep their own history."""
    history = "SELECT old_values FROM hub.row_history WHERE table_name = 'measuring_setting' ORDER BY changed_at"
    now = tries_failed(desk, seed, 3)
    before = desk.fleet.rows(history)
    assert renewed(desk, now) == 0
    assert shown(desk) == [(ROW, "no_room", None)]
    assert desk.fleet.rows(history) == before
    setting(desk, listed(desk)["setting"]["task_id"], free=None, renew_hours=4)
    [kept] = desk.fleet.rows(history)[len(before) :]
    assert kept[0]["renew_hours"] == settings.RENEW_HOURS
    assert not {"given_up", "given_up_at"} & kept[0].keys()


def test_rows_that_cannot_be_stored_leave_the_list_as_it_was_read(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = tries_failed(desk, seed, 3)
    assert renewed(desk, now) == 0
    sent.clear()
    monkeypatch.setattr(renewal, "waiting", broken)
    read_list(desk, monkeypatch, now)
    kept = "SELECT at FROM hub.core_list_row WHERE branch = 'develop' AND entry = %s"
    assert desk.fleet.rows(kept, ROW) == [(now,)]
    assert told(desk, sent) == 0


@pytest.mark.parametrize(
    ("job", "overview"),
    [("sync_repos", []), ("sync_repos", [CORE]), ("sync_overview", [])],
    ids=["unlisted", "only in the overview", "unlisted by the overview's pass"],
)
def test_a_repository_that_leaves_the_list_takes_its_rows_off_the_page_at_once(
    desk: Desk,
    seed: Seed,
    core: str,
    sent: publish_frames.MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    *,
    job: str,
    overview: list[str],
) -> None:
    """And brings them back when it is listed again. A renamed one is another repository of the list."""
    now = tries_failed(desk, seed, 3)
    assert renewed(desk, now) == 0
    named = [(ROW, "no_room", None)]
    assert shown(desk) == named
    config = SimpleNamespace(core_repos_org=desk.scene.org, core_repo_aliases={})
    context = SimpleNamespace(pool=desk.hub.pool, clock=lambda: now, config=config)
    monkeypatch.setattr(sync, "_lags", lambda *_given: True)
    monkeypatch.setattr("agent_hub.pulls.overview.setting", lambda *_given: overview)
    others = (CoreRepo(None, "back", ("develop",)), CoreRepo("invented-org/other", None, ("develop",)))
    whole = (CoreRepo(CORE, None, ("develop", "staging")), *others)

    def passes(entries: tuple[CoreRepo, ...]) -> int:
        monkeypatch.setattr("agent_hub.pulls.core_repos.load", lambda: entries)
        sent.clear()
        getattr(sync, job)(context)
        return told(desk, sent)

    assert passes(whole) == 0
    assert shown(desk) == named
    assert passes((CoreRepo("invented-org/renamed", None, ("develop", "staging")), *others)) == 1
    assert shown(desk) == []
    assert passes(whole) == 1
    assert shown(desk) == named


def test_another_lead_time_names_other_rows_at_once(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher
) -> None:
    now = tries_failed(desk, seed, 3)
    assert renewed(desk, now) == 0
    task = listed(desk)["setting"]["task_id"]
    sent.clear()
    setting(desk, task, free=None, renew_hours=4)
    assert shown(desk) == []
    setting(desk, task, free=None, renew_hours=24)
    assert shown(desk) == [(ROW, "no_room", None)]
    assert told(desk, sent) == 2
    setting(desk, task, free=None, renew_hours=23)
    assert told(desk, sent) == 0  # the same rows


def test_a_change_that_is_rolled_back_tells_nothing(
    desk: Desk, seed: Seed, core: str, sent: publish_frames.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = tries_failed(desk, seed, 2)
    assert renewed(desk, now - 2 * HOUR) == 1
    unfinished(seed, now)
    sent.clear()
    with monkeypatch.context() as patched:
        patched.setattr(store, "waiting", broken)  # after the rows are stored, in the same transaction
        with pytest.raises(psycopg.errors.DivisionByZero):
            place.place_waiting(desk.hub.app.state.hub)
    assert shown(desk) == []
    assert told(desk, sent) == 0
    place.place_waiting(desk.hub.app.state.hub)
    assert shown(desk) == [(ROW, "no_room", None)]
    assert told(desk, sent) == 1
    place.place_waiting(desk.hub.app.state.hub)
    assert told(desk, sent) == 0


@pytest.mark.parametrize("pause", [timedelta(minutes=5), 3 * HOUR], ids=["the next pass", "after an outage"])
def test_the_job_names_what_no_event_stored(
    desk: Desk, seed: Seed, core: str, caplog: pytest.LogCaptureFixture, pause: timedelta
) -> None:
    """What only the passing of time changed is no defect, however long ago the hub last looked."""
    text = "no event stored 1 of the rows that wait"
    assert begun(desk, datetime(2026, 12, 30, 1, 0, tzinfo=UTC)) == 1
    finish(desk, datetime(2026, 12, 30, 2, 0, tzinfo=UTC))
    seed.pull(core, 7)
    seed.run(LEADS, {"hours": 4})
    now = RED - 4 * HOUR - timedelta(minutes=1)
    with caplog.at_level("WARNING", logger="agent_hub.measuring"):
        renewed(desk, now)
        assert shown(desk) == []
        renewed(desk, now + pause)
        assert shown(desk) == [(ROW, "to_merge", 7)]
        assert text not in caplog.text
        now += 2 * pause
        merged = {"at": now - timedelta(minutes=1)}
        seed.run("UPDATE hub.core_pull SET state = 'merged', merged_at = %(at)s", merged)
        renewed(desk, now)
    assert shown(desk) == []
    assert text in caplog.text


def test_the_page_names_the_rows_given_up_with_the_reason(desk: Desk, seed: Seed) -> None:
    """The hub stores them when they change, and the route only reads what it stored."""
    now = desk.hub.clock()
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", CORE)
    for number in range(renewal.SHOWN + 2):
        row(seed, str(found[0]), TESTS, f"old/{number:02}", at=now - timedelta(hours=70), result="pass")
    assert listed(desk)["given_up"] == {"total": 0, "rows": []}
    for hours in (6, 4, 2):
        assert renewed(desk, now - hours * HOUR) == 1
        fail(seed, now - (hours - 0.5) * HOUR, rules.TOO_LATE)
    assert listed(desk)["given_up"]["total"] == 0  # the test ended the runs beside the hub
    assert renewed(desk, now) == 0
    stored = desk.fleet.rows("SELECT given_up, given_up_at FROM hub.measuring_setting")
    assert stored[0][1] == now
    later = now + timedelta(minutes=5)
    assert renewed(desk, later) == 0  # the same rows: only when the hub looked
    assert desk.fleet.rows("SELECT given_up, given_up_at FROM hub.measuring_setting") == [(stored[0][0], later)]
    page = listed(desk)
    shown = page["given_up"]
    assert (shown["total"], [one["entry"] for one in shown["rows"]]) == (12, [f"old/{n:02}" for n in range(10)])
    assert page["next_given_from"] == renewal.SHOWN
    further = listed(desk, given_from=str(page["next_given_from"]))
    assert shown["rows"] + further["given_up"]["rows"] == stored[0][0]["rows"]
    assert (further["given_up"]["total"], further["next_given_from"]) == (12, None)
    beyond = listed(desk, given_from="999999")
    assert (beyond["given_up"], beyond["next_given_from"]) == ({"total": 12, "rows": []}, None)
    assert shown["rows"][0] == {
        "repo": CORE,
        "alias": None,
        "list": TESTS,
        "entry": "old/00",
        "due_at": format_time(now + 2 * HOUR),
        "tries": 3,
        "reason": "too_late",
        "number": None,
    }
    fresh = "UPDATE hub.core_list_row SET at = %(at)s WHERE entry LIKE 'old/%%' AND entry <> 'old/11'"
    seed.run(fresh, {"at": now})
    assert renewed(desk, now) == 0
    assert [one["entry"] for one in listed(desk)["given_up"]["rows"]] == ["old/11"]
    seed.run("UPDATE hub.measuring_setting SET org_id = gen_random_uuid()", {})  # another organization's
    assert listed(desk)["given_up"] == {"total": 0, "rows": []}


@pytest.mark.parametrize("place", ["0", "-1", "1.5", "ten", "1000000", ""])
def test_a_place_that_is_none_is_refused(desk: Desk, seed: Seed, place: str) -> None:
    assert listed(desk, status=400, given_from=place)["detail"]["pointers"] == ["/given_from"]


def test_rows_given_up_that_cannot_be_stored_hold_no_run(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_given: Any) -> None:
        raise RuntimeError("invented")

    monkeypatch.setattr(renewal, "waiting", fails)
    assert renewed(desk) == 1
    assert listed(desk)["given_up"] == {"total": 0, "rows": []}


def test_a_setting_that_went_meanwhile_stores_nothing(desk: Desk, seed: Seed) -> None:
    effects = Effects()
    with transaction(desk.hub.pool) as connection:
        renewal.keep(connection, UUID(uuid7()), NOON, effects=effects)
        assert connection.execute("SELECT count(given_up) FROM hub.measuring_setting").fetchone() == (0,)
    assert effects.frames == []


def test_a_row_without_a_result_or_a_red_one_starts_nothing(desk: Desk, seed: Seed, core: str) -> None:
    """They are not red for their age: the night measures them, and a person repairs a red one."""
    seed.run("UPDATE hub.core_list_row SET gone_at = %(now)s WHERE entry = %(row)s", {"now": NOON, "row": ROW})
    row(seed, core, TESTS, "missing", state="never", at=None)
    row(seed, core, TESTS, "odd", state="unreadable", at=None)
    row(seed, core, TESTS, "red", at=RUN, result="fail")
    row(seed, core, TESTS, "future", at=NOON + HOUR)
    row(seed, core, TESTS, "released too", at=RUN, branch="staging")
    assert renewed(desk) == 0
    assert renewed(desk, RED + 6 * HOUR) == 0


@pytest.mark.parametrize(
    ("value", "starts"),
    [
        ({"duration": maximum.DEFAULT_MS, "maximum": None}, 1),
        ({"duration": maximum.DEFAULT_MS + 1, "maximum": None}, 0),
        ({"duration": 900.0, "maximum": 1000.0}, 1),
        ({"duration": 1000.1, "maximum": 1000.0}, 0),
        ({"duration": 90.0, "maximum": 50.0}, 0),
    ],
)
def test_a_response_time_over_its_maximum_is_not_renewed_for_its_age(
    desk: Desk, seed: Seed, core: str, value: dict[str, float | None], starts: int
) -> None:
    """It is red for its value, by the maximum its own row names, else by the default; one within it is in order."""
    seed.run("UPDATE hub.core_list_row SET gone_at = %(now)s WHERE entry = %(row)s", {"now": NOON, "row": ROW})
    row(seed, core, TIMES, "GET /slow", at=RUN, **value)
    assert renewed(desk) == starts
    assert rows_of(desk) == ({(TIMES, "GET /slow")} if starts else set())


def test_an_ignored_row_is_renewed_before_its_ignore_ends(desk: Desk, seed: Seed, core: str) -> None:
    ignored = (
        "UPDATE hub.core_list_row SET ignored_until = %(until)s, ignored_unreadable = %(odd)s WHERE entry = %(row)s"
    )
    seed.run(ignored, {"until": NOON + timedelta(days=3), "odd": False, "row": ROW})
    assert renewed(desk) == 0
    for until, odd in ((NOON + timedelta(days=40), False), (NOON + timedelta(days=3), True)):  # no valid ignore
        seed.run(ignored, {"until": until, "odd": odd, "row": ROW})
        assert renewed(desk) == 1
        fail(seed, NOON - 2 * HOUR)
    seed.run(ignored, {"until": RED + HOUR, "odd": False, "row": ROW})
    assert renewed(desk, NOON + 2 * HOUR) == 1


def test_one_run_takes_every_row_that_is_due_soon(desk: Desk, seed: Seed, core: str) -> None:
    aged = "UPDATE hub.core_list_row SET at = %(at)s WHERE entry = ANY(%(rows)s)"
    seed.run(aged, {"at": RUN + 5 * HOUR, "rows": ["GET /a", "GET /b", "GET /c"]})
    seed.run(aged, {"at": RUN + 7 * HOUR, "rows": ["long"]})
    assert renewed(desk, RED - LEAD) == 1
    assert rows_of(desk) == {(TESTS, ROW), (TIMES, "GET /a"), (TIMES, "GET /b"), (TIMES, "GET /c")}
    kinds = desk.fleet.rows("SELECT kind, count(*) FROM hub.measuring_job GROUP BY kind ORDER BY kind")
    assert [tuple(kind) for kind in kinds] == [("test", 1), ("time", 2)]  # planned as at night: two endpoints per VM


def test_two_hubs_start_one_run(desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second one looks at the repository only after the first one ended, with the state that one left."""
    whole = plan.measured

    def overtaken(connection: store.Connection) -> list[tuple[UUID, UUID]]:
        found = whole(connection)
        monkeypatch.setattr(plan, "measured", whole)
        assert renewed(desk) == 1
        return found

    monkeypatch.setattr(plan, "measured", overtaken)
    assert renewed(desk) == 0
    assert len(runs(desk)) == 1


def test_a_pass_reads_nothing_of_a_repository_another_one_holds(desk: Desk, seed: Seed, core: str) -> None:
    org, repo = UUID(desk.scene.org), UUID(core)
    with transaction(desk.hub.pool) as first, transaction(desk.hub.pool) as second:
        store.lock(first, repo)
        second.execute("SELECT pg_catalog.set_config('lock_timeout', '20ms', true)")
        with pytest.raises(psycopg.errors.LockNotAvailable), second.transaction():
            renewal._renew(second, org, repo, NOON)


@pytest.mark.parametrize("broken", ["plan.plan_run", "append_audit"])
def test_a_restart_in_the_middle_leaves_nothing_half_done(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def ends(*_given: Any) -> None:
        raise RuntimeError("invented")

    with monkeypatch.context() as patched:
        patched.setattr(f"agent_hub.measuring.renewal.{broken}", ends)
        assert renewed(desk) == 0
    assert runs(desk) == []
    assert renewed(desk) == 1
    assert [run[3] for run in runs(desk)] == ["measuring"]
    assert len(desk.fleet.rows("SELECT 1 FROM hub.audit WHERE action = 'measuring_run.start'")) == 1


@pytest.mark.parametrize("environment", ["dev", "stg", "local"])
def test_only_the_hub_of_the_nights_renews(desk: Desk, seed: Seed, core: str, environment: str) -> None:
    assert renewed(desk, environment=environment) == 0


def test_a_run_that_cannot_start_costs_no_try(desk: Desk, seed: Seed, core: str) -> None:
    """Without a task, and while the hub does not hold the newest lists."""
    task = "UPDATE hub.measuring_setting SET org_id = %(org)s"
    seed.run(task, {"org": seed.id()})
    assert renewed(desk) == 0
    seed.run(task, {"org": seed.org})
    seed.run("UPDATE hub.core_list SET seen_sha = repeat('f', 40) WHERE list = 'test-results'", {})
    assert renewed(desk) == 0
    assert runs(desk) == []
    taken_over(seed)
    assert renewed(desk) == 1


def test_an_admin_sets_the_lead_time(desk: Desk, seed: Seed, core: str) -> None:
    task = listed(desk)["setting"]["task_id"]
    assert setting(desk, task, free=None, renew_hours=4)["renew_hours"] == 4
    assert renewed(desk, RED - timedelta(hours=5)) == 0
    assert renewed(desk, RED - timedelta(hours=4)) == 1


def test_the_default_lead_time_leaves_a_day_for_the_merge(desk: Desk, seed: Seed) -> None:
    """In the code and in the table, whose row of the scene names no lead time; the pages mark a row as soon too old
    only once its renewal should be merged."""
    assert timedelta(hours=settings.RENEW_HOURS) == timedelta(days=1) > owner.SOON
    assert listed(desk)["setting"]["renew_hours"] == settings.RENEW_HOURS


def test_the_hub_looks_every_five_minutes() -> None:
    assert [job.interval_seconds for job in jobs.JOBS if job.name == "measuring.renew"] == [300.0]


def tried(**values: Any) -> renewal.Tried:
    named = {"list": TESTS, "entry": ROW, "due_at": RED, "tries": 3}
    ended = {"state": "done", "why": None, "ended_at": NOON, "measured": True, "entered": True}
    given: dict[str, Any] = {**named, **ended, "job": None, "enter": None, "pull": "open", "number": 7, **values}
    return renewal.Tried(**given)


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"state": "stopped", "measured": False, "job": "stopped"}, "stopped"),
        ({"state": "failed", "why": "nothing_measured", "measured": False, "job": "no_room"}, "no_room"),
        ({"state": "failed", "why": "nothing_measured", "measured": False}, "nothing_measured"),
        ({"measured": False}, "not_finished"),
        ({"state": "failed", "why": "enter_unfinished", "entered": False}, "enter_unfinished"),
        ({"entered": False}, "not_entered"),
        ({"entered": False, "enter": "too_late"}, "too_late"),
        ({}, "not_merged"),
        ({"pull": "closed"}, "pull_closed"),
        ({"pull": "merged"}, "not_taken"),
    ],
)
def test_the_reason_says_what_the_last_run_lacked(values: dict[str, Any], reason: str) -> None:
    assert tried(**values).reason == reason
