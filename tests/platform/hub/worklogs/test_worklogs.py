"""U-HUB-worklogs (ADR-906 section 9; work package WM-16b): the work logs of a task - logged, edited (a new log that
replaces one) and voided, never changed or deleted -, the remaining estimate a log or a void changes, the list, the
rights of every route, the bounds and every refusal. Every answer is checked against its contract by the test client;
every stored change is checked against its audit row (invariant 5)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.errors import HubError
from agent_hub.orgs import logs
from agent_hub.sessions.effects import Effects
from agent_hub.tasks.links import readable_task
from agent_hub.worklogs import store
from tests.platform.hub.orders import both_orders
from tests.platform.hub.support.conftest import Roots
from tests.platform.hub.support.test_support import release
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.watchers.support import execute, put, told, watch
from tests.platform.hub.whiteboards.support import Board
from tests.platform.hub.worklogs.support import (
    START,
    audits,
    capture,
    estimates,
    log,
    logged,
    new_id,
    spent,
    tick,
    void,
)

FREE = {"extensions": {"contract": False}}


def _refusal(response: Any) -> tuple[int, str, Any]:
    body = response.json()
    return response.status_code, body["error"], body.get("detail")


def _invalid(*pointers: str) -> tuple[int, str, Any]:
    return 400, "request_invalid", {"pointers": list(pointers)}


def test_a_log_is_stored_audited_and_counted(board: Board) -> None:
    """A person logs work on a task: the row holds who, from when and how long; the task's time spent is the sum of
    its live logs; the audit row names every stored value."""
    scene = board.scene
    writer = scene.writer
    task = capture(board, writer)
    answer = log(board, writer, task, 5400)
    worklog = answer["worklog"]
    assert worklog["user_id"] == writer.id
    assert worklog["created_by"] == writer.id
    assert (worklog["started_at"], worklog["seconds"]) == (START, 5400)
    assert (worklog["voided_at"], worklog["voided_by"], worklog["replaces_id"]) == (None, None, None)
    assert answer["time"] == {"original": None, "remaining": None, "spent": 5400}
    assert spent(board, task) == 5400
    assert audits(board, task, "task.worklog") == [
        (
            writer.id,
            {
                "worklog_id": worklog["worklog_id"],
                "user_id": writer.id,
                "started_at": START,
                "seconds": 5400,
                "remaining_before": None,
                "remaining_after": None,
            },
        )
    ]
    row = writer.browser.get(f"/v1/tasks/{task}").json()
    assert row["task"]["time"] == {"original": None, "remaining": None, "spent": 5400}
    # a log is no activity of the task: its last activity stays (ADR-906 section 9, the one rule of last activity)
    activity = board.rows("SELECT last_activity_at, created_at FROM hub.task WHERE id = %s", task)[0]
    assert activity[0] == activity[1]


def test_a_repetition_changes_nothing_and_another_log_under_its_id_is_a_conflict(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    worklog = new_id()
    first = log(board, scene.writer, task, 600, worklog_id=worklog)
    again = log(board, scene.writer, task, 600, worklog_id=worklog)
    assert again == first
    assert len(audits(board, task, "task.worklog")) == 1
    other = logged(scene.writer, task, 1200, worklog_id=worklog)
    assert _refusal(other) == (409, "id_conflict", None)
    # the same ID on another task of the workgroup is another log: a conflict as well
    second = capture(board, scene.writer)
    assert _refusal(logged(scene.writer, second, 600, worklog_id=worklog))[:2] == (409, "id_conflict")
    assert spent(board, task) == 600


@pytest.mark.parametrize(
    ("adjust", "remaining", "base", "expected"),
    [
        ("auto", None, (28800, None), 25200),  # from the original estimate while there is no remaining one
        ("auto", None, (28800, 1800), 0),  # not below zero
        ("auto", None, (None, None), None),  # nothing to lower
        ("auto", None, (None, 7200), 3600),
        ("set", 600, (28800, 7200), 600),
        ("set", 0, (None, None), 0),
        ("leave", None, (28800, 7200), 7200),
    ],
)
def test_the_remaining_estimate_follows_a_log(
    board: Board, adjust: str, remaining: int | None, base: tuple[int | None, int | None], expected: int | None
) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    execute(board, "UPDATE hub.task SET estimate_seconds = %s, remaining_seconds = %s WHERE id = %s", *base, task)
    body: dict[str, Any] = {"adjust": adjust}
    if remaining is not None:
        body["remaining_seconds"] = remaining
    history = "SELECT old_values -> 'remaining_seconds' FROM hub.row_history WHERE table_name = 'task'"
    history += " AND row_key ->> 'id' = %s ORDER BY changed_at"
    before = board.rows(history, task)
    answer = log(board, scene.writer, task, 3600, **body)
    assert answer["time"] == {"original": base[0], "remaining": expected, "spent": 3600}
    assert estimates(board, task) == (base[0], expected)
    detail = audits(board, task, "task.worklog")[0][1]
    assert (detail["remaining_before"], detail["remaining_after"]) == (base[1], expected)
    # an overwritten remaining estimate is kept in the history (E-66, invariant 5)
    added = board.rows(history, task)[len(before) :]
    assert added == ([] if expected == base[1] else [(base[1],)])


def test_an_edit_replaces_a_log_and_moves_the_remaining_estimate_by_the_difference(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    execute(board, "UPDATE hub.task SET estimate_seconds = 36000 WHERE id = %s", task)
    first = log(board, scene.writer, task, 7200)["worklog"]
    assert estimates(board, task) == (36000, 28800)
    edited = log(board, scene.writer, task, 3600, replaces_id=first["worklog_id"])
    assert edited["worklog"]["replaces_id"] == first["worklog_id"]
    # the shorter log gives the hour back to the remaining estimate; the replaced log counts nowhere
    assert edited["time"] == {"original": 36000, "remaining": 32400, "spent": 3600}
    listed = scene.writer.browser.get(f"/v1/tasks/{task}/worklogs").json()
    assert [row["worklog_id"] for row in listed["worklogs"]] == [edited["worklog"]["worklog_id"], first["worklog_id"]]
    voided = listed["worklogs"][1]
    assert (voided["voided_by"], voided["voided_at"]) == (scene.writer.id, edited["worklog"]["created_at"])
    detail = audits(board, task, "task.worklog")[1][1]
    assert detail["replaces_id"] == first["worklog_id"]
    assert detail["replaced_seconds"] == 7200
    assert (detail["remaining_before"], detail["remaining_after"]) == (28800, 32400)
    # a log is replaced once: neither a second edit nor a void reaches it again
    again = logged(scene.writer, task, 600, replaces_id=first["worklog_id"])
    assert _refusal(again) == (409, "conflict", {"reason": "voided"})
    gone = scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{first['worklog_id']}/void", json={})
    assert _refusal(gone) == (409, "conflict", {"reason": "voided"})


def test_an_edit_never_raises_the_remaining_estimate_beyond_the_bound(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    first = log(board, scene.writer, task, store.LOG_MAX, adjust="leave")["worklog"]
    execute(board, "UPDATE hub.task SET remaining_seconds = %s WHERE id = %s", store.ESTIMATE_MAX - 10, task)
    edited = log(board, scene.writer, task, store.LOG_MIN, replaces_id=first["worklog_id"])
    assert edited["time"]["remaining"] == store.ESTIMATE_MAX


def test_an_edit_names_a_log_of_this_task(board: Board) -> None:
    scene = board.scene
    task, other = capture(board, scene.writer), capture(board, scene.writer)
    foreign = log(board, scene.writer, other)["worklog"]["worklog_id"]
    for named in (foreign, new_id()):
        assert _refusal(logged(scene.writer, task, replaces_id=named)) == _invalid("/replaces_id")
    assert spent(board, task) == 0


def test_a_void_keeps_the_row_and_leaves_the_remaining_estimate_unless_named(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    execute(board, "UPDATE hub.task SET estimate_seconds = 7200 WHERE id = %s", task)
    first = log(board, scene.writer, task, 3600)["worklog"]
    second = log(board, scene.writer, task, 1800)["worklog"]
    answer = void(board, scene.writer, task, first["worklog_id"])
    assert answer["worklog"]["voided_by"] == scene.writer.id
    assert answer["time"] == {"original": 7200, "remaining": 1800, "spent": 1800}
    named = void(board, scene.writer, task, second["worklog_id"], remaining_seconds=7200)
    assert named["time"] == {"original": 7200, "remaining": 7200, "spent": 0}
    assert board.rows("SELECT count(*) FROM hub.work_log WHERE task_id = %s", task) == [(2,)]
    assert [detail for _actor, detail in audits(board, task, "task.worklog_void")] == [
        {
            "worklog_id": first["worklog_id"],
            "user_id": scene.writer.id,
            "seconds": 3600,
            "remaining_before": 1800,
            "remaining_after": 1800,
        },
        {
            "worklog_id": second["worklog_id"],
            "user_id": scene.writer.id,
            "seconds": 1800,
            "remaining_before": 1800,
            "remaining_after": 7200,
        },
    ]


def test_a_void_names_a_live_log_of_the_task_in_its_path(board: Board) -> None:
    scene = board.scene
    task, other = capture(board, scene.writer), capture(board, scene.writer)
    foreign = log(board, scene.writer, other)["worklog"]["worklog_id"]
    for named in (foreign, new_id(), "nope", "0" * 400):
        answer = scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{named}/void", json={}, **FREE)
        assert _refusal(answer)[:2] == (404, "not_found")
    worklog = log(board, scene.writer, task)["worklog"]["worklog_id"]
    void(board, scene.writer, task, worklog)
    again = scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={})
    assert _refusal(again) == (409, "conflict", {"reason": "voided"})
    assert len(audits(board, task, "task.worklog_void")) == 1


def test_the_list_is_newest_first_and_paged(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    made = [log(board, scene.writer, task, 60 * (index + 1))["worklog"]["worklog_id"] for index in range(5)]
    page = scene.reader.browser.get(f"/v1/tasks/{task}/worklogs", params={"limit": "2"}).json()
    seen = [row["worklog_id"] for row in page["worklogs"]]
    while page["next_before"] is not None:
        page = scene.reader.browser.get(
            f"/v1/tasks/{task}/worklogs", params={"limit": "2", "before": page["next_before"]}
        ).json()
        seen += [row["worklog_id"] for row in page["worklogs"]]
    assert seen == list(reversed(made))
    assert page["time"] == {"original": None, "remaining": None, "spent": 60 * 15}
    empty = capture(board, scene.writer)
    assert scene.reader.browser.get(f"/v1/tasks/{empty}/worklogs").json() == {
        "worklogs": [],
        "next_before": None,
        "total": 0,
        "time": {"original": None, "remaining": None, "spent": 0},
    }
    reads = board.rows("SELECT count(*) FROM hub.audit WHERE action = 'read.task.worklogs'")[0][0]
    assert reads >= 4


def test_the_list_comes_in_both_orders(board: Board) -> None:
    """LISTS-VIEWS-TIMES: the first log first with `sort=oldest`, also among logs of one moment."""
    scene = board.scene
    task = capture(board, scene.writer)
    same = sorted(logged(scene.writer, task).json()["worklog"]["worklog_id"] for _ in range(3))
    last = log(board, scene.writer, task)["worklog"]["worklog_id"]
    listed = both_orders(scene.reader.browser, f"/v1/tasks/{task}/worklogs", "worklogs")
    assert [row["worklog_id"] for row in listed] == [last, *same[::-1]]


def test_every_page_names_the_total_of_the_logs(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    """#2825: `total` counts what the pages list - live, replaced and voided logs of this task alone -, the same on
    every page, exactly up to `LOGS_TOTAL_MAX`; one more stands for every number above it."""
    scene = board.scene
    task, other = capture(board, scene.writer), capture(board, scene.writer)
    log(board, scene.writer, other)
    first = log(board, scene.writer, task)["worklog"]["worklog_id"]
    log(board, scene.writer, task, 600, replaces_id=first)
    void(board, scene.writer, task, log(board, scene.writer, task)["worklog"]["worklog_id"])

    def page(**params: str) -> dict[str, Any]:
        response = scene.reader.browser.get(f"/v1/tasks/{task}/worklogs", params=params)
        assert response.status_code == 200, response.text
        return dict(response.json())

    whole = page()
    assert (len(whole["worklogs"]), whole["total"]) == (3, 3)
    newest = page(limit="1")
    assert (len(newest["worklogs"]), newest["total"]) == (1, 3)
    assert page(limit="1", before=newest["next_before"])["total"] == 3
    monkeypatch.setattr(store, "LOGS_TOTAL_MAX", 3)
    assert page(limit="1")["total"] == 3
    monkeypatch.setattr(store, "LOGS_TOTAL_MAX", 1)
    assert page(limit="1")["total"] == 2  # more than one


def test_the_total_of_the_logs_reads_the_range_of_the_list(board: Board) -> None:
    """ADR-1191: the count reads the index range the list reads, in its order, never the table and without a sort."""
    task = capture(board, board.scene.writer)
    log(board, board.scene.writer, task)
    with board.scene.world.hub.pool.connection() as connection, connection.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            connection.execute(f"SET LOCAL {setting} = off")
        found = connection.execute("EXPLAIN " + store.LOGS_TOTAL, (task, store.LOGS_TOTAL_MAX + 1)).fetchall()
    plan = "\n".join(row[0] for row in found)
    assert "work_log_list" in plan, plan
    assert "Sort" not in plan, plan


_FAR = [
    b64u_encode(b'{"at":' + b"9" * digits + b',"id":"0190f000-0000-7000-8000-000000000701"}') for digits in (100, 400)
]
"""Cursors whose time is an integer no time holds: a short one, and one longer than any cursor the hub writes."""


@pytest.mark.parametrize(
    "params",
    [
        *({"limit": value} for value in ("", "0", "201", "x", "9" * 5000)),
        *({"before": value} for value in ("", "nope", "x" * 300, *_FAR)),
    ],
)
def test_the_list_refuses_a_bound_or_cursor_out_of_form(board: Board, params: dict[str, str]) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    answer = scene.reader.browser.get(f"/v1/tasks/{task}/worklogs", params=params, **FREE)
    assert answer.status_code == 400


@pytest.mark.parametrize(
    ("body", "pointer"),
    [
        ({"seconds": 59}, "/seconds"),
        ({"seconds": 0}, "/seconds"),
        ({"seconds": -60}, "/seconds"),
        ({"seconds": 604801}, "/seconds"),
        ({"seconds": 10**400}, "/seconds"),
        ({"seconds": 90.5}, "/seconds"),
        ({"seconds": True}, "/seconds"),
        ({"seconds": "3600"}, "/seconds"),
        ({"started_at": "2026-12-14"}, "/started_at"),
        ({"started_at": "2026-02-31T08:00:00.000Z"}, "/started_at"),
        ({"started_at": "1899-12-31T23:59:59.999Z"}, "/started_at"),
        ({"started_at": "3000-01-01T00:00:00.000Z"}, "/started_at"),
        ({"started_at": "x" * 5000}, "/started_at"),
        ({"adjust": "new"}, "/adjust"),
        ({"adjust": "set"}, "/remaining_seconds"),
        ({"remaining_seconds": 60}, "/remaining_seconds"),
        ({"adjust": "set", "remaining_seconds": -1}, "/remaining_seconds"),
        ({"adjust": "set", "remaining_seconds": 1000000000}, "/remaining_seconds"),
        ({"worklog_id": "nope"}, "/worklog_id"),
        ({"user_id": 7}, "/user_id"),
        ({"replaces_id": "0193"}, "/replaces_id"),
        ({"note": "fixed it"}, ""),
    ],
)
def test_a_log_out_of_form_is_refused_with_its_pointer(board: Board, body: dict[str, Any], pointer: str) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    payload = {"worklog_id": new_id(), "started_at": START, "seconds": 3600, **body}
    answer = scene.writer.browser.post(f"/v1/tasks/{task}/worklogs", json=payload, **FREE)
    status, error, detail = _refusal(answer)
    assert (status, error) == (400, "request_invalid")
    assert pointer in detail["pointers"]
    # nothing stored, nothing audited as stored (invariant 5)
    assert audits(board, task, "task.worklog") == []
    assert spent(board, task) == 0


def test_the_first_and_last_instants_and_lengths_are_taken(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    log(board, scene.writer, task, store.LOG_MIN, started_at="1900-01-01T00:00:00.000Z")
    log(board, scene.writer, task, store.LOG_MAX, started_at="2999-12-31T23:59:59.999Z")
    assert spent(board, task) == store.LOG_MIN + store.LOG_MAX


@pytest.mark.parametrize("body", [{"remaining_seconds": -1}, {"remaining_seconds": 10**12}, {"x": 1}])
def test_a_void_out_of_form_is_refused(board: Board, body: dict[str, Any]) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    worklog = log(board, scene.writer, task)["worklog"]["worklog_id"]
    answer = scene.writer.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json=body, **FREE)
    assert answer.status_code == 400
    assert board.rows("SELECT voided_at FROM hub.work_log WHERE id = %s", worklog) == [(None,)]


def test_the_bound_of_live_logs(board: Board, monkeypatch: pytest.MonkeyPatch) -> None:
    """At most `LIVE_MAX` live logs per task: one more is `413 quota_exceeded`; an edit adds none and a void makes
    room."""
    monkeypatch.setattr(store, "LIVE_MAX", 2)
    scene = board.scene
    task = capture(board, scene.writer)
    first = log(board, scene.writer, task)["worklog"]["worklog_id"]
    log(board, scene.writer, task)
    over = logged(scene.writer, task)
    assert _refusal(over) == (413, "quota_exceeded", {"quota": {"scope": "task", "limit": 2, "used": 2}})
    log(board, scene.writer, task, 600, replaces_id=first)
    edited = board.rows("SELECT id FROM hub.work_log WHERE replaces_id = %s", first)[0][0]
    void(board, scene.writer, task, str(edited))
    log(board, scene.writer, task)
    assert board.rows("SELECT count(*) FROM hub.work_log WHERE task_id = %s AND voided_at IS NULL", task) == [(2,)]


def _stored(board: Board, task: str) -> int:
    return int(board.rows("SELECT spent_seconds FROM hub.task WHERE id = %s", task)[0][0])


def test_the_task_row_keeps_the_sum_of_its_live_logs(board: Board, migrated_db: Any) -> None:
    """`task.spent_seconds` (the trigger `work_log_spent`, migration 20261222131500_task_spent_seconds) equals the sum
    of the task's live logs after every change a log may take - a log, an edit, a void, a log written straight into
    the table, a void of the owner, an update that changes nothing -, and a restore (`agent_hub.restoring`) adds
    nothing to the exported value. The row (`time.spent`) and the query field `time_spent` read that column."""
    scene = board.scene
    task, other = capture(board, scene.writer), capture(board, scene.writer)
    assert (_stored(board, task), spent(board, task)) == (0, 0)
    first = log(board, scene.writer, task, 1800)["worklog"]["worklog_id"]
    assert _stored(board, task) == spent(board, task) == 1800
    second = log(board, scene.writer, task, 600)["worklog"]["worklog_id"]
    log(board, scene.writer, task, 900, replaces_id=first)
    assert _stored(board, task) == spent(board, task) == 1500
    void(board, scene.writer, task, second)
    assert _stored(board, task) == spent(board, task) == 900
    now = scene.world.hub.clock()
    straight = new_id()
    insert = (
        "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by,"
        " voided_at, voided_by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    )
    execute(board, insert, straight, scene.org, task, scene.writer.id, now, 120, now, scene.writer.id, None, None)
    execute(
        board, insert, new_id(), scene.org, task, scene.writer.id, now, 240, now, scene.writer.id, now, scene.writer.id
    )
    assert _stored(board, task) == spent(board, task) == 1020
    execute(board, "UPDATE hub.work_log SET voided_at = NULL WHERE id = %s", straight)  # changes nothing
    assert _stored(board, task) == 1020
    with psycopg.connect(migrated_db.owner_url, autocommit=True) as owner:
        owner.execute(
            "UPDATE hub.work_log SET voided_at = %s, voided_by = %s WHERE id = %s", (now, scene.writer.id, straight)
        )
        assert _stored(board, task) == spent(board, task) == 900
        with owner.transaction():
            owner.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
            owner.execute(
                insert, (new_id(), scene.org, other, scene.writer.id, now, 300, now, scene.writer.id, None, None)
            )
        assert (_stored(board, other), spent(board, other)) == (0, 300)
    listed = scene.writer.browser.get(f"/v1/workgroups/{scene.wg}/tasks", params={"limit": "200"})
    assert {row["task_id"]: row["time"]["spent"] for row in listed.json()["tasks"]}[task] == 900


def test_the_bounds_are_one_value_everywhere(board: Board) -> None:
    """The database refuses what the route refuses: the CHECKs carry the same bounds as the store."""
    scene = board.scene
    task = capture(board, scene.writer)
    now = scene.world.hub.clock()
    for seconds in (store.LOG_MIN - 1, store.LOG_MAX + 1):
        with pytest.raises(psycopg.errors.CheckViolation):
            execute(
                board,
                "INSERT INTO hub.work_log (id, org_id, task_id, user_id, started_at, seconds, created_at, created_by)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                new_id(),
                scene.org,
                task,
                scene.writer.id,
                now,
                seconds,
                now,
                scene.writer.id,
            )
    for column in ("estimate_seconds", "remaining_seconds"):
        for value in (-1, store.ESTIMATE_MAX + 1):
            with pytest.raises(psycopg.errors.CheckViolation):
                execute(board, f"UPDATE hub.task SET {column} = %s WHERE id = %s", value, task)
        execute(board, f"UPDATE hub.task SET {column} = %s WHERE id = %s", store.ESTIMATE_MAX, task)


CHANGES = (
    "UPDATE hub.work_log SET seconds = 120 WHERE id = %s",
    "UPDATE hub.work_log SET started_at = started_at - interval '1 day' WHERE id = %s",
    "UPDATE hub.work_log SET user_id = task_id WHERE id = %s",
    "UPDATE hub.work_log SET task_id = user_id WHERE id = %s",
    "UPDATE hub.work_log SET org_id = user_id WHERE id = %s",
    "UPDATE hub.work_log SET created_by = task_id WHERE id = %s",
    "UPDATE hub.work_log SET created_at = created_at - interval '1 second' WHERE id = %s",
    "UPDATE hub.work_log SET replaces_id = %s WHERE id = %s",
)


def test_a_log_is_never_changed_or_deleted_by_any_writer(board: Board, migrated_db: Any) -> None:
    """The trigger `work_log_kept` holds for every writer, also for the owner of the schema, who holds every
    privilege: a log is only voided, once; the hub's writer may not delete at all."""
    scene = board.scene
    task = capture(board, scene.writer)
    worklog = log(board, scene.writer, task)["worklog"]["worklog_id"]
    other = log(board, scene.writer, task)["worklog"]["worklog_id"]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        execute(board, "DELETE FROM hub.work_log WHERE id = %s", worklog)
    with psycopg.connect(migrated_db.owner_url, autocommit=True) as owner:
        for statement in CHANGES:
            params = (other, worklog) if statement.count("%s") == 2 else (worklog,)
            with pytest.raises(psycopg.errors.RaiseException, match="never changed"):
                owner.execute(statement, params)
        with pytest.raises(psycopg.errors.RaiseException, match="never deleted"):
            owner.execute("DELETE FROM hub.work_log WHERE id = %s", (worklog,))
        void(board, scene.writer, task, worklog)
        with pytest.raises(psycopg.errors.RaiseException, match="never changed"):
            owner.execute("UPDATE hub.work_log SET voided_by = created_by WHERE id = %s", (worklog,))
        # the one change: the void, once, both columns together
        with pytest.raises(psycopg.errors.CheckViolation):
            owner.execute("UPDATE hub.work_log SET voided_at = created_at WHERE id = %s", (other,))
        with pytest.raises(psycopg.errors.CheckViolation):
            owner.execute(
                "UPDATE hub.work_log SET voided_at = created_at - interval '1 day', voided_by = user_id WHERE id = %s",
                (other,),
            )
    assert board.rows("SELECT seconds FROM hub.work_log WHERE id = %s", worklog) == [(3600,)]


