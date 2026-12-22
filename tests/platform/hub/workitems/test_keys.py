"""U-HUB-workitems (ADR-906 section 2; work package WM-03): the keys of a topic - the start with the adoption of an
existing number list, the numbering of every task that enters the topic for every writer, the end of a key that keeps
resolving, the resolution of a key for its readers only, and a start racing inserts and moves."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_hub.workitems import routes, store
from agent_platform import taskkeys
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import (
    audited,
    capture,
    fields,
    followed,
    keys,
    refusal,
    resolve,
    row,
    second_wg,
    start,
    task_of,
    topic,
)


def _in_topic(desk: Desk, subject: str, wg: str | None = None) -> str:
    task = capture(desk, wg=wg)
    assert fields(desk, task, {"topic_id": subject}).status_code == 200
    return task


def test_a_topic_without_keys_numbers_nothing(desk: Desk) -> None:
    subject = topic(desk)
    task = _in_topic(desk, subject)
    assert keys(desk, task) == []
    assert row(desk, task)["task"]["key"] is None
    assert refusal(resolve(desk, subject, 1))[:2] == (404, "not_found")
    work = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work").json()["topic"]
    assert work["keys"] is None


def test_the_start_numbers_every_task_by_creation_and_adopts_a_list(desk: Desk) -> None:
    subject = topic(desk)
    tasks = [_in_topic(desk, subject) for _ in range(4)]
    answer = start(desk, subject, [{"task_id": tasks[2], "number": 12}, {"task_id": tasks[0], "number": 7}])
    assert answer.status_code == 200, answer.text
    assert answer.json()["keys"] == {
        "topic_id": subject,
        "started_by": desk.scene.admin.id,
        "started_at": answer.json()["keys"]["started_at"],
        "adopted": 2,
    }
    # the named ones keep their numbers, the others follow from the highest named number by creation
    assert [keys(desk, task) for task in tasks] == [
        [(subject, 7, True)],
        [(subject, 13, True)],
        [(subject, 12, True)],
        [(subject, 14, True)],
    ]
    assert row(desk, tasks[1])["task"]["key"] == {"topic_id": subject, "number": 13}
    # every task that enters the topic from now on gets the next number
    later = _in_topic(desk, subject)
    assert keys(desk, later) == [(subject, 15, True)]
    assert [entry[3] for entry in audited(desk, "topic.keys_start")] == [{"adopted": 2, "numbered": 2}]
    work = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/work").json()["topic"]
    assert work["keys"]["adopted"] == 2
    # once per topic
    assert refusal(start(desk, subject)) == (409, "conflict", {"reason": "started"})


def test_a_start_without_tasks_and_a_list_out_of_form(desk: Desk) -> None:
    subject, other = topic(desk), topic(desk)
    elsewhere = _in_topic(desk, other)
    mine = _in_topic(desk, subject)
    for items, pointer in (
        ([{"task_id": elsewhere, "number": 1}], "/items/0/task_id"),
        ([{"task_id": new_id(), "number": 1}], "/items/0/task_id"),
        ([{"task_id": mine, "number": 1}, {"task_id": mine, "number": 2}], "/items/1/task_id"),
    ):
        assert refusal(start(desk, subject, items)) == (400, "request_invalid", {"pointers": [pointer]}), items
    assert keys(desk, mine) == []
    empty = topic(desk)
    assert start(desk, empty).status_code == 200
    assert keys(desk, _in_topic(desk, empty)) == [(empty, 1, True)]
    # only an admin starts; an unknown topic is not found
    assert refusal(start(desk, subject, actor=desk.scene.writer))[:2] == (403, "forbidden")
    assert refusal(start(desk, new_id()))[:2] == (404, "not_found")


def test_a_named_task_the_admin_cannot_read_is_no_task(desk: Desk) -> None:
    subject = topic(desk)
    hidden_wg = second_wg(desk, desk.scene.writer)
    hidden = _in_topic(desk, subject, wg=hidden_wg)
    desk.execute(
        "UPDATE hub.wg_access SET revoked_seq = 1 WHERE wg_id = %s AND user_id = %s", hidden_wg, desk.scene.admin.id
    )
    refused = start(desk, subject, [{"task_id": hidden, "number": 3}])
    assert refusal(refused) == (400, "request_invalid", {"pointers": ["/items/0/task_id"]})
    # the start itself numbers every task of the topic, in every workgroup
    assert start(desk, subject).status_code == 200
    assert keys(desk, hidden) == [(subject, 1, True)]


def test_a_moved_task_keeps_its_former_key_resolving(desk: Desk) -> None:
    first, second = topic(desk), topic(desk)
    assert start(desk, first).status_code == 200
    assert start(desk, second).status_code == 200
    task = _in_topic(desk, first)
    assert resolve(desk, first, 1).json() == {"task_id": task, "current": True}
    assert fields(desk, task, {"topic_id": second}).status_code == 200
    assert keys(desk, task) == [(first, 1, False), (second, 1, True)]
    assert resolve(desk, first, 1).json() == {"task_id": task, "current": False}
    # back again it gets a new number; no number is given twice
    assert fields(desk, task, {"topic_id": first}).status_code == 200
    assert keys(desk, task)[-1] == (first, 2, True)
    other = _in_topic(desk, first)
    assert keys(desk, other) == [(first, 3, True)]
    # without a topic it holds no current key
    assert fields(desk, task, {"topic_id": None}).status_code == 200
    assert row(desk, task)["task"]["key"] is None
    # a key of a task the caller cannot read is answered like a key that names nothing
    hidden_wg = second_wg(desk, desk.scene.writer)
    hidden = _in_topic(desk, first, wg=hidden_wg)
    number = keys(desk, hidden)[0][1]
    assert refusal(resolve(desk, first, number))[:2] == (404, "not_found")
    assert resolve(desk, first, number, desk.scene.writer).json()["task_id"] == hidden
    for text in ("0", "01", "-1", "x", "1000000000", "9007199254740992", "9" * 4400, "1" + "0" * 5000):
        assert refusal(resolve(desk, first, text))[:2] == (404, "not_found"), text[:20]


# ------------------------------------------------------------------------------------------- the highest key number

MAX = 999_999_999
EXHAUSTED = (409, "conflict", {"reason": "keys_exhausted"})


def test_one_highest_key_number_for_every_writer() -> None:
    """The route, the store, the agent tool, the contracts and the migration's CHECKs and trigger hold one value."""
    root = Path(__file__).resolve().parents[4]
    common = json.loads((root / "contracts/common.json").read_text())["$defs"]["task_key_number"]
    migration = (root / "src/agent_hub/db/migrations/20261212172315_issue_types.sql").read_text()
    assert {store.KEY_NUMBER_MAX, routes.NUMBER_MAX, taskkeys.NUMBER_MAX, common["maximum"]} == {MAX}
    assert re.findall(r"number BETWEEN 1 AND (\d+)", migration) == [str(MAX)]
    assert re.findall(r"last BETWEEN 0 AND (\d+)", migration) == [str(MAX)]
    assert re.findall(r"last < (\d+)", migration) == [str(MAX)]


