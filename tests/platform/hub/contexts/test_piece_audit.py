"""The audit of the routes that take one sealed piece of an object (ADR-063 section 1, amendment of 2026-12-25): the
write log names the object and never the piece's position, so an upload is one row and one count whatever the size of
its pieces, and the row waits for its place in the chain instead of making the piece wait for the audit lock
(ADR-1191, `agent_hub.audit.readwait.PIECE_ROUTES`)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import verify_chain
from tests.platform.hub.attachments.test_attachments import put as put_attachment
from tests.platform.hub.attachments.test_attachments import seal as seal_attachment
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.core.test_read_log_wait import audit_lock_held, waiting_rows

CHECKPOINT, ATTACHMENT = (route for _method, route in readwait.PIECE_ROUTES)


def written(checkpoints: Checkpoints, route: str) -> list[tuple[Any, ...]]:
    """`(action, target kind, target, code)` of the write log's rows of `route` in the chain, in its order."""
    return checkpoints.outbox.desk.rows(
        "SELECT action, target_kind, target_id, detail->>'code' FROM hub.audit WHERE detail->>'route' = %s ORDER BY seq",
        route,
    )


def repeats(checkpoints: Checkpoints) -> dict[str, tuple[str, int]]:
    """Target -> `(the counted action, how often)` of the `audit.repeat` rows of objects."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT target_id, detail->>'action', (detail->>'repeats')::int FROM hub.audit"
        " WHERE action = 'audit.repeat' AND target_kind = 'object' AND detail->>'action' LIKE 'request.%'"
    )
    return {str(target): (str(action), int(count)) for target, action, count in rows}


def test_the_pieces_of_one_object_are_one_row_and_a_count(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    many = checkpoints.seal(task, session, [bytes([n]) for n in range(12)])
    few = checkpoints.seal(task, session, [b"a", b"b"])
    checkpoints.upload(many, session)
    checkpoints.upload(few, session)
    checkpoints.outbox.hub.flush_read_log()
    # two objects in one window never count as repeats of each other, though their pieces have the same positions
    assert written(checkpoints, CHECKPOINT) == [
        ("request.write", "object", many.object_id, "ok"),
        ("request.write", "object", few.object_id, "ok"),
    ]
    assert repeats(checkpoints) == {many.object_id: ("request.write", 11), few.object_id: ("request.write", 1)}


def test_a_refused_piece_names_its_object_beside_the_stored_ones(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session)
    checkpoints.upload(sealed, session)
    for index in (0, 1):  # other bytes at a stored position
        assert checkpoints.put(sealed.object_id, index, session, sealed.chunks[1 - index]).status_code == 409
    checkpoints.outbox.hub.flush_read_log()
    assert written(checkpoints, CHECKPOINT) == [
        ("request.write", "object", sealed.object_id, "ok"),
        ("request.refused", "object", sealed.object_id, "id_conflict"),
    ]


def test_the_pieces_of_an_attachment_are_one_row(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    file = seal_attachment(bytes(3 * 1024 * 1024))
    for index in range(len(file.chunks)):
        assert put_attachment(scene.writer.browser, scene.wg, file, index).status_code == 200
    checkpoints.outbox.hub.flush_read_log()
    assert written(checkpoints, ATTACHMENT) == [("request.write", "object", file.object_id, "ok")]
    assert repeats(checkpoints) == {file.object_id: ("request.write", len(file.chunks) - 1)}


@pytest.mark.parametrize("route", [CHECKPOINT, ATTACHMENT])
def test_a_piece_does_not_wait_for_the_audit_lock(checkpoints: Checkpoints, route: str) -> None:
    """The first piece of an object is answered while another transaction holds the lock; its row is committed by then
    and reaches the chain once the lock is free."""
    task, session = checkpoints.outbox.session()
    scene, pool = checkpoints.scene, checkpoints.outbox.hub.pool
    sealed, file = checkpoints.seal(task, session), seal_attachment()

    def send() -> int:
        if route == CHECKPOINT:
            return checkpoints.put(sealed.object_id, 0, session, sealed.chunks[0]).status_code
        return put_attachment(scene.writer.browser, scene.wg, file, 0).status_code

    with ThreadPoolExecutor(max_workers=1) as worker, audit_lock_held(pool):
        # a regression waits for the lock here: `result` fails after 10 s
        assert worker.submit(send).result(timeout=10) == 200
        assert [(action, chained) for _id, action, chained in waiting_rows(pool)] == [("request.write", None)]
        assert written(checkpoints, route) == []
    checkpoints.outbox.hub.flush_read_log()
    target = sealed.object_id if route == CHECKPOINT else file.object_id
    assert written(checkpoints, route) == [("request.write", "object", target, "ok")]
    with pool.connection() as connection:
        assert verify_chain(connection).ok
