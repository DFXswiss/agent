"""U-HUB-contexts (contracts/changes/PR-LINK-SAME.md): a pull request linked again after a rotation of the workgroup key
is one row of the workgroup's open list and counts once in every figure, with the age of its oldest link.

The defect of 2026-12-22: a link is the tag of a pull request under one key epoch; after a rotation a session that
registers the pull request again (its `github.merge_base`, `agent_hub.contexts.involvement.LINKING`, or a
`github.create_pull_request` that found it open) stored a second link under the new epoch, and the open list and its
figures counted both - two rows, `open` and `stale` doubled, and a row "opened a moment ago" for a pull request opened
days before."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.contexts import linkstates, same, store
from agent_hub.crypto import context
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.operations import limits
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error, link_pass, stored_states
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix
"""The conflict watch as ADR-608 specifies it: auto-fix off (ADR-1088 section 1; `tests.platform.hub.autofix`)."""

REPO = "Example-Org/Example-Repo"
KEYS = {1: WK, 2: bytes(range(32, 64)), 3: bytes(range(64, 96))}
"""The workgroup key of each epoch: the scene starts with epoch 1, the tests rotate to 2 and 3."""
DAY = 24 * 3600


def tag(epoch: int, number: int = 4212) -> str:
    """The tag of pull request `number` under the workgroup key of `epoch`, as a device or client computes it."""
    return context.pr_link_tag(context.pr_link_key(KEYS[epoch]), REPO, number)


def body(task: str, session: str, wg: str, epoch: int, number: int = 4212) -> str:
    return context.seal_pr_link(
        context.pr_link_body_key(KEYS[epoch]),
        wg_id=wg,
        epoch=epoch,
        tag=tag(epoch, number),
        task_id=task,
        origin=f"device:{session}",
        repo=REPO,
        number=number,
    )


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def rotate(ops: Ops, epoch: int) -> None:
    """A rotation of the workgroup key: the workgroup has `epoch` now (the hub keeps every epoch)."""
    ops.desk.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('wg', %s, %s, %s)",
        ops.scene.wg,
        epoch,
        ops.hub.clock(),
    )


def made(ops: Ops, epoch: int, seconds: float) -> None:
    """The link of `epoch` was made `seconds` before the hub's time (a moved clock would end the browser sessions)."""
    ops.desk.execute(
        "UPDATE hub.pr_link SET created_at = %s - make_interval(secs => %s) WHERE wg_id = %s AND epoch = %s",
        ops.hub.clock(),
        seconds,
        ops.scene.wg,
        epoch,
    )


def link(ops: Ops, session: str, epoch: int, number: int = 4212, **changes: Any) -> tuple[int, Any]:
    """The device registers the pull request its session created (`POST /v1/device/pr-links`)."""
    task, wg = ops.scene.sessions[session]
    sent = {"session_id": session, "epoch": epoch, "tag": tag(epoch, number), "sealed": body(task, session, wg, epoch)}
    return error(ops.fleet.client(ops.device).post("/v1/device/pr-links", json={**sent, **changes}))


def resolve(ops: Ops, session: str, epoch: int, **changes: Any) -> tuple[int, Any]:
    """The session brought the base into the pull request (`github.merge_base`), and the device registers its row."""
    task, wg = ops.scene.sessions[session]
    operation, _answer = ops.decide(session, "github.merge_base")
    ops.finish(operation)
    sent = {
        "session_id": session,
        "operation_id": operation,
        "epoch": epoch,
        "tag": tag(epoch),
        "role": "resolved_conflicts",
        "sealed": body(task, session, wg, epoch),
        **changes,
    }
    return error(ops.fleet.client(ops.device).post("/v1/device/pr-involvement", json=sent))


def aliases(*epochs: int, number: int = 4212) -> list[dict[str, Any]]:
    return [{"epoch": epoch, "tag": tag(epoch, number)} for epoch in epochs]


def first_page(ops: Ops, **query: str) -> dict[str, Any]:
    """The first page of the workgroup's open list (the page `/o/<org>/pulls` reads), with its figures, after the hub
    read the pull request of every link and stored the states."""
    stored_states(ops, one=True)
    status, found = error(
        ops.scene.reader.browser.get(f"/v1/workgroups/{ops.scene.wg}/pr-links", params={"state": "open", **query})
    )
    assert status == 200, found
    return found


def owner(ops: Ops, task: str) -> str:
    return str(ops.desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)[0][0])


def stored(ops: Ops) -> list[tuple[int, str, int | None, str | None]]:
    return [
        (int(row[0]), str(row[1]), row[2], row[3])
        for row in ops.desk.rows("SELECT epoch, tag, same_epoch, same_tag FROM hub.pr_link ORDER BY epoch")
    ]


def test_a_pull_request_linked_again_after_a_key_rotation_counts_once(ops: Ops) -> None:
    """The case of 2026-12-22: task A opened the pull request five days ago; the workgroup key rotated; task B resolved
    its conflicts an hour ago and its device registered the pull request again under the new epoch. One open pull
    request is one row, older than 24 hours from its first link, counted once in `open`, `stale`, `conflict`,
    `stale_people` and `open_people`; both links, their tasks and their facts stay."""
    scene, desk = ops.scene, ops.desk
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    made(ops, 1, 5 * DAY)
    rotate(ops, 2)
    second, continuer = ops.session()
    # the updated runner names the tag of the pull request under the other epoch it holds
    assert resolve(ops, continuer, 2, aliases=aliases(1)) == (200, {"replayed": False})
    made(ops, 2, 3600)
    # both links are stored: the second one is task B's link (ADR-608 amendment of 2026-12-12), marked with the first
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1))]
    # both are in conflict as the watch read them: the figure counts the pull request once
    for epoch in (1, 2):
        desk.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, conflict_since, checked_at,"
            " polled_at) VALUES (%s, %s, %s, 'conflict', %s, now(), now(), now())",
            scene.wg,
            epoch,
            tag(epoch),
            tag(epoch, 1),
        )
    # both tasks are open, so both links are watched: task B's newer link stands for the pull request (its facts and
    # its person), with the age of task A's first link
    page = first_page(ops)
    assert [(row["epoch"], row["tag"], row["task_id"], row["stale"]) for row in page["items"]] == [
        (2, tag(2), second, True)
    ]
    assert page["counts"]["open"] == 1
    assert page["counts"]["stale"] == 1
    assert page["counts"]["conflict"] == 1
    person = owner(ops, second)
    assert page["stale_people"] == [{"person_id": person, "count": 1}]
    assert page["open_people"] == [{"person_id": person, "count": 1}]
    # the same with the person's filter
    mine = first_page(ops, person=person)
    assert [row["tag"] for row in mine["items"]] == [tag(2)]
    assert (mine["counts"]["open"], mine["counts"]["stale"]) == (1, 1)
    # nothing is lost: task B's list and the single read still show its link, the involvement still names task B
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    status, own = error(scene.reader.browser.get(path, params={"task": second}))
    assert (status, [row["tag"] for row in own["items"]]) == (200, [tag(2)])
    assert error(scene.reader.browser.get(f"{path}/2/{tag(2)}"))[0] == 200
    status, involved = error(scene.reader.browser.get(f"/v1/workgroups/{scene.wg}/pr-involvement/2/{tag(2)}"))
    assert (status, [task["task_id"] for task in involved["tasks"]]) == (200, [second])
    # the list of every link keeps both
    status, every = error(scene.reader.browser.get(path))
    assert (status, sorted(row["epoch"] for row in every["items"])) == (200, [1, 2])
    # the mark is audited: the device, the link's epoch and the oldest link
    rows = audit_rows(desk, same.SAME)
    assert [(row[0], row[2], row[3]) for row in rows] == [
        ("device", tag(2), {"epoch": 2, "same_epoch": 1, "same_tag": tag(1)})
    ]


