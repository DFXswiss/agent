"""The CI controller of the hub and its queue (ADR-1316 P11a and P11b): real PostgreSQL, the jobs as the hub runs them,
the routes as a device calls them; GitHub is a double (`support.GitHub`)."""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, without_audit_lock
from agent_hub.capacity import ci_retry
from agent_hub.cicontrol import LINKS_JOB, PLAN_JOB, STATUSES_JOB, jobs, lead, statuses, store
from agent_hub.ciplace import jobs as rounds
from agent_hub.ciplace import store as places
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.events.store import ci_run_binding
from agent_hub.features import CI_CHECK_ANYWHERE
from agent_hub.jobs import runner
from agent_hub.measuring import sources
from agent_hub.measuring.writer import NotWritten
from agent_hub.prflow import checkrun, unled
from agent_hub.pulls import mergebase, told
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.scheduler import diskroom, occupancy
from tests.platform.hub.capacity.test_moves import ROOM
from tests.platform.hub.cicontrol.support import (
    BACKEND,
    BASE,
    BASE_LINK,
    LINK,
    MERGE_BASE,
    NUMBER,
    Scene,
    document,
    github,
    scene,
)
from tests.platform.hub.cistart.support import device_open
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.merging.support import HEAD
from tests.platform.hub.prflow.test_cistatus_timing import _each_call
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["github", "scene"]
OPEN_PULLS, KEPT_ROWS = 1_000, 100_000
"""Far more open pull requests than a repository whose checks the platform runs has, and audit rows of checks."""


def test_a_reviewed_head_runs_its_light_checks_on_a_device_and_shows_them(scene: Scene) -> None:
    """The whole way of a head with no controller on any device: held until its Review 1, placed, linked, claimed,
    reported and green."""
    scene.turn()
    assert scene.orders() == []
    assert scene.github.last() == ("pending", "waiting for a clean Review 1 record of this head")
    scene.review()
    scene.turn()
    found = scene.orders()
    assert [order["check"]["name"] for order in found] == ["checks", "format"]
    [order, _other] = found
    assert order["check"] == {
        "name": "checks",
        "command": "make checks",
        "cwd": ".",
        "cpus": 1,
        "timeout_seconds": 600,
    }
    assert order["head"] == {"repo": BACKEND, "number": NUMBER, "sha": HEAD, "base_ref": "develop"}
    assert (order["state"], order["url"], order["owner"]["task_id"]) == ("placed", LINK, scene.task)
    assert order["base"] == {"sha": MERGE_BASE, "url": BASE_LINK}
    assert scene.report(order, "running")["claimed"] is True
    scene.turn()
    assert scene.github.last("agent/checks") == ("pending", "running")
    [claimed] = [item for item in scene.orders() if item["id"] == order["id"]]
    assert (claimed["state"], claimed["url"], claimed["base"]) == ("running", None, None)
    scene.report(order, "ended")
    scene.carry()
    scene.turn()
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")
    assert scene.github.last() == ("success", "2 of 2 passed")
    assert scene.orders() == []
    before = len(scene.github.sent)
    scene.turn()
    assert len(scene.github.sent) == before  # nothing is written twice
    assert scene.github.posted == []  # and no commit status beside the check runs
    kept = audit_rows(scene.desk, "ci.job")
    assert {row[:2] for row in kept} == {("hub", None)}
    assert [row[3]["stage"] for row in kept] == ["accepted", "ended", "ended"]


def test_the_queue_of_the_hub_serves_whatever_the_switch_of_the_placement_says(scene: Scene) -> None:
    scene.review()
    with scene.without(CI_CHECK_ANYWHERE):
        scene.turn()
        assert scene.carry() == ["checks", "format"]
        scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")


def test_the_hub_stays_silent_while_a_devices_controller_asks_and_takes_over_after_it(scene: Scene) -> None:
    scene.review()
    scene.asks()
    assert not jobs.leads(scene.context)
    scene.turn()
    assert (scene.github.sent, scene.checks()) == ([], {})
    scene.wait(int(lead.SILENT.total_seconds()))
    scene.desk.online(scene.checkpoints.outbox.device)
    scene.turn()
    assert jobs.leads(scene.context)
    assert set(scene.checks()) == {"checks", "format"}


def test_the_time_the_hub_was_down_is_no_silence_of_the_controller(scene: Scene) -> None:
    scene.review()
    scene.asks()
    scene.wait(60)
    scene.hub.clock.advance(3600)  # no hub looked, and no controller could ask
    scene.wait(int(lead.SILENT.total_seconds()))
    assert not jobs.leads(scene.context)
    assert scene.checks() == {}
    scene.wait(60)
    assert jobs.leads(scene.context)
    scene.hub.clock.advance(3600)  # a hub that leads goes on after its own restart
    jobs.plan(scene.context)
    assert jobs.leads(scene.context)


def test_a_controller_that_comes_back_leaves_no_check_run_of_the_hub_open(scene: Scene) -> None:
    scene.review()
    scene.turn()
    assert scene.github.last() == ("pending", "0 of 2 running, 2 queued")
    scene.asks()
    assert not jobs.leads(scene.context)
    rerun = scene.start("checks", rerun=True)
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")
    assert scene.ended(rerun)[0] == "open"  # the controller's
    scene.set(head_sha="d" * 40)
    scene.turn()
    heads = scene.desk.rows("SELECT head_sha, state FROM hub.ci_head")
    assert [tuple(row) for row in heads] == [(HEAD, "ended")]
    assert scene.github.unfinished() == []


def test_only_a_device_that_can_run_the_controller_silences_the_hub(scene: Scene) -> None:
    assert device_open(scene.checkpoints)[0] == 200  # an organization's own device
    assert jobs.leads(scene.context)
    scene.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", scene.repo)
    scene.asks()  # a platform device without a repository the platform checks
    assert jobs.leads(scene.context)
    scene.desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", scene.repo)
    scene.asks()
    assert not jobs.leads(scene.context)


def test_a_review_after_the_controller_came_back_frees_the_checks_the_hub_took(scene: Scene) -> None:
    scene.turn()
    scene.asks()
    scene.review()
    scene.turn()
    assert not jobs.leads(scene.context)
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")


def test_a_pass_behind_another_one_changes_no_head(scene: Scene) -> None:
    """A hub process that read the pull request before a push and acts after another one took the new head."""
    scene.review()
    jobs.plan(scene.context)
    behind = jobs.Pass(scene.context)
    scene.set(head_sha="d" * 40)
    jobs.plan(scene.context)

    def heads() -> list[tuple[str, str]]:
        rows = scene.desk.rows("SELECT head_sha, state FROM hub.ci_head")
        return sorted((row[0], row[1]) for row in rows)

    after = sorted([(HEAD, "ended"), ("d" * 40, "open")])
    assert heads() == after
    behind.heads(led=True)
    assert heads() == after


def test_a_pass_that_read_an_open_pull_request_takes_no_closed_one(scene: Scene) -> None:
    behind = jobs.Pass(scene.context)
    scene.set(state="closed")
    behind.heads(led=True)
    assert scene.desk.rows("SELECT id FROM hub.ci_head") == []


def test_a_pass_changes_nothing_while_another_hub_process_does(scene: Scene) -> None:
    with scene.hub.pool.connection() as connection:
        assert store.locked(connection)
        jobs.plan(scene.context)
    assert scene.desk.rows("SELECT id FROM hub.ci_head") == []
    jobs.plan(scene.context)
    assert len(scene.desk.rows("SELECT id FROM hub.ci_head")) == 1


