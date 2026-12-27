"""The audit of the routes that take one sealed piece of an object (ADR-063 section 1, amendment of 2026-12-25): the
accepted pieces of an object are one row per window that names every position (`agent_hub.audit.pieces`), a refused
piece is a row of its own with its position (`agent_hub.http.writelog`), and none of them waits for the audit lock
(ADR-1191). The positions are committed with each piece, so a hub that stops loses none."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.attachments import store as attachments
from agent_hub.audit import pieces, readwait
from agent_hub.audit.chain import ACTING_AGENT, MAX_DETAIL_TEXT, verify_chain
from agent_hub.contexts import store as contexts
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http.readlog import READ_WINDOW_SECONDS, ReadLog
from tests.platform.hub.attachments.test_attachments import commit as commit_attachment
from tests.platform.hub.attachments.test_attachments import put as put_attachment
from tests.platform.hub.attachments.test_attachments import seal as seal_attachment
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.contexts.support import Checkpoints, Limits, Sealed
from tests.platform.hub.core.test_read_log_wait import audit_lock_held, waiting_rows
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.orgs.support import new_id

CHECKPOINT, ATTACHMENT = pieces.CHECKPOINT, pieces.ATTACHMENT


def written(checkpoints: Checkpoints, action: str = "request.write") -> list[tuple[str, dict[str, Any]]]:
    """`(the object, the detail without the request's constant fields)` of the rows `action` of both routes in the
    chain, in its order."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT target_kind, target_id, detail FROM hub.audit WHERE action = %s AND detail->>'route' = ANY(%s)"
        " ORDER BY seq",
        action,
        [CHECKPOINT, ATTACHMENT],
    )
    assert {row[0] for row in rows} <= {"object"}
    constant = ("method", "route", "status")
    return [(str(row[1]), {k: v for k, v in dict(row[2]).items() if k not in constant}) for row in rows]


def accepted(text: str, count: int, requests: int | None = None, **more: str) -> dict[str, Any]:
    """The detail of a row of accepted pieces at the standing clock of the suite."""
    at = "2026-11-21T12:00:00.123Z"
    found = {"code": "ok", "pieces": count, "positions": text, "requests": requests or count, "until": at, **more}
    return found


def put(checkpoints: Checkpoints, sealed: Sealed, session: str, *indexes: int) -> None:
    for index in indexes:
        response = checkpoints.put(sealed.object_id, index, session, sealed.chunks[index])
        assert response.status_code == 200, response.text


def sweep(checkpoints: Checkpoints) -> None:
    """One sweep as the hub's own task runs it: only what is over."""
    checkpoints.outbox.hub.app.state.hub.read_log.flush(all_windows=False)


def test_the_commit_writes_one_row_that_names_every_piece(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session, [bytes([n]) for n in range(12)])
    put(checkpoints, sealed, session, *range(12), 3, 3, 7)  # three identical pieces sent again
    assert written(checkpoints) == []  # nothing in the chain yet, everything committed beside it
    assert checkpoints.commit(sealed).status_code == 200
    assert written(checkpoints) == [(sealed.object_id, accepted("0-11", 12, 15, repeated="3x2,7x1"))]
    rows = checkpoints.outbox.desk.rows(
        "SELECT action, actor_kind, actor_id::text, device_id::text, org_id::text, wg_id::text, task_id::text,"
        " session_id::text, result FROM hub.audit WHERE target_id = %s ORDER BY seq",
        sealed.object_id,
    )
    device, scene = checkpoints.outbox.device.id, checkpoints.scene
    who = ("device", device, device, scene.org, scene.wg, task, session, "ok")
    assert rows == [("request.write", *who), ("session.context_saved", *who)]
    # the row is written once: neither a sweep nor the end of every window writes it again
    checkpoints.outbox.hub.clock.advance(READ_WINDOW_SECONDS)
    sweep(checkpoints)
    checkpoints.outbox.hub.flush_read_log()
    assert len(written(checkpoints)) == 1