def test_a_start_never_numbers_beyond_the_highest_key_number(desk: Desk) -> None:
    """The reviewer's reproduction: four tasks, the highest number adopted for one of them - before, the others were
    numbered beyond 2^53 - 1 and the topic's keys broke for good; now the start is refused and nothing is written."""
    subject = topic(desk)
    tasks = [_in_topic(desk, subject) for _ in range(4)]
    body = {"items": [{"task_id": tasks[0], "number": 9007199254740991}, {"task_id": tasks[2], "number": 5}]}
    beyond = desk.scene.admin.browser.post(
        f"/v1/orgs/{desk.org}/topics/{subject}/keys/start", json=body, extensions={"contract": False}
    )
    assert refusal(beyond)[:2] == (400, "request_invalid")
    # the highest number itself, with two other tasks still to number after it: no room
    full = start(desk, subject, [{"task_id": tasks[0], "number": MAX}, {"task_id": tasks[2], "number": 5}])
    assert refusal(full) == EXHAUSTED
    assert desk.rows("SELECT count(*) FROM hub.task_key WHERE topic_id = %s", subject) == [(0,)]
    assert desk.rows("SELECT count(*) FROM hub.topic_key_counter WHERE topic_id = %s", subject) == [(0,)]
    # exactly enough room: the three other tasks get the three highest numbers, and the topic is then full
    fits = start(desk, subject, [{"task_id": tasks[0], "number": MAX - 3}])
    assert fits.status_code == 200, fits.text
    assert [keys(desk, task) for task in tasks] == [[(subject, MAX - offset, True)] for offset in (3, 2, 1, 0)]
    assert desk.rows("SELECT last FROM hub.topic_key_counter WHERE topic_id = %s", subject) == [(MAX,)]
    for offset, task in zip((3, 2, 1, 0), tasks, strict=True):
        assert resolve(desk, subject, MAX - offset).json() == {"task_id": task, "current": True}
    assert [entry[3] for entry in audited(desk, "topic.keys_start")] == [{"adopted": 1, "numbered": 3}]


