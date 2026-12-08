"""U-RUN-contexts (git, end to end): a checkpoint of a session whose repository is checked out and pushed carries the
transcript and the git reference only; no content of a committed file reaches the hub; the restore on this device
gives the session its whole workspace back; the measurement before and after (HOT-37, ADR-111 section 1)."""

from __future__ import annotations

import io
import json
import zlib
from typing import Any

from agent_runner.contexts import gitpart, gittree
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.contexts.gittree import Base
from agent_runner.crypto import context as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.github import gitobj, tarsafe

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import WG, session_id
from .kit import archive, ckit
from .test_checkpoint import due_now, objects
from .test_restore import forget_cache, name_context, start

REPO_DIR = "repos/example-org/example-repo"
FIRST, SECOND = "1" * 40, "2" * 40
COMMITTED = {f"src/module_{n}.py": f"def f{n}():\n    return {n}\n".encode() * 40 for n in range(30)}
COMMITTED["README.md"] = b"# example\n" * 100


def base(commit: str = FIRST, files: dict[str, bytes] | None = None) -> Base:
    found = COMMITTED if files is None else files
    return Base(REPO_DIR, "example-org/example-repo", commit, "main", {p: gitobj.blob_sha(d) for p, d in found.items()})


def uploaded(ck: Any, object_id: str) -> bytes:
    """The plaintext archive of what the hub holds of the object (as only a device of the workgroup can open it)."""
    manifest = ck.store.committed[object_id]["manifest"]
    key = crypto.context_key(scope_key("wg", WG, 1), b64u_decode(manifest["salt"]), object_id)
    data = b"".join(
        crypto.open_chunk(key, object_id, index, b64u_decode(ck.store.chunks[(object_id, index)]))
        for index in range(manifest["chunks"])
    )
    return zlib.decompress(data, 31)


def names(data: bytes) -> list[str]:
    limits = tarsafe.Limits(max_bytes=1 << 30, max_entries=100_000)
    return [entry.path for entry in tarsafe.entries(io.BytesIO(data), limits=limits, links="symlinks")]


async def checkpoint(ck: Any, sid: str) -> str:
    assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
    assert await Checkpointer(ck.contexts).upload_round() == 1
    return max(obj.object_id for obj in await objects(ck) if obj.session_id == sid)


