"""U-RUN-contexts (git, end to end): a checkpoint holds no workspace - the hub stores no copies of code (rule E-67,
ADR-072 addendum 2026-12-12). What reaches the hub is the conversation, the reference of the repositories (repository,
branch, pushed commit, an unpushed one) and the paths and counts of what git does not hold; the restore names the
checkout to make and what is lost, and the restored session keeps the reference. A checkpoint sealed before (`git.json`
v1) is still restored from the device's copies, its changes waiting aside when a copy is missing (HOT-37)."""

from __future__ import annotations

import asyncio
import io
import json
import zlib
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_guest import contexts as guest_contexts
from agent_runner.contexts import checkpoint, gitpart, gittree, store
from agent_runner.contexts.checkpoint import Checkpointer, current_key
from agent_runner.contexts.gittree import Base
from agent_runner.crypto import context as crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.github import gitobj, tarsafe
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.sessions import records
from agent_runner.subagents import guest_features

from ..prompts.kit import run
from ..reconcile.rig import Rig, scope_key
from ..sessions.kit import WG, session_id
from .kit import CONVERSATION, TURN, archive, ckit, context_json, real_stage, tar_bytes
from .test_checkpoint import due_now, due_rows, guest_changes, objects
from .test_restore import forget_cache, name_context, start

REPO_DIR = "repos/example-org/example-repo"
FIRST, SECOND = "1" * 40, "2" * 40
COMMITTED = {f"src/module_{n}.py": f"def f{n}():\n    return {n}\n".encode() * 40 for n in range(30)}
COMMITTED["README.md"] = b"# example\n" * 100
MODE_CHANGES = (guest_features.TREE_MODES, guest_features.MODE_BITS)
API_2 = {"api": 2, "max_object_bytes": 1 << 30, "log_max_object_bytes": 1 << 30}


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


def entries(data: bytes) -> dict[str, bytes | None]:
    limits = tarsafe.Limits(max_bytes=1 << 30, max_entries=100_000)
    return {
        entry.path: None if entry.reader is None else gitpart._read(entry.reader, entry.size)
        for entry in tarsafe.entries(io.BytesIO(data), limits=limits, links="symlinks")
    }


async def checkpoint_object(ck: Any, sid: str) -> str:
    assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
    assert await Checkpointer(ck.contexts).upload_round() == 1
    return max(obj.object_id for obj in await objects(ck) if obj.session_id == sid)


def assert_references_file(staged: dict[str, bytes | None]) -> None:
    """Of the workspace the staged archive holds only the list of repositories to check out (references, no content),
    which a note too long for every repository names (Review 1 of #1042 at 039410c8)."""
    assert [name for name in staged if name.startswith("work")] == ["work", f"work/{gitpart.REFERENCES_FILE}"]
    listed = (staged[f"work/{gitpart.REFERENCES_FILE}"] or b"").decode()
    assert f"- {REPO_DIR}: github.checkout of example-org/example-repo ref main (it held {FIRST}" in listed
    assert not any(data in listed.encode() for data in COMMITTED.values())


async def checkpoint_state(ck: Any, sid: str) -> str | None:
    async with ck.pk.env.pool.connection() as conn:
        cur = await conn.execute("SELECT checkpoint_state FROM runner.context_session WHERE session_id = %s", (sid,))
        row = await cur.fetchone()
    return None if row is None else row[0]


def test_a_checkpoint_holds_no_workspace_only_the_reference_and_what_is_unsaved(rig: Rig) -> None:
    """An older guest exports its whole workspace; the hub gets none of it - no member below `work/`, no byte of a
    file -, the reference of the checked-out repository and the paths of what git does not hold. The restore names
    the checkout and the lost files, the restored session keeps the reference (its next checkpoint names it again)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        work[f"{REPO_DIR}/src/module_0.py"] = b"def changed():\n    return 0\n"
        work[f"{REPO_DIR}/node_modules/pkg/index.js"] = b"rebuildable\n"
        work["notes.md"] = b"notes kz-notes\n"
        ck.guest.archives[sid] = archive(work=work, workspace_files=len(work))
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        object_id = await checkpoint_object(ck, sid)
        assert ck.guest.trees[sid] is None  # an older guest gets the former request
        stored = uploaded(ck, object_id)
        found = entries(stored)
        assert not [name for name in found if name == "work" or name.startswith("work/")]
        for data in work.values():
            assert data not in stored
        assert json.loads(found["git.json"] or b"") == {
            "v": 2,
            "repos": [
                {"dir": REPO_DIR, "repo": "example-org/example-repo", "branch": "main", "commit": FIRST, "head": None}
            ],
        }
        head = json.loads(found["context.json"] or b"")
        assert head["workspace"] == "none"
        assert head["unsaved"] == {
            "changed": 1,
            "deleted": 0,
            "outside": 1,
            "unread": 0,
            "paths": ["notes.md", f"{REPO_DIR}/src/module_0.py"],
        }
        assert await checkpoint_state(ck, sid) == "git_unsaved"
        [line] = [item for item in ck.lines if "checkpoint_taken" in item]
        assert "workspace=git_unsaved" in line
        assert f"workspace_files={len(work)}" in line
        assert "stored_workspace_bytes=0" in line
        assert "repos=1" in line
        assert "unsaved=2" in line
        # the restore: the conversation, no workspace, the note names the checkout and what is lost
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        senv = ck.pk.kit.session_env
        senv.desired = {**(senv.desired or {}), "contexts": API_2}
        request = await start(ck)
        note = request["restore"]["note"]
        assert "your workspace starts empty, because the platform stores no copies of code" in note
        assert (
            f"{REPO_DIR}: github.checkout of example-org/example-repo ref main (it held {FIRST} at the checkpoint)"
            in note
        )
        assert (
            "Lost because git did not hold them (never committed and pushed): 1 changed or new file in repositories,"
            f" 1 file outside repositories - notes.md, {REPO_DIR}/src/module_0.py; redo what you still need."
        ) in note
        staged = entries(ck.guest.staged[session_id(2)])
        assert_references_file(staged)
        assert "git.json" not in staged  # the reference stays with the runner: the guest's stage takes none
        assert real_stage(session_id(2), ck.guest.staged[session_id(2)])["files"] >= 2  # the guest's own stage
        with pytest.raises(GuestRefused) as refused:  # an archive with the reference is what the guest refuses
            real_stage(session_id(2), uploaded(ck, object_id))
        assert refused.value.error == "request_invalid"
        async with ck.pk.env.pool.connection() as conn:
            [adopted] = await gittree.bases(conn, session_id(2))
            tips = await gittree.tips(conn, session_id(2))
        assert (adopted.dir, adopted.repo, adopted.branch, adopted.commit, dict(adopted.files)) == (
            REPO_DIR,
            "example-org/example-repo",
            "main",
            FIRST,
            {},
        )
        assert [tip.head for tip in tips] == [None]

    run(rig, body)


def test_a_guest_without_workspace_gets_the_trees_and_its_count_is_kept(rig: Rig) -> None:
    """A guest with `CONTEXT-NO-WORKSPACE` gets the trees of the session's repositories with the export and counts
    what git does not hold itself; nothing unsaved: the checkpoint is complete (`git`), and a hub with `contexts.api`
    2 hears `workspace: git` with `unsaved: 0`."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        await guest_changes(ck, guest_features.NO_WORKSPACE.name)
        unsaved = {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": []}
        head_json = json.dumps(context_json(workspace="none", workspace_files=31, unsaved=unsaved)).encode()
        ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript()])  # no `work` member
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        object_id = await checkpoint_object(ck, sid)
        assert ck.guest.trees[sid] == [{"dir": REPO_DIR, "files": dict(base().files), "format": "sha1"}]
        head = json.loads(entries(uploaded(ck, object_id))["context.json"] or b"")
        assert (head["workspace"], head["workspace_files"], head["unsaved"]) == ("none", 31, unsaved)
        assert await checkpoint_state(ck, sid) == "git"
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        senv = ck.pk.kit.session_env
        senv.desired = {**(senv.desired or {}), "contexts": API_2}
        request = await start(ck)
        assert "Git held all of your work at the checkpoint." in request["restore"]["note"]
        async with ck.pk.env.pool.connection() as conn:
            [restored] = [row for row in await store.cache_rows(conn) if row.object_id == object_id]
        assert restored.state == "committed"

    run(rig, body)


