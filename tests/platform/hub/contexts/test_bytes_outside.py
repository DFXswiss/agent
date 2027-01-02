"""U-HUB-contexts (the bytes lie outside the database, ADR-5846): an uploaded piece is a file of the hub's store and a
row with its reference, hash and size; the bytes are written before the row, checked on every read, and removed by no
request - the rules that remove rows remove rows, and the sweep follows them. Pieces stored before stay readable from
their column."""

from __future__ import annotations

import importlib
import logging
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import jobs, store
from agent_hub.crypto import context
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.storage import blob_check, blobs
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints, Sealed, error

KIND = blobs.CONTEXT.name
NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def figures(monkeypatch: pytest.MonkeyPatch) -> blobs.Figures:
    """The figures of this test alone."""
    fresh = blobs.Figures()
    monkeypatch.setattr(blobs, "FIGURES", fresh)
    return fresh


def directory(checkpoints: Checkpoints) -> blobs.DirectoryStore:
    """The store of the test hub (`AGENT_HUB_BLOB_STORE_DIR` of `hub_environ`)."""
    root = checkpoints.outbox.hub.config.blob_store_dir
    assert root is not None
    return blobs.DirectoryStore(root)


def pieces(checkpoints: Checkpoints, sealed: Sealed) -> list[tuple[Any, ...]]:
    """The rows of the object's pieces: index, place, size, the column's bytes and the SHA-256."""
    found = checkpoints.outbox.desk.rows(
        "SELECT chunk_index, place, size, ct, sha256 FROM hub.context_chunk WHERE object_id = %s ORDER BY chunk_index",
        sealed.object_id,
    )
    return [(*row[:4], bytes(row[4])) for row in found]


def names(checkpoints: Checkpoints, sealed: Sealed) -> list[str]:
    return [entry.name for entry in directory(checkpoints).entries(KIND, sealed.object_id)]


def swept(checkpoints: Checkpoints, now: float = NOW) -> None:
    """One whole round of the sweep over the test hub's store."""
    state = blob_check.Sweep()
    while state.rounds == 0:
        blob_check.sweep(checkpoints.outbox.hub.pool, directory(checkpoints), blobs.CONTEXT, state, now)


FAILED = (503, {"error": "unavailable"})
"""How the hub answers a request whose route failed (`agent_hub.http.pipeline`): an error of the hub, which a device
tries again, and never `404`."""


def read(checkpoints: Checkpoints, object_id: str, index: int, blob: blobs.Store | None) -> bytes | None:
    with checkpoints.outbox.hub.pool.connection() as connection:
        return store.piece_bytes(connection, blob, UUID(object_id), index)


# --- upload -----------------------------------------------------------------------------------------------------------


def test_an_uploaded_piece_is_a_file_and_a_row_without_bytes(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session)
    first, second = sealed.chunks
    checkpoints.upload(sealed, session)
    assert pieces(checkpoints, sealed) == [
        (0, "store", len(first), None, context.chunk_hash(first)),
        (1, "store", len(second), None, context.chunk_hash(second)),
    ]
    blob = directory(checkpoints)
    assert names(checkpoints, sealed) == ["00000000", "00000001"]
    assert (blob.get(KIND, sealed.object_id, 0), blob.get(KIND, sealed.object_id, 1)) == (first, second)
    # the size of the object, which the quotas sum, still comes from the rows
    assert checkpoints.outbox.desk.rows(
        "SELECT chunks, size FROM hub.context_object WHERE id = %s", sealed.object_id
    ) == [(2, len(first) + len(second))]
    # other bytes for a stored index are a conflict and change neither the row nor the file
    assert error(checkpoints.put(sealed.object_id, 0, session, second)) == (409, {"error": "id_conflict"})
    assert blob.get(KIND, sealed.object_id, 0) == first
    # a replay is known by its SHA-256: it reads no byte, so it is one even while the file is away
    blob.path(KIND, sealed.object_id, 0).rename(blob.path(KIND, sealed.object_id, 0).with_suffix(".away"))
    assert error(checkpoints.put(sealed.object_id, 0, session, first)) == (200, {"replayed": True})
    assert blob.has(KIND, sealed.object_id, 0) is None  # and writes none
    blob.path(KIND, sealed.object_id, 0).with_suffix(".away").rename(blob.path(KIND, sealed.object_id, 0))
    assert checkpoints.commit(sealed).status_code == 200
    client = checkpoints.client(checkpoints.scene.other_device)
    for index, chunk in enumerate(sealed.chunks):
        assert client.get(f"/v1/device/contexts/{sealed.object_id}/chunks/{index}").json() == {"ct": b64u_encode(chunk)}


