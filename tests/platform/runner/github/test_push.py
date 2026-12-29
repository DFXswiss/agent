"""U-RUN-github: `github.push` (05-runner.md section 12.1, 03-api.md section 9) through the operation pipeline against
the GitHub double: a new branch is created, a fast-forward is a `PATCH` with `force:false`, an identical branch is left
alone, a diverged or unrelated branch is `non_fast_forward`, a commit of another task is refused by the formal
checks; and with a mock transport: a lost race on create/update, unexpected compare answers."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_guest.schema import SchemaSet
from agent_runner.github import checkout, commit, merge, push
from agent_runner.github.client import GitHubOptions
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS

from ..sync.fakehub import CONTRACTS
from .conftest import PUBLIC, REPO, GitHub
from .run10_kit import R10, MockDouble, known_user, refused, rest, run10, world

SCHEMAS = SchemaSet(CONTRACTS)


TIP = f"POST /{REPO}.git/git-upload-pack"
"""The one request a push reads the tip of its branch with (`gitdata.tip`)."""
MOVED = [f"GET /{REPO}.git/info/refs", f"POST /{REPO}.git/git-receive-pack"]
"""How a push creates or moves its branch (`gitsend.move`): GitHub counts neither request."""


def unwalked(lines: list[str]) -> list[str]:
    """A journal without the requests of the walk to the default branch (`push.boundaries`): the repository's answer
    and the compare from the default branch by its name, which every push asks once."""
    prefix = f"GET /repos/{REPO}/compare/"

    def walk(line: str) -> bool:
        if line == f"GET /repos/{REPO}":
            return True
        return line.startswith(prefix) and not ops_sha(line.removeprefix(prefix).split("...", 1)[0])

    return [line for line in lines if not walk(line)]


def ops_sha(text: str) -> bool:
    return len(text) in (40, 64) and all(c in "0123456789abcdef" for c in text)


def refs(github: GitHub) -> dict[str, str]:
    repo = github.double.world.repo("octo-org", "hello")
    assert repo is not None
    found: dict[str, str] = repo.refs
    return found


async def committed(r: R10, sid: str, branch: str, text: str, *, checkout: bool = True) -> str:
    if checkout:
        assert (await r.run(sid, "github.checkout", {"repo": REPO})).state == "succeeded"
    root = r.guest.work(sid) / "repos" / "octo-org" / "hello"
    (root / "README.md").write_text(text)
    op = await r.run(sid, "github.commit", {"repo": REPO, "branch": branch, "message": "M."})
    assert op.result is not None, op.answer
    sha: str = op.result["commit_sha"]
    return sha


def test_push_creates_then_fast_forwards_then_leaves_alone(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        first = await committed(r, sid, "work", "one\n")
        start = len(r.journal())
        created = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": first})
        assert created.state == "succeeded", created.answer
        valid = {"verified": True, "reason": "valid"}  # FIX-03: GitHub's verification of the commit brought
        assert created.result == {
            "branch": "work",
            "sha": first,
            "url": f"{PUBLIC}/{REPO}/tree/work",
            "commits": [{"sha": first, "verification": valid}],
            "before": None,  # the push created the branch (ADR-695 addendum of 2026-12-29)
            "boundaries": [],  # every commit besides the default branch is the task's own
        }
        assert SCHEMAS.errors("ops/github.push.result.json", created.result) == []
        # the repository's answer the checkout read is still fresh: the commit's writes are writes of content (#2272,
        # `quota.CONTENT_WRITES`), so no push of this test reads `GET /repos/{r}` again
        assert unwalked(r.journal()[start:]) == [
            TIP,
            *MOVED,
        ]
        assert refs(github)["refs/heads/work"] == first
        second = await committed(r, sid, "work", "two\n", checkout=False)
        start = len(r.journal())
        forward = await r.run(sid, "github.push", {"repo": REPO, "branch": "refs/heads/work", "commit_sha": second})
        assert forward.state == "succeeded", forward.answer
        assert unwalked(r.journal()[start:]) == [
            TIP,
            *MOVED,
            # no compare and no read of the commit: GitHub named its parent and its verification when the daemon
            # made it (`push._made`, ADR-370 addendum of 2026-12-26)
        ]
        assert forward.result is not None
        assert forward.result["commits"] == [{"sha": second, "verification": valid}]
        assert forward.result["before"] == first  # the head the fast-forward moved the branch from
        assert refs(github)["refs/heads/work"] == second
        third = await committed(r, sid, "work", "three\n", checkout=False)
        refs(github)["refs/heads/side"] = third  # so the next commit's parent is `third`, which no push read yet
        fourth = await committed(r, sid, "side", "four\n", checkout=False)
        start = len(r.journal())
        two = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": fourth})
        assert two.state == "succeeded", two.answer
        assert two.result is not None
        assert two.result["commits"] == [
            {"sha": fourth, "verification": valid},
            {"sha": third, "verification": valid},
        ]
        # two brought commits of this daemon: no compare and no read of a commit
        assert unwalked(r.journal()[start:]) == [TIP, *MOVED]
        second = fourth
        start = len(r.journal())
        same = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": second})
        assert same.state == "succeeded"
        assert same.result is not None
        assert same.result["before"] == second  # at the commit already: it names no head before
        assert unwalked(r.journal()[start:]) == [TIP]
        start = len(r.journal())
        back = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": first})
        assert (back.state, back.error_code) == ("failed", "non_fast_forward")
        assert rest(r.journal()[start:]) == []  # whether the one contains the other is told by the commits themselves
        assert refs(github)["refs/heads/work"] == second

    run10(store_dsn, github, tmp_path, body)


def test_push_of_a_diverged_commit_and_of_a_foreign_commit(store_dsn: str, start_github: Any, tmp_path: Path) -> None:
    github = start_github(world=world())

    async def body(r: R10) -> None:
        sid = await r.session()
        topic = refs(github)["refs/heads/topic"]
        mine = await committed(r, sid, "feature-x", "mine\n")  # parent: main (branch missing, from the checkout)
        diverged = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": mine})
        assert (diverged.state, diverged.error_code, diverged.retryable) == ("failed", "non_fast_forward", False)
        foreign = await r.run(sid, "github.push", {"repo": REPO, "branch": "feature", "commit_sha": topic})
        assert refused(foreign) == "not_found"
        protected = await r.run(sid, "github.push", {"repo": REPO, "branch": "main", "commit_sha": mine})
        assert refused(protected) == "branch_protected"

    run10(store_dsn, github, tmp_path, body)


def mocked(
    store_dsn: str,
    tmp_path: Path,
    handle: Any,
    expect: tuple[str, str | None],
    *,
    html_url: str = PUBLIC + "/o/r",
    results: list[Any] | None = None,
) -> None:
    """A push of a commit recorded as created by this task, against `handle` (None: a repository answer); the
    operation's result is appended to `results`."""
    sha = "c" * 40

    def route(request: httpx.Request) -> httpx.Response:
        answer: httpx.Response | None = handle(request)
        if answer is not None:
            return answer
        return httpx.Response(200, json={"html_url": html_url})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(route))
        sid = await r.session()
        op_id = await r.ok.request(sid, "github.commit", {"repo": REPO, "branch": "work", "message": "M."})
        async with r.ok.env.pool.connection() as conn:
            await conn.execute(
                "UPDATE runner.operation SET state = 'succeeded', result = jsonb_build_object('commit_sha', %s::text)"
                " WHERE id = %s",
                (sha, op_id),
            )
        op = await r.run(sid, "github.push", {"repo": REPO, "branch": "work", "commit_sha": sha})
        assert (op.state, op.error_code) == expect, op.answer
        if results is not None:
            results.append(op.result)

    run10(store_dsn, MockDouble(), tmp_path, body)


