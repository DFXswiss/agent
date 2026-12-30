"""U-HUB-attention (open steps, ADR-2911): `GET /v1/me/open-steps` lists every task that waits for the caller across all
their organizations - the most urgent first, within an urgency the longest waiting first -, page by page without a gap
or a repetition, only of workgroups they read now, and nothing that waits for somebody else or is closed; and it finds
them by their index beside many other records, within the maximum in every single run (ADR-1191; marked `timing`)."""

from __future__ import annotations

import time
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.attention import steps
from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.quiet import quiet

PATH = "/v1/me/open-steps"
ASSIGNED = ("needs_decision", "assigned")
NOT_CONTRACT = {"contract": False}


def _step(
    situation: Situation,
    person: str,
    minutes: int,
    urgency: str = "normal",
    *,
    wg: str | None = None,
    org: str | None = None,
    kind: tuple[str, str] = ASSIGNED,
) -> str:
    """A task of the writer that waits for `person` since `minutes` ago."""
    desk, owner = situation.desk, situation.scene.writer.id
    task = situation.insert_task(wg or desk.wg, owner, state="idle", org=org)
    desk.execute("UPDATE hub.task SET urgency = %s WHERE id = %s", urgency, task)
    since = situation.hub.clock() - timedelta(minutes=minutes)
    situation.insert_record(task, wg or desk.wg, owner, kind, since, org=org)
    desk.execute("UPDATE hub.task_attention SET ref_kind = 'user', ref_id = %s WHERE task_id = %s", person, task)
    return task


def _page(actor: Actor, **params: str) -> tuple[list[str], str | None]:
    response = actor.browser.get(PATH, params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    for item in body["items"]:
        assert item["task"]["task_id"] == item["attention"]["task_id"]
        assert (item["attention"]["category"], item["attention"]["reason"]) == ASSIGNED
    return [item["task"]["task_id"] for item in body["items"]], body["next_before"]


def test_the_most_urgent_and_longest_waiting_step_comes_first(situation: Situation) -> None:
    writer = situation.scene.writer
    low = _step(situation, writer.id, 90, "low")
    young = _step(situation, writer.id, 5)
    old = _step(situation, writer.id, 60)
    high = _step(situation, writer.id, 1, "high")
    urgent = _step(situation, writer.id, 2, "urgent")
    first = _step(situation, writer.id, 3, "urgent")
    order = [first, urgent, high, old, young, low]
    assert _page(writer) == (order, None)
    # every page size gives the same list, each step once
    for size in range(1, len(order) + 1):
        seen: list[str] = []
        items, cursor = _page(writer, limit=str(size))
        while cursor is not None:
            assert len(items) == size
            seen += items
            items, cursor = _page(writer, limit=str(size), before=cursor)
        assert seen + items == order


def test_steps_of_the_same_moment_are_paged_without_a_gap(situation: Situation) -> None:
    writer = situation.scene.writer
    order = sorted(_step(situation, writer.id, 5) for _ in range(5))
    items, cursor = _page(writer, limit="2")
    assert (items, cursor is not None) == (order[:2], True)
    assert _page(writer, limit="100", before=str(cursor)) == (order[2:], None)


def test_every_page_names_the_number_of_all_steps(situation: Situation) -> None:
    """The start page reads the first steps and links to all of them with their number (06-web.md section 12.3c, C3)."""
    writer = situation.scene.writer

    def read(**params: str) -> dict[str, Any]:
        response = writer.browser.get(PATH, params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    assert (read()["items"], read()["total"]) == ([], 0)
    order = [_step(situation, writer.id, minutes) for minutes in (9, 7, 5)]
    _step(situation, situation.scene.reader.id, 8)
    first = read(limit="2")
    assert ([item["task"]["task_id"] for item in first["items"]], first["total"]) == (order[:2], 3)
    second = read(limit="2", before=first["next_before"])
    assert ([item["task"]["task_id"] for item in second["items"]], second["total"]) == (order[2:], 3)
    # the last step ended while the reader was on the first page: an empty page keeps the number
    situation.desk.execute("DELETE FROM hub.task_attention WHERE task_id = %s", order[2])
    assert read(limit="2", before=first["next_before"]) == {"items": [], "next_before": None, "total": 2}


def test_only_the_steps_that_wait_for_the_caller_in_a_workgroup_they_read(situation: Situation) -> None:
    """Across organizations; not another person's step, not another situation that names the caller, not a workgroup or
    an organization the caller left."""
    scene, writer = situation.scene, situation.scene.writer
    newer = scene.world.private_org(writer)
    own = _step(situation, writer.id, 5)
    elsewhere = _step(situation, writer.id, 9, wg=newer.default_wg, org=newer.id)
    others = _step(situation, scene.reader.id, 7)
    _step(situation, writer.id, 8, kind=("done", "unstarted"))
    assert _page(writer) == ([elsewhere, own], None)
    assert _page(scene.reader) == ([others], None)
    assert _page(scene.world.user()) == ([], None)
    situation.desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        newer.id,
        writer.id,
    )
    assert _page(writer) == ([own], None)
    situation.desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = 0 WHERE wg_id = %s AND user_id = %s", situation.desk.wg, writer.id
    )
    assert _page(writer) == ([], None)


