"""U-HUB-contexts (final archives): the final archive of a subagent's session at the hub (ADR-5806 step 4,
`agent_hub.contexts.archives`): its upload through the routes of a checkpoint, what it is kept by, the limit of one
object, the state a device reports and the read of `GET /v1/tasks/{task}/contexts`."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.contexts import archives, device_state, store
from agent_hub.contexts import outbox as handlers
from agent_hub.crypto.encoding import format_time
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.device.access import device_view
from agent_hub.errors import HubError
from agent_hub.sessions import transitions
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor as Author
from agent_hub.sessions.taskstate import lock_task
from agent_hub.storage import contexts as retention
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, Limits, error
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.storage.test_narrowed_archives import directory
from tests.platform.hub.tasks.support import audit_rows

NOTHING = {"state": None, "reason": None, "unsaved": None, "object_id": None, "at": None}
REASON = "export_refused:error=state_conflict:cause=unknown"


def child_of(
    checkpoints: Checkpoints,
    task: str,
    parent: str,
    *,
    state: str = "stopped",
    device: Actor | None = None,
    retry_of: str | None = None,
) -> str:
    """A subagent's session of `task` below `parent` on the device, created now on the hub clock."""
    desk, child = checkpoints.outbox.desk, new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at, retry_of) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s)",
        child,
        task,
        desk.org,
        desk.wg,
        desk.scene.writer.id,
        (device or checkpoints.outbox.device).id,
        parent,
        state,
        desk.hub.clock(),
        retry_of,
    )
    return child


def kept(checkpoints: Checkpoints, session: str) -> dict[str, Any]:
    """The archive columns of the session's row in the form of the read."""
    row = checkpoints.outbox.desk.rows(
        "SELECT archive_state, archive_reason, archive_unsaved, archive_object_id::text, archive_at FROM hub.session"
        " WHERE id = %s",
        session,
    )[0]
    at = None if row[4] is None else format_time(row[4])
    return {"state": row[0], "reason": row[1], "unsaved": row[2], "object_id": row[3], "at": at}


def read(checkpoints: Checkpoints, task: str) -> dict[str, Any]:
    response = checkpoints.scene.reader.browser.get(f"/v1/tasks/{task}/contexts")
    assert response.status_code == 200, response.text
    return dict(response.json())


def objects(checkpoints: Checkpoints) -> set[str]:
    return {str(row[0]) for row in checkpoints.outbox.desk.rows("SELECT id FROM hub.context_object")}


def report(checkpoints: Checkpoints, seq: int, session: str | None, **detail: Any) -> Any:
    extra = {} if session is None else {"session_id": session}
    return checkpoints.outbox.audit(seq, handlers.SESSION_ARCHIVE, detail, **extra)


def test_the_hub_announces_the_archive_of_a_subagent() -> None:
    assert device_state.API == 5


def test_the_archive_of_a_subagent_is_uploaded_and_committed_like_a_checkpoint(checkpoints: Checkpoints) -> None:
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    task, parent = checkpoints.outbox.session()
    child = child_of(checkpoints, task, parent)
    assert kept(checkpoints, child) == NOTHING
    sealed = checkpoints.seal(task, child)
    checkpoints.upload(sealed, child)
    assert kept(checkpoints, child) == NOTHING  # an upload in progress is no archive yet
    clock.advance(2)
    completed = format_time(clock())
    assert error(checkpoints.commit(sealed)) == (200, {"completed_at": completed, "replayed": False})
    complete = {"state": "complete", "reason": None, "unsaved": None, "object_id": sealed.object_id, "at": completed}
    assert kept(checkpoints, child) == complete
    clock.advance(2)
    assert error(checkpoints.commit(sealed)) == (200, {"completed_at": completed, "replayed": True})
    assert kept(checkpoints, child) == complete  # a replay writes nothing again
    assert kept(checkpoints, parent) == NOTHING
    assert audit_rows(desk, "session.context_saved") == [
        (
            "device",
            UUID(checkpoints.outbox.device.id),
            sealed.object_id,
            {"chunks": 2, "size": sealed.manifest["size"], "pruned": 0},
        )
    ]
    # any device of the workgroup reads the archive by its object, as it reads a checkpoint
    client = checkpoints.client(checkpoints.scene.other_device)
    assert client.get(f"/v1/device/contexts/{sealed.object_id}").json()["manifest"] == sealed.manifest
    assert client.get(f"/v1/device/contexts/{sealed.object_id}/chunks/0").status_code == 200
    # it is read as the archive of its session, never as a checkpoint of the task
    assert read(checkpoints, task) == {
        "contexts": [],
        "archives": [{"session_id": child, "retry_of": None, "session_state": "stopped", **complete}],
    }
    with desk.hub.pool.connection() as connection:
        assert store.newest(connection, task) is None


