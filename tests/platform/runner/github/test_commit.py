"""U-RUN-github: `github.commit` (05-runner.md sections 12 step 3 and 12.1, 03-api.md section 9) through the operation
pipeline against the GitHub double and the real guest file code: one snapshot before the registration, parent from the
branch or the checkout, the exact Git Data API sequence, GitHub's tree equal to the local one, no ref update,
executable bits and links kept, `paths`, the dedupe fields, `tree_mismatch`, `secret_detected` for every pattern,
size limits, invalid exports and the scratch directory."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_guest.schema import SchemaSet
from agent_runner import bulkio
from agent_runner.contexts import env as context_env
from agent_runner.contexts import gittree
from agent_runner.crypto.ids import uuid7
from agent_runner.github import client as github_client
from agent_runner.github import commit, gitobj, merge_base, snapshot
from agent_runner.github.client import GitHubClient, GitHubError, GitHubOptions, RateGate
from agent_runner.github.snapshot import SnapFile, Snapshot, SnapshotInvalid
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.operations.pipeline import ATTRIBUTE as PIPELINE_ATTRIBUTE
from agent_runner.sessions import records as session_records

from ..operations.kit import Rounds
from ..sync.fakehub import CONTRACTS
from .conftest import REPO, GitHub
from .run10_kit import R10, MockDouble, NoGit, known_user, no_git, no_pushes, refused, run10, world, writes
from .test_client import answering, mock_client

SCHEMAS = SchemaSet(CONTRACTS)
README = "README.md"
SENT = [
    f"GET /{REPO}.git/info/refs",
    f"POST /{REPO}.git/git-receive-pack",
    f"POST /repos/{REPO}/git/commits",
    f"POST /{REPO}.git/git-receive-pack",
]
"""What a commit sends (`gitsend.held`): the objects under a temporary ref, the one counted request, the ref's end."""
READ = [f"POST /{REPO}.git/git-upload-pack"] * 2
"""What its check reads: the tip of the branch and the parent's trees, both over the Git protocol."""
PERSON = {"name": "octo-user", "email": "101+octo-user@users.noreply.github.com"}
UNSIGNED = {"author": PERSON, "committer": PERSON, "co_authors": [], "signing": "none", "signer": {}}


def repo(github: GitHub) -> Any:
    return github.double.world.repo("octo-org", "hello")


def files_of(github: GitHub, commit_sha: str) -> dict[str, tuple[str, bytes]]:
    """`path -> (mode, content)` of a commit in the double."""
    objects = repo(github).objects
    tree = objects.commit(commit_sha).tree
    return {path: (entry.mode, objects.blob(entry.sha)) for path, entry in objects.files(tree).items()}


async def checked_out(r: R10, sid: str) -> Path:
    op = await r.run(sid, "github.checkout", {"repo": REPO})
    assert op.state == "succeeded", op.answer
    return r.guest.work(sid) / "repos" / "octo-org" / "hello"


def test_commit_of_a_new_branch_then_push_then_a_second_commit(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    main = repo(github).refs["refs/heads/main"]
    before = files_of(github, main)

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / README).write_text("changed\n")
        (root / "new.txt").write_text("new\n")
        (root / "src" / "app.py").unlink()
        start = len(r.journal())
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Change files."})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert SCHEMAS.errors("ops/github.commit.result.json", op.result) == []
        assert (op.result["parent_sha"], op.result["files_changed"]) == (main, 3)
        # ADR-798: the repository is still fresh from the checkout; the texts and the tree go in one push; ADR-2032:
        # the parent's tree and files come from one listing of the commit, no `GET /git/commits/{parent}` before it
        assert r.journal()[start:] == [
            READ[0],  # the checkout brought the parent's trees
            *SENT,
        ]
        after = files_of(github, op.result["commit_sha"])
        assert after == {
            **{path: value for path, value in before.items() if path != "src/app.py"},
            README: (gitobj.FILE_MODE, b"changed\n"),
            "new.txt": (gitobj.FILE_MODE, b"new\n"),
        }
        assert after["run.sh"][0] == gitobj.EXEC_MODE
        assert after["link"][0] == gitobj.LINK_MODE
        assert repo(github).objects.commit(op.result["commit_sha"]).message == "Change files."
        assert "refs/heads/work" not in repo(github).refs  # no ref update
        assert r.ok.hub.requests[-1]["dedupe"] is not None
        assert r.guest.exports[-1] == (sid, "repos/octo-org/hello", None)
        assert r.scratch() == []
        pushed = await r.run(
            sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": op.result["commit_sha"]}
        )
        assert pushed.state == "succeeded", pushed.answer
        assert repo(github).refs["refs/heads/work"] == op.result["commit_sha"]
        (root / "new.txt").write_text("newer\n")
        (root / "deep").mkdir()
        (root / "deep" / "x.txt").write_text("x\n")
        start = len(r.journal())
        second = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "More."})
        assert second.result is not None, second.answer
        assert (second.result["parent_sha"], second.result["files_changed"]) == (op.result["commit_sha"], 2)
        # ADR-2032: the parent is this session's own commit, whose listing the first commit kept - no tree read
        assert not [line for line in r.journal()[start:] if line.startswith(f"GET /repos/{REPO}/git/trees/")]
        latest = files_of(github, second.result["commit_sha"])
        assert latest == {**after, "new.txt": (gitobj.FILE_MODE, b"newer\n"), "deep/x.txt": (gitobj.FILE_MODE, b"x\n")}
        line = f"runner.github commit_blobs operation_id={second.id} way=git uploads=0 binary=0 large=0 fallback=0"
        assert line in r.ok.lines

    run10(store_dsn, github, tmp_path, body)


async def rests_unsaved(r: R10, sid: str) -> None:
    """The session stands on a commit it never pushed, and its turn ended with that answer."""
    async with r.ok.env.pool.connection() as conn:
        [tip] = await gittree.tips(conn, sid)
        assert tip.unpushed
        await conn.execute(
            "INSERT INTO runner.context_session (session_id, task_id, org_id, wg_id, turn_ended, workspace_state)"
            " SELECT id, task_id, org_id, wg_id, true, 'git_unsaved' FROM runner.session WHERE id = %s"
            " ON CONFLICT (session_id) DO UPDATE SET turn_ended = true, workspace_state = 'git_unsaved',"
            " due_at = NULL",
            (sid,),
        )


async def pushed_and_told(r: R10, sid: str, sha: str, rests: str) -> None:
    """The push wakes the export loop for the session at rest, only once the loop can see that it is due. Red before:
    the loop slept until its next poll, up to 15 seconds later."""
    rounds = Rounds(r.ok.env.pool.conninfo)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(context_env, "existing", lambda _context: rounds)
        await pushed(r, sid, "work", sha)
    assert rounds.due
    assert all(rests in due for due in rounds.due)


async def asked_again(r: R10, sid: str, commit_sha: str) -> None:
    """The session's commit is saved, and its rest is due for a new answer."""
    async with r.ok.env.pool.connection() as conn:
        [tip] = await gittree.tips(conn, sid)
    assert (tip.base.commit, tip.unpushed) == (commit_sha, False)
    due = "SELECT due_at IS NOT NULL FROM runner.context_session WHERE session_id = %s"
    assert await r.ok.env.rows(due, sid) == [(True,)]


@pytest.mark.parametrize("itself", [False, True])
def test_a_push_asks_its_own_session_again_and_no_other(
    store_dsn: str, start_github: Any, tmp_path: Path, *, itself: bool
) -> None:
    """ADR-4681 section 8: the session that made the commit rests on it and holds the task as unsaved. A push of the
    session `itself` that ends only after the session was answered for releases it. Red before for a push of the next
    session: on the same device it released this one, on another device never, although it must make no difference
    (E-92)."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        first = await r.session()
        root = await checked_out(r, first)
        (root / README).write_text("changed\n")
        made = await r.run(first, "github.commit", {"repo": REPO, "branch": "work", "message": "Change a file."})
        assert made.result is not None, made.answer
        pusher = first if itself else await r.session(2)
        await rests_unsaved(r, first)
        if itself:
            await pushed_and_told(r, pusher, made.result["commit_sha"], first)
            await asked_again(r, first, made.result["commit_sha"])
            return
        await pushed(r, pusher, "work", made.result["commit_sha"])
        assert (await tip_of(r, first)).unpushed
        rest = "SELECT due_at, workspace_state FROM runner.context_session WHERE session_id = %s"
        assert await r.ok.env.rows(rest, first) == [(None, "git_unsaved")]

    run10(store_dsn, github, tmp_path, body)


def test_a_push_of_a_commit_made_on_an_unpushed_one_saves_both(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """ADR-4681 section 8: the session goes on from its own commit it never pushed, and pushes the one made on it. Red
    before: only the pushed commit counted as saved, although the branch names the other one as well."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        first = await r.session()
        root = await checked_out(r, first)
        (root / README).write_text("changed\n")
        made = await r.run(first, "github.commit", {"repo": REPO, "branch": "work", "message": "Change a file."})
        assert made.result is not None, made.answer
        below = made.result["commit_sha"]
        taken = await r.run(first, "github.checkout", {"repo": REPO, "ref": below})
        assert taken.state == "succeeded", taken.answer
        (root / README).write_text("changed again\n")
        above = await committed(r, first, "work", below)
        await rests_unsaved(r, first)
        await pushed_and_told(r, first, above, first)
        await asked_again(r, first, above)
        rows = "SELECT commit_sha, pushed FROM runner.git_tree WHERE session_id = %s"
        assert {row[0]: row[1] for row in await r.ok.env.rows(rows, first)} == {below: True, above: True}

    run10(store_dsn, github, tmp_path, body)


