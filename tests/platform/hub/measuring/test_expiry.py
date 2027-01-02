"""The warning before a row of develop is too old and nobody renews it (ADR-2852, "The warning before a row is too
old"): the admins hear of it in time, of every repository whose lists the hub reads and also without a setting, once per
episode and with the reason, and of no row a VM renews in time."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from threading import Event
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.measuring import expiry, jobs, night, renewal, repositories, rules, store
from agent_hub.pulls import owner
from agent_hub.sessions.effects import Effects
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measuring.support import Heard, prompted
from tests.platform.hub.measuring.test_lost_timing import _JOBS, _ROWS, _RUNS, JOBS, NIGHTS, ROWS
from tests.platform.hub.measuring.test_night import begun
from tests.platform.hub.measuring.test_publish import ran
from tests.platform.hub.measuring.test_renewal import (
    AGED,
    DEVICE,
    HOUR,
    LEADS,
    NOON,
    RED,
    ROW,
    RUN,
    SESSION,
    TESTS,
    core,
    fail,
    finish,
    renewed,
)
from tests.platform.hub.measuring.test_routes import CORE, LISTS, REFUSED, lists, row, seed, start, stop
from tests.platform.hub.measuring.test_standstill import frames
from tests.platform.hub.pulls.routes.support import SHA_A, Seed
from tests.platform.hub.quiet import quiet

__all__ = ["core", "frames", "seed"]
SOON = RED - owner.SOON
"""When the admins are to hear of the row."""
UNSET = "UPDATE hub.measuring_setting SET org_id = gen_random_uuid()"
"""The organization has no setting for its measuring runs."""
FORGOTTEN = "DELETE FROM hub.notification"
"""A new episode, whatever was told."""
APP = "dfxswiss/app"
MINUTE = timedelta(minutes=1)
DAY = 24 * HOUR


def context(desk: Desk, now: datetime, environment: str = night.ENVIRONMENT) -> Any:
    config = SimpleNamespace(features=SimpleNamespace(environment=environment))
    return SimpleNamespace(pool=desk.hub.pool, clock=lambda: now, config=config)


def warned(desk: Desk, now: datetime) -> int:
    """The look after an event; no other transaction holds the starts."""
    told, left = expiry.warn_waiting(context(desk, now))
    assert not left
    return told


def passed(desk: Desk, now: datetime) -> tuple[int, bool]:
    """The last step of a pass of the job."""
    return expiry.warn_waiting(context(desk, now), passing=True)


def notices(desk: Desk) -> list[tuple[str, int, str, list[str]]]:
    """Repository, rows, end of the first one and reasons of each notice, the oldest first, as the admin reads them."""
    answer = desk.scene.admin.browser.get("/v1/notifications")
    assert answer.status_code == 200, answer.text
    found = [one for one in answer.json()["notifications"] if one["kind"] == "branch.expiring"]
    assert all(one["target"] == {"kind": "measuring", "org": desk.scene.org} for one in found)
    details = [one["detail"] for one in sorted(found, key=lambda one: one["created_at"])]
    return [(one["repo"], one["rows"], one["due_at"], one["reasons"]) for one in details]


def reasons(desk: Desk) -> list[list[str]]:
    return [notice[3] for notice in notices(desk)]


def test_the_admins_hear_in_time_of_a_row_without_a_setting(desk: Desk, seed: Seed, core: str, frames: Heard) -> None:
    seed.run(UNSET, {})
    assert renewed(desk, SOON) == 0
    assert warned(desk, SOON - timedelta(seconds=1)) == 0
    assert warned(desk, SOON) == 1
    assert notices(desk) == [(CORE, 1, "2026-12-31T00:20:48.000Z", ["no_task"])]
    people = desk.fleet.rows("SELECT recipient_id::text FROM hub.notification WHERE kind = 'branch.expiring'")
    assert people == [(desk.scene.admin.id,)]
    sent = [item for item in frames.items() if item.frame == "notification"]
    assert [(str(item.audience.id), item.data["kind"]) for item in sent] == [(desk.scene.admin.id, "branch.expiring")]


def test_an_episode_is_told_once_and_ends_with_the_renewal(desk: Desk, seed: Seed, core: str) -> None:
    seed.run(UNSET, {})
    assert warned(desk, SOON) == 1
    # another row within the same episode tells nothing again
    seed.run(AGED, {"at": RUN + HOUR, "row": "long"})
    for hours in range(1, 12):
        assert warned(desk, SOON + hours * HOUR) == 0
    # both are renewed, so the rows that end next are an episode of their own, with every one of them
    later = datetime(2026, 12, 31, 14, 0, tzinfo=UTC)
    seed.run("UPDATE hub.core_list_row SET at = %(at)s", {"at": later + 11 * HOUR - owner.MAX_AGE})
    assert warned(desk, later) == 1
    assert warned(desk, later + 5 * MINUTE) == 0
    rows = desk.fleet.rows(
        "SELECT count(*) FROM hub.core_list_row WHERE branch = 'develop' AND gone_at IS NULL AND state = 'run'"
    )
    assert notices(desk)[1:] == [(CORE, rows[0][0], "2027-01-01T01:00:00.000Z", ["no_task"])]


def test_a_row_nobody_renews_silences_no_later_one(desk: Desk, seed: Seed, core: str) -> None:
    """Once it is too old the branch is red, which has a notice of its own."""
    seed.run(UNSET, {})
    assert warned(desk, SOON) == 1
    assert warned(desk, RED) == 0
    seed.run(AGED, {"at": RUN + DAY, "row": "long"})
    assert warned(desk, RED + 12 * HOUR) == 1
    assert [notice[1:3] for notice in notices(desk)] == [
        (1, "2026-12-31T00:20:48.000Z"),
        (1, "2027-01-01T00:20:48.000Z"),
    ]


def test_one_notice_names_every_row_and_the_first_end(desk: Desk, seed: Seed, core: str) -> None:
    """Never one notice per row: also the rows of the other list and of the hours after the warning time count."""
    seed.run(UNSET, {})
    for hours, entry in ((1, "long"), (3, "GET /a"), (6, "GET /b")):
        seed.run(AGED, {"at": RUN + hours * HOUR, "row": entry})
    assert warned(desk, SOON) == 1
    assert warned(desk, SOON + 5 * MINUTE) == 0
    assert notices(desk) == [(CORE, 4, "2026-12-31T00:20:48.000Z", ["no_task"])]


def test_a_row_after_the_last_moment_of_a_notice_is_told_in_its_own_time(desk: Desk, seed: Seed, core: str) -> None:
    """The first row is nobody's until it is too old, 6 hours before the second one: that one is told 12 hours ahead all
    the same, and alone, as the first one was told."""
    seed.run(UNSET, {})
    seed.run(AGED, {"at": RUN + 6 * HOUR + MINUTE, "row": "long"})
    assert warned(desk, SOON) == 1
    assert warned(desk, SOON + 6 * HOUR) == 0
    assert warned(desk, SOON + 6 * HOUR + MINUTE) == 1
    assert warned(desk, SOON + 6 * HOUR + 2 * MINUTE) == 0
    assert [notice[1:3] for notice in notices(desk)] == [
        (1, "2026-12-31T00:20:48.000Z"),
        (1, "2026-12-31T06:21:48.000Z"),
    ]


def ignored(seed: Seed, entry: str, change: str) -> None:
    """The row is red by `change`, ignored until `RED`, and every other one is fresh."""
    seed.run(AGED, {"at": RUN + 2 * DAY, "row": ROW})
    statement = f"UPDATE hub.core_list_row SET {change}, ignored_until = %(until)s"
    seed.run(statement + " WHERE entry = %(row)s AND branch = 'develop'", {"until": RED, "row": entry})


@pytest.mark.parametrize(
    ("entry", "change"),
    [("long", "result = 'fail'"), ("never", "state = 'never'"), ("GET /a", "duration = 100000")],
)
def test_the_end_of_the_ignore_of_a_red_row_is_told(desk: Desk, seed: Seed, core: str, entry: str, change: str) -> None:
    """A failed run, a test nobody ran and a time over its maximum: no renewal is for them, and develop is red then."""
    ignored(seed, entry, change)
    assert warned(desk, SOON - timedelta(seconds=1)) == 0
    assert warned(desk, SOON) == 1
    assert warned(desk, SOON + 5 * MINUTE) == 0
    assert notices(desk) == [(CORE, 1, "2026-12-31T00:20:48.000Z", ["ignore_ends"])]


def test_an_ignored_red_row_under_repair_waits_for_its_merge(desk: Desk, seed: Seed, core: str) -> None:
    ignored(seed, "long", "result = 'fail'")
    repair = {"org_id": seed.org, "repo_id": core, "list": TESTS, "entry": "long", "number": 9}
    seed.insert(
        "entry_repair", {**repair, "asking_task_id": seed.id(), "operation_id": seed.id(), "assigned_at": seed.now}
    )
    seed.pull(core, 9)
    assert warned(desk, SOON) == 1
    assert reasons(desk) == [["to_merge"]]


def test_a_red_row_without_a_valid_ignore_is_no_warning(desk: Desk, seed: Seed, core: str) -> None:
    """Develop is red by it already, which `branch.red` tells."""
    ignored(seed, "long", "result = 'fail', ignored_unreadable = true")
    assert warned(desk, SOON) == 0


def test_the_end_of_a_renewal_is_told_at_once(desk: Desk, seed: Seed, core: str) -> None:
    """Not with the next pass of the job (KONZEPT E-105): the request that stops the run sends the signal."""
    assert renewed(desk) == 1
    begin(desk, NOON)
    now = NOON + MINUTE
    assert warned(desk, now) == 0
    with prompted(context(desk, now)):
        stopped(desk, seed)
    assert reasons(desk) == [["stopped"]]


def test_an_event_of_the_lists_is_told_at_once_without_a_setting(desk: Desk, seed: Seed, core: str) -> None:
    """What the reader and every other event call; the pass of the job looks itself and sends nothing."""
    seed.run(UNSET, {})
    for passing in (True, False):
        effects = Effects()
        with prompted(context(desk, SOON)):
            with transaction(desk.hub.pool) as connection:
                renewal.keep(connection, UUID(desk.scene.org), SOON, effects=effects, passing=passing)
            effects.flush()
        assert reasons(desk) == ([] if passing else [["no_task"]])


@pytest.mark.parametrize("measures", [False, True])
def test_every_repository_whose_lists_the_hub_reads_is_covered(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch, measures: bool
) -> None:
    """A row of another repository as on 2027-01-02, which the hub measures or not: no list of repositories decides."""
    if measures:
        names = (*repositories.measured(), repositories.Repository(APP, 2, 30))
        monkeypatch.setattr(repositories, "measured", lambda: names)
    app = seed.repo(APP)
    seed.branch(app, "develop", head_sha=SHA_A, lists_sha=SHA_A)
    for name in LISTS:
        lists(seed, app, name)
    row(seed, app, TESTS, "unit", at=RUN, result="pass")
    assert warned(desk, SOON - timedelta(seconds=1)) == 0
    assert warned(desk, SOON) == 2
    due = "2026-12-31T00:20:48.000Z"
    why = "not_started" if measures else "not_measured"
    assert sorted(notices(desk)) == [(APP, 1, due, [why]), (CORE, 1, due, ["not_started"])]


def test_the_rows_of_a_file_develop_no_longer_has_are_no_reason(desk: Desk, seed: Seed, core: str) -> None:
    """They stay in the table and turn nothing red."""
    seed.run(UNSET, {})
    seed.run("UPDATE hub.core_list SET seen_sha = NULL WHERE list = %(list)s", {"list": TESTS})
    assert warned(desk, SOON) == 0


def begin(desk: Desk, now: datetime) -> None:
    """A device starts every VM of the run under way."""
    with transaction(desk.hub.pool) as connection:
        for job in store.waiting(connection, 50):
            placed = store.place(connection, job.id, DEVICE, now, SESSION)
            assert placed is not None
            assert store.claim(connection, placed, UUID(uuid7()), now) == "first"


@pytest.mark.parametrize(("late", "told"), [(timedelta(0), 0), (MINUTE, 1)])
def test_only_a_vm_that_ends_in_time_holds_the_warning_back(
    desk: Desk, seed: Seed, core: str, late: timedelta, told: int
) -> None:
    now = RED - rules.SILENT + late
    assert renewed(desk, now - 5 * MINUTE) == 1
    begin(desk, now)
    assert warned(desk, now) == told
    assert reasons(desk) == [["no_result"]] * told


def test_a_run_without_a_result_so_far_is_a_reason(desk: Desk, seed: Seed, core: str) -> None:
    """Waiting for its plan, for a device, and ended with the next try to come."""
    [by_hand] = start(desk, CORE)["runs"]
    assert warned(desk, NOON) == 1
    assert reasons(desk) == [["no_result"]]
    stop(desk, by_hand["id"])
    for ends in (False, True):
        seed.run(FORGOTTEN, {})
        if ends:
            fail(seed, NOON + MINUTE)
        else:
            assert renewed(desk) == 1
        assert warned(desk, NOON + 5 * MINUTE) == 1
        assert reasons(desk) == [["no_result"]]


def test_a_night_to_come_is_no_renewal(desk: Desk, seed: Seed, core: str) -> None:
    start = datetime(2026, 12, 31, 1, 0, tzinfo=UTC)
    seed.run(AGED, {"at": start + 2 * HOUR - owner.MAX_AGE, "row": ROW})
    assert warned(desk, start) == 1
    assert begun(desk, start) == 1
    assert warned(desk, start + MINUTE) == 0  # the same episode
    assert reasons(desk) == [["not_started"]]


@pytest.mark.parametrize(
    ("pull", "why"),
    [(("open", "develop"), "to_merge"), (("merged", "develop"), None), (("merged", "release"), "no_result")],
)
def test_a_result_is_told_until_it_is_merged_into_develop(
    desk: Desk, seed: Seed, core: str, pull: tuple[str, str], why: str | None
) -> None:
    """One merged into another branch renews no row of develop."""
    state, base = pull
    assert renewed(desk) == 1
    finish(desk, NOON + 10 * MINUTE)
    merged = {"merged_at": NOON + 20 * MINUTE} if state == "merged" else {}
    seed.pull(core, 7, state=state, base=base, **merged)
    assert warned(desk, NOON + 30 * MINUTE) == (0 if why is None else 1)
    assert reasons(desk) == ([] if why is None else [[why]])


@pytest.mark.parametrize("verdict", ["fail", "pass"])
def test_only_a_good_result_ends_the_warning_of_an_ignored_red_row(
    desk: Desk, seed: Seed, core: str, verdict: str
) -> None:
    """The line of a run that failed again keeps the ignore, so its merge leaves the row red from the same moment on."""
    assert renewed(desk) == 1
    finish(desk, NOON + 10 * MINUTE)
    seed.pull(core, 7, state="merged", merged_at=NOON + 20 * MINUTE)
    ends = f"{RED:%Y-%m-%dT%H:%M:%SZ}"
    line = {
        "was": ran("long", "2026-12-30T02:00:00Z", "fail") + ends,
        "becomes": ran("long", "2026-12-30T12:40:00Z", verdict) + (ends if verdict == "fail" else ""),
        "verdict": verdict,
    }
    seed.run(
        "UPDATE hub.measuring_row SET entry = 'long', was = %(was)s, becomes = %(becomes)s, verdict = %(verdict)s", line
    )
    ignored(seed, "long", "result = 'fail'")
    assert warned(desk, NOON + 30 * MINUTE) == (1 if verdict == "fail" else 0)
    assert reasons(desk) == ([["ignore_ends"]] if verdict == "fail" else [])


def test_an_open_pull_request_that_repairs_a_row_is_named_before_it_is_too_old(
    desk: Desk, seed: Seed, core: str
) -> None:
    repair = {"org_id": seed.org, "repo_id": core, "list": TESTS, "entry": ROW, "number": 9}
    asked = {"asking_task_id": seed.id(), "operation_id": seed.id(), "assigned_at": seed.now}
    seed.insert("entry_repair", {**repair, **asked})
    seed.pull(core, 9)
    assert warned(desk, SOON - timedelta(seconds=1)) == 0
    assert warned(desk, SOON) == 1
    assert reasons(desk) == [["to_merge"]]
    seed.run(FORGOTTEN, {})
    seed.run("UPDATE hub.core_pull SET state = 'closed'", {})
    assert warned(desk, SOON) == 1
    assert reasons(desk) == [["not_started"]]


def test_the_tries_are_used_up(desk: Desk, seed: Seed, core: str) -> None:
    now = NOON
    for tries in range(1, renewal.TRIES + 1):
        seed.run(FORGOTTEN, {})
        assert renewed(desk, now) == 1
        fail(seed, now + HOUR)
        assert warned(desk, now + 1.5 * HOUR) == 1
        assert reasons(desk) == [["tries_spent" if tries == renewal.TRIES else "no_result"]]
        now += 2 * HOUR


def stopped(desk: Desk, seed: Seed) -> None:
    [run] = desk.fleet.rows("SELECT id FROM hub.measuring_run WHERE ended_at IS NULL")
    stop(desk, str(run[0]))


def stands(_desk: Desk, seed: Seed) -> None:
    given = {"now": NOON, "why": "no_device"}
    seed.run("UPDATE hub.measuring_run SET stands_since = %(now)s, stands_at = %(now)s, stands_why = %(why)s", given)


def other(_desk: Desk, seed: Seed) -> None:
    """The run under way renews another row."""
    seed.run("UPDATE hub.measuring_row SET entry = 'long'", {})


@pytest.mark.usefixtures("core")
@pytest.mark.parametrize(
    ("change", "after", "reason"),
    [
        (stopped, 5 * MINUTE, "stopped"),
        (stands, 5 * MINUTE, "stands_still"),
        (other, 5 * MINUTE, "run_under_way"),
        (None, renewal.PATIENT, "no_device"),
    ],
)
def test_a_run_that_renews_nothing_is_a_reason(
    desk: Desk, seed: Seed, change: Callable[[Desk, Seed], None] | None, after: timedelta, reason: str
) -> None:
    assert renewed(desk) == 1
    if change is not None:
        change(desk, seed)
    assert warned(desk, NOON + after) == 1
    assert reasons(desk) == [[reason]]


def test_lists_the_hub_does_not_hold_are_a_reason(desk: Desk, seed: Seed, core: str) -> None:
    seed.run("UPDATE hub.core_branch SET lists_sha = NULL WHERE name = 'develop'", {})
    assert warned(desk, SOON) == 1
    assert reasons(desk) == [["lists_not_read"]]
    seed.run("UPDATE hub.core_branch SET lists_sha = head_sha WHERE name = 'develop'", {})
    seed.run(FORGOTTEN, {})
    seed.run(REFUSED, {})
    assert warned(desk, SOON) == 1
    assert reasons(desk) == [["lists_refused"]]


def test_a_shorter_lead_time_leaves_its_first_half_to_the_renewal(desk: Desk, seed: Seed, core: str) -> None:
    """No renewal begins earlier, so a row is not missed before."""
    seed.run(LEADS, {"hours": 4})
    assert warned(desk, RED - 2 * HOUR - MINUTE) == 0
    assert warned(desk, RED - 2 * HOUR) == 1


def test_a_repository_known_by_its_alias_is_named_by_it(desk: Desk, seed: Seed, core: str) -> None:
    [back] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE alias = 'back'")
    lists(seed, str(back[0]), TESTS)
    row(seed, str(back[0]), TESTS, "unit", at=RUN, result="pass")
    seed.run(UNSET, {})
    assert warned(desk, SOON) == 2
    assert sorted(notice[0] for notice in notices(desk)) == ["back", CORE]


def test_nobody_is_told_who_switched_it_off(desk: Desk, seed: Seed, core: str) -> None:
    seed.run(
        "INSERT INTO hub.user_settings (user_id, model_access, locale, updated_at, work_notifications)"
        " VALUES (%(user)s, 'auto', 'en', %(now)s, '{\"branches\": false}'::jsonb)"
        " ON CONFLICT (user_id) DO UPDATE SET work_notifications = EXCLUDED.work_notifications",
        {"user": desk.scene.admin.id, "now": seed.now},
    )
    seed.run(UNSET, {})
    assert warned(desk, SOON) == 0
    assert notices(desk) == []


def test_the_job_warns_in_production_alone_and_after_its_starts(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    [job] = [job for job in jobs.JOBS if job.name == "measuring.renew"]
    soon: list[tuple[str, float]] = []
    monkeypatch.setattr(jobs, "next_pass", lambda name, seconds: soon.append((name, seconds)))
    assert job.run(context(desk, NOON)) == 1
    assert (reasons(desk), soon) == ([], [("measuring.renew", 15.0)])  # the row was due before this first pass
    now = NOON + expiry.SETTLES
    assert job.run(context(desk, now)) == 0
    assert (reasons(desk), len(soon)) == ([["no_result"]], 1)  # of the run it started just before
    seed.run(FORGOTTEN, {})
    seed.run(UNSET, {})
    fail(seed, now)
    assert job.run(context(desk, now, "staging")) == 0
    assert notices(desk) == []

    def broken(_context: Any) -> int:
        raise ValueError

    monkeypatch.setattr(jobs, "renew_waiting", broken)
    for after in (timedelta(0), expiry.SETTLES):
        with pytest.raises(ValueError):  # noqa: PT011 - the job's own error, not one of the warning
            job.run(context(desk, now + after))
    assert reasons(desk) == [["no_task"]]


@pytest.mark.parametrize("lost", [False, True])
def test_the_job_tells_a_lost_event_from_the_time(
    desk: Desk, seed: Seed, core: str, caplog: pytest.LogCaptureFixture, lost: bool
) -> None:
    """A warning the time began is told at once; one an event began is left to the event path for a moment, then told
    and logged as a defect of that path (KONZEPT E-105)."""
    seed.run(UNSET, {})
    if lost:
        seed.run(AGED, {"at": RUN + 2 * DAY, "row": ROW})
    assert passed(desk, SOON - MINUTE) == (0, False)
    if lost:  # the row is old again, and no signal says so
        seed.run(AGED, {"at": RUN - HOUR, "row": ROW})
        assert passed(desk, SOON) == (0, True)
        assert notices(desk) == []
    assert passed(desk, SOON + expiry.SETTLES) == (1, False)
    assert reasons(desk) == [["no_task"]]
    assert (f"metric {expiry.MISSED_METRIC} repository={core}" in caplog.text) is lost
    assert passed(desk, SOON + 5 * MINUTE) == (0, False)


def test_an_event_that_tells_in_time_is_no_lost_one(
    desk: Desk, seed: Seed, core: str, caplog: pytest.LogCaptureFixture
) -> None:
    seed.run(UNSET, {})
    assert passed(desk, SOON + HOUR) == (0, True)
    assert warned(desk, SOON + HOUR) == 1
    assert passed(desk, SOON + HOUR + expiry.SETTLES) == (0, False)
    assert expiry.MISSED_METRIC not in caplog.text


def test_a_new_admin_hears_at_once_of_what_nobody_was_told(desk: Desk, seed: Seed, core: str) -> None:
    """Not with the next pass of the job: the entry of the organization's log brings the look."""
    role = "UPDATE hub.org_member SET role = %(role)s WHERE principal_id = %(user)s"
    seed.run(UNSET, {})
    seed.run(role, {"role": "member", "user": desk.scene.admin.id})
    assert warned(desk, SOON) == 0
    seed.run(role, {"role": "admin", "user": desk.scene.admin.id})
    with prompted(context(desk, SOON)):
        signals.emit("log.appended", org_id=UUID(desk.scene.org), seq=1)
    assert reasons(desk) == [["no_task"]]