def test_a_full_topic_takes_no_further_task_and_says_so(desk: Desk) -> None:
    """A topic whose counter reached the highest number: a move, a create with the topic and a sub-task that follows
    its parent are `409 conflict`, `keys_exhausted` - never a failure, never a task without a key, never a number beyond
    it; the previous hub code's write is refused by the trigger as well. Its tasks keep their keys."""
    subject = topic(desk)
    inside = _in_topic(desk, subject)
    assert start(desk, subject).status_code == 200
    desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", MAX - 1, subject)
    last = _in_topic(desk, subject)  # the highest number is still free
    assert keys(desk, last) == [(subject, MAX, True)]
    assert refusal(fields(desk, capture(desk), {"topic_id": subject})) == EXHAUSTED
    task, by = new_id(), desk.scene.writer
    events = [desk.scene.wg_event(by, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
    created = by.browser.post(
        "/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events, "topic_id": subject}
    )
    assert refusal(created) == EXHAUSTED
    assert desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]
    story = task_of(desk, "story", task_of(desk, "epic"))
    sub = task_of(desk, "subtask", story)
    assert refusal(fields(desk, story, {"topic_id": subject})) == EXHAUSTED
    assert keys(desk, sub) == []
    loner = capture(desk)
    with pytest.raises(psycopg.errors.CheckViolation) as refused:
        desk.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", subject, loner)
    assert refused.value.diag.constraint_name == "task_key_exhausted"
    assert desk.rows("SELECT max(number) FROM hub.task_key WHERE topic_id = %s", subject) == [(MAX,)]
    assert keys(desk, inside) == [(subject, 1, True)]
    # the CHECKs carry the bound for every writer
    with pytest.raises(psycopg.errors.CheckViolation):
        desk.execute("UPDATE hub.topic_key_counter SET last = %s WHERE topic_id = %s", MAX + 1, subject)
    with pytest.raises(psycopg.errors.CheckViolation) as beyond:
        desk.execute(
            "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at) VALUES (%s, %s, %s, %s, now())",
            new_id(),
            MAX + 1,
            loner,
            desk.org,
        )
    assert beyond.value.diag.constraint_name == "task_key_number_check"


def test_the_previous_hub_code_moving_a_task_is_numbered(desk: Desk) -> None:
    subject = topic(desk)
    assert start(desk, subject).status_code == 200
    task = capture(desk)
    desk.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", subject, task)
    assert keys(desk, task) == [(subject, 1, True)]
    # a sub-task follows its story into the topic (the job, after the request) and is numbered there as well
    epic = task_of(desk, "epic")
    story = task_of(desk, "story", epic)
    sub = task_of(desk, "subtask", story)
    assert fields(desk, story, {"topic_id": subject}).status_code == 200
    assert followed(desk) == 1
    assert [entry[1] for entry in keys(desk, story) + keys(desk, sub)] == [2, 3]


def test_a_start_racing_inserts_and_moves_leaves_no_task_without_a_key(desk: Desk) -> None:
    """Real concurrency: writers insert tasks into the topic and move tasks into it while the admin starts its keys;
    afterwards every task of the topic holds exactly one open key and no number is given twice."""
    subject = topic(desk)
    waiting = [capture(desk) for _ in range(12)]
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def moving(part: list[str]) -> None:
        try:
            barrier.wait()
            for task in part:
                assert fields(desk, task, {"topic_id": subject}).status_code == 200
        except BaseException as error:
            errors.append(error)

    def starting() -> None:
        try:
            barrier.wait()
            assert start(desk, subject).status_code == 200
        except BaseException as error:
            errors.append(error)

    def direct() -> None:
        try:
            barrier.wait()
            for task in waiting[8:]:
                # the previous hub code's write: one statement per task, each its own transaction
                with desk.hub.pool.connection() as connection:
                    connection.execute("UPDATE hub.task SET topic_id = %s WHERE id = %s", (subject, task))
        except BaseException as error:
            errors.append(error)

    threads = [
        threading.Thread(target=moving, args=(waiting[:4],)),
        threading.Thread(target=moving, args=(waiting[4:8],)),
        threading.Thread(target=starting),
        threading.Thread(target=direct),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    held = desk.rows(
        "SELECT t.id, count(k.number) FILTER (WHERE k.ended_at IS NULL) FROM hub.task t"
        " LEFT JOIN hub.task_key k ON k.task_id = t.id WHERE t.topic_id = %s GROUP BY t.id",
        subject,
    )
    assert len(held) == 12
    assert all(count == 1 for _task, count in held)
    numbers = [number for (number,) in desk.rows("SELECT number FROM hub.task_key WHERE topic_id = %s", subject)]
    assert sorted(numbers) == list(range(1, 13))


def test_concurrent_entries_never_share_a_number(desk: Desk) -> None:
    subject = topic(desk)
    assert start(desk, subject).status_code == 200
    errors: list[Any] = []
    barrier = threading.Barrier(6)

    def entering() -> None:
        try:
            barrier.wait()
            for _ in range(3):
                _in_topic(desk, subject)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=entering) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    numbers = sorted(number for (number,) in desk.rows("SELECT number FROM hub.task_key WHERE topic_id = %s", subject))
    assert numbers == list(range(1, 19))