async def workspace_state(ck: Any, sid: str) -> str | None:
    """What the newest checkpoint or refusal answered for the session's rest (None: nothing, reported `unknown`)."""
    async with ck.pk.env.pool.connection() as conn:
        cur = await conn.execute("SELECT workspace_state FROM runner.context_session WHERE session_id = %s", (sid,))
        row = await cur.fetchone()
    return None if row is None else row[0]


@pytest.mark.parametrize("path", ["checkpoint", "refused"])
@pytest.mark.parametrize(
    ("guest_compares", "modes_known", "unsaved", "answer"),
    [(True, True, 0, "git"), (True, False, 0, None), (False, True, 0, None), (False, False, 1, "git_unsaved")],
)
def test_git_answers_for_the_rest_only_when_the_file_modes_were_compared(
    rig: Rig, *, path: str, guest_compares: bool, modes_known: bool, unsaved: int, answer: str | None
) -> None:
    """ADR-4681 section 8: equal contents say nothing of a changed execute bit. A clean workspace answers for the rest
    only when the guest compares modes and the runner knows those of the commit - in the checkpoint and in a refusal
    for the conversation alike -, a workspace with unsaved files always. The checkpoint's own state stays as it was."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        changes = [guest_features.NO_WORKSPACE.name]
        if guest_compares:
            changes.append(guest_features.TREE_MODES.name)
        await guest_changes(ck, *changes)
        found = {"changed": unsaved, "deleted": 0, "outside": 0, "unread": 0, "paths": ["a"] * unsaved}
        head_json = json.dumps(context_json(workspace="none", workspace_files=31, unsaved=found)).encode()
        ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript()])
        checked_out = replace(base(), executable=frozenset({"README.md"}) if modes_known else None)
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, checked_out)
        if path == "refused":
            cause = "workspace_unsaved" if unsaved else "workspace_clean"
            ck.guest.fail["export_context"] = GuestRefused("context_export", 409, "state_conflict", cause=cause)
            assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "dropped"
            assert await checkpoint_state(ck, sid) == "nothing"
        else:
            await checkpoint_object(ck, sid)
            tree = {"dir": REPO_DIR, "files": dict(base().files), "format": "sha1"}
            if guest_compares and modes_known:
                tree["executable"] = ["README.md"]
            assert ck.guest.trees[sid] == [tree]  # an older guest would refuse the field
            assert await checkpoint_state(ck, sid) == ("git_unsaved" if unsaved else "git")
            assert await workspace_state(ck, sid) == answer
            assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "identical"
        assert await workspace_state(ck, sid) == answer

    run(rig, body)


CLEAN = {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": []}
KNOWN = frozenset({"README.md"})
"""The executable files of the checkouts below: their modes are known, so only a commit decides the answer."""


async def clean_session(ck: Any, n: int = 1) -> str:
    """A session at rest whose guest finds every file as the commit has it, contents and modes."""
    sid: str = await ck.pk.add_session(n, state="idle")
    await guest_changes(ck, guest_features.NO_WORKSPACE.name, guest_features.TREE_MODES.name)
    head = context_json(session_id=sid, workspace="none", workspace_files=31, unsaved=CLEAN)
    ck.guest.archives[sid] = tar_bytes([("context.json", json.dumps(head).encode()), *_transcript()])
    return sid


async def checked_out(ck: Any, sid: str, commit: str = FIRST, branch: str | None = "main") -> None:
    async with ck.pk.env.pool.connection() as conn:
        await gittree.record_checkout(conn, sid, replace(base(commit), branch=branch, executable=KNOWN))


async def committed(ck: Any, sid: str, *, pushed: bool) -> None:
    """`SECOND` is made from the checkout of `FIRST` with `github.commit`, and pushed when asked."""
    async with ck.pk.env.pool.connection() as conn:
        assert await gittree.record_commit(
            conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=FIRST,
            commit=SECOND, entries=[], modes=True,
        )  # fmt: skip
    if pushed:
        async with ck.pk.env.pool.connection() as conn:
            assert await gittree.record_push(conn, sid, "feature", SECOND) == 1


@pytest.mark.parametrize("path", ["checkpoint", "refused"])
@pytest.mark.parametrize(("pushed", "answer"), [(False, "git_unsaved"), (True, "git")])
def test_a_rest_on_a_commit_no_branch_names_is_unsaved_work(rig: Rig, *, path: str, pushed: bool, answer: str) -> None:
    """ADR-4681 section 8. Red before: no file differs from the commit, so the rest was `git`, and the close of the
    task left no name of the commit anywhere. The checkpoint names it, so its own state stays complete."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await clean_session(ck)
        await checked_out(ck, sid)
        await committed(ck, sid, pushed=pushed)
        if path == "refused":
            ck.guest.fail["export_context"] = GuestRefused(
                "context_export", 409, "state_conflict", cause="workspace_clean"
            )
            assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "dropped"
        else:
            await checkpoint_object(ck, sid)
            assert await checkpoint_state(ck, sid) == "git"
            assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "identical"
        assert await workspace_state(ck, sid) == answer

    run(rig, body)


