"""U-RUN-github: `github.rebase` over the Git protocol (ADR-370 addendum of 2026-12-26): the line of the branch from the
commit objects themselves, what an earlier attempt wrote, the move of the branch with a lease, and the way back over
REST for each of them. What the operation costs is in `test_git_bounds`."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import Commit, Signature, TreeEntry
from agent_runner.github import gitdata, gitobj, gitsend, push, rebase
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import OperationFailed

from .conftest import REPO
from .run10_kit import R10, no_pushes, rest, run10
from .test_gitdata import Served
from .test_merge_base import advance, root_of
from .test_rebase_pipeline import FORK, READER, reader_world, refs

A, B, C = "a" * 40, "b" * 40, "c" * 40
AUTHOR = {"name": "A", "email": "a@example.com"}


def compared(served: Served, tip: str, head: str) -> tuple[str, list[dict[str, Any]]]:
    return served.ask(lambda github: rebase._compared(github, "o/fork", "o/up", tip, head))


# -- the line of the branch ------------------------------------------------------------------------------------------


def test_the_line_is_read_from_the_commit_objects() -> None:
    served = Served()
    base = served.commit(time=1)
    tip = served.commit(base, time=2)
    first = served.commit(base, time=60, message="First.\n\nBody.\n")
    second = served.commit(first, time=61, message="Second.")
    found = compared(served, tip, second)
    assert found == (
        base,
        [
            {
                "sha": first,
                "parent": base,
                "commit": {"message": "First.\n\nBody.", "author": {**AUTHOR, "date": "1970-01-01T00:01:00Z"}},
            },
            {
                "sha": second,
                "parent": first,
                "commit": {"message": "Second.", "author": {**AUTHOR, "date": "1970-01-01T00:01:01Z"}},
            },
        ],
    )
    assert compared(served, base, second)[1] == []  # the upstream did not move: nothing to replay
    assert served.rest == []


def test_a_line_that_cannot_be_replayed_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    served = Served()
    base = served.commit(time=1)
    tip, one, two = served.commit(base, time=2), served.commit(base, time=3), served.commit(base, time=4)
    merged = served.commit(one, two, time=5)
    with pytest.raises(OperationFailed) as raised:
        compared(served, tip, merged)
    assert (raised.value.code, raised.value.message) == ("merge_unsupported", rebase.NOT_LINEAR)
    monkeypatch.setattr(rebase, "MAX_COMMITS", 1)
    with pytest.raises(OperationFailed) as raised:
        compared(served, tip, served.commit(one, time=6))
    assert raised.value.message == rebase.TOO_MANY
    assert served.rest == []


def test_what_the_commit_objects_do_not_tell_is_compared_at_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """A commit whose object is not read (`gitdata.told_of`: another text encoding), and histories without a common
    commit: GitHub's comparison decides."""
    answer: dict[str, Any] = {"merge_base_commit": {"sha": A}, "behind_by": 1, "ahead_by": 1}
    item = {"sha": B, "parents": [{"sha": A}], "commit": {"message": "m\n", "author": AUTHOR}}
    served = Served(rest=lambda _path: httpx.Response(200, json={**answer, "commits": [item]}))
    base = served.commit(time=1)
    tip = served.commit(base, time=2)
    monkeypatch.setattr(gitdata, "told_of", lambda _content: None)
    line = [{"sha": B, "parent": A, "commit": {"message": "m", "author": AUTHOR}}]
    assert compared(served, tip, served.commit(base, time=3)) == (A, line)
    assert compared(served, tip, served.commit(time=9)) == (A, line)
    assert len(served.rest) == 2


def test_a_commit_object_of_another_form_tells_nothing() -> None:
    who = "A <a@example.com> 1 +0000"
    whole = f"tree {A}\nauthor {who}\ncommitter {who}\n\nm\n".encode()
    told = gitdata.told_of(whole)
    assert told is not None
    assert (told.author, told.message) == (("A", "a@example.com", 1), "m")
    assert gitdata.told_of(whole + b"\xff") is None
    assert gitdata.told_of(whole.replace(b"author A <", b"author A ")) is None
    assert gitdata.told_of(whole.replace(b"\n\n", b"\nencoding ISO-8859-1\n\n")) is None
    assert gitdata.told_of(b"tree\n\nm") is None


def test_a_line_that_does_not_come_is_unavailable() -> None:
    served = Served()
    served.raw = lambda _body: b"0000"
    with pytest.raises(gitdata.Unavailable):
        served.ask(lambda github: gitdata.line(github, "o/r", A, 1))
    body = gitsend.pack([("commit", b"x")])[:-20]
    body = body[:-1] + bytes([body[-1] ^ 1])  # the content does not unpack, the checksum of the whole is right
    pack = body + hashlib.sha1(body, usedforsecurity=False).digest()
    served.raw = lambda _body: gitpack.answer(pack)
    with pytest.raises(gitdata.Unavailable):
        served.ask(lambda github: gitdata.line(github, "o/r", A, 1))


