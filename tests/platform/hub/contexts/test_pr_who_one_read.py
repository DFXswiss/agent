"""E-87 (owner order of 2026-12-16): `GET /v1/me/pr-involvement` reads the rights of every named workgroup in one
statement (`rights.readable_wgs`) and the answers of every named place in one read (`involvement.read_places`) - and
answers exactly what the code before did, one right check and one `involvement.read` per place: compared on generated
data with readable, private, unknown and revoked workgroups, a removed member, repeated and empty places, several
epochs and pull requests, tasks with many sessions and a row whose task lies in another workgroup."""

from __future__ import annotations

import random
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import store as automerge
from agent_hub.contexts import involvement, store, watch, who
from agent_hub.crypto import context
from agent_hub.crypto.encoding import format_time
from agent_hub.orgs import rights
from agent_hub.sessions.work import served
from agent_hub.tasks import obligations
from tests.platform.hub.contexts.support import WK, Checkpoints, link_pass
from tests.platform.hub.contexts.test_pr_involvement import done, involve, subagent
from tests.platform.hub.contexts.test_pr_who import (  # the fixtures by name, as pytest finds them in this module
    BODY,
    REPO,
    created,
    fresh_budget,  # noqa: F401
    hidden_workgroup,
    ops,  # noqa: F401
    titled,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

ONLINE_S = 90

# --- the code before (develop 907b1e0): one right check and one involvement read per place ---


def _before_sessions(connection: Any, task_id: UUID) -> tuple[list[dict[str, Any]], bool]:
    rows = connection.execute(
        "SELECT id, parent_session_id, depth, state, model_id, created_at, ended_at,"
        " (SELECT n.label FROM hub.model_name n WHERE n.model_id = hub.session.model_id), meaning FROM hub.session"
        " WHERE task_id = %s ORDER BY created_at, id LIMIT %s",
        (task_id, involvement.SESSIONS_MAX + 1),
    ).fetchall()
    return [
        {
            "session_id": str(row[0]),
            "parent_session_id": None if row[1] is None else str(row[1]),
            "depth": row[2],
            "state": row[3],
            "meaning": served(row[3], row[8]),
            "model_id": row[4],
            "model_label": row[7],
            "created_at": format_time(row[5]),
            "ended_at": None if row[6] is None else format_time(row[6]),
        }
        for row in rows[: involvement.SESSIONS_MAX]
    ], len(rows) > involvement.SESSIONS_MAX


def _before_read(connection: Any, wg_id: UUID, epoch: int, tag: str, *, now: datetime) -> dict[str, Any]:
    link = store.tag_link(connection, wg_id, epoch, tag)
    if link is not None:
        key = (epoch, tag)
        link["watch"] = watch.watches(connection, wg_id, [key], now=now).get(key)
        link["untold"] = watch.untold(connection, wg_id, [key], now=now, online_seconds=ONLINE_S).get(key)
        link["auto_merge"] = automerge.views(connection, wg_id, [(epoch, tag)])[(epoch, tag)]
        link["obligation"] = obligations.views(connection, wg_id, [key])[key]
    rows = connection.execute(
        "SELECT id, task_id, session_id, user_id, role, sealed, at, epoch, tag FROM hub.pr_involvement"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s ORDER BY at, id LIMIT %s",
        (wg_id, epoch, tag, involvement.INVOLVED_MAX + 1),
    ).fetchall()
    first = [] if link is None else [UUID(link["task_id"])]
    order = list(dict.fromkeys(first + [row[1] for row in rows[: involvement.INVOLVED_MAX]]))
    found = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, state, created_at FROM hub.task WHERE id = ANY(%s) AND wg_id = %s",
            (order[: involvement.TASKS_MAX], wg_id),
        ).fetchall()
    }
    tasks = []
    for task in (found[task_id] for task_id in order[: involvement.TASKS_MAX] if task_id in found):
        sessions, cut = _before_sessions(connection, task[0])
        tasks.append(
            {
                "task_id": str(task[0]),
                "state": task[1],
                "created_at": format_time(task[2]),
                "sessions": sessions,
                "sessions_truncated": cut,
            }
        )
    return {
        "link": link,
        "involved": [involvement.row_json(row) for row in rows[: involvement.INVOLVED_MAX]],
        "truncated": len(rows) > involvement.INVOLVED_MAX,
        "tasks": tasks,
        "tasks_truncated": len(order) > involvement.TASKS_MAX,
    }