@pytest.mark.parametrize(
    ("maker", "pushed", "answer"),
    [("itself", False, "git_unsaved"), ("itself", True, "git"), ("an earlier one", False, "git"), ("", False, "git")],
)
def test_a_checkout_by_id_is_unsaved_only_for_a_commit_the_session_never_pushed(
    rig: Rig, *, maker: str, pushed: bool, answer: str
) -> None:
    """A detached head: the session checks out `SECOND` by its ID. Red before for one it made `itself`: every checkout
    counted as pushed. For a commit of an earlier session of the task that one answers, and it would look no different
    on another device (E-92). One of somebody else's commit holds no task, as in a review."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        first = await clean_session(ck)
        sid = await clean_session(ck, 2)
        if maker:
            made_by = sid if maker == "itself" else first
            await checked_out(ck, made_by)
            await committed(ck, made_by, pushed=pushed)
        await checked_out(ck, sid, SECOND, None)
        await checkpoint_object(ck, sid)
        assert await workspace_state(ck, sid) == answer
        async with ck.pk.env.pool.connection() as conn:
            [tip] = await gittree.tips(conn, sid)
            assert await gittree.stands_on(conn, sid, REPO_DIR) == [SECOND]
        assert (tip.base.commit, tip.head, tip.unpushed) == (SECOND, None, answer == "git_unsaved")

    run(rig, body)


def test_a_restored_session_still_stands_on_the_commit_nobody_pushed(rig: Rig) -> None:
    """The directory was a checkout by ID of the session's own unpushed commit: the reference, the note and the next
    session keep that it is not pushed."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await clean_session(ck)
        await checked_out(ck, sid)
        await committed(ck, sid, pushed=False)
        await checked_out(ck, sid, SECOND, None)
        object_id = await checkpoint_object(ck, sid)
        [repo] = json.loads(entries(uploaded(ck, object_id))["git.json"] or b"")["repos"]
        assert (repo["branch"], repo["commit"], repo["head"]) == (None, SECOND, SECOND)
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        note = (await start(ck))["restore"]["note"]
        assert f"{REPO_DIR}: first github.push of {SECOND} to a branch" in note
        async with ck.pk.env.pool.connection() as conn:
            [tip] = await gittree.tips(conn, session_id(2))
        assert (tip.base.commit, tip.base.branch, tip.head, tip.unpushed) == (SECOND, None, None, True)

    run(rig, body)


def test_a_push_saves_the_commits_of_its_own_session_alone(rig: Rig) -> None:
    """The session is asked again, and answers `git`. Red before for a push of the next session of the task, which
    released this one on the same device and never on another one, although it must make no difference (E-92)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await clean_session(ck)
        later = await clean_session(ck, 2)
        await checked_out(ck, sid)
        await committed(ck, sid, pushed=False)
        await checkpoint_object(ck, sid)
        assert await workspace_state(ck, sid) == "git_unsaved"
        async with ck.pk.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_session SET turn_ended = true")
            assert not await push_under(ck, conn, later, SECOND)
            [tip] = await gittree.tips(conn, sid)
        assert tip.unpushed
        assert [due.session_id for due in await due_rows(ck)] == []
        assert await workspace_state(ck, sid) == "git_unsaved"
        async with ck.pk.env.pool.connection() as conn:
            assert await push_under(ck, conn, sid, SECOND)
            [tip] = await gittree.tips(conn, sid)
        assert (tip.base.commit, tip.base.branch, tip.unpushed) == (SECOND, "feature", False)
        [due] = await due_rows(ck)
        assert due.session_id == sid
        await Checkpointer(ck.contexts).take(due)
        assert await workspace_state(ck, sid) == "git"

    run(rig, body)


async def on_a_detached_base(ck: Any, sid: str, below: str, above: str, *, days: int) -> None:
    """The directory is a checkout by ID of `below`, a commit the task never pushed, and `above` was made on it; both
    rows have the same time, `days` ago, as a checkpoint of an earlier runner left them."""
    made: dict[str, Any] = {
        "directory": REPO_DIR, "repo": "example-org/example-repo", "branch": "feature", "entries": [],
    }  # fmt: skip
    await checked_out(ck, sid, "3" * 40)
    async with ck.pk.env.pool.connection() as conn:
        assert await gittree.record_commit(conn, sid, parent="3" * 40, commit=below, **made)
    await checked_out(ck, sid, below, None)
    async with ck.pk.env.pool.connection() as conn:
        assert await gittree.record_commit(conn, sid, parent=below, commit=above, **made)
        await conn.execute("UPDATE runner.git_tree SET updated_at = now() - make_interval(days => %s)", (days,))
    async with ck.pk.env.pool.connection() as conn:
        [tip] = await gittree.tips(conn, sid)
    assert tip.head is not None
    assert (tip.base.commit, tip.head.commit) == (below, above)


@pytest.mark.parametrize("pushes", ["one", "the base first", "the base last"])
@pytest.mark.parametrize(("below", "above"), [(FIRST, SECOND), (SECOND, FIRST)], ids=["rising", "falling"])
def test_a_push_of_a_detached_base_and_its_commit_keeps_their_order(
    rig: Rig, *, below: str, above: str, pushes: str
) -> None:
    """The directory is a checkout by ID of the task's unpushed commit `below`, `above` was made on it, and a checkpoint
    of an earlier runner gave both rows the same time. Red before with the rising IDs, where a push that named both
    moved both alike: the directory stood on `below` again and the clean files of `above` counted as unsaved. Red before
    with a push of the base alone: it moved past `above`, which counted as saved while no branch named it."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await clean_session(ck)
        await on_a_detached_base(ck, sid, below, above, days=0)
        named = {"one": [[below, above]], "the base first": [[below], [above]], "the base last": [[above], [below]]}
        saved: set[str] = set()
        for commits in named[pushes]:
            async with ck.pk.env.pool.connection() as conn:
                at = ck.contexts.now()
                assert await gittree.record_push_under(conn, sid, "feature", commits, at=at)
            saved.update(commits)
            async with ck.pk.env.pool.connection() as conn:
                [tip] = await gittree.tips(conn, sid)
                stands = await gittree.stands_on(conn, sid, REPO_DIR)
            assert ((tip.head or tip.base).commit, tip.unpushed) == (above, above not in saved)
            assert stands == ([above] if above in saved else [above, below])

    run(rig, body)


@pytest.mark.parametrize("push", ["after the reading", "under way"])
@pytest.mark.parametrize("days", [0, 2])
@pytest.mark.parametrize(("below", "above"), [(FIRST, SECOND), (SECOND, FIRST)], ids=["rising", "falling"])
def test_a_push_while_a_checkpoint_refreshes_the_rows_keeps_their_order(
    rig: Rig, *, below: str, above: str, days: int, push: str
) -> None:
    """A checkpoint reads the rows, a push of the task saves them, and then the checkpoint refreshes them - or its
    refresh waits for the push. Red before with the rising IDs: the refresh gave both the same time again, so the
    directory stood on `below` and the clean files of `above` counted as unsaved. Rows younger than a day stay as they
    are (`days`)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await clean_session(ck)
        await on_a_detached_base(ck, sid, below, above, days=days)
        pool = ck.pk.env.pool

        async def refresh(found: Any) -> int:
            async with pool.connection() as conn, conn.transaction():
                return await gittree.touch(conn, sid, found)

        async with pool.connection() as conn:
            found = await gittree.tips(conn, sid)
        waiting: asyncio.Task[int] | None = None
        async with pool.connection() as conn, conn.transaction():
            await gittree.record_push_under(conn, sid, "feature", [below, above], at=ck.contexts.now())
            if push == "under way" and days:
                waiting = asyncio.create_task(refresh(found))
                await asyncio.sleep(0.2)
                assert not waiting.done()
        assert await (waiting or refresh(found)) == (2 if days else 0)
        async with pool.connection() as conn:
            [tip] = await gittree.tips(conn, sid)
            assert (tip.base.commit, tip.head, tip.unpushed) == (above, None, False)
            assert await gittree.stands_on(conn, sid, REPO_DIR) == [above]
            cur = await conn.execute("SELECT bool_and(updated_at > now() - interval '25 hours') FROM runner.git_tree")
            assert await cur.fetchone() == (True,)

    run(rig, body)


@pytest.mark.parametrize(("first", "second"), [(FIRST, SECOND), (SECOND, FIRST)], ids=["rising", "falling"])
def test_a_checkpoint_between_the_two_saves_of_a_push_keeps_their_order(rig: Rig, *, first: str, second: str) -> None:
    """Two unpushed commits of a branch, older than a day. A push of the second saves it, a checkpoint refreshes the
    rows, and only then the push saves the first (`push._save_under`). Red before with the rising IDs: the refresh left
    the rows one microsecond apart, so the first got the time of the second and the directory stood on it again."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await clean_session(ck)
        start_at = "3" * 40
        await checked_out(ck, sid, start_at)
        pool = ck.pk.env.pool
        async with pool.connection() as conn:
            for parent, commit in ((start_at, first), (first, second)):
                assert await gittree.record_commit(
                    conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=parent,
                    commit=commit, entries=[],
                )  # fmt: skip
            for commit, minutes in ((start_at, 3), (first, 2), (second, 1)):
                await conn.execute(
                    "UPDATE runner.git_tree SET updated_at = now() - make_interval(days => 2, mins => %s)"
                    " WHERE commit_sha = %s",
                    (minutes, commit),
                )
        async with pool.connection() as conn:
            assert await push_under(ck, conn, sid, second)
        async with pool.connection() as conn:
            assert await gittree.touch(conn, sid, await gittree.tips(conn, sid)) == 3
        async with pool.connection() as conn:
            assert await push_under(ck, conn, sid, first)
        async with pool.connection() as conn:
            [tip] = await gittree.tips(conn, sid)
            assert (tip.base.commit, tip.head, tip.unpushed) == (second, None, False)
            assert await gittree.stands_on(conn, sid, REPO_DIR) == [second]

    run(rig, body)