def test_the_rights_and_the_rows_of_a_page_are_read_in_one_statement(
    situation: Situation, hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """Under READ COMMITTED every statement sees its own state: a second one for the rows could answer what was written
    after the caller lost the right the first one checked."""
    writer = situation.scene.writer
    order = [_step(situation, writer.id, 9), _step(situation, writer.id, 5)]
    statements: list[str] = []

    class Counting:
        def __init__(self, connection: psycopg.Connection[Any]) -> None:
            self.connection = connection

        def execute(self, query: str, params: Any = None) -> Any:
            statements.append(query)
            return self.connection.execute(query, params)

    with hub_pool.connection() as connection:
        counting: Any = Counting(connection)
        first = steps.list_steps(counting, UUID(writer.id), before=None, limit=1)
        assert len(statements) == 1
        second = steps.list_steps(counting, UUID(writer.id), before=first["next_before"], limit=1)
        assert len(statements) == 2
    assert [item["task"]["task_id"] for item in first["items"] + second["items"]] == order
    assert second["next_before"] is None


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"limit": "0"}, "/limit"),
        ({"limit": "101"}, "/limit"),
        ({"limit": "x"}, "/limit"),
        ({"before": "x"}, "/before"),
        ({"before": "A" * 5000}, "/before"),
        ({"before": b64u_encode(canonical({"at": 0, "id": new_id()}))}, "/before"),
        ({"before": b64u_encode(canonical({"at": 0, "id": new_id(), "rank": 5}))}, "/before"),
        ({"before": b64u_encode(canonical({"at": 0, "id": new_id(), "rank": 0}))}, "/before"),
        ({"before": b64u_encode(canonical({"at": 0, "id": new_id(), "more": 1, "rank": 1}))}, "/before"),
        ({"before": b64u_encode(canonical([1]))}, "/before"),
    ],
)
def test_a_malformed_query_is_refused(situation: Situation, params: dict[str, str], pointer: str) -> None:
    response = situation.scene.writer.browser.get(PATH, params=params, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": [pointer]}}


# ------------------------------------------------------------------------------------------------- many records

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
STEPS, OTHERS = 250, 10_000
"""The open steps of the person, more than two pages of 100, and the records of the same workgroup that wait for nobody
or for somebody else, in the test of every run."""
MANY_STEPS, MANY_OTHERS = 2_000, 200_000
"""The same for the measurement marked `timing`: far more steps than one person has."""
_V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, urgency, created_at, state_at, last_activity_at,"
    f" number, status_at, rank) SELECT {_V7}, %(org)s, %(wg)s, %(owner)s, 'idle',"
    " (ARRAY['urgent', 'high', 'normal', 'low'])[1 + n %% 4], %(now)s, %(now)s, %(now)s, n, %(now)s, 'a'"
    " FROM generate_series(1, %(rows)s) AS n"
)
_RECORDS = (
    "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, ref_kind, ref_id, since, seq,"
    " subagents_total, subagents_active, updated_at) SELECT t.id, t.org_id, t.wg_id, t.owner_id,"
    " CASE WHEN t.number %% 3 = 0 OR t.number <= %(steps)s THEN 'needs_decision' ELSE 'done' END,"
    " CASE WHEN t.number %% 3 = 0 OR t.number <= %(steps)s THEN 'assigned' ELSE 'idle' END,"
    " CASE WHEN t.number %% 3 = 0 OR t.number <= %(steps)s THEN 'user' END,"
    " CASE WHEN t.number <= %(steps)s THEN %(owner)s::uuid WHEN t.number %% 3 = 0 THEN %(other)s::uuid END,"
    " %(now)s - make_interval(secs => t.number), 1, 0, 0, %(now)s FROM hub.task t WHERE t.org_id = %(org)s"
)