def test_an_upload_that_is_never_committed_is_written_when_its_window_is_over(checkpoints: Checkpoints) -> None:
    """With gaps, a repeat and a second object in the same window whose pieces have the same positions."""
    task, session = checkpoints.outbox.session()
    clock = checkpoints.outbox.hub.clock
    one = checkpoints.seal(task, session, [bytes([n]) for n in range(9)])
    two = checkpoints.seal(task, session, [b"a", b"b", b"c"])
    put(checkpoints, one, session, 5, 0, 1)
    put(checkpoints, two, session, 0, 2)
    put(checkpoints, one, session, 8, 1)
    clock.advance(READ_WINDOW_SECONDS - 1)
    sweep(checkpoints)
    assert written(checkpoints) == []  # the window is not over
    clock.advance(1)
    sweep(checkpoints)
    assert written(checkpoints) == [
        (one.object_id, accepted("0-1,5,8", 4, 5, repeated="1x1")),
        (two.object_id, accepted("0,2", 2)),
    ]
    # the upload goes on: its next pieces are the next window, and the commit names only what no row named yet
    put(checkpoints, two, session, 1)
    assert checkpoints.commit(two).status_code == 200
    late = "2026-11-21T12:05:00.123Z"
    assert written(checkpoints)[2:] == [(two.object_id, {**accepted("1", 1), "until": late})]


def test_a_hub_that_stops_loses_no_position(checkpoints: Checkpoints) -> None:
    """The process that took the pieces is gone without a word (its read log is never asked again) or stops in order:
    another process writes the row, once, when the window is over."""
    task, session = checkpoints.outbox.session()
    pool, clock = checkpoints.outbox.hub.pool, checkpoints.outbox.hub.clock
    sealed = checkpoints.seal(task, session, [b"a", b"b", b"c", b"d"])
    put(checkpoints, sealed, session, 0, 1, 3)
    checkpoints.outbox.hub.app.state.hub.read_log.flush(final=True)  # what a stop does: it ends no window early
    assert written(checkpoints) == []
    clock.advance(READ_WINDOW_SECONDS)
    next_process, a_third = ReadLog(pool, clock=clock), ReadLog(pool, clock=clock)
    next_process.flush(all_windows=False)
    a_third.flush(all_windows=False)
    assert written(checkpoints) == [(sealed.object_id, accepted("0-1,3", 3))]


def test_a_refused_piece_is_a_row_of_its_own_with_its_position(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session)
    put(checkpoints, sealed, session, 0, 1)
    for index in (0, 1, 1):  # other bytes at a stored position, the second one twice
        assert checkpoints.put(sealed.object_id, index, session, sealed.chunks[1 - index]).status_code == 409
    assert checkpoints.put(sealed.object_id, "x1", session, sealed.chunks[0]).status_code == 404
    refused = [
        (sealed.object_id, {"code": "id_conflict", "piece": "0"}),
        (sealed.object_id, {"code": "id_conflict", "piece": "1"}),
        (sealed.object_id, {"code": "not_found", "piece": "x1"}),
    ]
    assert written(checkpoints, "request.refused") == refused  # at once, not at the end of a window
    checkpoints.outbox.hub.flush_read_log()
    assert written(checkpoints, "request.refused") == refused
    [(count, first)] = checkpoints.outbox.desk.rows(
        "SELECT (r.detail->>'repeats')::int, f.detail->>'piece' FROM hub.audit r JOIN hub.audit f"
        " ON f.seq = (r.detail->>'first_seq')::bigint WHERE r.action = 'audit.repeat'"
        " AND r.detail->>'action' = 'request.refused'"
    )
    assert (count, first) == (1, "1")
    # a refused piece is in no row of the accepted ones
    assert written(checkpoints) == [(sealed.object_id, accepted("0-1", 2))]


def test_a_piece_refused_for_a_quota_names_its_position(checkpoints: Checkpoints, limits: Limits) -> None:
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session)
    limits(context_max_object_bytes=len(sealed.chunks[0]))
    put(checkpoints, sealed, session, 0)
    assert checkpoints.put(sealed.object_id, 1, session, sealed.chunks[1]).status_code == 413
    rows = checkpoints.outbox.desk.rows(
        "SELECT target_id, detail->>'reason', (detail->>'piece')::int FROM hub.audit"
        " WHERE action = 'session.context_refused'"
    )
    assert rows == [(sealed.object_id, "quota_exceeded", 1)]


def test_a_refused_commit_leaves_the_pieces_to_the_next_one(checkpoints: Checkpoints) -> None:
    """The row and the commit are one transaction: a commit that is refused writes neither."""
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session, [b"a", b"b", b"c"])
    put(checkpoints, sealed, session, 0, 2)
    assert checkpoints.commit(sealed).status_code == 400
    assert written(checkpoints) == []
    put(checkpoints, sealed, session, 1)
    assert checkpoints.commit(sealed).status_code == 200
    assert written(checkpoints) == [(sealed.object_id, accepted("0-2", 3))]