# ------------------------------------------------------------------------------------------------ rights


def test_a_reader_lists_and_may_not_write(board: Board) -> None:
    scene = board.scene
    task = capture(board, scene.writer)
    assert scene.reader.browser.get(f"/v1/tasks/{task}/worklogs").status_code == 200
    assert _refusal(logged(scene.reader, task))[:2] == (403, "forbidden")
    worklog = log(board, scene.writer, task)["worklog"]["worklog_id"]
    answer = scene.reader.browser.post(f"/v1/tasks/{task}/worklogs/{worklog}/void", json={})
    assert _refusal(answer)[:2] == (403, "forbidden")


def test_a_task_the_caller_cannot_read_is_unknown(board: Board) -> None:
    """Another organization, a workgroup without access and an unknown task are answered alike (invariant 2)."""
    scene = board.scene
    task = capture(board, scene.writer)
    worklog = log(board, scene.writer, task)["worklog"]["worklog_id"]
    unknown = new_id()
    for actor, target in ((scene.stranger, task), (scene.writer, unknown)):
        answers = [
            actor.browser.get(f"/v1/tasks/{target}/worklogs", **FREE),
            logged(actor, target),
            actor.browser.post(f"/v1/tasks/{target}/worklogs/{worklog}/void", json={}, **FREE),
        ]
        assert [_refusal(answer)[:2] for answer in answers] == [(404, "not_found")] * 3
    for path in ("nope", "0" * 400):
        assert scene.writer.browser.get(f"/v1/tasks/{path}/worklogs", **FREE).status_code == 404