def test_only_the_device_of_the_subagent_uploads_its_archive(checkpoints: Checkpoints) -> None:
    """A child may run on another device than its parent: the device it ran on uploads, the parent's device does not."""
    other = checkpoints.scene.other_device
    forbidden = (403, {"error": "forbidden"})
    task, parent = checkpoints.outbox.session()
    away = child_of(checkpoints, task, parent, device=other)
    sealed = checkpoints.seal(task, away, device=other)
    assert error(checkpoints.put(sealed.object_id, 0, away, sealed.chunks[0])) == forbidden
    checkpoints.upload(sealed, away, other)
    assert error(checkpoints.commit(sealed)) == forbidden
    assert checkpoints.commit(sealed, other).status_code == 200
    assert kept(checkpoints, away)["state"] == "complete"
    # the callers that take main sessions only still refuse a subagent's session
    desk, device = checkpoints.outbox.desk, checkpoints.outbox.device
    with desk.hub.pool.connection() as connection:
        view = device_view(connection, other.id, desk.hub.config.platform_root_key)
        with pytest.raises(HubError) as refused:
            store.own_session(connection, view, UUID(other.id), away)
        assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/session_id"]})
        assert store.own_session(connection, view, UUID(other.id), away, main=False).session_id == UUID(away)
        assert archives.is_child(connection, UUID(away))
        assert not archives.is_child(connection, UUID(parent))
        assert not archives.is_child(connection, UUID(new_id()))
    assert device.id != other.id