def test_links_stored_twice_before_are_counted_once_once_a_member_names_their_tags(ops: Ops) -> None:
    """The links an older runner stored without `aliases` count twice - the defect, shown here - until a member's
    client names the tags of the pull request (`POST .../pr-links/same`, `agent-platform pr same`); the same request
    again changes nothing."""
    scene, desk = ops.scene, ops.desk
    first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    rotate(ops, 2)
    second, continuer = ops.session()
    assert resolve(ops, continuer, 2) == (200, {"replayed": False})
    made(ops, 1, 3 * DAY)
    made(ops, 2, 3600)
    # the defect: two rows of one pull request, `open` and `stale` doubled, one of them "opened an hour ago"
    before = first_page(ops)
    assert [(row["epoch"], row["stale"]) for row in before["items"]] == [(2, False), (1, True)]
    assert (before["counts"]["open"], before["counts"]["stale"]) == (2, 1)
    same_path = f"/v1/workgroups/{scene.wg}/pr-links/same"
    places = {"places": aliases(1, 2)}
    assert error(scene.writer.browser.post(same_path, json=places)) == (200, {"changed": 1})
    after = first_page(ops)
    # one row: task B's newer link (both tasks open, so both are watched) with the age of the first link
    assert [(row["epoch"], row["task_id"], row["stale"]) for row in after["items"]] == [(2, second, True)]
    assert (after["counts"]["open"], after["counts"]["stale"]) == (1, 1)
    assert error(scene.writer.browser.post(same_path, json=places)) == (200, {"changed": 0})
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, same.SAME)] == [
        ("user", tag(2), {"epoch": 2, "same_epoch": 1, "same_tag": tag(1)})
    ]
    del first


def test_a_device_link_with_aliases_marks_the_older_link_and_a_replay_too(ops: Ops) -> None:
    """`aliases` of `POST /v1/device/pr-links`: a new link and a replay mark the pull request's links with the oldest;
    a third epoch joins the same oldest link, also when the request names only the newer ones; a tag nothing links
    changes nothing."""
    hub = ops.hub
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    hub.clock.advance(60)
    rotate(ops, 2)
    _second, adopter = ops.session()
    # an older runner's link, then its replay by the updated runner
    assert link(ops, adopter, 2) == (200, {"replayed": False})
    assert stored(ops)[1][2:] == (None, None)
    assert link(ops, adopter, 2, aliases=aliases(1)) == (200, {"replayed": True})
    assert stored(ops)[1][2:] == (1, tag(1))
    hub.clock.advance(60)
    rotate(ops, 3)
    _third, other = ops.session()
    # names only epoch 2: the link marked with epoch 1 takes the third link to its oldest link as well
    assert link(ops, other, 3, aliases=aliases(2)) == (200, {"replayed": False})
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1)), (3, tag(3), 1, tag(1))]
    assert [row["epoch"] for row in first_page(ops)["items"]] == [3]  # every task open: the newest link
    # a pull request whose other tags have no link: nothing to mark
    assert link(ops, other, 3, number=4213, aliases=aliases(1, 2, number=4213)) == (200, {"replayed": False})
    assert stored(ops)[-1][2:] == (None, None)


def test_a_pull_request_one_of_whose_links_ended_is_not_open(ops: Ops) -> None:
    """The links name one pull request: when one of them ended (an outcome, or the watch read it merged or closed),
    the pull request is not in the open list and counts nowhere."""
    desk, hub, scene = ops.desk, ops.hub, ops.scene
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    hub.clock.advance(60)
    rotate(ops, 2)
    _second, continuer = ops.session()
    assert resolve(ops, continuer, 2, aliases=aliases(1)) == (200, {"replayed": False})
    assert first_page(ops)["counts"]["open"] == 1
    desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 2, %s, 'merged', now(), now())",
        scene.wg,
        tag(2),
    )
    page = first_page(ops)
    assert (page["items"], page["counts"]["open"], page["counts"]["stale"]) == ([], 0, 0)


def test_removing_the_oldest_link_keeps_the_pull_request_open_once(ops: Ops) -> None:
    """A person's link is the oldest of the pull request; a device's link under the next epoch is marked with it. When
    the person removes their link, the device's link becomes the counted one (`same.detach`): the pull request stays
    one open row instead of disappearing from the list and every figure."""
    scene, desk = ops.scene, ops.desk
    task, _session = ops.session()
    person = {"epoch": 1, "tag": tag(1), "sealed": body(task, scene.writer.id, scene.wg, 1), "task_id": task}
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    assert error(scene.writer.browser.post(path, json=person))[0] == 201
    rotate(ops, 2)
    _second, continuer = ops.session()
    assert link(ops, continuer, 2, aliases=aliases(1)) == (200, {"replayed": False})
    made(ops, 1, 2 * DAY)
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1))]
    assert error(scene.writer.browser.delete(f"{path}/1/{tag(1)}")) == (200, {"deleted": True})
    assert stored(ops) == [(2, tag(2), None, None)]
    page = first_page(ops)
    assert ([row["epoch"] for row in page["items"]], page["counts"]["open"]) == ([2], 1)
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, same.SAME)][-1] == (
        "user",
        tag(2),
        {"epoch": 2, "same_epoch": None, "same_tag": None},
    )


def test_refused_tags(ops: Ops) -> None:
    """At most one tag per epoch (a pull request has one tag under each key), none under the epoch of the request's
    own tag; the member's route needs `wg:write` and two tags."""
    scene = ops.scene
    _first, creator = ops.session()
    rotate(ops, 2)
    invalid = (400, {"error": "request_invalid", "detail": {"pointers": ["/aliases"]}})
    assert link(ops, creator, 2, aliases=aliases(2)) == invalid
    assert link(ops, creator, 2, aliases=aliases(1, 1)) == invalid
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link") == [(0,)]
    same_path = f"/v1/workgroups/{scene.wg}/pr-links/same"
    places = {"places": aliases(1, 2)}
    assert error(scene.reader.browser.post(same_path, json=places)) == (403, {"error": "forbidden"})
    twice = {"places": aliases(1, 1)}
    assert error(scene.writer.browser.post(same_path, json=twice)) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/places"]}},
    )
    one = scene.writer.browser.post(same_path, json={"places": aliases(1)}, extensions=NOT_CONTRACT)
    assert one.status_code == 400