def _v7() -> UUID:
    raw = bytearray(uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return UUID(bytes=bytes(raw))


def _person(migrated_db: HubDatabase, count: int, others: int) -> UUID:
    """A person with `count` open steps beside `others` other records (written without triggers, as
    `test_inputs_timing.py` writes its rows)."""
    org, wg, owner, other = _v7(), _v7(), _v7(), _v7()
    values: dict[str, Any] = {
        "org": org,
        "wg": wg,
        "owner": owner,
        "other": other,
        "now": FIXED_NOW,
        "rows": count + others,
        "steps": count,
    }
    with statement_budget.fixture_setup("person"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, '')",
            (org, wg, owner, FIXED_NOW),
        )
        admin.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (wg, org))
        admin.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
            " VALUES (%s, %s, 'user', 'member', 0)",
            (org, owner),
        )
        admin.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", (wg, owner)
        )
        admin.execute(_TASKS, values)
        admin.execute(_RECORDS, values)
    return owner


SEEDED = ("hub.task", "hub.task_attention", "hub.org_member", "hub.wg_access")
"""The tables `_person` fills whose statistics the plan of a page rests on."""


@pytest.fixture
def person(migrated_db: HubDatabase) -> UUID:
    """The person of the test of every run: fresh statistics for the plan, and no wait for autovacuum, whose deadline
    (`tests/platform/hub/quiet.py`) serves a measurement alone."""
    owner = _person(migrated_db, STEPS, OTHERS)
    with migrated_db.admin() as admin:
        admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {', '.join(SEEDED)}")
    return owner


@pytest.fixture
def busy_person(migrated_db: HubDatabase) -> UUID:
    owner = _person(migrated_db, MANY_STEPS, MANY_OTHERS)
    quiet(migrated_db, *SEEDED)
    return owner


def _found_by_the_index(connection: psycopg.Connection[Any], person: UUID) -> None:
    """The steps are read from the person's range of `task_attention_step`: a walk of the whole index would name it
    too."""
    lines = [
        str(row[0])
        for row in connection.execute(
            f"EXPLAIN (ANALYZE) {steps.page_query(after=False)}", {"user": person, "limit": 101}
        ).fetchall()
    ]
    plan = "\n".join(lines)
    ranges = [lines[place + 1] for place, line in enumerate(lines[:-1]) if "task_attention_step" in line]
    assert ranges, plan
    assert all("Index Cond: (ref_id = " in line for line in ranges), plan
    assert "Seq Scan on task_attention" not in plan, plan


def test_every_page_of_many_steps_is_found_by_the_index_without_a_repetition(
    hub_pool: ConnectionPool[psycopg.Connection[Any]], person: UUID
) -> None:
    with hub_pool.connection() as connection:
        connection.autocommit = True
        _found_by_the_index(connection, person)
        seen: list[str] = []
        cursor = None
        while True:
            page = steps.list_steps(connection, person, before=cursor, limit=100)
            seen += [item["task"]["task_id"] for item in page["items"]]
            cursor = page["next_before"]
            if cursor is None:
                break
    assert (len(seen), len(set(seen))) == (STEPS, STEPS)


@pytest.mark.timing
def test_every_page_of_many_steps_answers_within_the_bound(
    hub_pool: ConnectionPool[psycopg.Connection[Any]], busy_person: UUID
) -> None:
    with hub_pool.connection() as connection:
        connection.autocommit = True
        _found_by_the_index(connection, busy_person)
        slowest, seen, cursor = 0.0, [], None
        while True:
            read = partial(steps.list_steps, connection, busy_person, before=cursor, limit=100)
            for _ in range(TRIES):
                started = time.perf_counter()
                page = read()
                slowest = max(slowest, time.perf_counter() - started)
            seen += [item["task"]["task_id"] for item in page["items"]]
            cursor = page["next_before"]
            if cursor is None:
                break
    print(f"ADR-1191 list_steps, the slowest of {TRIES} runs of each page: {slowest * 1000:.2f} ms")
    assert (len(seen), len(set(seen))) == (MANY_STEPS, MANY_STEPS)
    assert slowest < BOUND
