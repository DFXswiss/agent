"""The counts the hub keeps for the task counters (ADR-108 section 1b, `agent_hub.tasks.kept`; inventory V67), on a
real PostgreSQL: the marks of every write, the backfill, the fold, the read's correction by the tasks marked since the
last round, parallel writers, a write during a backfill, a crash and its resume, the drift check and the state route.
After every scenario the kept counts equal a fresh full count of the workgroup, and every counter request answers what
the present read of every task answers."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db.pool import transaction
from agent_hub.http import limits
from agent_hub.tasks import days, kept
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import Desk

TASKS = large.LINKS + 1
"""The fewest tasks of the seeded scene: its hub task links to the next `LINKS` tasks."""
QUERIES = (
    "",
    "state=closed",
    "state=idle",
    "status=todo",
    "status=completed",
    "urgency=high",
    "overview=waiting",
    "overview=no_agent",
    "situation=todo",
    "situation=working",
    "work_state=done",
    "work_state=noagent",
    "status=inProgress&urgency=low&work_state=waiting",
    "tz=Europe/Zurich",
    "tz=Asia/Kathmandu",
    "tz=America/St_Johns",
    "people=1",
)
"""Counter requests the kept counts answer: every filter of the key, the reader's day in zones a quarter hour, half an
hour and a whole hour off UTC, and `people`."""
PRESENT = ("assignee=none", "topic=none", "mine=1", "group=status")
"""Counter requests the present read answers (a person, a topic, the caller's own tasks, a grouping)."""


def _context(desk: Desk) -> Any:
    return desk.hub.app.state.hub


@pytest.fixture
def used(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether each counter request was answered from the kept counts (True) or by the present read (False)."""
    found: list[bool] = []
    original = kept.counted_rows

    def spy(*args: Any, **options: Any) -> Any:
        rows = original(*args, **options)
        found.append(rows is not None)
        return rows

    monkeypatch.setattr(kept, "counted_rows", spy)
    return found


@pytest.fixture(autouse=True)
def _unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every scenario compares hundreds of counter requests: the limit per browser session is not under test here."""
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)


@pytest.fixture
def scene(desk: Desk) -> Desk:
    """A workgroup of `TASKS` seeded tasks over every state, status, urgency and situation, some without a record, and
    closed tasks around the start of today in UTC, Zurich, Kathmandu and St. John's."""
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    large.seed(desk, response.json()["task"]["task_id"], TASKS)
    now = _context(desk).clock()
    starts = [days.start_of(days.DAY, now, days.zone_of(zone)) for zone in ("UTC", "Europe/Zurich", "Asia/Kathmandu")]
    offsets = [timedelta(0), timedelta(microseconds=-1), timedelta(minutes=7), timedelta(hours=-3)]
    times = [start + offset for start in starts for offset in offsets]
    desk.execute(
        "UPDATE hub.task_attention a SET since = (%s::timestamptz[])[1 + (t.number %% %s)] FROM hub.task t"
        " WHERE t.id = a.task_id AND a.category = 'done' AND a.reason = 'closed' AND t.number %% 3 = 0",
        times,
        len(times),
    )
    return desk


def _counts(desk: Desk, query: str, route: str = "org") -> dict[str, Any]:
    base = f"/v1/orgs/{desk.org}/tasks/counts" if route == "org" else "/v1/me/tasks/counts"
    response = desk.scene.reader.browser.get(f"{base}?{query}" if query else base)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _present(desk: Desk, monkeypatch: pytest.MonkeyPatch, query: str, route: str = "org") -> dict[str, Any]:
    """The answer of the present read of every task, for the same request."""
    with monkeypatch.context() as patched:
        patched.setattr(kept, "counted_rows", lambda *_args, **_options: None)
        return _counts(desk, query, route)


def _settle(desk: Desk, passes: int = 200) -> None:
    """Run the job until every workgroup is ready and nothing is marked since its watermark."""
    context = _context(desk)
    for _ in range(passes):
        kept.run(context)
        with context.pool.connection() as connection:
            state = kept.status(connection, [UUID(desk.wg)])
            building = connection.execute("SELECT count(*) FROM hub.task_count_wg WHERE state <> 'ready'").fetchone()
        if state["job"]["marked"] == 0 and building == (0,):
            return
    raise AssertionError("the job did not settle")


def _exact(desk: Desk) -> None:
    """The kept counts of the workgroup equal a fresh full count, at one snapshot."""
    with transaction(_context(desk).pool) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        assert kept.check_one(connection, UUID(desk.wg)) == 0


def _same(desk: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], *, kept_used: bool) -> None:
    for route in ("org", "me"):
        for query in QUERIES:
            used.clear()
            assert _counts(desk, query, route) == _present(desk, monkeypatch, query, route), (route, query)
            assert used == [kept_used], (route, query, used)
        for query in PRESENT:
            used.clear()
            assert _counts(desk, query, route) == _present(desk, monkeypatch, query, route), (route, query)
            assert used == [], (route, query, used)