def test_a_clean_pushed_workspace_is_stored_as_transcript_and_reference(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        full = archive(work=work, workspace_files=len(work), workspace_bytes=sum(map(len, work.values())))
        ck.guest.archives[sid] = full
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        object_id = await checkpoint(ck, sid)
        stored = uploaded(ck, object_id)
        # only the transcript and the reference: no file of the repository
        assert [name for name in names(stored) if name.startswith(f"work/{REPO_DIR}/")] == []
        assert "git.json" in names(stored)
        for data in COMMITTED.values():
            assert data not in stored
        # the measurement of the checkpoint (HOT-37: before and after)
        [line] = [item for item in ck.lines if "checkpoint_taken" in item]
        workspace_bytes = sum(map(len, COMMITTED.values()))
        assert f"workspace_bytes={workspace_bytes} stored_bytes=0 git_files={len(COMMITTED)}" in line
        assert len(stored) < len(full) / 2
        # the restore on this device gives the whole workspace back, from the device's own copies
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        request = await start(ck)
        assert "were not restored" not in request["restore"]["note"]
        assert ck.guest.staged[session_id(2)] != full
        restored = {
            entry.path: gitpart._read(entry.reader, entry.size)
            for entry in tarsafe.entries(
                io.BytesIO(ck.guest.staged[session_id(2)]),
                limits=tarsafe.Limits(max_bytes=1 << 30, max_entries=100_000),
                links="symlinks",
            )
            if entry.reader is not None and entry.path.startswith("work/")
        }
        assert restored == {f"work/{path}": data for path, data in work.items()}
        # the restored session knows its base: its own checkpoint leaves the repository out again
        async with ck.pk.env.pool.connection() as conn:
            [adopted] = await gittree.bases(conn, session_id(2))
        assert (adopted.dir, adopted.commit, dict(adopted.files)) == (REPO_DIR, FIRST, dict(base().files))

    run(rig, body)


def test_a_checkpoint_without_a_base_leaves_out_the_file_history(rig: Rig) -> None:
    """ADR-072 addendum 2026-12-08: the archive of an older guest with Claude Code's file history and no known commit
    is reduced too - the hub gets the conversation and the workspace, not the file history."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        history = b"a copy of an edited file\n" * 200
        extra: list[tuple[str, bytes | None]] = [
            ("transcript/file-history", None),
            (f"transcript/file-history/{sid}", None),
            (f"transcript/file-history/{sid}/f@v1", history),
        ]
        ck.guest.archives[sid] = archive(work={"notes.txt": b"hello"}, extra=extra)
        stored = uploaded(ck, await checkpoint(ck, sid))
        assert not any(name.startswith(gitpart.HISTORY) for name in names(stored))
        assert history not in stored
        assert "work/notes.txt" in names(stored)
        assert "git.json" not in names(stored)
        [line] = [item for item in ck.lines if "checkpoint_taken" in item]
        assert f"repos=0 history_files=1 history_bytes={len(history)}" in line
        assert "workspace_bytes=5 stored_bytes=5" in line

    run(rig, body)


def test_a_commit_counts_once_it_is_pushed(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        changed = b"def changed():\n    return 'committed'\n" * 20
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        work[f"{REPO_DIR}/src/module_0.py"] = changed
        ck.guest.archives[sid] = archive(work=work)
        entries = [
            {"path": "src/module_0.py", "mode": "100644", "type": "blob", "sha": gitobj.blob_sha(changed)},
            {"path": "vendor/sub", "mode": "160000", "type": "commit", "sha": "c" * 40},  # a submodule: no file
        ]
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
            assert await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=FIRST,
                commit=SECOND, entries=entries,
            )  # fmt: skip
            assert not await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="r/r", branch="b", parent="9" * 40, commit="8" * 40, entries=[]
            )
        # committed, not pushed: its content is carried like a bundle of the commit
        first = uploaded(ck, await checkpoint(ck, sid))
        assert changed in first
        async with ck.pk.env.pool.connection() as conn:
            assert await gittree.record_push(conn, sid, "feature", SECOND) == 1
            [current] = await gittree.bases(conn, sid)
        assert (current.commit, current.branch) == (SECOND, "feature")
        assert "vendor/sub" not in current.files
        # pushed: GitHub's branch holds it, the checkpoint does not
        ck.guest.archives[sid] = archive(work={**work, "other.txt": b"later\n"})  # a later export (not identical)
        second = uploaded(ck, await checkpoint(ck, sid))
        assert changed not in second
        reference = json.loads(next(e for e in _members(second) if e[0] == "git.json")[1])
        assert reference["repos"][0]["commit"] == SECOND
        # a deleted file in the commit is gone from the tree
        async with ck.pk.env.pool.connection() as conn:
            gone = [{"path": "README.md", "mode": "100644", "type": "blob", "sha": None}]
            assert await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=SECOND,
                commit="3" * 40, entries=gone,
            )  # fmt: skip
            await gittree.record_push(conn, sid, "feature", "3" * 40)
            [latest] = await gittree.bases(conn, sid)
        assert "README.md" not in latest.files
        # a new checkout replaces the directory's trees
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base(FIRST))
            assert [item.commit for item in await gittree.bases(conn, sid)] == [FIRST]
            assert await gittree.prune(conn) == 0

    run(rig, body)


def _members(data: bytes) -> list[tuple[str, bytes]]:
    limits = tarsafe.Limits(max_bytes=1 << 30, max_entries=100_000)
    return [
        (entry.path, gitpart._read(entry.reader, entry.size))
        for entry in tarsafe.entries(io.BytesIO(data), limits=limits, links="symlinks")
        if entry.reader is not None
    ]


def test_on_another_device_the_changes_wait_and_the_note_names_the_commit(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        work[f"{REPO_DIR}/new.txt"] = b"uncommitted\n"
        ck.guest.archives[sid] = archive(work=work)
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        object_id = await checkpoint(ck, sid)
        await forget_cache(ck)
        for path in list(ck.contexts.blobs.root.rglob("*")):  # nothing of the repository on this device
            if path.is_file():
                path.unlink()
        name_context(ck, 2, object_id)
        request = await start(ck)
        note = request["restore"]["note"]
        assert f"github.checkout of example-org/example-repo at {FIRST} (branch main)" in note
        staged = dict(_members(ck.guest.staged[session_id(2)]))
        assert staged[f"work/{gitpart.PENDING}/{REPO_DIR}/new.txt"] == b"uncommitted\n"
        async with ck.pk.env.pool.connection() as conn:
            assert await gittree.bases(conn, session_id(2)) == []

    run(rig, body)


def test_a_damaged_copy_on_this_device_keeps_the_restore_and_its_changes(rig: Rig) -> None:
    """Review HOT-37 no. 1 and 2: one damaged blob leaves its repository pending - the transcript and the changes
    are restored, never the emergency path; an ignored file stays, a rebuildable directory is named in the note."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        work[f"{REPO_DIR}/new.txt"] = b"uncommitted\n"
        work[f"{REPO_DIR}/.env"] = b"ignored but kept\n"
        work[f"{REPO_DIR}/node_modules/pkg/index.js"] = b"rebuildable\n"
        ck.guest.archives[sid] = archive(work=work)
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        object_id = await checkpoint(ck, sid)
        await forget_cache(ck)
        damaged = ck.contexts.blobs.path(gitobj.blob_sha(COMMITTED["README.md"]))
        damaged.write_bytes(b"\0" * len(damaged.read_bytes()))
        name_context(ck, 2, object_id)
        request = await start(ck)
        note = request["restore"]["note"]
        assert f"github.checkout of example-org/example-repo at {FIRST} (branch main)" in note
        assert f"must be installed or built again: {REPO_DIR}/node_modules." in note
        staged = dict(_members(ck.guest.staged[session_id(2)]))
        assert staged[f"work/{gitpart.PENDING}/{REPO_DIR}/new.txt"] == b"uncommitted\n"
        assert staged[f"work/{gitpart.PENDING}/{REPO_DIR}/.env"] == b"ignored but kept\n"
        assert not any("node_modules" in path for path in staged)

    run(rig, body)