def test_work_of_another_person_is_an_admins(board: Board) -> None:
    """A writer logs, edits and voids their own work; an admin of the organization also another person's."""
    scene = board.scene
    writer, admin = scene.writer, scene.admin
    task = capture(board, writer)
    # a writer may not log for another person, nor touch another person's log
    assert _refusal(logged(writer, task, user_id=admin.id))[:2] == (403, "forbidden")
    owned = log(board, admin, task, 600)["worklog"]["worklog_id"]
    assert _refusal(logged(writer, task, replaces_id=owned))[:2] == (403, "forbidden")
    answer = writer.browser.post(f"/v1/tasks/{task}/worklogs/{owned}/void", json={})
    assert _refusal(answer)[:2] == (403, "forbidden")
    # the admin logs for the writer, edits and voids the writer's work
    theirs = log(board, admin, task, 1200, user_id=writer.id)["worklog"]
    assert (theirs["user_id"], theirs["created_by"]) == (writer.id, admin.id)
    # an edit that names no person keeps the person of the replaced log: the admin's correction stays the writer's work
    kept = log(board, admin, task, 1000, replaces_id=theirs["worklog_id"])["worklog"]
    assert (kept["user_id"], kept["created_by"]) == (writer.id, admin.id)
    edited = log(board, admin, task, 900, replaces_id=kept["worklog_id"], user_id=writer.id)["worklog"]
    void(board, admin, task, edited["worklog_id"])
    # the writer's own edit of the writer's log keeps the writer as well
    own = log(board, writer, task, 300)["worklog"]["worklog_id"]
    assert log(board, writer, task, 360, replaces_id=own)["worklog"]["user_id"] == writer.id
    # a person named for a log is a member who reads the workgroup: a reader may be logged for, a stranger not
    log(board, admin, task, 60, user_id=scene.reader.id)
    stranger = logged(admin, task, user_id=scene.stranger.id)
    assert _refusal(stranger) == _invalid("/user_id")
    assert spent(board, task) == 600 + 360 + 60