def test_a_change_that_fails_is_left_to_the_next_pass(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> None:
        raise RuntimeError("no room")

    with monkeypatch.context() as patched:
        patched.setattr(store, "open_head", broken)
        assert jobs.plan(scene.context) == 0
    assert jobs.plan(scene.context) == 1


def test_a_start_for_a_pull_request_nobody_bears_is_refused(scene: Scene) -> None:
    scene.set(responsible_task=None)
    start = scene.start("checks")
    jobs.plan(scene.context)
    assert scene.ended(start) == ("refused", "not_from_session", True, None)


def test_the_last_words_of_a_head_that_is_over_are_given_up_after_a_while(scene: Scene) -> None:
    jobs.plan(scene.context)
    scene.set(state="closed")
    jobs.plan(scene.context)
    scene.hub.clock.advance(int(statuses.GIVE_UP.total_seconds()))
    assert jobs.write_statuses(scene.context) == 0
    [head] = scene.desk.rows("SELECT state, settled_at IS NOT NULL FROM hub.ci_head")
    assert (tuple(head), scene.github.sent, scene.github.posted) == (("ended", True), [], [])


def test_a_start_waits_when_another_pass_ended_its_head(scene: Scene) -> None:
    scene.review()
    jobs.plan(scene.context)
    start = scene.start("checks", rerun=True)
    now, found = scene.hub.clock(), scene.github.at("", "", "")
    assert found is not None
    with scene.hub.pool.connection() as connection:
        [head], [order] = store.open_heads(connection), store.open_starts(connection, now)
        store.end_head(connection, head.id, "definition", now)
        assert store.take(connection, order, head, found, cleared=True, now=now) is None
    assert scene.ended(start)[0] == "open"


def test_a_pass_takes_nothing_new_once_a_controller_asked_meanwhile(scene: Scene) -> None:
    """The controller comes back while the pass reads the definitions: the pass still ends what the hub took."""
    scene.review()
    behind = jobs.Pass(scene.context)
    scene.asks()
    behind.heads(led=True)
    assert scene.desk.rows("SELECT id FROM hub.ci_head") == []

    scene.silent()
    jobs.plan(scene.context)
    start = scene.start("checks", rerun=True)
    behind = jobs.Pass(scene.context)
    scene.asks()
    behind.starts()
    assert scene.ended(start)[0] == "open"
    behind.bearers = {}
    behind.starts()  # nor is it refused
    assert scene.ended(start)[0] == "open"
    scene.set(head_sha="d" * 40)
    jobs.Pass(scene.context).heads(led=True)
    heads = scene.desk.rows("SELECT head_sha, state FROM hub.ci_head")
    assert [tuple(row) for row in heads] == [(HEAD, "ended")]


def test_the_question_of_a_controller_waits_for_what_the_hub_takes(scene: Scene) -> None:
    with scene.hub.pool.connection() as connection:
        assert lead.holds(connection)
        with scene.hub.pool.connection() as other:
            other.execute("SET LOCAL lock_timeout = '50ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                other.execute("UPDATE hub.ci_controller SET leads = false WHERE id = 1")
            other.rollback()
    scene.asks()
    with scene.hub.pool.connection() as connection:
        assert not lead.holds(connection)


def test_a_start_another_pass_ended_runs_no_check_again(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.carry()
    scene.turn()
    start = scene.start("checks", rerun=True)
    now, found = scene.hub.clock(), scene.github.at("", "", "")
    assert found is not None
    with scene.hub.pool.connection() as connection:
        [head], [order] = store.open_heads(connection), store.open_starts(connection, now)
        assert store.take(connection, order, head, found, cleared=True, now=now) == []
    done = scene.ended(start)
    assert (done[0], scene.checks()["checks"]) == ("taken", ("queued", None, 2))
    scene.turn()
    scene.carry()
    scene.turn()  # the rerun has ended, so only the start's own state keeps a third one away
    ran = scene.checks()["checks"]
    assert ran[2] == 2
    assert ran[0] in store.FINAL
    with scene.hub.pool.connection() as connection:
        assert store.take(connection, order, head, found, cleared=True, now=now) is None
    assert (scene.ended(start), scene.checks()["checks"]) == (done, ran)


def test_a_start_for_an_older_commit_is_left_alone(scene: Scene) -> None:
    scene.review()
    start = scene.start("checks", rerun=True)  # for `HEAD`
    scene.set(head_sha="d" * 40)
    behind = jobs.Pass(scene.context)
    behind.heads(led=True)
    behind.starts()
    assert scene.ended(start)[0] == "open"
    assert scene.checks()["checks"][2] == 1


def test_every_device_that_carries_a_check_of_a_run_writes_its_page(scene: Scene) -> None:
    scene.review()
    scene.turn()
    first, second = scene.orders()
    devices = [str(row[0]) for row in scene.desk.rows("SELECT id FROM hub.device ORDER BY id")]
    own = str(scene.checkpoints.outbox.device.id)
    other = next(device for device in devices if device != own)
    owner = first["owner"]
    header = {name: owner[f"{name}_id"] for name in ("session", "task")} | {"scope_id": owner["wg_id"]}

    def bind(author: str, **changed: str) -> str | None:
        with scene.hub.pool.connection() as connection:
            try:
                ci_run_binding(connection, {**header, "author": author, "ref": first["run"], **changed})
            except HubError as refused:
                return refused.code
        return None

    assert [bind(own), bind(other)] == [None, "author_not_writer"]
    scene.desk.execute("UPDATE hub.ci_placement SET target_id = %s WHERE id = %s", other, second["id"])
    assert [bind(own), bind(other)] == [None, None]
    scene.report(first, "refused")
    assert bind(own) is None  # it gave the check back after its first event
    assert bind(own, task=uuid7()) == "author_not_writer"


def too_large(scene: Scene, count: int) -> None:
    """So many waiting checks no device can take, first in the queue and new."""
    scene.desk.execute(
        "WITH made AS (INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds,"
        " n, attempt, held, state, not_before, created_at) SELECT gen_random_uuid(), c.head_id, c.org_id,"
        " 'large-' || i, 19, c.command, c.cwd, 64, c.timeout_seconds, 1, 1, false, 'queued', c.not_before, c.created_at"
        " FROM hub.ci_check c, generate_series(1, %s) i WHERE c.name = 'checks' RETURNING id, head_id)"
        " INSERT INTO hub.ci_placement (id, check_id, session_id, wg_id, cpus, priority, state, created_at)"
        f" SELECT {V7}, m.id, h.session_id, h.wg_id, 64, 0, 'requested', %s"
        " FROM made m JOIN hub.ci_head h ON h.id = m.head_id",
        count,
        scene.hub.clock(),
    )


def test_checks_no_device_can_take_hold_the_queue_only_for_a_while(scene: Scene) -> None:
    scene.review()
    jobs.plan(scene.context)
    too_large(scene, places.DUE_MAX + 5)
    scene.turn()
    assert scene.orders() == []
    scene.hub.clock.advance(int(places.HOLDS_FOR.total_seconds()))
    scene.desk.online(scene.checkpoints.outbox.device)
    scene.desk.execute(
        "UPDATE hub.ci_placement SET created_at = %s WHERE cpus < 64", scene.hub.clock() - timedelta(seconds=1)
    )
    scene.turn()
    assert {order["check"]["name"] for order in scene.orders()} == {"checks", "format"}


@contextmanager
def lock_held(database: HubDatabase, key: int) -> Iterator[None]:
    """Another transaction holds the advisory lock `key`, and one more stands in its queue all the while."""
    take = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"

    def stand_behind() -> None:
        with psycopg.connect(database.writer_url) as behind:
            behind.execute(take, (key,))

    queued = threading.Thread(target=stand_behind)
    with psycopg.connect(database.writer_url) as holder, psycopg.connect(database.writer_url, autocommit=True) as look:
        holder.execute(take, (key,))
        queued.start()
        try:
            until = time.monotonic() + 30
            while look.execute(WAITERS, (key,)).fetchone() != (1,):
                assert time.monotonic() < until
                time.sleep(0.01)
            yield
        finally:
            holder.rollback()
            queued.join(30)


WAITERS = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND objid = %s::bigint AND NOT granted"
    " AND database = (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database())"
)
FULL = {**ROOM, "memory_free_mib": 1000}
"""A device whose free RAM holds no check."""
NO_ROOM = "no device had room for a 1-core CI VM at "
NOT_JUDGED = "not judged now: earlier checks or other work of the hub went first; waits since "


def said(scene: Scene, name: str) -> str:
    """The text of the newest check run of the check, after a pass."""
    scene.write()
    found = scene.github.last(f"agent/{name}")
    assert found is not None
    assert found[0] == "pending"
    return found[1]


def in_line(scene: Scene) -> list[str]:
    """The names of the checks in the order of the queue."""
    rows = scene.desk.rows(
        "SELECT c.name FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id"
        " ORDER BY p.priority, p.created_at, p.id"
    )
    return [str(name) for (name,) in rows]


def test_a_check_a_device_has_room_for_is_placed_by_the_next_round_under_load(
    scene: Scene, migrated_db: HubDatabase
) -> None:
    """The writers of the audit chain wait for their lock one behind the other, so a try of it never succeeds: the next
    round of the job places every check all the same."""
    scene.review()
    jobs.plan(scene.context)
    with lock_held(migrated_db, AUDIT_LOCK):
        assert rounds.run(scene.context) == 2
    assert {order["check"]["name"] for order in scene.orders()} == {"checks", "format"}


def test_a_check_no_round_judged_never_says_that_there_is_no_room(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rounds, "STEP_RETRY_SECONDS", 0.05)
    scene.review()
    jobs.plan(scene.context)
    first, second = in_line(scene)
    since = f"{scene.hub.clock():%H:%M} UTC"
    scene.hub.clock.advance(61)
    scene.desk.online(scene.checkpoints.outbox.device, ROOM)
    assert said(scene, first) == f"in the queue for the next round of placements; waits since {since}"
    with lock_held(migrated_db, occupancy.LOCK):
        assert rounds.run(scene.context) == 0
    assert said(scene, first) == said(scene, second) == NOT_JUDGED + since
    assert rounds.run(scene.context) == 2
    assert said(scene, first) == "queued"


def test_what_a_round_changes_for_a_waiting_check_wakes_the_writer_at_once(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: a new reason to wait and the end of the wait reach the check run by an event, not by the interval
    of the job that writes it."""
    woken: list[str] = []
    monkeypatch.setattr(rounds, "wake", woken.append)
    monkeypatch.setattr(rounds, "STEP_RETRY_SECONDS", 0.05)
    scene.review()
    jobs.plan(scene.context)
    with lock_held(migrated_db, occupancy.LOCK):
        assert rounds.run(scene.context) == 0
    assert woken == [STATUSES_JOB]
    assert rounds.run(scene.context) == 2
    assert woken == [STATUSES_JOB] * 3


def test_a_step_wakes_the_writer_before_the_next_one_which_may_fail(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[str] = []
    steps: list[int] = []
    real = rounds.step

    def step(*args: Any, **named: Any) -> Any:
        steps.append(len(woken))
        if len(steps) == 2:
            raise RuntimeError("invented")
        return real(*args, **named)

    monkeypatch.setattr(rounds, "wake", woken.append)
    monkeypatch.setattr(rounds, "step", step)
    scene.review()
    jobs.plan(scene.context)
    with pytest.raises(RuntimeError, match="invented"):
        rounds.run(scene.context)
    assert (steps, woken) == ([0, 1], [STATUSES_JOB])
    assert len(scene.orders()) == 1


def test_the_end_of_running_checks_of_a_lost_device_wakes_the_writer(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.review()
    scene.turn()
    for order in scene.orders():
        scene.report(order, "running")
    scene.desk.offline(scene.checkpoints.outbox.device)
    scene.hub.clock.advance(int(places.RUNNING_LOST.total_seconds()) + 1)
    woken: list[str] = []
    monkeypatch.setattr(rounds, "wake", woken.append)
    rounds.run(scene.context)
    assert scene.desk.rows("SELECT state, reason FROM hub.ci_placement") == [("gone", places.VM_LOST)] * 2
    assert woken == [STATUSES_JOB] * 2


def test_the_check_run_begins_to_say_why_it_waits_by_an_event(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job of the check runs runs by wakes alone here. The wake of the time from which a check run says why comes at
    once, with the scene's clock set to that time; without it the check run would stay `queued`."""

    def wake(name: str, after: float = 0.0) -> bool:
        if after:
            scene.hub.clock.advance(int(after))
        return runner.wake(name)

    monkeypatch.setattr(jobs, "wake", wake)
    [writer] = [
        replace(job, interval_seconds=3600, initial_delay_seconds=3600) for job in jobs.JOBS if job.name == STATUSES_JOB
    ]
    since = f"{scene.hub.clock():%H:%M} UTC"
    expected = ("pending", f"in the queue for the next round of placements; waits since {since}")
    scene.review()

    async def run() -> None:
        running = runner.JobRunner([writer], scene.context, workers=1, start_offsets=runner.no_offsets)
        running.start()
        await asyncio.sleep(0.05)
        try:
            await asyncio.to_thread(jobs.plan, scene.context)
            async with asyncio.timeout(20):
                while scene.github.last("agent/checks") != expected:
                    await asyncio.sleep(0.01)
        finally:
            await running.stop()

    asyncio.run(run())


def test_why_a_check_waits_is_kept_for_each_device_and_none_of_them_is_public(scene: Scene) -> None:
    """The hub keeps every device of the workgroup with its own reason and renews them only now and then, since each
    change is a write to GitHub. The check run is public: it says that none had room and when, nothing of a device."""
    first, other = scene.checkpoints.outbox.device.id, scene.desk.scene.other_device.id

    def round_after(seconds: int) -> tuple[str, dict[str, str]]:
        """What the check run says and the reason kept for each device."""
        scene.hub.clock.advance(seconds)
        scene.desk.online(scene.checkpoints.outbox.device, FULL)
        rounds.run(scene.context)
        name = in_line(scene)[0]
        [(kept,)] = scene.desk.rows(
            "SELECT p.waits->'devices' FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id"
            " WHERE c.name = %s",
            name,
        )
        return said(scene, name), kept

    scene.desk.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        scene.hub.clock(),
        uuid7(),
        other,
    )
    scene.review()
    jobs.plan(scene.context)
    asked = f"{scene.hub.clock():%H:%M} UTC"
    text, kept = round_after(61)
    judged = f"{scene.hub.clock():%H:%M} UTC"
    assert text == f"{NO_ROOM}{judged}; waits since {asked}"
    assert kept == {first: "memory", other: places.PAUSED}
    assert said(scene, in_line(scene)[1]) == NOT_JUDGED + asked
    scene.desk.execute(
        "UPDATE hub.device SET placement_paused_at = NULL, placement_paused_by = NULL,"
        " placement_pause_reason = NULL WHERE id = %s",
        other,
    )
    scene.desk.offline(scene.desk.scene.other_device)
    writes = len(scene.github.sent)
    assert round_after(60) == (text, kept)
    assert len(scene.github.sent) == writes
    _, kept = round_after(int(places.TOLD_EVERY.total_seconds()))
    assert kept == {first: "memory", other: places.OFFLINE}
    scene.desk.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, 0, %s, %s)",
        other,
        bytes(64),
        scene.hub.clock(),
    )  # no candidate of a workgroup any more, and kept all the same
    _, kept = round_after(int(places.TOLD_EVERY.total_seconds()))
    assert kept == {first: "memory", other: places.OUTSIDE}
    public = "\n".join(f"{run.title} {run.text}" for run in scene.github.runs.values())
    assert [device for device in (first, other) if device[:8] in public] == []