def test_bytes_written_before_a_failed_request_are_written_again(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The crash point between the bytes and the row: the file is there, the row is not, and nothing names the file.
    The retry writes it again; the sweep would set it aside."""
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session)
    first, second = sealed.chunks
    assert error(checkpoints.put(sealed.object_id, 0, session, first)) == (200, {"replayed": False})
    put = blobs.DirectoryStore.put

    def put_then_fail(self: blobs.DirectoryStore, kind: str, name: str, index: int, data: bytes) -> None:
        put(self, kind, name, index, data)
        raise OSError("the request ends after its bytes were written")

    monkeypatch.setattr(blobs.DirectoryStore, "put", put_then_fail)
    assert error(checkpoints.put(sealed.object_id, 1, session, second)) == FAILED
    monkeypatch.setattr(blobs.DirectoryStore, "put", put)
    assert [row[0] for row in pieces(checkpoints, sealed)] == [0]  # no row names the second piece
    assert checkpoints.outbox.desk.rows(
        "SELECT chunks, size FROM hub.context_object WHERE id = %s", sealed.object_id
    ) == [(1, len(first))]
    assert names(checkpoints, sealed) == ["00000000", "00000001"]  # at worst a file without a row
    swept(checkpoints)
    assert names(checkpoints, sealed) == ["00000000", "00000001.orphan"]
    # the retry is no replay: it writes the bytes again and then the row
    assert error(checkpoints.put(sealed.object_id, 1, session, second)) == (200, {"replayed": False})
    assert names(checkpoints, sealed) == ["00000000", "00000001", "00000001.orphan"]
    assert checkpoints.commit(sealed).status_code == 200
    assert read(checkpoints, sealed.object_id, 1, directory(checkpoints)) == second
    swept(checkpoints, NOW + blobs.ORPHAN_KEEP_SECONDS + 1)  # the copy set aside goes after its day, the value stays
    assert names(checkpoints, sealed) == ["00000000", "00000001"]


def test_no_upload_of_the_organization_waits_for_the_disk_of_another(
    checkpoints: Checkpoints, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock of the organization's quota is free while the bytes are written, and that of the object's name is
    held, so the sweep judges no file whose row is on its way."""
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session)
    put = blobs.DirectoryStore.put
    free: list[Any] = []

    def looked(self: blobs.DirectoryStore, kind: str, name: str, index: int, data: bytes) -> None:
        with migrated_db.admin(autocommit=False) as other:
            for key, held in ((store.CONTEXT_LOCK, checkpoints.scene.org), (blobs.LOCK_KEY, f"{kind}/{name}")):
                found = other.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (key, held)).fetchone()
                free.append(found)
        put(self, kind, name, index, data)

    monkeypatch.setattr(blobs.DirectoryStore, "put", looked)
    assert error(checkpoints.put(sealed.object_id, 0, session, sealed.chunks[0])) == (200, {"replayed": False})
    assert free == [(True,), (False,)]