def test_commit_with_paths_compares_only_below_them(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / README).write_text("only this\n")
        (root / "src" / "app.py").write_text("not this\n")
        (root / "run.sh").unlink()
        (root / "docs").mkdir()
        (root / "docs" / "a.md").write_text("a\n")
        params = {"repo": REPO, "branch": "work", "message": "Some.", "paths": [README, "docs", "run.sh"]}
        op = await r.run(sid, "github.commit", params)
        assert op.result is not None, op.answer
        after = files_of(github, op.result["commit_sha"])
        assert after[README] == (gitobj.FILE_MODE, b"only this\n")
        assert after["src/app.py"] == (gitobj.FILE_MODE, b"x = 1\n")
        assert after["docs/a.md"] == (gitobj.FILE_MODE, b"a\n")
        assert "run.sh" not in after
        assert op.result["files_changed"] == 3
        assert r.guest.exports[-1][2] == [README, "docs", "run.sh"]

    run10(store_dsn, github, tmp_path, body)


def test_commit_on_an_existing_branch_takes_its_head_as_parent(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    topic = repo(github).refs["refs/heads/topic"]

    async def body(r: R10) -> None:
        sid = await r.session()
        assert (await r.run(sid, "github.checkout", {"repo": REPO, "ref": "topic"})).state == "succeeded"
        (r.guest.work(sid) / "repos" / "octo-org" / "hello" / README).write_text("on topic\n")
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "refs/heads/topic", "message": "M."})
        assert op.result is not None, op.answer
        assert op.result["parent_sha"] == topic
        after = files_of(github, op.result["commit_sha"])
        assert after == {**files_of(github, topic), README: (gitobj.FILE_MODE, b"on topic\n")}
        assert repo(github).refs["refs/heads/topic"] == topic

    run10(store_dsn, github, tmp_path, body)


def workspace_tree(root: Path) -> dict[str, str]:
    """`{path: blob}` of the regular files of a checked-out directory (what a checkpoint counts against)."""
    return {
        path.relative_to(root).as_posix(): gitobj.blob_sha(path.read_bytes())
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink()
    }


async def tip_of(r: R10, sid: str) -> gittree.Tip:
    """The one repository directory of the session as a checkpoint reads it - decoded and packed alike."""
    async with r.ok.env.pool.connection() as conn:
        [found] = await gittree.tips(conn, sid)
        [packed] = await gittree.tips(conn, sid, decoded=False)
    assert packed.known == found.known
    assert packed.packed == (gittree.encode(found.tree) if found.known else gittree.UNKNOWN)
    return found


def head_of(tip: gittree.Tip) -> tuple[str, str | None] | None:
    return None if tip.head is None else (tip.head.commit, tip.head.branch)


async def committed(r: R10, sid: str, branch: str, parent: str) -> str:
    """A `github.commit` on `branch` whose parent is `parent`: the new commit."""
    op = await r.run(sid, "github.commit", {"repo": REPO, "branch": branch, "message": "On a branch."})
    assert op.result is not None, op.answer
    assert op.result["parent_sha"] == parent
    made: str = op.result["commit_sha"]
    return made


async def pushed(r: R10, sid: str, branch: str, sha: str) -> None:
    op = await r.run(sid, "github.push", {"repo": REPO, "branch": branch, "commit_sha": sha})
    assert op.state == "succeeded", op.answer


async def forgotten(r: R10, sid: str) -> None:
    """The runner holds no state of the session's directories, as for a session restored without its references: a
    commit goes on as before, with the log line `commit_base_unknown` (`commit.on_base`)."""
    async with r.ok.env.pool.connection() as conn:
        await conn.execute("DELETE FROM runner.git_tree WHERE session_id = %s", (sid,))


def logged(r: R10, monkeypatch: pytest.MonkeyPatch) -> Callable[..., bool]:
    """Whether the daemon's log stream, which a pre-check writes into (`merge_base.line_writer`), holds a line with
    every part given, from now on."""
    stream = io.StringIO()
    monkeypatch.setattr(r.ok.env.context, "log", stream, raising=False)

    def holds(*parts: str) -> bool:
        return any(all(part in line for part in parts) for line in stream.getvalue().splitlines())

    return holds


