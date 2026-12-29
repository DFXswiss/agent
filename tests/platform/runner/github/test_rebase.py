"""U-RUN-github rebase (FIX-02): `github.rebase` against a mocked GitHub that keeps real git objects (blob, tree and
commit SHAs as git computes them): the task's own fork branch replayed onto its upstream, every new commit signed by the
committer identity, the branch moved with force only under the lease; every refusal of the pre-check and every stop of
the executor (conflicts, merge commits, too many commits, a moved branch) moves nothing."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_runner.github import access, commit, gitobj, rebase, signing
from agent_runner.github.client import GitHubClient, GitHubError, GitHubSettings
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import checks, results
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed, PrecheckRequest
from agent_runner.operations.settings import DEFAULTS, WorkgroupSettings

FORK = "example-user/hello"
UPSTREAM = "example-org/hello"
SEED = bytes(range(32))
WHEN = 1_800_000_000
COMMITTER = {"name": "octo-user", "email": "101+octo-user@users.noreply.github.com"}
ATTRIBUTION = {"committer": COMMITTER, "author": COMMITTER, "co_authors": [], "signing": "key", "signer": {"id": "x"}}


class Git:
    """A fork and its upstream sharing one object store (as forks of a network do at GitHub)."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, tuple[str, str]]] = {}
        self.commits: dict[str, dict[str, Any]] = {}
        self.refs: dict[tuple[str, str], str] = {}
        self.seen: list[str] = []
        self.patches: list[dict[str, Any]] = []
        self.fork: dict[str, Any] = {
            "fork": True,
            "parent": {"full_name": UPSTREAM},
            "node_id": "R_fork",
            "html_url": f"https://github.example/{FORK}",
            "permissions": {"push": True},
        }
        self.patch_error: int | None = None
        self.patch_answer: dict[str, Any] | None = {"clientMutationId": None}
        self.patch_done = True
        self.moved_by_patch: str | None = None
        self.on_read_ref: Callable[[], None] | None = None
        self.wrong_tree = False  # answers a new tree with another SHA than git computes
        self.wrong_blob = False  # answers a new blob with another SHA than git computes
        self.inline_refused = False  # refuses a new tree that carries a text inline (`422`)
        self.verify = True  # answers `GET /commits/{sha}` with GitHub's verification (FIX-03); False: 404

    def blob(self, text: str) -> tuple[str, str]:
        data = text.encode()
        sha = gitobj.blob_sha(data)
        self.blobs[sha] = data
        return (gitobj.FILE_MODE, sha)

    def tree(self, files: dict[str, tuple[str, str]]) -> str:
        sha = gitobj.build_tree(files)
        self.trees[sha] = dict(files)
        return sha

    def commit(self, files: dict[str, str], parents: list[str], message: str = "Change.") -> str:
        tree = self.tree({path: self.blob(text) for path, text in files.items()})
        person = signing.Person("octo-user", COMMITTER["email"], WHEN - 100)
        sha = signing.object_id(signing.commit_text(tree, parents, person, person, message))
        self.commits[sha] = {"tree": tree, "parents": parents, "message": message, "author": person, "signature": None}
        return sha

    # -- the API ---------------------------------------------------------------------------------------------------

    def __call__(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911, PLR0912 - one route per API call
        path, method = request.url.path, request.method
        query = request.url.query.decode()
        self.seen.append(f"{method} {path}?{query}" if query else f"{method} {path}")
        if request.url.path.endswith("/git-upload-pack"):
            return httpx.Response(404)  # no Git fetch here: the contents come from the REST reads (`objects.fetch`)
        body: Any = json.loads(request.content) if request.content else None
        if path == "/graphql":
            asked = body["variables"]
            assert (body["query"], asked["repository"]) == (rebase.MOVE, "R_fork")
            return self._patch(FORK, asked["name"].removeprefix("refs/heads/"), asked)
        if method == "GET" and path == f"/repos/{FORK}":
            return httpx.Response(200, json=self.fork)
        for repo in (FORK, UPSTREAM):
            prefix = f"/repos/{repo}"
            if not path.startswith(prefix + "/"):
                continue
            rest = path[len(prefix) + 1 :]
            if rest.startswith("git/ref/heads/") and method == "GET":
                if self.on_read_ref is not None and repo == FORK:
                    self.on_read_ref()
                found = self.refs.get((repo, rest[len("git/ref/heads/") :]))
                if found is None:
                    return httpx.Response(404, json={"message": "Not Found"})
                return httpx.Response(200, json={"object": {"sha": found}})
            if rest.startswith("git/refs/heads/") and method == "PATCH":
                return self._patch(repo, rest[len("git/refs/heads/") :], body)
            if rest.startswith("compare/"):
                return self._compare(rest[len("compare/") :])
            if rest.startswith("git/commits/") and method == "GET":
                stored = self.commits[rest[len("git/commits/") :]]
                return httpx.Response(200, json={"tree": {"sha": stored["tree"]}})
            if rest.startswith("commits/") and method == "GET" and self.verify:  # FIX-03: GitHub's verification
                signed = self.commits[rest[len("commits/") :]]["signature"] is not None
                checked = {"verified": signed, "reason": "valid" if signed else "unsigned"}
                return httpx.Response(200, json={"sha": rest[len("commits/") :], "commit": {"verification": checked}})
            if rest.startswith("git/trees/"):
                return self._listing(rest[len("git/trees/") :])
            if rest.startswith("git/blobs/") and method == "GET":
                data = self.blobs[rest[len("git/blobs/") :]]
                return httpx.Response(200, json={"content": base64.b64encode(data).decode(), "encoding": "base64"})
            if rest == "git/blobs" and method == "POST":
                data = base64.b64decode(body["content"])
                sha = gitobj.blob_sha(data)
                self.blobs[sha] = data
                return httpx.Response(201, json={"sha": "e" * 40 if self.wrong_blob else sha})
            if rest == "git/trees" and method == "POST":
                return self._new_tree(body)
            if rest == "git/commits" and method == "POST":
                return self._new_commit(body)
        return httpx.Response(404, json={"message": "Not Found"})

    def _patch(self, repo: str, branch: str, body: dict[str, Any]) -> httpx.Response:
        """The mutation `rebase.MOVE`: GitHub moves the branch only from the commit its text hands to `beforeOid`. The
        update of REST names none, and neither does a mutation without that field: GitHub then moves the branch from
        wherever it is (`force`)."""
        self.patches.append(body)
        if self.moved_by_patch is not None:
            self.refs[(repo, branch)] = self.moved_by_patch
        if self.patch_error is not None:
            return httpx.Response(self.patch_error, json={"message": "Reference update failed"})
        if "before" not in body:
            self.refs[(repo, branch)] = body["sha"]
            return httpx.Response(200, json={})
        if "beforeOid: $before" in rebase.MOVE and self.refs[(repo, branch)] != body["before"]:
            return httpx.Response(200, json={"data": None, "errors": [{"message": "the ref is not at beforeOid"}]})
        if self.patch_done:
            self.refs[(repo, branch)] = body["after"]
        return httpx.Response(200, json={"data": {"updateRefs": self.patch_answer}})

    def _ancestors(self, sha: str) -> list[str]:
        line = [sha]
        while self.commits[line[-1]]["parents"]:
            line.append(self.commits[line[-1]]["parents"][0])
        return line

    def _compare(self, spec: str) -> httpx.Response:
        base, head = spec.split("...")
        mine = self._ancestors(head)
        theirs = self._ancestors(base)
        merge_base = next(sha for sha in mine if sha in theirs)
        ahead = list(reversed(mine[: mine.index(merge_base)]))
        commits = [
            {
                "sha": sha,
                "parents": [{"sha": parent} for parent in self.commits[sha]["parents"]],
                "commit": {
                    "message": self.commits[sha]["message"],
                    "author": self.commits[sha]["author"].api(),
                },
            }
            for sha in ahead
        ]
        return httpx.Response(
            200,
            json={
                "merge_base_commit": {"sha": merge_base},
                "ahead_by": len(ahead),
                "behind_by": theirs.index(merge_base),
                "commits": commits,
            },
        )

    def _listing(self, sha: str) -> httpx.Response:
        # a commit is resolved to its root tree; the answer lists it and names the commit (as GitHub's trees API does)
        tree = self.commits[sha]["tree"] if sha in self.commits else sha
        files = self.trees[tree]
        items = [{"path": path, "mode": mode, "type": "blob", "sha": blob} for path, (mode, blob) in files.items()]
        roots = gitobj.trees(files)
        items += [{"path": path, "mode": "040000", "type": "tree", "sha": made} for path, made in roots.items() if path]
        return httpx.Response(200, json={"sha": sha, "tree": items, "truncated": False})

    def _new_tree(self, body: dict[str, Any]) -> httpx.Response:
        if self.inline_refused and any("content" in entry for entry in body["tree"]):
            return httpx.Response(422, json={"message": "Invalid tree"})
        files = dict(self.trees[body["base_tree"]])
        for entry in body["tree"]:
            if "content" in entry:  # a text inline, as GitHub stores it (ADR-809 section 2)
                files[entry["path"]] = (entry["mode"], self.blob(entry["content"])[1])
            elif entry["sha"] is None:
                files.pop(entry["path"], None)
            else:
                files[entry["path"]] = (entry["mode"], entry["sha"])
        sha = self.tree(files)
        if self.wrong_tree:
            self.trees["f" * 40] = self.trees[sha]
            sha = "f" * 40
        return httpx.Response(201, json={"sha": sha})

    def _new_commit(self, body: dict[str, Any]) -> httpx.Response:
        def person(value: dict[str, str]) -> signing.Person:
            from datetime import datetime  # noqa: PLC0415

            return signing.Person(value["name"], value["email"], int(datetime.fromisoformat(value["date"]).timestamp()))

        author, committer = person(body["author"]), person(body["committer"])
        text = signing.commit_text(body["tree"], body["parents"], author, committer, body["message"])
        signature = body.get("signature")
        sha = signing.object_id(text) if signature is None else signing.signed_commit_id(text, signature)
        self.commits[sha] = {
            "tree": body["tree"],
            "parents": body["parents"],
            "message": body["message"],
            "author": author,
            "signature": signature,
        }
        return httpx.Response(201, json={"sha": sha})


def client_for(git: Git) -> GitHubClient:
    settings = GitHubSettings(
        api_url="https://api.github.example",
        web_url="https://github.example",
        client_id="c",
        wall=lambda: float(WHEN),
        sleep=asyncio.sleep,
        transport=httpx.MockTransport(git),
    )
    return settings.client("ghp_" + "a" * 36)  # a classic token: no installation check (not a secret)


def world() -> tuple[Git, dict[str, str]]:
    """upstream: base -> u1 (changes b); fork branch from base: c1 (changes a), c2 (adds c)."""
    git = Git()
    base = git.commit({"a": "1\n2\n3\n", "b": "x\n"}, [])
    u1 = git.commit({"a": "1\n2\n3\n", "b": "y\n"}, [base], "Upstream.")
    c1 = git.commit({"a": "1\n2\nthree\n", "b": "x\n"}, [base], "First.")
    c2 = git.commit({"a": "1\n2\nthree\n", "b": "x\n", "c": "new\n"}, [c1], "Second.")
    git.refs[(UPSTREAM, "develop")] = u1
    git.refs[(FORK, "feat")] = c2
    return git, {"base": base, "u1": u1, "c1": c1, "c2": c2}


def context(git: Git, params: dict[str, Any], data: dict[str, Any] | None = None) -> OperationContext:
    found = {
        "head_sha": git.refs[(FORK, "feat")],
        "upstream": UPSTREAM,
        "html_url": git.fork["html_url"],
        "tip": git.refs[(UPSTREAM, "develop")],
    }
    return OperationContext(
        context=SimpleNamespace(),
        operation=SimpleNamespace(id="op", type="github.rebase"),  # type: ignore[arg-type]
        session=SimpleNamespace(),  # type: ignore[arg-type]
        params={"repo": FORK, "branch": "feat", "onto": "develop", **params},
        data={**found, "commit": ATTRIBUTION, "when": WHEN, **(data or {})},
        attempt=1,
        env=SimpleNamespace(log=lambda _line: None),
    )


def run(git: Git, params: dict[str, Any] | None = None, data: dict[str, Any] | None = None, **kw: Any) -> Any:
    async def main() -> Any:
        async with client_for(git) as github:
            return await rebase.rebase(context(git, params or {}, data), github)

    return asyncio.run(main())


def fails(git: Git, **kw: Any) -> OperationFailed:
    with pytest.raises(OperationFailed) as failed:
        run(git, **kw)
    return failed.value


@pytest.fixture(autouse=True)
def seed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def signing_seed(_ctx: Any, _signer: Any, _account: Any) -> bytes:
        return SEED

    monkeypatch.setattr(commit, "signing_seed", signing_seed)


def test_a_verification_github_does_not_answer_is_unknown_and_the_rebase_stands() -> None:
    """FIX-03: the branch has moved when the verification is read; a read GitHub refuses never fails the rebase."""
    git, _c = world()
    git.verify = False
    result = run(git)
    assert git.refs[(FORK, "feat")] == result["new_sha"]
    assert [item["verification"] for item in result["written"]] == [{"verified": False, "reason": "unknown"}] * 2


def test_the_branch_is_replayed_signed_and_moved_with_the_lease() -> None:
    git, c = world()
    result = run(git)
    new = result["new_sha"]
    assert result == {
        "branch": "feat",
        "onto": "develop",
        "upstream": UPSTREAM,
        "old_sha": c["c2"],
        "base_sha": c["u1"],
        "new_sha": new,
        "commits": 2,
        "up_to_date": False,
        "url": f"https://github.example/{FORK}/tree/feat",
        "written": result["written"],
    }
    # FIX-03: GitHub's verification of both commits written, newest first
    valid = {"verified": True, "reason": "valid"}
    assert result["written"] == [
        {"sha": new, "verification": valid},
        {"sha": git.commits[new]["parents"][0], "verification": valid},
    ]
    assert git.refs[(FORK, "feat")] == new
    named = {"repository": "R_fork", "name": "refs/heads/feat"}
    assert git.patches == [{**named, "before": c["c2"], "after": new}]  # GitHub compares `before` as it moves
    second = git.commits[new]
    first = git.commits[second["parents"][0]]
    assert first["parents"] == [c["u1"]]
    assert (first["message"], second["message"]) == ("First.", "Second.")
    # both sides kept: the upstream's b and the branch's a and c
    files = {path: git.blobs[blob].decode() for path, (_m, blob) in git.trees[second["tree"]].items()}
    assert files == {"a": "1\n2\nthree\n", "b": "y\n", "c": "new\n"}
    # every new commit is signed by the committer identity, over exactly the object GitHub stores
    for sha in (new, second["parents"][0]):
        made = git.commits[sha]
        assert made["signature"] is not None
        committer = signing.Person(COMMITTER["name"], COMMITTER["email"], WHEN)
        text = signing.commit_text(made["tree"], made["parents"], made["author"], committer, made["message"])
        assert signing.signed_commit_id(text, made["signature"]) == sha
    assert git.commits[new]["author"].time == WHEN - 100  # the original author time stays


def test_an_up_to_date_branch_moves_nothing() -> None:
    git, c = world()
    git.refs[(UPSTREAM, "develop")] = c["base"]
    result = run(git)
    assert (result["up_to_date"], result["new_sha"], result["commits"]) == (True, c["c2"], 0)
    assert git.patches == []


def test_an_unsigned_attribution_writes_unsigned_commits() -> None:
    git, _c = world()
    result = run(git, data={"commit": {**ATTRIBUTION, "signing": "none"}})
    assert git.commits[result["new_sha"]]["signature"] is None


def test_a_change_already_on_the_upstream_is_dropped() -> None:
    git, c = world()
    same = git.commit({"a": "1\n2\nthree\n", "b": "y\n"}, [c["u1"]], "Same as First.")
    git.refs[(UPSTREAM, "develop")] = same
    result = run(git)
    assert result["commits"] == 1  # only Second. is written again
    assert git.commits[result["new_sha"]]["parents"] == [same]


def test_a_rebase_that_writes_no_commit_moves_nothing() -> None:
    """Every commit dropped, or a branch with no commit of its own behind the upstream: the branch stays where it is
    and the result names its head - never the upstream tip, which the task did not write."""
    git, c = world()
    both = git.commit({"a": "1\n2\nthree\n", "b": "y\n", "c": "new\n"}, [c["u1"]], "Both changes.")
    git.refs[(UPSTREAM, "develop")] = both
    result = run(git)
    assert (result["new_sha"], result["commits"], result["up_to_date"]) == (c["c2"], 0, True)
    assert (git.refs[(FORK, "feat")], git.patches) == (c["c2"], [])
    behind, c = world()
    behind.refs[(FORK, "feat")] = c["base"]
    result = run(behind, data={"head_sha": c["base"]})
    assert (result["new_sha"], result["commits"], result["up_to_date"]) == (c["base"], 0, True)
    assert behind.patches == []


def test_a_retry_after_a_lost_answer_of_the_moved_branch_succeeds() -> None:
    """The update reached GitHub, its answer did not (a 5xx): the next attempt writes the same commits (the committer
    time of the pre-check, a deterministic signature) and finds the branch at them - success, nothing moved twice."""
    git, c = world()
    git.patch_error = 502
    original = git._patch

    def patch(repo: str, branch: str, body: dict[str, Any]) -> httpx.Response:
        git.moved_by_patch = body["after"]
        return original(repo, branch, body)

    git._patch = patch  # type: ignore[method-assign]
    with pytest.raises(GitHubError):
        run(git, data={"head_sha": c["c2"]})
    moved = git.refs[(FORK, "feat")]
    assert moved != c["c2"]
    patches = len(git.patches)
    again = run(git, data={"head_sha": c["c2"]})
    assert (again["new_sha"], again["commits"], again["up_to_date"]) == (moved, 2, False)
    assert len(git.patches) == patches  # not moved a second time
    assert git.commits[moved]["signature"] is not None


def test_a_retry_after_a_lost_answer_replays_onto_the_tip_of_the_precheck() -> None:
    """The update reached GitHub, its answer did not, and the upstream moved before the next attempt: that attempt
    replays onto the tip the pre-check fixed, so it writes the same commits, finds the branch at them and succeeds -
    the commits on the branch are the ones its result names."""
    git, c = world()
    git.patch_error = 502
    original = git._patch

    def patch(repo: str, branch: str, body: dict[str, Any]) -> httpx.Response:
        git.moved_by_patch = body["after"]
        return original(repo, branch, body)

    git._patch = patch  # type: ignore[method-assign]
    fixed = {"head_sha": c["c2"], "tip": c["u1"]}
    with pytest.raises(GitHubError):
        run(git, data=fixed)
    moved = git.refs[(FORK, "feat")]
    git.refs[(UPSTREAM, "develop")] = git.commit({"a": "1\n2\n3\n", "b": "z\n"}, [c["u1"]], "Upstream again.")
    patches = len(git.patches)
    again = run(git, data=fixed)
    assert (again["new_sha"], again["base_sha"], again["commits"]) == (moved, c["u1"], 2)
    assert again["new_sha"] == git.refs[(FORK, "feat")]
    assert {item["sha"] for item in again["written"]} == {moved, git.commits[moved]["parents"][0]}
    assert len(git.patches) == patches  # not moved a second time


@pytest.mark.parametrize("kind", ["text", "binary"])
def test_a_conflict_stops_and_moves_nothing(kind: str) -> None:
    git, c = world()
    text = "1\n2\nTHREE\n" if kind == "text" else "\x00binary"
    clash = git.commit({"a": text, "b": "y\n"}, [c["u1"]], "Clash.")
    git.refs[(UPSTREAM, "develop")] = clash
    failed = fails(git)
    assert failed.code == "conflicts_unresolved"
    assert failed.message is not None
    assert failed.message.startswith(f"Commit {c['c1'][:12]} conflicts with develop in: a.")
    assert git.refs[(FORK, "feat")] == c["c2"]
    assert git.patches == []


def test_a_generated_list_is_merged_by_its_rows() -> None:
    """ADR-3037: both sides renewed a row beside the other's; the lines conflict and the rows do not."""
    header = "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n"
    old, ours, theirs = (f"{name},2026-12-24T10:00:00Z,1.000,1,pass,\n" for name in ("m", "a", "b"))
    git = Git()
    base = git.commit({"list.csv": header + old}, [])
    git.refs[(UPSTREAM, "develop")] = git.commit({"list.csv": f"{header}{ours}\n{old}"}, [base], "Upstream.")
    git.refs[(FORK, "feat")] = git.commit({"list.csv": f"{header}{theirs}\n{old}"}, [base], "Mine.")
    files = git.trees[git.commits[run(git)["new_sha"]]["tree"]]
    assert git.blobs[files["list.csv"][1]].decode() == f"{header}{ours}\n{theirs}\n{old}"


@pytest.mark.parametrize(
    ("modes", "want"),
    [
        (("100644", "100644", "100755"), "100755"),
        (("100644", "100755", "100644"), "100755"),
        (("100755", "100755", "100644"), "100644"),
        ((None, "100755", "100644"), None),
    ],
)
def test_a_list_merged_by_its_rows_keeps_a_changed_mode(modes: tuple[str | None, str, str], want: str | None) -> None:
    """ADR-3037: the mode one side changed is kept, whichever side it is; two modes nothing decides stay a conflict."""
    header = "test,last_run,duration_seconds,cpu_cores,result,ignored_until\n"
    texts = [f"{header}{name},2026-12-24T10:00:00Z,1.000,1,pass,\n" for name in ("m", "a", "b")]
    git = Git()

    def commit(mode: str | None, text: str, parents: list[str]) -> str:
        sha = git.commit({} if mode is None else {"list.csv": text}, parents)
        if mode is not None:
            git.commits[sha]["tree"] = git.tree({"list.csv": (mode, git.blob(text)[1])})
        return sha

    base = commit(modes[0], texts[0], [])
    git.refs[(UPSTREAM, "develop")] = commit(modes[1], texts[1], [base])
    head = git.refs[(FORK, "feat")] = commit(modes[2], texts[2], [base])
    if want is None:
        with pytest.raises(OperationFailed) as failed:
            run(git)
        assert failed.value.code == "conflicts_unresolved"
        assert git.refs[(FORK, "feat")] == head
        return
    files = git.trees[git.commits[run(git)["new_sha"]]["tree"]]
    assert files["list.csv"][0] == want
    rows = git.blobs[files["list.csv"][1]].decode()
    assert "\na," in rows
    assert "\nb," in rows


def test_a_conflict_message_names_at_most_twenty_paths() -> None:
    paths = [f"p{index}" for index in range(25)]
    assert rebase._conflict_message("a" * 40, "develop", paths).endswith(
        "p19 and 5 more. Nothing was moved; resolve the conflict in the workspace, commit and push it, then rebase"
        " again."
    )


def test_a_deleted_file_against_a_changed_one_is_a_conflict() -> None:
    git, c = world()
    gone = git.commit({"b": "y\n"}, [c["u1"]], "Drop a.")
    git.refs[(UPSTREAM, "develop")] = gone
    assert fails(git).code == "conflicts_unresolved"


def test_a_file_deleted_on_the_branch_is_deleted_again() -> None:
    git, c = world()
    drop = git.commit({"a": "1\n2\nthree\n", "b": "x\n"}, [c["c2"]], "Drop c.")
    git.refs[(FORK, "feat")] = drop
    result = run(git)
    assert "c" not in git.trees[git.commits[result["new_sha"]]["tree"]]


def test_a_branch_that_moved_meanwhile_is_not_overwritten() -> None:
    git, c = world()

    def moved() -> None:
        if sum(1 for line in git.seen if "/git/ref/heads/feat" in line) > 0:
            git.refs[(FORK, "feat")] = c["c1"]

    git.on_read_ref = moved
    assert fails(git).code == "non_fast_forward"
    assert git.patches == []


def test_a_refused_update_is_settled_by_reading_the_branch() -> None:
    git, c = world()
    git.patch_error = 422
    git.moved_by_patch = c["c1"]  # someone else won
    assert fails(git).code == "non_fast_forward"
    ruled, _c2 = world()
    ruled.patch_error = 422  # a rule of the branch: it did not move, so GitHub's refusal is the answer
    with pytest.raises(GitHubError) as refused:
        run(ruled)
    assert refused.value.kind == "unprocessable"
    git3, _c3 = world()
    git3.patch_error = 500
    with pytest.raises(GitHubError):
        run(git3)


def test_a_commit_pushed_between_the_look_and_the_move_is_never_overwritten() -> None:
    """GitHub took no push, the branch was still where the check saw it, and somebody else pushed before the move
    arrived: the move names the commit it expects, so it is refused and their commit stays."""
    git, c = world()
    theirs = git.commit({"a": "theirs\n"}, [c["c2"]], "Somebody else.")
    git.moved_by_patch = theirs
    assert fails(git).code == "non_fast_forward"
    assert git.refs[(FORK, "feat")] == theirs
    assert all("before" in asked for asked in git.patches)


@pytest.mark.parametrize("done", [True, False], ids=["moved", "not moved"])
def test_an_answer_without_the_move_is_settled_by_reading_the_branch(done: bool) -> None:
    """GitHub answers `updateRefs: null` and names no error: the branch tells whether it moved."""
    git, c = world()
    git.patch_answer, git.patch_done = None, done
    if done:
        result = run(git)
        assert git.refs[(FORK, "feat")] == result["new_sha"] != c["c2"]
        return
    with pytest.raises(GitHubError) as failed:
        run(git)
    assert failed.value.kind == "unprocessable"
    assert git.refs[(FORK, "feat")] == c["c2"]


def test_an_answer_without_the_move_of_a_branch_somebody_else_moved_is_the_lease() -> None:
    git, c = world()
    theirs = git.commit({"a": "theirs\n"}, [c["c2"]], "Somebody else.")
    git.patch_answer, git.patch_done = None, False
    look = git._patch

    def patch(repo: str, branch: str, body: dict[str, Any]) -> httpx.Response:
        answer = look(repo, branch, body)
        git.refs[(repo, branch)] = theirs
        return answer

    git._patch = patch  # type: ignore[method-assign]
    assert fails(git).code == "non_fast_forward"
    assert git.refs[(FORK, "feat")] == theirs


def test_a_refused_update_that_reached_the_new_head_succeeds() -> None:
    git, _c = world()
    git.patch_error = 409

    original = git._patch

    def patch(repo: str, branch: str, body: dict[str, Any]) -> httpx.Response:
        git.moved_by_patch = body["after"]
        return original(repo, branch, body)

    git._patch = patch  # type: ignore[method-assign]
    assert run(git)["up_to_date"] is False


def test_merge_commits_and_long_branches_are_refused() -> None:
    git, c = world()
    merged = git.commit({"a": "1\n2\nthree\n", "b": "y\n", "c": "new\n"}, [c["c2"], c["u1"]], "Merge.")
    git.refs[(FORK, "feat")] = merged
    git.refs[(UPSTREAM, "develop")] = git.commit({"a": "1\n2\n3\n", "b": "z\n"}, [c["u1"]], "More.")
    assert fails(git).code == "merge_unsupported"
    long_git, base = Git(), None
    base = long_git.commit({"a": "0\n"}, [])
    tip = long_git.commit({"a": "0\n", "u": "1\n"}, [base])
    head = base
    for index in range(rebase.MAX_COMMITS + 1):
        head = long_git.commit({"a": f"{index}\n"}, [head])
    long_git.refs[(UPSTREAM, "develop")] = tip
    long_git.refs[(FORK, "feat")] = head
    assert fails(long_git).message == rebase.TOO_MANY


def test_line_checks_the_compare_answer() -> None:
    with pytest.raises(GitHubError):
        rebase._line({"commits": None, "ahead_by": 1}, "a" * 40)
    with pytest.raises(OperationFailed):
        rebase._line({"commits": [], "ahead_by": 1}, "a" * 40)


def test_too_many_blob_reads() -> None:
    async def main() -> None:
        git2, _ = world()
        async with client_for(git2) as github:
            reads = rebase._Reads(github, FORK, UPSTREAM)
            reads.count = rebase.MAX_BLOB_READS
            assert await reads.blob(None) is None
            with pytest.raises(OperationFailed) as failed:
                await reads.blob(("100644", "a" * 40))
            assert failed.value.code == "size_exceeded"

    asyncio.run(main())


def test_an_author_line_that_cannot_be_written_again() -> None:
    with pytest.raises(OperationFailed):
        rebase._author({"author": {"name": "a\nb", "email": "x", "date": "2026-11-27T00:00:00Z"}})
    with pytest.raises(GitHubError):
        rebase._author({"author": {"name": "a", "email": "x"}})


def test_a_tree_github_builds_differently_is_refused() -> None:
    git, c = world()
    git.wrong_tree = True
    assert fails(git).code == "tree_mismatch"
    assert (git.refs[(FORK, "feat")], git.patches) == (c["c2"], [])


def top_line() -> tuple[Git, dict[str, str]]:
    """The upstream adds a top line to `a`, the branch changes its last line: one file both sides changed."""
    git, c = world()
    git.refs[(UPSTREAM, "develop")] = git.commit({"a": "0\n1\n2\n3\n", "b": "y\n"}, [c["u1"]], "Top line.")
    return git, c


def test_a_file_both_sides_changed_merges_line_by_line() -> None:
    git, _c = top_line()
    result = run(git)
    tree = git.trees[git.commits[result["new_sha"]]["tree"]]
    assert git.blobs[tree["a"][1]].decode() == "0\n1\n2\nthree\n"


def test_a_merged_text_goes_inline_into_the_tree_without_a_blob_of_its_own() -> None:
    """ADR-809 section 2: the text both sides changed is written inline in the replayed commit's tree, so a rebase
    of text files costs a tree and a commit per replayed commit, not one more write per merged file."""
    git, _c = top_line()
    result = run(git)
    writes = [seen for seen in git.seen if seen.startswith(("POST", "PATCH"))]
    assert not [seen for seen in writes if seen.endswith("/git/blobs")]
    trees, commits = writes.count(f"POST /repos/{FORK}/git/trees"), writes.count(f"POST /repos/{FORK}/git/commits")
    assert trees == commits == result["commits"]


def test_the_trees_of_the_tip_and_the_line_are_read_by_their_commits_alone() -> None:
    """ADR-2032: the tip's tree and the trees of the replayed commits come from one listing of each commit
    (`merge_base.commit_tree`, `GET /git/trees/{commit}?recursive=1`); no `GET /git/commits/{sha}` comes before them.
    Each commit the rebase reads - the tip, the merge base and both replayed commits - is listed exactly once, in
    this order and recursively: the tip's files and the first commit as the second one's parent come from the
    client's kept answer, and no other tree is read."""
    git, c = top_line()
    run(git)
    tip = git.refs[(UPSTREAM, "develop")]
    assert not [seen for seen in git.seen if seen.startswith(f"GET /repos/{FORK}/git/commits/")]
    listed = [seen for seen in git.seen if "/git/trees/" in seen]
    shas = (tip, c["base"], c["c1"], c["c2"])
    assert listed == [f"GET /repos/{FORK}/git/trees/{sha}?recursive=1" for sha in shas]


def test_a_text_github_refuses_inline_goes_as_a_blob() -> None:
    git, _c = top_line()
    git.inline_refused = True
    result = run(git)
    tree = git.trees[git.commits[result["new_sha"]]["tree"]]
    assert git.blobs[tree["a"][1]].decode() == "0\n1\n2\nthree\n"
    assert f"POST /repos/{FORK}/git/blobs" in git.seen


def test_a_blob_github_stores_differently_is_refused() -> None:
    git, c = top_line()
    git.inline_refused = True  # so the merged text goes as a blob
    git.wrong_blob = True
    assert fails(git).code == "tree_mismatch"
    assert (git.refs[(FORK, "feat")], git.patches) == (c["c2"], [])
    assert not [seen for seen in git.seen if seen == f"POST /repos/{FORK}/git/commits"]  # nothing was committed


def test_a_message_that_is_no_text_is_refused() -> None:
    async def main() -> None:
        git, c = world()
        async with client_for(git) as github:
            item = {"commit": {"author": git.commits[c["c1"]]["author"].api(), "message": None}}
            with pytest.raises(GitHubError):
                await rebase._replay(context(git, {}), github, item, parent=c["u1"], tree=git.commits[c["u1"]]["tree"])

    asyncio.run(main())


# -- the pre-check ---------------------------------------------------------------------------------------------------


def precheck(
    git: Git,
    monkeypatch: pytest.MonkeyPatch,
    params: dict[str, Any],
    own: set[str],
    settings: WorkgroupSettings = DEFAULTS,
) -> Any:
    async def identity(_request: Any) -> dict[str, Any]:
        return ATTRIBUTION

    @asynccontextmanager
    async def client(_request: Any) -> AsyncIterator[GitHubClient]:
        async with client_for(git) as github:
            yield github

    async def own_commits(
        _context: Any, pool: Any, task: str, *, wg_id: str, storage_key: bytes, needed: str | None = None
    ) -> set[str]:
        # the task's commits on every device of its workgroup, the hub asked only for a head this device does not know
        assert (pool, task, wg_id, storage_key) == ("pool", "t", "w", b"storage-key")
        assert needed is not None
        return own

    monkeypatch.setattr(commit, "commit_identity", identity)
    monkeypatch.setattr(access, "client", client)
    monkeypatch.setattr(results, "own_commits", own_commits)
    monkeypatch.setattr(rebase, "runtime", lambda _context: SimpleNamespace(storage_key=b"storage-key"))
    request = PrecheckRequest(
        context=SimpleNamespace(pool="pool"),
        operation=SimpleNamespace(id="op"),  # type: ignore[arg-type]
        session=SimpleNamespace(task_id="t", wg_id="w"),  # type: ignore[arg-type]
        settings=settings,
        params={"repo": FORK, "branch": "feat", "onto": "develop", **params},
    )
    return asyncio.run(rebase.check(request))


def test_the_precheck_names_the_head_the_upstream_and_the_attribution(monkeypatch: pytest.MonkeyPatch) -> None:
    git, c = world()
    found = precheck(git, monkeypatch, {"expected_sha": c["c2"], "upstream": UPSTREAM.upper()}, {c["c2"]})
    assert found.data == {
        "head_sha": c["c2"],
        "upstream": UPSTREAM,
        "html_url": f"https://github.example/{FORK}",
        "commit": ATTRIBUTION,
        "when": WHEN,  # the committer time of every attempt
        "tip": c["u1"],  # the upstream tip of every attempt
    }


def test_the_forks_github_id_reaches_the_plain_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #4423: the pre-check's `GET /repos/{fork}` names the fork's immutable ID, and the result names it as
    `head_repo_id` (kept only in this device's plain column, `records.DEVICE_ONLY`), so a rename of the fork never
    loses the rebase's pull request (`contexts.store.pull_of_branch`); an answer without an ID names none."""
    git, c = world()
    git.fork["id"] = 2002
    found = precheck(git, monkeypatch, {"expected_sha": c["c2"]}, {c["c2"]})
    assert found.data["repo_id"] == 2002
    assert run(git, data={"repo_id": 2002})["head_repo_id"] == 2002
    git, _c = world()
    assert "head_repo_id" not in run(git)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("not_fork", "merge_unsupported"),
        ("other_upstream", "merge_unsupported"),
        ("no_branch", "not_found"),
        ("lease", "non_fast_forward"),
        ("not_own", "not_found"),
        ("no_onto", "not_found"),
    ],
)
def test_every_refusal_of_the_precheck(monkeypatch: pytest.MonkeyPatch, change: str, code: str) -> None:
    git, c = world()
    params: dict[str, Any] = {}
    own = {c["c2"]}
    if change == "not_fork":
        git.fork = {**git.fork, "fork": False}
    elif change == "other_upstream":
        params["upstream"] = "example-org/other"
    elif change == "no_branch":
        del git.refs[(FORK, "feat")]
    elif change == "lease":
        params["expected_sha"] = c["c1"]
    elif change == "no_onto":
        del git.refs[(UPSTREAM, "develop")]
    else:
        own = {c["c1"]}
    with pytest.raises(CheckFailed) as failed:
        precheck(git, monkeypatch, params, own)
    assert failed.value.code == code
    if change == "no_onto":
        assert failed.value.message == rebase.NO_ONTO


def test_the_upstream_is_on_the_repository_list_when_the_list_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    # ADR-054: a non-empty list allows exactly its repositories - the fork's parent, given or not, is one of them
    git, c = world()
    only_fork = WorkgroupSettings(repositories=frozenset({FORK}), protected_branches=(), pr_draft_default=True)
    for params in ({}, {"upstream": UPSTREAM}):
        with pytest.raises(CheckFailed) as failed:
            precheck(git, monkeypatch, params, {c["c2"]}, only_fork)
        assert (failed.value.code, failed.value.message) == ("repo_not_allowed", checks.NOT_ALLOWED)
    both = replace(only_fork, repositories=frozenset({FORK, UPSTREAM}))
    assert precheck(git, monkeypatch, {}, {c["c2"]}, both).data["upstream"] == UPSTREAM


def test_the_type_is_registered() -> None:
    assert EXECUTORS["github.rebase"] is rebase.execute
    assert PRECHECKS["github.rebase"].__wrapped__ is rebase.check  # type: ignore[attr-defined]


def test_signing_key_material_is_never_in_the_result() -> None:
    git, _c = world()
    assert base64.b64encode(SEED).decode() not in json.dumps(run(git))
