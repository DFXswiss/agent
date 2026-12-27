"""U-RUN-github: what the runner reads of a repository over Git's smart HTTP protocol (`agent_runner.github.gitdata`,
ADR-370 addendum of 2026-12-26): refs, the commit graph with the merge base, and the listings of trees - against the
real `git` where one is there, and with the way over REST when the protocol does not answer."""

from __future__ import annotations

import asyncio
import json
import os
import random
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest

from agent_doubles.github import gitpack
from agent_doubles.github.objects import Commit, ObjectStore, Signature, TreeEntry
from agent_runner.github import gitdata, gitobj, gitsend, gitwire, merge_base, objects, quota
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations.extensions import CheckFailed

from .test_objects import client

ONE = b"one\n"
WHO = "A U Thor <author@example.com>"


class Served:
    """A repository that answers over the Git protocol (the double's wire format); `rest` answers every other request,
    `sent` holds the bodies of the Git requests and the paths of the others."""

    def __init__(self, fmt: str = gitobj.SHA1, rest: Callable[[str], httpx.Response] | None = None) -> None:
        self.store = ObjectStore(fmt)
        self.refs: dict[str, str] = {}
        self.sent: list[bytes | str] = []
        self.raw: Callable[[bytes], bytes | None] = lambda _body: None
        self._rest = rest or (lambda _path: httpx.Response(404, json={}))
        self.tree = self.store.put_tree([TreeEntry("a", gitobj.FILE_MODE, self.store.put_blob(ONE))])

    def commit(self, *parents: str, time: int = 0, tree: str | None = None, message: str = "m") -> str:
        who = Signature("A", "a@example.com", time)
        return self.store.put_commit(Commit(tree or self.tree, parents, who, who, message, None))

    def answer(self, body: bytes) -> bytes:
        given = self.raw(body)
        if given is not None:
            return given
        if gitpack.requested_format(body) != self.store.object_format:
            return gitpack.error("mismatched object format")
        prefixes = gitpack.ref_prefixes(body)
        if prefixes is not None:
            return gitpack.listed(self.refs, "refs/heads/main", prefixes)
        wants, kept = gitpack.parse_fetch(body), gitpack.limits(body)
        if any(self.store.kind(want) is None for want in wants):
            return gitpack.error("upload-pack: not our ref")
        cut = None if kept.depth is None else gitpack.shallow(self.store, wants, kept.depth)[1]
        return gitpack.answer(gitpack.pack(self.store, wants, kept), cut)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/git-upload-pack"):
            body = request.read()
            self.sent.append(body)
            return httpx.Response(200, content=self.answer(body))
        self.sent.append(request.url.path)
        return self._rest(request.url.path)

    def ask[T](self, work: Callable[[GitHubClient], Awaitable[T]]) -> T:
        async def main() -> T:
            async with client(self) as github:
                return await work(github)

        return asyncio.run(main())

    @property
    def rest(self) -> list[str]:
        return [item for item in self.sent if isinstance(item, str)]

    @property
    def depths(self) -> list[int | None]:
        return [gitpack.limits(item).depth for item in self.sent if isinstance(item, bytes)]


# -- refs ------------------------------------------------------------------------------------------------------------


def test_the_tip_of_a_branch_is_the_ref_of_its_whole_name() -> None:
    served = Served()
    one = served.commit()
    served.refs = {"refs/heads/work-2": one}

    async def main(github: GitHubClient) -> None:
        assert await gitdata.tip(github, "o/r", "work") is None  # only a longer name is there
        assert await gitdata.tip(github, "o/r", "work-2") == one
        assert github.knows_commit("o/r", one)

    served.ask(main)
    assert served.rest == []


def test_the_tip_of_a_sha256_repository_is_asked_for_in_its_format() -> None:
    served = Served(gitobj.SHA256)
    one = served.commit()
    served.refs = {"refs/heads/main": one}
    assert served.ask(lambda github: gitdata.tip(github, "o/r", "main")) == one
    assert len(served.sent) == 2