def test_record_takes_the_oldest_link_and_leaves_one_link_alone(ops: Ops) -> None:
    """`same.record` directly: fewer than two links change nothing; the oldest link by its creation decides, also when
    it has the higher epoch (a person's link replaced by a device's takes the device's time)."""
    hub, wg = ops.hub, UUID(ops.scene.wg)
    _first, creator = ops.session()
    rotate(ops, 2)
    assert link(ops, creator, 2) == (200, {"replayed": False})
    with hub.pool.connection() as connection, connection.transaction():
        assert same.record(connection, wg, [(1, tag(1)), (2, tag(2))]) == []
        assert same.record(connection, wg, [(2, tag(2))]) == []
    hub.clock.advance(60)
    _second, later = ops.session()
    assert link(ops, later, 1) == (200, {"replayed": False})
    with hub.pool.connection() as connection, connection.transaction():
        changes = same.record(connection, wg, [(1, tag(1)), (2, tag(2))])
    assert [(change.epoch, change.same) for change in changes] == [(1, (2, tag(2)))]
    assert stored(ops) == [(1, tag(1), 2, tag(2)), (2, tag(2), None, None)]
    # both tasks are open, so both links are watched: the newer link stands for the pull request, with the older age
    page = first_page(ops)
    status, oldest = error(ops.scene.reader.browser.get(f"/v1/workgroups/{ops.scene.wg}/pr-links/2/{tag(2)}"))
    assert status == 200
    assert [(row["epoch"], row["created_at"]) for row in page["items"]] == [(1, oldest["created_at"])]


class Remarked:
    """A connection that runs `change` - a mark committed elsewhere - right after its unlocked read of the roots
    (`same._ROOTS_OF`), as a concurrent request would between that read and the locked statement."""

    def __init__(self, connection: Any, change: Any) -> None:
        self.connection, self.change, self.done = connection, change, False

    def execute(self, query: Any, params: Any = None) -> Any:
        found = self.connection.execute(query, params)
        if not self.done and query == same._ROOTS_OF:
            self.done = True
            self.change()
        return found

    def __getattr__(self, name: str) -> Any:
        return getattr(self.connection, name)


def test_a_mark_changed_before_the_lock_locks_the_wider_set_in_one_statement(ops: Ops) -> None:
    """`same._locked`: the link 2 is marked with link 1 by another request after the unlocked read of the roots; the
    locked statement finds a root outside its set, rolls back to its savepoint and locks links 1 to 3 in one statement,
    so all three end marked with the oldest, link 1."""
    hub, desk, wg = ops.hub, ops.desk, UUID(ops.scene.wg)
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    rotate(ops, 2)
    rotate(ops, 3)
    for epoch in (2, 3):
        _task, session = ops.session()
        assert link(ops, session, epoch) == (200, {"replayed": False})
    made(ops, 1, 3 * DAY)
    made(ops, 2, 2 * DAY)
    made(ops, 3, DAY)
    desk.execute("UPDATE hub.pr_link SET same_epoch = 2, same_tag = %s WHERE epoch = 3", tag(2))

    def change() -> None:
        desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE epoch = 2", tag(1))

    with hub.pool.connection() as connection, connection.transaction():
        found = same.marked(cast(Any, Remarked(connection, change)), wg, [(3, tag(3)), (2, tag(2))])
    assert (found.root, found.held) == ((1, tag(1)), frozenset({(1, tag(1)), (2, tag(2)), (3, tag(3))}))
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1)), (3, tag(3), 1, tag(1))]


def test_a_replayed_involvement_row_with_aliases_marks_the_links(ops: Ops) -> None:
    """A row an older runner registered without `aliases`, sent again by an updated runner with them: a replay that
    marks the pull request's links, audited `pr.same` by the device."""
    desk = ops.desk
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    rotate(ops, 2)
    task, continuer = ops.session()
    operation, _answer = ops.decide(continuer, "github.merge_base")
    ops.finish(operation)
    sent = {
        "session_id": continuer,
        "operation_id": operation,
        "epoch": 2,
        "tag": tag(2),
        "role": "resolved_conflicts",
        "sealed": body(task, continuer, ops.scene.wg, 2),
    }
    client = ops.fleet.client(ops.device)
    assert error(client.post("/v1/device/pr-involvement", json=sent)) == (200, {"replayed": False})
    assert stored(ops)[1][2:] == (None, None)
    again = {**sent, "aliases": aliases(1)}
    assert error(client.post("/v1/device/pr-involvement", json=again)) == (200, {"replayed": True})
    assert stored(ops)[1] == (2, tag(2), 1, tag(1))
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, same.SAME)] == [
        ("device", tag(2), {"epoch": 2, "same_epoch": 1, "same_tag": tag(1)})
    ]


def test_an_involvement_row_sent_again_after_a_rotation_is_a_replay(ops: Ops) -> None:
    """A row stored under epoch 1, adopted and then changed to created by a request under epoch 2 that names the stored
    tag as an alias: the row keeps its tag, and the same request again - its answer was lost - is a replay. Without the
    alias, for another pull request or in another role the operation's ID stays refused."""
    task, session = ops.session()
    operation, _answer = ops.decide(session, "github.create_pull_request")
    ops.finish(operation)
    client = ops.fleet.client(ops.device)

    def send(epoch: int, role: str, number: int = 4212, **changes: Any) -> tuple[int, Any]:
        sent = {
            "session_id": session,
            "operation_id": operation,
            "epoch": epoch,
            "tag": tag(epoch, number),
            "role": role,
            "sealed": body(task, session, ops.scene.wg, epoch, number),
            **changes,
        }
        return error(client.post("/v1/device/pr-involvement", json=sent))

    assert send(1, "adopted") == (200, {"replayed": False})
    rotate(ops, 2)
    assert send(2, "adopted", aliases=aliases(1)) == (200, {"replayed": True})
    assert send(2, "created", aliases=aliases(1)) == (200, {"replayed": False})
    assert send(2, "created", aliases=aliases(1)) == (200, {"replayed": True})
    assert ops.desk.rows("SELECT epoch, tag, role FROM hub.pr_involvement WHERE id = %s", operation) == [
        (1, tag(1), "created")
    ]
    conflict = (409, {"error": "id_conflict"})
    assert send(2, "created") == conflict
    assert send(2, "created", 4213, aliases=aliases(1, number=4213)) == conflict
    assert send(2, "adopted", aliases=aliases(1)) == conflict