def test_a_device_that_refuses_a_check_changes_its_words_no_faster_than_a_judgement(scene: Scene) -> None:
    """A check placed after a judgement without room keeps the words of that judgement until a device claims it, so
    placements and refusals in turn write nothing to GitHub."""
    device = scene.checkpoints.outbox.device
    scene.review()
    jobs.plan(scene.context)
    first = in_line(scene)[0]
    scene.hub.clock.advance(61)
    scene.desk.online(device, FULL)
    rounds.run(scene.context)
    text = said(scene, first)
    assert text.startswith(NO_ROOM)
    scene.desk.online(device, ROOM)
    assert rounds.run(scene.context) == 2
    scene.write()
    writes = len(scene.github.sent)
    scene.bases()
    for _ in range(3):
        jobs.links(scene.context)
        [order] = [item for item in scene.orders() if item["check"]["name"] == first]
        assert said(scene, first) == text
        scene.report(order, "refused")
        assert said(scene, first) == text
        rounds.run(scene.context)  # no other device: judged again and the refusal forgotten
        rounds.run(scene.context)  # and placed there again
    assert len(scene.github.sent) == writes
    jobs.links(scene.context)
    [order] = [item for item in scene.orders() if item["check"]["name"] == first]
    assert scene.report(order, "running")["claimed"] is True
    jobs.plan(scene.context)
    assert said(scene, first) == "running"


def test_a_check_behind_a_refused_one_keeps_its_judgement_for_a_while(scene: Scene) -> None:
    """The check behind is judged while the earlier one is placed and stands behind it again after each refusal: its
    words change at most every `TOLD_EVERY`."""
    device = scene.checkpoints.outbox.device
    one_check = {**ROOM, "memory_free_mib": 3000}  # the RAM of one check of one core (2048 MiB), not of two
    scene.review()
    jobs.plan(scene.context)
    first, second = in_line(scene)
    # the scene's session without a VM reserves its RAM until then
    scene.hub.clock.advance(diskroom.PENDING_SECONDS + 1)
    scene.desk.online(device, one_check)
    assert rounds.run(scene.context) == 1
    text = said(scene, second)
    assert text.startswith(NO_ROOM)
    scene.bases()
    jobs.links(scene.context)
    [order] = scene.orders()
    assert order["check"]["name"] == first
    scene.report(order, "refused")
    rounds.run(scene.context)  # the earlier one has no other device and holds the queue
    assert said(scene, second) == text
    scene.hub.clock.advance(int(places.TOLD_EVERY.total_seconds()))
    scene.desk.online(device, FULL)
    rounds.run(scene.context)
    assert said(scene, second).startswith(NOT_JUDGED)


@pytest.mark.timing
def test_the_statements_that_keep_why_checks_wait_stay_within_the_maximum(
    scene: Scene, migrated_db: HubDatabase
) -> None:
    """ADR-1191, each call on a real PostgreSQL: a full round of checks not judged, and one without room, beside the
    ended placements the hub keeps."""
    scene.review()
    jobs.plan(scene.context)
    too_large(scene, places.DUE_MAX)
    with migrated_db.admin() as admin:
        admin.execute(
            "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib,"
            " order_sealed, target_id, state, result_sealed, created_at, placed_at, started_at, ended_at)"
            " SELECT gen_random_uuid(), d.id, lpad(to_hex(i), 32, '0'), p.session_id, p.wg_id, 1, 2, 4096, 'o', d.id,"
            " 'ended', 'r', now(), now(), now(), now() FROM generate_series(1, 20000) i,"
            " (SELECT session_id, wg_id FROM hub.ci_placement LIMIT 1) p, (SELECT %s::uuid AS id) d",
            (scene.checkpoints.outbox.device.id,),
        )
    quiet(migrated_db, "hub.ci_placement")
    rows = scene.desk.rows("SELECT id::text, wg_id::text FROM hub.ci_placement WHERE cpus = 64 ORDER BY id")
    idents, wg, now = [row[0] for row in rows], rows[0][1], scene.hub.clock()
    [small] = scene.desk.rows("SELECT id::text FROM hub.ci_placement WHERE cpus = 1 AND check_id IS NOT NULL LIMIT 1")
    scene.desk.online(scene.checkpoints.outbox.device, FULL)  # offers the size, so its room is judged to the end
    whys = itertools.cycle((places.QUEUE, places.BUSY))
    online = scene.context.config.device_online_seconds

    def unjudged() -> None:
        with scene.hub.pool.connection() as connection:
            assert len(places.unjudged(connection, idents, next(whys), now)) == places.DUE_MAX

    def named() -> None:
        with scene.hub.pool.connection() as connection:
            assert len(places._named(connection, wg, {})) == 2

    def judged() -> None:
        """The whole decision, with a new reason kept each time."""
        with scene.hub.pool.connection() as connection:
            connection.execute("UPDATE hub.ci_placement SET waits = NULL WHERE id = %s", (small[0],))
            with without_audit_lock(connection):
                occupancy.lock_alone(connection)
                assert places.decide(connection, small[0], now, online) == places.NoRoom(told=True)

    _each_call("why the checks of a round were not judged", unjudged)
    _each_call("the devices of a workgroup", named)
    _each_call("a decision without room", judged)


