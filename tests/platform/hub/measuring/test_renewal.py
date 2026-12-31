"""The renewal of the rows of develop that are about to be too old (ADR-2852, "The renewal between the nights"), first
the row that turned develop red on 2026-12-31: one run in time, none for a row the night or an open pull request renews,
a bounded number of tries, and nothing doubled or half done by two hubs or a restart."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.measuring import jobs, night, plan, renewal, rules, settings, store
from agent_hub.pulls import owner
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measuring.test_night import begun
from tests.platform.hub.measuring.test_publish import ran, took
from tests.platform.hub.measuring.test_routes import CORE, listed, row, seed, setting, stop
from tests.platform.hub.pulls.routes.support import Seed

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
DEVICE, SESSION = UUID(uuid7()), UUID(uuid7())


@pytest.fixture
def core(desk: Desk, seed: Seed) -> str:
    """The measured repository with the row, while every other one is fresh."""
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", CORE)
    seed.run("UPDATE hub.core_list_row SET at = %(at)s", {"at": FRESH})
    row(seed, str(found[0]), TESTS, ROW, at=RUN, duration=71.72, cores=4, result="pass")
    return str(found[0])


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


def finish(desk: Desk, now: datetime, number: int = 7) -> UUID:
    """The run under way measures and enters every row and ends with its pull request."""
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
            assert store.settle(connection, now) == 1
        assert store.published(connection, found[0], "a" * 40, number, now, text="a text", again=now + HOUR)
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


def given_up(desk: Desk, now: datetime) -> list[tuple[str, int, str]]:
    with transaction(desk.hub.pool) as connection:
        found = renewal.given_up(connection, UUID(desk.scene.org), timedelta(hours=12), now)
    return [(one.entry, one.tries, one.reason) for one in found]


def test_the_row_of_2026_12_31_is_renewed_before_it_turns_develop_red(desk: Desk, seed: Seed, core: str) -> None:
    lead = RED - timedelta(hours=12)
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
    # a person merges it in the evening, and the hub reads the list
    seed.run("UPDATE hub.core_pull SET state = 'merged', merged_at = %(at)s", {"at": lead + 6 * HOUR})
    seed.run(
        "UPDATE hub.core_list_row SET at = %(at)s WHERE entry = %(row)s AND branch = 'develop'",
        {"at": lead + HOUR, "row": ROW},
    )
    assert renewed(desk, RED) == 0
    old = "SELECT entry FROM hub.core_list_row WHERE branch = 'develop' AND gone_at IS NULL AND at + %s <= %s"
    assert desk.fleet.rows(old, owner.MAX_AGE, RED) == []
    assert len(runs(desk)) == 1


def test_a_row_that_is_too_old_already_is_renewed(desk: Desk, seed: Seed, core: str) -> None:
    """The hub was down in the hours before."""
    assert renewed(desk, datetime(2026, 12, 31, 6, 0, tzinfo=UTC)) == 1


def test_the_night_renews_what_is_in_time_for_it(desk: Desk, seed: Seed, core: str) -> None:
    before = datetime(2026, 12, 30, 23, 45, tzinfo=UTC)
    aged = "UPDATE hub.core_list_row SET at = %(at)s WHERE entry = %(row)s"
    seed.run(aged, {"at": before + 11.75 * HOUR - owner.MAX_AGE, "row": ROW})
    assert renewed(desk, before) == 0
    start = datetime(2026, 12, 31, 1, 0, tzinfo=UTC)
    assert renewed(desk, start) == 0  # the window is open, and the next pass of the night starts its run
    assert begun(desk, start) == 1
    assert renewed(desk, start + HOUR) == 0
    assert [run[1] for run in runs(desk)] == [date(2026, 12, 31)]
    fail(seed, start + HOUR)
    assert renewed(desk, start + HOUR) == 1  # the night did not renew it
    assert rows_of(desk) == {(TESTS, ROW)}


def test_a_row_the_night_would_renew_too_late_is_not_left_to_it(desk: Desk, seed: Seed, core: str) -> None:
    now = datetime(2026, 12, 30, 22, 0, tzinfo=UTC)
    aged = "UPDATE hub.core_list_row SET at = %(at)s WHERE entry = %(row)s"
    seed.run(aged, {"at": now + 12 * HOUR - owner.MAX_AGE, "row": ROW})
    assert renewed(desk, now) == 1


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
        assert given_up(desk, now) == ([(ROW, 3, rules.NO_DEVICE)] if tries == renewal.TRIES else [])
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
    assert given_up(desk, now + HOUR) == []
    later = now + owner.MAX_AGE - timedelta(hours=11)
    assert renewed(desk, later) == 1
    assert (TESTS, ROW) in rows_of(desk)


def test_a_run_a_person_stopped_is_not_repeated(desk: Desk, seed: Seed, core: str) -> None:
    assert renewed(desk) == 1
    stop(desk, str(runs(desk)[0][0]))
    seed.run("UPDATE hub.measuring_run SET ended_at = %(at)s", {"at": NOON + HOUR})
    assert renewed(desk, NOON + 3 * HOUR) == 0
    assert given_up(desk, NOON + 3 * HOUR) == [(ROW, 1, "stopped")]


def test_the_page_names_the_rows_given_up_with_the_reason(desk: Desk, seed: Seed) -> None:
    """The job stores them when they change, and the route only reads what it stored."""
    now = desk.hub.clock()
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", CORE)
    for number in range(renewal.SHOWN + 2):
        row(seed, str(found[0]), TESTS, f"old/{number:02}", at=now - timedelta(hours=70), result="pass")
    assert listed(desk)["given_up"] == {"total": 0, "rows": []}
    for hours in (6, 4, 2):
        assert renewed(desk, now - hours * HOUR) == 1
        fail(seed, now - (hours - 0.5) * HOUR, rules.TOO_LATE)
    assert listed(desk)["given_up"]["total"] == 0  # no pass has looked since the last run failed
    assert renewed(desk, now) == 0
    stored = desk.fleet.rows("SELECT given_up, xmin::text FROM hub.measuring_setting")
    assert renewed(desk, now) == 0
    assert desk.fleet.rows("SELECT given_up, xmin::text FROM hub.measuring_setting") == stored  # nothing written again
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

    monkeypatch.setattr(renewal, "given_up", fails)
    assert renewed(desk) == 1
    assert listed(desk)["given_up"] == {"total": 0, "rows": []}


def test_a_setting_that_went_meanwhile_stores_nothing(desk: Desk, seed: Seed) -> None:
    with transaction(desk.hub.pool) as connection:
        renewal._keep(connection, UUID(uuid7()), NOON)
        assert connection.execute("SELECT count(given_up) FROM hub.measuring_setting").fetchone() == (0,)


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
    assert renewed(desk, RED - timedelta(hours=12)) == 1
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
    seed.run("UPDATE hub.core_list SET blob_sha = seen_sha", {})
    assert renewed(desk) == 1


def test_an_admin_sets_the_lead_time(desk: Desk, seed: Seed, core: str) -> None:
    task = listed(desk)["setting"]["task_id"]
    assert setting(desk, task, free=None, renew_hours=4)["renew_hours"] == 4
    assert renewed(desk, RED - timedelta(hours=5)) == 0
    assert renewed(desk, RED - timedelta(hours=4)) == 1


def test_the_default_lead_time_is_the_one_the_pages_mark(desk: Desk, seed: Seed) -> None:
    """In the code and in the table, whose row of the scene names no lead time."""
    assert timedelta(hours=settings.RENEW_HOURS) == owner.SOON
    assert listed(desk)["setting"]["renew_hours"] == settings.RENEW_HOURS


def test_the_hub_looks_every_five_minutes() -> None:
    assert [job.interval_seconds for job in jobs.JOBS if job.name == "measuring.renew"] == [300.0]


def tried(**values: Any) -> renewal.Tried:
    named = {"repo": CORE, "alias": None, "list": TESTS, "entry": ROW, "due_at": RED, "tries": 3}
    ended = {"state": "done", "why": None, "ended_at": NOON, "at": NOON, "entered": True, "job": None, "enter": None}
    given: dict[str, Any] = {**named, **ended, "pull": "open", "merged_at": None, **values}
    return renewal.Tried(**given)


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"state": "stopped", "at": None, "job": "stopped"}, "stopped"),
        ({"state": "failed", "why": "nothing_measured", "at": None, "job": "no_room"}, "no_room"),
        ({"state": "failed", "why": "nothing_measured", "at": None}, "nothing_measured"),
        ({"at": None}, "not_finished"),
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


@pytest.mark.parametrize(
    ("values", "waits"),
    [
        ({"ended_at": None, "state": "measuring", "at": None}, True),
        ({}, True),
        ({"at": NOON - owner.MAX_AGE}, False),  # nobody merged it in time
        ({"pull": None}, True),
        ({"pull": None, "ended_at": NOON - 2 * HOUR}, False),
        ({"pull": "merged", "merged_at": NOON}, True),
        ({"pull": "merged", "merged_at": NOON - 2 * HOUR}, False),
        ({"pull": "closed"}, False),
        ({"entered": False}, False),
        ({"state": "failed", "at": None}, False),
    ],
)
def test_a_row_is_given_up_only_when_its_last_run_can_renew_it_no_more(values: dict[str, Any], waits: bool) -> None:
    assert tried(**values).open(NOON) is waits