@pytest.mark.parametrize(
    "raw",
    [
        gitpack.error("access denied"),
        b"zzzz",
        gitpack.pkt(b"no line\n") + b"0000",
        gitpack.pkt(b"a" * 40 + b" refs/heads/main peeled:x\n") + b"0000",
        gitpack.pkt(b"0" * 100),
        b"0000" * 2,
    ],
)
def test_the_tip_is_asked_over_rest_when_the_protocol_does_not_answer(raw: bytes) -> None:
    served = Served(rest=lambda _path: httpx.Response(200, json={"object": {"sha": "c" * 40}}))
    served.raw = lambda _body: raw
    assert served.ask(lambda github: gitdata.tip(github, "o/r", "a/b")) == "c" * 40
    assert served.rest == ["/repos/o/r/git/ref/heads/a/b"]


def test_too_many_refs_or_a_name_the_protocol_does_not_take_go_over_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    served = Served()
    served.refs = {"refs/heads/main": served.commit()}
    assert served.ask(lambda github: gitdata.tip(github, "o/r", "ü")) is None  # the 404 of REST: there is none
    assert [isinstance(item, str) for item in served.sent] == [True]  # the name is never sent over the protocol
    monkeypatch.setattr(gitdata, "REFS_LIMIT", 10)
    assert served.ask(lambda github: gitdata.tip(github, "o/r", "main")) is None
    assert len(served.rest) == 2


def test_a_failure_of_both_ways_is_the_one_of_rest() -> None:
    served = Served(rest=lambda _path: httpx.Response(403, json={"message": "Forbidden"}))
    served.raw = lambda _body: gitpack.error("access denied")
    with pytest.raises(GitHubError) as raised:
        served.ask(lambda github: gitdata.tip(github, "o/r", "main"))
    assert raised.value.status == 403


def test_what_a_name_resolves_to() -> None:
    served = Served()
    one, two = served.commit(time=1), served.commit(time=2)
    served.refs = {
        "refs/heads/main": one,
        "refs/tags/v1": two,
        "refs/heads/both": one,
        "refs/tags/both": two,
        "refs/tags/tree": served.tree,
    }

    async def main(github: GitHubClient) -> list[str | None]:
        names = ["HEAD", "main", "v1", "both", "tree", one, "d" * 40, "abcdef1", "none", "heads/main"]
        return [await gitdata.resolve(github, "o/r", name) for name in names]

    assert served.ask(main) == [one, one, two, None, None, one, None, None, None, one]
    assert served.rest == []
    served.raw = lambda _body: gitpack.error("access denied")
    assert served.ask(lambda github: gitdata.resolve(github, "o/r", "main")) is None


# -- the commit graph ------------------------------------------------------------------------------------------------


def test_a_commit_object_is_read_by_its_head_alone() -> None:
    one, two, three = "1" * 40, "2" * 40, "3" * 40
    who = "A <a@example.com> 17 +0100"
    text = f"tree {one}\nparent {two}\nparent {three}\nauthor {who}\ncommitter {who}\n\nparent {one}\n"
    assert gitdata.commit_of(text.encode()) == quota.Commit(one, (two, three), 17)
    assert gitdata.commit_of(text.encode().replace(b"tree", b"tre")) is None


