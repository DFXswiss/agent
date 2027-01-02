"""U-HUB-contexts (logs and workspace copies): the hub stores no copy of code, also not encrypted (owner decision of
2026-12-12; ADR-080 and ADR-631, addenda). No route takes a log or a workspace copy - neither a new object, nor a chunk
of one a runner began before, nor its commit - and what the hub stored before stays (E-66): members still read a
complete log of their task; a device reads neither a log nor a workspace copy (03-api.md sections 4.6, 6.1)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.crypto import runlog
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from tests.platform.hub.agents.support import agent_client
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, Sealed, error
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

NOT_FOUND = (404, {"error": "not_found"})
CONFLICT = (409, {"error": "id_conflict"})
KIND_INVALID = (400, {"error": "request_invalid", "detail": {"pointers": ["/kind"]}})


def kinds(checkpoints: Checkpoints) -> dict[str, str]:
    rows = checkpoints.outbox.desk.rows("SELECT id::text, kind FROM hub.context_object")
    return {row[0]: row[1] for row in rows}


def objects(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    """Every object with its state, chunks and size, and every chunk: what the store holds."""
    desk = checkpoints.outbox.desk
    return [
        *desk.rows("SELECT id::text, kind, state, chunks, size FROM hub.context_object ORDER BY id"),
        *desk.rows("SELECT object_id::text, chunk_index FROM hub.context_chunk ORDER BY object_id, chunk_index"),
    ]


def read_log(checkpoints: Checkpoints, task: str, sealed: Sealed, client: Any = None) -> bytes:
    """The output of a complete log as a member reads it through the browser routes."""
    browser = client or checkpoints.scene.reader.browser
    found = browser.get(f"/v1/tasks/{task}/logs/{sealed.object_id}")
    assert found.status_code == 200, found.text
    body = found.json()
    chunks = []
    for index in range(int(body["manifest"]["chunks"])):
        chunk = browser.get(f"/v1/tasks/{task}/logs/{sealed.object_id}/chunks/{index}")
        assert chunk.status_code == 200, chunk.text
        chunks.append(chunk.json()["ct"])
    return runlog.open_log(
        WK,
        body["manifest"],
        body["sig"],
        checkpoints.outbox.device.identity.sig_public(),
        [b64u_decode(item) for item in chunks],
    )


# --- no new log and no workspace copy ---------------------------------------------------------------------------------


def test_no_route_takes_a_log_or_a_workspace_copy(checkpoints: Checkpoints) -> None:
    """A chunk of kind `log` or `workspace` is refused at `/kind` before anything is stored; the refusal is no quota
    refusal (no audit row `session.context_refused`)."""
    task, session = checkpoints.outbox.session()
    log = checkpoints.seal_log(task, session)
    copy = checkpoints.seal(task, session, [b"workspace.tar"])
    for sealed, kind in ((log, "log"), (copy, "workspace")):
        for index, chunk in enumerate(sealed.chunks):
            refused = checkpoints.put(sealed.object_id, index, session, chunk, kind=kind, extensions=NOT_CONTRACT)
            assert error(refused) == KIND_INVALID, kind
    unknown = {"session_id": session, "ct": b64u_encode(log.chunks[0]), "kind": "trace"}
    response = checkpoints.client().put(
        f"/v1/device/contexts/{new_id()}/chunks/0", json=unknown, extensions=NOT_CONTRACT
    )
    assert response.status_code == 400
    assert objects(checkpoints) == []
    assert audit_rows(checkpoints.outbox.desk, "session.context_refused") == []
    # a checkpoint (no kind, or `context`) is still taken
    checkpoint = checkpoints.seal(task, session)
    assert checkpoints.put(checkpoint.object_id, 0, session, checkpoint.chunks[0], kind="context").status_code == 200
    assert checkpoints.put(checkpoint.object_id, 1, session, checkpoint.chunks[1]).status_code == 200
    assert checkpoints.commit(checkpoint).status_code == 200
    assert kinds(checkpoints) == {checkpoint.object_id: "context"}


def test_an_upload_a_runner_began_before_is_never_completed(checkpoints: Checkpoints) -> None:
    """A log or a workspace copy a runner began to upload before 2026-12-12 takes no further chunk (`409 id_conflict`,
    also sent without a kind) and is never committed (`400 request_invalid` at `/kind`); it stays as it is (E-66)."""
    task, session = checkpoints.outbox.session()
    log = checkpoints.seal_log(task, session, b"x" * (runlog.CHUNK_BYTES + 1))
    copy = checkpoints.seal(task, session, [b"spec", b"workspace.tar"])
    for sealed, kind in ((log, "log"), (copy, "workspace")):
        begun = Sealed(sealed.object_id, sealed.manifest, sealed.sig, sealed.chunks[:1])
        checkpoints.stored(begun, kind=kind, complete=False)
    before = objects(checkpoints)
    for sealed in (log, copy):
        assert error(checkpoints.put(sealed.object_id, 1, session, sealed.chunks[1])) == CONFLICT
        assert error(checkpoints.put(sealed.object_id, 0, session, sealed.chunks[0])) == CONFLICT  # the stored one
        assert error(checkpoints.commit(sealed, extensions=NOT_CONTRACT)) == KIND_INVALID
    assert objects(checkpoints) == before
    assert audit_rows(checkpoints.outbox.desk, "session.context_saved") == []


# --- what was stored before -------------------------------------------------------------------------------------------


def test_a_log_stored_before_is_read_by_the_members(checkpoints: Checkpoints) -> None:
    hub, scene, desk = checkpoints.outbox.hub, checkpoints.scene, checkpoints.outbox.desk
    task, session = checkpoints.outbox.session()
    output = bytes(range(256)) * 1025 + b"tail"  # two chunks: one full piece of 256 KiB and the rest
    sealed = checkpoints.stored(checkpoints.seal_log(task, session, output, total=len(output) + 7))
    assert len(sealed.chunks) == 2
    agent = agent_client(hub, UUID(scene.reader.id))
    for client in (scene.writer.browser, scene.reader.browser, agent):
        found = client.get(f"/v1/tasks/{task}/logs/{sealed.object_id}")
        assert found.status_code == 200, found.text
        assert (found.json()["manifest"], found.json()["sig"]) == (sealed.manifest, sealed.sig)
        assert read_log(checkpoints, task, sealed, client) == output
    hub.flush_read_log()
    readers = {str(scene.writer.id), str(scene.reader.id)}
    for action in ("read.task.log", "read.task.log.chunk"):
        rows = audit_rows(desk, action)
        assert rows, action
        assert {str(row[1]) for row in rows} <= readers, action
    # a log is never a checkpoint: not listed, not offered to a device for a restore, not the device state's context
    assert scene.reader.browser.get(f"/v1/tasks/{task}/contexts").json() == {"contexts": [], "archives": []}
    client = checkpoints.client()
    assert client.get(f"/v1/device/contexts/{sealed.object_id}").status_code == 404
    assert client.get(f"/v1/device/contexts/{sealed.object_id}/chunks/0").status_code == 404
    item = next(row for row in client.get("/v1/device/state").json()["sessions"] if row["session_id"] == session)
    assert "context" not in item


def test_a_workspace_copy_stored_before_is_read_by_nobody(checkpoints: Checkpoints) -> None:
    """A workspace copy a hub took before 2026-12-12 stays stored (E-66) and no route names it: no device downloads
    it, it is no log of the task and no checkpoint."""
    scene = checkpoints.scene
    task, session = checkpoints.outbox.session()
    copy = checkpoints.stored(checkpoints.seal(task, session, [b"spec", b"workspace.tar"]), kind="workspace")
    for device in (checkpoints.outbox.device, scene.other_device):
        client = checkpoints.client(device)
        assert client.get(f"/v1/device/contexts/{copy.object_id}").status_code == 404
        assert client.get(f"/v1/device/contexts/{copy.object_id}/chunks/0").status_code == 404
    browser = scene.writer.browser
    assert error(browser.get(f"/v1/tasks/{task}/logs/{copy.object_id}")) == NOT_FOUND
    assert browser.get(f"/v1/tasks/{task}/contexts").json() == {"contexts": [], "archives": []}
    assert kinds(checkpoints) == {copy.object_id: "workspace"}


def test_the_read_routes_name_only_a_complete_log_of_the_task(checkpoints: Checkpoints) -> None:
    scene = checkpoints.scene
    task, session = checkpoints.outbox.session()
    other_task, other_session = checkpoints.outbox.session()
    log = checkpoints.logged(task, session)
    checkpoint = checkpoints.saved(task, session)
    foreign = checkpoints.logged(other_task, other_session)
    pending = checkpoints.stored(checkpoints.seal_log(task, session), complete=False)
    browser = scene.writer.browser

    def both(task_id: str, object_id: str) -> tuple[tuple[int, Any], tuple[int, Any]]:
        return (
            error(browser.get(f"/v1/tasks/{task_id}/logs/{object_id}")),
            error(browser.get(f"/v1/tasks/{task_id}/logs/{object_id}/chunks/0")),
        )

    for task_id, object_id in (
        (new_id(), log.object_id),  # an unknown task
        (task, checkpoint.object_id),  # a checkpoint
        (task, pending.object_id),  # an upload that never completed
        (task, foreign.object_id),  # another task's log
        (other_task, log.object_id),
        (task, new_id()),
    ):
        assert both(task_id, object_id) == (NOT_FOUND, NOT_FOUND), (task_id, object_id)
    assert error(browser.get(f"/v1/tasks/{task}/logs/{log.object_id}/chunks/1")) == NOT_FOUND
    loose: dict[str, Any] = {"extensions": NOT_CONTRACT}
    for path in (
        f"/v1/tasks/x/logs/{log.object_id}",
        f"/v1/tasks/{task}/logs/x",
        f"/v1/tasks/{task}/logs/{log.object_id}/chunks/01",
        f"/v1/tasks/{task}/logs/{log.object_id}/chunks/-1",
        f"/v1/tasks/{task}/logs/{log.object_id}/chunks/x",
    ):
        assert browser.get(path, **loose).status_code == 404, path
    # without `task:read` on the task's workgroup nothing is named (the read rule of `rights.require`)
    for client in (scene.stranger.browser, agent_client(checkpoints.outbox.hub, UUID(scene.stranger.id))):
        assert client.get(f"/v1/tasks/{task}/logs/{log.object_id}").status_code in (403, 404)
        assert client.get(f"/v1/tasks/{task}/logs/{log.object_id}/chunks/0").status_code in (403, 404)
    assert both(task, log.object_id)[0][0] == 200


def test_a_checkpoint_commit_prunes_no_log(checkpoints: Checkpoints) -> None:
    """The commit of a checkpoint prunes checkpoints only: every log stored before stays (E-66)."""
    task, session = checkpoints.outbox.session()
    logs = [checkpoints.logged(task, session) for _ in range(3)]
    first = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    second = checkpoints.saved(task, session)
    assert set(kinds(checkpoints)) == {*(log.object_id for log in logs), second.object_id}
    assert first.object_id not in kinds(checkpoints)