def test_the_quota_counts_what_was_stored_while_the_bytes_were_written(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two uploads that fit one by one cannot overshoot together: the sum is taken again under the lock."""
    task, session = checkpoints.outbox.session()
    other, sealed = checkpoints.saved(task, session), checkpoints.seal(task, session)
    limit = checkpoints.outbox.hub.config.context_org_bytes
    put = blobs.DirectoryStore.put

    def put_beside(self: blobs.DirectoryStore, kind: str, name: str, index: int, data: bytes) -> None:
        put(self, kind, name, index, data)
        checkpoints.outbox.desk.execute(
            "UPDATE hub.context_object SET size = %s WHERE id = %s", limit, other.object_id
        )

    monkeypatch.setattr(blobs.DirectoryStore, "put", put_beside)
    status, body = error(checkpoints.put(sealed.object_id, 0, session, sealed.chunks[0]))
    assert (status, body["error"]) == (413, "quota_exceeded")
    assert body["detail"]["quota"] == {"scope": "org", "limit": limit, "used": limit}
    assert pieces(checkpoints, sealed) == []
    assert names(checkpoints, sealed) == ["00000000"]  # a file without a row
    swept(checkpoints)
    assert names(checkpoints, sealed) == ["00000000.orphan"]


def test_a_hub_process_without_a_store_stores_no_piece(checkpoints: Checkpoints) -> None:
    """No fallback to the database: the request fails, and nothing is stored."""
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.seal(task, session)
    state = checkpoints.outbox.hub.app.state
    original = state.hub
    state.hub = replace(original, config=replace(original.config, blob_store_dir=None))
    try:
        refused = error(checkpoints.put(sealed.object_id, 0, session, sealed.chunks[0]))
    finally:
        state.hub = original
    assert refused == FAILED
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.context_chunk") == [(0,)]
    assert checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.context_object") == [(0,)]


# --- read -------------------------------------------------------------------------------------------------------------


def test_read_bytes_must_have_the_hash_and_the_size_of_their_row(
    checkpoints: Checkpoints, figures: blobs.Figures, caplog: pytest.LogCaptureFixture
) -> None:
    task, session = checkpoints.outbox.session()
    sealed = checkpoints.saved(task, session)
    first, second = sealed.chunks
    blob, object_id = directory(checkpoints), sealed.object_id
    assert read(checkpoints, object_id, 0, blob) == first
    assert read(checkpoints, object_id, 2, blob) is None  # no row: an absent piece, no failure
    assert figures.read() == ({}, {})
    url = f"/v1/device/contexts/{object_id}/chunks"
    client = checkpoints.client()
    caplog.set_level(logging.ERROR, logger="agent_hub.contexts")
    # other bytes of the same length
    blob.path(KIND, object_id, 0).write_bytes(bytes(len(first)))
    with pytest.raises(blobs.Damaged, match="SHA-256"):
        read(checkpoints, object_id, 0, blob)
    assert error(client.get(f"{url}/0")) == FAILED
    # bytes of another length
    blob.path(KIND, object_id, 0).write_bytes(first + b"\x00")
    with pytest.raises(blobs.Damaged, match="size"):
        read(checkpoints, object_id, 0, blob)
    # no bytes: never answered as an absent piece
    blob.path(KIND, object_id, 0).unlink()
    with pytest.raises(blobs.Missing):
        read(checkpoints, object_id, 0, blob)
    assert error(client.get(f"{url}/0")) == FAILED
    # a process without a store reads no piece of the store
    with pytest.raises(blobs.NotConfigured):
        read(checkpoints, object_id, 1, None)
    assert figures.read()[0] == {(KIND, "read_failures"): 6}
    logged = [record.getMessage() for record in caplog.records if record.name == "agent_hub.contexts"]
    assert logged == [f"contexts.store read_failed object={object_id} piece=0 place=store"] * 5 + [
        f"contexts.store read_failed object={object_id} piece=1 place=store"
    ]
    # the other piece is untouched, and a piece set aside is still read while its row is there
    assert client.get(f"{url}/1").json() == {"ct": b64u_encode(second)}
    assert blob.forget(KIND, object_id, 1, NOW) is True
    assert client.get(f"{url}/1").json() == {"ct": b64u_encode(second)}


def test_a_piece_stored_before_is_read_from_its_column(checkpoints: Checkpoints, figures: blobs.Figures) -> None:
    """Existing data: the bytes stay in `ct`, are read from there - also by a process without a store - and checked."""
    task, session = checkpoints.outbox.session()
    before = checkpoints.stored(checkpoints.seal(task, session))
    assert [(row[1], row[2], row[3] is None) for row in pieces(checkpoints, before)] == [
        ("column", None, False),
        ("column", None, False),
    ]
    assert names(checkpoints, before) == []
    client = checkpoints.client()
    for index, chunk in enumerate(before.chunks):
        found = client.get(f"/v1/device/contexts/{before.object_id}/chunks/{index}")
        assert found.json() == {"ct": b64u_encode(chunk)}
        assert read(checkpoints, before.object_id, index, None) == chunk
    log = checkpoints.logged(task, session)
    browser = checkpoints.scene.reader.browser
    assert browser.get(f"/v1/tasks/{task}/logs/{log.object_id}/chunks/0").json() == {"ct": b64u_encode(log.chunks[0])}
    # the column is checked like the store
    checkpoints.outbox.desk.execute(
        "UPDATE hub.context_chunk SET ct = set_byte(ct, 0, get_byte(ct, 0) # 255) WHERE object_id = %s AND"
        " chunk_index = 0",
        before.object_id,
    )
    with pytest.raises(blobs.Damaged, match="SHA-256"):
        read(checkpoints, before.object_id, 0, directory(checkpoints))
    assert figures.read()[0] == {(KIND, "read_failures"): 1}
    # a new checkpoint of the same task goes to the store; the one of before leaves by the rule of before
    after = checkpoints.saved(task, session)
    assert {row[1] for row in pieces(checkpoints, after)} == {"store"}
    assert pieces(checkpoints, before) == []


def test_a_log_piece_of_the_store_is_read_through_the_task(checkpoints: Checkpoints) -> None:
    """The second reader of a piece (`store.task_log_chunk`) reads the store as the device route does."""
    task, session = checkpoints.outbox.session()
    log = checkpoints.outside(checkpoints.logged(task, session))
    blob, chunk = directory(checkpoints), log.chunks[0]
    assert [(row[1], row[3]) for row in pieces(checkpoints, log)] == [("store", None)]
    browser = checkpoints.scene.reader.browser
    url = f"/v1/tasks/{task}/logs/{log.object_id}/chunks/0"
    assert browser.get(url).json() == {"ct": b64u_encode(chunk)}
    blob.path(KIND, log.object_id, 0).unlink()
    assert error(browser.get(url)) == FAILED


# --- removal: rows by the rules of before, files by the sweep ---------------------------------------------------------


def test_pruning_at_the_commit_removes_rows_and_the_sweep_the_files(checkpoints: Checkpoints) -> None:
    task, session = checkpoints.outbox.session()
    older = checkpoints.saved(task, session)
    checkpoints.outbox.hub.clock.advance(1)
    newer = checkpoints.saved(task, session)  # keeps one: the older goes with the commit
    assert pieces(checkpoints, older) == []
    assert names(checkpoints, older) == ["00000000", "00000001"]  # the request removed no file
    # superseded by the newer one, so not archived (decision B): no row names the files any more
    assert checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.context_chunk_removed WHERE object_id = %s", older.object_id
    ) == [(0,)]
    swept(checkpoints)
    assert names(checkpoints, older) == ["00000000.orphan", "00000001.orphan"]
    assert names(checkpoints, newer) == ["00000000", "00000001"]
    swept(checkpoints, NOW + blobs.ORPHAN_KEEP_SECONDS + 1)
    assert names(checkpoints, older) == []
    assert names(checkpoints, newer) == ["00000000", "00000001"]
    assert read(checkpoints, newer.object_id, 0, directory(checkpoints)) == newer.chunks[0]


def test_an_expired_upload_keeps_its_files_while_the_archive_names_them(checkpoints: Checkpoints) -> None:
    clock = checkpoints.outbox.hub.clock
    task, session = checkpoints.outbox.session()
    left = checkpoints.seal(task, session)
    checkpoints.put(left.object_id, 0, session, left.chunks[0])
    clock.advance(store.STALE_UPLOAD.total_seconds() + 1)
    assert jobs.expire(SimpleNamespace(pool=checkpoints.outbox.hub.pool, clock=clock)) == 1
    assert pieces(checkpoints, left) == []
    # an upload is archived with its pieces (E-66): the archive's row names the place, not the bytes
    assert checkpoints.outbox.desk.rows(
        "SELECT chunk_index, place, size, ct FROM hub.context_chunk_removed WHERE object_id = %s", left.object_id
    ) == [(0, "store", len(left.chunks[0]), None)]
    swept(checkpoints, NOW + 10 * blobs.ORPHAN_KEEP_SECONDS)
    assert names(checkpoints, left) == ["00000000"]
    # other bytes under the same object and index would replace those the archive still names: refused, nothing written
    assert error(checkpoints.put(left.object_id, 0, session, left.chunks[1])) == (409, {"error": "id_conflict"})
    assert directory(checkpoints).get(KIND, left.object_id, 0) == left.chunks[0]
    # the abandoned object can be uploaded again from the start, onto the same files
    checkpoints.upload(left, session)
    assert checkpoints.commit(left).status_code == 200
    assert read(checkpoints, left.object_id, 1, directory(checkpoints)) == left.chunks[1]


def test_the_files_of_a_deleted_task_follow_its_rows(checkpoints: Checkpoints, migrated_db: HubDatabase) -> None:
    task, session = checkpoints.outbox.session()
    other_task, other_session = checkpoints.outbox.session()
    kept = checkpoints.saved(other_task, other_session)
    gone = checkpoints.saved(task, session)
    with migrated_db.admin() as connection:
        connection.execute("DELETE FROM hub.task WHERE id = %s", (task,))
    assert pieces(checkpoints, gone) == []
    assert names(checkpoints, gone) == ["00000000", "00000001"]  # the cascade removed rows
    archived = checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.context_chunk_removed WHERE object_id = %s AND place = 'store'", gone.object_id
    )
    swept(checkpoints)
    # the last checkpoint of its session is archived with its pieces: its files stay for the archive's 72 hours
    assert archived == [(2,)]
    assert names(checkpoints, gone) == ["00000000", "00000001"]
    assert names(checkpoints, kept) == ["00000000", "00000001"]


def test_the_end_to_end_hook_makes_the_hub_hand_out_other_bytes(
    checkpoints: Checkpoints, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`corrupt` of `e2e/platform/orchestrator/routes/session_context.py`, whose own tests have no database: for a piece
    of the store and one of the column the hub answers other bytes of the same length, which its check lets pass and
    the signed manifest does not."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[4] / "e2e" / "platform"))
    hook = importlib.import_module("orchestrator.routes.session_context")
    for before in (False, True):
        task, session = checkpoints.outbox.session()
        if before:
            sealed = checkpoints.stored(checkpoints.seal(task, session))
        else:
            sealed = checkpoints.saved(task, session)
        with migrated_db.admin() as connection:
            found = connection.execute(hook.tamper_sql(task, "corrupt", [])).fetchall()
        assert [str(row[0]) for row in found] == [sealed.object_id]
        url = f"/v1/device/contexts/{sealed.object_id}"
        client = checkpoints.client()
        handed = [b64u_decode(client.get(f"{url}/chunks/{index}").json()["ct"]) for index in (0, 1)]
        assert len(handed[0]) == len(sealed.chunks[0])
        assert handed[0] != sealed.chunks[0]
        assert handed[1] == sealed.chunks[1]
        manifest = client.get(url).json()["manifest"]
        assert manifest["digest"] == context.digest(sealed.chunks) != context.digest(handed)


def test_the_store_directory_of_the_test_hub_is_its_own(checkpoints: Checkpoints) -> None:
    """The hub of the tests names a directory made for the test process, never one of the repository."""
    root = checkpoints.outbox.hub.config.blob_store_dir
    assert root is not None
    assert root.is_dir()
    assert Path(__file__).resolve().parents[4] not in root.parents