def test_the_pieces_of_an_attachment(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    file = seal_attachment(bytes(3 * 1024 * 1024))
    count = len(file.chunks)
    for index in (*range(count), 0):
        assert put_attachment(scene.writer.browser, scene.wg, file, index).status_code == 200
    assert commit_attachment(scene.writer.browser, scene.wg, file).status_code == 200
    assert written(checkpoints) == [(file.object_id, accepted(f"0-{count - 1}", count, count + 1, repeated="0x1"))]
    # an identical piece after the commit opens a window of its own, which the sweep writes
    assert put_attachment(scene.writer.browser, scene.wg, file, 1).json() == {"replayed": True}
    checkpoints.outbox.hub.clock.advance(READ_WINDOW_SECONDS)
    sweep(checkpoints)
    assert written(checkpoints)[1:] == [(file.object_id, accepted("1", 1))]


def rows_of(checkpoints: Checkpoints, object_id: str) -> list[tuple[Any, ...]]:
    """`(route, session, positions, requests, repeated)` of the rows of accepted pieces under an object ID."""
    return checkpoints.outbox.desk.rows(
        "SELECT detail->>'route', session_id::text, detail->>'positions', (detail->>'requests')::int,"
        " detail->>'repeated' FROM hub.audit WHERE action = 'request.write' AND target_id = %s ORDER BY seq",
        object_id,
    )


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("same_session", [True, False])
def test_the_id_of_a_pruned_checkpoint_names_another_one(
    checkpoints: Checkpoints, same_session: bool, committed: bool
) -> None:
    """A piece of a complete checkpoint comes again, the checkpoint is pruned and the device gives its ID to another
    checkpoint, all before a sweep: every row names the session and the pieces of its own checkpoint, and other content
    at the same position is no repeat."""
    task, session = checkpoints.outbox.session()
    old = checkpoints.saved(task, session)
    put(checkpoints, old, session, 1)
    checkpoints.saved(task, session)  # a newer one: the old one is pruned
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.context_object WHERE id = %s", old.object_id) == []
    if not same_session:
        task, session = checkpoints.outbox.session()
    other = checkpoints.seal(task, session, [b"x", b"y", b"z"])
    signed = other.resigned(checkpoints.outbox.device, object=old.object_id)
    new = replace(signed, object_id=old.object_id)
    put(checkpoints, new, session, 0, 1, 2, 2)
    if committed:
        assert checkpoints.commit(new).status_code == 200
    else:
        checkpoints.outbox.hub.clock.advance(READ_WINDOW_SECONDS)
        sweep(checkpoints)
    first = str(old.manifest["session"])
    assert (first == session) is same_session
    assert rows_of(checkpoints, old.object_id) == [
        (CHECKPOINT, first, "0-1", 2, None),
        (CHECKPOINT, first, "1", 1, None),
        (CHECKPOINT, session, "0-2", 4, "2x1"),
    ]


def test_the_id_of_an_expired_attachment_names_another_one(checkpoints: Checkpoints) -> None:
    """No sweep wrote the window of the abandoned upload before its ID came again."""
    scene, hub = checkpoints.scene, checkpoints.outbox.hub
    file = seal_attachment(bytes(2 * 1024 * 1024))
    assert put_attachment(scene.writer.browser, scene.wg, file, 0).status_code == 200
    hub.clock.advance(attachments.STALE_UPLOAD.total_seconds() + 1)
    with transaction(hub.pool) as connection:
        assert attachments.expire(connection, hub.clock()) == 1
    for index in range(len(file.chunks)):
        assert put_attachment(scene.writer.browser, scene.wg, file, index).json() == {"replayed": False}
    assert commit_attachment(scene.writer.browser, scene.wg, file).status_code == 200
    last = len(file.chunks) - 1
    assert rows_of(checkpoints, file.object_id) == [
        (ATTACHMENT, None, "0", 1, None),
        (ATTACHMENT, None, f"0-{last}", last + 1, None),
    ]


def test_a_checkpoint_and_an_attachment_with_one_id(checkpoints: Checkpoints) -> None:
    """The commit of the one leaves the window of the other to its own commit, in both directions."""
    task, session = checkpoints.outbox.session()
    scene = checkpoints.scene
    for attachment_first in (True, False):
        sealed = checkpoints.seal(task, session)
        file = replace(seal_attachment(), object_id=sealed.object_id)
        checkpoint_row = (CHECKPOINT, session, "0-1", 2, None)
        attachment_row = (ATTACHMENT, None, "0", 1, None)
        put(checkpoints, sealed, session, 0)
        assert put_attachment(scene.writer.browser, scene.wg, file, 0).status_code == 200
        put(checkpoints, sealed, session, 1)
        if attachment_first:
            assert commit_attachment(scene.writer.browser, scene.wg, file).status_code == 200
            assert rows_of(checkpoints, sealed.object_id) == [attachment_row]
            assert checkpoints.commit(sealed).status_code == 200
            assert rows_of(checkpoints, sealed.object_id) == [attachment_row, checkpoint_row]
        else:
            assert checkpoints.commit(sealed).status_code == 200
            assert rows_of(checkpoints, sealed.object_id) == [checkpoint_row]
            assert commit_attachment(scene.writer.browser, scene.wg, file).status_code == 200
            assert rows_of(checkpoints, sealed.object_id) == [checkpoint_row, attachment_row]


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("route", [CHECKPOINT, ATTACHMENT])
def test_the_row_names_the_earliest_and_the_latest_request(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, route: str, committed: bool
) -> None:
    """Two workers at once: the request that came first is held after its time was taken and stores its piece after the
    one that came 2 s later. The row still names the time of both, whoever writes it."""
    task, session = checkpoints.outbox.session()
    scene, clock = checkpoints.scene, checkpoints.outbox.hub.clock
    sealed, file = checkpoints.seal(task, session), seal_attachment(bytes(2 * 1024 * 1024))
    last = 1 if route == CHECKPOINT else len(file.chunks) - 1
    store: Any = contexts if route == CHECKPOINT else attachments
    came, go, put_chunk = threading.Event(), threading.Event(), store.put_chunk

    def held(*args: Any, **more: Any) -> bool:
        if more["index"] == 0:
            came.set()
            assert go.wait(10)
        return bool(put_chunk(*args, **more))

    def send(index: int) -> int:
        if route == CHECKPOINT:
            return checkpoints.put(sealed.object_id, index, session, sealed.chunks[index]).status_code
        return put_attachment(scene.writer.browser, scene.wg, file, index).status_code

    monkeypatch.setattr(store, "put_chunk", held)
    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(send, 0)
        try:
            assert came.wait(10)
            clock.advance(2)
            assert [send(index) for index in range(1, last + 1)] == [200] * last
        finally:
            go.set()
        assert first.result(timeout=10) == 200
    if not committed:
        clock.advance(READ_WINDOW_SECONDS)
        sweep(checkpoints)
    elif route == CHECKPOINT:
        assert checkpoints.commit(sealed).status_code == 200
    else:
        assert commit_attachment(scene.writer.browser, scene.wg, file).status_code == 200
    target = sealed.object_id if route == CHECKPOINT else file.object_id
    rows = checkpoints.outbox.desk.rows(
        "SELECT at, detail->>'until', detail->>'positions', (detail->>'requests')::int FROM hub.audit"
        " WHERE action = 'request.write' AND target_id = %s",
        target,
    )
    assert rows == [(FIXED_NOW, format_time(FIXED_NOW + timedelta(seconds=2)), f"0-{last}", last + 1)]


@pytest.mark.parametrize("route", [CHECKPOINT, ATTACHMENT])
def test_no_piece_waits_for_the_audit_lock(checkpoints: Checkpoints, route: str) -> None:
    """The first piece, the next one and a refused one are answered while another transaction holds the lock. The
    refused one's row is committed by then and waits for its place; so does the row of the accepted ones when a sweep
    finds the lock held."""
    task, session = checkpoints.outbox.session()
    scene, hub = checkpoints.scene, checkpoints.outbox.hub
    sealed, file = checkpoints.seal(task, session), seal_attachment(bytes(2 * 1024 * 1024))
    log = hub.app.state.hub.read_log

    def send(index: int, ct: bytes | None = None) -> int:
        if route == CHECKPOINT:
            return checkpoints.put(sealed.object_id, index, session, ct or sealed.chunks[index]).status_code
        return put_attachment(scene.writer.browser, scene.wg, file, index, ct).status_code

    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub.pool):
        # a regression waits for the lock here: `result` fails after 10 s
        assert worker.submit(send, 0).result(timeout=10) == 200
        assert worker.submit(send, 1).result(timeout=10) == 200
        assert waiting_rows(hub.pool) == []  # the positions of accepted pieces are in their window
        assert worker.submit(send, 0, bytes(40)).result(timeout=10) == 409
        assert [(action, chained) for _id, action, chained in waiting_rows(hub.pool)] == [("request.refused", None)]
        hub.clock.advance(READ_WINDOW_SECONDS)
        worker.submit(log.flush, all_windows=False).result(timeout=10)
        assert [action for _id, action, _seq in waiting_rows(hub.pool)] == ["request.refused", "request.write"]
        assert written(checkpoints) == written(checkpoints, "request.refused") == []
    log.flush(all_windows=False)
    target = sealed.object_id if route == CHECKPOINT else file.object_id
    assert written(checkpoints) == [(target, accepted("0-1", 2))]
    assert written(checkpoints, "request.refused") == [(target, {"code": "id_conflict", "piece": "0"})]
    with hub.pool.connection() as connection:
        assert verify_chain(connection).ok