async def push_under(ck: Any, conn: Any, sid: str, commit: str) -> bool:
    return await gittree.record_push_under(conn, sid, "feature", [commit], at=ck.contexts.now())


def test_a_push_while_the_export_is_under_way_asks_the_session_again(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-4681 section 8: the first export of the rest read the commit as unpushed, and the push ends before the
    export does. Red before: only a session already answered `git_unsaved` was asked again, so this one then wrote an
    answer from before the push and held its task for ever."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await clean_session(ck)
        await checked_out(ck, sid)
        await committed(ck, sid, pushed=False)
        first = await due_now(ck, sid)
        async with ck.pk.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.context_session SET turn_ended = true")
        real = type(ck.guest).export_context
        pushes = [SECOND]

        async def export_context(self: Any, *args: Any, **kwargs: Any) -> Any:
            if pushes:
                async with ck.pk.env.pool.connection() as conn:
                    assert await push_under(ck, conn, sid, pushes.pop())
            return await real(self, *args, **kwargs)

        monkeypatch.setattr(type(ck.guest), "export_context", export_context)
        await Checkpointer(ck.contexts).take(first)
        assert pushes == []
        assert await workspace_state(ck, sid) is None  # what it read before the push is no answer
        [due] = await due_rows(ck)
        assert due.session_id == sid
        await Checkpointer(ck.contexts).take(due)
        assert await workspace_state(ck, sid) == "git"

    run(rig, body)


def test_a_commit_carries_the_execute_bits_of_its_parent_only_where_the_directory_holds_them(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        sha = gitobj.blob_sha(b"x\n")
        made: list[dict[str, Any]] = [
            {"path": "README.md", "mode": "100644", "type": "blob", "sha": sha},
            {"path": "src/module_0.py", "mode": "100644", "type": "blob", "sha": None},
            {"path": "new.sh", "mode": "100755", "type": "blob", "sha": sha},
        ]
        known = frozenset({"README.md", "src/module_0.py", "src/module_1.py"})
        where: dict[str, Any] = {"directory": REPO_DIR, "repo": "example-org/example-repo", "branch": "feature"}

        async def executable(parent: str = FIRST, **given: Any) -> frozenset[str] | None:
            async with ck.pk.env.pool.connection() as conn:
                assert await gittree.record_commit(
                    conn, sid, **where, parent=parent, commit=SECOND, entries=made, **given
                )
            async with ck.pk.env.pool.connection() as conn:
                [tip] = await gittree.tips(conn, sid)
                [packed] = await gittree.tips(conn, sid, decoded=False)
            assert tip.head is not None
            assert tip.executable == packed.executable
            return tip.head.executable

        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, replace(base(), executable=known))
        assert await executable(modes=True) == frozenset({"src/module_1.py", "new.sh"})
        assert await executable(modes=False) is None  # the workspace holds other modes than git
        listed = {"parent_files": dict(base().files), "parent_executable": frozenset({"src/module_2.py"})}
        assert await executable("9" * 40, modes=True, **listed) == frozenset({"src/module_2.py", "new.sh"})
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())  # a row of before the column
        assert await executable(modes=True) is None

    run(rig, body)


@pytest.mark.parametrize("limit", ["TREE_DIRS_MAX", "TREE_FILES_MAX"])
def test_trees_over_the_guest_limits_leave_the_count_out_never_the_checkpoint(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    """Review 1 of #1042: trees above the limits of the guest's export request would make it refuse the export and the
    conversation would get no checkpoint. The runner sends no trees then; the checkpoint is taken without a count
    (`git_unsaved`, unsaved unknown), and the restore note says the count was not possible."""
    monkeypatch.setattr(checkpoint, limit, 0)

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        await guest_changes(ck, guest_features.NO_WORKSPACE.name)
        # what the guest exports without trees: no workspace member, `omitted_too_large`, nothing counted
        head_json = json.dumps(
            context_json(workspace="omitted_too_large", workspace_files=0, workspace_bytes=0)
        ).encode()
        ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript()])
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        object_id = await checkpoint_object(ck, sid)
        assert ck.guest.trees[sid] is None
        head = json.loads(entries(uploaded(ck, object_id))["context.json"] or b"")
        assert head["workspace"] == "none"
        assert "unsaved" not in head
        assert await checkpoint_state(ck, sid) == "git_unsaved"
        assert any(f"checkpoint_uncounted session_id={sid} repos=1" in line for line in ck.lines)
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        assert "could not be counted" in (await start(ck))["restore"]["note"]

    run(rig, body)