def test_the_merge_base_of_histories_takes_what_it_needs() -> None:
    """A near one costs one fetch of `DEPTHS[0]` commits of each history, one farther away the next depth; what is known
    is asked for once."""
    served = Served()
    root = served.commit(time=1)
    base = root
    for time in range(2, 100):
        base = served.commit(base, time=time)
    ours, theirs = served.commit(base, time=200), served.commit(base, time=201)
    far = base
    for time in range(300, 400):
        far = served.commit(far, time=time)
    lone = served.commit(time=5, message="unrelated")

    async def main(github: GitHubClient) -> None:
        assert await gitdata.merge_base(github, "o/r", ours, theirs) == base
        assert await gitdata.merge_base(github, "o/r", ours, theirs) == base
        assert await gitdata.contains(github, "o/r", ours, base)
        assert served.depths == [64]
        assert await gitdata.merge_base(github, "o/r", ours, far) == base
        assert served.depths == [64, 64, 1024]
        assert await gitdata.merge_base(github, "o/r", ours, lone) is None
        assert not await gitdata.contains(github, "o/r", ours, far)
        assert await gitdata.contains(github, "o/r", ours, root)

    served.ask(main)
    assert served.rest == []


@pytest.mark.parametrize("limit", ["protocol", "content"])
def test_a_graph_that_does_not_come_is_unavailable(monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    served = Served()
    one = served.commit(time=1)
    two = served.commit(one, time=2)
    if limit == "protocol":
        served.raw = lambda _body: gitpack.error("upload-pack: not our ref")
    else:
        monkeypatch.setattr(objects, "CONTENT_LIMIT", 1)
    for work in (gitdata.merge_base, gitdata.contains):
        with pytest.raises(gitdata.Unavailable):
            served.ask(lambda github, work=work: work(github, "o/r", two, one))  # type: ignore[misc]


def test_a_question_goes_on_until_the_whole_history_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitdata, "DEPTHS", (1, None))
    served = Served()
    root = served.commit(time=1)
    ours, theirs = served.commit(root, time=2), served.commit(served.commit(root, time=3), time=4)
    assert served.ask(lambda github: gitdata.merge_base(github, "o/r", ours, theirs)) == root
    assert served.depths == [1, None]


def test_two_best_ancestors_stay_open_while_one_may_descend_from_the_other() -> None:
    """Both sides reach X and Z; a parent of Z is not known, and X may be behind it."""

    def commit(time: int, *parents: str) -> quota.Commit:
        return quota.Commit("t", parents, time)

    known = {"X": commit(1), "Z": commit(3, "P"), "one": commit(4, "X", "Z"), "two": commit(5, "Z", "X")}
    with pytest.raises(gitdata._Open):
        gitdata._common(known, "one", "two")
    assert gitdata._common({**known, "P": commit(2, "X")}, "one", "two") == "Z"


def test_the_known_commits_stay_within_their_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """The graph of the repository used least recently goes first, and one beyond the bound by itself alone."""
    cache = quota.ResponseCache()
    monkeypatch.setattr(quota, "GRAPH_KEPT", 3)
    for name, number in (("o/a", 2), ("O/B", 1), ("o/a", 2), ("o/c", 1)):
        cache.graph(name).update({f"{index}": quota.Commit("t", (), 0) for index in range(number)})
        cache.trim_graph(name)
    assert list(cache.graphs) == ["o/a", "o/c"]
    cache.graph("o/c").update({f"{index}": quota.Commit("t", (), 0) for index in range(9)})
    cache.trim_graph("o/c")
    assert list(cache.graphs) == ["o/a"]


def test_histories_without_a_common_commit_have_no_merge_base() -> None:
    served = Served()
    one, two = served.commit(time=1), served.commit(time=2)
    with pytest.raises(CheckFailed) as raised:
        served.ask(lambda github: merge_base._merge_base(github, "o/r", one, two))
    assert (raised.value.code, raised.value.message) == ("merge_unsupported", merge_base.NO_HISTORY)


def _ancestors(graph: dict[str, quota.Commit], one: str) -> set[str]:
    return {one}.union(*(_ancestors(graph, parent) for parent in graph[one].parents))