# -- what an earlier attempt wrote -----------------------------------------------------------------------------------


def test_the_commits_of_an_earlier_attempt_are_read_from_the_branch() -> None:
    served = Served()
    old, tip = served.commit(time=1), served.commit(time=2)
    first = served.commit(tip, time=3, message="First.\n")
    second = served.commit(first, time=4, message="Second.")
    served.refs = {"refs/heads/work": second}

    async def main(github: GitHubClient) -> dict[tuple[str, str, str], str]:
        return await rebase.written_before(github, "o/fork", "work", old, tip)

    assert served.ask(main) == {(tip, served.tree, "First."): first, (first, served.tree, "Second."): second}
    merged = served.commit(second, old, time=5)
    served.refs = {"refs/heads/work": served.commit(merged, time=6, message="Top.")}
    assert list(served.ask(main)) == [(merged, served.tree, "Top.")]  # a merge commit ends the line
    served.refs = {"refs/heads/work": old}
    assert served.ask(main) == {}
    assert served.rest == []


def test_an_earlier_attempt_is_read_over_rest_when_the_objects_do_not_come() -> None:
    served = Served()
    old, tip = served.commit(time=1), served.commit(time=2)
    first = served.commit(tip, time=3, message="First.\n")
    second = served.commit(first, time=4, message="Second.")
    served.refs = {"refs/heads/work": second}
    served.raw = lambda body: None if gitpack.ref_prefixes(body) is not None else gitpack.error("access denied")
    gone: set[str] = set()

    def rest_answer(path: str) -> httpx.Response:
        sha = path.rsplit("/", 1)[1]
        if sha in gone:
            return httpx.Response(404, json={})
        commit = served.store.commit(sha)
        parents = [{"sha": parent} for parent in commit.parents]
        return httpx.Response(200, json={"tree": {"sha": commit.tree}, "parents": parents, "message": commit.message})

    served._rest = rest_answer

    async def main(github: GitHubClient) -> dict[tuple[str, str, str], str]:
        return await rebase.written_before(github, "o/fork", "work", old, tip)

    assert served.ask(main) == {(tip, served.tree, "First."): first, (first, served.tree, "Second."): second}
    gone.add(first)
    assert served.ask(main) == {(first, served.tree, "Second."): second}


def test_an_earlier_attempt_is_read_up_to_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    served = Served()
    old, tip = served.commit(time=1), served.commit(time=2)
    first = served.commit(tip, time=3)
    second = served.commit(first, time=4)
    served.refs = {"refs/heads/work": second}
    monkeypatch.setattr(rebase, "MAX_COMMITS", 1)
    found = served.ask(lambda github: rebase.written_before(github, "o/fork", "work", old, tip))
    assert list(found.values()) == [second]


# -- the move of the branch ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("moved", "at", "patched", "refused"),
    [
        (True, None, False, False),
        (None, B, False, False),  # the answer was lost, the move was not
        (False, A, True, False),
        (None, C, False, True),  # somebody else moved it: no second move is sent
    ],
)
def test_the_branch_moves_only_from_the_head_the_check_saw(
    monkeypatch: pytest.MonkeyPatch, moved: bool | None, at: str | None, patched: bool, refused: bool
) -> None:
    asked: list[tuple[Any, ...]] = []

    async def move(_github: GitHubClient, *args: Any, **_kw: Any) -> bool | None:
        asked.append(args)
        return moved

    async def head(*_args: Any) -> str | None:
        return at

    monkeypatch.setattr(gitsend, "move", move)
    monkeypatch.setattr(push, "head", head)
    answer = {"node_id": "R_fork", "data": {"updateRefs": {"clientMutationId": None}}}
    served = Served(rest=lambda _path: httpx.Response(200, json=answer))

    async def main(github: GitHubClient) -> None:
        await rebase._set(github, "o/fork", "work", A, B, log=print)

    if refused:
        with pytest.raises(OperationFailed) as raised:
            served.ask(main)
        assert raised.value.code == "non_fast_forward"
    else:
        served.ask(main)
    assert asked == [("o/fork", "work", A, B)]
    assert served.rest == (["/repos/o/fork", "/graphql"] if patched else [])


# -- the operation ---------------------------------------------------------------------------------------------------


NEW = (("one.txt", "one\n"), ("two.txt", "two\n"))