def test_a_support_person_logs_no_work(board: Board) -> None:
    """Nothing of work management is released to support (invariant 16): a support person with a write release reads
    the logs and logs none."""
    for cache in (logs.ORG_LOGS, logs.PLATFORM_LOGS):
        cache.clear()
    scene = board.scene
    person = scene.world.user()
    Roots(scene.world.hub).support(person)
    release(Desk(scene), scene.admin, "write", [person])
    task = capture(board, scene.writer)
    assert person.browser.get(f"/v1/tasks/{task}/worklogs").status_code == 200
    assert _refusal(logged(person, task))[:2] == (403, "forbidden")
    assert spent(board, task) == 0


def test_the_store_refuses_a_caller_who_is_no_member_of_the_workgroup(board: Board) -> None:
    """Whoever reaches the store with the right to write a task but without membership of its workgroup - a right a
    support release or a later path could give - logs nothing for themselves (`403 forbidden`, invariant 16)."""
    scene = board.scene
    task = capture(board, scene.writer)
    entry = store.Entry(id=UUID(new_id()), user_id=UUID(scene.stranger.id), started_at=store.started(START), seconds=60)
    with scene.world.hub.pool.connection() as connection, connection.transaction():
        row = readable_task(connection, UUID(scene.writer.id), UUID(task))
        with pytest.raises(HubError) as refused:
            store.log_work(
                connection,
                scene.world.hub.config.features,
                row,
                UUID(scene.stranger.id),
                entry,
                now=scene.world.hub.clock(),
                effects=Effects(),
            )
    assert refused.value.code == "forbidden"
    assert spent(board, task) == 0


# ------------------------------------------------------------------------------------------------ watchers


def test_the_watchers_hear_of_a_log_a_void_and_an_estimate(board: Board) -> None:
    """A log, an edit and a void tell the task's watchers `task.changed` (fields `worklogs`, and `remaining_seconds`
    when the remaining estimate changed); the acting person is not told of their own change."""
    scene = board.scene
    writer, reader = scene.writer, scene.reader
    task = capture(board, writer)
    watch(reader, task)
    log(board, writer, task, 600)
    assert told(board, reader, task) == [("task.changed", {"by": writer.id, "fields": ["worklogs"]})]
    board.scene.reader.browser.post("/v1/notifications/read", json={"all": True})
    put(board, writer, task, estimate_seconds=3600)
    worklog = log(board, writer, task, 600)["worklog"]["worklog_id"]
    board.scene.reader.browser.post("/v1/notifications/read", json={"all": True})
    tick(board)
    void(board, writer, task, worklog, remaining_seconds=0)
    changed = [detail for kind, detail in told(board, reader, task) if kind == "task.changed"]
    assert changed[-1] == {"by": writer.id, "fields": ["worklogs", "remaining_seconds"]}
    assert told(board, writer, task) == []