def upload_of(checkpoints: Checkpoints, object_id: UUID) -> pieces.Upload:
    """An upload of the scene's writer under `object_id`, of which no object exists."""
    scene = checkpoints.scene
    return pieces.Upload(
        route=ATTACHMENT,
        object_id=object_id,
        actor_kind="user",
        actor_id=UUID(scene.writer.id),
        org_id=UUID(scene.org),
        wg_id=UUID(scene.wg),
    )


@pytest.fixture
def record(checkpoints: Checkpoints) -> Callable[..., UUID]:
    """Record accepted positions of an object without the object itself (`pieces.record`), each in its transaction."""

    def run(*indexes: int, object_id: UUID | None = None) -> UUID:
        found = object_id or UUID(new_id())
        for index in indexes:
            with transaction(checkpoints.outbox.hub.pool) as connection:
                pieces.record(connection, upload_of(checkpoints, found), index, FIXED_NOW)
        return found

    return run


def windows(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    """`(positions, requests, written)` of every committed window."""
    return checkpoints.outbox.desk.rows(
        "SELECT positions, requests, written_at IS NOT NULL FROM hub.audit_piece_window ORDER BY id"
    )


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("route", [CHECKPOINT, ATTACHMENT])
def test_two_pieces_at_once_are_one_row(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, route: str, committed: bool
) -> None:
    """The first two pieces of an object, both transactions open: the first one has recorded its position and is held
    before its commit, the second one waits in the database. Both are in one window, and its row is written once."""
    task, session = checkpoints.outbox.session()
    scene, hub = checkpoints.scene, checkpoints.outbox.hub
    sealed, file = checkpoints.seal(task, session), seal_attachment(bytes(2 * 1024 * 1024))
    target, last = (sealed.object_id, 1) if route == CHECKPOINT else (file.object_id, len(file.chunks) - 1)
    recorded, go, record_piece = threading.Event(), threading.Event(), pieces.record

    def held(connection: Any, upload: pieces.Upload, index: int, *args: Any, **more: Any) -> None:
        record_piece(connection, upload, index, *args, **more)
        if index == 0:
            recorded.set()
            assert go.wait(10)

    def send(index: int) -> int:
        if route == CHECKPOINT:
            return checkpoints.put(sealed.object_id, index, session, sealed.chunks[index]).status_code
        return put_attachment(scene.writer.browser, scene.wg, file, index).status_code

    monkeypatch.setattr(pieces, "record", held)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(send, 0)
        try:
            assert recorded.wait(10)
            second = workers.submit(send, 1)
            until_waiting(hub.pool, what="the second piece")
            assert windows(checkpoints) == []  # neither transaction is committed
        finally:
            go.set()
        assert (first.result(timeout=10), second.result(timeout=10)) == (200, 200)
    assert windows(checkpoints) == [("{[0,2)}", 2, False)]
    assert [send(index) for index in range(2, last + 1)] == [200] * (last - 1)
    if committed and route == CHECKPOINT:
        assert checkpoints.commit(sealed).status_code == 200
    elif committed:
        assert commit_attachment(scene.writer.browser, scene.wg, file).status_code == 200
    hub.clock.advance(READ_WINDOW_SECONDS)
    sweep(checkpoints)
    sweep(checkpoints)
    assert written(checkpoints) == [(target, accepted(f"0-{last}", last + 1))]


@pytest.mark.parametrize("earlier", [(), (7,)], ids=["opens the window", "joins a window"])
@pytest.mark.parametrize("index", [1, 0], ids=["another position", "the same position"])
def test_two_transactions_on_the_row_of_one_window(
    checkpoints: Checkpoints, record: Callable[..., UUID], index: int, earlier: tuple[int, ...]
) -> None:
    """Without the object, whose row two requests wait for before they reach their window: the second transaction waits
    for the first one at the window itself, whether that one opened the window or joined it, and loses no count."""
    pool = checkpoints.outbox.hub.pool
    target = record(*earlier)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with transaction(pool) as connection:
            pieces.record(connection, upload_of(checkpoints, target), 0, FIXED_NOW)
            second = worker.submit(record, index, object_id=target)
            until_waiting(pool, what="the second transaction")
        assert second.result(timeout=10) == target
    assert len(windows(checkpoints)) == 1
    checkpoints.outbox.hub.flush_read_log()
    checkpoints.outbox.hub.flush_read_log()
    positions = ",".join([f"0-{index}" if index else "0", *map(str, earlier)])
    again = {} if index else {"repeated": "0x1"}
    count = 1 + index + len(earlier)
    assert written(checkpoints) == [(str(target), accepted(positions, count, 2 + len(earlier), **again))]


NOTHING_WAITS = {"waiting": 0, "more": False, "oldest_at": None}


def reads_waiting(checkpoints: Checkpoints) -> dict[str, Any]:
    """What the audit verification tells an admin of the organization about records that are not in the chain yet."""
    response = checkpoints.scene.admin.browser.get(f"/v1/orgs/{checkpoints.scene.org}/audit/verify")
    assert response.status_code == 200, response.text
    return dict(response.json()["reads_waiting"])


def test_the_verification_names_the_windows_a_failing_sweep_left_unwritten(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A window is over at 300 s, not before. While its row is not written, the verification counts it with the time
    its row will have, and no longer once a sweep wrote it."""
    task, session = checkpoints.outbox.session()
    clock = checkpoints.outbox.hub.clock
    one, two = checkpoints.seal(task, session), checkpoints.seal(task, session)

    def broken(*_args: object, **_more: object) -> None:
        raise RuntimeError("the row cannot be stored")

    with monkeypatch.context() as patched:
        patched.setattr(pieces, "try_append_audits", broken)
        put(checkpoints, one, session, 0, 1)
        clock.advance(10)
        put(checkpoints, two, session, 0)
        clock.advance(READ_WINDOW_SECONDS - 11)
        sweep(checkpoints)
        assert reads_waiting(checkpoints) == NOTHING_WAITS  # both windows are open
        clock.advance(1)
        sweep(checkpoints)
        assert "writing the rows of accepted pieces failed" in caplog.text
        assert written(checkpoints) == []
        oldest = {"more": False, "oldest_at": format_time(FIXED_NOW)}
        assert reads_waiting(checkpoints) == {"waiting": 1, **oldest}
        clock.advance(10)
        assert reads_waiting(checkpoints) == {"waiting": 2, **oldest}
    sweep(checkpoints)
    assert [target for target, _detail in written(checkpoints)] == [one.object_id, two.object_id]
    assert reads_waiting(checkpoints) == NOTHING_WAITS


def test_the_verification_counts_a_window_and_its_stored_row_once(checkpoints: Checkpoints) -> None:
    """While the audit lock is held a sweep moves the record from the window to `hub.audit_read_wait`: it waits as one
    before and after."""
    task, session = checkpoints.outbox.session()
    hub = checkpoints.outbox.hub
    put(checkpoints, checkpoints.seal(task, session), session, 0)
    assert reads_waiting(checkpoints) == NOTHING_WAITS  # and opens this read's own window before the lock is held
    waits = {"waiting": 1, "more": False, "oldest_at": format_time(FIXED_NOW)}
    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(hub.pool):
        hub.clock.advance(READ_WINDOW_SECONDS)
        assert worker.submit(reads_waiting, checkpoints).result(timeout=10) == waits
        worker.submit(sweep, checkpoints).result(timeout=10)
        assert [action for _id, action, _seq in waiting_rows(hub.pool)] == ["request.write"]
        assert worker.submit(reads_waiting, checkpoints).result(timeout=10) == waits
    sweep(checkpoints)
    assert len(written(checkpoints)) == 1
    assert reads_waiting(checkpoints) == NOTHING_WAITS


def test_a_window_with_many_gaps_or_repeats_ends_early(
    checkpoints: Checkpoints, record: Callable[..., UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The texts of a row always fit an audit detail, whatever positions an upload names: a window that is full is
    written by the next sweep, long before its time, and the next piece opens another one. No position is lost."""
    monkeypatch.setattr(pieces, "BATCH", 1)  # and a sweep goes on until every window that is over is written
    gaps = [999_998 - 3 * n for n in range(pieces.MAX_PARTS)]
    both = [index for low in gaps for index in (low, low + 1)]
    one = record(*both, 5)
    two = record(*gaps, *gaps, 6)
    sweep(checkpoints)
    texts = [detail for _target, detail in written(checkpoints)]
    assert all(len(str(value)) <= MAX_DETAIL_TEXT for detail in texts for value in detail.values())
    checkpoints.outbox.hub.flush_read_log()

    def named(target: UUID, key: str) -> list[int]:
        found: list[int] = []
        for object_id, detail in written(checkpoints):
            for part in detail.get(key, "").split(",") if object_id == str(target) and detail.get(key) else []:
                low, _, high = part.partition("x")[0].partition("-")
                found.extend(range(int(low), int(high or low) + 1))
        return sorted(found)

    assert named(one, "positions") == sorted([*both, 5])
    assert len([1 for target, _detail in written(checkpoints) if target == str(one)]) > 1
    # the sixteenth range ended the first window of `two`, so the second pass of the same positions is a window more
    assert named(two, "positions") == sorted([*gaps, *gaps, 6])


def test_a_window_with_many_repeats_ends_early(checkpoints: Checkpoints, record: Callable[..., UUID]) -> None:
    again = range(pieces.MAX_PARTS)
    target = record(*range(20), *again, 19)
    sweep(checkpoints)
    repeated = ",".join(f"{index}x1" for index in again)
    count = 20 + pieces.MAX_PARTS
    assert written(checkpoints) == [(str(target), accepted("0-19", 20, count, repeated=repeated))]
    checkpoints.outbox.hub.flush_read_log()
    assert written(checkpoints)[1:] == [(str(target), accepted("19", 1))]


def test_the_commit_writes_the_windows_of_its_own_agent_only(
    checkpoints: Checkpoints, record: Callable[..., UUID]
) -> None:
    """A person sends pieces and an agent of theirs commits: the row of the person's pieces never names the agent."""
    pool, agent = checkpoints.outbox.hub.pool, UUID(new_id())
    target = record(0, 1)
    token = ACTING_AGENT.set(agent)
    try:
        record(2, object_id=target)
        with transaction(pool) as connection:
            [row] = pieces.due_at_commit(connection, ATTACHMENT, target, FIXED_NOW)
        assert (row.agent_id, row.detail["positions"]) == (agent, "2")
    finally:
        ACTING_AGENT.reset(token)
    checkpoints.outbox.hub.flush_read_log()
    rows = checkpoints.outbox.desk.rows(
        "SELECT agent_id, detail->>'positions' FROM hub.audit WHERE target_id = %s", str(target)
    )
    assert rows == [(None, "0-1")]


def test_a_failed_sweep_keeps_the_pieces(
    checkpoints: Checkpoints,
    record: Callable[..., UUID],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = record(0, 1, 2)

    def broken(*_args: object, **_more: object) -> None:
        raise RuntimeError("the row cannot be stored")

    with monkeypatch.context() as patched:
        patched.setattr(pieces, "try_append_audits", broken)
        checkpoints.outbox.hub.flush_read_log()
    assert "writing the rows of accepted pieces failed" in caplog.text
    assert written(checkpoints) == []
    checkpoints.outbox.hub.flush_read_log()
    assert written(checkpoints) == [(str(target), accepted("0-2", 3))]


def test_the_routes_are_those_of_the_write_log() -> None:
    assert {("PUT", CHECKPOINT), ("PUT", ATTACHMENT)} == set(readwait.PIECE_ROUTES)