@pytest.mark.parametrize("creator_epoch", [1, 2])
@pytest.mark.parametrize("registers", ["link", "created", "raised"])
@pytest.mark.parametrize("same_task", [True, False])
def test_an_adoption_registered_first_is_linked_until_the_creator_takes_the_link_over(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, registers: str, creator_epoch: int, *, same_task: bool
) -> None:
    """Session B found the pull request open and its device says so at once, before the creator's registered anything:
    the link is B's with that request. Whether the creator is a session of the same task or of another one, and
    registers under the same epoch or after a rotation of the key, by its link and its row, its row alone or its own
    find that turned out to be the creation: with the row the link every other device reads (`GET
    /v1/device/pr-links`, the CI controller's question for the creator) is the creator's, and both tasks are told. The
    adoption's own link, sent later, finds it there."""
    desk, client = ops.desk, ops.fleet.client(ops.device)
    task, adopter = ops.session()
    other, creator = ops.session()
    if same_task:
        desk.execute(
            "UPDATE hub.session SET task_id = %s, parent_session_id = %s, depth = 1, agent_path = '1' WHERE id = %s",
            task,
            adopter,
            creator,
        )
        ops.scene.sessions[creator] = (task, ops.scene.wg)
        other = task

    def involve(session: str, operation: str, epoch: int, role: str) -> tuple[int, Any]:
        sent = {
            "session_id": session,
            "operation_id": operation,
            "epoch": epoch,
            "tag": tag(epoch),
            "role": role,
            "sealed": body(ops.scene.sessions[session][0], session, ops.scene.wg, epoch),
            **({"aliases": aliases(1)} if epoch > 1 else {}),
        }
        return error(client.post("/v1/device/pr-involvement", json=sent))

    def finished(session: str) -> str:
        operation, _answer = ops.decide(session, "github.create_pull_request")
        ops.finish(operation)
        return operation

    found, creation = finished(adopter), finished(creator)
    told: list[list[str]] = []
    frames = store.mark_frames

    def telling(connection: Any, effects: Any, task_ids: Any) -> None:
        told.append([str(one) for one in task_ids])
        frames(connection, effects, task_ids)

    monkeypatch.setattr(store, "mark_frames", telling)
    links = "SELECT epoch, task_id::text, session_id::text FROM hub.pr_link ORDER BY epoch"
    assert involve(adopter, found, 1, "adopted") == (200, {"replayed": False})
    if registers == "raised":
        assert involve(creator, creation, 1, "adopted") == (200, {"replayed": False})
    assert (desk.rows(links), told) == ([(1, task, adopter)], [[task]])  # no later request or poll
    if creator_epoch > 1:
        rotate(ops, creator_epoch)
    taken = creator_epoch == 1  # under another epoch the creator has a link of its own
    if registers == "link":
        # before its row the link is not the hub's last word (contracts/changes/PR-LINK-CREATOR.md)
        sent = link(ops, creator, creator_epoch)
        assert sent == ((404, {"error": "not_found"}) if taken else (200, {"replayed": False}))
    assert involve(creator, creation, creator_epoch, "created") == (200, {"replayed": False})
    assert told[1:] == [[other] if same_task or not taken else [other, task]]
    status, answer = error(client.get(f"/v1/device/pr-links/{ops.scene.wg}/{creator_epoch}/{tag(creator_epoch)}"))
    assert (status, answer["task_id"], answer["session_id"]) == (200, other, creator)
    opened = context.open_pr_link(
        context.pr_link_body_key(KEYS[creator_epoch]),
        context.pr_link_key(KEYS[creator_epoch]),
        wg_id=ops.scene.wg,
        epoch=creator_epoch,
        tag=tag(creator_epoch),
        task_id=other,
        origin=f"device:{creator}",
        sealed=answer["sealed"],
    )
    assert opened == (REPO, 4212)  # the body came with the session: it opens as the creator's alone
    assert link(ops, creator, creator_epoch) == (200, {"replayed": True})
    late = link(ops, adopter, creator_epoch)
    assert late == ((200, {"replayed": True}) if same_task else (409, {"error": "id_conflict"}))
    kept = [(creator_epoch, other, creator)]
    assert desk.rows(links) == (kept if taken else [(1, task, adopter), *kept])
    replaced = [(row[2], row[3]) for row in audit_rows(desk, "pr.linked")]
    assert replaced == ([(tag(1), {"epoch": 1, "replaced": True})] if taken else [])


@pytest.mark.parametrize("holder", ["created", "no row", "person"])
def test_a_creator_takes_over_no_link_of_a_creator_or_a_person(ops: Ops, holder: str) -> None:
    """The link of a session that created the pull request, one of a session without a row that says how it came to it,
    and a person's link stay when another session registers a creation of it."""
    scene, desk = ops.scene, ops.desk
    task, session = ops.session()
    if holder == "person":
        person = {"epoch": 1, "tag": tag(1), "sealed": body(task, scene.writer.id, scene.wg, 1), "task_id": task}
        assert error(scene.writer.browser.post(f"/v1/workgroups/{scene.wg}/pr-links", json=person))[0] == 201
    elif holder == "created":
        assert create(ops, session, "created") == (200, {"replayed": False})
    else:
        assert link(ops, session, 1) == (200, {"replayed": False})
    before = desk.rows("SELECT to_jsonb(l) FROM hub.pr_link l")
    _other, creator = ops.session()
    assert create(ops, creator, "created") == (200, {"replayed": False})
    assert desk.rows("SELECT to_jsonb(l) FROM hub.pr_link l") == before


def create(ops: Ops, session: str, role: str) -> tuple[int, Any]:
    """The session's `github.create_pull_request` of the pull request, registered as `role` under epoch 1."""
    operation, _answer = ops.decide(session, "github.create_pull_request")
    ops.finish(operation)
    sent = {
        "session_id": session,
        "operation_id": operation,
        "epoch": 1,
        "tag": tag(1),
        "role": role,
        "sealed": body(ops.scene.sessions[session][0], session, ops.scene.wg, 1),
    }
    return error(ops.fleet.client(ops.device).post("/v1/device/pr-involvement", json=sent))


# --- two writers of one pull request's links at once (`same.serialize`, the lock order of `same`) ---------------------

_PUT = (
    "INSERT INTO hub.pr_link SELECT (jsonb_populate_record(NULL::hub.pr_link, to_jsonb(l) || %s::jsonb)).*"
    " FROM hub.pr_link l WHERE l.wg_id = %s AND l.epoch = 1"
)


def put(
    ops: Ops,
    connection: Any,
    epoch: int,
    seconds: float,
    *,
    session: str | None = None,
    root: int | None = None,
) -> None:
    """A link of the pull request under `epoch`, made `seconds` before the hub's time, on `connection` (an open
    transaction, or the desk): a device's link of `session`, else a person's (the writer's); marked with the link of
    `root`. Its other columns are those of the link of epoch 1."""
    fields = {
        "epoch": epoch,
        "tag": tag(epoch),
        "created_at": (ops.hub.clock() - timedelta(seconds=seconds)).isoformat(),
        "session_id": session,
        "linked_by": None if session is not None else ops.scene.writer.id,
        "same_epoch": root,
        "same_tag": None if root is None else tag(root),
    }
    params = (json.dumps(fields), ops.scene.wg)
    if connection is ops.desk:
        ops.desk.execute(_PUT, *params)
    else:
        connection.execute(_PUT, params)