VALID = {"verified": True, "reason": "valid"}
READ = {"verified": False, "reason": "bad_email"}
"""The verification the mock answers to a read of the commit itself, so a result shows where it came from."""
LISTED = {"sha": "c" * 40, "commit": {"verification": VALID}, "parents": [{"sha": "b" * 40}]}


@pytest.mark.parametrize(
    ("commits", "reads", "verification"),
    [
        # the commit as GitHub's compare lists it: taken from there, no read of it
        ([LISTED], 0, VALID),
        # entries of another form are left out and the commit is read as before
        ([{**LISTED, "sha": "C" * 40}], 1, READ),
        ([{**LISTED, "commit": {}}], 1, READ),
        ([{**LISTED, "parents": None}], 1, READ),
        (["c" * 40], 1, READ),
        (None, 1, READ),
    ],
)
def test_the_verification_of_a_brought_commit_comes_from_the_compare(
    store_dsn: str, tmp_path: Path, commits: Any, reads: int, verification: dict[str, Any]
) -> None:
    read: list[str] = []
    results: list[Any] = []

    def handle(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/git/ref/heads/work"):
            return ref_answer("b" * 40)
        if "/compare/" in request.url.path:
            answer: dict[str, Any] = {"status": "ahead"}
            return httpx.Response(200, json=answer if commits is None else {**answer, "commits": commits})
        if request.method == "PATCH":
            return httpx.Response(200, json={"object": {"sha": "c" * 40}})
        if "/commits/" in request.url.path:
            read.append(request.url.path)
            return httpx.Response(200, json={**LISTED, "commit": {"verification": READ}})
        return None

    mocked(store_dsn, tmp_path, handle, ("succeeded", None), results=results)
    assert len(read) == reads
    assert results[0]["commits"] == [{"sha": "c" * 40, "verification": verification}]


def ref_answer(sha: str) -> httpx.Response:
    return httpx.Response(200, json={"object": {"sha": sha}})


@pytest.mark.parametrize("winner", ["c" * 40, "e" * 40])
def test_a_lost_race_on_create_is_settled_by_reading_the_ref(store_dsn: str, tmp_path: Path, winner: str) -> None:
    reads: list[int] = []

    def handle(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/git/ref/heads/work"):
            reads.append(1)
            return httpx.Response(404, json={}) if len(reads) == 1 else ref_answer(winner)
        if request.method == "POST":
            return httpx.Response(422, json={"message": "Reference already exists"})
        return None

    expect = ("succeeded", None) if winner == "c" * 40 else ("failed", "non_fast_forward")
    mocked(store_dsn, tmp_path, handle, expect)


def test_a_lost_race_on_update_and_other_refusals(store_dsn: str, tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/git/ref/heads/work"):
            return ref_answer("b" * 40)
        if "/compare/" in request.url.path:
            return httpx.Response(200, json={"status": "ahead"})
        if request.method == "PATCH":
            return httpx.Response(422, json={"message": "Update is not a fast forward"})
        return None

    mocked(store_dsn, tmp_path, handle, ("failed", "non_fast_forward"))


def test_the_rule_of_a_branch_is_no_lost_race(store_dsn: str, tmp_path: Path) -> None:
    """GitHub refuses the move by a rule while the branch stays where it was: its refusal is the answer, not
    `non_fast_forward`, which would send the session into a rebase that changes nothing."""

    def handle(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/git/ref/heads/work"):
            return ref_answer("b" * 40)
        if "/compare/" in request.url.path:
            return httpx.Response(200, json={"status": "ahead"})
        if request.method == "PATCH":
            return httpx.Response(422, json={"message": "Repository rule violations found"})
        return None

    mocked(store_dsn, tmp_path, handle, ("failed", "upstream_error"))


@pytest.mark.parametrize(
    ("compare", "expect"),
    [
        (httpx.Response(200, json={"status": "identical"}), ("succeeded", None)),
        (httpx.Response(200, json={"status": "behind"}), ("failed", "non_fast_forward")),
        (httpx.Response(404, json={"message": "No common ancestor"}), ("failed", "non_fast_forward")),
        (httpx.Response(200, json={"status": "weird"}), ("failed", "upstream_error")),
        (httpx.Response(403, json={"message": "Forbidden"}), ("failed", "upstream_error")),
    ],
)
def test_compare_answers(
    store_dsn: str, tmp_path: Path, compare: httpx.Response, expect: tuple[str, str | None]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/git/ref/heads/work"):
            return ref_answer("b" * 40)
        if "/compare/" in request.url.path:
            return compare
        return None

    mocked(store_dsn, tmp_path, handle, expect)


def test_refusals_of_the_ref_read_and_of_the_write(store_dsn: str, tmp_path: Path) -> None:
    def broken_ref(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/git/ref/heads/work"):
            return httpx.Response(403, json={"message": "Forbidden"})
        return None

    mocked(store_dsn, tmp_path, broken_ref, ("failed", "upstream_error"))

    def broken_write(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/git/ref/heads/work"):
            return httpx.Response(404, json={})
        if request.method == "POST":
            return httpx.Response(403, json={"message": "Resource not accessible by integration"})
        return None

    # the token lacks the right to write: the push ends with the one next step (KOR-65)
    mocked(store_dsn, tmp_path, broken_write, ("failed", "repo_not_accessible"))


def test_a_repository_answer_without_an_https_url_refuses_the_push(store_dsn: str, tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response | None:
        return None

    mocked(store_dsn, tmp_path, handle, ("failed", "upstream_error"), html_url="http://plain")


class _Answer:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Graph:
    """GitHub's repository and compare answers for `push.boundaries`: `ahead` the commits of the compare from the
    default branch, by SHA with their parents."""

    def __init__(self, ahead: dict[str, list[str]]) -> None:
        self.ahead = ahead
        self.asked: list[str] = []

    async def request(self, method: str, path: str) -> _Answer:
        self.asked.append(path)
        if "/compare/" not in path:
            return _Answer({"default_branch": "develop"})
        commits = [{"sha": sha, "parents": [{"sha": p} for p in parents]} for sha, parents in self.ahead.items()]
        return _Answer({"total_commits": len(commits), "commits": commits})


H, C, M, F, X, B = (letter * 40 for letter in "1234ab")
"""The owner's head, a member's commit, the owner's merge commit, a foreign commit, an own commit, a base commit."""


@pytest.mark.parametrize(
    ("case", "ahead", "mine", "found"),
    [
        ("own commits only", {H: [X], X: [B]}, {H, X}, []),
        ("forced back onto a member's commit", {H: [C], C: [B]}, {H}, [C]),
        ("from another person's branch", {H: [X], X: [C], C: [B]}, {H, X}, [C]),
        ("a merge of the base by the task", {M: [X, B], X: [B]}, {M, X}, []),
        ("a foreign second parent", {M: [X, F], X: [B], F: [B]}, {M, X}, [F]),
        ("the head itself is foreign", {F: [B]}, set(), None),
        ("in the default branch", {}, set(), []),
    ],
)
def test_the_boundaries_of_a_head_are_the_commits_where_the_tasks_own_end(
    case: str, ahead: dict[str, list[str]], mine: set[str], found: list[str] | None
) -> None:
    """Review 1 of #4172 at 526a4942: the proof of a head is about its content; every parent is walked from the head to
    the default branch, the task's own commits are passed over, and what remains is named."""
    head = next(iter(ahead), H)
    graph = _Graph(ahead)
    assert asyncio.run(push.boundaries(graph, REPO, head, mine)) == found, case  # type: ignore[arg-type]
    assert graph.asked[-1] == f"/repos/{REPO}/compare/develop...{head}"


def test_a_head_the_task_did_not_make_names_no_boundaries() -> None:
    """Review 1 of #4172 at 8cfe05ae: a session pushes its task's commit made on another device while the hub's list of
    the task's commits cannot be read, so the head is missing from `mine`; it named itself as its boundary, and the
    hub's proof rested on the head's own row. Now it names none: the head has no proof."""
    assert asyncio.run(push.boundaries(_Graph({H: [C], C: [B]}), REPO, H, set())) is None  # type: ignore[arg-type]


def test_too_many_boundaries_or_too_many_commits_name_none() -> None:
    many = {H: [f"{n}" * 40 for n in "56789"], **{f"{n}" * 40: [B] for n in "56789"}}
    assert asyncio.run(push.boundaries(_Graph(many), REPO, H, {H})) is None  # type: ignore[arg-type]

    class Long(_Graph):
        async def request(self, method: str, path: str) -> _Answer:
            answer = await super().request(method, path)
            return _Answer({**answer.data, "total_commits": 251}) if "/compare/" in path else answer

    assert asyncio.run(push.boundaries(Long({H: [B]}), REPO, H, {H})) is None  # type: ignore[arg-type]


def test_the_area_registers_executors_and_prechecks_of_part_two() -> None:
    for op_type, module in (("github.checkout", checkout), ("github.commit", commit), ("github.push", push)):
        assert EXECUTORS[op_type] is module.execute
    for op_type, check in (
        ("github.checkout", checkout.check),
        ("github.commit", commit.check),
        ("github.push", merge.guarded_push),  # the push pre-check behind the guard of the merge rules (KOR-51)
    ):
        assert PRECHECKS[op_type].__wrapped__ is check  # type: ignore[attr-defined]