def test_an_archive_is_kept_per_conversation_and_never_displaces_a_checkpoint(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    limits(context_keep=1)
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    task, parent = checkpoints.outbox.session()
    main = checkpoints.saved(task, parent).object_id
    clock.advance(1)
    first = child_of(checkpoints, task, parent)
    clock.advance(1)
    second = child_of(checkpoints, task, parent)
    pending = checkpoints.seal(task, first)
    checkpoints.put(pending.object_id, 0, first, pending.chunks[0])
    one = checkpoints.saved(task, first).object_id
    other = checkpoints.saved(task, second).object_id
    # one task holds its checkpoint and one archive per subagent
    assert objects(checkpoints) == {main, pending.object_id, one, other}
    assert read(checkpoints, task)["contexts"][0]["object_id"] == main
    assert [row["object_id"] for row in read(checkpoints, task)["archives"]] == [other, one]
    # a later archive of the same subagent replaces its own older one, and nothing else
    clock.advance(1)
    again = checkpoints.saved(task, first).object_id
    assert objects(checkpoints) == {main, pending.object_id, again, other}
    assert kept(checkpoints, first)["object_id"] == again
    assert [row[3]["pruned"] for row in audit_rows(desk, "session.context_saved")] == [0, 0, 0, 1]
    # what the hub removed is kept beside the table (E-66)
    assert desk.rows("SELECT id::text FROM hub.context_object_removed") == [(one,)]
    # a later checkpoint of the main session replaces the older checkpoint, never an archive
    clock.advance(1)
    newer = checkpoints.saved(task, parent).object_id
    assert objects(checkpoints) == {newer, pending.object_id, again, other}
    with desk.hub.pool.connection() as connection:
        newest = store.newest(connection, task)
    assert newest is not None
    assert (newest["object_id"], newest["session_id"]) == (newer, parent)


def test_more_than_one_archive_per_conversation_when_the_hub_keeps_more(
    checkpoints: Checkpoints, limits: Limits
) -> None:
    limits(context_keep=2)
    task, parent = checkpoints.outbox.session()
    child = child_of(checkpoints, task, parent)
    ids = []
    for _ in range(3):
        checkpoints.outbox.hub.clock.advance(1)
        ids.append(checkpoints.saved(task, child).object_id)
    assert objects(checkpoints) == set(ids[1:])
    assert kept(checkpoints, child)["object_id"] == ids[2]


def test_a_late_commit_of_an_older_archive_does_not_take_the_state_back(checkpoints: Checkpoints) -> None:
    task, parent = checkpoints.outbox.session()
    child = child_of(checkpoints, task, parent)
    old = checkpoints.seal(task, child)
    checkpoints.upload(old, child)
    new = checkpoints.saved(task, child)
    assert checkpoints.commit(old).status_code == 200
    assert kept(checkpoints, child)["object_id"] == new.object_id
    assert objects(checkpoints) == {new.object_id, old.object_id}  # the commit never removes its own object


def test_the_object_limit_of_32_mib_holds_for_an_archive(checkpoints: Checkpoints, limits: Limits) -> None:
    """A subagent's transcript may be larger than a checkpoint may be: the chunk that crosses the limit is refused with
    `413 quota_exceeded` of scope `object`, a declared size above it at the first chunk, and nothing is deleted."""
    limit = 32 * 1024 * 1024
    desk = checkpoints.outbox.desk
    assert desk.hub.config.context_max_object_bytes == limit
    task, parent = checkpoints.outbox.session()
    child = child_of(checkpoints, task, parent)
    sealed = checkpoints.seal(task, child)
    first, second = sealed.chunks
    declared = checkpoints.put(new_id(), 0, child, first, size=limit + 1)
    quota = {"scope": "object", "limit": limit, "used": 0}
    assert error(declared) == (413, {"error": "quota_exceeded", "detail": {"quota": quota}})
    assert objects(checkpoints) == set()
    assert checkpoints.put(sealed.object_id, 0, child, first, size=limit).status_code == 200
    near = limit - len(second) + 1
    desk.execute("UPDATE hub.context_object SET size = %s WHERE id = %s", near, sealed.object_id)
    crossed = checkpoints.put(sealed.object_id, 1, child, second)
    quota = {"scope": "object", "limit": limit, "used": near}
    assert error(crossed) == (413, {"error": "quota_exceeded", "detail": {"quota": quota}})
    assert objects(checkpoints) == {sealed.object_id}
    assert kept(checkpoints, child) == NOTHING
    refused = desk.rows("SELECT result, session_id::text FROM hub.audit WHERE action = 'session.context_refused'")
    assert refused == [("denied", child), ("denied", child)]
    # the quota of the archives of an organization is checked as well
    limits(context_archive_org_bytes=near + len(second) - 1)
    org = checkpoints.put(new_id(), 0, child, second)
    assert error(org)[1]["detail"]["quota"]["scope"] == "archives"
    scopes = desk.rows("SELECT detail->>'scope' FROM hub.audit WHERE action = 'session.context_refused' ORDER BY seq")
    assert scopes == [("object",), ("object",), ("archives",)]


def used(checkpoints: Checkpoints) -> dict[bool, int]:
    """The stored bytes the quota reads: False the checkpoints of main sessions, True the archives of subagents."""
    desk = checkpoints.outbox.desk
    counted = "SELECT archive, sum(bytes)::bigint FROM hub.context_use WHERE org_id = %s GROUP BY 1"
    kept = {row[0]: row[1] for row in desk.rows(counted, desk.org)}
    summed = {
        row[0]: row[1]
        for row in desk.rows(
            "SELECT s.depth > 0, sum(o.size)::bigint FROM hub.context_object o"
            " JOIN hub.session s ON s.id = o.session_id WHERE o.org_id = %s AND o.kind = 'context' GROUP BY 1",
            desk.org,
        )
    }
    assert {key: value for key, value in kept.items() if value} == summed
    return {False: kept.get(False, 0), True: kept.get(True, 0)}


def test_the_archives_never_take_the_room_of_a_checkpoint(checkpoints: Checkpoints, limits: Limits) -> None:
    """Checkpoints and archives have a quota each: full of archives, the organization still takes every checkpoint."""
    desk = checkpoints.outbox.desk
    task, parent = checkpoints.outbox.session()
    first = child_of(checkpoints, task, parent)
    size = int(str(checkpoints.saved(task, first).manifest["size"]))
    limits(context_org_bytes=size, context_archive_org_bytes=size)
    second = child_of(checkpoints, task, parent)
    sealed = checkpoints.seal(task, second)
    refused = checkpoints.put(sealed.object_id, 0, second, sealed.chunks[0])
    quota = {"scope": "archives", "limit": size, "used": size}
    assert error(refused) == (413, {"error": "quota_exceeded", "detail": {"quota": quota}})
    main = checkpoints.saved(task, parent)
    assert used(checkpoints) == {False: int(str(main.manifest["size"])), True: size}
    # and a full quota of the checkpoints refuses no archive
    desk.execute("DELETE FROM hub.context_object WHERE session_id = %s", first)
    assert used(checkpoints)[True] == 0
    more = checkpoints.seal(task, parent)
    full = checkpoints.put(more.object_id, 0, parent, more.chunks[0])
    assert error(full)[1]["detail"]["quota"]["scope"] == "org"
    assert checkpoints.put(sealed.object_id, 0, second, sealed.chunks[0]).status_code == 200


def test_the_stored_bytes_follow_every_change_of_the_objects(checkpoints: Checkpoints, limits: Limits) -> None:
    limits(context_keep=1)
    desk, clock = checkpoints.outbox.desk, checkpoints.outbox.hub.clock
    task, parent = checkpoints.outbox.session()
    child = child_of(checkpoints, task, parent)
    assert used(checkpoints) == {False: 0, True: 0}
    for session in (child, parent, child, parent):  # the second commit of each prunes its first object
        clock.advance(1)
        checkpoints.saved(task, session)
        used(checkpoints)
    pending = checkpoints.seal(task, child)
    checkpoints.put(pending.object_id, 0, child, pending.chunks[0])
    assert checkpoints.put(pending.object_id, 0, child, pending.chunks[0]).json()["replayed"] is True
    before = used(checkpoints)
    clock.advance(store.STALE_UPLOAD.total_seconds() + 1)
    with desk.hub.pool.connection() as connection:
        assert store.expire(connection, clock()) == 1
    assert used(checkpoints) == {False: before[False], True: before[True] - len(pending.chunks[0])}
    # the retention of a closed task removes both, and what moved beside the table keeps its mark
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", clock(), task)
    clock.advance(1)
    rule = retention.closed(clock())
    with desk.hub.pool.connection() as connection:
        found = retention.find(connection, rule, 10)
    assert retention.delete(desk.hub.pool, rule, found).events == 2
    assert used(checkpoints) == {False: 0, True: 0}
    removed = "SELECT r.child, s.depth > 0 FROM hub.context_object_removed r JOIN hub.session s ON s.id = r.session_id"
    assert sorted(desk.rows(removed)) == [(False, False)] * 2 + [(True, True)] * 3
    with desk.hub.pool.connection() as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
        connection.execute("UPDATE hub.context_use SET bytes = 0")  # the hub itself only reads it


def test_the_changes_of_the_stored_bytes_are_put_together(checkpoints: Checkpoints) -> None:
    """Every chunk adds a row, and the check of a later one leaves one row with the same sum."""
    desk = checkpoints.outbox.desk
    task, parent = checkpoints.outbox.session()
    sealed = checkpoints.saved(task, parent, [b"part"] * 40)
    assert used(checkpoints)[False] == sealed.manifest["size"]
    assert desk.rows("SELECT count(*) < 40 FROM hub.context_use") == [(True,)]


def test_the_migration_counts_the_objects_stored_before_it(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A database with stored objects, all of main sessions (the hub refused a subagent's before): per organization the
    checkpoints, an upload in progress as well, and no object of another kind."""
    before = directory(tmp_path / "before", leave_out={"20270102140412_context_use"})
    assert run_migrate(hub_db.migrate_env(), directory=before)[1] == 0
    one, two, three = (UUID(new_id()) for _ in range(3))
    now = datetime(2027, 1, 2, tzinfo=UTC)
    with hub_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # rows without their task, session, device and people
        for org, size, kind in (
            (one, 100, "context"),
            (one, 23, "context"),
            (one, 5_000, "log"),
            (two, 9, "context"),
            (three, 0, "context"),
        ):
            admin.execute(
                "INSERT INTO hub.context_object (id, org_id, wg_id, task_id, session_id, author_id, state, size,"
                " created_at, updated_at, kind) VALUES (%s, %s, %s, %s, %s, %s, 'uploading', %s, %s, %s, %s)",
                (UUID(new_id()), org, org, org, org, org, size, now, now, kind),
            )
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.admin() as admin:
        rows = admin.execute("SELECT org_id, archive, bytes FROM hub.context_use").fetchall()
        marked = admin.execute("SELECT count(*) FROM hub.context_object WHERE child").fetchone()
    assert sorted(rows) == sorted([(one, False, 123), (two, False, 9)])
    assert marked == (0,)


def test_an_upload_never_waits_for_a_removal(checkpoints: Checkpoints) -> None:
    """A commit that pruned and waits for the audit lock, or a cleanup that deletes, holds up no upload of the same kind
    and organization."""
    desk = checkpoints.outbox.desk
    task, parent = checkpoints.outbox.session()
    first = checkpoints.saved(task, parent, [b"part"] * 40)
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.context_object WHERE id = %s", (first.object_id,))
        other, session = checkpoints.outbox.session()
        second = checkpoints.saved(other, session)
    assert used(checkpoints) == {False: second.manifest["size"], True: 0}


def test_a_checkpoint_never_waits_for_the_upload_of_an_archive(checkpoints: Checkpoints) -> None:
    """Each quota has a lock of its own: with that of the archives held, a checkpoint is stored at once."""
    desk = checkpoints.outbox.desk
    task, parent = checkpoints.outbox.session()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (store.CONTEXT_LOCK, f"{desk.org}:archives")
        )
        assert checkpoints.saved(task, parent).object_id in objects(checkpoints)


def test_a_device_reports_what_became_of_the_archive(checkpoints: Checkpoints) -> None:
    outbox, clock = checkpoints.outbox, checkpoints.outbox.hub.clock
    task, parent = outbox.session()
    child = child_of(checkpoints, task, parent)
    sealed = checkpoints.seal(task, child)
    taken = report(checkpoints, 1, child, state="taken", unsaved=3, object_id=sealed.object_id)
    assert outbox.statuses(taken) == [(1, "ok", None)]
    at = format_time(clock())
    assert kept(checkpoints, child) == {
        "state": "taken",
        "reason": None,
        "unsaved": 3,
        "object_id": sealed.object_id,
        "at": at,
    }
    # the hub's own commit completes it and keeps the count
    clock.advance(1)
    checkpoints.upload(sealed, child)
    assert checkpoints.commit(sealed).status_code == 200
    complete = {**kept(checkpoints, child)}
    assert (complete["state"], complete["unsaved"], complete["at"]) == ("complete", 3, format_time(clock()))
    # the same report again, `none` and a refusal of the complete object change nothing of the state
    clock.advance(1)
    again = report(checkpoints, 2, child, state="taken", unsaved=4, object_id=sealed.object_id)
    none = report(checkpoints, 3, child, state="none", reason=REASON)
    refused = report(checkpoints, 4, child, state="refused", reason="upload_refused:code=x", object_id=sealed.object_id)
    assert [status for _seq, status, _error in outbox.statuses(again, none, refused)] == ["ok", "ok", "ok"]
    assert kept(checkpoints, child) == {**complete, "unsaved": 4, "at": format_time(clock())}
    # a later object of the device takes the state over: taken, then refused for good
    later = checkpoints.seal(task, child)
    clock.advance(1)
    assert outbox.statuses(report(checkpoints, 5, child, state="taken", unsaved=0, object_id=later.object_id)) == [
        (5, "ok", None)
    ]
    assert (kept(checkpoints, child)["state"], kept(checkpoints, child)["object_id"]) == ("taken", later.object_id)
    reason = "upload_refused:code=quota_exceeded"
    outbox.statuses(report(checkpoints, 6, child, state="refused", reason=reason, object_id=later.object_id))
    assert kept(checkpoints, child) == {
        "state": "refused",
        "reason": reason,
        "unsaved": 0,
        "object_id": later.object_id,
        "at": format_time(clock()),
    }
    # a report about the older object arrives late: nothing
    outbox.statuses(report(checkpoints, 7, child, state="taken", unsaved=9, object_id=sealed.object_id))
    outbox.statuses(report(checkpoints, 8, child, state="refused", reason="late", object_id=sealed.object_id))
    assert (kept(checkpoints, child)["state"], kept(checkpoints, child)["unsaved"]) == ("refused", 0)
    # every report is an audit row, whatever it changed
    details = [row[3] for row in audit_rows(outbox.desk, handlers.SESSION_ARCHIVE)]
    assert [detail["state"] for detail in details] == [
        "taken",
        "taken",
        "none",
        "refused",
        "taken",
        "refused",
        "taken",
        "refused",
    ]


def test_a_commit_before_its_report_stays_complete(checkpoints: Checkpoints) -> None:
    """The upload and the outbox are two paths: the commit may arrive first."""
    outbox = checkpoints.outbox
    task, parent = outbox.session()
    child = child_of(checkpoints, task, parent, state="failed")
    sealed = checkpoints.saved(task, child)
    outbox.statuses(report(checkpoints, 1, child, state="taken", unsaved=2, object_id=sealed.object_id))
    found = kept(checkpoints, child)
    assert (found["state"], found["unsaved"], found["object_id"]) == ("complete", 2, sealed.object_id)


def test_no_archive_is_reported_with_its_reason(checkpoints: Checkpoints) -> None:
    outbox, clock = checkpoints.outbox, checkpoints.outbox.hub.clock
    task, parent = outbox.session()
    child = child_of(checkpoints, task, parent)
    assert outbox.statuses(report(checkpoints, 1, child, state="none", reason=REASON)) == [(1, "ok", None)]
    none = {"state": "none", "reason": REASON, "unsaved": None, "object_id": None, "at": format_time(clock())}
    assert kept(checkpoints, child) == none
    # a later reason replaces an earlier one, and an archive replaces `none`
    clock.advance(1)
    outbox.statuses(report(checkpoints, 2, child, state="none", reason="vm_gone"))
    assert kept(checkpoints, child) == {**none, "reason": "vm_gone", "at": format_time(clock())}
    sealed = checkpoints.seal(task, child)
    outbox.statuses(report(checkpoints, 3, child, state="taken", object_id=sealed.object_id))
    found = kept(checkpoints, child)
    assert (found["state"], found["reason"], found["unsaved"]) == ("taken", None, None)


def end(checkpoints: Checkpoints, session: str, state: str, reason: str | None, actor: Author) -> None:
    """The session ends at the hub, by the hub itself or as its device reported."""
    now = checkpoints.outbox.hub.clock()
    with checkpoints.outbox.desk.hub.pool.connection() as connection, connection.transaction():
        row = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session,)).fetchone()
        assert row is not None
        task = lock_task(connection, row[0])
        found = transitions.lock_session(connection, session)
        assert task is not None
        assert found is not None
        transitions.record(
            connection, task, found, state, reason, at=now, received_at=now, actor=actor, effects=Effects()
        )


def test_a_subagent_the_hub_ends_itself_has_its_reason_at_once(checkpoints: Checkpoints) -> None:
    """A subagent never placed, and one whose device is gone: no device must report, so the hub names the reason."""
    outbox, desk = checkpoints.outbox, checkpoints.outbox.desk
    task, parent = outbox.session()
    unplaced = child_of(checkpoints, task, parent, state="requested")
    desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", unplaced)
    lost = child_of(checkpoints, task, parent, state="working")
    reported = child_of(checkpoints, task, parent, state="working")
    hub, device = Author("hub"), Author("device", UUID(outbox.device.id))
    at = format_time(outbox.hub.clock())
    end(checkpoints, unplaced, "stopped", None, hub)
    end(checkpoints, lost, "failed", "device_failed", hub)
    none = {"state": "none", "unsaved": None, "object_id": None, "at": at}
    assert kept(checkpoints, unplaced) == {**none, "reason": "never_placed"}
    assert kept(checkpoints, lost) == {**none, "reason": "ended_by_hub:device_failed"}
    # the end a device reports says nothing of the archive: its own report follows
    end(checkpoints, reported, "failed", "agent_exited", device)
    assert kept(checkpoints, reported) == NOTHING
    # the device came back: what it says counts, then what it uploads
    outbox.statuses(report(checkpoints, 1, lost, state="none", reason="vm_gone"))
    assert kept(checkpoints, lost)["reason"] == "vm_gone"
    sealed = checkpoints.saved(task, lost)
    found = kept(checkpoints, lost)
    assert (found["state"], found["reason"], found["object_id"]) == ("complete", None, sealed.object_id)
    # an archive that exists stays when the hub ends the subagent later, and a main session never has a state
    again = child_of(checkpoints, task, parent, state="working")
    kept_before = checkpoints.saved(task, again).object_id
    end(checkpoints, again, "failed", "device_failed", hub)
    assert (kept(checkpoints, again)["state"], kept(checkpoints, again)["object_id"]) == ("complete", kept_before)
    end(checkpoints, parent, "failed", "device_failed", hub)
    assert kept(checkpoints, parent) == NOTHING


def test_the_newest_checkpoint_of_a_task_is_found_without_its_archives(checkpoints: Checkpoints) -> None:
    """`store.newest` and the pinned checkpoint read by the mark of the object (index `context_object_main`)."""
    desk = checkpoints.outbox.desk
    task, parent = checkpoints.outbox.session()
    main = checkpoints.saved(task, parent).object_id
    archive = checkpoints.saved(task, child_of(checkpoints, task, parent)).object_id
    marks = desk.rows("SELECT id::text, child FROM hub.context_object")
    assert dict(marks) == {main: False, archive: True}
    with desk.hub.pool.connection() as connection:
        assert store.complete_checkpoint(connection, task, archive) is None
        assert (store.complete_checkpoint(connection, task, main) or {})["object_id"] == main
        with connection.transaction():
            connection.execute("SET LOCAL enable_seqscan = off")
            statement = "EXPLAIN SELECT o.id" + store._NEWEST_FIRST + " LIMIT 1"
            plan = "\n".join(row[0] for row in connection.execute(statement, (task,)).fetchall())
    assert "context_object_main" in plan


def test_refused_reports_change_nothing(checkpoints: Checkpoints) -> None:
    outbox = checkpoints.outbox
    task, parent = outbox.session()
    child = child_of(checkpoints, task, parent)
    away = child_of(checkpoints, task, parent, device=checkpoints.scene.other_device)
    named = new_id()
    response = outbox.push(
        report(checkpoints, 1, None, state="none", reason="vm_gone"),
        report(checkpoints, 2, parent, state="none", reason="vm_gone"),  # a main session has no archive
        report(checkpoints, 3, child, state="taken", unsaved=1),  # names no object
        report(checkpoints, 4, child, state="refused", reason="x"),
        report(checkpoints, 5, away, state="none", reason="vm_gone"),  # of another device
        report(checkpoints, 6, new_id(), state="none", reason="vm_gone"),
        report(checkpoints, 7, child, state="complete", object_id=named),  # only the hub says complete
        report(checkpoints, 8, child, state="none", reason="vm gone"),  # a reason is one token
        extensions=NOT_CONTRACT,
    )
    assert [(found["status"], found.get("error")) for found in response.json()["results"]] == [
        ("rejected", "request_invalid"),
        ("rejected", "request_invalid"),
        ("rejected", "request_invalid"),
        ("rejected", "request_invalid"),
        ("rejected", "forbidden"),
        ("rejected", "not_found"),
        ("rejected", "request_invalid"),
        ("rejected", "request_invalid"),
    ]
    for session in (parent, child, away):
        assert kept(checkpoints, session) == NOTHING
    assert audit_rows(outbox.desk, handlers.SESSION_ARCHIVE) == []


def test_the_read_lists_every_ended_subagent_with_its_archive(checkpoints: Checkpoints) -> None:
    """What the measure needs: every subagent of the task that ended, with or without an archive, newest first."""
    outbox, clock = checkpoints.outbox, checkpoints.outbox.hub.clock
    task, parent = outbox.session()
    other_task, other_parent = outbox.session()
    foreign = child_of(checkpoints, other_task, other_parent)
    first = child_of(checkpoints, task, parent)
    clock.advance(1)
    retried = child_of(checkpoints, task, parent, state="failed", retry_of=first)
    clock.advance(1)
    working = child_of(checkpoints, task, parent, state="working")
    clock.advance(1)
    reported = child_of(checkpoints, task, parent, state="stopping")
    clock.advance(1)
    sealed = checkpoints.saved(task, first)
    outbox.statuses(
        report(checkpoints, 1, first, state="taken", unsaved=0, object_id=sealed.object_id),
        report(checkpoints, 2, reported, state="none", reason="vm_gone"),
        report(checkpoints, 3, foreign, state="none", reason="vm_gone"),
    )
    found = read(checkpoints, task)
    assert found["contexts"] == []
    assert found["archives"] == [
        {"session_id": reported, "retry_of": None, "session_state": "stopping", **kept(checkpoints, reported)},
        {"session_id": retried, "retry_of": first, "session_state": "failed", **NOTHING},
        {"session_id": first, "retry_of": None, "session_state": "stopped", **kept(checkpoints, first)},
    ]
    assert working not in {row["session_id"] for row in found["archives"]}
    assert found["archives"][0]["state"] == "none"
    assert (found["archives"][2]["state"], found["archives"][2]["unsaved"]) == ("complete", 0)
    assert [row["session_id"] for row in read(checkpoints, other_task)["archives"]] == [foreign]
    # the list is bounded like the list of checkpoints
    with outbox.desk.hub.pool.connection() as connection:
        assert [row["session_id"] for row in archives.listed(connection, UUID(task), 2)] == [reported, retried]
        assert [row["session_id"] for row in store.task_contexts(connection, UUID(task), 1)["archives"]] == [reported]