def person_first(ops: Ops) -> None:
    """The pull request's first link: a person's, under epoch 1, three days old; then epochs 2 and 3."""
    scene = ops.scene
    task, _session = ops.session()
    person = {"epoch": 1, "tag": tag(1), "sealed": body(task, scene.writer.id, scene.wg, 1), "task_id": task}
    assert error(scene.writer.browser.post(f"/v1/workgroups/{scene.wg}/pr-links", json=person))[0] == 201
    made(ops, 1, 3 * DAY)
    rotate(ops, 2)
    rotate(ops, 3)


def contended(ops: Ops, first: Callable[[Any], None], second: Callable[[Any], None]) -> None:
    """`first` runs on one connection and keeps its transaction open; `second` starts on another connection, and
    `first` commits as soon as `second` waits for a lock (`pg_locks`), never after a fixed sleep."""
    hub = ops.hub
    pid: list[int] = []
    failed: list[BaseException] = []

    def run() -> None:
        try:
            with hub.pool.connection() as connection, connection.transaction():
                pid.append(connection.info.backend_pid)
                second(connection)
        except BaseException as exc:  # reported by the test's thread
            failed.append(exc)

    with hub.pool.connection() as connection:
        with connection.transaction():
            first(connection)
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 10
            with hub.pool.connection() as probe:
                while (
                    not pid
                    or probe.execute("SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted", pid).fetchone() is None
                ):
                    assert time.monotonic() < deadline, "the second writer never waited for the first one"
                    time.sleep(0.002)
        thread.join(timeout=10)
    assert not failed, failed


def test_an_unlink_waits_for_a_registration_and_re_roots_its_new_link(ops: Ops) -> None:
    """Review 2 at ba1376d4: a device registers the pull request under a new epoch with `aliases`, so its link is marked
    with a person's link, while the person removes that link. The unlink reads the links marked with it only after the
    registration committed, so the new link becomes the counted one instead of pointing at a removed link."""
    person_first(ops)
    _task, session = ops.session()
    wg, user = UUID(ops.scene.wg), UUID(ops.scene.writer.id)

    def register(connection: Any) -> None:
        found = same.marked(connection, wg, [(2, tag(2)), (1, tag(1))])
        put(ops, connection, 2, 0, session=session)
        same.join(connection, wg, (2, tag(2)), found)

    def unlink(connection: Any) -> None:
        store.unlink(connection, user, wg, epoch=1, tag=tag(1), now=ops.hub.clock())

    contended(ops, register, unlink)
    assert stored(ops) == [(2, tag(2), None, None)]
    assert [row["epoch"] for row in first_page(ops)["items"]] == [2]


def test_a_member_naming_tags_waits_for_a_registration_marked_with_a_newer_link(ops: Ops) -> None:
    """A device registers epoch 3 naming epoch 2 only (its link is marked with link 2) while a member names epochs 1
    and 2 (link 2 is marked with the older link 1): the member's request reads the links only after the registration
    committed, so link 3 ends marked with link 1, never with the marked link 2."""
    person_first(ops)
    _task, session = ops.session()
    put(ops, ops.desk, 2, 2 * DAY, session=session)
    wg = UUID(ops.scene.wg)

    def register(connection: Any) -> None:
        found = same.marked(connection, wg, [(3, tag(3)), (2, tag(2))])
        put(ops, connection, 3, 0, session=session)
        same.join(connection, wg, (3, tag(3)), found)

    def name(connection: Any) -> None:
        same.record(connection, wg, [(1, tag(1)), (2, tag(2))])

    contended(ops, register, name)
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1)), (3, tag(3), 1, tag(1))]


def test_an_unlink_waits_for_a_member_naming_tags_and_re_roots_the_marked_link(ops: Ops) -> None:
    """A member names epochs 1 and 3 (link 3 is marked with the person's link 1) while the person removes link 1: the
    unlink reads the links marked with it after the member's request committed, so link 3 becomes the counted one."""
    person_first(ops)
    _task, session = ops.session()
    put(ops, ops.desk, 3, DAY, session=session)
    wg, user = UUID(ops.scene.wg), UUID(ops.scene.writer.id)

    def name(connection: Any) -> None:
        assert len(same.record(connection, wg, [(1, tag(1)), (3, tag(3))])) == 1

    def unlink(connection: Any) -> None:
        store.unlink(connection, user, wg, epoch=1, tag=tag(1), now=ops.hub.clock())

    contended(ops, name, unlink)
    assert stored(ops) == [(3, tag(3), None, None)]


def test_two_unlinks_of_one_pull_request_leave_its_last_link_counted(ops: Ops) -> None:
    """The person removes link 1, whose heir is the person's link 2 (link 3 is marked with it then), while another
    unlink removes link 2: the second reads the links marked with link 2 after the first committed, so link 3 becomes
    the counted one instead of pointing at the removed link 2."""
    person_first(ops)
    _task, session = ops.session()
    put(ops, ops.desk, 2, 2 * DAY, root=1)
    put(ops, ops.desk, 3, DAY, session=session, root=1)
    wg, user = UUID(ops.scene.wg), UUID(ops.scene.writer.id)

    def unlink(epoch: int) -> Callable[[Any], None]:
        def run(connection: Any) -> None:
            store.unlink(connection, user, wg, epoch=epoch, tag=tag(epoch), now=ops.hub.clock())

        return run

    contended(ops, unlink(1), unlink(2))
    assert stored(ops) == [(3, tag(3), None, None)]


def test_a_device_replacing_the_oldest_person_link_keeps_the_oldest_link_counted(ops: Ops) -> None:
    """Review 2 at fc14e8b7: a person's link is the oldest of the pull request and a device's newer link under the
    other epoch is marked with it. When a device registers the person's tag (with `aliases`), the replaced link takes
    the time of now, so the device's older link becomes the counted one: the pull request keeps the age of its first
    link that is still stored, instead of showing as just opened."""
    scene = ops.scene
    rotate(ops, 2)
    task, _session = ops.session()
    person = {"epoch": 2, "tag": tag(2), "sealed": body(task, scene.writer.id, scene.wg, 2), "task_id": task}
    assert error(scene.writer.browser.post(f"/v1/workgroups/{scene.wg}/pr-links", json=person))[0] == 201
    made(ops, 2, 3 * DAY)
    _second, device = ops.session()
    assert link(ops, device, 1, aliases=aliases(2)) == (200, {"replayed": False})
    made(ops, 1, 2 * DAY)
    assert stored(ops) == [(1, tag(1), 2, tag(2)), (2, tag(2), None, None)]
    assert link(ops, device, 2, aliases=aliases(1)) == (200, {"replayed": False})
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1))]
    page = first_page(ops)
    # the replaced link is the newest and stands for the pull request; its age is that of the oldest link, two days
    assert [(row["epoch"], row["stale"]) for row in page["items"]] == [(2, True)]
    assert (page["counts"]["open"], page["counts"]["stale"]) == (1, 1)


