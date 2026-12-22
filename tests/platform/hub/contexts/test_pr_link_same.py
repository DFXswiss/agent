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
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.contexts import same, store
from agent_hub.crypto import context
from agent_hub.operations import limits
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, error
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
    """The first page of the workgroup's open list (the page `/o/<org>/pulls` reads), with its figures."""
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
    first, creator = ops.session()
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
    page = first_page(ops)
    assert [(row["epoch"], row["tag"], row["task_id"], row["stale"]) for row in page["items"]] == [
        (1, tag(1), first, True)
    ]
    assert page["counts"]["open"] == 1
    assert page["counts"]["stale"] == 1
    assert page["counts"]["conflict"] == 1
    person = owner(ops, first)
    assert page["stale_people"] == [{"person_id": person, "count": 1}]
    assert page["open_people"] == [{"person_id": person, "count": 1}]
    # the same with the person's filter
    mine = first_page(ops, person=person)
    assert [row["tag"] for row in mine["items"]] == [tag(1)]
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
    assert [(row["epoch"], row["task_id"], row["stale"]) for row in after["items"]] == [(1, first, True)]
    assert (after["counts"]["open"], after["counts"]["stale"]) == (1, 1)
    assert error(scene.writer.browser.post(same_path, json=places)) == (200, {"changed": 0})
    assert [(row[0], row[2], row[3]) for row in audit_rows(desk, same.SAME)] == [
        ("user", tag(2), {"epoch": 2, "same_epoch": 1, "same_tag": tag(1)})
    ]
    del second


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
    assert [row["epoch"] for row in first_page(ops)["items"]] == [1]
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
    assert [row["epoch"] for row in first_page(ops)["items"]] == [2]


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


def test_the_untold_figure_counts_the_counted_link_only(ops: Ops) -> None:
    """`untold` of `counts` reads the same counted links as the rows (`store.untold_count_of` over `same.counted`)."""
    hub, wg = ops.hub, UUID(ops.scene.wg)
    _first, creator = ops.session()
    assert link(ops, creator, 1) == (200, {"replayed": False})
    rotate(ops, 2)
    _second, continuer = ops.session()
    assert resolve(ops, continuer, 2) == (200, {"replayed": False})
    hub.clock.advance(30 * DAY)  # past the bound of ADR-608 for both links (neither was read by the watch)
    with hub.pool.connection() as connection:
        before = store.untold_count_of(connection, wg, now=hub.clock(), person=None)
    assert before == 2
    with hub.pool.connection() as connection, connection.transaction():
        same.record(connection, wg, [(1, tag(1)), (2, tag(2))])
    with hub.pool.connection() as connection:
        assert store.untold_count_of(connection, wg, now=hub.clock(), person=None) == 1