def test_a_commit_whose_parent_the_runner_has_no_tree_of_records_its_full_tree(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1042 at b3ccd0dc: the parent of a commit is the branch head at GitHub, which the runner need not
    have recorded (here `topic`, while the session checked out `main` and the runner holds no state of the directory).
    The commit's tree is recorded all the same - the parent's listing at GitHub with the commit's changes, without
    links -, so the push makes it the base with the session's branch and the tree a checkpoint counts against is the
    workspace's."""
    github = start_github(world=world())
    topic = repo(github).refs["refs/heads/topic"]

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        await forgotten(r, sid)
        holds = logged(r, monkeypatch)
        (root / README).write_text("on topic\n")
        start = len(r.journal())
        made = await committed(r, sid, "topic", topic)
        # the parent's listing read again after the commit is the client's kept answer of the pre-check: no request
        assert r.journal()[start:] == [
            *READ,
            *SENT,
        ]
        assert holds("runner.github commit_base_unknown operation_id=", f"head={topic}")
        await pushed(r, sid, "topic", made)
        found = await tip_of(r, sid)
        assert (found.base.commit, found.base.branch, found.head, found.known) == (made, "topic", None, True)
        assert dict(found.tree) == workspace_tree(root)  # no link, the commit's changes applied
        assert "link" not in found.tree
        assert found.tree[README] == gitobj.blob_sha(b"on topic\n")

    run10(store_dsn, github, tmp_path, body)


def test_a_commit_whose_parent_github_does_not_list_is_recorded_with_an_unknown_tree(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1042 at b3ccd0dc: when GitHub does not list the parent at the commit, the commit is recorded with
    an unknown tree - the directory's reference all the same, which the push makes the base with the session's branch
    (a checkpoint naming it is uncounted, never every file reported lost); the next commit on it is whole again. The
    runner holds no state of the directory before (`forgotten`), so the parent is no row of it."""
    github = start_github(world=world())
    feature = repo(github).refs["refs/heads/feature"]
    real, calls = commit._parent_files, []

    async def parent_files(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[2])
        if len(calls) == 2:  # the executor's read, after the pre-check's
            raise GitHubError("server_error", status=503, retryable=True)
        return await real(*args, **kwargs)

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        await forgotten(r, sid)
        monkeypatch.setattr(commit, "_parent_files", parent_files)
        made = await committed(r, sid, "feature", feature)
        assert calls == [feature, feature]
        assert any("commit_tree_unknown operation_id=" in line and "error=GitHubError" in line for line in r.ok.lines)
        await pushed(r, sid, "feature", made)
        found = await tip_of(r, sid)
        assert (found.base.commit, found.base.branch, found.head, found.known) == (made, "feature", None, False)
        # the next commit's parent has an unknown tree: GitHub lists it now, the tree is whole again
        monkeypatch.setattr(commit, "_parent_files", real)
        (root / README).write_text("on feature\n")
        later = await committed(r, sid, "feature", made)
        found = await tip_of(r, sid)
        assert (head_of(found), found.known) == ((later, "feature"), True)
        assert dict(found.tree) == workspace_tree(root)

    run10(store_dsn, github, tmp_path, body)


def test_checked_out_keeps_the_regular_files_a_checkout_writes() -> None:
    blob, link, sub = "a" * 40, "b" * 40, "c" * 40
    listing = {
        "a.py": (gitobj.FILE_MODE, blob),
        "run.sh": (gitobj.EXEC_MODE, blob),
        "link": (gitobj.LINK_MODE, link),
        "vendor/sub": ("160000", sub),
        "CLAUDE.md": (gitobj.FILE_MODE, blob),
        "docs/.claude/settings.json": (gitobj.FILE_MODE, blob),
    }
    assert gittree.checked_out(listing) == {"a.py": blob, "run.sh": blob}


def test_dedupe_fields_follow_the_snapshot(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / README).write_text("one\n")
        params = {"repo": REPO, "branch": "work", "message": "M."}
        first = await r.run(sid, "github.commit", params)
        again = await r.run(sid, "github.commit", params)
        (root / README).write_text("two\n")
        other = await r.run(sid, "github.commit", params)
        tags = [request["dedupe"]["tag"] for request in r.ok.hub.requests[-3:]]
        assert tags[0] == tags[1] != tags[2]
        assert first.result is not None
        assert again.result is not None
        assert other.result is not None
        assert first.result["tree_sha"] == again.result["tree_sha"] != other.result["tree_sha"]

    run10(store_dsn, github, tmp_path, body)


def test_tree_mismatch_and_a_retried_5xx(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_pushes(monkeypatch)
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / README).write_text("x\n")
        params = {"repo": REPO, "branch": "work", "message": "M."}
        # ADR-798: a tree built from inline texts that does not match is built again from blobs
        github.faults({"route": "POST /repos/{owner}/{repo}/git/trees", "kind": "tree_mismatch", "times": 1})
        start = len(r.journal())
        mended = await r.run(sid, "github.commit", params)
        assert mended.state == "succeeded", mended.answer
        assert writes(r.journal()[start:]) == [
            f"POST /repos/{REPO}/git/trees",
            f"POST /repos/{REPO}/git/blobs",
            f"POST /repos/{REPO}/git/trees",
            f"POST /repos/{REPO}/git/commits",
        ]
        (root / README).write_text("y\n")
        github.faults({"route": "POST /repos/{owner}/{repo}/git/trees", "kind": "tree_mismatch", "times": 2})
        mismatch = await r.run(sid, "github.commit", params)
        assert (mismatch.state, mismatch.error_code, mismatch.retryable) == ("failed", "tree_mismatch", False)
        assert r.scratch() == []
        github.faults({"route": "POST /repos/{owner}/{repo}/git/commits", "kind": "error", "times": 1})
        retried = await r.run(sid, "github.commit", params)
        assert (retried.state, retried.attempt) == ("succeeded", 2)
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body)


def test_files_that_are_no_text_or_beyond_the_inline_room_go_as_blobs(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-798: texts go inline into the tree up to `INLINE_BYTES` per commit; a file with a NUL byte, one that is no
    UTF-8 and one beyond that room are posted as blobs of their own."""
    github = start_github(world=world())
    monkeypatch.setattr(commit, "INLINE_BYTES", 4)
    no_pushes(monkeypatch)

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / "a.txt").write_text("abc\n")  # 4 bytes: the whole room
        (root / "b.txt").write_text("b\n")  # beyond the room
        (root / "c.txt").write_text("abc\n")  # the text of a.txt at another path, beyond the room: a blob (review 2)
        (root / "dup1.bin").write_bytes(b"\x00x")
        (root / "dup2.bin").write_bytes(b"\x00x")  # the same content again: posted once
        (root / "nul.bin").write_bytes(b"a\x00b")
        (root / "latin.txt").write_bytes(b"caf\xe9\n")
        start = len(r.journal())
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Add files."})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        posted = writes(r.journal()[start:])
        assert posted.count(f"POST /repos/{REPO}/git/blobs") == 5  # b, c, dup (once), latin, nul
        line = f"runner.github commit_blobs operation_id={op.id} way=rest uploads=5 binary=3 large=2 fallback=0"
        assert line in r.ok.lines  # counts only, no path and no content
        after = files_of(github, op.result["commit_sha"])
        assert after["a.txt"][1] == after["c.txt"][1] == b"abc\n"
        assert after["b.txt"][1] == b"b\n"
        assert after["dup1.bin"][1] == after["dup2.bin"][1] == b"\x00x"
        assert after["nul.bin"][1] == b"a\x00b"
        assert after["latin.txt"][1] == b"caf\xe9\n"

    run10(store_dsn, github, tmp_path, body)


def test_the_blobs_after_a_different_inline_tree_are_the_contents_not_yet_posted(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2342: after GitHub built another tree from the inline texts, each distinct inline content not
    already posted goes as a blob, then the tree again: `a.txt` went as the blob of `c.txt`, `d.txt` is `b.txt`."""
    github = start_github(world=world())
    monkeypatch.setattr(commit, "INLINE_BYTES", 8)
    no_pushes(monkeypatch)

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / "a.txt").write_text("abc\n")  # inline, 4 bytes
        (root / "b.txt").write_text("b\n")  # inline, 2 bytes
        (root / "c.txt").write_text("abc\n")  # the text of a.txt beyond the room: a blob before the tree
        (root / "d.txt").write_text("b\n")  # inline, the last 2 bytes, the content of b.txt
        github.faults({"route": "POST /repos/{owner}/{repo}/git/trees", "kind": "tree_mismatch", "times": 1})
        start = len(r.journal())
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "Add files."})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert writes(r.journal()[start:]) == [
            f"POST /repos/{REPO}/git/blobs",  # c.txt
            f"POST /repos/{REPO}/git/trees",
            f"POST /repos/{REPO}/git/blobs",  # b.txt and d.txt once; a.txt not again
            f"POST /repos/{REPO}/git/trees",
            f"POST /repos/{REPO}/git/commits",
        ]
        assert (
            f"runner.github commit_blobs operation_id={op.id} way=rest uploads=2 binary=0 large=1 fallback=1"
            in r.ok.lines
        )
        after = files_of(github, op.result["commit_sha"])
        assert after["a.txt"][1] == after["c.txt"][1] == b"abc\n"
        assert after["b.txt"][1] == after["d.txt"][1] == b"b\n"

    run10(store_dsn, github, tmp_path, body)


def upload_case(tmp_path: Path) -> tuple[dict[str, Any], str]:
    """Two paths with the same text and a deletion, the text stored in the scratch directory as a snapshot keeps it."""
    text = b"same\n"
    sha = gitobj.blob_sha(text)
    stored = snapshot.blob_path(tmp_path, sha)
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(text)
    entries = [
        {"path": "gone.txt", "mode": gitobj.FILE_MODE, "type": "blob", "sha": None},
        {"path": "x.txt", "mode": gitobj.FILE_MODE, "type": "blob", "sha": sha},
        {"path": "y.txt", "mode": gitobj.FILE_MODE, "type": "blob", "sha": sha},
    ]
    return {"entries": entries, "parent_tree": "p" * 40}, sha


def test_a_refused_tree_with_inline_texts_is_built_from_blobs(tmp_path: Path) -> None:
    """Review 2 of ADR-798: GitHub refusing the tree that carries the texts inline (a body too large, a text it does
    not take) is no failure of the commit: the texts go as blobs, each content once, and the tree is built again."""
    data, sha = upload_case(tmp_path)
    transport = answering(
        httpx.Response(422, json={"message": "Invalid tree info"}),
        httpx.Response(201, json={"sha": sha}),
        httpx.Response(201, json={"sha": "t" * 40}),
    )

    async def body() -> None:
        async with mock_client(transport) as client:
            await commit._upload(client, "o/r", data, commit._reader(tmp_path), tree_sha="t" * 40)

    asyncio.run(body())
    seen = transport.seen  # type: ignore[attr-defined]
    assert [request.url.path.rsplit("/", 1)[-1] for request in seen] == ["trees", "blobs", "trees"]
    first, last = json.loads(seen[0].content)["tree"], json.loads(seen[2].content)["tree"]
    assert [entry.get("content") for entry in first] == [None, "same\n", "same\n"]
    assert [entry.get("sha") for entry in last] == [None, sha, sha]


def test_a_tree_refused_for_a_moment_or_without_inline_texts_fails_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, sha = upload_case(tmp_path)

    async def upload(*answers: httpx.Response) -> None:
        async with mock_client(answering(*answers)) as client:
            await commit._upload(client, "o/r", data, commit._reader(tmp_path), tree_sha="t" * 40)

    with pytest.raises(GitHubError) as moment:  # retryable: the pipeline tries the commit again
        asyncio.run(upload(httpx.Response(502)))
    assert moment.value.retryable
    monkeypatch.setattr(commit, "INLINE_BYTES", 0)
    with pytest.raises(GitHubError) as refused_tree:  # no text went inline: GitHub's refusal stands
        asyncio.run(upload(httpx.Response(201, json={"sha": sha}), httpx.Response(422, json={"message": "No."})))
    assert refused_tree.value.kind == "unprocessable"


def test_inline_text_is_utf8_without_nul() -> None:
    assert commit.inline_text("é\n".encode()) == "é\n"
    assert commit.inline_text(b"a\x00") is None
    assert commit.inline_text(b"\xff") is None


@pytest.mark.parametrize(
    "secret",
    [
        "-----BEGIN RSA " + "PRIVATE KEY-----",
        "-----BEGIN " + "PRIVATE KEY-----",
        "ghp_" + "a" * 36,
        "gho_" + "B" * 20,
        "ghu_" + "1" * 20,
        "github_pat_" + "x" * 30,
        "sk-ant-" + "api03-" + "k" * 20,
        "sk-or-" + "v1-" + "k" * 20,
        "AKIA" + "ABCDEFGHIJKLMNOP",
    ],
)
def test_scan_finds_every_secret_pattern(tmp_path: Path, secret: str) -> None:
    content = f"prefix {secret} suffix\n".encode()
    blob = gitobj.blob_sha(content)
    (tmp_path / "blobs").mkdir()
    (tmp_path / "blobs" / blob).write_bytes(content)
    with pytest.raises(CheckFailed) as caught:
        commit.scan(tmp_path, [{"path": "a", "sha": None}, {"path": "b", "sha": blob}])
    assert caught.value.code == "secret_detected"


def test_a_secret_refuses_the_commit_before_registration(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / "config.env").write_text("KEY=AKIA" + "ABCDEFGHIJKLMNOP\n")
        start = len(r.journal())
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "M."})
        assert refused(op) == "secret_detected"
        assert writes(r.journal()[start:]) == []
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body)


def test_a_commit_without_changes_is_refused_before_registration(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """KOR-10 (AUD-02 NB-03): a snapshot equal to the parent is the formal refusal `no_changes` at the check; nothing
    is registered and nothing goes to GitHub (before: an empty tree, GitHub `422`, `upstream_error`)."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        start = len(r.journal())
        params = {"repo": REPO, "branch": "work", "message": "M."}
        assert refused(await r.run(sid, "github.commit", params)) == "no_changes"
        (root / "notes.txt").write_text("new\n")
        assert refused(await r.run(sid, "github.commit", {**params, "paths": [README]})) == "no_changes"
        assert writes(r.journal()[start:]) == []
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body)


def test_an_allowed_empty_commit_keeps_the_parent_tree(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """DRAFT-PR: `allow_empty: true` makes the signed initial commit a task opens its draft pull request with before it
    writes code - the parent's tree, no tree posted; with a change it is an ordinary commit."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        start = len(r.journal())
        params = {"repo": REPO, "branch": "work", "message": "Open the draft pull request.", "allow_empty": True}
        done = await r.run(sid, "github.commit", params)
        assert done.state == "succeeded", done.answer
        assert done.result is not None
        assert done.result["files_changed"] == 0
        objects = repo(github).objects
        assert done.result["tree_sha"] == objects.commit(done.result["parent_sha"]).tree
        assert objects.commit(done.result["commit_sha"]).tree == done.result["tree_sha"]
        posted = writes(r.journal()[start:])
        assert not any("/git/trees" in line or "/git/blobs" in line for line in posted), posted
        assert any("/git/commits" in line for line in posted), posted
        assert files_of(github, done.result["commit_sha"]) == files_of(github, done.result["parent_sha"])
        (root / "notes.txt").write_text("new\n")
        changed = await r.run(sid, "github.commit", {**params, "message": "Add notes."})
        assert changed.state == "succeeded", changed.answer
        assert changed.result is not None
        assert changed.result["files_changed"] == 1

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("allow_empty", [True, False])
def test_a_listing_whose_sha_names_another_tree_writes_nothing(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_empty: bool
) -> None:
    """Review 2 of #2313: a listing whose `sha` names another existing tree of the same format than its files make
    passes `merge_base.commit_listing`. `commit._parent_files` requires the tree the listed entries make
    (`merge_base.listing_tree`), so the answer is `upstream_error` and nothing is posted - no empty commit on the other
    tree (`allow_empty`) and no `no_changes` decided on a tree the listing does not describe."""
    github = start_github(world=world())
    other = repo(github).objects.commit(repo(github).refs["refs/heads/topic"]).tree
    real = merge_base.commit_listing

    async def commit_listing(*args: Any) -> tuple[str, dict[str, Any]]:
        _tree, listing = await real(*args)
        return other, listing  # the parent's files with the root tree of another commit

    async def body(r: R10) -> None:
        sid = await r.session()
        await checked_out(r, sid)
        assert other != repo(github).objects.commit(repo(github).refs["refs/heads/main"]).tree
        monkeypatch.setattr(merge_base, "commit_listing", commit_listing)
        start = len(r.journal())
        params = {"repo": REPO, "branch": "work", "message": "M.", **({"allow_empty": True} if allow_empty else {})}
        assert refused(await r.run(sid, "github.commit", params)) == "upstream_error"
        assert writes(r.journal()[start:]) == []
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body)


def test_every_spelling_of_a_repository_shares_one_directory(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """KOR-10 (AUD-02 NB-04): GitHub names are case-insensitive, so are the allow-list and the dedupe; the checkout
    goes to `repos/<owner>/<name>` in lower case, names it in `dir`, and a commit in another spelling exports it."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        op = await r.run(sid, "github.checkout", {"repo": "Octo-Org/Hello"})
        assert op.state == "succeeded", op.answer
        assert op.result is not None
        assert op.result["dir"] == "repos/octo-org/hello"
        (r.guest.work(sid) / op.result["dir"] / "notes.txt").write_text("new\n")
        done = await r.run(sid, "github.commit", {"repo": "octo-org/HELLO", "branch": "work", "message": "M."})
        assert done.state == "succeeded", done.answer
        assert done.result is not None
        assert done.result["files_changed"] == 1

    run10(store_dsn, github, tmp_path, body)


def test_precheck_refusals(store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        params = {"repo": REPO, "branch": "work", "message": "M."}
        no_git(monkeypatch)
        assert refused(await r.run(sid, "github.commit", params)) == "not_found"  # no checkout, no branch
        on_topic = {**params, "branch": "topic"}
        assert refused(await r.run(sid, "github.commit", on_topic)) == "not_found"  # no workspace directory
        await checked_out(r, sid)
        github.faults({"route": "GET /repos/{owner}/{repo}/git/trees/{tree}", "kind": "truncated", "limit": 1})
        assert refused(await r.run(sid, "github.commit", params)) == "size_exceeded"
        # GitHub truncates a tree every time, the double only once: the runner keeps a tree by its SHA (HOT-52)
        r.ok.env.context.github_settings.cache.clear()
        monkeypatch.setattr(snapshot, "MAX_EXPORT_BYTES", 100)
        assert refused(await r.run(sid, "github.commit", params)) == "size_exceeded"
        monkeypatch.undo()
        no_git(monkeypatch)
        r.guest.fail["export_files"] = GuestUnreachable("files_export")
        assert refused(await r.run(sid, "github.commit", params)) == "upstream_error"
        del r.guest.fail["export_files"]
        r.guest.export_override = lambda write: "0" * 64
        assert refused(await r.run(sid, "github.commit", params)) == "upstream_error"
        r.guest.export_override = None
        # GitHub failed: held and checked again (HOT-52), rejected only at the end of the wait; the repository's fresh
        # answer of the checkout (ADR-798) is dropped, so the pre-check asks GitHub for it
        r.ok.env.context.github_settings.cache.clear()
        github.faults({"route": "GET /repos/{owner}/{repo}", "kind": "error", "status": 502})
        assert refused(await r.ok.gave_up(await r.run(sid, "github.commit", params))) == "upstream_error"
        github.faults({"route": "GET /repos/{owner}/{repo}/git/ref/{ref}", "kind": "error", "status": 502})
        assert refused(await r.ok.gave_up(await r.run(sid, "github.commit", params))) == "upstream_error"
        hidden = await r.run(sid, "github.commit", {**params, "repo": "octo-org/hidden"})
        assert (hidden.state, hidden.held_reason) == ("received", "github_access")  # KOR-65: held with a next step
        delattr(r.ok.env.context, PIPELINE_ATTRIBUTE)
        assert refused(await r.run(sid, "github.commit", params)) == "not_found"
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, "octo-org/hidden"))


def test_a_revoked_token_and_an_unusable_credential(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        github.double.world.tokens.clear()
        params = {"repo": REPO, "branch": "work", "message": "M."}
        # held for the owner's connection (KOR-25), not registered
        commit = await r.run(sid, "github.commit", params)
        assert (commit.state, commit.held, commit.registration) == ("received", True, None)
        async with r.ok.env.pool.connection() as conn:
            await conn.execute('UPDATE runner.credential_cache SET record = record || \'{"ct": "AAAA"}\'::jsonb')
        checkout = await r.run(sid, "github.checkout", {"repo": REPO})
        assert (checkout.state, checkout.held, checkout.registration) == ("received", True, None)

    run10(store_dsn, github, tmp_path, body)


PARENT = "a" * 40
BAD_ENTRY = [{"path": "../x", "mode": "100644", "type": "blob"}]
SUBTREE = gitobj.tree_sha([(gitobj.FILE_MODE, "z.txt", gitobj.blob_sha(b"z\n"))])
"""A nonempty subtree; `LEFT_OUT_ROOT` is the root that names it as `a` (review 2 of #2342)."""
LEFT_OUT_ROOT = gitobj.tree_sha([(gitobj.TREE_MODE, "a", SUBTREE)])
"""The roots one entry `a` makes as a leaf of each mode, or as an empty subtree: a malformed entry under the root it
makes is refused by `gitobj.flatten` alone, never by the root comparison (review 1 of #2342)."""
UNKNOWN_ROOT = gitobj.tree_sha([("100600", "a", SUBTREE)])
FILE_ROOT = gitobj.tree_sha([(gitobj.FILE_MODE, "a", SUBTREE)])
LISTED_TREE_ROOT = gitobj.tree_sha([(gitobj.LISTED_TREE_MODE, "a", SUBTREE)])
EMPTY_SUBTREE_ROOT = gitobj.tree_sha([(gitobj.TREE_MODE, "a", gitobj.EMPTY_TREE)])


def entry_listing(**entry: object) -> dict[str, Any]:
    """A complete listing of one entry at path `a`."""
    return {"sha": "b" * 40, "truncated": False, "tree": [{"path": "a", **entry}]}


@pytest.mark.parametrize(
    "listing",
    [
        {"sha": "b" * 40, "truncated": False, "tree": BAD_ENTRY},  # an entry outside the git format
        {"sha": PARENT, "truncated": False, "tree": BAD_ENTRY},  # the commit named (as GitHub does), the same entry
        {"sha": "b" * 64, "truncated": False, "tree": []},  # a tree of another object format than the parent
        {"truncated": False, "tree": []},  # no tree named at all
        {"sha": "b" * 40, "truncated": False},  # a tree named, its entries not listed (`merge_base.listed_entries`)
        {"sha": "b" * 40, "truncated": False, "tree": None},  # a tree named, its listing null
        {"sha": "b" * 40, "truncated": False, "tree": {"path": "README.md"}},  # a tree named, its listing no list
        {"sha": gitobj.EMPTY_TREE, "tree": []},  # no `truncated`: never taken as complete (review 2 of #2342)
        {"sha": gitobj.EMPTY_TREE, "truncated": None, "tree": []},  # a null `truncated`
        {"sha": gitobj.EMPTY_TREE, "truncated": "false", "tree": []},  # a `truncated` that is no boolean
        {**entry_listing(mode="100600", sha=SUBTREE), "sha": UNKNOWN_ROOT},  # an unknown mode and no type
        {**entry_listing(mode="100600", type=None, sha=SUBTREE), "sha": UNKNOWN_ROOT},  # the same, a null type
        # an unknown mode with a type, an empty subtree under the root it makes
        {**entry_listing(mode="777777", type="tree", sha=gitobj.EMPTY_TREE), "sha": EMPTY_SUBTREE_ROOT},
        {**entry_listing(mode="100644", type=None, sha=SUBTREE), "sha": FILE_ROOT},  # a known mode with a null type
        {**entry_listing(mode="040000", type="blob", sha=SUBTREE), "sha": LISTED_TREE_ROOT},  # a mode, the wrong type
        {**entry_listing(mode="100644", type=5, sha=SUBTREE), "sha": FILE_ROOT},  # a type that is no string
        {**entry_listing(mode=100644, type="blob", sha=SUBTREE), "sha": FILE_ROOT},  # a mode that is no string
        {**entry_listing(mode="40000", sha=SUBTREE), "sha": LEFT_OUT_ROOT},  # a subtree without type and entries
        {**entry_listing(mode="40000", type=None, sha=SUBTREE), "sha": LEFT_OUT_ROOT},  # the same, a null type
    ],
)
def test_parent_answers_outside_the_git_format(store_dsn: str, tmp_path: Path, listing: dict[str, Any]) -> None:
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if path.endswith("/git/ref/heads/work"):
            return httpx.Response(200, json={"object": {"sha": PARENT}})
        if path.endswith(f"/git/trees/{PARENT}"):  # the one listing of the parent commit's tree
            return httpx.Response(200, json=listing)
        return httpx.Response(200, json={"default_branch": "main"})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        op = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "M."})
        assert refused(op) == "upstream_error"
        assert writes(sent) == []  # refused before anything is written
        # the log names why: the refusal itself says only that the repository could not be checked
        said = [line for line in r.ok.lines if "precheck_refused operation_id=" in line]
        assert said
        assert all("type=github.commit code=upstream_error" in line for line in said)
        assert any("kind=invalid_response at=" in line for line in said)

    run10(store_dsn, MockDouble(), tmp_path, body)