def test_a_replacement_audits_only_the_final_mark_of_each_link(ops: Ops) -> None:
    """Review 2 at 4ea07767: a person's link is the oldest, a device's newer link under the other epoch is not marked
    yet, and a device registers the person's tag naming the other one. The request first marks the device's link with
    the person's, then the replacement makes the device's link the oldest and `settle` marks the other way round: one
    `pr.same` row, for the one link whose mark changed in the end, and none for the mark that never committed."""
    scene, desk = ops.scene, ops.desk
    rotate(ops, 2)
    task, _session = ops.session()
    person = {"epoch": 2, "tag": tag(2), "sealed": body(task, scene.writer.id, scene.wg, 2), "task_id": task}
    assert error(scene.writer.browser.post(f"/v1/workgroups/{scene.wg}/pr-links", json=person))[0] == 201
    made(ops, 2, 3 * DAY)
    _second, device = ops.session()
    assert link(ops, device, 1) == (200, {"replayed": False})
    made(ops, 1, 2 * DAY)
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), None, None)]
    assert link(ops, device, 2, aliases=aliases(1)) == (200, {"replayed": False})
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1))]
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, same.SAME)] == [
        ("device", tag(2), {"epoch": 2, "same_epoch": 1, "same_tag": tag(1)})
    ]


class _EveryWorkgroup:
    """A device view that reads every workgroup (`store.own_session` asks only that)."""

    def reads_wg(self, wg_id: Any) -> bool:
        return True


STEPS = ("device 1", "device 1 aliases", "device 2", "device 2 aliases", "person 2", "unlink 2", "pr same")
"""The writes of one pull request's links under two epochs: a device registers its tag without or with the other
epoch's tag (again, or replacing a person's link of that tag), a person links it under the current epoch, the person's
link is removed, and a member names both tags."""


def _links(connection: Any, wg: UUID) -> dict[tuple[int, str], tuple[Any, ...]]:
    rows = connection.execute(
        "SELECT epoch, tag, created_at, same_epoch, same_tag FROM hub.pr_link WHERE wg_id = %s", (wg,)
    ).fetchall()
    return {(int(row[0]), str(row[1])): row for row in rows}


def _told_after(step: str, before: dict[Any, Any], after: dict[Any, Any], told: bool) -> bool:
    """Whether the hub was told that the stored links name one pull request: by a request naming both tags, until a
    link is added that no request named so."""
    if step == "pr same" or step.endswith("aliases"):
        return True
    return told and set(after) <= set(before)


def _last_seq(connection: Any) -> int:
    found = connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchone()
    return int(found[0])


def _check_audit(connection: Any, since: int, before: dict[Any, Any], after: dict[Any, Any], path: list[str]) -> None:
    """The `pr.same` rows of one step are exactly the changes of the marks between before and after it: one row per
    stored link whose mark differs (a new link had none), with the mark it has now, and none for any other link."""

    def mark(row: tuple[Any, ...] | None) -> tuple[int, str] | None:
        return None if row is None or row[4] is None else (int(row[3]), str(row[4]))

    expected = sorted(
        (str(key[1]), key[0], mark(row)) for key, row in after.items() if mark(row) != mark(before.get(key))
    )
    rows = connection.execute(
        "SELECT target_id, detail FROM hub.audit WHERE action = %s AND seq > %s ORDER BY seq", (same.SAME, since)
    ).fetchall()
    written = sorted(
        (
            str(row[0]),
            int(row[1]["epoch"]),
            None if row[1]["same_tag"] is None else (int(row[1]["same_epoch"]), str(row[1]["same_tag"])),
        )
        for row in rows
    )
    assert written == expected, (path, "the pr.same rows are not the changes of the marks", written, expected)


def _check_invariant(connection: Any, wg: UUID, told: bool, path: list[str]) -> None:
    """The invariant of `same` over the stored links of the pull request (module docstring of `same`)."""
    found = _links(connection, wg)
    roots: dict[tuple[int, str], list[tuple[Any, ...]]] = {}
    for key, row in found.items():
        target = None if row[4] is None else (int(row[3]), str(row[4]))
        assert target is None or target in found, (path, "a mark points to a missing link", key)
        assert target is None or found[target][4] is None, (path, "a mark points to a marked link", key)
        roots.setdefault(target or key, []).append(row)
    for root, members in roots.items():
        oldest = min(members, key=lambda row: (row[2], int(row[0]), str(row[1]).encode()))
        assert (int(oldest[0]), str(oldest[1])) == root, (path, "the root is not the oldest", root)
    if told:
        assert len(roots) <= 1, (path, "the links the hub was told about are counted twice", roots)


def test_the_invariant_holds_after_every_sequence_of_up_to_three_writes(ops: Ops) -> None:
    """The invariant of `same` (its module docstring) after every step of every sequence of up to three of `STEPS`
    (399 steps), each at its own later time: no mark points to a missing or a marked link, the counted link of each
    group of marked links is its oldest, and the links the hub was told name one pull request are one counted link;
    the `pr.same` rows of each step are exactly the changes of the marks of that step, one per link.
    Every sequence runs on one connection and is rolled back to its prefix (savepoints), so the test stays short."""
    scene = ops.scene
    rotate(ops, 2)
    task, session = ops.session()
    wg, writer, device = UUID(scene.wg), UUID(scene.writer.id), UUID(ops.device.id)
    start = ops.hub.clock()

    def write(connection: Any, step: str, now: Any) -> None:
        words = step.split()
        kind, epoch = words[0], 0 if step == "pr same" else int(words[1])
        other = 3 - epoch
        if kind == "device":
            store.link_pr(
                connection,
                cast(Any, _EveryWorkgroup()),
                device,
                session_id=session,
                epoch=epoch,
                tag=tag(epoch),
                sealed=body(task, session, scene.wg, epoch),
                now=now,
                aliases=[(other, tag(other))] if step.endswith("aliases") else [],
            )
        elif kind == "person":
            store.link_by_user(
                connection,
                writer,
                wg,
                epoch=epoch,
                tag=tag(epoch),
                sealed=body(task, scene.writer.id, scene.wg, epoch),
                task_id=task,
                now=now,
            )
        elif kind == "unlink":
            store.unlink(connection, writer, wg, epoch=epoch, tag=tag(epoch), now=now)
        else:
            actor = same.Actor("user", writer, store.org_of(connection, wg))
            same.mark(connection, wg, actor, [(1, tag(1)), (2, tag(2))], now=now)

    def walk(connection: Any, depth: int, told: bool, path: list[str]) -> int:
        steps = 0
        for step in STEPS:
            with connection.transaction(force_rollback=True):
                before, since = _links(connection, wg), _last_seq(connection)
                try:
                    with connection.transaction():
                        write(connection, step, start + timedelta(minutes=depth + 1))
                except HubError:
                    pass  # a refused write (an unlink of no person's link) changes nothing
                after = _links(connection, wg)
                _check_audit(connection, since, before, after, [*path, step])
                now_told = _told_after(step, before, after, told)
                _check_invariant(connection, wg, now_told, [*path, step])
                steps += 1
                if depth < 2:
                    steps += walk(connection, depth + 1, now_told, [*path, step])
        return steps

    began = time.monotonic()
    with ops.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        assert walk(connection, 0, False, []) == 7 + 7**2 + 7**3
    assert time.monotonic() - began < 10


