"""U-RUN-github: a branch is created and moved over Git's smart HTTP protocol (`gitsend.move`; `github.push`,
`github.create_branch`; ADR-370 addendum of 2026-12-26): what each of them costs of the REST quota, the way over REST
when GitHub takes no push, a branch that moved meanwhile, a lost answer, and the workflow files a move changes."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import TreeEntry
from agent_runner.github import branches, gitdata, gitobj, gitsend, push
from agent_runner.github import client as github_client
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import OperationFailed

from .conftest import REPO
from .run10_kit import R10, no_git, no_pushes, rest, run10, world
from .test_gitdata import Served
from .test_objects import client, made
from .test_push import committed, refs

A, B = "a" * 40, "b" * 40
VALID = {"verified": True, "reason": "valid"}


# -- the operations --------------------------------------------------------------------------------------------------


def test_a_push_and_a_new_branch_cost_no_counted_request(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    """The bound of the ADR: nothing of the REST quota, also for commits this daemon no longer knows - then the one
    question that is no Git data, whether GitHub calls their signatures valid."""
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        first = await committed(r, sid, "work", "one\n")
        start = len(r.journal())
        done = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": first})
        assert done.state == "succeeded", done.answer
        made_branch = await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "copy", "from": "work"})
        assert made_branch.state == "succeeded", made_branch.answer
        assert rest(r.journal()[start:]) == []
        assert refs(github)["refs/heads/copy"] == refs(github)["refs/heads/work"] == first
        heads = [first]
        for text in ("two\n", "three\n"):
            heads.append(await committed(r, sid, "work", text, checkout=False))
            refs(github)["refs/heads/work"] = heads[-1]
        refs(github)["refs/heads/work"] = first
        github_client.settings_for(r.ok.env.context).cache.clear()
        start = len(r.journal())
        params = {"repo": REPO, "branch": "work", "commit_sha": heads[-1]}
        later = await r.run(sid, "github.push", params)
        assert later.state == "succeeded", later.answer
        assert later.result is not None
        assert later.result["commits"] == [{"sha": sha, "verification": VALID} for sha in reversed(heads[1:])]
        counted = rest(r.journal()[start:])
        assert counted == [f"GET /repos/{REPO}", f"GET /repos/{REPO}/compare/{first}...{heads[-1]}"]
        assert refs(github)["refs/heads/work"] == heads[-1]

    run10(store_dsn, github, tmp_path, body)


@pytest.mark.parametrize("refuse", [no_pushes, no_git])
def test_without_the_git_protocol_a_branch_moves_over_rest(
    store_dsn: str,
    start_github: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    refuse: Callable[[pytest.MonkeyPatch], None],
) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        first = await committed(r, sid, "work", "one\n")
        refuse(monkeypatch)
        start = len(r.journal())
        assert (await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": first})).result
        second = await committed(r, sid, "work", "two\n", checkout=False)
        assert (await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": second})).result
        assert (await r.run(sid, "github.create_branch", {"repo": REPO, "branch": "copy", "from": "work"})).result
        sent = [line for line in rest(r.journal()[start:]) if "/git/refs" in line]
        created = f"POST /repos/{REPO}/git/refs"
        assert sent == [created, f"PATCH /repos/{REPO}/git/refs/heads/work", created]
        assert refs(github)["refs/heads/copy"] == second

    run10(store_dsn, github, tmp_path, body)


def test_a_creation_whose_answer_was_lost_has_created_the_branch(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = start_github(world=world())
    real = GitHubClient.receive_pack

    async def lost(self: GitHubClient, *args: Any) -> int:
        await real(self, *args)
        raise GitHubError("unreachable", retryable=True)

    monkeypatch.setattr(GitHubClient, "receive_pack", lost)

    async def body(r: R10) -> None:
        sid = await r.session()
        params = {"repo": REPO, "branch": "work", "from": "main"}
        assert (await r.run(sid, "github.create_branch", params)).state == "succeeded"
        assert refs(github)["refs/heads/work"] == refs(github)["refs/heads/main"]
        again = await r.run(sid, "github.create_branch", {**params, "from": "topic"})
        assert (again.state, again.error_code) == ("failed", "branch_exists")
        same = await r.run(sid, "github.create_branch", params)  # it was there before this operation
        assert same.error_code == "branch_exists"

    run10(store_dsn, github, tmp_path, body)


def test_a_branch_a_lost_push_created_late_is_no_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    """The push took effect between the look at the branch and the request over REST, which GitHub then refuses: the
    branch is at the commit, so it is created; at another commit the refusal stays."""

    async def lost(*_args: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(gitsend, "move", lost)

    async def create(later: str) -> None:
        tips = [None, later]

        async def tip(*_args: Any) -> str | None:
            return tips.pop(0)

        monkeypatch.setattr(gitdata, "tip", tip)
        refusal = httpx.Response(422, json={"message": "Reference already exists"})
        async with client(lambda _request: refusal) as github:
            await branches._create(github, REPO, "work", "c" * 40, log=LINES.append)

    asyncio.run(create("c" * 40))
    with pytest.raises(GitHubError) as refused:
        asyncio.run(create("d" * 40))
    assert refused.value.kind == "unprocessable"


# -- the move --------------------------------------------------------------------------------------------------------


LINES: list[str] = []


def moved(ref: str, sha: str, old: str | None, answer: Callable[[httpx.Request], httpx.Response]) -> bool | None:
    """`gitsend.move` of `work` to `B` in a repository that offers `ref` at `sha`."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, content=gitpack.offer({ref: sha}, "sha1"))
        return answer(request)

    async def main() -> bool | None:
        async with client(handle) as github:
            return await gitsend.move(github, "o/r", "work", old, B, log=LINES.append)

    return asyncio.run(main())