def test_a_building_workgroup_takes_the_present_read_and_a_ready_one_the_kept_counts(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Before the job counted the workgroup, every counter request reads every task; after, the kept counts answer
    the same figures for every filter they serve, and the filters they do not serve keep the present read."""
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def _writes(desk: Desk) -> list[str]:
    """Writes of every counted property, as the hub's writers and the previous hub code make them."""
    return [
        "UPDATE hub.task SET status = 'completed' WHERE number %% 17 = 1",
        "UPDATE hub.task SET urgency = 'urgent' WHERE number %% 19 = 2",
        "UPDATE hub.task SET state = 'idle' WHERE number %% 23 = 3 AND state <> 'closed'",
        "UPDATE hub.task SET last_activity_at = last_activity_at + interval '1 second' WHERE number %% 5 = 4",
        "UPDATE hub.task_attention a SET category = 'done', reason = 'closed', since = now() FROM hub.task t"
        " WHERE t.id = a.task_id AND t.number %% 29 = 5",
        "UPDATE hub.task_attention a SET since = since - interval '1 day' FROM hub.task t WHERE t.id = a.task_id"
        " AND a.category = 'done' AND t.number %% 31 = 6",
        "UPDATE hub.task_attention a SET reason = 'question', category = 'needs_decision' FROM hub.task t"
        " WHERE t.id = a.task_id AND t.number %% 37 = 7",
        "DELETE FROM hub.task_attention a USING hub.task t WHERE t.id = a.task_id AND t.number %% 41 = 8",
        "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq,"
        " subagents_total, subagents_active, updated_at) SELECT t.id, t.org_id, t.wg_id, t.owner_id, 'working',"
        " 'queued', now(), 1, 0, 0, now() FROM hub.task t WHERE t.number %% 11 = 0 AND t.number %% 2 = 0"
        " ON CONFLICT (task_id) DO NOTHING",
    ]


def test_every_write_is_corrected_at_once_and_folded_by_the_job(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """A write the job has not folded yet is in the very next answer: the read corrects the kept counts by the tasks
    marked since the watermark. After the job folded them, the counts are exact without a correction."""
    _settle(scene)
    for statement in _writes(scene):
        scene.execute(statement)
        _same(scene, monkeypatch, used, kept_used=True)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_new_task_and_a_task_of_a_new_workgroup_are_counted(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """A task created through the API is marked by its insert; a workgroup made after the migration is entered by the
    job, counted, and its counters read the kept counts once it is ready."""
    _settle(scene)
    for _ in range(3):
        response = scene.create(scene.scene.writer)
        assert response.status_code == 200, response.text
    _same(scene, monkeypatch, used, kept_used=True)
    other = new_id()
    scene.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", other, scene.org
    )
    assert scene.rows("SELECT count(*) FROM hub.task_count_wg WHERE wg_id = %s", other) == [(0,)]
    _settle(scene)
    assert scene.rows("SELECT state, built FROM hub.task_count_wg WHERE wg_id = %s", other) == [("ready", 0)]
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_an_update_that_changes_no_counted_property_leaves_no_mark(scene: Desk) -> None:
    """The marks: an insert and a change of state, status, urgency, category, reason or `since` stamp the written row
    with its transaction; another column's change, or a write of the same value, does not."""
    _settle(scene)
    task = large.task_id(2)
    scene.execute("UPDATE hub.task SET count_xid = NULL WHERE id = %s", task)
    scene.execute("UPDATE hub.task SET last_activity_at = last_activity_at + interval '1 second' WHERE id = %s", task)
    scene.execute("UPDATE hub.task SET status = status, urgency = urgency, state = state WHERE id = %s", task)
    assert scene.rows("SELECT count_xid FROM hub.task WHERE id = %s", task) == [(None,)]
    scene.execute(
        "UPDATE hub.task SET urgency = CASE urgency WHEN 'low' THEN 'high' ELSE 'low' END WHERE id = %s", task
    )
    ((mark,),) = scene.rows("SELECT count_xid FROM hub.task WHERE id = %s", task)
    assert mark is not None
    scene.execute("UPDATE hub.task_attention SET count_xid = NULL, seq = seq + 1 WHERE task_id = %s", task)
    assert scene.rows("SELECT count_xid FROM hub.task_attention WHERE task_id = %s", task) == [(None,)]
    scene.execute("UPDATE hub.task_attention SET since = since + interval '1 second' WHERE task_id = %s", task)
    ((attention_mark,),) = scene.rows("SELECT count_xid FROM hub.task_attention WHERE task_id = %s", task)
    assert attention_mark is not None
    assert attention_mark > mark


def _writer(desk: Desk, number: int, rounds: int, failures: list[BaseException]) -> Callable[[], None]:
    def write() -> None:
        try:
            for step in range(rounds):
                with transaction(_context(desk).pool) as connection:
                    connection.execute(
                        "UPDATE hub.task SET status = (ARRAY['todo', 'inProgress', 'completed'])"
                        "[1 + (%s + number) %% 3],"
                        " urgency = (ARRAY['low', 'normal', 'high', 'urgent'])[1 + (%s * number) %% 4]"
                        " WHERE number %% 7 = %s",
                        (step, step, number),
                    )
                    connection.execute(
                        "UPDATE hub.task_attention a SET since = now(), category = CASE WHEN a.category = 'done'"
                        " THEN 'working' ELSE 'done' END, reason = CASE WHEN a.category = 'done' THEN 'queued'"
                        " ELSE 'closed' END FROM hub.task t WHERE t.id = a.task_id AND t.number %% 13 = %s",
                        (number + step,),
                    )
        except BaseException as error:
            failures.append(error)

    return write


def test_parallel_writers_and_the_job_never_wait_for_each_other_and_stay_exact(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Three writers change overlapping keys of one workgroup while the job folds: no writer fails (no deadlock, no
    lock wait on a counter row: the counts are the job's alone), and once the job settles the counts are exact."""
    _settle(scene)
    failures: list[BaseException] = []
    stop = threading.Event()

    def fold() -> None:
        try:
            while not stop.is_set():
                kept.run(_context(scene))
        except BaseException as error:
            failures.append(error)

    threads = [threading.Thread(target=_writer(scene, number, 40, failures)) for number in range(3)]
    folding = threading.Thread(target=fold)
    folding.start()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=300)
    stop.set()
    folding.join(timeout=300)
    assert failures == []
    _same(scene, monkeypatch, used, kept_used=True)
    _settle(scene)
    _exact(scene)
    with _context(scene).pool.connection() as connection:
        assert kept.status(connection, [UUID(scene.wg)])["job"]["attempts"] == 0


def test_writes_during_a_backfill_are_counted(scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]) -> None:
    """The backfill goes in steps; tasks already counted, tasks not counted yet and new tasks change between them. The
    last step folds what was marked since the backfill began, and the workgroup is exact once it is ready."""
    monkeypatch.setattr(kept, "BUILD_BATCH", 50)
    context = _context(scene)
    with transaction(context.pool) as connection:
        kept.register(connection, context.clock())
    built = "SELECT state, built FROM hub.task_count_wg WHERE wg_id = %s"
    for _ in range(10):  # the scene's other workgroups are counted first (in the order of their IDs) or after
        with transaction(context.pool) as connection:
            assert kept.build_step(connection, context.clock())
        if scene.rows(built, scene.wg) == [("building", 150)]:
            break
    assert scene.rows(built, scene.wg) == [("building", 150)]
    for statement in _writes(scene):
        scene.execute(statement)
    response = scene.create(scene.scene.writer)
    assert response.status_code == 200, response.text
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_failed_step_is_rolled_back_counted_and_resumed(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """A step that fails in the middle (here the write of its counts) changes nothing; the job counts it and waits;
    the next pass after the wait resumes at the cursor, and the counts are exact."""
    monkeypatch.setattr(kept, "BUILD_BATCH", 100)
    context = _context(scene)
    kept.run(context)  # registers, and builds until the failure below is armed
    scene.execute(
        "UPDATE hub.task_count_wg SET state = 'building', generation = generation + 1, cursor_at = NULL,"
        " cursor_id = NULL, since_xmin = NULL, built = 0 WHERE wg_id = %s",
        scene.wg,
    )
    original = kept._write_counts
    calls = {"n": 0}

    def failing(connection: psycopg.Connection[Any], per_wg: Any) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
        original(connection, per_wg)

    monkeypatch.setattr(kept, "_write_counts", failing)
    kept.run(context)
    with context.pool.connection() as connection:
        job = kept.status(connection, [UUID(scene.wg)])
    assert job["job"]["attempts"] == 1
    assert job["job"]["error"] == "QueryCanceled"
    assert job["workgroups"][0]["state"] == "building"
    assert job["workgroups"][0]["built"] == 100
    assert kept.run(context) == 0  # it waits after the failure
    scene.execute("UPDATE hub.task_count_job SET failed_at = failed_at - interval '1 hour'")
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    with context.pool.connection() as connection:
        assert kept.status(connection, [UUID(scene.wg)])["job"]["attempts"] == 0


def test_a_drift_is_found_logged_and_counted_again(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], caplog: pytest.LogCaptureFixture
) -> None:
    """A count that no longer matches the tasks (written here by hand) is found by the check, logged, counted, and
    the workgroup is counted again under the next generation; its counters read every task meanwhile."""
    _settle(scene)
    # the settling passes checked the workgroup already (none differed): due again, with a count written by hand
    scene.execute("UPDATE hub.task_count_wg SET checked_at = NULL WHERE wg_id = %s", scene.wg)
    scene.execute("UPDATE hub.task_count SET tasks = tasks + 5 WHERE wg_id = %s AND state = 'closed'", scene.wg)
    context = _context(scene)
    assert kept.check(context) == UUID(scene.wg)
    assert "tasks.counts_drift" in caplog.text
    assert scene.rows("SELECT state, generation, drifts FROM hub.task_count_wg WHERE wg_id = %s", scene.wg) == [
        ("building", 2, 1)
    ]
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    assert kept.check(context) is None  # checked within the interval: nothing is due


def test_more_marked_tasks_than_the_bound_take_the_present_read(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], caplog: pytest.LogCaptureFixture
) -> None:
    """With more marked tasks than `READ_PENDING_MAX` (the job stalls) a request reads every task and says so in the
    log; the answer stays exact."""
    _settle(scene)
    caplog.set_level(logging.INFO, logger=kept.LOG.name)
    monkeypatch.setattr(kept, "READ_PENDING_MAX", 5)
    scene.execute("UPDATE hub.task SET urgency = 'urgent' WHERE number %% 9 = 1")
    used.clear()
    assert _counts(scene, "") == _present(scene, monkeypatch, "")
    assert used == [False]
    assert "tasks.counts_pending" in caplog.text


FAR = 100_000_000
"""Transaction numbers far above every transaction of the test's cluster: those of another cluster."""


def test_a_watermark_of_another_cluster_is_not_trusted(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """The kept counts and their watermark copied from a cluster with higher transaction numbers (a data-only copy
    of every table, as the volume cache makes): every write here is marked below that watermark. The read takes the
    present read at once, the job starts the counts again, and every later write is counted."""
    _settle(scene)
    scene.execute("UPDATE hub.task_count_job SET watermark = watermark + %s", FAR)
    scene.execute("UPDATE hub.task SET urgency = 'urgent' WHERE number %% 4 = 1")
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    scene.execute("UPDATE hub.task SET urgency = 'low' WHERE number %% 4 = 2")
    _same(scene, monkeypatch, used, kept_used=True)
    _settle(scene)
    _exact(scene)


def test_kept_counts_of_another_cluster_identifier_are_counted_again(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], caplog: pytest.LogCaptureFixture
) -> None:
    """Kept counts whose cluster identifier is not this cluster's (copied by a data-only copy into a cluster with
    higher transaction numbers, or kept across a `pg_upgrade`): the read takes the present read, the job starts every
    workgroup again under its next generation and says so in the log."""
    _settle(scene)
    before = scene.rows("SELECT generation FROM hub.task_count_wg WHERE wg_id = %s", scene.wg)[0][0]
    scene.execute("UPDATE hub.task_count_job SET cluster = cluster + 1")
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    assert "tasks.counts_foreign" in caplog.text
    assert scene.rows("SELECT generation, drifts FROM hub.task_count_wg WHERE wg_id = %s", scene.wg) == [
        (before + 1, 0)
    ]
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_backfill_begun_in_another_cluster_starts_again(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """A workgroup copied in the middle of its backfill, its `since_xmin` above every transaction here: the backfill
    would miss every write made during it; the job starts the counts again instead."""
    _settle(scene)
    scene.execute(
        "UPDATE hub.task_count_wg SET state = 'building', generation = generation + 1, cursor_at = NULL,"
        " cursor_id = NULL, built = 0, since_xmin = pg_current_xact_id()::text::bigint + %s WHERE wg_id = %s",
        FAR,
        scene.wg,
    )
    scene.execute("UPDATE hub.task SET urgency = 'high' WHERE number %% 3 = 1")
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    # started again by the job, not repaired afterwards by the drift check
    assert scene.rows("SELECT drifts FROM hub.task_count_wg WHERE wg_id = %s", scene.wg) == [(0,)]


def test_row_marks_of_another_cluster_are_written_over(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Rows restored with the marks of their source (`agent_hub.restoring`), far above every transaction here: the
    read and the job leave such a mark aside, and a write of the row here marks it again, counted at once."""
    _settle(scene)
    with transaction(_context(scene).pool) as connection:
        connection.execute("SELECT set_config('agent_hub.restoring', 'on', true)")
        connection.execute("UPDATE hub.task SET count_xid = count_xid + %s WHERE number %% 5 = 1", (FAR,))
        connection.execute(
            "UPDATE hub.task_attention a SET count_xid = a.count_xid + %s FROM hub.task t"
            " WHERE t.id = a.task_id AND t.number %% 5 = 1",
            (FAR,),
        )
    _same(scene, monkeypatch, used, kept_used=True)
    scene.execute("UPDATE hub.task SET urgency = 'urgent' WHERE number %% 5 = 1")
    _same(scene, monkeypatch, used, kept_used=True)
    _settle(scene)
    _exact(scene)


def test_the_state_route_tells_no_other_organization_s_activity(scene: Desk) -> None:
    """Writes in one organization are no figure of the state route of another: `marked` counts the marked tasks of
    the workgroups the caller reads, and the job's part names its health only (its failed steps, when and of what
    class), no count of rounds and no time of the last change, which every tenant's writes move."""
    _settle(scene)
    other = scene.scene.world.public_org()
    scene.execute(
        "UPDATE hub.task SET urgency = CASE urgency WHEN 'low' THEN 'high' ELSE 'low' END WHERE number %% 7 = 1"
    )
    own = scene.scene.reader.browser.get(f"/v1/orgs/{scene.org}/tasks/counts/status")
    assert own.status_code == 200, own.text
    assert own.json()["job"]["marked"] > 0
    theirs = other.founder.browser.get(f"/v1/orgs/{other.id}/tasks/counts/status")
    assert theirs.status_code == 200, theirs.text
    job = theirs.json()["job"]
    assert job["marked"] == 0
    assert set(job) == {"attempts", "failed_at", "error", "marked"}


def test_a_day_that_starts_off_a_quarter_hour_takes_the_present_read() -> None:
    """The closed tasks are kept per quarter hour of UTC: a day that started elsewhere cannot be read from them."""
    start = kept.SLOT_ORIGIN + timedelta(days=9000)
    assert kept.on_slot(start)
    assert kept.on_slot(start + timedelta(minutes=45))
    assert not kept.on_slot(start + timedelta(minutes=10))
    assert not kept.on_slot(start + timedelta(seconds=1))


def test_one_pass_at_a_time(scene: Desk) -> None:
    """While another hub process holds the job's lock, a pass does nothing."""
    context = _context(scene)
    with context.pool.connection() as holder, holder.transaction():
        assert holder.execute(kept.JOB_LOCK_SQL).fetchone() == (True,)
        assert kept.run(context) == 0
    assert kept.run(context) >= 1


def test_the_state_route(scene: Desk) -> None:
    """`GET /v1/orgs/{org}/tasks/counts/status`: the job and the readable workgroups of the org, building then ready;
    a caller of another org is refused."""
    path = f"/v1/orgs/{scene.org}/tasks/counts/status"
    response = scene.scene.reader.browser.get(path)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["workgroups"]
    assert {row["state"] for row in body["workgroups"]} == {"building"}  # not entered by the job yet
    _settle(scene)
    body = scene.scene.reader.browser.get(path).json()
    assert {row["state"] for row in body["workgroups"]} == {"ready"}
    (workgroup,) = [row for row in body["workgroups"] if row["wg_id"] == scene.wg]
    assert workgroup["wg_id"] == scene.wg
    assert workgroup["state"] == "ready"
    assert workgroup["built"] == TASKS + 1
    assert body["job"]["marked"] == 0
    assert body["job"]["error"] is None
    assert scene.scene.reader.browser.get(f"/v1/orgs/{new_id()}/tasks/counts/status").status_code in (403, 404)