def test_the_untold_figure_counts_the_counted_link_only(ops: Ops) -> None:
    """The stored figure `untold` counts the counted link of a pull request alone."""
    hub, wg = ops.hub, UUID(ops.scene.wg)
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    rotate(ops, 2)
    _second, continuer = ops.session()
    assert resolve(ops, continuer, 2) == (200, {"replayed": False})
    stored_states(ops, one=True)
    hub.clock.advance(30 * DAY)  # past the bound of ADR-608 for both links (neither was read by the watch)

    def untold() -> int:
        link_pass(ops)
        with hub.pool.connection() as connection:
            return int(store.counts(connection, wg, store.Choice(state="open"))["untold"])

    assert untold() == 2
    with hub.pool.connection() as connection, connection.transaction():
        same.record(connection, wg, [(1, tag(1)), (2, tag(2))])
    assert untold() == 1


# --- the counting rule: only a merged link ends a pull request; the watched link stands for it (Review 1 at 1a5c9094) -


def ended(ops: Ops, epoch: int, outcome: str) -> None:
    """The device booked the pull request of the link of `epoch` with `outcome` (`POST /v1/device/pr-outcomes`)."""
    ops.desk.execute(
        "UPDATE hub.pr_link SET outcome = %s, outcome_at = now(), outcome_seen_at = now() WHERE wg_id = %s"
        " AND epoch = %s",
        outcome,
        ops.scene.wg,
        epoch,
    )


def kept(ops: Ops, epoch: int, state: str) -> None:
    """The conflict watch reads the pull request of the link of `epoch` as `state` (the hub's own reading)."""
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, %s, %s, %s, now(), now()) ON CONFLICT (wg_id, epoch, tag)"
        " DO UPDATE SET state = excluded.state, checked_at = now()",
        ops.scene.wg,
        epoch,
        tag(epoch),
        state,
    )


def rows(ops: Ops) -> list[tuple[int, str, bool]]:
    """The rows of the workgroup's first open page: epoch, task and `stale`."""
    return [(row["epoch"], row["task_id"], row["stale"]) for row in first_page(ops)["items"]]


def test_a_closed_and_reopened_pull_request_registered_again_counts_once(ops: Ops) -> None:
    """Review 1 at 1a5c9094, finding 1: task A's link was booked `closed` (the device never reads it again); the pull
    request was reopened and task B registers it under the new epoch with `aliases`, so its link is marked with A's
    older one. The closed link hides nothing: the pull request is one row, task B's link, with the age of its own link,
    the oldest that has not ended."""
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    made(ops, 1, 5 * DAY)
    ended(ops, 1, "closed")
    assert rows(ops) == []  # nothing registers it again: the hub cannot know of the reopen
    rotate(ops, 2)
    second, continuer = ops.session()
    assert resolve(ops, continuer, 2, aliases=aliases(1)) == (200, {"replayed": False})
    made(ops, 2, 3600)
    assert stored(ops) == [(1, tag(1), None, None), (2, tag(2), 1, tag(1))]
    # the tags are kept as one pull request, for the tasks that took part (`same._name`)
    kept_as_one = "SELECT epoch, tag, same_epoch, same_tag FROM hub.pr_same_tag ORDER BY 1"
    assert ops.desk.rows(kept_as_one) == [(1, tag(1), 1, tag(1)), (2, tag(2), 1, tag(1))]
    page = first_page(ops)
    assert rows(ops) == [(2, second, False)]
    assert (page["counts"]["open"], page["counts"]["stale"]) == (1, 0)


def test_a_newer_closed_link_hides_no_open_older_one(ops: Ops) -> None:
    """The other order: the pull request's first link stays open, and task B's newer link, marked with it, is booked
    `closed`; the pull request is still one row, task A's link, with its own age. Once any link is merged, the pull
    request ended and counts nowhere."""
    first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    made(ops, 1, 2 * DAY)
    rotate(ops, 2)
    _second, continuer = ops.session()
    assert resolve(ops, continuer, 2, aliases=aliases(1)) == (200, {"replayed": False})
    made(ops, 2, 3600)
    ended(ops, 2, "closed")
    assert rows(ops) == [(1, first, True)]
    assert first_page(ops)["counts"]["open"] == 1
    ended(ops, 2, "merged")
    page = first_page(ops)
    assert (page["items"], page["counts"]["open"], page["counts"]["stale"]) == ([], 0, 0)


def test_a_link_the_hub_reads_closed_and_open_again_counts_again(ops: Ops) -> None:
    """A link the conflict watch read `closed` hides nothing and is not counted; when the watch reads it open again
    (the pull request was reopened), it counts again: its age is the pull request's again, and a pull request whose
    links are all closed is not counted."""
    first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    made(ops, 1, 3 * DAY)
    rotate(ops, 2)
    second, continuer = ops.session()
    assert resolve(ops, continuer, 2, aliases=aliases(1)) == (200, {"replayed": False})
    made(ops, 2, 3600)
    kept(ops, 1, "closed")
    assert rows(ops) == [(2, second, False)]  # the age of the only link that has not ended
    kept(ops, 2, "closed")
    page = first_page(ops)
    assert (page["items"], page["counts"]["open"]) == ([], 0)
    kept(ops, 1, "clean")
    kept(ops, 2, "clean")
    assert rows(ops) == [(2, second, True)]  # the newer link, with the age of the first one again
    del first


def test_a_pull_request_continued_after_its_task_closed_shows_the_watched_link(ops: Ops) -> None:
    """Review 1 at 1a5c9094, finding 2: task T1 opened the pull request (link 1) and is closed; task T2 continues it
    under the new epoch (link 2, marked with link 1). The watch reads link 2 for T2 and no longer link 1, so the row,
    `counts`, `stale_people` and `open_people` take link 2's conflict and untold and T2's person, with the age of
    link 1."""
    scene, desk, hub = ops.scene, ops.desk, ops.hub
    first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    made(ops, 1, 5 * DAY)
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", first)
    rotate(ops, 2)
    second, continuer = ops.session()
    assert resolve(ops, continuer, 2, aliases=aliases(1)) == (200, {"replayed": False})
    made(ops, 2, 3600)
    desk.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", scene.reader.id, second)
    # a conflict on link 2 nobody was told of, past the bound of ADR-608; link 1 has no report at all
    desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, conflict_since, checked_at, polled_at)"
        " VALUES (%s, 2, %s, 'conflict', %s, %s, %s, %s)",
        scene.wg,
        tag(2),
        tag(2, 1),
        hub.clock() - timedelta(days=1),
        hub.clock(),
        hub.clock(),
    )
    page = first_page(ops)
    assert [(row["epoch"], row["task_id"], row["stale"], row["watch"]["state"]) for row in page["items"]] == [
        (2, second, True, "conflict")
    ]
    assert page["items"][0]["untold"] is not None
    assert page["items"][0]["person_id"] == scene.reader.id
    assert (page["counts"]["open"], page["counts"]["stale"]) == (1, 1)
    assert (page["counts"]["conflict"], page["counts"]["untold"]) == (1, 1)
    assert page["stale_people"] == [{"person_id": scene.reader.id, "count": 1}]
    assert page["open_people"] == [{"person_id": scene.reader.id, "count": 1}]
    mine = first_page(ops, person=scene.reader.id)
    assert [row["epoch"] for row in mine["items"]] == [2]
    assert (mine["counts"]["open"], mine["counts"]["conflict"], mine["counts"]["untold"]) == (1, 1, 1)