def test_who_switches_the_notices_on_hears_at_once_of_what_nobody_was_told(desk: Desk, seed: Seed, core: str) -> None:
    seed.run(UNSET, {})
    for wanted in (False, True):
        body = {"model_access": "auto", "model_id": None, "locale": "en", "work_notifications": {"branches": wanted}}
        with prompted(context(desk, SOON)):
            answer = desk.scene.admin.browser.put("/v1/me/settings", json=body)
            assert answer.status_code == 200, answer.text
        assert reasons(desk) == ([["no_task"]] if wanted else [])


def test_the_look_waits_for_no_start_for_long(desk: Desk, seed: Seed, core: str) -> None:
    """The worker tells every notification: a held repository is left to a look behind the work that waits."""
    seed.run(UNSET, {})
    with transaction(desk.hub.pool) as holder:
        store.lock(holder, UUID(core))
        began = time.perf_counter()
        assert expiry.warn_waiting(context(desk, SOON)) == (0, True)
        assert time.perf_counter() - began < 5
    assert warned(desk, SOON) == 1


def test_the_look_waits_for_no_table_for_long(desk: Desk, seed: Seed, core: str, migrated_db: HubDatabase) -> None:
    """Also not before it knows its repositories, as while a release changes one of their tables."""
    seed.run(UNSET, {})
    with migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("LOCK TABLE hub.core_list IN ACCESS EXCLUSIVE MODE")
        began = time.perf_counter()
        assert expiry.warn_waiting(context(desk, SOON)) == (0, True)
        assert time.perf_counter() - began < 5
    assert warned(desk, SOON) == 1


