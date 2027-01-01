"""The counts the hub keeps for the task counters (ADR-108 section 1b, `agent_hub.tasks.kept`; inventory V67), on a
real PostgreSQL: the marks of every write, the backfill, the fold, the read's correction by the tasks marked since the
last round, parallel writers, a write during a backfill, a crash and its resume, the drift check and the state route.
After every scenario the kept counts equal a fresh full count of the workgroup, and every counter request answers what
the present read of every task answers.

Part 2 (#2239): the counts per person and per topic answer `assignee`, `topic`, `mine=1` and `people=1`, each alone;
the scene gives the reader tasks of its own and of two agents of its own, so `mine=1` and `people=1` meet tasks whose
owner and person are both the reader's."""

from __future__ import annotations

import contextlib
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.backup import rebuild
from agent_hub.db.pool import transaction
from agent_hub.http import limits, timing
from agent_hub.tasks import days, kept, people, read
from tests.platform.hub import statement_budget
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks import kept_previous as previous
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import SETTLE_SECONDS, Desk, run_until_settled, settle_counts

TASKS = large.LINKS + 1
"""The fewest tasks of the seeded scene: its hub task links to the next `LINKS` tasks."""
PERSON = large.person_id(3)
"""A seeded person of the scene with tasks of its own and as person of others."""
TOPIC = large.topic_id(5)
"""A seeded topic of the scene."""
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
    "assignee=none",
    "topic=none",
    "mine=1",
    f"assignee={PERSON}",
    f"topic={TOPIC}",
    f"assignee={PERSON}&status=todo&work_state=waiting",
    f"topic={TOPIC}&state=closed&tz=Asia/Kathmandu",
    "mine=1&situation=todo",
    "mine=1&tz=America/St_Johns",
    "people=1&status=todo&urgency=high",
    "people=1&state=idle",
    "people=1&situation=todo",
    "people=1&overview=waiting",
    "people=1&work_state=merge",
)
"""Counter requests the kept counts answer: every filter of the key, the reader's day in zones a quarter hour, half an
hour and a whole hour off UTC, a person, a topic, the caller's own tasks (each alone), and `people`."""
PRESENT = (
    "group=status",
    f"assignee={PERSON}&topic={TOPIC}",
    f"mine=1&topic={TOPIC}",
    "mine=1&assignee=none",
    f"people=1&assignee={PERSON}",
    "people=1&mine=1",
)
"""Counter requests the present read answers, wholly or in part: a grouping, and two of a person, a topic, the caller's
own tasks and `people` at once (ADR-108 section 1b, part 2)."""


def _expected(query: str, kept_used: bool) -> list[bool]:
    """Which reads of the kept counts a request makes (`used`): the counters when it has no grouping and at most one of
    a person, a topic and `mine=1`; `people` when it asks for it without any of them."""
    params = dict(part.split("=", 1) for part in query.split("&") if part)
    dims = sum(name in params for name in ("assignee", "topic", "mine"))
    found = [kept_used] if "group" not in params and dims <= 1 else []
    if params.get("people") == "1" and dims == 0:
        found.append(kept_used)
    return found


def _context(desk: Desk) -> Any:
    return desk.hub.app.state.hub


@pytest.fixture
def used(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether each read of a counter request was answered from the kept counts (True) or by the present read
    (False): the counters (`kept.counted_rows`), and `people` (`kept.counted_people`) after them."""
    found: list[bool] = []
    for name in READS:
        original = getattr(kept, name, None)

        def spy(*args: Any, _original: Any = original, **options: Any) -> Any:
            rows = _original(*args, **options)
            found.append(rows is not None)
            return rows

        monkeypatch.setattr(kept, name, spy, raising=False)
    return found


READS = ("counted_rows", "counted_people")
"""The reads of the kept counts a counter request makes."""


@pytest.fixture(autouse=True)
def _unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every scenario compares hundreds of counter requests: the limit per browser session is not under test here."""
    monkeypatch.setattr(limits.RateLimiter, "hit", lambda _self, _kind, _identity: None)


@pytest.fixture
def scene(desk: Desk) -> Desk:
    """A workgroup of `TASKS` seeded tasks over every state, status, urgency and situation, some without a record, and
    closed tasks around the start of today in UTC, Zurich, Kathmandu and St. John's. The seed's bulk statements are the
    test's own SQL, run as marked fixture setup (`tests/platform/hub/statement_budget.py`, as `test_query_cost.py`
    seeds the same scene): reported with the test, not failed; the task the route creates, the agents the hub stores
    and every statement of a test's call stay under the budget."""
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    with statement_budget.fixture_setup("scene"):
        large.seed(desk, response.json()["task"]["task_id"], TASKS)
    _reader_owns(desk)
    now = _context(desk).clock()
    starts = [days.start_of(days.DAY, now, days.zone_of(zone)) for zone in ("UTC", "Europe/Zurich", "Asia/Kathmandu")]
    offsets = [timedelta(0), timedelta(microseconds=-1), timedelta(minutes=7), timedelta(hours=-3)]
    times = [start + offset for start in starts for offset in offsets]
    with statement_budget.fixture_setup("scene"):
        desk.execute(
            "UPDATE hub.task_attention a SET since = (%s::timestamptz[])[1 + (t.number %% %s)] FROM hub.task t"
            " WHERE t.id = a.task_id AND a.category = 'done' AND a.reason = 'closed' AND t.number %% 3 = 0",
            times,
            len(times),
        )
    return desk


def _reader_owns(desk: Desk) -> list[UUID]:
    """Two agents of the reader, and tasks the reader, its agents or both own or are the person of: some owned by the
    reader with an agent of the reader as person, some owned by an agent with the reader as person, some owned and
    assigned by the same agent. `mine=1` counts each of them once, and `people=1` counts each for the reader."""
    reader = UUID(desk.scene.reader.id)
    agents = [stored_agent(desk.hub, reader).agent_id for _ in range(2)]
    with statement_budget.fixture_setup("scene"):
        _reassign(desk, reader, agents)
    return agents


def _reassign(desk: Desk, reader: UUID, agents: list[UUID]) -> None:
    """The bulk updates of `_reader_owns`: the test's own SQL over the seeded tasks."""
    desk.execute(
        "UPDATE hub.task SET owner_id = %s, assignee_id = %s WHERE number %% 13 = 3 AND number > %s",
        reader,
        agents[0],
        large.FIRST_NUMBER,
    )
    desk.execute(
        "UPDATE hub.task SET owner_id = %s, assignee_id = %s WHERE number %% 13 = 4 AND number > %s",
        agents[1],
        reader,
        large.FIRST_NUMBER,
    )
    desk.execute(
        "UPDATE hub.task SET owner_id = %s, assignee_id = %s WHERE number %% 13 = 5 AND number > %s",
        agents[0],
        agents[0],
        large.FIRST_NUMBER,
    )
    desk.execute(
        "UPDATE hub.task SET owner_id = %s, assignee_id = NULL WHERE number %% 13 = 6 AND number > %s",
        agents[1],
        large.FIRST_NUMBER,
    )


def _counts(desk: Desk, query: str, route: str = "org") -> dict[str, Any]:
    base = f"/v1/orgs/{desk.org}/tasks/counts" if route == "org" else "/v1/me/tasks/counts"
    response = desk.scene.reader.browser.get(f"{base}?{query}" if query else base)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _present(desk: Desk, monkeypatch: pytest.MonkeyPatch, query: str, route: str = "org") -> dict[str, Any]:
    """The answer of the present read of every task, for the same request."""
    with monkeypatch.context() as patched:
        for name in READS:
            patched.setattr(kept, name, lambda *_args, **_options: None, raising=False)
        return _counts(desk, query, route)


def _settle(desk: Desk, passes: int = 200) -> None:
    """Run the job until every workgroup is ready and nothing is marked since its watermark (`settle_counts`)."""
    settle_counts(desk, passes)


def _exact(desk: Desk) -> None:
    """The kept counts of the workgroup equal a fresh full count, at one snapshot."""
    with transaction(_context(desk).pool) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        assert kept.check_one(connection, UUID(desk.wg)) == 0


def _same(desk: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], *, kept_used: bool) -> None:
    for route in ("org", "me"):
        for query in (*QUERIES, *PRESENT):
            used.clear()
            assert _counts(desk, query, route) == _present(desk, monkeypatch, query, route), (route, query)
            assert used == _expected(query, kept_used), (route, query, used)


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
        # part 2: the person, the topic and the owner
        "UPDATE hub.task SET assignee_id = NULL WHERE number %% 43 = 9",
        f"UPDATE hub.task SET assignee_id = '{large.person_id(7)}' WHERE number %% 47 = 10",
        f"UPDATE hub.task SET assignee_id = '{desk.scene.reader.id}' WHERE number %% 67 = 14",
        "UPDATE hub.task SET topic_id = NULL WHERE number %% 53 = 11",
        f"UPDATE hub.task SET topic_id = '{TOPIC}' WHERE number %% 59 = 12",
        f"UPDATE hub.task SET owner_id = '{PERSON}' WHERE number %% 61 = 13",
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