OPEN, WATCHED, ENDED, MARKED = 620, 3000, 3000, 100
"""The links of the plan below in the mix of a large workgroup: open ones, those only the conflict watch holds merged,
those with an outcome, and the open links marked with the one before them."""


def test_the_job_reads_the_links_of_a_pull_request_by_their_key_without_statistics(
    ops: Ops, migrated_db: HubDatabase
) -> None:
    """A table just filled, before the first statistics (its autovacuum is off): the planner expects few links in the
    workgroup. The job must find the links of a pull request by their key all the same (`same.members`, the index
    `pr_link_root`), never by reading every link for each one (ADR-1191)."""
    task, _session = ops.session()
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.pr_link SET (autovacuum_enabled = off)")
        # the fill is no statement of the hub, so it has no time limit
        admin.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at, outcome, outcome_at,"
            " outcome_seen_at) SELECT %s, 1, lpad(i::text, 42, '0') || 'A', %s, %s, now(),"
            " CASE WHEN i > %s THEN 'merged' END, CASE WHEN i > %s THEN now() END, CASE WHEN i > %s THEN now() END"
            " FROM generate_series(1, %s) i",
            (
                ops.scene.wg,
                task,
                ops.scene.writer.id,
                *[OPEN + WATCHED] * 3,
                OPEN + WATCHED + ENDED,
            ),
        )
    ops.desk.execute(
        "UPDATE hub.pr_link l SET same_epoch = 1, same_tag = lpad((i - 1)::text, 42, '0') || 'A'"
        " FROM generate_series(2, %s, 2) i WHERE l.wg_id = %s AND l.tag = lpad(i::text, 42, '0') || 'A'",
        2 * MARKED,
        ops.scene.wg,
    )
    wg = UUID(ops.scene.wg)
    keys = [(1, f"{number:042d}A") for number in range(1, linkstates.BATCH + 1)]
    params = linkstates._params(wg, keys)
    with ops.hub.pool.connection() as connection:
        found = connection.execute(linkstates._GROUPS, params, prepare=False).fetchall()
        ((plan,),) = connection.execute("EXPLAIN (FORMAT JSON) " + linkstates._GROUPS, params, prepare=False).fetchall()
    assert {(row[2], row[3]) for row in found} == set(keys)
    assert len({(row[0], row[1]) for row in found}) == linkstates.BATCH // 2  # each pair is one pull request
    with migrated_db.admin() as admin:
        statistics = "SELECT count(*) FROM pg_catalog.pg_stats WHERE schemaname = 'hub' AND tablename = 'pr_link'"
        assert admin.execute(statistics).fetchone() == (0,), "the table was analyzed: another state was planned"
    nodes, read = [plan[0]["Plan"]], {}
    while nodes:
        node = nodes.pop()
        nodes += node.get("Plans", [])
        if node.get("Relation Name") == "pr_link":
            read[node["Alias"]] = node.get("Index Cond") or node.get("Recheck Cond") or ""
    # the whole key: by the epoch alone the index would still give every link of that epoch
    [condition] = [value for alias, value in read.items() if alias.startswith("m")]
    assert "(COALESCE(same_epoch, epoch) = " in condition, read
    assert "(COALESCE(same_tag, tag) = " in condition, read


def test_the_job_reads_a_workgroup_newer_than_the_statistics_by_the_keys_of_its_links(
    ops: Ops, migrated_db: HubDatabase
) -> None:
    """The statistics know another workgroup only, so the planner takes a new one for empty. Each statement of the job
    that looks links up must use their whole key all the same (`linkstates._WG`), never read every link of the workgroup
    (ADR-1191; docs/platform/hub-call-inventory/V36.PR4393.md)."""
    task, _session = ops.session()
    new, now = uuid7(), datetime.now(UTC)
    insert = (
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)"
        " SELECT %s, 1, lpad(i::text, 42, '0') || 'A', %s, %s, now() FROM generate_series(1, %s) i"
    )
    with migrated_db.admin() as admin:
        for table in ("pr_link", "pr_link_state"):
            admin.execute(f"ALTER TABLE hub.{table} SET (autovacuum_enabled = off)")
        admin.execute(insert, (ops.scene.wg, task, ops.scene.writer.id, OPEN))
        admin.execute("ANALYZE hub.pr_link, hub.pr_link_state")
        admin.execute(insert, (new, task, ops.scene.writer.id, 20_000))  # too many for a plan that reads them all
    keys = [(1, f"{number:042d}A") for number in range(1, linkstates.BATCH + 1)]
    params = {**linkstates._params(UUID(new), keys), "now": now, "states": ["closed"] * len(keys)}
    with ops.hub.pool.connection() as connection:
        groups, _ends = linkstates._work_out(connection, UUID(new), keys, now, 90)
        rows = [row for group in groups for row, _version in group]
        assert {row.key for row in rows} == set(keys)
        values = {
            "wg": new,
            "whole": True,
            **{name: [getattr(row, name) for row in rows] for name in linkstates.COLUMNS},
        }
        for name, sql, given in (
            ("facts", linkstates._facts_sql(), params),
            ("groups", linkstates._GROUPS, params),
            ("kept", linkstates._KEPT, params),
            ("ended", linkstates._ended_sql(), params),
            ("left", linkstates._LEFT, params),
            ("make", linkstates._MAKE, params),
            ("lock", linkstates._LOCK.format(table="pr_link"), params),
            ("keep", linkstates._KEEP, values),
            ("settle", linkstates._settle_sql(), params),
        ):
            ((plan,),) = connection.execute("EXPLAIN (FORMAT JSON) " + sql, given, prepare=False).fetchall()
            nodes, conditions = [plan[0]["Plan"]], []
            while nodes:
                node = nodes.pop()
                nodes += node.get("Plans", [])
                looked_up = node.get("Relation Name") in ("pr_link", "pr_link_state") and "Scan" in node["Node Type"]
                if looked_up and node["Alias"].split("_")[0] in ("p", "s", "l", "x"):
                    conditions.append(node.get("Index Cond") or node.get("Recheck Cond") or "")
            assert conditions, name
            assert all("(tag = " in condition for condition in conditions), (name, conditions)