def _before_lookup(connection: Any, user: UUID, places: list[who.Place], *, now: datetime) -> dict[str, Any]:
    wgs = list(dict.fromkeys(place[0] for place in places))
    readable: dict[UUID, UUID] = {}
    for wg in wgs:
        org = rights.wg_org(connection, wg)
        if org is not None and rights.can(connection, user, rights.WG_READ, wg_id=wg):
            readable[wg] = org
    wanted = [place for place in dict.fromkeys(places) if place[0] in readable]
    named = set()
    for wg, epoch, tag in wanted:
        if (
            store.tag_link(connection, wg, epoch, tag) is not None
            or connection.execute(
                "SELECT 1 FROM hub.pr_involvement WHERE wg_id = %s AND epoch = %s AND tag = %s LIMIT 1",
                (wg, epoch, tag),
            ).fetchone()
        ):
            named.add((wg, epoch, tag))
    found: list[dict[str, Any]] = []
    order: list[str] = []
    for wg, epoch, tag in (place for place in wanted if place in named):
        answer = _before_read(connection, wg, epoch, tag, now=now)
        found.append({"wg_id": str(wg), "org_id": str(readable[wg]), "epoch": epoch, "tag": tag, "answer": answer})
        order.extend(task["task_id"] for task in answer["tasks"])
    ids = list(dict.fromkeys(order))
    rows = {str(row[0]): row for row in connection.execute(who._TASKS, (who.OPENED_MAX, ids)).fetchall()} if ids else {}
    return {
        "places": found,
        "tasks": [who._task(rows[task]) for task in ids if task in rows],
        "unread": sorted(str(wg) for wg in wgs if wg not in readable),
    }


# --- the scene ---


def tag_of(number: int) -> str:
    return context.pr_link_tag(context.pr_link_key(WK), REPO, number)


def _rows(scene_ops: Ops, wg: str, numbers: list[int], tasks: list[str], rng: random.Random) -> None:
    """Links and involvement rows of generated pull requests in `wg` (epochs 1 and 2) over `tasks`."""
    desk = scene_ops.desk
    for number in numbers:
        epoch = rng.choice([1, 1, 2])
        tag = tag_of(number)
        task = rng.choice(tasks)
        if rng.random() < 0.7:
            desk.execute(
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, sealed, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, now() - make_interval(secs => %s))",
                wg,
                epoch,
                tag,
                task,
                new_id(),
                BODY,
                rng.randint(1, 10_000),
            )
        for _ in range(rng.randint(0 if rng.random() < 0.5 else 1, 4)):
            desk.execute(
                "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at,"
                " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() - make_interval(secs => %s), now())",
                new_id(),
                wg,
                epoch,
                tag,
                rng.choice(tasks),
                new_id(),
                rng.choice(["pushed", "reviewed", "commented", "read"]),
                BODY,
                rng.randint(1, 10_000),
            )


def _sessions(scene_ops: Ops, task: str, count: int) -> None:
    """`count` more ended main sessions of the task, older than its others."""
    for number in range(count):
        scene_ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state,"
            " created_at) SELECT %s, t.id, t.org_id, t.wg_id, t.owner_id, NULL, 0, 'stopped',"
            " now() - make_interval(secs => %s) FROM hub.task t WHERE t.id = %s",
            new_id(),
            1000 + number,
            task,
        )


def _compare(scene_ops: Ops, user: str, places: list[who.Place]) -> dict[str, Any]:
    hub = scene_ops.hub
    now = hub.clock()
    with hub.pool.connection() as connection, connection.transaction():
        before = _before_lookup(connection, UUID(user), places, now=now)
        after = who.lookup(connection, UUID(user), places, now=now, online_seconds=ONLINE_S)
    assert after == before
    return after


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_one_read_answers_what_one_read_per_place_answered(
    checkpoints: Checkpoints,
    ops: Ops,  # noqa: F811
    seed: int,
) -> None:
    rng = random.Random(seed)
    scene, desk = ops.scene, ops.desk
    task, main, _review = created(checkpoints, ops)  # a real pull request: link, rows, watch facts, title events
    other, pusher = ops.session()
    titled(ops, other, 1)
    assert involve(ops, pusher, done(ops, pusher, "github.push"), "pushed") == (200, {"replayed": False})
    review = subagent(ops, other, pusher)
    assert involve(ops, review, done(ops, review, "github.comment"), "commented") == (200, {"replayed": False})
    hidden = hidden_workgroup(ops)  # private: the writer reads it, the reader does not
    revoked = hidden_workgroup(ops)
    desk.execute(
        "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, revoked_seq)"
        " SELECT %s, %s, 'read', granted_seq, granted_seq + 1 FROM hub.wg_access WHERE wg_id = %s LIMIT 1",
        revoked,
        scene.reader.id,
        revoked,
    )
    own = [scene.new_task() for _ in range(6)] + [task, other]
    secret = [scene.new_task(hidden) for _ in range(3)]
    gone = [scene.new_task(revoked) for _ in range(2)]
    _sessions(ops, own[0], involvement.SESSIONS_MAX + 5)  # more sessions than an answer lists
    numbers = list(range(1, 25))
    _rows(ops, scene.wg, numbers, own, rng)
    _rows(ops, hidden, numbers, secret, rng)
    _rows(ops, revoked, numbers, gone, rng)
    # a row of the workgroup naming a task of another workgroup: never shown
    desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, now(), now())",
        new_id(),
        scene.wg,
        tag_of(3),
        secret[0],
        new_id(),
        BODY,
    )
    link_pass(checkpoints)  # the answer reads the stored auto-merge, which is what the code before worked out
    unknown = UUID(new_id())
    wgs = [UUID(scene.wg), UUID(hidden), UUID(revoked), unknown]
    tags = [tag_of(544), tag_of(999), *(tag_of(n) for n in numbers)]
    users = {
        "reader": scene.reader.id,
        "writer": scene.writer.id,
        "admin": scene.admin.id,
        "stranger": scene.stranger.id,
    }
    answered: dict[str, int] = {}
    for round_ in range(12):
        places = [(rng.choice(wgs), rng.choice([1, 2, 3]), rng.choice(tags)) for _ in range(rng.randint(0, 30))]
        if round_ == 0:
            places = [(UUID(scene.wg), 1, tags[0]), (UUID(scene.wg), 1, tags[0]), *places]  # the same place twice
        for name, user in users.items():
            found = _compare(ops, user, places)
            answered[name] = answered.get(name, 0) + len(found["places"])
    # the generated places named something for those who read the workgroups, nothing for the stranger
    assert answered["reader"] > 0
    assert answered["writer"] >= answered["reader"]
    assert answered["stranger"] == 0
    # a member removed from the organization reads nothing any more, in both (its access rows stay, the membership
    # ends: the projection a `remove` entry writes)
    desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1000 WHERE org_id = %s AND principal_id = %s",
        scene.org,
        scene.reader.id,
    )
    removed = _compare(ops, scene.reader.id, [(UUID(scene.wg), 1, tags[0]), (UUID(hidden), 1, tags[2])])
    assert removed["places"] == []
    assert removed["unread"] == sorted([scene.wg, hidden])
    assert _compare(ops, scene.writer.id, [(UUID(scene.wg), 1, tags[0])])["tasks"][0]["task_id"] == task, main