def test_a_cut_graph_gives_the_right_answer_or_none() -> None:
    """`_common` against the definition - a common ancestor no other one descends from - over random histories, each
    also with commits missing: then it is the same answer, or the question stays open."""
    choose = random.Random(370)
    opened = answered = 0
    for _ in range(400):
        names = [f"{index:040x}" for index in range(choose.randint(2, 12))]
        graph: dict[str, quota.Commit] = {}
        for index, name in enumerate(names):
            parents = choose.sample(names[:index], min(index, choose.choice([0, 1, 1, 1, 2, 2])))
            graph[name] = quota.Commit("t", tuple(parents), index)
        one, other = choose.choice(names), choose.choice(names)
        common = _ancestors(graph, one) & _ancestors(graph, other)
        best = {sha for sha in common if not any(sha in _ancestors(graph, up) for up in common - {sha})}
        expected = max(best, default=None)
        assert gitdata._common(graph, one, other) == expected
        cut = {name: commit for name, commit in graph.items() if choose.random() > 0.2}
        try:
            assert gitdata._common(cut, one, other) == expected
            answered += 1
        except gitdata._Open:
            opened += 1
    assert opened > 50 < answered


# -- listings --------------------------------------------------------------------------------------------------------


def deep(served: Served) -> str:
    """A commit whose tree has an executable, a link, a submodule and a file two directories down."""
    blob = served.store.put_blob(ONE)
    inner = served.store.put_tree([TreeEntry("x.py", gitobj.FILE_MODE, blob)])
    middle = served.store.put_tree([TreeEntry("deep", gitobj.TREE_MODE, inner)])
    entries = [
        TreeEntry("a", gitobj.EXEC_MODE, blob),
        TreeEntry("dir", gitobj.TREE_MODE, middle),
        TreeEntry("link", gitobj.LINK_MODE, blob),
    ]
    return served.commit(tree=served.store.put_tree(entries))


def test_the_listings_of_commits_come_with_one_fetch() -> None:
    served = Served()
    one, two, empty = deep(served), served.commit(), served.commit(tree=served.store.put_tree([]))

    async def main(github: GitHubClient) -> None:
        await gitdata.listings(github, "o/r", [one, two, empty])
        await gitdata.listings(github, "o/r", [two, one])  # kept: no request
        assert len(served.sent) == 1
        raw = await gitdata.kept(github, "o/r", one)
        assert raw is not None
        found = json.loads(raw)
        assert (found["sha"], found["truncated"]) == (one, False)
        assert [(item["path"], item["mode"], item["type"]) for item in found["tree"]] == [
            ("a", "100755", "blob"),
            ("dir", "040000", "tree"),
            ("dir/deep", "040000", "tree"),
            ("dir/deep/x.py", "100644", "blob"),
            ("link", "120000", "blob"),
        ]
        assert gitobj.listing_root(found["tree"], gitobj.SHA1) == served.store.commit(one).tree
        nothing = await gitdata.kept(github, "o/r", empty)
        assert nothing is not None
        assert json.loads(nothing)["tree"] == []
        assert github.cache.graph("o/r")[one].tree == served.store.commit(one).tree

    served.ask(main)


def test_an_object_that_is_no_commit_of_git_gives_no_listing() -> None:
    served = Served()
    served.raw = lambda _body: gitpack.answer(gitsend.pack([("commit", b"tree x\n"), ("blob", ONE)]))

    async def main(github: GitHubClient) -> None:
        await gitdata.listings(github, "o/r", ["a" * 40])
        assert await gitdata.kept(github, "o/r", "a" * 40) is None

    served.ask(main)