class ParentListing(NoGit):
    """A client whose every answer is `data`, the listing of the parent commit's tree."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    async def request(self, _method: str, _path: str, **_: Any) -> Any:
        return SimpleNamespace(data=self.data)


def test_the_parent_listing_is_flattened_outside_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """`commit._parent_files` flattens the parent's listing in the `bulkio` pool, never in the event loop's thread (a
    whole repository's listing blocks it for tens of milliseconds), with the same outcomes as before: the tree and the
    files, a cut listing `size_exceeded` with its sentence, a listing outside the git format `upstream_error`."""
    real = gitobj.flatten
    threads: list[int] = []

    def flatten(items: Any, fmt: str | None = None) -> dict[str, tuple[str, str]]:
        threads.append(threading.get_ident())
        return real(items, fmt)

    monkeypatch.setattr(gitobj, "flatten", flatten)
    blob = gitobj.blob_sha(b"x\n")
    entries = [{"path": "a", "mode": gitobj.FILE_MODE, "type": "blob", "sha": blob}]
    files = {"a": (gitobj.FILE_MODE, blob)}

    async def body() -> None:
        loop = threading.get_ident()
        whole: Any = ParentListing({"sha": PARENT, "truncated": False, "tree": entries})
        assert await commit._parent_files(whole, REPO, PARENT) == (gitobj.build_tree(files), files)
        assert threads
        assert loop not in threads
        cut: Any = ParentListing({"sha": PARENT, "truncated": True, "tree": entries})
        with pytest.raises(CheckFailed) as caught:
            await commit._parent_files(cut, REPO, PARENT)
        assert caught.value.code == "size_exceeded"
        assert caught.value.message == "The parent tree is too large to compare."
        threads.clear()
        unknown: Any = ParentListing({"sha": PARENT, "truncated": None, "tree": entries})
        with pytest.raises(GitHubError, match="invalid_response"):
            await commit._parent_files(unknown, REPO, PARENT)
        assert threads == []  # refused by `merge_base.listed_entries` before any walk of the listing
        outside: Any = ParentListing({"sha": PARENT, "truncated": False, "tree": [{**entries[0], "mode": "100600"}]})
        with pytest.raises(GitHubError, match="invalid_response"):
            await commit._parent_files(outside, REPO, PARENT)
        assert threads
        assert loop not in threads

    asyncio.run(body())


# -- the executor directly -------------------------------------------------------------------------------------


def executor_ctx(r: R10, found: Any, data: dict[str, Any], op_id: str | None = None) -> OperationContext:
    return OperationContext(
        context=r.ok.env.context,
        operation=SimpleNamespace(
            id=op_id or uuid7(),
            type="github.commit",
            actor_id=found.owner_id,
            owner_id=found.owner_id,
            wg_id=found.wg_id,
        ),  # type: ignore[arg-type]
        session=found,
        params={"repo": REPO, "branch": "work", "message": "M."},
        data=data,
        attempt=1,
        env=r.ok.kit.session_env,
    )


def test_executor_without_or_with_an_altered_snapshot(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())
    main = repo(github).refs["refs/heads/main"]

    async def body(r: R10) -> None:
        sid = await r.session()
        async with r.ok.env.pool.connection() as conn:
            found = await session_records.get(conn, sid)
        blob = gitobj.blob_sha(b"content\n")
        data = {
            "parent_sha": main,
            "parent_tree": repo(github).objects.commit(main).tree,
            "tree_sha": "c" * 40,
            "entries": [{"path": "f", "mode": "100644", "type": "blob", "sha": blob}],
            "files_changed": 1,
            "commit": UNSIGNED,
        }
        with pytest.raises(OperationFailed) as failed:
            await commit.execute(executor_ctx(r, found, data))
        assert failed.value.code == "not_found"
        op_id = uuid7()
        scratch = snapshot.fresh(r.ok.env.context, op_id, None)
        (scratch / "blobs").mkdir()
        (scratch / "blobs" / blob).write_bytes(b"altered\n")
        with pytest.raises(OperationFailed) as failed:
            await commit.execute(executor_ctx(r, found, data, op_id))
        assert failed.value.code == "not_found"
        assert r.scratch() == []

    run10(store_dsn, github, tmp_path, body)


def test_executor_refuses_a_blob_stored_under_another_sha(store_dsn: str, tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"sha": "d" * 40})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        async with r.ok.env.pool.connection() as conn:
            found = await session_records.get(conn, sid)
        blob = gitobj.blob_sha(b"content\n")
        op_id = uuid7()
        scratch = snapshot.fresh(r.ok.env.context, op_id, None)
        (scratch / "blobs").mkdir()
        (scratch / "blobs" / blob).write_bytes(b"content\n")
        data = {
            "parent_sha": "a" * 40,
            "parent_tree": "b" * 40,
            "tree_sha": "c" * 40,
            "entries": [{"path": "old", "mode": "100644", "type": "blob", "sha": None}, {"path": "f", "sha": blob}],
            "files_changed": 2,
            "commit": UNSIGNED,
        }
        assert found is not None
        with pytest.raises(OperationFailed) as failed:
            await commit.execute(executor_ctx(r, replace(found), data, op_id))
        assert failed.value.code == "tree_mismatch"
        assert r.scratch() == []

    run10(store_dsn, MockDouble(), tmp_path, body)


# -- plan ------------------------------------------------------------------------------------------------------


def snap(**files: bytes) -> Snapshot:
    return Snapshot(
        {path.replace("__", "/"): SnapFile(len(data), gitobj.blob_sha(data)) for path, data in files.items()}, []
    )


BASE = {
    "keep.txt": (gitobj.FILE_MODE, gitobj.blob_sha(b"keep")),
    "tool": (gitobj.EXEC_MODE, gitobj.blob_sha(b"tool")),
    "link": (gitobj.LINK_MODE, gitobj.blob_sha(b"keep.txt")),
    "vendor/lib": (gitobj.SUBMODULE_MODE, "1" * 40),
    "dir/a": (gitobj.FILE_MODE, gitobj.blob_sha(b"a")),
    "dir/ln": (gitobj.LINK_MODE, gitobj.blob_sha(b"a")),
}


def test_plan_keeps_modes_links_and_submodules_and_resolves_conflicts() -> None:
    found = commit.plan(
        BASE, snap(**{"keep.txt": b"keep", "tool": b"tool2", "dir": b"now a file", "link": b"real"}), None
    )
    entries = {entry["path"]: entry for entry in found.entries}
    assert entries["dir/a"] == {"path": "dir/a", "mode": gitobj.FILE_MODE, "type": "blob", "sha": None}
    assert entries["dir/ln"]["sha"] is None
    assert entries["tool"]["mode"] == gitobj.EXEC_MODE
    assert entries["link"] == {
        "path": "link",
        "mode": gitobj.FILE_MODE,
        "type": "blob",
        "sha": gitobj.blob_sha(b"real"),
    }
    assert entries["dir"]["sha"] == gitobj.blob_sha(b"now a file")
    assert "vendor/lib" not in entries
    assert "keep.txt" not in entries
    assert found.files_changed == 5
    expected = {
        "keep.txt": BASE["keep.txt"],
        "tool": (gitobj.EXEC_MODE, gitobj.blob_sha(b"tool2")),
        "link": (gitobj.FILE_MODE, gitobj.blob_sha(b"real")),
        "vendor/lib": BASE["vendor/lib"],
        "dir": (gitobj.FILE_MODE, gitobj.blob_sha(b"now a file")),
    }
    assert found.tree_sha == gitobj.build_tree(expected)
    deeper = commit.plan(BASE, snap(**{"keep.txt__x": b"x", "vendor__lib__y": b"y"}), ["keep.txt", "vendor"])
    entries = {entry["path"]: entry for entry in deeper.entries}
    assert entries["keep.txt"]["sha"] is None
    assert entries["vendor/lib"] == {"path": "vendor/lib", "mode": "160000", "type": "commit", "sha": None}
    assert set(entries) == {"keep.txt", "vendor/lib", "keep.txt/x", "vendor/lib/y"}


def test_plan_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    def code(**files: bytes) -> str:
        with pytest.raises(CheckFailed) as caught:
            commit.plan({}, snap(**files), None)
        return caught.value.code

    monkeypatch.setattr(commit, "MAX_CHANGES", 2)
    assert code(a=b"1", b=b"2", c=b"3") == "size_exceeded"
    monkeypatch.setattr(commit, "MAX_CHANGES", 500)
    monkeypatch.setattr(commit, "MAX_FILE", 3)
    assert code(a=b"1234") == "size_exceeded"
    monkeypatch.setattr(commit, "MAX_FILE", 10)
    monkeypatch.setattr(commit, "MAX_TOTAL", 5)
    assert code(a=b"123", b=b"456") == "size_exceeded"
    assert code(**{"a__..__b": b"x"}) == "path_invalid"
    assert commit.plan({}, snap(a=b"12"), None).files_changed == 1
    odd = {"a\\b": (gitobj.FILE_MODE, gitobj.blob_sha(b"x"))}
    assert commit.plan(odd, snap(**{"a\\b": b"x"}), None).files_changed == 0  # unchanged: no refusal
    with pytest.raises(CheckFailed):
        commit.plan(odd, snap(**{"a\\b": b"y"}), None)


def test_plan_keeps_what_the_export_skipped() -> None:
    skipped = Snapshot({}, [{"path": "keep.txt", "reason": "unreadable"}, {"path": "dir", "reason": "symlink"}])
    found = commit.plan(BASE, skipped, None)
    assert {entry["path"] for entry in found.entries} == {"tool"}  # only the executable file is deleted
    assert found.entries[0]["sha"] is None


def test_plan_never_touches_protected_names() -> None:
    """ATS-03 (B-09): the checkout never imports `.claude/`, `.mcp.json`, `CLAUDE.md` …, so their absence in the
    workspace is no deletion, and a protected file in a snapshot is never committed."""
    base = {
        **BASE,
        "CLAUDE.md": (gitobj.FILE_MODE, gitobj.blob_sha(b"rules")),
        ".claude/settings.json": (gitobj.FILE_MODE, gitobj.blob_sha(b"{}")),
        "sub/.mcp.json": (gitobj.FILE_MODE, gitobj.blob_sha(b"{}")),
    }
    unchanged = {"keep.txt": b"keep", "tool": b"tool", "dir__a": b"a"}
    found = commit.plan(
        base, snap(**unchanged, **{".claude__x": b"x", "CLAUDE.md": b"new", "x__.MCP.json": b"{}"}), None
    )
    assert found.entries == []
    assert found.tree_sha == gitobj.build_tree(base)
    scoped = commit.plan(base, snap(**unchanged), ["CLAUDE.md", "sub"])
    assert scoped.entries == []


def test_trim_keeps_only_the_blobs_to_upload(tmp_path: Path) -> None:
    (tmp_path / "blobs").mkdir()
    for name in ("a" * 40, "b" * 40):
        (tmp_path / "blobs" / name).write_bytes(b"x")
    snapshot.trim(tmp_path, {"a" * 40, None})
    assert [p.name for p in (tmp_path / "blobs").iterdir()] == ["a" * 40]


# -- read_export -----------------------------------------------------------------------------------------------


def export(
    manifest: Any, *members: tuple[str, bytes], kind: bytes = tarfile.REGTYPE, raw: bytes | None = None
) -> tuple[bytes, str]:
    data = raw if raw is not None else json.dumps(manifest).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as out:
        for name, content in ((snapshot.MANIFEST, data), *members):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.type = kind if name != snapshot.MANIFEST else tarfile.REGTYPE
            out.addfile(info, io.BytesIO(content) if info.isreg() else None)
    return buffer.getvalue(), hashlib.sha256(data).hexdigest()


def entry(path: str, content: bytes) -> dict[str, Any]:
    return {"path": path, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}


def read(tmp_path: Path, raw: bytes, digest: str) -> Snapshot:
    target = tmp_path / "export.tar"
    target.write_bytes(raw)
    return snapshot.read_export(target, digest, tmp_path / "blobs")


GOOD = {"files": [entry("a", b"A")], "skipped": [{"path": "l", "reason": "symlink"}]}


def test_read_export_stores_blobs(tmp_path: Path) -> None:
    raw, digest = export(GOOD, ("a", b"A"))
    found = read(tmp_path, raw, digest)
    assert found.files == {"a": SnapFile(1, gitobj.blob_sha(b"A"))}
    assert found.skipped == GOOD["skipped"]
    assert snapshot.read_blob(tmp_path, gitobj.blob_sha(b"A")) == b"A"


Case = Callable[[], tuple[bytes, str]]
BAD: list[Case] = [
    lambda: (export(GOOD, ("a", b"A"))[0], "0" * 64),
    lambda: export(None, raw=b"{not json"),
    lambda: export([]),
    lambda: export({"files": {}, "skipped": []}),
    lambda: export({"files": ["x"], "skipped": []}),
    lambda: export({"files": [{**entry("a", b"A"), "size": -1}], "skipped": []}),
    lambda: export({"files": [{**entry("a", b"A"), "sha256": "x"}], "skipped": []}),
    lambda: export({"files": [entry("a", b"A"), entry("a", b"A")], "skipped": []}),
    lambda: export({"files": [], "skipped": [{"path": "x", "reason": "other"}]}),
    lambda: export({"files": [], "skipped": [{"path": 5, "reason": "symlink"}]}),
    lambda: export(GOOD),
    lambda: export(GOOD, ("a", b"B")),
    lambda: export(GOOD, ("a", b"AA")),
    lambda: export(GOOD, ("b", b"A")),
    lambda: export(GOOD, ("a", b"A"), ("a", b"A")),
    lambda: export(GOOD, ("d", b""), kind=tarfile.DIRTYPE),
    lambda: export(GOOD, ("l", b""), kind=tarfile.SYMTYPE),
    # HOT-62: a mode outside git's two file modes, or modes for some files only
    lambda: export({"files": [{**entry("a", b"A"), "mode": "120000"}], "skipped": []}, ("a", b"A")),
    lambda: export({"files": [{**entry("a", b"A"), "mode": None}], "skipped": []}, ("a", b"A")),
    lambda: export({"files": [{**entry("a", b"A"), "mode": ["100755"]}], "skipped": []}, ("a", b"A")),
    lambda: export({"files": [{**entry("a", b"A"), "mode": {"x": 1}}], "skipped": []}, ("a", b"A")),
    lambda: export(
        {"files": [{**entry("a", b"A"), "mode": "100755"}, entry("b", b"B")], "skipped": []}, ("a", b"A"), ("b", b"B")
    ),
]


@pytest.mark.parametrize("case", BAD)
def test_read_export_refuses_exports_that_do_not_match(tmp_path: Path, case: Case) -> None:
    raw, digest = case()
    with pytest.raises(SnapshotInvalid):
        read(tmp_path, raw, digest)


def test_read_export_needs_the_manifest_first(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as out:
        info = tarfile.TarInfo("a")
        out.addfile(info, io.BytesIO(b""))
    with pytest.raises(SnapshotInvalid):
        read(tmp_path, buffer.getvalue(), "0" * 64)
    with pytest.raises(SnapshotInvalid):
        read(tmp_path, b"", "0" * 64)
    with pytest.raises(SnapshotInvalid):
        snapshot.read_blob(tmp_path, "e" * 40)


def test_blobs_of_a_sha256_repository_are_stored_and_read_by_their_sha256_id(tmp_path: Path) -> None:
    data = b"A"
    manifest = {"files": [entry("a", data)], "skipped": []}
    raw = json.dumps(manifest).encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as out:
        for name, content in ((snapshot.MANIFEST, raw), ("a", data)):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            out.addfile(info, io.BytesIO(content))
    export = tmp_path / "export.tar"
    export.write_bytes(buffer.getvalue())
    found = snapshot.read_export(export, hashlib.sha256(raw).hexdigest(), tmp_path / "blobs", gitobj.SHA256)
    blob = gitobj.blob_sha(data, gitobj.SHA256)
    assert found.files["a"].blob == blob
    assert snapshot.read_blob(tmp_path, blob) == data
    (tmp_path / "blobs" / blob).write_bytes(b"B")
    for name in (blob, blob[:63], "../" + blob[3:]):  # altered, and names that are no object ID
        with pytest.raises(SnapshotInvalid):
            snapshot.read_blob(tmp_path, name)


# -- modes (HOT-62) --------------------------------------------------------------------------------------------------


def test_read_export_keeps_the_modes(tmp_path: Path) -> None:
    manifest = {
        "files": [{**entry("a", b"A"), "mode": "100755"}, {**entry("b", b"B"), "mode": "100644"}],
        "skipped": [],
    }
    found = read(tmp_path, *export(manifest, ("a", b"A"), ("b", b"B")))
    assert found.modes is True
    assert {path: item.mode for path, item in found.files.items()} == {"a": "100755", "b": "100644"}
    older = read(tmp_path, *export(GOOD, ("a", b"A")))
    assert (older.modes, older.files["a"].mode) == (False, None)


def moded(executable: Sequence[str] = (), **files: bytes) -> Snapshot:
    return Snapshot(
        {
            path.replace("__", "/"): SnapFile(
                len(data),
                gitobj.blob_sha(data),
                gitobj.EXEC_MODE if path.replace("__", "/") in executable else gitobj.FILE_MODE,
            )
            for path, data in files.items()
        },
        [],
        True,
    )


def test_plan_takes_the_workspace_modes_where_the_directory_holds_them() -> None:
    files = {"keep.txt": b"keep", "tool": b"tool", "dir__a": b"a", "new.sh": b"new", "new.txt": b"plain"}
    # the directory holds git's modes: a mode-only change is a change, both ways, and new files take theirs
    found = commit.plan(BASE, moded(["keep.txt", "new.sh"], **files), None, kept=True)
    entries = {item["path"]: (item["mode"], item["sha"]) for item in found.entries}
    assert entries == {
        "keep.txt": (gitobj.EXEC_MODE, gitobj.blob_sha(b"keep")),
        "tool": (gitobj.FILE_MODE, gitobj.blob_sha(b"tool")),
        "new.sh": (gitobj.EXEC_MODE, gitobj.blob_sha(b"new")),
        "new.txt": (gitobj.FILE_MODE, gitobj.blob_sha(b"plain")),
    }
    # the same workspace in a directory imported before HOT-62: existing files keep the parent's modes
    legacy = commit.plan(BASE, moded(["keep.txt", "new.sh"], **files), None, kept=False)
    assert {item["path"]: item["mode"] for item in legacy.entries} == {
        "new.sh": gitobj.EXEC_MODE,
        "new.txt": gitobj.FILE_MODE,
    }
    # a guest before HOT-62 names no modes: as before
    older = commit.plan(BASE, snap(**files), None, kept=True)
    assert {item["path"]: item["mode"] for item in older.entries} == {
        "new.sh": gitobj.FILE_MODE,
        "new.txt": gitobj.FILE_MODE,
    }
    # unchanged modes are no change
    same = commit.plan(
        BASE, moded(["tool"], **{k: v for k, v in files.items() if not k.startswith("new")}), None, kept=True
    )
    assert same.files_changed == 0


@pytest.mark.parametrize(
    ("old", "mode", "kept", "expected"),
    [
        (None, "100755", False, "100755"),
        (None, None, True, "100644"),
        ((gitobj.EXEC_MODE, "s"), "100644", True, "100644"),
        ((gitobj.EXEC_MODE, "s"), "100644", False, "100755"),
        ((gitobj.FILE_MODE, "s"), "100755", True, "100755"),
        ((gitobj.FILE_MODE, "s"), None, True, "100644"),
        ((gitobj.LINK_MODE, "s"), "100755", False, "100755"),
        ((gitobj.SUBMODULE_MODE, "s"), None, False, "100644"),
    ],
)
def test_file_mode(old: tuple[str, str] | None, mode: str | None, kept: bool, expected: str) -> None:
    assert commit.file_mode(old, SnapFile(1, "s", mode), kept=kept) == expected


OWN_COMMIT = "c" * 40
OWN_FILES = {
    "a.txt": (gitobj.FILE_MODE, gitobj.blob_sha(b"a\n")),
    "bin/run.sh": (gitobj.EXEC_MODE, gitobj.blob_sha(b"#!/bin/sh\n")),
    "link": (gitobj.LINK_MODE, gitobj.blob_sha(b"a.txt")),
    "vendor": (gitobj.SUBMODULE_MODE, "d" * 40),
}
NEW_TEXT = gitobj.blob_sha(b"new\n")


def listing_of(files: dict[str, tuple[str, str]], sha: str) -> dict[str, Any]:
    """A recursive listing of `files` as the runner keeps it (`gitdata.listing_body`), in any order."""
    items = [(path, gitobj.LISTED_TREE_MODE, "tree", oid) for path, oid in gitobj.trees(files).items() if path]
    items += [(path, mode, gitobj.listed_type(mode), blob) for path, (mode, blob) in files.items()]
    tree = [{"path": path, "mode": mode, "type": kind, "sha": oid} for path, mode, kind, oid in items]
    return {"sha": sha, "tree": tree, "truncated": False}


OWN_ENTRIES = [
    {"path": "link", "mode": gitobj.LINK_MODE, "type": "blob", "sha": None},
    {"path": "a.txt", "mode": gitobj.EXEC_MODE, "type": "blob", "sha": OWN_FILES["a.txt"][1]},
    {"path": "bin/new/x.py", "mode": gitobj.FILE_MODE, "type": "blob", "sha": NEW_TEXT},
]
OWN_NEW = {
    "a.txt": (gitobj.EXEC_MODE, OWN_FILES["a.txt"][1]),
    "bin/run.sh": OWN_FILES["bin/run.sh"],
    "bin/new/x.py": (gitobj.FILE_MODE, NEW_TEXT),
    "vendor": OWN_FILES["vendor"],
}


def own(parent: object, **changed: Any) -> bytes | None:
    """`commit.own_listing` of the own commit of `OWN_ENTRIES`, from the kept listing `parent` of its parent (bytes as
    given, any other value as JSON; fields as `changed` names)."""
    found: dict[str, Any] = {
        "commit": OWN_COMMIT,
        "tree_sha": gitobj.build_tree(OWN_NEW),
        "entries": OWN_ENTRIES,
        "fmt": gitobj.SHA1,
    }
    raw = parent if isinstance(parent, bytes) else json.dumps(parent).encode("utf-8")
    return commit.own_listing(raw, **{**found, **changed})


def test_the_listing_of_an_own_commit_is_the_one_its_trees_make() -> None:
    """ADR-2032: the parent's listing with the commit's entries applied - modes, the submodule and every subtree, a tree
    before its entries in git's order."""
    raw = own(listing_of(OWN_FILES, PARENT))
    assert raw is not None
    found, expected = json.loads(raw), listing_of(OWN_NEW, OWN_COMMIT)
    tree = found.pop("tree")
    assert found == {name: value for name, value in expected.items() if name != "tree"}
    assert sorted(tree, key=str) == sorted(expected["tree"], key=str)
    assert [item["path"] for item in tree] == ["a.txt", "bin", "bin/new", "bin/new/x.py", "bin/run.sh", "vendor"]
    assert gitobj.flatten(tree) == OWN_NEW
    assert gitobj.listing_root(tree, gitobj.SHA1) == gitobj.build_tree(OWN_NEW)


def test_a_listing_that_is_not_whole_or_would_be_cut_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exactness first: without a whole parent listing, the same tree and GitHub's bound of the entries nothing is kept,
    and the next commit asks GitHub."""
    parent = listing_of(OWN_FILES, PARENT)
    assert own(None) is None
    assert own(b"{") is None  # no JSON
    assert own({**parent, "truncated": True}) is None
    assert own({key: value for key, value in parent.items() if key != "truncated"}) is None
    assert own({**parent, "tree": {}}) is None  # a tree that is no list
    assert own(parent, tree_sha=gitobj.build_tree(OWN_FILES)) is None
    raw = own(parent)
    assert raw is not None
    assert (len(parent["tree"]), len(json.loads(raw)["tree"])) == (5, 6)
    monkeypatch.setattr(commit, "LISTING_ENTRIES", 4)
    assert own(parent) is None  # the parent's listing alone passes the bound: no walk
    monkeypatch.setattr(commit, "LISTING_ENTRIES", 5)
    assert own(parent) is None  # the new listing would pass it
    monkeypatch.setattr(commit, "LISTING_ENTRIES", 6)
    assert own(parent) == raw


def test_a_listing_whose_entries_git_refuses_is_not_kept() -> None:
    """Review 2 of #2452: a parent listing `gitobj.flatten` refuses and entries that put a file and a directory at one
    path (`gitobj.trees`) keep nothing; a new leaf is kept."""
    parent = listing_of(OWN_FILES, PARENT)
    outside = {"path": "../x", "mode": gitobj.FILE_MODE, "type": "blob", "sha": NEW_TEXT}
    assert own({**parent, "tree": [*parent["tree"], outside]}) is None
    clash = {"path": "a.txt/b", "mode": gitobj.FILE_MODE, "type": "blob", "sha": NEW_TEXT}
    assert own(parent, entries=[*OWN_ENTRIES, clash]) is None
    leaf = {"path": "lib", "mode": gitobj.FILE_MODE, "type": "blob", "sha": NEW_TEXT}
    with_leaf = gitobj.build_tree({**OWN_NEW, "lib": (gitobj.FILE_MODE, NEW_TEXT)})
    assert own(parent, entries=[*OWN_ENTRIES, leaf], tree_sha=with_leaf) is not None


KEPT_PATH = f"/repos/{REPO}/git/trees/{OWN_COMMIT}"


def no_request(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"no request expected: {request.method} {request.url}")


def test_a_client_keeps_only_an_answer_named_by_its_sha_with_a_token() -> None:
    """`GitHubClient.kept` and `keep` send and count nothing: only the answer of an object named by its SHA is kept,
    only by a client with a token, and an answer kept with an ETag is no such answer; `request` gives the kept one."""

    async def no_sleep(_seconds: float) -> None:
        return None

    async def body() -> None:
        async with mock_client(httpx.MockTransport(no_request)) as client:
            assert await client.kept(KEPT_PATH, merge_base.LISTING_QUERY) is None
            await client.keep(KEPT_PATH, merge_base.LISTING_QUERY, b'{"sha":"x"}')
            assert await client.kept(KEPT_PATH, merge_base.LISTING_QUERY) == b'{"sha":"x"}'
            assert (await client.request("GET", KEPT_PATH, params=merge_base.LISTING_QUERY)).data == {"sha": "x"}
            await client.keep(f"/repos/{REPO}/pulls/1", {}, b"{}")  # not named by a SHA
            assert await client.kept(f"/repos/{REPO}/pulls/1", {}) is None
            [key] = client.cache.objects
            client.cache.put(key, replace(client.cache.objects[key], etag='"tag"'))
            assert await client.kept(KEPT_PATH, merge_base.LISTING_QUERY) is None
        anonymous = GitHubClient(
            api_url="https://api.example/api/v3",
            web_url="https://ghe.example",
            token=None,
            wall=lambda: 0.0,
            sleep=no_sleep,
            gate=RateGate(),
            transport=httpx.MockTransport(no_request),
        )
        async with anonymous:
            await anonymous.keep(KEPT_PATH, merge_base.LISTING_QUERY, b"{}")
            assert await anonymous.kept(KEPT_PATH, merge_base.LISTING_QUERY) is None
            assert (anonymous.cache.entries, anonymous.cache.objects) == ({}, {})

    asyncio.run(body())


def test_only_a_large_kept_answer_is_parsed_in_the_bulkio_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #2452: a kept answer of `client.LARGE_ANSWER_BYTES` and more (a whole repository's listing) is parsed
    in the `bulkio` pool; a small one is parsed in place as before, without a step in the pool."""
    real_run = bulkio.run
    pooled: list[Callable[..., Any]] = []

    async def run(work: Callable[..., Any], *args: Any, **keywords: Any) -> Any:
        pooled.append(work)
        return await real_run(work, *args, **keywords)

    monkeypatch.setattr(bulkio, "run", run)
    padding = "a" * github_client.LARGE_ANSWER_BYTES
    large = f'{{"sha":"x","padding":"{padding}"}}'.encode()

    async def body() -> None:
        async with mock_client(httpx.MockTransport(no_request)) as client:
            await client.keep(KEPT_PATH, merge_base.LISTING_QUERY, b'{"sha":"x"}')
            assert (await client.request("GET", KEPT_PATH, params=merge_base.LISTING_QUERY)).data == {"sha": "x"}
            assert pooled == []
            await client.keep(KEPT_PATH, merge_base.LISTING_QUERY, large)
            answer = await client.request("GET", KEPT_PATH, params=merge_base.LISTING_QUERY)
            assert answer.data == {"sha": "x", "padding": padding}
            assert len(pooled) == 2  # compressed once when it was kept, unpacked and parsed once
            assert await client.kept(KEPT_PATH, merge_base.LISTING_QUERY) == large
            assert len(pooled) == 3

    asyncio.run(body())


def evict(r: R10, commit_sha: str) -> None:
    """Drop the kept listing of `commit_sha` from the daemon's response cache, as its bound or a restart does."""
    cache = github_client.settings_for(r.ok.env.context).cache
    keys = [key for key in cache.objects if f"/git/trees/{commit_sha}?" in key[1]]
    assert keys  # the commit kept it
    for key in keys:
        cache.objects_size -= cache.objects.pop(key).size


def test_a_second_commit_reads_the_listing_again_once_it_left_the_cache(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2032, exactness first: without the kept listing of its parent the next commit reads it at GitHub as
    before, and commits all the same."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        root = await checked_out(r, sid)
        (root / README).write_text("first\n")
        first = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "First."})
        assert first.result is not None, first.answer
        made = first.result["commit_sha"]
        await pushed(r, sid, "work", made)
        evict(r, made)
        no_git(monkeypatch)
        (root / README).write_text("second\n")
        start = len(r.journal())
        second = await committed(r, sid, "work", made)
        assert f"GET /repos/{REPO}/git/trees/{made}" in r.journal()[start:]
        assert files_of(github, second)[README] == (gitobj.FILE_MODE, b"second\n")

    run10(store_dsn, github, tmp_path, body)