def test_a_change_of_the_person_the_topic_or_the_owner_marks_the_task(scene: Desk) -> None:
    """Part 2: `task_zcount_mark` also marks a change of `assignee_id`, `topic_id` or `owner_id`, and not a write of
    the same value."""
    _settle(scene)
    task = large.task_id(2)
    for column, value in (("assignee_id", PERSON), ("topic_id", TOPIC), ("owner_id", large.person_id(8))):
        scene.execute(f"UPDATE hub.task SET {column} = %s WHERE id = %s", value, task)
        scene.execute("UPDATE hub.task SET count_xid = NULL WHERE id = %s", task)
        scene.execute(f"UPDATE hub.task SET {column} = {column} WHERE id = %s", task)
        assert scene.rows("SELECT count_xid FROM hub.task WHERE id = %s", task) == [(None,)], column
        other = large.person_id(9) if column != "topic_id" else large.topic_id(9)
        scene.execute(f"UPDATE hub.task SET {column} = %s WHERE id = %s", other, task)
        assert scene.rows("SELECT count_xid FROM hub.task WHERE id = %s", task)[0][0] is not None, column


def test_an_agent_confirmed_later_counts_for_its_user_at_once(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """An agent gets its user when it is confirmed (`agent_hub.agents.store`), which marks no task. The kept counts
    keep the IDs as stored and read an agent as its user in the request's statement, so `mine=1` and `people=1` count
    the agent's tasks for its user from the moment of the confirmation, without a fold."""
    agent = stored_agent(scene.hub, state="open")
    scene.execute(
        "UPDATE hub.task SET owner_id = %s, assignee_id = NULL WHERE number %% 17 = 9 AND number > %s",
        agent.agent_id,
        large.FIRST_NUMBER,
    )
    _settle(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    scene.execute(
        "UPDATE hub.agent SET user_id = %s, state = 'confirmed', confirmed_at = created_at, label_ct = %s,"
        " claim_hash = %s, bundle_ct = %s WHERE id = %s",
        scene.scene.reader.id,
        bytes(80),
        bytes(32),
        bytes(140),
        agent.agent_id,
    )
    _same(scene, monkeypatch, used, kept_used=True)
    _exact(scene)


def test_counts_per_person_cover_only_the_workgroups_the_caller_reads(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """ADR-906 invariant 2: the tasks of a workgroup the reader cannot read are neither counted nor is their person
    named, by `people=1`, `assignee`, `topic` or `mine=1`, on the org route and across orgs."""
    other = new_id()
    stranger = large.person_id(large.PEOPLE + 1000)
    scene.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", other, scene.org
    )
    scene.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
        " status, urgency, assignee_id, topic_id, closed_at, model_consent) SELECT gen_random_uuid(), t.org_id, %s, %s,"
        " t.state, t.created_at, t.state_at, t.last_activity_at, t.number + 900000, t.status, t.urgency, %s, %s,"
        " t.closed_at,"
        " t.model_consent FROM hub.task t WHERE t.wg_id = %s AND t.number %% 9 = 0",
        other,
        stranger,
        scene.scene.reader.id,
        TOPIC,
        scene.wg,
    )
    _settle(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    for route in ("org", "me"):
        named = {row["person_id"] for row in _counts(scene, "people=1", route)["people"]["items"]}
        assert stranger not in named, route


def test_a_drift_of_the_counts_per_person_is_found(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], caplog: pytest.LogCaptureFixture
) -> None:
    """The drift check compares every dimension: a count per person written by hand is found and counted again."""
    _settle(scene)
    scene.execute("UPDATE hub.task_count_wg SET checked_at = NULL WHERE wg_id = %s", scene.wg)
    scene.execute(
        "UPDATE hub.task_count_by SET tasks = tasks + 2 WHERE wg_id = %s AND dim = 'subject' AND tasks > 0", scene.wg
    )
    assert kept.check(_context(scene)) == UUID(scene.wg)
    assert "tasks.counts_drift" in caplog.text
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_the_rebuild_of_projections_leaves_the_kept_counts_alone() -> None:
    """No rebuilder reads or writes the kept counts, and a lock of them would stop the job for the time of a rebuild
    (ADR-108 section 1b, part 2): the rebuild neither locks nor digests them."""
    tables = {
        "task_count",
        "task_count_closed",
        "task_count_key",
        "task_count_wg",
        "task_count_job",
        "task_count_by",
        "task_count_by_closed",
    }
    assert tables <= rebuild.NOT_PROJECTED


def _writer(desk: Desk, number: int, rounds: int, failures: list[BaseException]) -> Callable[[], None]:
    def write() -> None:
        try:
            for step in range(rounds):
                with transaction(_context(desk).pool) as connection:
                    connection.execute(
                        "UPDATE hub.task SET status = (ARRAY['todo', 'inProgress', 'completed'])"
                        "[1 + (%s + number) %% 3],"
                        " urgency = (ARRAY['low', 'normal', 'high', 'urgent'])[1 + (%s * number) %% 4],"
                        " assignee_id = (ARRAY[%s, %s, NULL]::uuid[])[1 + (%s + number) %% 3],"
                        " topic_id = (ARRAY[%s, NULL]::uuid[])[1 + (%s + number) %% 2]"
                        " WHERE number %% 49 = %s",
                        (step, step, PERSON, desk.scene.reader.id, step, TOPIC, step, number),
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


def _step(context: Any, until: float) -> int:
    """One step of the backfill; the number of steps a test's bound counts: 0 while another transaction runs on the
    server, also in the database of another test process. A catch-up passes the marks only up to the oldest running
    transaction, so a step beside one says nothing of the job; such a transaction has until `until` to end.

    The job's row comes first, as in every step of the job (`kept.step`): its watermark lies before the backfill.
    Entered only after the workgroup became `ready`, it lay above a write made in between, which no fold took then."""
    with transaction(context.pool) as connection:
        kept._job(connection, context.clock())
        assert kept.build_step(connection, context.clock())
    with context.pool.connection() as connection:
        oldest, following = connection.execute(f"SELECT ({kept.XMIN_SQL}), {kept.XMAX_SQL}").fetchone()
    if oldest >= following:
        return 1
    assert time.monotonic() < until, f"transaction {oldest} did not end within {SETTLE_SECONDS} s"
    time.sleep(0.05)
    return 0


def test_writes_during_a_backfill_are_counted(scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]) -> None:
    """The backfill goes in steps; tasks already counted, tasks not counted yet and new tasks change between them. The
    last step folds what was marked since the backfill began, and the workgroup is exact once it is ready."""
    monkeypatch.setattr(kept, "BUILD_STEP", 50)
    context = _context(scene)
    with transaction(context.pool) as connection:
        kept.register(connection, context.clock())
    built = "SELECT state, built FROM hub.task_count_wg WHERE wg_id = %s"
    # the scene's other workgroups are counted first (in the order of their IDs) or after, each with its catch-up step
    made, until = 0, time.monotonic() + SETTLE_SECONDS
    while made < 30 and scene.rows(built, scene.wg) != [("building", 150)]:
        made += _step(context, until)
    assert scene.rows(built, scene.wg) == [("building", 150)]
    for statement in _writes(scene):
        scene.execute(statement)
    response = scene.create(scene.scene.writer)
    assert response.status_code == 200, response.text
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_the_catch_up_of_a_backfill_folds_in_bounded_steps(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239, finding 2: the tasks marked during a backfill are folded at its end in steps of at most
    `FOLD_BATCH`, also when far more were marked, and while writes go on between the steps; the workgroup becomes
    `ready` only with a step that folded every mark it saw, and is exact once the job settled."""
    monkeypatch.setattr(kept, "BUILD_STEP", 50)
    monkeypatch.setattr(kept, "FOLD_BATCH", 7)
    sizes: list[int] = []
    original = kept._apply

    def apply(connection: psycopg.Connection[Any], tasks: Any, building: Any = None) -> int:
        sizes.append(len(tasks))
        return original(connection, tasks, building)

    monkeypatch.setattr(kept, "_apply", apply)
    context = _context(scene)
    with transaction(context.pool) as connection:
        kept.register(connection, context.clock())
    built = "SELECT state, built FROM hub.task_count_wg WHERE wg_id = %s"
    made, until = 0, time.monotonic() + SETTLE_SECONDS
    while made < 30 and scene.rows(built, scene.wg) != [("building", 150)]:
        made += _step(context, until)  # as in the test above: the other workgroups first, each with its catch-up step
    assert scene.rows(built, scene.wg) == [("building", 150)]
    statements = _writes(scene)
    for statement in statements:
        scene.execute(statement)
    marked = scene.rows(
        "SELECT count(*) FROM hub.task t JOIN hub.task_count_wg g ON g.wg_id = t.wg_id WHERE t.wg_id = %s"
        " AND t.count_xid >= g.since_xmin",
        scene.wg,
    )[0][0]
    assert marked > 10 * kept.FOLD_BATCH
    steps, made, until = 0, 0, time.monotonic() + SETTLE_SECONDS
    while scene.rows(built, scene.wg)[0][0] == "building":
        made += _step(context, until)
        steps += 1
        assert made < 1000
        if steps % 3 == 0:  # writes between the steps of the catch-up
            scene.execute(statements[(steps // 3) % len(statements)])
    assert sizes
    assert max(sizes) <= kept.FOLD_BATCH, max(sizes)
    # the job's own row (its watermark) and the scene's other building workgroups come with the job's passes: the
    # counters read the kept counts once it settled
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def _same_split(desk: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], *, main: bool, by: bool) -> None:
    """`_same` with the reads of part 1 (`main`) and those of the counts per person and topic (`by`) apart: every
    answer equals the present read, and each read of the kept counts is made as said."""
    for route in ("org", "me"):
        for query in (*QUERIES, *PRESENT):
            used.clear()
            assert _counts(desk, query, route) == _present(desk, monkeypatch, query, route), (route, query)
            params = dict(part.split("=", 1) for part in query.split("&") if part)
            dims = sum(name in params for name in ("assignee", "topic", "mine"))
            expected = [by if dims == 1 else main] if "group" not in params and dims <= 1 else []
            if params.get("people") == "1" and dims == 0:
                expected.append(by)
            assert used == expected, (route, query, used)


def _settle_previous(desk: Desk) -> None:
    """Run the previous release's job (`kept_previous`, the code of `develop` before #2239) until every workgroup is
    ready and nothing is marked since its watermark, as a hub of that release does on the schema of #2239."""
    run_until_settled(desk, previous)


def test_settling_waits_for_an_older_transaction_of_another_database_and_fails_without_one(
    scene: Desk, migrated_db: HubDatabase
) -> None:
    """The helper of these tests: a transaction open in another database of the server holds the job back, named when
    the time is over; once it ended the job settles; a job that does nothing fails without any such transaction."""
    write = "UPDATE hub.task SET urgency = CASE urgency WHEN 'low' THEN 'high' ELSE 'low' END WHERE number %% 19 = 2"
    with psycopg.connect(**{**migrated_db.admin_params, "dbname": "postgres"}) as other:
        other.execute("SELECT pg_current_xact_id()")
        scene.execute(write)
        with pytest.raises(AssertionError, match=r"held back: .* in database postgres"):
            run_until_settled(scene, previous, seconds=0.2)
        ended = threading.Timer(0.5, other.rollback)
        ended.start()
        _settle_previous(scene)
        ended.join()
    scene.execute(write)
    idle = SimpleNamespace(run=lambda _context: None, status=previous.status)
    with pytest.raises(AssertionError, match=r"did not settle in 3 passes .* [1-9]\d* tasks marked"):
        run_until_settled(scene, idle, passes=3)


def test_a_workgroup_the_previous_release_counted_is_never_read_per_person(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239, finding 1, the rollout: the previous release's job runs on the migrated schema first and
    sets every workgroup `ready` without the counts per person and topic. Its counts of part 1 stay right and are
    read; those per person and topic are never read, until this release's job has counted every workgroup again."""
    _settle_previous(scene)
    assert scene.rows("SELECT count(*) FROM hub.task_count_by WHERE tasks > 0") == [(0,)]
    _same_split(scene, monkeypatch, used, main=True, by=False)
    for statement in _writes(scene)[-6:]:
        scene.execute(statement)
    _same_split(scene, monkeypatch, used, main=True, by=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_fold_of_the_previous_release_after_a_rollback_is_never_read_per_person(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239, finding 1, the rollback and the upgrade again: this release counted every workgroup; then
    the previous release's job folds writes of the person, the topic and the owner and moves the watermark without
    the counts per person and topic. Those are never read again until this release's job has counted every
    workgroup anew; then every answer is the kept counts' and exact."""
    _settle(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    for statement in _writes(scene):
        scene.execute(statement)
        _settle_previous(scene)
    _same_split(scene, monkeypatch, used, main=True, by=False)
    scene.execute(f"UPDATE hub.task SET assignee_id = '{PERSON}' WHERE number %% 71 = 15")
    _same_split(scene, monkeypatch, used, main=True, by=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_ready_generation_this_release_did_not_build_is_never_read_per_person(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 1 of #2239, the guard per generation: the previous release's job counts every workgroup and sets it
    `ready`, and the mark of that write (`by_stale`) is lost (here cleared by hand, as this release's job would write
    it). The generation was not built by this release, so its counts per person and topic are still never read; the job
    counts it again under its next generation, and then every answer is the kept counts' and exact."""
    _settle_previous(scene)
    with transaction(_context(scene).pool) as connection:
        connection.execute("SELECT set_config('agent_hub.task_counts', 'by', true)")
        connection.execute("UPDATE hub.task_count_job SET by_stale = false WHERE id = 1")
    _same_split(scene, monkeypatch, used, main=True, by=False)
    before = scene.rows("SELECT generation FROM hub.task_count_wg WHERE wg_id = %s", scene.wg)[0][0]
    _settle(scene)
    assert scene.rows("SELECT generation FROM hub.task_count_wg WHERE wg_id = %s", scene.wg)[0][0] > before
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


ZEROED = (
    "SELECT (SELECT count(*) FROM hub.task_count WHERE wg_id = %s AND tasks <> 0)"
    " + (SELECT count(*) FROM hub.task_count_closed WHERE wg_id = %s AND tasks <> 0)"
    " + (SELECT count(*) FROM hub.task_count_by WHERE wg_id = %s AND tasks <> 0)"
    " + (SELECT count(*) FROM hub.task_count_by_closed WHERE wg_id = %s AND tasks <> 0)"
)
"""The kept rows of a workgroup that are not zero, over the four tables of its counts."""


@pytest.mark.parametrize("cause", ["restart", "drift"])
def test_a_new_generation_sets_its_counts_to_zero_in_bounded_steps(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], cause: str
) -> None:
    """Review 1 of #2239, C1: a new generation of a counted workgroup (a restart, a drift; the migration of #2239 as
    well) sets its kept rows to zero in steps of at most `ZERO_PAGE` rows, each its own transaction, before it counts;
    meanwhile every request takes the present read, and the workgroup is exact once it is ready again."""
    _settle(scene)
    monkeypatch.setattr(kept, "ZERO_PAGE", 7)
    context = _context(scene)
    wg = scene.wg
    filled = scene.rows(ZEROED, wg, wg, wg, wg)[0][0]
    assert filled > 10 * kept.ZERO_PAGE
    if cause == "restart":
        with transaction(context.pool) as connection:
            kept.restart(connection, context.clock(), reason="writer")
    else:
        # only this workgroup is due for its check, with a count written by hand
        scene.execute("UPDATE hub.task_count_wg SET checked_at = now() WHERE wg_id <> %s", wg)
        scene.execute("UPDATE hub.task_count_wg SET checked_at = NULL WHERE wg_id = %s", wg)
        scene.execute("UPDATE hub.task_count SET tasks = tasks + 5 WHERE wg_id = %s AND state = 'closed'", wg)
        assert kept.check(context) == UUID(wg)
    since = "SELECT since_xmin FROM hub.task_count_wg WHERE wg_id = %s"
    zeroed: list[int] = []
    steps = 0
    while scene.rows(since, wg) == [(None,)]:
        left = scene.rows(ZEROED, wg, wg, wg, wg)[0][0]
        with transaction(context.pool) as connection:
            assert kept.build_step(connection, context.clock())
        zeroed.append(left - scene.rows(ZEROED, wg, wg, wg, wg)[0][0])
        steps += 1
        assert steps < 1000
        if steps == 3:
            _same(scene, monkeypatch, used, kept_used=False)
    assert scene.rows(ZEROED, wg, wg, wg, wg) == [(0,)]
    assert len(zeroed) > 10
    assert max(zeroed) <= kept.ZERO_PAGE, zeroed
    assert scene.rows("SELECT state, built FROM hub.task_count_wg WHERE wg_id = %s", wg) == [("building", 0)]
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


@pytest.mark.parametrize("handoff", ["counted", "catching_up"])
def test_the_previous_release_takes_over_a_catch_up_and_counts_no_task_twice(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], handoff: str
) -> None:
    """Review 2 of #2239 at 609154f, finding 1: the previous release's job takes a backfill over right after its last
    counting step (`counted`) or in the middle of its catch-up (`catching_up`), with writes between the steps - a
    rollback during the catch-up. It knows no catch-up, so it must neither count the workgroup's tasks a second time
    nor miss a write: its counts of part 1 equal a fresh full count before this release's job repairs anything, and the
    counts per person and topic are not read. Then this release's job counts it again, and every answer is exact."""
    monkeypatch.setattr(kept, "BUILD_STEP", 50)
    monkeypatch.setattr(kept, "FOLD_BATCH", 7)
    context = _context(scene)
    with transaction(context.pool) as connection:
        kept.register(connection, context.clock())
    phase = "SELECT state, catch_xmin IS NOT NULL, catch_cursor IS NOT NULL FROM hub.task_count_wg WHERE wg_id = %s"
    wanted = ("building", True, handoff == "catching_up")
    statements = _writes(scene)
    steps, made, until = 0, 0, time.monotonic() + SETTLE_SECONDS
    while scene.rows(phase, scene.wg)[0] != wanted:
        assert scene.rows(phase, scene.wg)[0][0] == "building", steps
        made += _step(context, until)
        steps += 1
        assert made < 1000
        if steps % 2 == 0:  # writes between the steps of the backfill and of its catch-up
            scene.execute(statements[(steps // 2) % len(statements)])
    for statement in statements[:3]:
        scene.execute(statement)
    # the previous job's drift check would find a wrong count and count the workgroup again, but only once a day
    # (`CHECK_INTERVAL`): the counts it serves until then are compared here
    monkeypatch.setattr(previous, "check", lambda _context: None)
    _settle_previous(scene)
    with transaction(context.pool) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        assert previous.check_one(connection, UUID(scene.wg)) == 0
    _same_split(scene, monkeypatch, used, main=True, by=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_workgroup_whose_writes_outpace_its_catch_up_holds_no_other_up(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at 609154f, finding 2: the scene's workgroup counts again while its tasks are written between
    every step, more of them per round than one step of its catch-up takes, so its catch-up does not end; a workgroup
    with a higher ID and no writes is building as well. The busy one gives the other its turn after each of its rounds:
    the other becomes `ready` within a bounded number of steps, the busy one stays `building` with its rounds counted
    (the state route), and it becomes `ready` and exact once the writes stop."""
    _settle(scene)
    monkeypatch.setattr(kept, "BUILD_STEP", 50)
    monkeypatch.setattr(kept, "FOLD_BATCH", 25)
    context = _context(scene)
    idle = new_id()
    assert UUID(idle) > UUID(scene.wg)
    scene.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", idle, scene.org)
    with transaction(context.pool) as connection:
        # a new generation of the busy workgroup, written as this release's job writes it (a drift)
        connection.execute(kept.WRITER_SQL)
        connection.execute(
            f"UPDATE hub.task_count_wg SET {kept._NEW_GENERATION} WHERE wg_id = %s",
            (kept.BUILDING, context.clock(), scene.wg),
        )
        kept.register(connection, context.clock())
    state = "SELECT state FROM hub.task_count_wg WHERE wg_id = %s"
    busy = (
        "UPDATE hub.task SET urgency = (ARRAY['low', 'normal', 'high', 'urgent'])[1 + (number + %s) %% 4]"
        " WHERE wg_id = %s AND number %% 7 = %s"
    )
    steps, made, until = 0, 0, time.monotonic() + SETTLE_SECONDS
    while scene.rows(state, idle) != [("ready",)]:
        made += _step(context, until)
        steps += 1
        assert made < 300, "the busy workgroup held the next one up"
        scene.execute(busy, steps, scene.wg, steps % 7)  # about 140 tasks marked after every step
    assert scene.rows(state, scene.wg) == [("building",)]
    with context.pool.connection() as connection:
        rounds = {row["wg_id"]: row["catch_rounds"] for row in kept.status(connection, [UUID(scene.wg)])["workgroups"]}
    assert rounds[scene.wg] > 0
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


_APPEND = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number, status,"
    " urgency, assignee_id, topic_id, closed_at, model_consent) SELECT n.id, t.org_id, t.wg_id, t.owner_id, t.state,"
    " t.created_at, t.state_at, t.last_activity_at, n.number, t.status, t.urgency, t.assignee_id, t.topic_id,"
    " t.closed_at, t.model_consent FROM unnest(%s::uuid[], %s::bigint[]) AS n(id, number) CROSS JOIN LATERAL"
    " (SELECT * FROM hub.task WHERE wg_id = %s ORDER BY id LIMIT 1) t"
)
"""New tasks of a workgroup with the given IDs and numbers, each a copy of its task with the lowest ID."""


def test_a_catch_up_round_ends_while_new_tasks_keep_coming(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at b4948d6, finding 2: a catch-up round walks the workgroup's marked tasks in the order of
    their IDs. New tasks get ever higher IDs, so a round with no upper bound fixed at its start takes the tasks created
    after each of its steps as well and never ends while more than one step's worth keeps coming - it never counts a
    round in `catch_rounds` and never gives an idle building workgroup with a higher ID its turn. Here the scene's
    workgroup counts again while five new tasks are created before every step, more than one step of its catch-up takes
    (`FOLD_BATCH` 4); the idle workgroup with a higher ID becomes `ready` within a bounded number of steps, the busy one
    counts its rounds, and once the tasks stop coming both are exact."""
    _settle(scene)
    monkeypatch.setattr(kept, "BUILD_STEP", 50)
    monkeypatch.setattr(kept, "FOLD_BATCH", 4)
    context = _context(scene)
    idle = new_id()
    assert UUID(idle) > UUID(scene.wg)
    scene.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", idle, scene.org)
    with transaction(context.pool) as connection:
        connection.execute(kept.WRITER_SQL)
        connection.execute(
            f"UPDATE hub.task_count_wg SET {kept._NEW_GENERATION} WHERE wg_id = %s",
            (kept.BUILDING, context.clock(), scene.wg),
        )
        kept.register(connection, context.clock())
    state = "SELECT state FROM hub.task_count_wg WHERE wg_id = %s"
    created = [0]

    def append() -> None:
        ids = [new_id() for _ in range(5)]
        numbers = [700000 + created[0] + n for n in range(5)]
        created[0] += 5
        scene.execute(_APPEND, ids, numbers, scene.wg)

    made, until = 0, time.monotonic() + SETTLE_SECONDS
    while scene.rows(state, idle) != [("ready",)]:
        append()
        made += _step(context, until)
        assert made < 300, "a catch-up round of the busy workgroup took every new task and never ended"
    assert scene.rows(state, scene.wg) == [("building",)]
    with context.pool.connection() as connection:
        rounds = {row["wg_id"]: row["catch_rounds"] for row in kept.status(connection, [UUID(scene.wg)])["workgroups"]}
    assert rounds[scene.wg] > 0
    _same(scene, monkeypatch, used, kept_used=False)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_fold_round_ends_while_new_tasks_keep_coming(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """The fold's rounds, as the catch-up's of finding 2 (Review 2 of #2239 at b4948d6): a round walks the tasks
    marked since the watermark in the order of their IDs. New tasks get ever higher IDs, so a round with no upper bound
    fixed at its start takes the tasks created after each of its steps as well and never ends while more than one
    step's worth keeps coming: the watermark never moves, the marks since it pile up past `READ_PENDING_MAX`, and every
    request the kept counts serve stops answering from them. Here five new tasks are created before every fold step,
    more than one step takes (`FOLD_BATCH` 4): rounds end within a bounded number of steps and move the watermark, and
    once the tasks stop coming the counts are exact."""
    _settle(scene)
    monkeypatch.setattr(kept, "FOLD_BATCH", 4)
    context = _context(scene)
    watermark = "SELECT watermark FROM hub.task_count_job WHERE id = 1"
    before = scene.rows(watermark)[0][0]
    created = [0]
    rounds = steps = 0
    while rounds < 3 and steps < 60:
        steps += 1
        ids = [new_id() for _ in range(5)]
        numbers = [800000 + created[0] + n for n in range(5)]
        created[0] += 5
        scene.execute(_APPEND, ids, numbers, scene.wg)
        with transaction(context.pool) as connection:
            if kept.fold_step(connection, context.clock()) == kept.ROUND:
                rounds += 1
    assert rounds >= 3, f"a fold round took every new task and never ended: {rounds} rounds in {steps} steps"
    assert scene.rows(watermark)[0][0] > before
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_pinned_snapshot_keeps_a_catch_up_going_after_the_writes_stopped(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at b4948d6, finding 4: `catch_rounds` has a second cause next to writes that outpace the
    catch-up. A transaction held open pins the oldest snapshot, so every round of the catch-up takes the marks since it
    again - here 18 tasks, more than one step (`FOLD_BATCH` 4) - and `catch_rounds` keeps rising although no task is
    written any more. Once the transaction ends, the next rounds pass the marks, the workgroup becomes `ready`, and its
    counts are exact."""
    _settle(scene)
    monkeypatch.setattr(kept, "BUILD_STEP", 50)
    monkeypatch.setattr(kept, "FOLD_BATCH", 4)
    context = _context(scene)
    state = "SELECT state, catch_rounds FROM hub.task_count_wg WHERE wg_id = %s"
    with context.pool.connection() as pin, pin.transaction():
        pin.execute("SELECT txid_current()")  # the oldest running transaction from here on
        with transaction(context.pool) as connection:
            connection.execute(kept.WRITER_SQL)
            connection.execute(
                f"UPDATE hub.task_count_wg SET {kept._NEW_GENERATION} WHERE wg_id = %s",
                (kept.BUILDING, context.clock(), scene.wg),
            )
        scene.execute(
            "UPDATE hub.task SET urgency = CASE urgency WHEN 'low' THEN 'normal' WHEN 'normal' THEN 'high'"
            " WHEN 'high' THEN 'urgent' ELSE 'low' END"
            " WHERE id IN (SELECT id FROM hub.task WHERE wg_id = %s ORDER BY id LIMIT 18)",
            scene.wg,
        )
        # no task is written from here on
        rounds: list[int] = []
        for _ in range(200):
            with transaction(context.pool) as connection:
                assert kept.build_step(connection, context.clock())
            found = scene.rows(state, scene.wg)[0]
            assert found[0] == "building", "the catch-up passed marks a pinned snapshot still hides"
            rounds.append(found[1])
            if found[1] >= 4:
                break
        assert rounds[-1] >= 4, rounds
        with context.pool.connection() as connection:
            shown = kept.status(connection, [UUID(scene.wg)])["workgroups"]
        assert [(row["state"], row["catch_rounds"]) for row in shown] == [("building", rounds[-1])]
        _same(scene, monkeypatch, used, kept_used=False)
    # the transaction ended: the catch-up ends without any write
    made, until = 0, time.monotonic() + SETTLE_SECONDS
    while scene.rows(state, scene.wg)[0][0] != "ready":
        made += _step(context, until)
        assert made < 50, "the catch-up did not end after the pinning transaction ended"
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


COUNTING = ("", "status=todo", "tz=Asia/Kathmandu", "assignee=none", f"topic={TOPIC}", "mine=1", "people=1")
"""Counter requests the kept counts serve, each of them answered `counting` while they cannot answer exactly."""


def _read_every_task(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The present reads of the counters and of `people` a request makes, by name (spied)."""
    made: list[str] = []
    for module, name in ((read, "_counted"), (people, "count_people")):
        original = getattr(module, name)

        def spy(*args: Any, _original: Any = original, _name: str = name, **options: Any) -> Any:
            made.append(_name)
            return _original(*args, **options)

        monkeypatch.setattr(module, name, spy)
    return made


def test_a_request_over_many_tasks_answers_counting_while_the_kept_counts_cannot_answer(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at b4948d6, finding 1: while a workgroup's counts are being built, or more tasks were written
    since the job's last round than a request corrects, a request the kept counts serve fell back to the present read
    of every task - over 100 ms at 100,000 tasks (inventory V67). Over workgroups of more tasks than the hub reads
    within a request (`kept.PRESENT_MAX`, here 100) it now reads no task: it answers `counting` with the state the state
    route shows, `building` or `marked`, and no figure. Once the job has counted, every answer is the figures again,
    exact."""
    monkeypatch.setattr(kept, "PRESENT_MAX", 100, raising=False)
    made = _read_every_task(monkeypatch)
    for route in ("org", "me"):
        for query in COUNTING:
            made.clear()
            assert _counts(scene, query, route) == {"counting": {"reason": "building"}}, (route, query)
            assert made == [], (route, query, made)
    _settle(scene)
    monkeypatch.setattr(kept, "READ_PENDING_MAX", 5)
    scene.execute("UPDATE hub.task SET urgency = 'urgent' WHERE number %% 19 = 2")
    for route in ("org", "me"):
        for query in COUNTING:
            made.clear()
            assert _counts(scene, query, route) == {"counting": {"reason": "marked"}}, (route, query)
            assert made == [], (route, query, made)
    # the requests the kept counts do not serve keep the present read (the cells V67 still names)
    assert "by_status" in _counts(scene, f"assignee={PERSON}&topic={TOPIC}")
    _settle(scene)
    _exact(scene)
    monkeypatch.setattr(kept, "READ_PENDING_MAX", 1000)
    answers = {(route, query): _counts(scene, query, route) for route in ("org", "me") for query in COUNTING}
    monkeypatch.setattr(kept, "PRESENT_MAX", 10**9, raising=False)
    for (route, query), answer in answers.items():
        assert answer == _present(scene, monkeypatch, query, route), (route, query)


GROUPED = ("group=status&people=1", "group=status&people=1&status=todo")
"""Counter requests with a grouping and `people`: the present read answers their counters and groups."""


def _grouped_answers(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], dict[str, Any]]:
    """The answers of `GROUPED` on both routes by the present read of every task, without the bound of
    `kept.PRESENT_MAX`."""
    with monkeypatch.context() as patched:
        patched.setattr(kept, "PRESENT_MAX", 10**9, raising=False)
        return {(route, query): _present(desk, patched, query, route) for route in ("org", "me") for query in GROUPED}


def test_a_grouped_request_with_people_keeps_its_groups_while_the_kept_counts_cannot_answer(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at 3168418, finding 2: a request with a grouping reads every task for its counters and groups
    (`read.count_tasks`); its `people` took the branch of a request without a grouping and replaced the whole answer -
    counters and groups - by `counting` while the kept counts could not answer. On both routes, while the workgroup's
    counts are being built and while more tasks are marked than a request corrects, `group=status&people=1` answers its
    groups, counters and `people` as the present read does."""
    monkeypatch.setattr(kept, "PRESENT_MAX", 100, raising=False)
    expected = _grouped_answers(scene, monkeypatch)
    for (route, query), answer in expected.items():
        assert {"groups", "people"} <= set(answer), (route, query, answer)
        assert _counts(scene, query, route) == answer, (route, query)
    _settle(scene)
    monkeypatch.setattr(kept, "READ_PENDING_MAX", 5)
    scene.execute("UPDATE hub.task SET urgency = 'urgent' WHERE number %% 19 = 2")
    expected = _grouped_answers(scene, monkeypatch)
    for (route, query), answer in expected.items():
        assert _counts(scene, query, route) == answer, (route, query)
    _settle(scene)
    monkeypatch.setattr(kept, "READ_PENDING_MAX", 1000)
    expected = _grouped_answers(scene, monkeypatch)
    for (route, query), answer in expected.items():
        assert _counts(scene, query, route) == answer, (route, query)


MANY_AGENTS = 1000
"""The agents of a caller with many (`11-agent-access.md`: a user may have any number of agents)."""
MINE = ("mine=1", "mine=1&situation=todo", "mine=1&tz=America/St_Johns", "mine=1&state=closed", "people=1&mine=1")
"""The counter requests of the caller's own tasks."""


def test_mine_reads_only_the_pairs_stored_for_a_caller_with_many_agents(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at b4948d6, finding 3: `mine=1` subtracts the tasks whose owner and person are both the
    caller's. The read named every pair of two members of the caller's set - the caller and its agents -, a million at
    1,000 agents, before it read a row. The reader here has `MANY_AGENTS` more agents, some owning tasks another of them
    is the person of, one owning tasks it is the person of itself, some with tasks of a person outside the set: every
    request of the caller's own tasks answers what the present read answers, from the kept counts, and every statement
    of it stays within the hub's statement budget (`tests/platform/hub/statement_budget.py`, the maximum)."""
    reader = UUID(scene.scene.reader.id)
    template = stored_agent(scene.hub, reader).agent_id
    with statement_budget.fixture_setup("many agents"):
        scene.execute(
            "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
            " expires_at, confirmed_at, claimed_at, revoked_at) SELECT gen_random_uuid(), a.user_id,"
            " sha256(('k' || n)::bytea || uuid_send(gen_random_uuid())), sha256(('s' || n)::bytea"
            " || uuid_send(gen_random_uuid())), a.state, a.bundle_ct, a.label_ct, a.claim_hash, a.created_at,"
            " a.expires_at, a.confirmed_at, a.claimed_at, a.revoked_at FROM hub.agent a, generate_series(2, %s) n"
            " WHERE a.id = %s",
            MANY_AGENTS,
            template,
        )
        agents = [
            row[0]
            for row in scene.rows("SELECT id FROM hub.agent WHERE user_id = %s ORDER BY id DESC LIMIT %s", reader, 50)
        ]
        for n, (owner, assignee) in enumerate(
            [(agents[i], agents[i + 1]) for i in range(0, 40, 2)] + [(agents[40], agents[40])]
        ):
            scene.execute(
                "UPDATE hub.task SET owner_id = %s, assignee_id = %s WHERE number %% 97 = %s AND number > %s",
                owner,
                assignee,
                n,
                large.FIRST_NUMBER,
            )
        scene.execute(
            "UPDATE hub.task SET owner_id = %s, assignee_id = %s WHERE number %% 97 = 50 AND number > %s",
            agents[45],
            PERSON,
            large.FIRST_NUMBER,
        )
    assert scene.rows("SELECT count(*) FROM hub.agent WHERE user_id = %s", reader)[0][0] >= MANY_AGENTS
    _settle(scene)
    for route in ("org", "me"):
        for query in MINE:
            used.clear()
            assert _counts(scene, query, route) == _present(scene, monkeypatch, query, route), (route, query)
            assert used == _expected(query, True), (route, query, used)


def test_a_step_of_the_job_folds_or_counts_never_both(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at 609154f, finding 3: one step of the job (`kept.step`, one transaction) is a fold step or a
    backfill step, never both - also the fold step that ends its round with a batch of tasks - so it stays within the
    bound of one of them. Tasks of a ready workgroup are written before every step while another workgroup is counted:
    no step does both kinds of work, and the backfill still ends within a bounded number of passes."""
    _settle(scene)
    monkeypatch.setattr(kept, "BUILD_STEP", 50)
    monkeypatch.setattr(kept, "FOLD_BATCH", 7)
    context = _context(scene)
    other = new_id()
    scene.execute(
        "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", other, scene.org
    )
    scene.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
        " status, urgency, assignee_id, topic_id, closed_at, model_consent) SELECT gen_random_uuid(), t.org_id, %s,"
        " t.owner_id, t.state, t.created_at, t.state_at, t.last_activity_at, t.number + 900000, t.status, t.urgency,"
        " t.assignee_id, t.topic_id, t.closed_at, t.model_consent FROM hub.task t WHERE t.wg_id = %s"
        " AND t.number %% 3 = 0",
        other,
        scene.wg,
    )
    write = (
        "UPDATE hub.task SET urgency = (ARRAY['low', 'normal', 'high', 'urgent'])[1 + (number + %s) %% 4]"
        " WHERE wg_id = %s AND number %% 331 = %s"
    )
    kinds: list[str] = []
    made: list[set[str]] = []
    writing = [True]
    apply_original, build_original, step_original = kept._apply, kept.build_step, kept.step

    def apply(connection: psycopg.Connection[Any], tasks: Any, building: Any = None) -> int:
        if building is None and tasks:
            kinds.append("fold")
        return apply_original(connection, tasks, building)

    def build(connection: psycopg.Connection[Any], now: Any) -> bool:
        done = build_original(connection, now)
        if done:
            kinds.append("backfill")
        return bool(done)

    def step(connection: psycopg.Connection[Any], now: Any, **options: Any) -> Any:
        if writing[0]:  # about 3 tasks of the ready workgroup, before every step: each fold step ends its round
            scene.execute(write, len(made), scene.wg, len(made) % 331)
        kinds.clear()
        try:
            return step_original(connection, now, **options)
        finally:
            made.append(set(kinds))

    monkeypatch.setattr(kept, "_apply", apply)
    monkeypatch.setattr(kept, "build_step", build)
    monkeypatch.setattr(kept, "step", step)
    state = "SELECT state FROM hub.task_count_wg WHERE wg_id = %s"
    for _ in range(40):
        kept.run(context)
        if scene.rows(state, other) == [("ready",)]:
            break
    assert scene.rows(state, other) == [("ready",)], "the writes before every step held the backfill up"
    assert [kind for kind in made if kind >= {"fold", "backfill"}] == []
    assert any("fold" in kind for kind in made)
    assert any("backfill" in kind for kind in made)
    writing[0] = False
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


def test_a_fold_round_as_long_as_a_pass_holds_no_backfill_up(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at 7204770, finding 1: a transaction held open pins the watermark below the marks of 18 tasks,
    so every round of the fold takes them again, and with `FOLD_BATCH` 4 and `PASS_STEPS` 5 a round is exactly one pass
    long - four steps that go on and the step that ends it, the last of the pass. A new workgroup is building beside it.
    Each pass of `run` still gives the backfill its turn, so the new workgroup becomes `ready` within a bounded number
    of passes while the watermark stays pinned; once the transaction ends, the counts settle and are exact."""
    _settle(scene)
    monkeypatch.setattr(kept, "FOLD_BATCH", 4)
    monkeypatch.setattr(kept, "PASS_STEPS", 5)
    context = _context(scene)
    idle = new_id()
    scene.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", idle, scene.org)
    state = "SELECT state FROM hub.task_count_wg WHERE wg_id = %s"
    with context.pool.connection() as pin, pin.transaction():
        pin.execute("SELECT txid_current()")  # holds the oldest running transaction, so no round's xmin passes it
        scene.execute(
            "UPDATE hub.task SET urgency = CASE urgency WHEN 'low' THEN 'normal' WHEN 'normal' THEN 'high'"
            " WHEN 'high' THEN 'urgent' ELSE 'low' END"
            " WHERE id IN (SELECT id FROM hub.task WHERE wg_id = %s ORDER BY id LIMIT 18)",
            scene.wg,
        )
        steps = []
        for _ in range(10):
            steps.append(kept.run(context))
            if scene.rows(state, idle) == [("ready",)]:
                break
        assert scene.rows(state, idle) == [("ready",)], f"the fold held the backfill up for good: steps {steps}"
        assert steps[0] == kept.PASS_STEPS  # the marks stay: every pass is full
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


@contextlib.contextmanager
def _held_open(context: Any) -> Iterator[None]:
    """A transaction that stays open, as one of a test beside this one on the same server: it holds back the oldest
    running transaction, which the job's watermark and its catch-ups wait for."""
    with context.pool.connection() as pin, pin.transaction():
        pin.execute("SELECT txid_current()")
        yield


@pytest.mark.parametrize("held", [False, True], ids=["alone", "beside an open transaction"])
def test_a_failed_step_is_rolled_back_counted_and_resumed(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], held: bool
) -> None:
    """A step that fails in the middle (here the write of its counts) changes nothing; the job counts it and waits;
    the next pass after the wait resumes at the cursor, and the counts are exact. The same beside a transaction that is
    open until the failure: the first pass then ends in the middle of a catch-up."""
    context = _context(scene)
    with _held_open(context) if held else contextlib.nullcontext():
        _fail_the_second_write(scene, monkeypatch)
    assert kept.run(context) == 0  # it waits after the failure
    scene.execute("UPDATE hub.task_count_job SET failed_at = failed_at - interval '1 hour'")
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)
    with context.pool.connection() as connection:
        assert kept.status(connection, [UUID(scene.wg)])["job"]["attempts"] == 0


def _fail_the_second_write(scene: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new backfill of the scene's workgroup in steps of 100 tasks whose second step fails while it writes."""
    monkeypatch.setattr(kept, "BUILD_STEP", 100)
    context = _context(scene)
    kept.run(context)  # registers, and builds until the failure below is armed
    with transaction(context.pool) as connection:
        # written as this release's job writes it (its drift check), with every cursor at its start: a cursor of the
        # catch-up the pass above may have ended in would continue that instead of counting from the start
        connection.execute("SELECT set_config('agent_hub.task_counts', 'by', true)")
        connection.execute(
            f"UPDATE hub.task_count_wg SET {kept._NEW_GENERATION} WHERE wg_id = %s",
            (kept.BUILDING, context.clock(), scene.wg),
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


def test_a_count_that_would_fall_below_zero_starts_the_counts_again(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], caplog: pytest.LogCaptureFixture
) -> None:
    """A kept count lower than the tasks counted under it (written here by hand): the fold of one of those tasks would
    take it below zero, which its table refuses, so the step fails. Review 1 of #2239 (a note): the job does not fail
    the same step for good - it counts the failure and starts the counts again, and they are exact once ready."""
    _settle(scene)
    task, person = scene.rows(
        "SELECT task_id, assignee_id FROM hub.task_count_key WHERE wg_id = %s AND assignee_id IS NOT NULL"
        " ORDER BY task_id LIMIT 1",
        scene.wg,
    )[0]
    scene.execute(
        "UPDATE hub.task_count_by SET tasks = 0 WHERE wg_id = %s AND dim = 'assignee' AND value = %s",
        scene.wg,
        str(person),
    )
    scene.execute("UPDATE hub.task SET assignee_id = NULL WHERE id = %s", task)
    context = _context(scene)
    before = scene.rows("SELECT generation FROM hub.task_count_wg WHERE wg_id = %s", scene.wg)[0][0]
    kept.run(context)
    with context.pool.connection() as connection:
        assert kept.status(connection, [UUID(scene.wg)])["job"]["error"] == "CheckViolation"
    assert "tasks.counts_negative" in caplog.text
    assert scene.rows("SELECT state, generation FROM hub.task_count_wg WHERE wg_id = %s", scene.wg) == [
        ("building", before + 1)
    ]
    _same(scene, monkeypatch, used, kept_used=False)
    scene.execute("UPDATE hub.task_count_job SET failed_at = failed_at - interval '1 hour'")
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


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


def _checked(desk: Desk) -> int | None:
    """`check_one` of the workgroup in one `REPEATABLE READ` snapshot, as the drift check runs it."""
    with transaction(_context(desk).pool) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return kept.check_one(connection, UUID(desk.wg))


def test_the_drift_check_reads_every_page_and_batch_of_a_large_workgroup(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The drift check reads the counts per dimension in pages of `CHECK_PAGE` rows (`_kept_by`) and counts the tasks
    in batches of `BUILD_BATCH` (`full_counts`): with both a few rows, every page and batch after the first is read, the
    exact counts compare equal, and a count written by hand is found as many keys as with one page and one batch."""
    _settle(scene)
    tasks = scene.rows("SELECT count(*) FROM hub.task WHERE wg_id = %s", scene.wg)[0][0]
    rows = scene.rows("SELECT count(*) FROM hub.task_count_by WHERE wg_id = %s", scene.wg)[0][0]
    with monkeypatch.context() as patched:
        patched.setattr(kept, "CHECK_PAGE", 7)
        patched.setattr(kept, "BUILD_BATCH", 11)
        # several pages and batches, the last one short
        assert rows > 3 * 7
        assert tasks > 3 * 11
        assert _checked(scene) == 0
    scene.execute("UPDATE hub.task_count_by SET tasks = tasks + 2 WHERE wg_id = %s AND dim = 'topic'", scene.wg)
    scene.execute("UPDATE hub.task_count_by_closed SET tasks = tasks + 1 WHERE wg_id = %s AND dim = 'owner'", scene.wg)
    whole = _checked(scene)
    assert whole is not None
    assert whole > 0
    with monkeypatch.context() as patched:
        patched.setattr(kept, "CHECK_PAGE", 7)
        patched.setattr(kept, "BUILD_BATCH", 11)
        assert _checked(scene) == whole


def test_the_drift_check_compares_no_workgroup_it_cannot_read_exactly(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`check_one` answers None for a workgroup that is not `ready`, and for one with more marked tasks than a read
    corrects (`READ_PENDING_MAX`): the check then writes nothing - no `checked_at`, no drift, no new generation - and
    compares it on a later pass, once the job folded the marks."""
    assert _checked(scene) is None  # building: the job has not counted it yet
    _settle(scene)
    scene.execute("UPDATE hub.task_count_wg SET checked_at = NULL WHERE wg_id = %s", scene.wg)
    monkeypatch.setattr(kept, "READ_PENDING_MAX", 5)
    scene.execute("UPDATE hub.task SET urgency = 'urgent' WHERE wg_id = %s AND number %% 9 = 1", scene.wg)
    context = _context(scene)
    assert kept.check(context) is None
    state = "SELECT state, generation, checked_at, drifts FROM hub.task_count_wg WHERE wg_id = %s"
    assert scene.rows(state, scene.wg) == [("ready", 1, None, 0)]
    _settle(scene)  # the job folds the marks; its passes compare the workgroup
    (ready, generation, checked_at, drifts) = scene.rows(state, scene.wg)[0]
    assert (ready, generation, drifts) == ("ready", 1, 0)
    assert checked_at is not None


def test_a_negative_count_restarts_the_counts_only_under_the_job_s_lock(scene: Desk) -> None:
    """`_negative` starts the counts again only when it holds the job's lock: while another hub process holds it (its
    own pass), it restarts nothing, and that pass's own failure starts them again."""
    _settle(scene)
    context = _context(scene)
    generation = "SELECT generation, state FROM hub.task_count_wg WHERE wg_id = %s"
    with context.pool.connection() as holder, holder.transaction():
        assert holder.execute(kept.JOB_LOCK_SQL).fetchone() == (True,)
        with transaction(context.pool) as connection:
            kept._negative(connection, context.clock())
    assert scene.rows(generation, scene.wg) == [(1, "ready")]
    with transaction(context.pool) as connection:
        kept._negative(connection, context.clock())
    assert scene.rows(generation, scene.wg) == [(2, "building")]


def test_a_day_off_a_quarter_hour_reads_every_task_and_no_workgroup_counts_no_person(
    scene: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The kept closed tasks start on a quarter hour of UTC: for a day that starts elsewhere `counted_rows` answers None
    and the counters read every task, with the same figures as the present read. And `people=1` over no workgroup - a
    caller who leaves out every organization - names no person, from the kept counts."""
    _settle(scene)
    today = kept.SLOT_ORIGIN + timedelta(days=9000, minutes=10)
    wgs = [UUID(scene.wg)]
    with _context(scene).pool.connection() as connection:
        assert kept.counted_rows(connection, wgs, state=None, today=today) is None
        found = read.count_tasks(connection, wgs, state=None, ticket=read.TicketFilter(), today=today)
        with monkeypatch.context() as patched:
            patched.setattr(kept, "counted_rows", lambda *_args, **_options: None)
            assert found == read.count_tasks(connection, wgs, state=None, ticket=read.TicketFilter(), today=today)
        assert found["total"] == TASKS + 1
        assert kept.counted_people(connection, [], state=None, ticket=read.TicketFilter()) == []
    response = scene.scene.reader.browser.get("/v1/me/tasks/counts", params={"people": "1", "exclude_org": [scene.org]})
    assert response.status_code == 200, response.text
    assert (response.json()["total"], response.json()["people"]["items"]) == (0, [])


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


def test_people_with_more_marked_tasks_than_the_bound_take_the_present_read(
    scene: Desk, monkeypatch: pytest.MonkeyPatch, used: list[bool], caplog: pytest.LogCaptureFixture
) -> None:
    """`people=1` with more marked tasks than `READ_PENDING_MAX` (Review 2 of #2239, finding 3): `counted_people`
    reads at most one task over the bound, says so in the log and answers None, so the request reads every task; the
    answer equals the present read and, once the job folded the marks, the kept counts again."""
    _settle(scene)
    caplog.set_level(logging.INFO, logger=kept.LOG.name)
    monkeypatch.setattr(kept, "READ_PENDING_MAX", 5)
    scene.execute(f"UPDATE hub.task SET assignee_id = '{PERSON}' WHERE number %% 9 = 1 AND state <> 'closed'")
    scene.execute("UPDATE hub.task SET urgency = 'urgent' WHERE number %% 7 = 2")
    for route in ("org", "me"):
        for query in ("people=1", "people=1&status=todo"):
            caplog.clear()
            used.clear()
            assert _counts(scene, query, route) == _present(scene, monkeypatch, query, route), (route, query)
            assert used == [False, False], (route, query)
            assert caplog.text.count("tasks.counts_pending") == 2, (route, query)
    _settle(scene)
    _exact(scene)
    _same(scene, monkeypatch, used, kept_used=True)


FOREIGN_MARKS = 3000
"""Tasks marked since the watermark in a workgroup the reader does not read: more than two request-side reads of the
marks take (`2 * (READ_PENDING_MAX + 1)`)."""
_FOREIGN_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number, status,"
    " urgency, assignee_id, topic_id, closed_at, model_consent) SELECT n.id, %s, %s, t.owner_id, t.state,"
    " t.created_at, t.state_at, t.last_activity_at, n.number, t.status, t.urgency, NULL, NULL,"
    " t.closed_at, t.model_consent FROM unnest(%s::uuid[], %s::bigint[]) AS n(id, number) CROSS JOIN LATERAL"
    " (SELECT * FROM hub.task WHERE wg_id = %s ORDER BY id LIMIT 1) t"
)
"""New tasks of another organization's workgroup, each a copy of the scene's task with the lowest ID."""


def _mark_reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """The statements over the marks (`count_xid`) the hub's connections run, with their parameters (spied)."""
    found: list[tuple[str, Any]] = []
    original = psycopg.Connection.execute

    def spy(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        if isinstance(query, str) and "count_xid" in query:
            found.append((query, params))
        return original(self, query, params, **options)

    monkeypatch.setattr(psycopg.Connection, "execute", spy)
    return found


def _rows_of_marks(plan: dict[str, Any]) -> int:
    """The rows a plan read from `hub.task` and `hub.task_attention` by their marks: every row a scan of either table
    with a condition on `count_xid` returned or removed, over all its loops."""
    read = 0
    conditions = " ".join(str(plan.get(name, "")) for name in ("Index Cond", "Filter", "Recheck Cond"))
    if plan.get("Relation Name") in ("task", "task_attention") and "count_xid" in conditions:
        loops = int(plan.get("Actual Loops", 1))
        removed = int(plan.get("Rows Removed by Filter", 0)) + int(plan.get("Rows Removed by Index Recheck", 0))
        read += (int(plan.get("Actual Rows", 0)) + removed) * loops
    for child in plan.get("Plans", ()):
        read += _rows_of_marks(child)
    return read


_PLACEHOLDER = re.compile(r"%%|%\((\w+)\)s|%s")
"""The placeholders of a statement of the hub (psycopg's `%s` and `%(name)s`) and a literal `%%`."""


def _generic_plan(connection: psycopg.Connection[Any], query: str, params: Any) -> dict[str, Any]:
    """The executed plan of `query` with `params` as PostgreSQL plans it without the values of its parameters - the
    generic plan of a prepared statement (`plan_cache_mode = force_generic_plan`), which a connection of the hub runs
    once psycopg prepared the statement after `prepare_threshold` executions."""
    values: list[Any] = []
    numbers: dict[str, int] = {}

    def number(match: re.Match[str]) -> str:
        if match.group(0) == "%%":
            return "%"
        name = match.group(1)
        if name is None:
            values.append(params[len(values)])
            return f"${len(values)}"
        if name not in numbers:
            values.append(params[name])
            numbers[name] = len(values)
        return f"${numbers[name]}"

    numbered = _PLACEHOLDER.sub(number, query)
    literals = ", ".join(sql.Literal(value).as_string(connection) for value in values)
    connection.execute("SET LOCAL plan_cache_mode = force_generic_plan")
    connection.execute("PREPARE marks_generic AS " + numbered)
    try:
        found = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE marks_generic ({literals})").fetchone()
    finally:
        connection.execute("DEALLOCATE marks_generic")
        connection.execute("RESET plan_cache_mode")
    assert found is not None
    return dict(found[0][0]["Plan"])


def test_a_request_reads_no_marks_of_workgroups_the_reader_does_not_read(
    scene: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, used: list[bool]
) -> None:
    """Review 2 of #2239 at 3168418, finding 1: the reads of a request took every task marked since the watermark in
    the whole database, de-duplicated them, and only then kept the reader's workgroups and applied `READ_PENDING_MAX`
    - a backlog of other tenants' writes was read by every counter request. Here `FOREIGN_MARKS` tasks are marked in
    another organization's workgroup and ten in the reader's: the counters, `people=1`, a person, `mine=1` and the state
    route each read at most `READ_PENDING_MAX + 1` marks per table (the plan's rows of every scan by the marks), answer
    from the kept counts, and stay exact. The bound holds in the plan with the statement's values and in the generic
    plan of a prepared statement alike: with the watermark a column of the job's row (the state route) or unknown to a
    generic plan, the reads took the job's index of every mark (`task_count_xid`) and read the other organization's
    3,000 marks (`tr-a1e39de9616d` at 49fba6d)."""
    _settle(scene)
    other = scene.scene.world.public_org()
    (foreign_wg,) = scene.rows("SELECT id FROM hub.wg WHERE org_id = %s ORDER BY id LIMIT 1", other.id)[0]
    ids = [new_id() for _ in range(FOREIGN_MARKS)]
    # the test's own bulk SQL, as the superuser beside the hub: no statement of the hub (the volume tests seed alike)
    with migrated_db.admin() as admin:
        admin.execute(
            _FOREIGN_TASKS,
            (other.id, foreign_wg, ids, [900000 + n for n in range(FOREIGN_MARKS)], scene.wg),
        )
        admin.execute("ANALYZE hub.task")
        admin.execute("ANALYZE hub.task_attention")
    scene.execute(
        "UPDATE hub.task SET urgency = CASE urgency WHEN 'low' THEN 'normal' WHEN 'normal' THEN 'high'"
        " WHEN 'high' THEN 'urgent' ELSE 'low' END"
        " WHERE id IN (SELECT id FROM hub.task WHERE wg_id = %s ORDER BY id LIMIT 10)",
        scene.wg,
    )
    statements = _mark_reads(monkeypatch)
    queries = ("", "people=1", "assignee=none", f"topic={TOPIC}", "mine=1")
    for route in ("org", "me"):
        for query in queries:
            used.clear()
            _counts(scene, query, route)
            assert used == _expected(query, True), (route, query, used)
    status = scene.scene.reader.browser.get(f"/v1/orgs/{scene.org}/tasks/counts/status")
    assert status.status_code == 200, status.text
    assert status.json()["job"]["marked"] == 10
    made = list(statements)
    assert made
    bound = 2 * (kept.READ_PENDING_MAX + 1)
    with _context(scene).pool.connection() as connection:
        for query, params in made:
            cursor = psycopg.ClientCursor(connection)
            cursor.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + query, params)
            found = cursor.fetchone()
            assert found is not None
            read_rows = _rows_of_marks(found[0][0]["Plan"])
            assert read_rows <= bound, (query, read_rows)
            # the plan a statement gets once its connection prepared it (psycopg's `prepare_threshold`), which knows
            # no value of the watermark, the workgroups or the bound
            read_rows = _rows_of_marks(_generic_plan(connection, query, params))
            assert read_rows <= bound, ("generic plan", query, read_rows)
    for route in ("org", "me"):
        for query in queries:
            assert _counts(scene, query, route) == _present(scene, monkeypatch, query, route), (route, query)


BACKLOG_OUTSIDE = 20_000
"""Tasks with an attention record marked in a workgroup of another organization (`test_every_counter_request_...`)."""
BACKLOG_INSIDE = 3000
"""Tasks marked in the reader's workgroup on top of the scene: over `READ_PENDING_MAX`, within `PRESENT_MAX`."""
BACKLOG_REQUESTS = 5
"""The requests of each cell of `test_every_counter_request_...`, the first one cold."""
_BACKLOG_ATTENTION = (
    "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, ref_kind, ref_id, since, seq,"
    " subagents_total, subagents_active, updated_at, wait_until, asked_since) SELECT t.id, t.org_id, t.wg_id,"
    " a.owner_id, a.category, a.reason, a.ref_kind, a.ref_id, a.since, a.seq, a.subagents_total, a.subagents_active,"
    " a.updated_at, a.wait_until, a.asked_since FROM hub.task t CROSS JOIN LATERAL (SELECT * FROM hub.task_attention"
    " WHERE wg_id = %s ORDER BY task_id LIMIT 1) a WHERE t.id = ANY(%s::uuid[])"
)
"""An attention record for each of the new tasks, a copy of the scene's record with the lowest task ID."""


def _backlog(admin: Any, org: str, wg: str, *, source_wg: str, count: int, first_number: int) -> None:
    """`count` new tasks of `wg` with their attention records, each row marked by its insert (the triggers
    `task_count_mark` and `task_attention_count_mark`), written as the superuser beside the hub."""
    ids = [new_id() for _ in range(count)]
    admin.execute(_FOREIGN_TASKS, (org, wg, ids, [first_number + n for n in range(count)], source_wg))
    admin.execute(_BACKLOG_ATTENTION, (source_wg, ids))


def _backlog_cells(desk: Desk, phase: str, expected: set[str]) -> None:
    """Each counter request of `COUNTING` and `GROUPED` on both routes, and the state route, `BACKLOG_REQUESTS` times;
    the answer of each counter request is one of `expected` (`figures`, `counting`)."""
    status = f"/v1/orgs/{desk.org}/tasks/counts/status"
    for route in ("org", "me"):
        for query in (*COUNTING, *GROUPED):
            for _ in range(BACKLOG_REQUESTS):
                answer = _counts(desk, query, route)
                kind = "counting" if set(answer) == {"counting"} else "figures"
                if "group" in query:
                    assert kind == "figures", (phase, route, query, answer)
                else:
                    assert kind in expected, (phase, route, query, answer)
    for _ in range(BACKLOG_REQUESTS):
        assert desk.scene.reader.browser.get(status).status_code == 200


def test_every_counter_request_answers_with_a_backlog_of_marks_inside_and_outside_the_reader(
    scene: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2239 at 3168418, finding 1, measured at the hub (`agent_hub.http.timing`, ADR-1191): every counter
    request and every statement behind it, each request on its own, with a backlog of marks the job has
    not folded - `BACKLOG_OUTSIDE` tasks with attention records in another organization's workgroup (both tables'
    marks), then `BACKLOG_INSIDE` more in the reader's workgroup (over `READ_PENDING_MAX`). The cells: the counters, a
    status, a time zone, a person, a topic, `mine=1`, `people=1` and two grouped requests with `people`, on both routes,
    and the state route - first with the backlog outside alone (answered from the kept counts), then with both (the
    present read within `PRESENT_MAX` tasks), then over `PRESENT_MAX` (`counting`). Their figures are printed and
    judged by no test (ADR-3753)."""
    _settle(scene)
    other = scene.scene.world.public_org()
    (foreign_wg,) = scene.rows("SELECT id FROM hub.wg WHERE org_id = %s ORDER BY id LIMIT 1", other.id)[0]
    with migrated_db.admin() as admin:
        _backlog(admin, other.id, foreign_wg, source_wg=scene.wg, count=BACKLOG_OUTSIDE, first_number=700_000)
        admin.execute("ANALYZE hub.task")
        admin.execute("ANALYZE hub.task_attention")
    at_hub = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", at_hub)
    _backlog_cells(scene, "outside", {"figures"})
    with migrated_db.admin() as admin:
        _backlog(admin, scene.org, scene.wg, source_wg=scene.wg, count=BACKLOG_INSIDE, first_number=800_000)
        admin.execute("ANALYZE hub.task")
        admin.execute("ANALYZE hub.task_attention")
    _backlog_cells(scene, "inside, present read", {"figures"})
    monkeypatch.setattr(kept, "PRESENT_MAX", 100)
    _backlog_cells(scene, "inside, counting", {"counting"})
    snapshot = at_hub.snapshot()
    routes = [item for item in snapshot.routes if "/tasks/counts" in item.route]
    assert {item.route for item in routes} >= {"/v1/orgs/{org}/tasks/counts", "/v1/me/tasks/counts"}, routes
    # each counter route's slowest request and the longest statement: the row `WORK tasks.counts_backlog` judges them
    for item in routes:
        measured("tasks.counts_backlog", item.largest, f"{item.route}, {item.count} requests, {item.over} over maximum")
    longest = max(snapshot.statements, key=lambda each: each.largest)
    measured("tasks.counts_backlog", longest.largest, f"longest statement, {longest.owner}: {longest.shape.text[:120]}")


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