async def two_commits(r: R10, github: Any, files: tuple[tuple[str, str], ...] = NEW) -> str:
    """A session whose fork branch `work` has two commits, one per item of `files`, and an upstream that moved since."""
    sid = await r.session()
    assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
    for path, content in files:
        github.clock.now += 60
        (root_of(r, sid) / path).write_text(content)
        made = await r.run(sid, "github.commit", {"repo": REPO, "branch": "work", "message": f"{path}."})
        assert made.result is not None, made.answer
        params = {"repo": REPO, "branch": "work", "commit_sha": made.result["commit_sha"]}
        assert (await r.run(sid, "github.push", params)).state == "succeeded"
    advance(github, "main", {"later.txt": "later\n"})
    return sid


REBASE = {"repo": FORK, "branch": "work", "onto": "main"}
CREATED = f"POST /repos/{FORK}/git/commits"
TREE = f"POST /repos/{FORK}/git/trees"


def refusing(monkeypatch: pytest.MonkeyPatch, status: int, times: int) -> None:
    """GitHub refuses the next `times` requests that create a commit."""
    real, left = GitHubClient.request, [status] * times

    async def request(self: GitHubClient, method: str, path: str, **how: Any) -> Any:
        if left and (method, path) == ("POST", f"/repos/{FORK}/git/commits"):
            kind = {403: "forbidden", 422: "unprocessable"}[left.pop()]
            raise GitHubError(kind, status=status)
        return await real(self, method, path, **how)

    monkeypatch.setattr(GitHubClient, "request", request)


def rebased(dsn: str, github: Any, tmp_path: Path, body: Callable[[R10], Any]) -> None:
    run10(dsn, github, tmp_path, body, allowed=(REPO, FORK), token=READER)