def test_trees_with_long_paths_over_the_request_size_are_not_sent(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #1042 at d21021b9: few paths, but long ones, can pass the guest's body limit (`EXPORT_REQUEST_BYTES`)
    - the guest would refuse the request `size_exceeded`. The runner bounds the encoded trees (`TREE_REQUEST_BYTES`)
    and takes the checkpoint without a count."""
    monkeypatch.setattr(checkpoint, "TREE_REQUEST_BYTES", 64 * 1024)
    long_paths = {f"{'deeply/nested/' * 20}module_{n}.py": f"x = {n}\n".encode() for n in range(300)}

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        await guest_changes(ck, guest_features.NO_WORKSPACE.name)
        head_json = json.dumps(
            context_json(workspace="omitted_too_large", workspace_files=0, workspace_bytes=0)
        ).encode()
        ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript()])
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base(files=long_paths))
        object_id = await checkpoint_object(ck, sid)
        assert len(long_paths) < checkpoint.TREE_FILES_MAX
        assert ck.guest.trees[sid] is None
        assert "unsaved" not in json.loads(entries(uploaded(ck, object_id))["context.json"] or b"")
        assert await checkpoint_state(ck, sid) == "git_unsaved"
        assert any(f"checkpoint_uncounted session_id={sid} repos=1 reason=size" in line for line in ck.lines)

    run(rig, body)


def long_tree() -> dict[str, str]:
    """30 000 files with paths of 900 bytes: about 28 MB as a tree."""
    return {f"{('d' * 180 + '/') * 4}{n:05}".ljust(900, "f"): f"{n:040x}" for n in range(30_000)}


def test_modes_that_an_older_guest_cannot_take_hold_the_switch_of_its_vm(rig: Rig) -> None:
    """A guest that knows the executable files only by name, and too many of them for one request. Red before: the
    contents were counted without the modes, so a changed execute bit counted as held by git, and a switch to a new
    golden deleted the only copy."""
    large = long_tree()

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        await guest_changes(ck, guest_features.NO_WORKSPACE.name, guest_features.TREE_MODES.name)
        head = context_json(workspace="omitted_too_large", workspace_files=0, workspace_bytes=0)
        ck.guest.archives[sid] = tar_bytes([("context.json", json.dumps(head).encode()), *_transcript()])
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, replace(base(), files=large, executable=frozenset(large)))
        await checkpoint_object(ck, sid)
        assert ck.guest.trees[sid] is None
        assert any(f"checkpoint_uncounted session_id={sid} repos=1 reason=size" in line for line in ck.lines)
        state = await checkpoint_state(ck, sid)
        worked = {"turns": 1, "known": True, "due": False, "here": True, "archive_sha256": "a" * 64, "cached": True}
        worked["orchestrator"] = False
        assert state == "git_unsaved"
        assert store._hold({**worked, "checkpoint_state": state}) == "workspace_incomplete"
        assert await workspace_state(ck, sid) == "git_unsaved"

    run(rig, body)


def test_the_names_go_where_only_the_bits_are_too_much(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tree without an executable file takes no name, but one bit per path all the same. Red before: when only these
    bits passed the limit the modes were left out, and the clean rest stayed unknown."""
    files = {f"src/module_{n}.py": f"{n:040x}" for n in range(6_000)}

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        await guest_changes(ck, *(c.name for c in (guest_features.NO_WORKSPACE, *MODE_CHANGES)))
        found = {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": []}
        head = context_json(workspace="none", workspace_files=len(files), unsaved=found)
        ck.guest.archives[sid] = tar_bytes([("context.json", json.dumps(head).encode()), *_transcript()])
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, replace(base(), files=files, executable=frozenset()))
        await checkpoint_object(ck, sid)
        by_bits = ck.guest.bodies[sid]
        assert by_bits is not None
        assert "executable_bits" in (ck.guest.trees[sid] or [{}])[0]
        monkeypatch.setattr(checkpoint, "TREE_REQUEST_BYTES", len(by_bits) - 1)
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "identical"
        [tree] = ck.guest.trees[sid] or []
        assert tree["executable"] == []
        assert "executable_bits" not in tree
        assert await checkpoint_state(ck, sid) == "git"
        assert await workspace_state(ck, sid) == "git"

    run(rig, body)


@pytest.mark.parametrize(("chmod", "answer"), [(False, "git"), (True, "git_unsaved")])
def test_the_modes_of_many_long_executable_paths_fit_into_the_request(rig: Rig, *, chmod: bool, answer: str) -> None:
    """Review 2 of #5176: 30 000 executable files with paths of 900 bytes take about 28 MB as a tree, and their paths
    once more took the request over `TREE_REQUEST_BYTES`, so a clean checkout was never counted. One bit per path
    fits: the guest finds the clean tree clean and a changed execute bit."""
    large = long_tree()
    by_name = len(json.dumps(list(large), separators=(",", ":")))
    touched = next(iter(large)) if chmod else None

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        await guest_changes(ck, *(c.name for c in (guest_features.NO_WORKSPACE, *MODE_CHANGES)))
        found = {"changed": int(chmod), "deleted": 0, "outside": 0, "unread": 0, "paths": ["a"] * chmod}
        head_json = json.dumps(context_json(workspace="none", workspace_files=len(large), unsaved=found)).encode()
        ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript()])
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, replace(base(), files=large, executable=frozenset(large)))
        await checkpoint_object(ck, sid)
        sent = ck.guest.bodies[sid]
        assert sent is not None
        assert len(sent) <= checkpoint.TREE_REQUEST_BYTES < len(sent) + by_name
        [tree] = ck.guest.trees[sid] or []
        assert "executable" not in tree
        assert "executable_bits" in tree
        # the guest's own count of that request over the workspace
        count = guest_contexts.Unsaved(guest_contexts.trees_of([tree]))
        for path, blob in large.items():
            count.file(f"{REPO_DIR}/{path}", blob, executable=path != touched)
        assert (count.result()["changed"], count.result()["deleted"]) == (int(chmod), 0)
        assert await checkpoint_state(ck, sid) == answer
        assert await workspace_state(ck, sid) == answer

    run(rig, body)


def test_a_guest_that_refuses_the_trees_as_too_large_never_makes_the_session_impossible(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1042 at d21021b9: a `size_exceeded` of a request that carried trees may be the body, not the
    conversation: the export is asked again without the trees and the checkpoint taken without a count - never the
    state `impossible`. Only a refusal of the request without trees counts (the transcript over its limit)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        await guest_changes(ck, guest_features.NO_WORKSPACE.name)
        head_json = json.dumps(
            context_json(workspace="omitted_too_large", workspace_files=0, workspace_bytes=0)
        ).encode()
        ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript()])
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        real = type(ck.guest).export_context
        sent: list[bool] = []

        async def export_context(self: Any, *args: Any, body: Any = None, **kwargs: Any) -> None:
            sent.append(body is not None)
            if body is not None or always:
                raise GuestRefused("context_export", 413, "size_exceeded")
            await real(self, *args, body=body, **kwargs)

        always = False
        monkeypatch.setattr(type(ck.guest), "export_context", export_context)
        object_id = await checkpoint_object(ck, sid)
        assert sent == [True, False]
        assert "unsaved" not in json.loads(entries(uploaded(ck, object_id))["context.json"] or b"")
        assert await checkpoint_state(ck, sid) == "git_unsaved"
        assert any(f"checkpoint_uncounted session_id={sid} repos=1 reason=refused" in line for line in ck.lines)
        # the request without trees refused as well: the conversation itself is over the limit - as before
        always = True
        ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript(), ("notes", b"x")])
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "dropped"
        assert await checkpoint_state(ck, sid) == "impossible"

    run(rig, body)