def test_a_look_waits_for_one_held_repository_and_takes_it_last_the_next_time(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """However many are held, each look holds the notification worker up for one wait, and the free one is told. The job
    has a thread of its own and goes on through all."""
    seed.run(UNSET, {})
    [back] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE alias = 'back'")
    app = seed.repo(APP)
    seed.branch(app, "develop", head_sha=SHA_A, lists_sha=SHA_A)
    for repo in (str(back[0]), app):
        lists(seed, repo, TESTS)
        row(seed, repo, TESTS, "unit", at=RUN, result="pass")
    with transaction(desk.hub.pool) as connection:
        one, two, free = (found[1] for found in connection.execute(expiry._READ).fetchall())
    asked, lock = list[UUID](), store.lock

    def noted(connection: store.Connection, repo: UUID) -> None:
        asked.append(repo)
        lock(connection, repo)

    monkeypatch.setattr(store, "lock", noted)

    def look(*, passing: bool = False) -> tuple[tuple[int, bool], list[UUID]]:
        asked.clear()
        return expiry.warn_waiting(context(desk, SOON), passing=passing), list(asked)

    with transaction(desk.hub.pool) as holder:
        lock(holder, one)
        lock(holder, two)
        assert look() == ((0, True), [one])
        assert look() == ((0, True), [two])
        assert look() == ((1, True), [free, one])
        assert look(passing=True) == ((0, True), [free, two, one])
    assert look() == ((2, False), [free, two, one])
    assert look() == ((0, False), [one, two, free])


def test_a_look_that_met_a_lock_comes_again_by_itself(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notification worker looks again behind what waits, without another event and without the job."""
    look, refused, looks = expiry.warn_waiting, Event(), list[tuple[int, bool]]()

    def seen(context: Any) -> tuple[int, bool]:
        looks.append(look(context))
        refused.set()
        return looks[-1]

    monkeypatch.setattr(expiry, "warn_waiting", seen)
    seed.run(UNSET, {})
    with prompted(context(desk, SOON)), transaction(desk.hub.pool) as holder:
        store.lock(holder, UUID(core))
        signals.emit("log.appended", org_id=UUID(desk.scene.org), seq=1)
        assert refused.wait(10)
    assert (looks[0], looks[-1]) == ((0, True), (1, False))
    assert reasons(desk) == [["no_task"]]


def test_an_error_holds_up_its_own_repository_alone(
    desk: Desk, seed: Seed, core: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    [back] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE alias = 'back'")
    lists(seed, str(back[0]), TESTS)
    seed.run(UNSET, {})
    warn = expiry._warn

    def half(connection: Any, read: expiry.Read, now: datetime, *, passing: bool) -> bool:
        if read.id == back[0]:
            raise ValueError
        return warn(connection, read, now, passing=passing)

    monkeypatch.setattr(expiry, "_warn", half)
    assert warned(desk, SOON) == 1
    assert f"measuring.renew repository={back[0]}: no warning written" in caplog.text


@pytest.mark.timing
def test_the_warning_beside_the_runs_of_many_nights(
    desk: Desk, seed: Seed, core: str, migrated_db: HubDatabase
) -> None:
    """ADR-1191 section 6 for the last step of the job `measuring.renew`: every one of `ROWS` rows of the list is about
    to be too old, beside `NIGHTS` nights of the repository with every row and as many notices of its branches. The
    test judges no time: it runs only in a measuring run, which fails for a statement over the bound."""
    values = {"org": UUID(seed.org), "repo": UUID(core), "device": DEVICE, "now": NOON}
    counts = {"nights": NIGHTS, "jobs": JOBS, "rows": ROWS}
    listed = (
        "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at)"
        " SELECT %(org)s, %(repo)s, 'develop', 'response-times', 'GET /v1/' || j || '/' || k, 'run', %(at)s"
        " FROM generate_series(1, %(jobs)s) AS j, generate_series(1, 5) AS k WHERE (j - 1) * 5 + k <= %(rows)s"
    )
    told = (
        "INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at)"
        " SELECT gen_random_uuid(), %(org)s, 'branch.expiring', %(org)s, gen_random_uuid() || ':1:1:1:no_task:a/b',"
        " %(now)s FROM generate_series(1, 20000)"
    )
    with statement_budget.fixture_setup("nights"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in (_RUNS, _JOBS, _ROWS, listed, told):
            admin.execute(statement, {**values, **counts, "at": RUN})
    tables = ("measuring_run", "measuring_job", "measuring_row", "core_list_row", "notification")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    durations = []
    for expected, look in ((1, partial(warned, desk, NOON)), (0, partial(warned, desk, NOON + 5 * MINUTE))):
        started = time.perf_counter()
        assert look() == expected
        durations.append(time.perf_counter() - started)
    print("ADR-1191 expiry.warn_waiting ms:", [round(seconds * 1000, 1) for seconds in durations])
