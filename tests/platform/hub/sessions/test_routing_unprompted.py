"""U-HUB-sessions (`agent_hub.sessions.prompts.routing_of`, ADR-1191): the routing a device state reads asks for the
steps and the first transition of a main session only where its task has a prompt since its start, and `route` gives
a task without a prompt nothing at once - every answer is still the full routing's (`routing`), for tasks with and
without prompts in one read, before and after their starts are stored; and `agent_hub.db.arrays.uuid_array`, the array
literal of the device state's ID parameters."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.db.arrays import uuid_array
from agent_hub.sessions import prompts
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.sessions.test_route_starts import History, _mains, _same, _since, _task, write

TASKS = 30
SEEDS = range(4)


def _unprompted(rng: random.Random, history: History, since: datetime) -> None:
    """A task as `_task` makes it (steps, refusals, first transitions that take over), but without any prompt."""
    before = len(history.tasks)
    _task(rng, history, since)
    task = history.tasks[before]
    history.events[:] = [event for event in history.events if event[0] != task]
    history.withdrawals[:] = [row for row in history.withdrawals if row[0] != task]
    for row in history.sessions:
        if row["task"] == task:
            row["redeliver"] = None


@pytest.mark.parametrize("seed", SEEDS)
def test_tasks_without_prompts_route_like_the_full_routing(migrated_db: HubDatabase, seed: int) -> None:
    rng = random.Random(seed)
    with migrated_db.admin() as admin:
        since = _since(admin)
        history = History()
        for number in range(TASKS):
            (_unprompted if number % 2 else _task)(rng, history, since)
        write(admin, history, 700_000 + seed * 1_000)
    assert history.latest is not None
    with migrated_db.connect(migrated_db.writer_role) as writer:
        assert _same(writer, history.tasks) == len(history.sessions)
        prompts.record_starts(writer, history.tasks, history.latest + timedelta(hours=1))
        writer.commit()
        assert _same(writer, history.tasks) == len(history.sessions)


class _Counted:
    """A connection that counts the statements run through it."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, *args: Any, **options: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **options)

    def pipeline(self) -> Any:
        return self.connection.pipeline()


def _former_routing_of(connection: Any, session_ids: list[str]) -> dict[str, prompts.Routed]:
    """`routing_of` as it was before V1's cold first request was repaired: every main session of every task from its
    start on read and routed, also of a task without a prompt since that start."""
    rows = connection.execute(prompts.STARTS_OF_SESSIONS_SQL, (uuid_array(session_ids),)).fetchall()
    tails = prompts._tails(connection, prompts._starts(rows), steps_of_unprompted=False)
    return {item.session_id: item for _mains, routed in tails.values() for item in routed}


@pytest.mark.parametrize("seed", SEEDS)
def test_the_routing_of_the_asked_sessions_equals_the_former_read_of_every_main_session(
    migrated_db: HubDatabase, seed: int
) -> None:
    """V1 (ADR-1191): `routing_of` reads no main session of a task without a prompt since its start and answers only
    the main sessions asked for there; every answer it gives is the former one, for every main session asked alone,
    for a random part of each task's main sessions and for all of them together, before and after the starts are
    stored. Of a task with a prompt it still answers what it answered before."""
    rng = random.Random(seed)
    with migrated_db.admin() as admin:
        since = _since(admin)
        history = History()
        for number in range(TASKS):
            (_unprompted if number % 2 else _task)(rng, history, since)
        write(admin, history, 800_000 + seed * 1_000)
    assert history.latest is not None
    with migrated_db.connect(migrated_db.writer_role) as writer:
        for stored in (False, True):
            if stored:
                prompts.record_starts(writer, history.tasks, history.latest + timedelta(hours=1))
                writer.commit()
            mains = _mains(writer, history.tasks)
            part = [session for session in mains if rng.random() < 0.5]
            for asked in ([[session] for session in mains], [part], [mains]):
                for ids in asked:
                    found, former = prompts.routing_of(writer, ids), _former_routing_of(writer, ids)
                    assert {session: found[session] for session in ids} == {session: former[session] for session in ids}
                    assert set(found) <= set(former)
                    prompted = {item.task_id for item in former.values() if item.delivered or item.pending}
                    assert {key for key in former if former[key].task_id in prompted} <= set(found)


def test_tasks_without_prompts_read_no_main_session(migrated_db: HubDatabase) -> None:
    """Only the starts and the prompts are read when no asked task has a prompt since its start: two statements, the
    main sessions of no task."""
    rng = random.Random(7)
    with migrated_db.admin() as admin:
        since = _since(admin)
        history = History()
        for _ in range(4):
            _unprompted(rng, history, since)
        write(admin, history, 900_000)
    with migrated_db.connect(migrated_db.writer_role) as writer:
        mains = _mains(writer, history.tasks)
        counted = _Counted(writer)
        found = prompts.routing_of(cast(Any, counted), mains)
        assert counted.statements == 2
        assert found == _former_routing_of(writer, mains)
        assert all(not item.delivered and not item.pending for item in found.values())


def test_a_task_without_prompts_routes_nothing_to_any_session() -> None:
    now = datetime(2026, 12, 20, tzinfo=UTC)
    mains = [
        prompts.Main("s1", now, 3, "stopped", retry=False, redeliver=str(uuid4())),
        prompts.Main("s2", now + timedelta(minutes=1), 0, "failed", retry=True, done_at=(now,), since=now),
        prompts.Main("s3", now + timedelta(minutes=2), 1, "idle"),
    ]
    assert prompts.route([], mains, "t") == [prompts.Routed("t", main.session_id, (), ()) for main in mains]


def test_the_array_literal_holds_the_ids_as_postgresql_reads_them(migrated_db: HubDatabase) -> None:
    ids = [uuid4() for _ in range(3)]
    literal = uuid_array([ids[0], str(ids[1]), ids[2]])
    assert literal == "{" + ",".join(str(item) for item in ids) + "}"
    assert uuid_array([]) == "{}"
    with migrated_db.connect(migrated_db.writer_role) as writer:
        assert writer.execute("SELECT %s::uuid[]", (literal,)).fetchone() == (ids,)
        assert writer.execute("SELECT %s::uuid[]", (uuid_array([]),)).fetchone() == ([],)
    # a text of 36 hexadecimal digits and hyphens that is no UUID stays one element, which the cast refuses
    for no_uuid in ("0195c000000070008000000000000000000a", "-" * 36):
        with migrated_db.connect(migrated_db.writer_role) as writer, pytest.raises(psycopg.DataError):
            writer.execute("SELECT %s::uuid[]", (uuid_array([uuid4(), no_uuid]),))


@pytest.mark.parametrize(
    "wrong",
    [
        "",
        "x",
        "0195c000-0000-7000-8000-0000000000,",
        "{0195c000-0000-7000-8000-00000000}",
        # 36 characters PostgreSQL would read as several elements, a second dimension or NULL
        "0195c000-0000-7000-8000-00000000000,",
        "NULL,NULL,NULL,NULL,NULL,NULL,NULL  ",
        "{NULL,NULL},{NULL,NULL}             ",
        "NULL" + " " * 32,
        "0195c000-0000-7000-8000-00000000000ä",
    ],
)
def test_the_array_literal_takes_no_text_but_a_canonical_uuid(wrong: str) -> None:
    with pytest.raises(ValueError, match="canonical"):
        uuid_array([UUID(int=1), wrong])