def test_a_dropped_request_then_an_identical_export_releases_the_hold(rig: Rig) -> None:
    """Review 1 of #1042 at 13aeb807: an older guest's state is known only after `strip`, so an identical export wrote
    none and a `dropped` of a request in between stayed next to the taken checkpoint - the paused session held the
    golden switch for ever. The taken checkpoint's state is kept with it (`archive_state`) and written again; when it is
    not known (a checkpoint of a runner before) the export is taken as a new checkpoint."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        ck.guest.archives[sid] = archive(work={f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()})
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
        await checkpoint_object(ck, sid)
        assert await checkpoint_state(ck, sid) == "git"
        worked = {"turns": 1, "known": True, "due": False, "here": False, "archive_sha256": "a" * 64, "cached": True}
        worked["orchestrator"] = False
        assert store._hold({**worked, "checkpoint_state": "dropped"}) == "checkpoint_missing"  # the hold found
        assert store._hold({**worked, "checkpoint_state": "git"}) is None
        async with ck.pk.env.pool.connection() as conn:
            # a request in between that ended without a checkpoint (none is due now: only its outcome stays)
            await store.drop_due(conn, sid, due_seq=0, at=ck.contexts.now())
        assert await checkpoint_state(ck, sid) == "dropped"
        before = len(await objects(ck))
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "identical"
        assert len(await objects(ck)) == before
        assert await checkpoint_state(ck, sid) == "git"  # the hold is released
        async with ck.pk.env.pool.connection() as conn:
            # a checkpoint of a runner before this one: its state is not known - the export is taken anew
            await conn.execute("UPDATE runner.context_session SET archive_state = NULL, checkpoint_state = 'dropped'")
        assert await Checkpointer(ck.contexts).take(await due_now(ck, sid)) == "taken"
        assert len(await objects(ck)) == before + 1
        assert await checkpoint_state(ck, sid) == "git"

    run(rig, body)


def test_an_unpushed_commit_is_named_and_counts_against_its_tree(rig: Rig) -> None:
    """A commit made with `github.commit` and not pushed: the workspace equals its tree (nothing unsaved), the
    reference names it as `head` with the branch it was made for, and the note says to push it before the
    checkout. Once it is pushed it is the base."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        changed = b"def changed():\n    return 'committed'\n" * 20
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        work[f"{REPO_DIR}/src/module_0.py"] = changed
        ck.guest.archives[sid] = archive(work=work)
        commit_entries = [
            {"path": "src/module_0.py", "mode": "100644", "type": "blob", "sha": gitobj.blob_sha(changed)},
            {"path": "vendor/sub", "mode": "160000", "type": "commit", "sha": "c" * 40},  # a submodule: no file
        ]
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
            assert await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=FIRST,
                commit=SECOND, entries=commit_entries,
            )  # fmt: skip
            assert not await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="r/r", branch="b", parent="9" * 40, commit="8" * 40, entries=[]
            )
        object_id = await checkpoint_object(ck, sid)
        found = entries(uploaded(ck, object_id))
        assert changed not in uploaded(ck, object_id)
        [repo] = json.loads(found["git.json"] or b"")["repos"]
        assert (repo["branch"], repo["commit"], repo["head"]) == ("feature", FIRST, SECOND)
        assert json.loads(found["context.json"] or b"")["unsaved"]["changed"] == 0
        assert await checkpoint_state(ck, sid) == "git"
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        note = (await start(ck))["restore"]["note"]
        assert (
            f"{REPO_DIR}: first github.push of {SECOND} to feature - you made that commit with github.commit but never"
            f" pushed it, GitHub keeps it only for a while -, then github.checkout of example-org/example-repo ref"
            f" feature (the last pushed commit was {FIRST})"
        ) in note
        async with ck.pk.env.pool.connection() as conn:
            [tip] = await gittree.tips(conn, session_id(2))
            assert (tip.base.commit, tip.head is not None and tip.head.commit) == (FIRST, SECOND)
            # pushed: the commit is the base, no head any more
            assert await gittree.record_push(conn, sid, "feature", SECOND) == 1
            [current] = await gittree.tips(conn, sid)
        assert (current.base.commit, current.base.branch, current.head) == (SECOND, "feature", None)
        assert "vendor/sub" not in current.base.files
        # a deleted file in a commit is gone from the tree; a new checkout replaces the directory's trees
        async with ck.pk.env.pool.connection() as conn:
            gone = [{"path": "README.md", "mode": "100644", "type": "blob", "sha": None}]
            assert await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=SECOND,
                commit="3" * 40, entries=gone,
            )  # fmt: skip
            await gittree.record_push(conn, sid, "feature", "3" * 40)
            [latest] = await gittree.bases(conn, sid)
            assert "README.md" not in latest.files
            await gittree.record_checkout(conn, sid, base(FIRST))
            assert [item.commit for item in await gittree.bases(conn, sid)] == [FIRST]
            assert await gittree.prune(conn) == 0

    run(rig, body)


def test_a_pushed_commit_whose_parent_had_no_recorded_tree_is_held_by_git(rig: Rig) -> None:
    """Review 2 of #1042 at b3ccd0dc: the parent of a commit is the branch head at GitHub - here a branch whose head
    the session never checked out. Its tree comes from GitHub's listing (`parent_files`), so after the push the
    checkpoint finds git holding the workspace (`git`), and the note names the session's branch, nothing lost."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        changed = b"def changed():\n    return 'on feature'\n"
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        work[f"{REPO_DIR}/src/module_0.py"] = changed
        ck.guest.archives[sid] = archive(work=work)
        listed = {**dict(base().files), "docs/only_on_feature.md": gitobj.blob_sha(b"feature\n")}
        made: list[dict[str, Any]] = [
            {"path": "src/module_0.py", "mode": "100644", "type": "blob", "sha": gitobj.blob_sha(changed)},
            {"path": "docs/only_on_feature.md", "mode": "100644", "type": "blob", "sha": None},
        ]
        async with ck.pk.env.pool.connection() as conn:  # each operation in its own transaction, as in the runner
            await gittree.record_checkout(conn, sid, base())
        async with ck.pk.env.pool.connection() as conn:
            assert not await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent="9" * 40,
                commit=SECOND, entries=made,
            )  # fmt: skip
            assert await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent="9" * 40,
                commit=SECOND, entries=made, parent_files=listed,
            )  # fmt: skip
        async with ck.pk.env.pool.connection() as conn:
            assert await gittree.record_push(conn, sid, "feature", SECOND) == 1
        object_id = await checkpoint_object(ck, sid)
        found = entries(uploaded(ck, object_id))
        [repo] = json.loads(found["git.json"] or b"")["repos"]
        assert (repo["branch"], repo["commit"], repo["head"]) == ("feature", SECOND, None)
        unsaved = json.loads(found["context.json"] or b"")["unsaved"]
        assert (unsaved["changed"], unsaved["deleted"], unsaved["paths"]) == (0, 0, [])
        assert await checkpoint_state(ck, sid) == "git"
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        note = (await start(ck))["restore"]["note"]
        assert f"{REPO_DIR}: github.checkout of example-org/example-repo ref feature (it held {SECOND}" in note
        assert "Git held all of your work at the checkpoint." in note
        assert "Lost because" not in note

    run(rig, body)


@pytest.mark.parametrize("no_workspace", [False, True])
def test_a_pushed_commit_with_an_unknown_tree_is_uncounted_never_lost(rig: Rig, no_workspace: bool) -> None:
    """Review 2 of #1042 at b3ccd0dc: when the runner can learn no tree of a commit (`gittree.record_unknown`), the
    commit is still the directory's reference after its push. A checkpoint counts nothing then - an older guest's
    workspace is not counted against it, a guest without workspace gets no trees - and the note names the session's
    branch and says the count was not possible; never are the pushed files named as lost."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        if no_workspace:
            await guest_changes(ck, guest_features.NO_WORKSPACE.name)
            head_json = json.dumps(
                context_json(workspace="omitted_too_large", workspace_files=0, workspace_bytes=0)
            ).encode()
            ck.guest.archives[sid] = tar_bytes([("context.json", head_json), *_transcript()])
        else:
            ck.guest.archives[sid] = archive(work={f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()})
        async with ck.pk.env.pool.connection() as conn:  # each operation in its own transaction, as in the runner
            await gittree.record_checkout(conn, sid, base())
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_unknown(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", commit=SECOND
            )
        async with ck.pk.env.pool.connection() as conn:
            [unpushed] = await gittree.tips(conn, sid)
            assert (unpushed.head is not None and unpushed.head.commit, unpushed.known) == (SECOND, False)
            assert await gittree.record_push(conn, sid, "feature", SECOND) == 1
        object_id = await checkpoint_object(ck, sid)
        assert ck.guest.trees[sid] is None
        found = entries(uploaded(ck, object_id))
        [repo] = json.loads(found["git.json"] or b"")["repos"]
        assert (repo["branch"], repo["commit"], repo["head"]) == ("feature", SECOND, None)
        head = json.loads(found["context.json"] or b"")
        assert (head["workspace"], "unsaved" in head) == ("none", False)
        assert await checkpoint_state(ck, sid) == "git_unsaved"
        assert any(f"checkpoint_uncounted session_id={sid} repos=1 reason=unknown" in line for line in ck.lines)
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        note = (await start(ck))["restore"]["note"]
        assert f"{REPO_DIR}: github.checkout of example-org/example-repo ref feature (it held {SECOND}" in note
        assert "could not be counted" in note
        assert "Lost because" not in note

    run(rig, body)