def big_world() -> dict[str, Any]:
    """`world()` whose branch `topic` holds a tree of the size of this platform's own repository: 28 000 more files
    in 8 421 directories, so its recursive listing has about 36 400 entries and paths of about 70 characters."""
    data = world()
    files: dict[str, str] = {}
    for number in range(28_000):
        index, place = divmod(number, 8_000)
        top, rest = divmod(place, 400)
        middle, low = divmod(rest, 20)
        path = f"src/agent_runner_component_{top:02}/package_section_{middle:02}/module_{low:02}/handler_{index}.py"
        files[path] = f"value = {number}\n"
    [topic] = [branch for branch in data["repositories"][0]["branches"] if branch["name"] == "topic"]
    topic["commits"].append({"message": "Grow.", "files": files})
    return data


def test_the_listing_of_a_repository_of_this_size_is_kept(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2452: at the size of this platform's own repository (36 254 entries, 9.31 MB as GitHub lists it)
    the first commit keeps the listing of its commit, so the second one on it sends no tree read. It prints how long
    building each kept listing (`commit.own_listing`) and parsing the kept one took in this test."""
    github = start_github(world=big_world())
    topic = repo(github).refs["refs/heads/topic"]
    real = commit.own_listing
    timed: list[float] = []

    def own_listing(*args: Any, **kwargs: Any) -> bytes | None:
        started = time.perf_counter()
        try:
            return real(*args, **kwargs)
        finally:
            timed.append(time.perf_counter() - started)

    monkeypatch.setattr(commit, "own_listing", own_listing)

    async def body(r: R10) -> None:
        sid = await r.session()
        root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
        (root / "new").mkdir(parents=True)
        (root / "new" / "a.txt").write_text("first\n")
        params = {"repo": REPO, "branch": "topic", "message": "First.", "paths": ["new"]}
        first = await r.run(sid, "github.commit", params)
        assert first.result is not None, first.answer
        assert first.result["parent_sha"] == topic
        made = first.result["commit_sha"]
        await pushed(r, sid, "topic", made)
        cache = github_client.settings_for(r.ok.env.context).cache
        [kept] = [entry for key, entry in cache.objects.items() if f"/git/trees/{made}?" in key[1]]
        (root / "new" / "a.txt").write_text("second\n")
        start = len(r.journal())
        second = await r.run(sid, "github.commit", {**params, "message": "Second."})
        assert second.result is not None, second.answer
        assert second.result["parent_sha"] == made
        assert not [line for line in r.journal()[start:] if line.startswith(f"GET /repos/{REPO}/git/trees/")]
        assert files_of(github, second.result["commit_sha"])["new/a.txt"] == (gitobj.FILE_MODE, b"second\n")
        started = time.perf_counter()
        listing = json.loads(kept.body)
        parsed = time.perf_counter() - started
        entries = len(listing["tree"])
        assert entries > 36_000
        assert kept.body_bytes > 4_000_000
        assert len(kept.raw) < kept.body_bytes // 4  # as the cache keeps it
        assert len(timed) == 2
        built = " ".join(f"{seconds:.3f}" for seconds in timed)
        sizes = f"bytes={kept.body_bytes} kept={len(kept.raw)}"
        print(f"kept listing: entries={entries} {sizes} build_s={built} parse_s={parsed:.3f}")

    run10(store_dsn, github, tmp_path, body)