def test_a_listing_that_does_not_come_whole_is_not_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    served = Served()
    one = deep(served)

    async def none(github: GitHubClient) -> None:
        await gitdata.listings(github, "o/r", [one])
        assert await gitdata.kept(github, "o/r", one) is None

    monkeypatch.setattr(gitdata, "LISTING_ENTRIES", 4)
    served.ask(none)
    monkeypatch.undo()
    commits = gitpack.pack(served.store, [one], gitpack.Limits(1, "tree:0"))
    served.raw = lambda _body: gitpack.answer(commits)
    served.ask(none)
    served.raw = lambda _body: gitpack.error("access denied")
    served.ask(none)
    served.raw = lambda _body: None
    monkeypatch.setattr(objects, "CONTENT_LIMIT", 1)
    served.ask(none)
    before = len(served.sent)

    async def mixed(github: GitHubClient) -> None:
        await gitdata.listings(github, "o/r", [])
        await gitdata.listings(github, "o/r", ["a" * 40, "a" * 64])  # no request names two formats

    served.ask(mixed)
    assert len(served.sent) == before


# -- the real git ----------------------------------------------------------------------------------------------------


def git(*args: str, cwd: Path, data: bytes | None = None, **env: str) -> bytes:
    if shutil.which("git") is None:
        pytest.skip("no git")
    done = subprocess.run(["git", *args], cwd=cwd, input=data, check=False, capture_output=True, env=os.environ | env)
    assert done.returncode == 0 or b"mismatched object format" in done.stderr, done.stderr
    return done.stdout


@pytest.mark.parametrize("fmt", [gitobj.SHA1, gitobj.SHA256])
def test_the_real_git_answers_the_requests(tmp_path: Path, fmt: str) -> None:
    """The refs, the graph and the listing against `git upload-pack`, the program behind Git's smart HTTP, whose packs
    hold deltas; the merge base and the listing are the ones `git` itself gives."""
    git("init", "--bare", "-q", f"--object-format={fmt}", "-b", "main", "r.git", cwd=tmp_path)
    repo = tmp_path / "r.git"
    git("config", "uploadpack.allowFilter", "true", cwd=repo)
    git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=repo)
    stream, mark = [], 0

    def commit(branch: str, *parents: int, time: int) -> int:
        nonlocal mark
        mark += 1
        made = [f"commit refs/heads/{branch}", f"mark :{mark}", f"author {WHO} {time} +0000"]
        made += [f"committer {WHO} {time} +0000", "data 2", "m", ""]
        made += [f"{word} :{parent}" for word, parent in zip(("from", "merge"), parents, strict=False)]
        for index in range(30):
            made += [f"M 100644 inline d{index}/e/f{index}.txt", "data 5", f"{time:04d}", ""]
        stream.extend(made)
        return mark

    root = commit("main", time=1)
    left, right = commit("one", root, time=2), commit("two", root, time=3)
    commit("one", left, right, time=4)  # criss-cross: `left` and `right` are both best common ancestors
    commit("two", right, left, time=5)
    git("fast-import", "--quiet", cwd=repo, data="\n".join([*stream, "done", ""]).encode())
    git("tag", "-a", "-m", "t", "v1", "one", cwd=repo, GIT_COMMITTER_NAME="A", GIT_COMMITTER_EMAIL="a@example.com")
    git("repack", "-adq", cwd=repo)
    served = Served(fmt)
    served.raw = lambda body: git("upload-pack", "--stateless-rpc", ".", cwd=repo, data=body, GIT_PROTOCOL="version=2")
    said = {name: git("rev-parse", name, cwd=repo).decode().strip() for name in ("one", "two", "main")}

    async def main(github: GitHubClient) -> None:
        for name in ("main", "one"):
            assert await gitdata.tip(github, "o/r", name) == said[name]
        assert await gitdata.resolve(github, "o/r", "v1") == said["one"]
        assert await gitdata.resolve(github, "o/r", "HEAD") == said["main"]
        found = await gitdata.merge_base(github, "o/r", said["one"], said["two"])
        assert found in git("merge-base", "--all", "one", "two", cwd=repo).decode().split()
        await gitdata.listings(github, "o/r", [said["one"], said["two"]])
        for name in ("one", "two"):
            raw = await gitdata.kept(github, "o/r", said[name])
            assert raw is not None
            tree = json.loads(raw)["tree"]
            listed = [f"{item['mode']} {item['type']} {item['sha']}\t{item['path']}" for item in tree]
            assert listed == git("ls-tree", "-r", "-t", name, cwd=repo).decode().splitlines()

    served.ask(main)
    assert served.rest == []