def reported(reason: str | None) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _request: httpx.Response(200, content=gitpack.report([("refs/heads/work", reason)]))


def test_what_a_move_says() -> None:
    def never(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("no push goes out")

    assert moved("refs/heads/work", A, A, reported(None)) is True
    assert moved("refs/heads/other", A, None, reported(None)) is True
    assert moved("refs/heads/work", A, None, never) is False  # it is there already
    assert moved("refs/heads/work", "c" * 40, A, never) is False  # it moved meanwhile
    assert moved("refs/heads/work", A, A, reported("protected branch hook declined")) is False
    assert moved("refs/heads/work", A, A, lambda _request: httpx.Response(502)) is None
    assert moved("refs/heads/work", A, A, lambda _request: httpx.Response(200, content=b"cut")) is None


def git(*args: str, cwd: Path, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, input=data, check=True, capture_output=True).stdout


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_real_git_moves_a_branch_to_a_commit_it_holds(tmp_path: Path) -> None:
    """One command with an empty pack against `git receive-pack`: created, moved, and refused from another commit."""
    git("init", "--bare", "-q", "r.git", cwd=tmp_path)
    repo = tmp_path / "r.git"
    tree = git("mktree", cwd=repo, data=b"").decode().strip()
    who = "A <a@example.com> 1 +0000"
    shas = []
    for text in ("one", "two"):
        raw = f"tree {tree}\nauthor {who}\ncommitter {who}\n\n{text}\n".encode()
        shas.append(git("hash-object", "-t", "commit", "-w", "--stdin", cwd=repo, data=raw).decode().strip())
    zero, (one, two) = gitsend.zero(gitobj.SHA1), shas
    for old, new, taken in ((zero, one, True), (one, two, True), (one, two, False)):
        update = gitsend.Update("refs/heads/work", old, new)
        body = gitsend.request([update], ["report-status"], gitsend.pack([]), gitobj.SHA1)
        raw = git("receive-pack", "--stateless-rpc", ".", cwd=repo, data=body)
        if taken:
            gitsend.report(raw, [update])
        else:
            with pytest.raises(gitsend.Refused):
                gitsend.report(raw, [update])
        assert git("rev-parse", "refs/heads/work", cwd=repo).decode().strip() == new


# -- the workflow files a move changes -------------------------------------------------------------------------------


def workflows(served: Served, *parents: str, **files: str) -> str:
    """A commit with `files` below `.github/workflows/` (name without `.yml`: content; `+x` makes it executable)."""
    store = served.store
    found = [
        TreeEntry(
            f"{name}.yml",
            "100755" if text.endswith("+x") else gitobj.FILE_MODE,
            store.put_blob(text.removesuffix("+x").encode()),
        )
        for name, text in files.items()
    ]
    inner = store.put_tree([TreeEntry("workflows", gitobj.TREE_MODE, store.put_tree(found))])
    root = [TreeEntry(".github", gitobj.TREE_MODE, inner)] if found else []
    return served.commit(*parents, tree=store.put_tree(root))


@pytest.mark.parametrize(
    ("before", "after", "default", "widens"),
    [
        ({"ci": "1"}, {"ci": "1"}, {"ci": "1", "new": "1"}, False),
        ({"ci": "1"}, {"ci": "2"}, {"ci": "2"}, True),
        ({"ci": "1"}, {}, {"ci": "1"}, True),
        ({"ci": "1"}, {"ci": "1+x"}, {"ci": "1"}, True),  # GitHub's comparison lists a change of the mode alone
        ({"old": "1"}, {"old": "1"}, {"ci": "1"}, True),  # the default branch holds another file
        ({}, {}, {"ci": "1"}, False),
    ],
    ids=["unchanged", "changed", "removed", "mode", "beyond-default", "none"],
)
def test_the_trees_tell_a_workflow_change(
    before: dict[str, str], after: dict[str, str], default: dict[str, str], widens: bool
) -> None:
    """Row R-078 (`push.workflows_between`): from the merge base, without a comparison or a directory of GitHub's."""
    served = Served()
    base = workflows(served, **before)
    side, target = served.commit(base, tree=served.tree), workflows(served, base, **after)
    served.refs = {"refs/heads/main": workflows(served, base, **default), "refs/heads/side": side}

    async def main(github: GitHubClient) -> None:
        for start in (base, side, "side"):
            assert await push.workflows_between(github, "o/r", start, target, "main") is widens
        assert await push.workflows_between(github, "o/r", base, target, None) is (before != after or bool(after))

    served.ask(main)
    assert served.rest == []


def test_what_the_protocol_does_not_tell_of_the_workflows_is_asked() -> None:
    served = Served(rest=lambda _path: httpx.Response(200, json={"files": []}))
    base, target = workflows(served, ci="1"), workflows(served, other="1")
    served.refs = {"refs/heads/main": base}
    ask: Callable[[str, str], Callable[[GitHubClient], Awaitable[bool]]] = lambda start, default: (  # noqa: E731
        lambda github: push.workflows_between(github, "o/r", start, target, default)
    )
    assert served.ask(ask(base, "main")) is True  # no common history
    assert served.rest == []
    served.ask(ask("gone", "main"))
    assert served.rest == [f"/repos/o/r/compare/gone...{target}", "/repos/o/r/contents/.github/workflows"]
    served.sent.clear()
    served.raw = lambda body: gitpack.error("no") if b"filter blob:none" in body else None
    child = workflows(served, base, ci="1")
    served.ask(lambda github: push.workflows_between(github, "o/r", base, child, "main"))
    assert served.rest[0] == f"/repos/o/r/compare/{base}...{child}"


# -- GitHub's verification of what a push brought ---------------------------------------------------------------------


def test_the_verification_of_commits_is_asked_once() -> None:
    """A commit this client made is answered from its creation, the others with one compare, a commit that does not list
    with a read of its own; a compare that fails leaves every commit to its own read."""
    c, d = "c" * 40, "d" * 40
    entry = {"sha": B, "commit": {"verification": VALID}, "parents": [{"sha": A}]}

    def answers(compare: httpx.Response) -> tuple[list[dict[str, Any]], list[str]]:
        asked: list[str] = []

        def handle(request: httpx.Request) -> httpx.Response:
            asked.append(request.url.path.removeprefix("/repos/o/r/"))
            if "/compare/" in request.url.path:
                return compare
            parent = {B: A, c: B}[request.url.path.rsplit("/", 1)[1]]
            return httpx.Response(200, json={**entry, "parents": [{"sha": parent}]})

        async def main() -> list[dict[str, Any]]:
            async with client(handle) as github:
                await github.keep(f"/repos/o/r/git/commits/{d}", {}, made([{"sha": c}]))
                return await push.brought(github, "o/r", d, A, {B, c, d})

        return asyncio.run(main()), asked

    whole = [{"sha": sha, "verification": VALID} for sha in (d, c, B)]
    compared = f"compare/{A}...{c}"
    assert answers(httpx.Response(200, json={"commits": [entry]})) == (whole, [compared, f"commits/{c}"])
    alone = [compared, f"commits/{c}", f"commits/{B}"]
    assert answers(httpx.Response(200, json=[])) == (whole, alone)
    assert answers(httpx.Response(404, json={})) == (whole, alone)


def test_the_commit_graph_tells_a_fast_forward() -> None:
    """For commits this daemon did not make: what is on the branch already needs no comparison."""
    served = Served()
    old = served.commit(time=1)
    new, other = served.commit(old, time=2), served.commit(time=3)

    async def main(github: GitHubClient) -> None:
        assert await push._fast_forward(github, "o/r", old, new) == (True, {})
        with pytest.raises(OperationFailed):
            await push._fast_forward(github, "o/r", other, new)

    served.ask(main)
    assert served.rest == []