def test_a_checkpoint_keeps_the_rows_it_names_from_the_prune(rig: Rig) -> None:
    """Review 2 of #1042: `gittree.prune` drops rows untouched for `KEEP_DAYS`; a living session that made no git
    operation for longer must not lose its reference. Every checkpoint refreshes the rows it names (base and unpushed
    head); rows no checkpoint names (an ended session's) still go."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        ended = session_id(7)
        ck.guest.archives[sid] = archive(work={f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()})
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
            assert await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=FIRST,
                commit=SECOND, entries=[],
            )  # fmt: skip
            await gittree.record_checkout(conn, ended, base())
            await conn.execute(
                "UPDATE runner.git_tree SET updated_at = now() - make_interval(days => %s)",
                (gittree.KEEP_DAYS + 10,),
            )
        await checkpoint_object(ck, sid)
        async with ck.pk.env.pool.connection() as conn:
            assert await gittree.prune(conn) == 1  # the ended session's row only
            [tip] = await gittree.tips(conn, sid)
            assert (tip.base.commit, tip.head is not None and tip.head.commit) == (FIRST, SECOND)
            assert await gittree.tips(conn, ended) == []
            assert await gittree.touch(conn, sid, []) == 0

    run(rig, body)


def test_the_prune_keeps_the_rows_of_a_session_that_has_not_ended(rig: Rig) -> None:
    """Review 1 of #1042 at 9d58051b: an idle or suspended session gets no periodic checkpoint and a resume in place
    no restore, so nothing refreshes its rows; `gittree.prune` never drops the rows of a session that has not ended,
    however old - only those of an ended session and of a session the runner no longer has."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        idle = await ck.pk.add_session(1, state="idle")
        suspended = await ck.pk.add_session(2, state="suspended")
        stopped = await ck.pk.add_session(3, state="stopped")
        async with ck.pk.env.pool.connection() as conn:
            for sid in (idle, suspended, stopped, session_id(9)):
                await gittree.record_checkout(conn, sid, base())
            await conn.execute(
                "UPDATE runner.git_tree SET updated_at = now() - make_interval(days => %s)",
                (gittree.KEEP_DAYS + 10,),
            )
            assert await gittree.prune(conn) == 2  # the stopped session's and the unknown one's
            assert [tip.base.commit for tip in await gittree.tips(conn, idle)] == [FIRST]
            assert [tip.base.commit for tip in await gittree.tips(conn, suspended)] == [FIRST]
            assert await gittree.tips(conn, stopped) == []

    run(rig, body)