@pytest.mark.timing
def test_the_statements_that_take_a_head_stay_within_the_maximum(scene: Scene, migrated_db: HubDatabase) -> None:
    """ADR-1191, each call on a real PostgreSQL: `OPEN_PULLS` open pull requests nobody leads, half of them too young
    to count as one, beside the audit rows of `KEPT_ROWS` checks of the organization."""
    fixed = nobody_leads(scene)
    org = str(scene.desk.org)
    with migrated_db.admin() as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
            " SELECT gen_random_uuid(), %s, %s, 1000 + n, 'Invented change', 'dev-one', false, 'open', 'develop',"
            " 'feature', lpad(to_hex(n), 40, '0'), now() - (n %% 2) * interval '10 minutes', now(), 'waiting', true,"
            " false, false, now(), 'reconcile' FROM generate_series(1, %s::integer) AS n",
            (org, scene.repo, OPEN_PULLS),
        )
        admin.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
            " SELECT gen_random_uuid(), %s, %s, 1000 + n, %s, 'title', now() FROM generate_series(1, %s::integer) AS n",
            (org, scene.repo, scene.task, OPEN_PULLS),
        )
        admin.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) SELECT %s, 1000 + n, %s, lpad(to_hex(n), 40, '0'), 'develop', %s::jsonb, true,"
            " now(), now() FROM generate_series(1, %s::integer) AS n",
            (scene.repo, org, '{"fork": false}', OPEN_PULLS),
        )
        admin.execute(
            "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, target_kind, target_id,"
            " detail, prev_hash, hash) SELECT h.seq + n, date_trunc('milliseconds', now()), 'hub', 'ci.job', 'ok', %s,"
            " %s, 'ci_job', 'ci:' || lpad(to_hex(n / 3), 24, '0') || CASE n %% 3 WHEN 0 THEN '' ELSE"
            " ':0000000' || n %% 3 END, %s::jsonb, repeat('0', 64), encode(sha256(('row-' || n)::bytea), 'hex')"
            " FROM (SELECT coalesce(max(seq), 1) AS seq FROM hub.audit) h, generate_series(1, %s::integer) AS n",
            (org, fixed, '{"stage": "ended", "basis": "pull_request"}', KEPT_ROWS),
        )
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_task", "hub.core_pull_facts", "hub.audit")
    definition = scene.github.at("", "", "")
    assert definition is not None
    now = scene.hub.clock()
    with scene.hub.pool.connection() as connection:
        found = store.pulls(connection, True)
        bearers = store.bearers(connection, found)
        _each_call("the end of the next wait", lambda: store.settles(connection))
        assert store.settles(connection) is not None
        _each_call("the open pull requests", lambda: store.pulls(connection, True))
        _each_call("one of them", lambda: store.pull(connection, True, found[-1].key))
    free = [pull for pull in found if pull.unled]
    assert (len(found), len(free)) == (OPEN_PULLS + 1, OPEN_PULLS // 2 + 1)
    waiting = iter(free)

    def taken() -> None:
        pull = next(waiting)
        with scene.hub.pool.connection() as connection:
            assert store.open_head(connection, pull, bearers[pull.key], definition, now) == []

    _each_call("a head with its checks and its audit row", taken)
    scene.desk.execute("UPDATE hub.ci_head SET basis = NULL")
    head = scene.desk.rows("SELECT id FROM hub.ci_head LIMIT 1")[0][0]

    detail = {"stage": "accepted", "reason": None, "result": None, "duration_ms": None, "workvm_id": None}

    def booked() -> None:
        with scene.hub.pool.connection() as connection:
            store._audit(connection, head, now, detail, None)

    _each_call("an audit row of a head from before its ground was kept", booked)
    device = str(scene.checkpoints.outbox.device.id)
    scene.desk.execute(
        "INSERT INTO hub.ci_placement (id, check_id, session_id, wg_id, cpus, memory_mib, priority, state, target_id,"
        " created_at, placed_at) SELECT gen_random_uuid(), c.id, h.session_id, h.wg_id, c.cpus, 2048, 2, 'placed', %s,"
        " now(), now() FROM hub.ci_check c JOIN hub.ci_head h ON h.id = c.head_id",
        device,
    )
    scene.desk.execute("UPDATE hub.ci_check SET url = %s, base_url = %s, url_at = now()", LINK, BASE_LINK)
    scene.desk.execute("UPDATE hub.ci_head SET base_sha = %s", MERGE_BASE)
    heads = [row[0] for row in scene.desk.rows("SELECT id FROM hub.ci_head")]
    given_up: list[Any] = []

    def renewed() -> None:
        given_up.append(heads[len(given_up)])
        with scene.hub.pool.connection() as connection:
            assert store._renew_base(connection, given_up[-1], now) == [device, device]

    _each_call("the merge base of a head whose two checks wait on a device with their links, given up", renewed)
    cleared = {row[0] for row in scene.desk.rows("SELECT id FROM hub.ci_head WHERE base_sha IS NULL")}
    assert given_up
    assert cleared == set(given_up)


def test_a_judgement_stands_for_a_while_when_the_next_round_gets_no_lock(
    scene: Scene, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rounds, "STEP_RETRY_SECONDS", 0.05)
    scene.review()
    jobs.plan(scene.context)
    first = in_line(scene)[0]
    scene.desk.online(scene.checkpoints.outbox.device, FULL)
    rounds.run(scene.context)
    scene.hub.clock.advance(61)
    with lock_held(migrated_db, occupancy.LOCK):
        rounds.run(scene.context)
        assert said(scene, first).startswith(NO_ROOM)
        scene.hub.clock.advance(int(places.KNOWN_FOR.total_seconds()))
        rounds.run(scene.context)
        assert said(scene, first).startswith(NOT_JUDGED)


def test_a_round_never_passes_over_the_first_of_the_newer_checks(scene: Scene) -> None:
    """Old checks fill most of the round and the first newer ones the rest of it: the newer ones are taken in their
    order, never the later before the earlier."""
    scene.review()
    jobs.plan(scene.context)
    half = places.DUE_MAX // 2
    old = places.DUE_MAX - half // 2
    too_large(scene, old + half)
    now = scene.hub.clock()
    scene.desk.execute(
        "UPDATE hub.ci_placement p SET created_at = %s::timestamptz + make_interval(secs => q.n - 100)"
        " - CASE WHEN q.n <= %s THEN %s::interval ELSE interval '0' END"
        " FROM (SELECT id, row_number() OVER (ORDER BY id) n FROM hub.ci_placement WHERE cpus = 64) q"
        " WHERE p.id = q.id",
        now,
        old,
        places.HOLDS_FOR,
    )
    queue = [str(row[0]) for row in scene.desk.rows("SELECT id FROM hub.ci_placement WHERE cpus = 64 ORDER BY id")]
    with scene.hub.pool.connection() as connection:
        found = places.due(connection, now, scene.context.config.device_online_seconds)
    assert [item.id for item in found] == [*queue[: places.DUE_MAX - half], *queue[old:]]
    assert [item.holds for item in found] == [False] * (places.DUE_MAX - half) + [True] * half


def test_a_full_queue_never_hides_a_check_on_a_lost_device(scene: Scene) -> None:
    scene.review()
    scene.turn()
    order = scene.orders()[0]
    scene.report(order, "running")
    too_large(scene, places.DUE_MAX + 5)
    later = scene.hub.clock() + places.RUNNING_LOST + timedelta(minutes=5)
    with scene.hub.pool.connection() as connection:
        found = places.due(connection, later, scene.context.config.device_online_seconds)
    assert len(found) == places.DUE_MAX
    assert order["id"] in {item.id for item in found}


def test_a_push_ends_the_head_before_and_stops_its_running_check(scene: Scene) -> None:
    scene.review()
    scene.turn()
    order = scene.orders()[0]
    scene.report(order, "running")
    scene.turn()
    scene.set(head_sha="d" * 40)
    scene.turn()
    [stopped] = [item for item in scene.orders() if item["id"] == order["id"]]
    assert stopped["cancel"] == "superseded"
    assert scene.github.last("agent/checks", HEAD) == ("error", "superseded by a newer head")
    assert scene.github.last("agent/checks", "d" * 40) == (
        "pending",
        "waiting for a clean Review 1 record of this head",
    )
    heads = scene.desk.rows("SELECT head_sha, state, reason FROM hub.ci_head ORDER BY created_at")
    assert [tuple(row) for row in heads] == [(HEAD, "ended", "superseded"), ("d" * 40, "open", None)]
    scene.report(order, "ended", state="cancelled", reason="superseded")
    scene.turn()
    assert {item["id"] for item in scene.orders()} & {order["id"]} == set()


def test_a_closed_pull_request_ends_its_checks(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.set(state="closed")
    scene.turn()
    assert scene.orders() == []
    assert {state for state, _reason, _n in scene.checks().values()} == {"cancelled"}


def test_a_new_definition_on_the_base_checks_the_head_again_under_its_digest(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.carry()
    scene.turn()
    scene.github.raw = document([{"name": "checks", "kind": "light", "command": "make other", "cpus": 1}])
    scene.turn()
    [order] = scene.orders()
    assert order["check"]["command"] == "make other"


def test_a_definition_that_does_not_fit_is_said_on_the_head(scene: Scene) -> None:
    scene.github.raw = b"{}"
    scene.turn()
    state, text = scene.github.last() or ("", "")
    assert state == "error"
    assert text.startswith(".agent/ci.json invalid at ")


def test_a_fault_of_the_platform_is_run_again_after_its_pause_and_a_failure_stands(scene: Scene) -> None:
    scene.review()
    scene.turn()
    first, second = scene.orders()
    for order in (first, second):
        scene.report(order, "running")
    scene.report(first, "ended", state="error", reason="vm_lost", exit_code=None)
    scene.report(second, "ended", state="failed", exit_code=1)
    scene.turn()
    assert scene.checks()["checks"] == ("queued", "vm_lost", 2)
    assert scene.checks()["format"] == ("failed", None, 1)
    assert scene.orders() == []
    scene.turn(3600)
    scene.desk.online(scene.checkpoints.outbox.device)
    scene.silent()
    scene.turn()
    assert scene.carry() == ["checks"]


def test_a_run_a_restart_of_the_runner_cut_does_not_count(scene: Scene) -> None:
    scene.review()
    scene.turn()
    order = scene.orders()[0]
    name = order["check"]["name"]
    scene.report(order, "running")
    scene.report(order, "ended", state="error", reason="runner_restarted", exit_code=None)
    scene.turn()
    assert scene.checks()[name] == ("queued", "runner_restarted", 2)
    assert scene.github.last(f"agent/{name}") == ("pending", "retry 1/3 after runner_restarted")


def test_the_pause_before_the_next_run() -> None:
    def ended(reason: str, state: str = "error") -> store.End:
        return store.End(state, reason)

    cut = ended("runner_restarted")
    assert None not in {store.pause(cut, attempt) for attempt in (1, 2, 3)}
    assert store.pause(ended("vm_lost"), 2) is not None
    assert store.pause(ended("vm_lost"), 3) is None
    assert store.pause(ended("runner_restarted", "failed"), 1) is None


def test_a_check_its_device_gave_back_waits_for_another_device(scene: Scene) -> None:
    scene.review()
    scene.turn()
    order = scene.orders()[0]
    scene.report(order, "refused")
    scene.turn()
    assert order["id"] not in {item["id"] for item in scene.orders()}
    assert scene.checks()[order["check"]["name"]][0] == "queued"


@pytest.mark.parametrize(
    ("checks", "named"),
    [((), {}), (("e2e",), {}), (("checks", "e2e"), {}), (("e2e",), {"rerun": True}), (("e2e",), {"past_review": True})],
)
def test_no_start_runs_a_heavy_check(scene: Scene, checks: tuple[str, ...], named: dict[str, bool]) -> None:
    scene.review()
    scene.turn()
    scene.carry()
    start = scene.start(*checks, **named)
    scene.turn()
    assert scene.ended(start) == ("refused", "unknown_check", True, None)
    assert scene.orders() == []
    assert scene.github.last() == ("success", "2 of 2 passed")


def test_a_rerun_runs_a_finished_check_again_and_an_unknown_one_is_refused(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.carry()
    rerun, unknown = scene.start("checks", rerun=True), scene.start("nothing")
    scene.turn()
    assert scene.ended(rerun) == ("taken", None, True, None)
    assert scene.ended(unknown)[:2] == ("refused", "unknown_check")
    assert scene.checks()["checks"][2] == 2
    assert scene.carry() == ["checks"]


def test_a_start_past_the_review_runs_the_checks_of_an_unreviewed_head(scene: Scene) -> None:
    scene.turn()
    scene.start("checks", past_review=True)
    scene.turn()
    assert scene.carry() == ["checks"]


def test_a_report_github_did_not_take_is_written_later(scene: Scene) -> None:
    jobs.plan(scene.context)
    scene.github.answer = "held:unreachable"
    assert jobs.write_statuses(scene.context) == 0
    scene.github.answer = checkrun.DONE
    assert jobs.write_statuses(scene.context) == 0  # the claim still stands
    scene.hub.clock.advance(int(statuses.AGAIN.total_seconds()) + 1)
    assert jobs.write_statuses(scene.context) == 3


def test_a_definition_github_does_not_give_leaves_the_heads_as_they_are(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.github.fault = NotWritten("definition_http_502")
    jobs.plan(scene.context)
    assert len(scene.orders()) == 2


def _kept(scene: Scene, facts: str, head: str = HEAD) -> None:
    """The kept facts of the pull request, built at `head`."""
    scene.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, number, org_id, %s, base, %s::jsonb, true, now(), now()"
        " FROM hub.core_pull WHERE repo_id = %s AND number = %s ON CONFLICT (repo_id, number) DO UPDATE"
        " SET head_sha = EXCLUDED.head_sha, facts = EXCLUDED.facts",
        head,
        facts,
        scene.repo,
        NUMBER,
    )


def test_a_head_of_result_rows_alone_runs_its_light_checks_without_a_review_1(scene: Scene) -> None:
    """A pull request whose whole change is result rows of test runs is owed no review (CONTRIBUTING.md, "A merge never
    waives Review 2 or any fix"): its light checks run once the kept facts of exactly its head say so
    (`result_rows.KEPT`). Facts of another head, or without the fact, hold them for the Review 1 as before.

    Red on the old state: held for a Review 1 record nobody gives."""
    for facts, head in (("{}", HEAD), ('{"rows_only": true}', "e" * 40), ('{"rows_only": "true"}', HEAD)):
        _kept(scene, facts, head)
        scene.turn()
        assert scene.orders() == [], (facts, head)
    _kept(scene, '{"rows_only": true}')
    scene.turn()
    assert scene.carry() == ["checks", "format"]


def test_a_review_1_with_a_defect_holds_the_light_checks_of_result_rows_alone(scene: Scene) -> None:
    """Such a head is owed no review, but a Review 1 given at exactly that head all the same that recorded a defect
    holds its light checks as for any head (`store.DEFECT`); a defect of another head holds nothing.

    Red on the old state: the fact alone counted as reviewed, so the checks ran past the recorded defect."""
    _kept(scene, '{"rows_only": true}')
    scene.set(review1_result="defects", review1_head_sha=HEAD, review1_count=1)
    scene.turn()
    assert scene.orders() == []
    scene.set(review1_head_sha="e" * 40)
    scene.turn()
    assert scene.carry() == ["checks", "format"]


def test_facts_of_result_rows_built_against_another_base_hold_the_light_checks(scene: Scene) -> None:
    """The same head against another base is another change, which may hold any file: the kept fact counts only for
    the base it was built for (`result_rows.KEPT`).

    Red on the old state: the head alone was asked, so a pull request moved to another base kept the exemption until
    the next build."""
    _kept(scene, '{"rows_only": true}')
    moved = "UPDATE hub.core_pull_facts SET base_ref = %s WHERE repo_id = %s AND number = %s"
    [(base,)] = scene.desk.rows("SELECT base_ref FROM hub.core_pull_facts WHERE number = %s", NUMBER)
    scene.desk.execute(moved, "another-base", scene.repo, NUMBER)
    scene.turn()
    assert scene.orders() == []
    scene.desk.execute(moved, base, scene.repo, NUMBER)
    scene.turn()
    assert scene.carry() == ["checks", "format"]


def release_into_main(scene: Scene) -> None:
    """The pull request is the release `staging` -> `main`, ready for review."""
    scene.branch("main", "f" * 40)
    scene.branch("staging", HEAD)
    scene.set(base="main", head="staging", release=True, draft=False)
    scene.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, number, org_id, head_sha, base, '{\"fork\": false}', true, now(), now()"
        " FROM hub.core_pull WHERE repo_id = %s AND number = %s",
        scene.repo,
        NUMBER,
    )


def test_a_release_into_main_runs_its_light_checks_before_other_heads(scene: Scene) -> None:
    release_into_main(scene)
    scene.turn()
    assert set(scene.checks()) == {"checks", "format"}
    assert scene.desk.rows("SELECT DISTINCT priority FROM hub.ci_placement")[0][0] == 0
    assert scene.carry() == ["checks", "format"]


def test_a_hub_that_takes_over_a_release_runs_and_awaits_no_heavy_check(scene: Scene) -> None:
    """ADR-4552: an order for a heavy check from the time a device's controller led is refused, and `agent/ci` ends
    green from the light checks alone."""
    release_into_main(scene)
    assert device_open(scene.checkpoints)[0] == 200
    order = scene.start("e2e")
    scene.wait(int(lead.SILENT.total_seconds()))
    scene.desk.online(scene.checkpoints.outbox.device)
    scene.turn()
    assert jobs.leads(scene.context)
    assert scene.ended(order) == ("refused", "unknown_check", True, None)
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    assert set(scene.checks()) == {"checks", "format"}
    assert {run.name for run in scene.github.runs.values()} == {"agent/checks", "agent/format", "agent/ci"}
    assert scene.github.last() == ("success", "2 of 2 passed")
    assert scene.github.compared == [f"main...{HEAD}"]  # a release gets its merge base as every other head


def test_a_pull_request_of_nobody_gets_no_check(scene: Scene) -> None:
    scene.review()
    scene.set(responsible_task=None)
    scene.turn()
    assert scene.checks() == {}


def nobody_leads(scene: Scene, *, facts: str | None = '{"fork": false}', setting: bool = True) -> str:
    """The pull request was opened ten minutes ago into the default branch and its one task is closed; the fixed task of
    the organization, which only a `setting` names."""
    scene.desk.execute("UPDATE hub.core_repo SET default_branch = 'develop' WHERE id = %s", scene.repo)
    scene.set(created_at=datetime.now(UTC) - timedelta(minutes=10), responsible_task=None)
    scene.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", scene.task)
    if facts is not None:
        scene.desk.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " built_at, source_read_at) SELECT repo_id, number, org_id, head_sha, base, %s::jsonb, true, now(), now()"
            " FROM hub.core_pull WHERE repo_id = %s AND number = %s",
            facts,
            scene.repo,
            NUMBER,
        )
    fixed, _session = scene.checkpoints.outbox.session()
    if setting:
        scene.desk.execute(
            "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, set_by, set_at) VALUES (%s, %s, 30, %s,"
            " now())",
            str(scene.desk.org),
            fixed,
            uuid7(),
        )
    return str(fixed)


def mirrored(scene: Scene, home: int | None) -> None:
    """The mirror holds the pull request with its head in the repository `home`; 7 is the repository itself."""
    owner = scene.kept()
    scene.desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
        " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_digest, fact_digest, seq, as_of, written_at, source) VALUES (1, %s, 7, %s, 'open', false, false,"
        " 'feature', %s, %s, 'develop', %s, '{}', '{}', now(), false, '{}', sha256('t'), sha256('f'), 1, now(), now(),"
        " 'delivery')",
        owner,
        NUMBER,
        HEAD,
        home,
        BASE,
    )


@pytest.mark.parametrize("draft", [False, True])
def test_a_pull_request_no_task_leads_runs_its_light_checks_without_a_review(scene: Scene, *, draft: bool) -> None:
    """ADR-1921, amendment of 2027-01-01: the fixed task of the organization bears them."""
    fixed = nobody_leads(scene)
    scene.set(draft=draft)
    scene.turn()
    found = scene.orders()
    assert [order["check"]["name"] for order in found] == ["checks", "format"]
    assert {order["owner"]["task_id"] for order in found} == {fixed}
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")
    assert {(row[3]["basis"], row[3]["event"]) for row in audit_rows(scene.desk, "ci.job")} == {
        ("repository_task", "pull_request")
    }
    assert scene.desk.rows("SELECT DISTINCT priority FROM hub.ci_placement") == [(store.OTHER,)]


def test_a_closed_task_bears_the_checks_of_the_pull_request_it_left(scene: Scene) -> None:
    nobody_leads(scene)
    scene.set(responsible_task=scene.task)
    scene.turn()
    assert {order["owner"]["task_id"] for order in scene.orders()} == {scene.task}
    assert {row[3]["basis"] for row in audit_rows(scene.desk, "ci.job")} == {"pull_request"}


@pytest.mark.parametrize(
    ("facts", "home", "runs"),
    [
        (None, 7, True),
        ("{}", 7, True),
        (None, None, False),
        (None, 8, False),
        ("{}", 8, False),
        ('{"fork": true}', 8, False),
    ],
)
def test_the_checks_run_only_for_a_head_proven_to_lie_in_the_repository_itself(
    scene: Scene, facts: str | None, home: int | None, *, runs: bool
) -> None:
    nobody_leads(scene, facts=facts)
    scene.turn()
    assert scene.checks() == {}  # no proof yet
    mirrored(scene, home)
    scene.turn()
    assert bool(scene.checks()) is runs


def test_a_pull_request_just_opened_waits_for_the_link_of_its_task(scene: Scene) -> None:
    nobody_leads(scene)
    scene.set(created_at=datetime.now(UTC))
    scene.turn()
    assert scene.checks() == {}
    scene.set(created_at=datetime.now(UTC) - unled.SETTLE - timedelta(seconds=1))
    scene.turn()
    assert set(scene.checks()) == {"checks", "format"}


def test_an_open_task_keeps_the_review_before_the_checks(scene: Scene) -> None:
    nobody_leads(scene)
    scene.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", scene.task)
    scene.set(responsible_task=scene.task)
    scene.turn()
    assert scene.orders() == []
    assert scene.github.last() == ("pending", "waiting for a clean Review 1 record of this head")


def test_an_open_task_that_only_took_the_pull_request_over_keeps_the_review_as_well(scene: Scene) -> None:
    """It is responsible without a link that drives the pull request (`coordinator.store._TASK_LINK`)."""
    nobody_leads(scene)
    taker, _session = scene.checkpoints.outbox.session()
    scene.set(responsible_task=taker)
    scene.turn()
    assert scene.orders() == []
    assert scene.github.last() == ("pending", "waiting for a clean Review 1 record of this head")
    scene.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", taker)
    scene.turn()
    assert len(scene.orders()) == 2


@pytest.mark.parametrize("default", ["develop", None])
def test_only_the_default_branch_gives_the_checks_of_a_pull_request_no_task_leads(
    scene: Scene, default: str | None
) -> None:
    nobody_leads(scene)
    scene.desk.execute("UPDATE hub.core_repo SET default_branch = %s WHERE id = %s", default, scene.repo)
    scene.branch("another", "c" * 40)
    scene.set(base="another")
    scene.turn()
    assert scene.checks() == {}
    scene.set(base="develop")
    scene.turn()
    assert bool(scene.checks()) is (default == "develop")


def test_the_checks_begin_at_the_end_of_the_wait_and_not_at_a_later_pass(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: each pass before that moment wakes the plan for it."""
    woken: list[float] = []
    monkeypatch.setattr(jobs, "wake", lambda name, after=0.0: woken.append(after) if name == PLAN_JOB else None)
    jobs.plan(scene.context)
    assert woken == []  # an open task leads it
    nobody_leads(scene)
    jobs.plan(scene.context)
    assert woken == []  # the wait is over
    scene.set(created_at=datetime.now(UTC) - unled.SETTLE + timedelta(seconds=60))
    jobs.plan(scene.context)
    [after] = woken
    assert 30 < after <= 60
    scene.asks()
    jobs.plan(scene.context)
    assert len(woken) == 1  # a device's controller leads


def test_a_plan_beside_the_reports_at_the_end_of_the_wait_looks_again_right_after(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reports hold the lock of the heads on their own connection when the wait ends: the plan opens, lets go and
    queues nothing then, and the next one begins by a wake, not by the interval (KONZEPT E-105)."""
    woken: list[tuple[str, float]] = []
    monkeypatch.setattr(jobs, "wake", lambda name, after=0.0: woken.append((name, after)))
    again = (PLAN_JOB, jobs.TAKEN_S)
    nobody_leads(scene)
    scene.set(created_at=datetime.now(UTC) - unled.SETTLE + timedelta(seconds=60))
    jobs.plan(scene.context)
    assert scene.checks() == {}
    assert again not in woken
    scene.set(created_at=datetime.now(UTC) - unled.SETTLE - timedelta(seconds=1))  # the moment came
    holds, go_on, follow = threading.Event(), threading.Event(), store.follow

    def slow(*args: Any) -> Any:
        holds.set()
        assert go_on.wait(30)
        return follow(*args)

    monkeypatch.setattr(store, "follow", slow)
    reports = threading.Thread(target=jobs.follow, args=(scene.context,))
    reports.start()
    try:
        assert holds.wait(30)
        woken.clear()
        jobs.plan(scene.context)
        assert scene.checks() == {}
        assert woken == [again]
    finally:
        go_on.set()
        reports.join(30)
    woken.clear()
    jobs.plan(scene.context)
    assert set(scene.checks()) == {"checks", "format"}
    assert again not in woken


@pytest.mark.parametrize("waited", [False, True])
def test_the_close_of_the_last_task_of_a_pull_request_begins_a_plan(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, waited: bool
) -> None:
    """The task closes before the end of the wait, which no plan saw while the task was open, or after it: the signal of
    its close begins the plan, which wakes the next one for that end or takes the head at once (KONZEPT E-105)."""
    woken: list[float] = []
    monkeypatch.setattr(jobs, "wake", lambda name, after=0.0: woken.append(after) if name == PLAN_JOB else None)
    nobody_leads(scene)
    scene.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", scene.task)
    opened = datetime.now(UTC) - unled.SETTLE
    scene.set(created_at=opened - timedelta(seconds=60) if waited else opened + timedelta(seconds=60))
    jobs.plan(scene.context)
    assert (woken, scene.checks()) == ([], {})  # an open task leads it
    before = runner.wakes(PLAN_JOB)
    closed = scene.checkpoints.scene.writer.browser.post(f"/v1/tasks/{scene.task}/close", json={})
    assert closed.status_code == 200, closed.text
    assert runner.wakes(PLAN_JOB) > before
    jobs.plan(scene.context)
    if waited:
        assert (woken, set(scene.checks())) == ([], {"checks", "format"})
        return
    assert scene.checks() == {}
    [after] = woken
    assert 30 < after <= 60


@pytest.mark.parametrize("taken_over", [True, False])
def test_every_audit_row_of_a_head_names_the_ground_it_was_taken_on(scene: Scene, *, taken_over: bool) -> None:
    """Who is responsible for the pull request changes while its checks run."""
    if taken_over:
        nobody_leads(scene)
    else:
        scene.review()
    scene.turn()
    if taken_over:
        scene.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", scene.task)
    scene.set(responsible_task=scene.task if taken_over else None)
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    kept = [(row[3]["stage"], row[3]["basis"]) for row in audit_rows(scene.desk, "ci.job")]
    basis = "repository_task" if taken_over else "pull_request"
    assert kept == [("accepted", basis), ("ended", basis), ("ended", basis)]


def test_a_head_from_before_its_ground_was_kept_is_booked_as_it_was_accepted(scene: Scene) -> None:
    """A task takes the pull request over between the acceptance and the end of the checks."""
    nobody_leads(scene)
    scene.turn()
    scene.desk.execute("UPDATE hub.ci_head SET basis = NULL")
    scene.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", scene.task)
    scene.set(responsible_task=scene.task)
    scene.carry()
    scene.turn()
    kept = [(row[3]["stage"], row[3]["basis"]) for row in audit_rows(scene.desk, "ci.job")]
    assert kept == [(stage, "repository_task") for stage in ("accepted", "ended", "ended")]


@pytest.mark.parametrize("taken_over", [True, False])
def test_a_head_from_before_its_ground_was_kept_without_its_acceptance_is_booked_as_the_pull_request_stands(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, *, taken_over: bool
) -> None:
    """Who is responsible for the pull request changes while its checks run, and no audit row names the head."""
    if taken_over:
        nobody_leads(scene)
    else:
        scene.review()
    with monkeypatch.context() as patched:
        patched.setattr(store, "_audit", lambda *_args: None)
        scene.turn()
    assert audit_rows(scene.desk, "ci.job") == []
    scene.desk.execute("UPDATE hub.ci_head SET basis = NULL")
    if taken_over:
        scene.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", scene.task)
    scene.set(responsible_task=scene.task if taken_over else None)
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    kept = [(row[3]["stage"], row[3]["basis"]) for row in audit_rows(scene.desk, "ci.job")]
    assert kept == [("ended", "pull_request" if taken_over else "repository_task")] * 2


def test_a_held_head_is_let_go_without_a_review_only_while_the_hub_leads(scene: Scene) -> None:
    """The hub took the head under an open task, a device's controller came back, and then the task was closed."""
    scene.turn()
    held = "SELECT DISTINCT held FROM hub.ci_check"
    assert scene.desk.rows(held) == [(True,)]
    scene.asks()
    nobody_leads(scene)
    scene.turn()
    assert not jobs.leads(scene.context)
    assert (scene.desk.rows(held), scene.orders()) == ([(True,)], [])
    scene.silent()
    behind = jobs.Pass(scene.context)
    scene.asks()  # it comes back once more, in the middle of a pass
    behind.heads(led=True)
    assert scene.desk.rows(held) == [(True,)]
    scene.silent()
    scene.turn()
    assert scene.desk.rows(held) == [(False,)]
    assert len(scene.orders()) == 2


def test_a_pull_request_no_task_leads_gets_no_check_without_a_fixed_task(scene: Scene) -> None:
    nobody_leads(scene, setting=False)
    scene.turn()
    assert scene.checks() == {}


def test_an_old_link_is_fetched_again_until_the_device_claims(scene: Scene) -> None:
    scene.review()
    scene.turn()
    fetched = scene.github.links
    assert jobs.links(scene.context) == 0
    scene.hub.clock.advance(int((jobs.LINK_FRESH + timedelta(seconds=1)).total_seconds()))
    assert jobs.links(scene.context) == 2
    assert scene.github.links == fetched + 2  # that of the head and that of its merge base serve both checks
    assert scene.desk.rows("SELECT count(*) FROM hub.row_history WHERE old_values::text LIKE '%%codeload%%'")[0][0] == 0
    scene.carry()
    scene.turn()
    kept = scene.desk.rows("SELECT name, state, url, base_url FROM hub.ci_check WHERE state = 'passed'")
    assert sorted(kept) == [(name, "passed", None, None) for name in ("checks", "format")]
    assert scene.desk.rows("SELECT base_sha FROM hub.ci_head") == [(MERGE_BASE,)]
    assert scene.github.compared == [f"develop...{HEAD}"]  # a new link needs no new read
    assert scene.desk.rows("SELECT count(*) FROM hub.row_history WHERE old_values::text LIKE '%%codeload%%'")[0][0] == 0


def test_a_check_waits_until_the_synchronizer_has_read_its_merge_base(scene: Scene) -> None:
    """A failed read is tried again after `RETRY_SECONDS`; until then the check has no link and asks GitHub nothing."""
    scene.turn()
    assert scene.github.compared == []  # a check that waits for its Review 1 needs none
    scene.review()
    scene.github.based = False
    scene.turn()
    scene.turn()
    assert [(order["url"], order["base"]) for order in scene.orders()] == [(None, None)] * 2
    assert (len(scene.github.compared), scene.github.links) == (1, 0)
    scene.github.based = True
    scene.hub.clock.advance(int(mergebase.RETRY_SECONDS))
    assert scene.bases() == 1
    assert jobs.links(scene.context) == 2
    assert {order["base"]["sha"] for order in scene.orders()} == {MERGE_BASE}


def test_a_check_whose_merge_base_never_comes_leaves_its_device(scene: Scene) -> None:
    scene.review()
    scene.github.based = False
    scene.turn()
    scene.hub.clock.advance(int(sources.GIVE_UP.total_seconds()))
    scene.desk.online(scene.checkpoints.outbox.device)
    jobs.links(scene.context)
    jobs.plan(scene.context)
    assert scene.checks()["checks"] == ("queued", "transfer_failed", 2)


def test_a_read_of_the_merge_base_the_budget_holds_ends_the_pass(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    async def held(*_args: Any, **_named: Any) -> Any:
        raise GitHubAppError("throttled")

    scene.review()
    jobs.plan(scene.context)
    with monkeypatch.context() as patch:
        patch.setattr(scene.github, "rest", held)
        with pytest.raises(GitHubAppError):
            scene.bases()
    assert scene.bases() == 1  # tried again at once: it was no failure of this head


def test_another_base_branch_checks_the_same_head_again_beside_its_merge_base(scene: Scene) -> None:
    """The checks of the former base branch judged another change, also where both branches define the same checks."""
    scene.review()
    scene.turn()
    scene.carry()
    scene.turn()
    scene.branch("other", BASE)
    scene.set(base="other")
    scene.github.merge_base = "c" * 40
    scene.turn()
    found = [(order["head"]["base_ref"], order["base"]["sha"]) for order in scene.orders()]
    assert found == [("other", "c" * 40)] * 2
    assert scene.github.compared == [f"develop...{HEAD}", f"other...{HEAD}"]
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")
    heads = scene.desk.rows("SELECT base, state, reason FROM hub.ci_head ORDER BY created_at")
    assert [tuple(row) for row in heads] == [("develop", "ended", "definition"), ("other", "open", None)]


def test_a_rerun_reads_the_merge_base_of_the_head_again(scene: Scene) -> None:
    """The base branch took in commits the head holds: the rerun and the check that still waits get the later one."""
    scene.review()
    scene.turn()
    [order] = [item for item in scene.orders() if item["check"]["name"] == "checks"]
    scene.report(order, "running")
    scene.report(order, "ended")
    scene.turn()
    scene.github.merge_base = "c" * 40
    scene.start("checks", rerun=True)
    scene.turn()
    assert {item["check"]["name"]: item["base"] for item in scene.orders()} == {
        name: {"sha": "c" * 40, "url": BASE_LINK} for name in ("checks", "format")
    }
    assert scene.github.compared == [f"develop...{HEAD}"] * 2


def test_an_order_read_before_the_merge_base_is_renewed_is_not_claimed_after_it(scene: Scene) -> None:
    """A device holds the order of a check that waits while a start of another one gives the merge base up: its claim is
    refused, and the check runs under a new order beside the later merge base."""
    scene.review()
    scene.turn()
    scene.carry()
    scene.turn()
    scene.start("checks", "format", rerun=True)
    scene.turn()
    held = {order["check"]["name"]: order for order in scene.orders()}
    assert {order["base"]["sha"] for order in held.values()} == {MERGE_BASE}
    assert scene.report(held["checks"], "running")["claimed"] is True
    scene.report(held["checks"], "ended")
    jobs.plan(scene.context)
    scene.start("checks", rerun=True)
    jobs.plan(scene.context)
    client = scene.checkpoints.client()
    claim = {"id": held["format"]["id"], "state": "running"}
    assert client.post("/v1/device/ci-placements/report", json=claim).json()["claimed"] is False
    scene.github.merge_base = "c" * 40
    scene.turn()
    fresh = {order["check"]["name"]: order for order in scene.orders()}
    assert {name: order["base"]["sha"] for name, order in fresh.items()} == {"checks": "c" * 40, "format": "c" * 40}
    assert fresh["format"]["id"] != held["format"]["id"]
    runs = scene.desk.rows("SELECT n, attempt, state, reason FROM hub.ci_check WHERE name = 'format' ORDER BY n")
    assert [tuple(row) for row in runs[1:]] == [(2, 1, "cancelled", "superseded"), (3, 1, "queued", None)]
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")


def test_a_check_claimed_before_the_merge_base_is_renewed_goes_on(scene: Scene) -> None:
    """Its claim is at the hub, and no pass took it into the check yet."""
    scene.review()
    scene.turn()
    orders = {order["check"]["name"]: order for order in scene.orders()}
    scene.report(orders["format"], "running")
    [(head,)] = scene.desk.rows("SELECT id FROM hub.ci_head")
    with scene.hub.pool.connection() as start:
        told = store._renew_base(start, head, scene.hub.clock())
    assert told == [str(scene.checkpoints.outbox.device.id)]  # of the other check
    jobs.plan(scene.context)
    assert scene.checks() == {"checks": ("queued", None, 2), "format": ("running", None, 1)}
    assert scene.report(orders["format"], "ended")["state"] == "ended"


def test_an_order_with_the_link_of_its_head_alone_is_never_claimed_and_is_replaced(scene: Scene) -> None:
    """A hub from before the merge base gave a device an order without one, and its successor takes the placed check
    over: the device's claim is refused before and after the links come, and the check runs under a new order."""
    scene.review()
    scene.turn()
    held = {order["check"]["name"]: order["id"] for order in scene.orders()}
    scene.desk.execute("UPDATE hub.ci_check SET base_url = NULL")
    assert [(order["url"], order["base"]) for order in scene.orders()] == [(None, None)] * 2
    client = scene.checkpoints.client()

    def refused() -> None:
        for ident in held.values():
            answer = client.post("/v1/device/ci-placements/report", json={"id": ident, "state": "running"}).json()
            assert answer["claimed"] is False

    refused()
    assert jobs.links(scene.context) == 0  # links would make the order the device holds one that may be claimed
    refused()
    scene.turn()
    fresh = {order["check"]["name"]: order for order in scene.orders()}
    assert [order["base"] for order in fresh.values()] == [{"sha": MERGE_BASE, "url": BASE_LINK}] * 2
    assert not {order["id"] for order in fresh.values()} & set(held.values())
    refused()
    runs = scene.desk.rows("SELECT n, attempt, state, reason FROM hub.ci_check WHERE name = 'format' ORDER BY n")
    assert [tuple(row) for row in runs] == [(1, 1, "cancelled", "superseded"), (2, 1, "queued", None)]
    assert scene.carry() == ["checks", "format"]
    scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")


def test_an_order_from_before_the_merge_base_is_replaced_also_while_the_hub_does_not_lead(scene: Scene) -> None:
    scene.review()
    scene.turn()
    held = {order["id"] for order in scene.orders()}
    scene.desk.execute("UPDATE hub.ci_check SET base_url = NULL")
    scene.asks()
    assert not jobs.leads(scene.context)
    scene.turn()
    fresh = scene.orders()
    assert [order["base"] for order in fresh] == [{"sha": MERGE_BASE, "url": BASE_LINK}] * 2
    assert not {order["id"] for order in fresh} & held


def test_a_check_claimed_with_the_link_of_its_head_alone_goes_on(scene: Scene) -> None:
    """Its claim was at the hub before the update, and no pass took it into the check yet."""
    scene.review()
    scene.turn()
    orders = {order["check"]["name"]: order for order in scene.orders()}
    scene.report(orders["format"], "running")
    scene.desk.execute("UPDATE hub.ci_check SET base_url = NULL")
    jobs.plan(scene.context)
    assert scene.checks() == {"checks": ("queued", None, 2), "format": ("running", None, 1)}
    assert scene.report(orders["format"], "ended")["state"] == "ended"


def test_a_check_with_the_link_of_its_head_alone_leaves_its_device_when_no_link_comes(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.desk.execute("UPDATE hub.ci_check SET base_url = NULL")
    scene.github.linked = False
    scene.hub.clock.advance(int(sources.GIVE_UP.total_seconds()))
    scene.desk.online(scene.checkpoints.outbox.device)
    jobs.links(scene.context)
    assert scene.orders() == []
    jobs.plan(scene.context)
    assert scene.checks()["checks"] == ("queued", "transfer_failed", 2)


def test_links_fetched_for_a_former_merge_base_are_not_kept(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new start gives the merge base up while GitHub answers: the checks wait for the links of the next one."""
    fetched = jobs.Fetched.links

    def started(self: jobs.Fetched, wanted: store.Unlinked) -> store.Links | None:
        found = fetched(self, wanted)
        assert found is not None
        scene.desk.execute("UPDATE hub.ci_head SET base_sha = NULL")
        return found

    scene.review()
    jobs.plan(scene.context)
    assert rounds.run(scene.context) == 2
    assert scene.bases() == 1
    with monkeypatch.context() as patch:
        patch.setattr(jobs.Fetched, "links", started)
        assert jobs.links(scene.context) == 0
    assert [(order["url"], order["base"]) for order in scene.orders()] == [(None, None)] * 2
    scene.github.merge_base = "c" * 40
    assert scene.bases() == 1
    assert jobs.links(scene.context) == 2
    assert [order["base"] for order in scene.orders()] == [{"sha": "c" * 40, "url": BASE_LINK}] * 2


def test_links_are_not_kept_beside_a_start_that_gives_up_the_merge_base(scene: Scene) -> None:
    """Before the start commits, the links are for the base it gives up; they neither wait for it nor are kept."""
    scene.review()
    jobs.plan(scene.context)
    assert rounds.run(scene.context) == 2
    assert scene.bases() == 1
    [(head,)] = scene.desk.rows("SELECT id FROM hub.ci_head")
    with scene.hub.pool.connection() as start:
        store._renew_base(start, head, scene.hub.clock())
        assert jobs.links(scene.context) == 0
    assert [(order["url"], order["base"]) for order in scene.orders()] == [(None, None)] * 2
    scene.github.merge_base = "c" * 40
    assert scene.bases() == 1
    assert jobs.links(scene.context) == 2
    assert [order["base"] for order in scene.orders()] == [{"sha": "c" * 40, "url": BASE_LINK}] * 2


def test_queued_checks_begin_the_read_of_their_merge_base_and_that_the_links(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: neither step waits for the interval of its job."""
    woken: list[str] = []
    for module in (jobs, mergebase):
        monkeypatch.setattr(module, "wake", lambda name, after=0.0: woken.append(name))
    scene.review()
    jobs.plan(scene.context)
    assert told.JOB in woken
    assert LINKS_JOB not in woken
    woken.clear()
    assert (scene.bases(), woken) == (1, [LINKS_JOB])
    assert (scene.bases(), woken) == (0, [LINKS_JOB])


def test_a_check_that_gets_no_link_leaves_its_device_and_is_tried_again_within_the_bounds(scene: Scene) -> None:
    scene.review()
    scene.github.linked = False
    scene.turn()
    assert [order["url"] for order in scene.orders()] == [None, None]

    def give_up() -> None:
        scene.hub.clock.advance(int(sources.GIVE_UP.total_seconds()))
        scene.desk.online(scene.checkpoints.outbox.device)
        jobs.links(scene.context)
        assert scene.orders() == []
        jobs.plan(scene.context)

    give_up()
    assert scene.checks()["checks"] == ("queued", "transfer_failed", 2)
    for _ in range(ci_retry.ATTEMPTS - 1):
        scene.hub.clock.advance(max(ci_retry.BACKOFF_S))
        scene.desk.online(scene.checkpoints.outbox.device)
        scene.turn()
        assert len(scene.orders()) == 2
        give_up()
    assert scene.checks()["checks"] == ("error", "transfer_failed", ci_retry.ATTEMPTS)
    jobs.write_statuses(scene.context)
    assert (scene.github.last() or ("", ""))[0] == "error"


def test_heads_without_a_change_never_hide_the_status_of_another_one(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(statuses, "HEADS", 1)
    jobs.plan(scene.context)
    scene.desk.execute(
        "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id, session_id,"
        " priority, state, post_after, created_at) SELECT gen_random_uuid(), org_id, repo_id, number + i, head_sha,"
        " base, digest, wg_id, task_id, session_id, priority, 'open', post_after - interval '1 hour', created_at"
        " FROM hub.ci_head, generate_series(1, 3) i"
    )
    assert jobs.write_statuses(scene.context) == 3
    assert jobs.write_statuses(scene.context) == 0


def test_without_the_app_of_dfx_agent_the_hub_leads_nothing(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(statuses.WRITER[0], "available", lambda: False)
    assert not jobs.leads(scene.context)