def test_the_requests_have_the_form_of_the_protocol() -> None:
    raw = gitwire.fetch_request(["a" * 40], filtered=gitwire.NO_BLOBS, depth=1)
    assert gitpack.limits(raw) == gitpack.Limits(1, "blob:none")
    for prefixes in ([], ["refs/heads/a b"], ["refs/heads/a\n"]):
        with pytest.raises(ValueError, match="ref prefixes"):
            gitwire.refs_request(prefixes)


def test_the_double_refuses_what_github_refuses() -> None:
    with pytest.raises(gitpack.FetchError, match="filter"):
        gitpack.limits(gitwire.fetch_request(["a" * 40], filtered="tree:1"))
    with pytest.raises(gitpack.FetchError, match="needs commands"):
        gitpack.parse_push(gitwire.FLUSH)
    lost = gitobj.tree_content([(gitobj.FILE_MODE, "a", "a" * 40)])
    with pytest.raises(gitpack.FetchError, match="nobody has"):
        gitpack.unpack(ObjectStore(), gitsend.pack([("tree", lost)]))


# -- what other operations and odd repositories do -------------------------------------------------------------------


def test_a_commit_another_operation_learns_meanwhile_does_not_hide_a_cut_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The graph of a repository is shared: what comes in while a question reads it belongs to the next look."""
    served = Served()
    base = served.commit(time=1)
    ours = served.commit(served.commit(base, time=2), time=3)
    theirs = served.commit(base, time=4)
    monkeypatch.setattr(gitdata, "DEPTHS", (1, None))
    real = gitdata._reached

    async def main(github: GitHubClient) -> str | None:
        shared = github.cache.graph("o/r")

        def reached(known: dict[str, quota.Commit], head: str) -> set[str]:
            seen = real(known, head)
            for sha in (base, *served.store.commit(ours).parents):  # another operation learns them after the walk
                commit = served.store.commit(sha)
                shared[sha] = quota.Commit(commit.tree, tuple(commit.parents), commit.committer.time)
            return seen

        monkeypatch.setattr(gitdata, "_reached", reached)
        return await gitdata.merge_base(github, "o/r", ours, theirs)

    assert served.ask(main) == base


def test_a_listing_with_too_long_paths_is_not_made(monkeypatch: pytest.MonkeyPatch) -> None:
    """A few small trees nested deep enough name more than the memory holds: GitHub's own listing is asked then."""
    served = Served()
    tree = served.tree
    for _ in range(20):
        tree = served.store.put_tree([TreeEntry("d" * 50, gitobj.TREE_MODE, tree)])
    head = served.commit(tree=tree)

    async def main(github: GitHubClient) -> bool:
        await gitdata.listings(github, "o/r", [head])
        return await gitdata.kept(github, "o/r", head) is not None

    assert served.ask(main) is True
    monkeypatch.setattr(gitdata, "LISTING_PATHS", 5000)
    assert served.ask(main) is False


def test_a_history_beyond_the_bound_costs_the_other_repositories_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "GRAPH_KEPT", 2)
    cache = quota.ResponseCache()
    commit = quota.Commit("t", (), 0)
    cache.graph("o/small")["a"] = commit
    cache.graph("o/large").update(dict.fromkeys("abc", commit))
    cache.trim_graph("o/large")
    assert (len(cache.graph("o/small")), len(cache.graph("o/large"))) == (1, 0)
    cache.graph("o/other").update(dict.fromkeys("ab", commit))
    cache.trim_graph("o/other")
    assert (len(cache.graph("o/other")), len(cache.graph("o/small"))) == (2, 0)