def test_a_session_whose_rows_are_gone_adopts_the_references_of_its_newest_checkpoint(rig: Rig) -> None:
    """Review 1 of #1042 at 9d58051b, second safety: should a session's rows still be gone, its next checkpoint adopts
    the references its newest checkpoint carried (`context_session.checkpoint_refs`, its `git.json`), so the reference
    and the branch to check out are never lost; references that do not parse are left out (logged)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        ck.guest.archives[sid] = archive(work=work)
        async with ck.pk.env.pool.connection() as conn:
            await gittree.record_checkout(conn, sid, base())
            assert await gittree.record_commit(
                conn, sid, directory=REPO_DIR, repo="example-org/example-repo", branch="feature", parent=FIRST,
                commit=SECOND, entries=[],
            )  # fmt: skip
        await checkpoint_object(ck, sid)
        expected = {"dir": REPO_DIR, "repo": "example-org/example-repo", "branch": "feature", "commit": FIRST}
        async with ck.pk.env.pool.connection() as conn:
            assert await store.checkpoint_references(conn, sid) == [{**expected, "head": SECOND}]
            await conn.execute("DELETE FROM runner.git_tree WHERE session_id = %s", (sid,))
        ck.guest.archives[sid] = archive(work={**work, "notes.txt": b"later\n"})
        object_id = await checkpoint_object(ck, sid)
        [repo] = json.loads(entries(uploaded(ck, object_id))["git.json"] or b"")["repos"]
        assert repo == {**expected, "head": SECOND}
        assert any(f"checkpoint_references_adopted session_id={sid} repos=1" in line for line in ck.lines)
        async with ck.pk.env.pool.connection() as conn:
            [tip] = await gittree.tips(conn, sid)
            assert (tip.base.commit, tip.head is not None and tip.head.commit) == (FIRST, SECOND)
            await conn.execute("DELETE FROM runner.git_tree WHERE session_id = %s", (sid,))
            await conn.execute(
                "UPDATE runner.context_session SET checkpoint_refs = %s::jsonb WHERE session_id = %s",
                (json.dumps([{"dir": "../up"}]), sid),
            )
        ck.guest.archives[sid] = archive(work={**work, "notes.txt": b"again\n"})
        object_id = await checkpoint_object(ck, sid)
        assert "git.json" not in entries(uploaded(ck, object_id))
        assert any(f"checkpoint_references_invalid session_id={sid}" in line for line in ck.lines)
        other = await ck.pk.add_session(2, state="idle")
        async with ck.pk.env.pool.connection() as conn:
            assert await store.checkpoint_references(conn, other) == []  # no checkpoint yet

    run(rig, body)


def test_a_checkpoint_without_a_repository_leaves_out_workspace_and_file_history(rig: Rig) -> None:
    """ADR-072 addenda 2026-12-08 and 2026-12-12: the archive of an older guest with Claude Code's file history and no
    known repository - the hub gets the conversation only, no `git.json`."""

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
        object_id = await checkpoint_object(ck, sid)
        stored = uploaded(ck, object_id)
        names = list(entries(stored))
        assert not any(name.startswith(gitpart.HISTORY) for name in names)
        assert history not in stored
        assert not any(name.startswith("work") for name in names)
        assert "git.json" not in names
        [line] = [item for item in ck.lines if "checkpoint_taken" in item]
        assert f"history_files=1 history_bytes={len(history)} repos=0 unsaved=1" in line
        assert "workspace_files=1 workspace_bytes=5 stored_workspace_bytes=0" in line
        # Review 2 of #1042 at f6342778: the restore stages an empty `work/` also without a repository, so the
        # guest replaces a workspace the sandbox still has (A -> B -> A); no references file without references
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        await start(ck)
        staged = entries(ck.guest.staged[session_id(2)])
        assert [name for name in staged if name.startswith("work")] == ["work"]
        assert real_stage(session_id(2), ck.guest.staged[session_id(2)])["files"] >= 1  # the guest's own stage

    run(rig, body)


def test_the_conversation_of_a_guest_without_the_rule_reaches_the_hub_without_its_pictures(rig: Rig) -> None:
    """ADR-072 addendum 2026-12-12 "a checkpoint holds no picture": a guest without `CHECKPOINT-EXCLUDE` exports the
    pictures of its conversation and its screenshots; the hub gets neither - the workspace leaves as every workspace,
    and the runner replaces every picture of the conversation by the hub's placeholder (`gitpart.strip`). A guest with
    the change cleaned its conversation itself: the runner leaves it byte for byte."""
    picture = json.dumps(
        {"type": "user", "message": {"content": [{"type": "image", "source": {"data": "iVBORw0KGgoPICTURE="}}]}}
    ).encode()
    conversation = TURN + picture + b"\n"
    screenshot = b"\x89PNG screenshot bytes"

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        ck.guest.archives[sid] = archive(work={".browser/screenshots/a.png": screenshot}, transcript=conversation)
        stored = uploaded(ck, await checkpoint_object(ck, sid))
        assert b"iVBORw0KGgoPICTURE=" not in stored
        assert screenshot not in stored
        cleaned = entries(stored)[CONVERSATION] or b""
        placeholder = checkpoint.exclude_rule(ck.pk.kit.session_env.desired)["image_placeholder"]  # type: ignore[index]
        assert json.loads(cleaned.split(b"\n")[2])["message"]["content"] == [{"type": "text", "text": placeholder}]
        # a guest with the rule: what it exported is what the hub gets
        await guest_changes(ck, guest_features.EXCLUDE.name)
        ck.guest.archives[sid] = archive(work={}, transcript=conversation + TURN)
        stored = uploaded(ck, await checkpoint_object(ck, sid))
        assert entries(stored)[CONVERSATION] == conversation + TURN

    run(rig, body)


async def sealed_before(ck: Any, sid: str, path: Path) -> str:
    """A checkpoint of `path` sealed and uploaded as a runner before 2026-12-12 did (the archive as `gitpart.reduce`
    wrote it): the restore of today must still take it."""
    async with ck.pk.env.pool.connection() as conn:
        key = await current_key(conn, ck.contexts.sessions.storage_key, WG)
        session = await records.get(conn, sid)
    assert key is not None
    assert session is not None
    stored = Checkpointer(ck.contexts)._seal(session, key, path)
    async with ck.pk.env.pool.connection() as conn:
        await store.insert_object(
            conn, manifest=stored.manifest, sig=stored.sig, source="local", state="sealed", size=stored.bytes,
            at=ck.contexts.now(),
        )  # fmt: skip
    assert await Checkpointer(ck.contexts).upload_round() == 1
    return stored.object_id


def legacy_archive(tmp: Path, work: dict[str, bytes], dropped: list[str]) -> Path:
    """`git.json` v1 and the workspace files git did not hold, as the runner sealed them before 2026-12-12."""
    found = base()
    inside = {path[len(REPO_DIR) + 1 :] for path in work if path.startswith(f"{REPO_DIR}/")}
    repo = {
        "dir": REPO_DIR,
        "repo": found.repo,
        "commit": FIRST,
        "branch": "main",
        "files": dict(sorted(found.files.items())),
        "deleted": sorted(set(found.files) - inside),
        "dropped": dropped,
    }
    kept = {
        path: data
        for path, data in work.items()
        if found.files.get(path[len(REPO_DIR) + 1 :]) != gitobj.blob_sha(data) and "node_modules" not in path
    }
    data = tar_bytes(
        [
            ("context.json", json.dumps(context_json()).encode()),
            ("git.json", json.dumps({"v": 1, "repos": [repo]}).encode()),
            *_transcript(),
            *((f"work/{path}", content) for path, content in kept.items()),
        ]
    )
    path = tmp / "sealed-before.tar"
    path.write_bytes(data)
    return path


def _transcript() -> list[tuple[str, bytes | None]]:
    return [("transcript", None), (CONVERSATION, TURN)]


def test_a_checkpoint_sealed_before_waits_aside_on_another_device(rig: Rig, tmp_path: Path) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        work[f"{REPO_DIR}/new.txt"] = b"uncommitted\n"
        work[f"{REPO_DIR}/.env"] = b"ignored but kept\n"
        object_id = await sealed_before(ck, sid, legacy_archive(tmp_path, work, ["node_modules"]))
        await forget_cache(ck)  # another device: neither the checkpoint nor a copy of a blob is here
        name_context(ck, 2, object_id)
        request = await start(ck)
        note = request["restore"]["note"]
        assert f"github.checkout of example-org/example-repo at {FIRST} (branch main)" in note
        assert f"must be installed or built again: {REPO_DIR}/node_modules." in note
        staged = entries(ck.guest.staged[session_id(2)])
        assert staged[f"work/{gitpart.PENDING}/{REPO_DIR}/new.txt"] == b"uncommitted\n"
        assert staged[f"work/{gitpart.PENDING}/{REPO_DIR}/.env"] == b"ignored but kept\n"
        assert not any("node_modules" in path for path in staged)
        async with ck.pk.env.pool.connection() as conn:
            assert await gittree.bases(conn, session_id(2)) == []

    run(rig, body)


def test_a_checkpoint_sealed_before_restores_from_the_copies_on_this_device(rig: Rig, tmp_path: Path) -> None:
    """The device still holds the blobs that checkpoint left out (its store only ages out): the whole workspace comes
    back and the restored session knows the base."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        sid = await ck.pk.add_session(state="idle")
        for data in COMMITTED.values():
            ck.contexts.blobs.put(gitobj.blob_sha(data), io.BytesIO(data), len(data))
        work = {f"{REPO_DIR}/{path}": data for path, data in COMMITTED.items()}
        object_id = await sealed_before(ck, sid, legacy_archive(tmp_path, work, []))
        await forget_cache(ck)
        name_context(ck, 2, object_id)
        request = await start(ck)
        assert "were not restored" not in request["restore"]["note"]
        staged = entries(ck.guest.staged[session_id(2)])
        restored = {path: data for path, data in staged.items() if data is not None and path.startswith("work/")}
        assert restored == {f"work/{path}": data for path, data in work.items()}
        async with ck.pk.env.pool.connection() as conn:
            [adopted] = await gittree.bases(conn, session_id(2))
        assert (adopted.dir, adopted.commit, dict(adopted.files)) == (REPO_DIR, FIRST, dict(base().files))

    run(rig, body)