def test_trees_github_does_not_see_after_the_push_are_written_over_rest(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub does not document that a commit may name a tree that came with a push: a refusal costs the requests of
    before, once for the whole operation, and the result is the same."""
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await two_commits(r, github)
        refusing(monkeypatch, 422, 1)
        start = len(r.journal())
        done = await r.run(sid, "github.rebase", REBASE)
        assert done.state == "succeeded", done.answer
        assert done.result is not None
        assert done.result["commits"] == 2
        writes = [line for line in rest(r.journal()[start:]) if line.startswith("POST")]
        assert writes == [TREE, CREATED, TREE, CREATED]  # after the refused one
        assert refs(github, FORK)["refs/heads/work"] == done.result["new_sha"]
        assert not [name for name in refs(github, FORK) if name.startswith(gitsend.TRANSFER)]

    rebased(store_dsn, github, tmp_path, body)


def test_without_a_push_every_tree_is_written_over_rest(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await two_commits(r, github)
        no_pushes(monkeypatch)
        start = len(r.journal())
        done = await r.run(sid, "github.rebase", REBASE)
        assert done.state == "succeeded", done.answer
        writes = [line for line in rest(r.journal()[start:]) if not line.startswith("GET")]
        assert writes == [TREE, CREATED, TREE, CREATED, "POST /graphql"]

    rebased(store_dsn, github, tmp_path, body)


def with_void(github: Any, repo: str, branch: str) -> str:
    """A commit on `branch` whose tree has the empty directories `void` and `deep/void` beside its files."""
    found = github.double.world.repo(*repo.split("/"))
    before = found.refs[f"refs/heads/{branch}"]
    empty = TreeEntry("void", gitobj.TREE_MODE, found.objects.put_tree([]))
    entries = [item for item in found.objects.tree(found.objects.commit(before).tree) if item.name != "void"]
    deep = TreeEntry("deep", gitobj.TREE_MODE, found.objects.put_tree([empty]))
    tree = found.objects.put_tree([*entries, empty, deep])
    who = Signature("A", "a@example.com", 1)
    found.refs[f"refs/heads/{branch}"] = made = found.objects.put_commit(Commit(tree, (before,), who, who, "m", None))
    return str(made)


def voids(github: Any, repo: str, sha: str) -> list[str]:
    """The empty directories of a commit."""
    objects = github.double.world.repo(*repo.split("/")).objects
    return [path for path, item in objects.walk(objects.commit(sha).tree) if item.sha == gitobj.EMPTY_TREE]


@pytest.mark.parametrize("pushes", [True, False], ids=["git", "rest"])
def test_a_rebase_keeps_the_empty_directories_of_the_upstream(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pushes: bool
) -> None:
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await two_commits(r, github)
        with_void(github, REPO, "main")
        if not pushes:
            no_pushes(monkeypatch)
        done = await r.run(sid, "github.rebase", REBASE)
        assert done.state == "succeeded", done.answer
        assert done.result is not None
        assert voids(github, FORK, done.result["new_sha"]) == ["deep/void", "void"]

    rebased(store_dsn, github, tmp_path, body)


def test_a_replay_that_takes_longer_than_a_ref_is_held_goes_on_over_rest(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another runner may delete the temporary ref once it is stale, so its objects are not relied on after `HELD_S`."""
    github = start_github(world=reader_world())
    times = iter([0.0, 1.0])

    async def body(r: R10) -> None:
        sid = await two_commits(r, github)
        monkeypatch.setattr(gitsend, "clock", lambda: next(times, gitsend.HELD_S))
        start = len(r.journal())
        done = await r.run(sid, "github.rebase", REBASE)
        assert done.state == "succeeded", done.answer
        writes = [line for line in rest(r.journal()[start:]) if line.startswith("POST")]
        assert writes == [CREATED, TREE, CREATED]

    rebased(store_dsn, github, tmp_path, body)


def test_another_refusal_of_a_commit_ends_the_rebase_and_leaves_no_ref(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await two_commits(r, github)
        before = dict(refs(github, FORK))
        refusing(monkeypatch, 403, 1)
        start = len(r.journal())
        done = await r.run(sid, "github.rebase", REBASE)
        assert done.state == "failed"
        assert TREE not in r.journal()[start:]
        assert refs(github, FORK) == before

    rebased(store_dsn, github, tmp_path, body)


def test_a_conflict_writes_nothing(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The whole line is merged before anything is sent (`rebase._plan`), so a conflict in its last commit leaves no
    object and no ref at GitHub."""
    github = start_github(world=reader_world())

    async def body(r: R10) -> None:
        sid = await two_commits(r, github)
        advance(github, "main", {"two.txt": "theirs\n"})
        start = len(r.journal())
        done = await r.run(sid, "github.rebase", REBASE)
        assert (done.state, done.error_code) == ("failed", "conflicts_unresolved")
        assert rest([line for line in r.journal()[start:] if not line.startswith("GET /repos/octo-")]) == []
        assert not [line for line in r.journal()[start:] if "receive-pack" in line]

    rebased(store_dsn, github, tmp_path, body)


def test_a_file_merged_twice_is_merged_from_its_own_result(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The text of the first replayed commit is the second one's side of the new line: it is taken from the rebase
    itself, and only the last commit's tree is on the branch."""
    data = reader_world()
    lines = [f"{number}\n" for number in range(9)]
    data["repositories"][0]["branches"][0]["commits"][0]["files"]["long.txt"] = "".join(lines)
    github = start_github(world=data)
    first, second = ["mine\n", *lines[1:]], ["mine\n", *lines[1:4], "again\n", *lines[5:]]
    files = (("long.txt", "".join(first)), ("long.txt", "".join(second)))

    async def body(r: R10) -> None:
        sid = await two_commits(r, github, files)
        advance(github, "main", {"long.txt": "".join([*lines[:8], "theirs\n"])})
        start = len(r.journal())
        done = await r.run(sid, "github.rebase", REBASE)
        assert done.result is not None, done.answer
        fork = github.double.world.repo("octo-user", "hello-mine")
        tree = fork.objects.files(fork.objects.commit(done.result["new_sha"]).tree)
        assert fork.objects.blob(tree["long.txt"].sha).decode() == "".join([*second[:8], "theirs\n"])
        assert [line for line in rest(r.journal()[start:]) if not line.startswith("GET /repos/octo-")] == [CREATED] * 2

    rebased(store_dsn, github, tmp_path, body)


# -- the objects of a fork network -----------------------------------------------------------------------------------


def test_what_the_upstream_does_not_give_the_fork_is_asked_for() -> None:
    """An App's token may not reach the upstream; the repositories of a fork network share their objects."""
    served = Served()
    served.tree = served.store.put_tree([TreeEntry("a", gitobj.FILE_MODE, served.store.put_blob(b"x"))])
    base = served.commit(time=1)
    tip, head = served.commit(base, time=2), served.commit(base, time=3)
    seen: list[str] = []
    real = GitHubClient.upload_pack

    async def main(github: GitHubClient) -> str | None:
        async def upload_pack(repo: str, body: bytes, write: Any, **options: Any) -> int:
            seen.append(repo)
            if repo == "o/up":
                raise GitHubError("not_found", status=404)
            return await real(github, repo, body, write, **options)

        github.upload_pack = upload_pack  # type: ignore[method-assign]
        return await gitdata.merge_base(github, "o/fork", tip, head, source="o/up")

    assert served.ask(main) == base
    assert seen == ["o/up", "o/fork", "o/fork"]
    assert served.rest == []