def test_one_place_reads_as_the_workgroup_route_read_it(checkpoints: Checkpoints, ops: Ops) -> None:  # noqa: F811
    """`involvement.read` is the one-place case of `read_places`: the same answer as the code before, link facts and
    sessions included."""
    created(checkpoints, ops)
    link_pass(checkpoints)
    hub = ops.hub
    now = hub.clock()
    wg = UUID(ops.scene.wg)
    with hub.pool.connection() as connection, connection.transaction():
        for tag in (tag_of(544), tag_of(999)):
            for epoch in (1, 2):
                before = _before_read(connection, wg, epoch, tag, now=now)
                after = involvement.read(connection, wg, epoch, tag, now=now, online_seconds=ONLINE_S)
                assert after == before
    assert before["link"] is None


def test_the_rights_of_all_named_workgroups_are_one_statement(ops: Ops) -> None:  # noqa: F811
    """`rights.readable_wgs` reads the user's own access to every named workgroup in one statement; `can` runs only for
    a known workgroup the user's own access does not open (the support release), never once per workgroup."""
    scene = ops.scene
    hidden = [UUID(hidden_workgroup(ops)) for _ in range(3)]
    wgs = [UUID(scene.wg), *hidden, UUID(new_id())]
    asked: list[object] = []
    original = rights.can

    def counted(*args: Any, **kwargs: Any) -> bool:
        asked.append(kwargs.get("wg_id"))
        return original(*args, **kwargs)

    with ops.hub.pool.connection() as connection:
        rights.can = counted
        try:
            writer = rights.readable_wgs(connection, UUID(scene.writer.id), wgs)
            assert asked == []  # the writer's own access opens all four known workgroups
            reader = rights.readable_wgs(connection, UUID(scene.reader.id), wgs)
        finally:
            rights.can = original
        org = UUID(scene.org)
    assert writer == dict.fromkeys(wgs[:4], org)
    assert reader == {UUID(scene.wg): org}
    assert sorted(map(str, asked)) == sorted(map(str, hidden))  # the unknown workgroup is never asked


def test_no_workgroup_and_no_place_answer_nothing_from_their_statement(ops: Ops) -> None:  # noqa: F811
    """No caller names no workgroup or no place (the route refuses a request without `at`, `read_places` returns
    before it reads links), so `rights.readable_wgs` and `store.tag_links` keep no guard of their own: the statement
    of each finds no row for an empty list and the answer is empty."""
    sent: list[str] = []
    with ops.hub.pool.connection() as connection:
        execute = connection.execute

        def counted(query: Any, *args: Any, **kwargs: Any) -> Any:
            sent.append(str(query))
            return execute(query, *args, **kwargs)

        connection.execute = counted
        try:
            assert rights.readable_wgs(connection, UUID(ops.scene.writer.id), []) == {}
            assert store.tag_links(connection, []) == {}
        finally:
            del connection.execute
    assert sent == [rights._READERS, store._TAG_LINKS]
