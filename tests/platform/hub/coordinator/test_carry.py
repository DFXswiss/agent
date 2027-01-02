"""U-HUB-coordinator carry-over: the hub's judgement whether Review 1 and Review 2 of an older head carry over to a new
head with the same own diff (ADR-1468; `agent_hub.coordinator.carry`), the machine's use of it through the sweep, and
the merge obligations that count it (`agent_hub.tasks.obligations`) - against a real PostgreSQL, GitHub as the double
of `tests.platform.hub.pulls.test_github_app`."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull, Repo
from agent_hub import github_access
from agent_hub.agents import review2_fallback
from agent_hub.automerge import hubfacts, review_columns
from agent_hub.automerge.rules import policy
from agent_hub.coordinator import basehold, carry, machine, scope, store, texts
from agent_hub.crypto.ids import uuid7
from agent_hub.features import COORDINATOR_REVIEW1_SCOPE, COORDINATOR_REVIEW_CARRY, RECORDS_DECIDE, Switches
from agent_hub.pulls import review_carry
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError
from agent_hub.records import store as records
from agent_hub.tasks import obligations
from tests.platform.fixtures.a38_review_comments import generate as reviews
from tests.platform.hub import installation
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _now,
    _on,
    _pull,
    _session,
    _set,
    _state,
    _sweep,
    comments_decide,
)
from tests.platform.hub.ghmirror import support as mirrored
from tests.platform.hub.installation import ORG_B
from tests.platform.hub.measured import measured
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.test_github_app import NOW, Clock, GitHub
from tests.platform.hub.quiet import quiet

OLD = "b" * 40
JUDGED = (REPO, NUMBER, HEAD)
"""The pull request and the head a judgement is kept for (`carry.keep`)."""
TREE, OTHER_TREE = "1" * 40, "2" * 40
MB, MOVED = "3" * 40, "4" * 40
"""The merge base of the older head with the base branch, and a later one after a merge of the moved base."""
CUT = '<https://api.github.test/x?page=2>; rel="next"'
ON = Switches("local", frozenset({COORDINATOR_REVIEW_CARRY}))
BOTH = Switches("local", frozenset({COORDINATOR_REVIEW_CARRY, RECORDS_DECIDE}))
"""The switch of the carry-over is on and the review records decide."""
SCOPE_ON = Switches("local", frozenset({COORDINATOR_REVIEW1_SCOPE}))
__all__ = ["comments_decide"]  # the fixture of the hub whose comments decide
BASE = "develop"
PREFIX = f"/repos/{REPO}"


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def github() -> GitHub:
    found = GitHub()
    found.token()
    return found


@pytest.fixture
def app(key: rsa.RSAPrivateKey, github: GitHub) -> GitHubApp:
    credentials = AppCredentials(app_id=42, installation_id=77, key=key)
    return GitHubApp(credentials, transport=github.transport(), clock=Clock(), api_url="https://api.github.test")


@pytest.fixture(autouse=True)
def fresh_pass() -> None:
    """Every test starts with a process that has judged nothing yet (`carry._last`, `carry._after`)."""
    carry._last[0] = None
    carry._after[0] = store.FIRST


def ok(data: Any, *, link: str | None = None) -> httpx.Response:
    headers = {"x-ratelimit-remaining": "4000", "x-ratelimit-reset": str(int(NOW) + 3600)}
    if link is not None:
        headers["link"] = link
    return httpx.Response(200, json=data, headers=headers)


def commit(github: GitHub, sha: str, tree: str | None) -> None:
    github.queue(f"{PREFIX}/git/commits/{sha}", ok({"sha": sha, "tree": None if tree is None else {"sha": tree}}))


def patch(*lines: str, start: int = 1) -> str:
    """A hunk of GitHub's `patch` that adds `lines` at line `start`."""
    return "\n".join((f"@@ -{start},0 +{start},{len(lines)} @@ def context()", *(f"+{line}" for line in lines)))


def compared(github: GitHub, sha: str, files: Any, *, merge_base: str | None = MB, link: str | None = None) -> None:
    """GitHub's comparison of the base branch with the head `sha`: its merge base and the files of the own diff."""
    data = {"status": "ahead", "merge_base_commit": None if merge_base is None else {"sha": merge_base}, "files": files}
    github.queue(f"{PREFIX}/compare/{BASE}...{sha}", ok(data, link=link))


def changed_file(text: str = patch("x = 1"), name: str = "src/a.py", **extra: Any) -> dict[str, Any]:
    return {"filename": name, "status": "modified", "changes": 1, "patch": text, **extra}


def second_comment(github: GitHub, comment: int, **change: Any) -> None:
    body = reviews.comment(reviews.payload(reviews.SECOND, **{"head": OLD, **change}))
    github.queue(f"{PREFIX}/issues/comments/{comment}", ok({"id": comment, "body": body}))


def due(*runs: int) -> carry.Due:
    found = tuple(carry.Candidate(run, 300 + run, OLD) for run in runs)
    return carry.Due(UUID(int=1), REPO, UUID(int=2), NUMBER, BASE, HEAD, found)


def judge(app: GitHubApp, item: carry.Due, at: datetime) -> list[machine.Carry] | None:
    return asyncio.run(carry.judge(app, item, at))


AT = datetime.fromtimestamp(NOW).astimezone()


# ------------------------------------------------------------------------------------------------- the patch-id


def test_the_patch_id_ignores_where_a_hunk_lies_but_not_whitespace() -> None:
    """`git patch-id --stable --verbatim` (module docstring, "The patch-id"): a base that moved the hunk changes
    nothing; another line, an indentation (it can change what code does), another status or another name does, the file
    order does not."""
    one = carry.patch_id([changed_file(patch("x = 1", "y = 2", start=3)), changed_file(name="src/b.py")])
    moved = carry.patch_id([changed_file(name="src/b.py"), changed_file(patch("x = 1", "y = 2", start=40))])
    assert one is not None
    assert one == moved
    assert len(one) == 64
    assert carry.patch_id([changed_file(patch("x = 1", "y = 3", start=3)), changed_file(name="src/b.py")]) != one
    outside = carry.patch_id([changed_file(patch("if ready:", "    run()", "cleanup()"))])
    inside = carry.patch_id([changed_file(patch("if ready:", "    run()", "    cleanup()"))])
    assert outside != inside
    assert carry.patch_id([changed_file(status="added")]) != carry.patch_id([changed_file()])
    renamed = {"filename": "src/c.py", "previous_filename": "src/a.py", "status": "renamed", "changes": 0}
    assert carry.patch_id([renamed]) is not None  # a rename without a change has no patch
    assert carry.patch_id([renamed]) != carry.patch_id([{**renamed, "previous_filename": "src/b.py"}])
    assert carry.patch_id([]) is not None


@pytest.mark.parametrize(
    "files",
    [
        None,
        {"files": []},
        [changed_file()] * carry.MAX_FILES,  # a list that may be cut
        ["src/a.py"],
        [{"status": "modified", "patch": "@@"}],  # no name
        [changed_file(status=None)],
        [changed_file(previous_filename=7)],
        [{"filename": "logo.png", "status": "modified", "changes": 0}],  # binary: no patch
        [{"filename": "big.py", "status": "renamed", "changes": 4}],  # a renamed file whose patch GitHub left out
    ],
)
def test_a_comparison_that_proves_nothing_has_no_patch_id(files: Any) -> None:
    assert carry.patch_id(files) is None


# ------------------------------------------------------------------------------------------------- the judgement


def test_the_same_tree_on_the_same_merge_base_carries_both_runs(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message-only change (or a commit without a change) keeps the tree and the merge base: both runs carry over
    with the evidence `tree`, also when the comparison is too long to prove a patch-id, and each address is read once
    for both runs."""
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: None)
    compared(github, HEAD, [changed_file()], link=CUT)
    compared(github, OLD, [changed_file()], link=CUT)
    commit(github, HEAD, TREE)
    commit(github, OLD, TREE)
    second_comment(github, 302)
    found = judge(app, due(1, 2), AT)
    assert found == [
        machine.Carry(1, "carried", OLD, 301, AT, "tree", TREE),
        machine.Carry(2, "carried", OLD, 302, AT, "tree", TREE),
    ]
    assert github.paths().count(f"{PREFIX}/git/commits/{HEAD}") == 1
    assert github.paths().count(f"{PREFIX}/compare/{BASE}...{HEAD}") == 1


@pytest.mark.parametrize("link", [None, CUT], ids=["one page", "more commits"])
@pytest.mark.parametrize("before", [[], [changed_file()]], ids=["empty before", "taken back"])
def test_a_head_without_a_change_inherits_nothing(
    app: GitHubApp, github: GitHub, before: list[Any], link: str | None
) -> None:
    """#4190 and #4195: nothing of what was reviewed is left, also where the earlier head was empty as well and holds
    the same tree on the same merge base, and where the comparison has a next page: that one names further commits."""
    compared(github, HEAD, [], link=link)
    compared(github, OLD, before, link=link)
    commit(github, HEAD, TREE)
    commit(github, OLD, TREE)
    [found] = judge(app, due(1), AT) or []
    assert (found.outcome, found.evidence, found.value) == ("changed", "patch_id", None)


def test_the_same_tree_on_a_moved_merge_base_is_judged_by_its_own_diff(app: GitHubApp, github: GitHub) -> None:
    """A merge of the moved base whose conflict was resolved by keeping the own side keeps the tree, but the own diff
    now reverts the base's change: no carry by the tree, the patch-ids decide - here `changed`; a comparison that names
    no merge base proves nothing by the tree either."""
    compared(github, HEAD, [changed_file(patch("-b-base-fix", "+B-pr"))], merge_base=MOVED)
    compared(github, OLD, [changed_file(patch("-b", "+B-pr"))])
    commit(github, HEAD, TREE)
    commit(github, OLD, TREE)
    [found] = judge(app, due(1), AT) or []
    assert (found.outcome, found.evidence, found.value) == ("changed", "patch_id", None)
    compared(github, HEAD, [changed_file()], merge_base=None, link=CUT)
    compared(github, OLD, [changed_file()], merge_base=None)
    commit(github, HEAD, TREE)
    commit(github, OLD, TREE)
    [unproven] = judge(app, due(1), AT) or []
    assert unproven.outcome == "unproven"


def test_a_base_move_with_the_same_own_diff_carries_by_patch_id(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another tree, the same own diff against the base (its merge base moved): `carried` with the evidence
    `patch_id` for both runs, each comparison read once; the comparisons are read without the ETag cache, so no patch
    stays in the process (E-67)."""
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: None)
    commit(github, HEAD, TREE)
    commit(github, OLD, OTHER_TREE)
    compared(github, HEAD, [changed_file(patch("x = 1", start=9))], merge_base=MOVED)
    compared(github, OLD, [changed_file(patch("x = 1", start=2))])
    second_comment(github, 302)
    found = judge(app, due(1, 2), AT) or []
    assert [(item.run, item.outcome, item.evidence, item.value) for item in found] == [
        (run, "carried", "patch_id", carry.patch_id([changed_file()])) for run in (1, 2)
    ]
    assert github.paths().count(f"{PREFIX}/compare/{BASE}...{OLD}") == 1
    assert not [key for key in app.etags if "/compare/" in key[0]]
    assert "if-none-match" not in {name.lower() for request in github.requests for name in request.headers}


def test_another_own_diff_is_changed_and_an_unread_one_unproven(app: GitHubApp, github: GitHub) -> None:
    commit(github, HEAD, TREE)
    commit(github, OLD, OTHER_TREE)
    compared(github, HEAD, [changed_file(patch("x = 2"))])
    compared(github, OLD, [changed_file(patch("x = 1"))])
    [found] = judge(app, due(1), AT) or []
    assert (found.outcome, found.evidence, found.value) == ("changed", "patch_id", None)
    commit(github, HEAD, None)  # a commit without a tree proves nothing by its tree
    compared(github, HEAD, [changed_file()], link=CUT)  # may be cut
    github.queue(f"{PREFIX}/compare/{BASE}...{OLD}", ok([]))  # an answer out of form names nothing
    [unproven] = judge(app, due(1), AT) or []
    assert (unproven.outcome, unproven.evidence, unproven.value) == ("unproven", None, None)


@pytest.mark.parametrize(
    ("change", "model"),
    [
        ({"defects": 1, "blocks_merge": False}, None),  # a defect that does not block is no clean Review 2
        ({"head": HEAD}, None),  # the block names another head
        ({"defects": True}, None),
        ({"head": None}, None),
        ({}, "another-model"),  # not the model the policy names for the base
    ],
)
def test_review_2_carries_only_a_clean_record_of_the_older_head_with_the_policy_s_model(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], model: str | None
) -> None:
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: model)
    second_comment(github, 302, **change)
    [found] = judge(app, due(2), AT) or []
    assert found.outcome == "unproven"


def test_review_2_of_the_policy_s_model_and_a_comment_that_is_no_record(
    app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: reviews.NUMBER)
    second_comment(github, 302)
    compared(github, HEAD, [changed_file()])
    compared(github, OLD, [changed_file()])
    commit(github, HEAD, TREE)
    commit(github, OLD, TREE)
    [found] = judge(app, due(2), AT) or []
    assert found.outcome == "carried"
    for body in ("Looks fine.", None):
        github.queue(f"{PREFIX}/issues/comments/302", ok({"id": 302, "body": body}))
        app.etags.clear()
        [plain] = judge(app, due(2), AT) or []
        assert plain.outcome == "unproven"
    github.queue(f"{PREFIX}/issues/comments/302", ok([]))
    app.etags.clear()
    [shapeless] = judge(app, due(2), AT) or []
    assert shapeless.outcome == "unproven"


Case = tuple[str | None, str | None, str | None, bool, bool]
"""The model the record's lanes name, the policy's model, the fallback, whether the task fell back, and whether the
record counts."""


@pytest.mark.parametrize(
    "case",
    [
        ("model-a", "model-a", None, False, True),
        ("model-b", None, None, False, True),  # no model named for the base: every record counts
        ("model-b", "model-a", None, False, False),
        (None, "model-a", None, False, False),  # lanes of several models
        ("model-f", "model-a", "model-f", True, True),  # the task fell back to the base's model
        ("model-f", "model-a", "model-f", False, False),
    ],
)
def test_a_review_2_record_counts_by_the_model_its_lanes_name(monkeypatch: pytest.MonkeyPatch, case: Case) -> None:
    """docs/platform/pull-request-records.md, "With the record deciding": a Review 2 record counts by the model its
    lanes name (the review row's `model`) against the policy's model and the fallback (`store.reviewed_of`)."""
    named, policy_model, fallback, fell_back, counts = case
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: policy_model)
    monkeypatch.setattr(carry, "_fallback", lambda _repo, _base: fallback)
    assert carry.record_counts(REPO, BASE, named, lambda: fell_back) is counts


def test_the_model_comes_from_the_approval_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    assert carry._model(REPO, BASE) == policy.load().review2_model(REPO, BASE)

    def broken() -> Any:
        raise policy.PolicyInvalid("out of form")

    monkeypatch.setattr(policy, "load", broken)
    assert carry._model(REPO, BASE) is None


def test_a_failed_read_ends_holds_or_proves_nothing(app: GitHubApp, github: GitHub) -> None:
    """A read the budget holds ends the pass (raised); a transient failure records nothing (None); any other failure
    leaves every run `unproven`."""
    compare = f"{PREFIX}/compare/{BASE}...{HEAD}"
    github.queue(compare, httpx.Response(429, headers={"retry-after": "30"}))
    with pytest.raises(GitHubAppError) as held:
        judge(app, due(1, 2), AT)
    assert held.value.code == "rate_limited"
    app.guard.hold_until = None
    github.queue(compare, httpx.Response(502))
    assert judge(app, due(1, 2), AT) is None
    github.queue(compare, httpx.Response(404, json={"message": "Not Found"}))
    found = judge(app, due(1, 2), AT) or []
    assert [(item.run, item.outcome, item.comment_id) for item in found] == [(1, "unproven", 301), (2, "unproven", 302)]


def changed_though_a_commit_fails(monkeypatch: pytest.MonkeyPatch, module: Any, items: list[Any], on: Switches) -> int:
    """What a pass of `module` (the carry-over or the scope) over `items` counts as changed when each is kept, but the
    commit of the first one fails."""
    failed = psycopg.errors.SerializationFailure("invented")
    commits: list[Exception | None] = [None, failed, *(None for _ in items[1:])]  # the read of the due tasks first

    @contextmanager
    def transaction(_pool: Any) -> Iterator[None]:
        yield
        failure = commits.pop(0)
        if failure is not None:
            raise failure

    async def judged(*_args: Any) -> Any:
        return object()

    monkeypatch.setattr(module, "transaction", transaction)
    monkeypatch.setattr(module, "due", lambda *_args: (items, store.FIRST))
    monkeypatch.setattr(module, "judge", judged)
    monkeypatch.setattr(module, "keep", lambda *_args: True)
    now = datetime.fromtimestamp(NOW).astimezone()
    context = SimpleNamespace(pool=None, clock=lambda: now, config=SimpleNamespace(features=on))
    changed: int = asyncio.run(module.judge_due(context, None))
    assert commits == []  # every item had its transaction
    return changed


def test_a_judgement_whose_commit_fails_is_no_changed_task(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Red on the old state: the pass counted the task before the commit, so it reported two changed tasks."""
    assert changed_though_a_commit_fails(monkeypatch, carry, [due(1), due(2)], ON) == 1
    assert f"review carry task={UUID(int=1)} failed" in caplog.text


# ------------------------------------------------------------------------------------------------- on the hub


def _reviewed(
    ops: Ops,
    repo: str,
    run: int,
    result: str,
    *,
    comment: int,
    head: str,
    at: datetime,
    author: str,
    number: int = NUMBER,
) -> None:
    defects = {"no_defect": 0, "defects": 2}[result]
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        comment,
        run,
        head,
        result,
        defects,
        author,
        at,
        at,
    )


def _context(ops: Ops, now: datetime, switches: Switches = ON) -> Any:
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=SimpleNamespace(features=switches))


def _observed(ops: Ops) -> tuple[str, str, str, datetime]:
    """A task with the mode whose pull request is at `HEAD`, observed by the machine while the session works, with
    clean reviews of both runs on the older head `OLD` by the pull request's author."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "working")
    _sweep(ops, now)
    earlier = now - timedelta(hours=1)
    _reviewed(ops, repo, 1, "no_defect", comment=301, head=OLD, at=earlier, author="dev-one")
    _reviewed(ops, repo, 2, "no_defect", comment=302, head=OLD, at=earlier, author="dev-one")
    return task, session, repo, now


def test_the_candidates_are_the_author_s_newest_clean_reviews_of_another_head(ops: Ops) -> None:
    task, _session_id, repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        found = carry.candidates(connection, UUID(repo), NUMBER, HEAD, "dev-one")
    assert found == {1: carry.Candidate(1, 301, OLD), 2: carry.Candidate(2, 302, OLD)}
    _reviewed(ops, repo, 2, "defects", comment=303, head="d" * 40, at=now, author="dev-one")  # newer, with defects
    _reviewed(ops, repo, 1, "no_defect", comment=304, head="e" * 40, at=now, author="dev-three")  # not the author's
    with ops.hub.pool.connection() as connection:
        found = carry.candidates(connection, UUID(repo), NUMBER, HEAD, "dev-one")
        assert found == {1: carry.Candidate(1, 301, OLD)}
        assert carry.candidates(connection, UUID(repo), NUMBER, OLD, "dev-one") == {}  # its own head is no other
        [item], after = carry.due(connection)
        assert after == store.FIRST  # fewer than a pass's tasks: the next pass starts at the first
    assert (str(item.task_id), item.repo, item.base, item.head, item.runs) == (
        task,
        REPO,
        "develop",
        HEAD,
        (carry.Candidate(1, 301, OLD),),
    )
    _reviewed(ops, repo, 1, "no_defect", comment=305, head=HEAD, at=now, author="dev-four")  # a comment of the head
    with ops.hub.pool.connection() as connection:
        assert carry.due(connection) == ([], store.FIRST)  # its own review wins: nothing to judge
        # a pass that looked at as many tasks as it takes goes on after the last one, also when none was due, so the
        # tasks behind tasks with nothing to judge are judged too
        assert carry.due(connection, 1) == ([], UUID(task))


def test_a_repository_read_only_for_the_overview_carries_nothing(ops: Ops) -> None:
    """The carry-over judges only a pull request of a coordinated repository (ADR-1516 section 2)."""
    _task, _session_id, repo, _now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        assert len(carry.due(connection)[0]) == 1
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    with ops.hub.pool.connection() as connection:
        assert carry.due(connection) == ([], store.FIRST)


def test_a_newer_pull_request_handed_back_leaves_the_driven_one_to_the_carry_and_the_scope(ops: Ops) -> None:
    """Review 2 of #2144 at 4c2e688 (R2-3): the task's newest own pull request is handed back (ADR-1417 addendum "The
    hand-back"), so the machine drives the older one (`store._PULLS`); the carry-over and the scope of a later Review 1
    pick the task's pull request as the machine does (`carry.TASK_PULL` with `store.UNHANDED`) and judge the driven
    one, never the handed-back one."""
    task, _session_id, repo, _now_at = _observed(ops)
    newer = NUMBER + 1
    _another(ops, task, repo, newer, "e" * 40)
    with ops.hub.pool.connection() as connection:
        assert carry.due(connection) == ([], store.FIRST)  # the newer one is the task's: the state's head is not its
    handed = machine.State(step=machine.HANDED_BACK, repo=REPO, number=newer).json(_now_at)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = driver_state || jsonb_build_object('others',"
        " jsonb_build_object(%s::text, %s::jsonb)) WHERE task_id = %s",
        store.hand_key(1, "t" * 42 + "A"),
        json.dumps(handed),
        task,
    )
    with ops.hub.pool.connection() as connection:
        [item], _after = carry.due(connection)
        assert (str(item.task_id), item.number, item.head) == (task, NUMBER, HEAD)
        [scoped], _after = scope.due(connection)
        assert (str(scoped.task_id), scoped.head) == (task, HEAD)


def test_a_task_never_reads_a_core_pull_request_of_another_organization(
    ops: Ops, app: GitHubApp, github: GitHub
) -> None:
    """ADR-1778: the carry-over and the scope of a later Review 1 see only the core pull requests of the task's own
    organization (`TASK_PULL`), and read only through that organization's own installation (`judge_due`): a task whose
    linked pull request belongs to another organization's repository is due on neither path, and a task of an
    organization that holds no installation on the hub is read for by no client - nothing is sent, nothing kept."""
    task, _session_id, repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        [item], _after = carry.due(connection)
        assert item.org_id == UUID(ops.desk.org)
        assert len(scope.due(connection)[0]) == 1
    # the hub's installation belongs to another organization: the task's organization gets nothing read
    installed = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=installation.config(ON, org=ORG_B))
    scoped = github_access.scope_of(installed)
    assert scoped is not None
    scoped.set_installed(frozenset({REPO.lower()}))
    with ops.hub.pool.connection() as connection:
        scoped.refresh(connection)
    assert asyncio.run(carry.judge_due(installed, app)) == 0
    scope._last[0], scope._after[0] = None, store.FIRST
    ons = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=installation.config(SCOPE_ON, org=ORG_B))
    assert asyncio.run(scope.judge_due(ons, app)) == 0
    assert github.paths() == []
    assert not _state(ops, task).carry
    assert _state(ops, task).scope is None
    # the pull request's repository belongs to another organization: the task does not see it at all
    ops.desk.execute("UPDATE hub.core_repo SET org_id = %s WHERE id = %s", ORG_B, repo)
    with ops.hub.pool.connection() as connection:
        assert carry.due(connection) == ([], store.FIRST)
        assert scope.due(connection) == ([], store.FIRST)


@pytest.mark.usefixtures("comments_decide")
def test_a_pass_judges_keeps_and_the_machine_counts_the_carry(
    ops: Ops, app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch on: the head waits for the judgement, the pass keeps it in the driver state, and the machine gives
    no review job for the carried runs; the head's light checks ran, so the closing job names both carried records.
    The comments decide, in the reader's pass (`ON`) and in the hub's sweep (`comments_decide`): `records_decide`
    is off in both."""
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: None)
    task, session, repo, now = _observed(ops)
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 0  # an older clean review could carry over: the head waits for the judgement
    assert _state(ops, task).step == "observe"
    compared(github, HEAD, [changed_file()])
    compared(github, OLD, [changed_file()])
    commit(github, HEAD, TREE)
    commit(github, OLD, TREE)
    second_comment(github, 302)
    assert asyncio.run(carry.judge_due(_context(ops, now), app)) == 1
    judged = _state(ops, task).carry
    assert [(item.run, item.outcome, item.evidence, item.value) for item in judged] == [
        (1, "carried", "tree", TREE),
        (2, "carried", "tree", TREE),
    ]
    assert asyncio.run(carry.judge_due(_context(ops, now + timedelta(minutes=5)), app)) == 0  # nothing due any more
    _checks(ops, repo, "success", built=now + timedelta(minutes=1))
    assert _sweep(ops, now + timedelta(minutes=1)) == 1
    closing = _state(ops, task).order
    assert closing is not None
    assert (closing.kind, closing.comments, closing.carried) == ("closing", (301, 302), (OLD, OLD))
    with ops.hub.pool.connection() as connection:
        assert carry.carried_runs(connection, UUID(repo), NUMBER) == frozenset({1, 2})


def test_a_pass_waits_holds_back_and_takes_every_task_in_turn(
    ops: Ops, app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, _session_id, _repo, now = _observed(ops)
    assert asyncio.run(carry.judge_due(_context(ops, now, Switches("local")), app)) == 0  # the switch off
    assert carry._last[0] is None
    compare = f"{PREFIX}/compare/{BASE}...{HEAD}"
    github.queue(compare, httpx.Response(502))
    assert asyncio.run(carry.judge_due(_context(ops, now), app)) == 0  # transient: nothing kept
    assert asyncio.run(carry.judge_due(_context(ops, now + timedelta(seconds=10)), app)) == 0  # within the pass time
    assert _state(ops, task).carry == ()
    monkeypatch.setattr(carry, "PER_PASS", 1)
    github.queue(compare, httpx.Response(404, json={"message": "Not Found"}))
    assert asyncio.run(carry.judge_due(_context(ops, now + timedelta(minutes=1)), app)) == 1
    assert carry._after[0] == UUID(task)  # a full pass: the next one goes on after it
    assert [item.outcome for item in _state(ops, task).carry] == ["unproven", "unproven"]
    assert asyncio.run(carry.judge_due(_context(ops, now + timedelta(minutes=2)), app)) == 0
    assert carry._after[0] == store.FIRST


def test_a_judgement_is_kept_only_at_its_head_and_once_per_run(ops: Ops) -> None:
    task, _session_id, _repo, now = _observed(ops)
    first = machine.Carry(1, "changed", OLD, 301, store.in_ms(now), "patch_id")
    # the state of another open pull request of the task (ADR-1417 addendum "Every open pull request")
    older = {"invented-org/invented-older#7": {"step": "checks", "rounds": 3}}
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = driver_state || jsonb_build_object('others', %s::jsonb)"
        " WHERE task_id = %s",
        json.dumps(older),
        task,
    )
    with ops.hub.pool.connection() as connection, connection.transaction():
        # the state is at another head, of another repository and of another pull request
        for other in ((REPO, NUMBER, "f" * 40), ("invented-org/other", NUMBER, HEAD), (REPO, NUMBER + 1, HEAD)):
            assert not carry.keep(connection, UUID(task), other, [first], now)
        assert not carry.keep(connection, UUID(str(uuid7())), JUDGED, [first], now)  # no such task
        assert carry.keep(connection, UUID(task), JUDGED, [first], now)
        assert not carry.keep(connection, UUID(task), JUDGED, [replace_outcome(first)], now)  # judged before
    assert _state(ops, task).carry == (first,)
    [(value,)] = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)
    assert value[store.OTHERS] == older  # Review 1 of #1958: the other pull requests' states stay


@pytest.mark.usefixtures("comments_decide")
def test_a_judgement_is_never_kept_for_another_pull_request_at_the_same_head(ops: Ops) -> None:
    """Review 2 of #4703: the hub compares pull request A while a second one, B, opened from the same commit becomes
    the task's. A's judgement stands for A's base and reviews, so B keeps none of it and is judged for itself; before
    B has the state, neither is due."""
    task, _session_id, repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        [item], _after = carry.due(connection)
    assert (item.number, item.head) == (NUMBER, HEAD)
    newer = NUMBER + 1
    _another(ops, task, repo, newer, HEAD)
    _reviewed(ops, repo, 1, "no_defect", comment=311, head="e" * 40, at=now, author="dev-one", number=newer)
    with ops.hub.pool.connection() as connection:
        assert carry.due(connection) == ([], store.FIRST)  # the state is still A's
    _sweep(ops, now)
    assert (_state(ops, task).number, _state(ops, task).head) == (newer, HEAD)
    judged = machine.Carry(1, "carried", OLD, 301, store.in_ms(now), "tree", TREE)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not carry.keep(connection, item.task_id, (item.repo, item.number, item.head), [judged], now)
    assert _state(ops, task).carry == ()
    with ops.hub.pool.connection() as connection:
        [own], _after = carry.due(connection)
        assert (own.number, own.runs) == (newer, (carry.Candidate(1, 311, "e" * 40),))
        assert carry.carried_runs(connection, UUID(repo), newer) == frozenset()


@pytest.mark.usefixtures("comments_decide")
def test_after_the_way_back_to_the_comments_a_head_is_judged_beside_the_records_judgements(
    ops: Ops, app: GitHubApp, github: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4703: two judgements that name review records count for nothing once the comments decide again
    (`machine.State.judged`), so they take no place: both runs are due, their judgements by the comments are kept
    beside the old ones, which stay (E-66), and then nothing is due any more."""
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: None)
    task, _session_id, _repo, now = _observed(ops)
    old = [
        machine.Carry(run, "carried", OLD, None, store.in_ms(now), "tree", OTHER_TREE, str(uuid7())) for run in (1, 2)
    ]
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert carry.keep(connection, UUID(task), JUDGED, old, now)
        assert not carry.keep(connection, UUID(task), JUDGED, old, now)  # one per run and source
        [item], _after = carry.due(connection)
    assert item.runs == (carry.Candidate(1, 301, OLD), carry.Candidate(2, 302, OLD))
    compared(github, HEAD, [changed_file()])
    compared(github, OLD, [changed_file()])
    commit(github, HEAD, TREE)
    commit(github, OLD, TREE)
    second_comment(github, 302)
    assert asyncio.run(carry.judge_due(_context(ops, now), app)) == 1
    state = _state(ops, task)
    assert state.carry[:2] == tuple(old)
    new = [state.judged(run, False) for run in (1, 2)]
    assert state.carry[2:] == tuple(new)
    assert [(found.comment_id, found.value) for found in new if found is not None] == [(301, TREE), (302, TREE)]
    with ops.hub.pool.connection() as connection:
        assert carry.due(connection) == ([], store.FIRST)


def _record(
    ops: Ops, ids: tuple[str, str, str], run: int, head: str, *, blockers: int, at: datetime, row: bool = True
) -> str:
    """A review record of `head` (its task and session of `ids`, with the repository) with its review row, as
    `agent_hub.records.store.decide_review` writes it while `records_decide` is on; the record's ID. As there, the
    review row names the model only for Review 2 and marks it read (constraints `core_review_model`,
    `core_review_model_read` of `20261221172108_core_review_model`). Without `row`, the record alone, as one stored
    while the switch was off."""
    task, session, repo = ids
    record = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, %s, 1,"
        " ARRAY['model-a', 'model-a'], %s, 0, 0)",
        record,
        ops.desk.org,
        ops.desk.wg,
        repo,
        NUMBER,
        head,
        session,
        task,
        at,
        run,
        blockers,
    )
    if not row:
        return record
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, model,"
        " model_read, author, at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, 'dev-one', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        record,
        run,
        head,
        "defects" if blockers else "no_defect",
        blockers,
        "model-a" if run == 2 else None,
        at,
        at,
    )
    return record


def _records_carried(ops: Ops, repo: str, now: datetime, judged: review_carry.Judged) -> list[int]:
    """The reader's comparison of the head with the head of the clean records (`review_carry`, ADR-2930), answered
    `judged`; the runs whose record it carried over."""
    ops.desk.execute("UPDATE hub.core_repo SET default_branch = 'develop' WHERE id = %s", repo)
    with ops.hub.pool.connection() as connection, connection.transaction():
        due_runs = review_carry.due(connection, [UUID(repo)])
        assert [found.run for found in due_runs] == [1, 2]
        return [found.run for found in due_runs if review_carry.keep(connection, found, judged, switches=BOTH, now=now)]


@pytest.mark.parametrize("named", ["comment", "record"])
def test_a_head_only_the_coordinator_s_carry_accepts_gets_its_review_1_while_the_records_decide(
    ops: Ops, app: GitHubApp, github: GitHub, named: str
) -> None:
    """G21 of the investigation of the mode, ADR-1468 as amended on 2026-12-31: the head keeps the same own diff but
    `review_carry` carries no record to it. The coordinator's carry reads nothing and keeps nothing then, and a
    judgement kept before counts for no open head: once the facts of the head and of the reviewed one are there, the
    first pass orders Review 1, although no light check runs - the 15 minutes of `LIGHT_WAIT` are gone. The merge
    obligation keeps counting the kept judgement. Red on the old code: the machine counted the judgements that name a
    record, gave no review job, and waited for light checks nothing starts."""
    task, session, repo, now = _observed(ops)
    reviewed = {run: _record(ops, (task, session, repo), run, OLD, blockers=0, at=now) for run in (1, 2)}
    assert asyncio.run(carry.judge_due(_context(ops, now, BOTH), app)) == 0
    assert github.paths() == []
    assert _state(ops, task).carry == ()
    kept = [
        machine.Carry(run, "carried", OLD, 300 + run, store.in_ms(now), "tree", TREE)
        if named == "comment"
        else machine.Carry(run, "carried", OLD, None, store.in_ms(now), "tree", TREE, reviewed[run])
        for run in (1, 2)
    ]
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert carry.keep(connection, UUID(task), JUDGED, kept, now)
    assert _records_carried(ops, repo, now, review_carry.Judged(reason="own_commit")) == []
    _proved(ops, repo, now)
    _checks(ops, repo, "pending", built=now, light_missing=True, more={"changes_requested": False})
    assert not _waits(ops, task, now)
    _session(ops, session, "idle")
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head, order.records) == ("review_1", HEAD, True)
    assert _state(ops, task).carry == tuple(kept)  # nothing is deleted (E-66)
    with ops.hub.pool.connection() as connection:
        assert carry.carried_runs(connection, UUID(repo), NUMBER) == frozenset({1, 2})


def test_a_carried_record_counts_for_the_machine_and_the_merge_obligation_without_a_judgement(ops: Ops) -> None:
    """The carry of a review record (ADR-2930): the carried records are the head's reviews for the machine,
    and the merged head owes nothing, with no judgement of the coordinator's carry in the driver state."""
    task, session, repo, now = _observed(ops)
    for run in (1, 2):
        _record(ops, (task, session, repo), run, OLD, blockers=0, at=now)
    judged = review_carry.Judged("patch", None, MB, MOVED)
    assert _records_carried(ops, repo, now, judged) == [1, 2]
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), BOTH, now)
    assert found is not None
    assert (found[0].carry_on, found[0].carriable, found[0].comparing) == (False, frozenset(), frozenset())
    assert [review and review.carried_from for review in (found[0].review1, found[0].review2)] == [None, None]
    assert found[0].review1 is not None
    assert found[0].review2 is not None
    [columns] = ops.desk.rows(
        "SELECT review1_result, review1_on_head, review2_result, review2_on_head FROM hub.core_pull WHERE repo_id = %s",
        repo,
    )
    assert tuple(columns) == ("no_defect", True, "no_defect", True)  # what the obligation reads of the merged head
    _set(ops, repo, state="merged", merged_at=now - timedelta(minutes=1), read_at=now)
    assert _state(ops, task).carry == ()
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert obligations.observe_core(connection, (UUID(repo), NUMBER), now) is None


def _visual(ops: Ops, ids: tuple[str, str, str], result: str, at: datetime) -> str:
    """A visual review record of the head against the reviewed head `OLD` (ADR-1525), as `review.verdict` stores it; its
    ID."""
    task, session, repo = ids
    given = records.NewRecord(
        org=UUID(ops.desk.org),
        wg=UUID(ops.desk.wg),
        repo=UUID(repo),
        number=NUMBER,
        kind="visual_review",
        head=HEAD,
        session=UUID(session),
        task=UUID(task),
        at=at,
    )
    visual = records.Visual(OLD, result, 0 if result == "approved" else 1, 2, "e" * 64)
    with ops.hub.pool.connection() as connection, connection.transaction():
        return str(records.insert_visual(connection, given, visual).id)


def _counted(ops: Ops, task: str, now: datetime) -> list[tuple[str, datetime] | None]:
    """The result and the time of Review 1 and Review 2 as the coordinator reads them while the records decide."""
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), RECORDS_ON, now)
    assert found is not None
    return [None if each is None else (each.result, each.at) for each in (found[0].review1, found[0].review2)]


def test_an_approved_change_of_baselines_keeps_the_reviews_in_the_coordinator_until_it_is_withdrawn(ops: Ops) -> None:
    """Review 2 of #4703, ADR-1525: the coordinator reads the rule of the review columns
    (`review_columns.CARRIED_REVIEWS`). The approval keeps both reviews of the reviewed head, Review 1 once the light
    checks of the head have a run, for exactly the head the approval names; no review job is ordered. A later rejection
    withdraws both at once, also before the next build of the facts, and Review 1 is ordered."""
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    for run in (1, 2):
        _record(ops, ids, run, OLD, blockers=0, at=now - timedelta(minutes=9))
    approval = _visual(ops, ids, "approved", now)
    _checks(ops, repo, "pending", built=now)
    assert _counted(ops, task, now) == [None, None]  # the build proved no carry
    carried = {"visual_carried": [{"base": OLD, "record": approval}]}
    _checks(ops, repo, "pending", built=now, light_missing=True, more=carried)
    assert _counted(ops, task, now) == [None, ("no_defect", now)]  # nothing would start the light checks
    _checks(ops, repo, "pending", built=now, more=carried)
    assert _counted(ops, task, now) == [("no_defect", now), ("no_defect", now)]
    _set(ops, repo, head_sha="d" * 40)
    assert _counted(ops, task, now) == [None, None]  # a later head the approval does not name
    _set(ops, repo, head_sha=HEAD)
    _session(ops, session, "idle")
    _sweep(ops, now)
    assert (_state(ops, task).step, _state(ops, task).order) == ("checks", None)
    later = now + timedelta(minutes=1)
    _visual(ops, ids, "rejected", later)
    assert _counted(ops, task, later) == [None, None]
    _sweep(ops, later)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == ("review_1", HEAD)


@pytest.mark.parametrize("blockers", [0, 1])
def test_a_review_of_the_head_itself_counts_instead_of_the_carry_of_the_baselines(ops: Ops, blockers: int) -> None:
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    for run in (1, 2):
        _record(ops, ids, run, OLD, blockers=0, at=now - timedelta(minutes=9))
    approval = _visual(ops, ids, "approved", now)
    earlier = now - timedelta(minutes=1)
    _record(ops, ids, 1, HEAD, blockers=blockers, at=earlier)
    _record(ops, ids, 2, HEAD, blockers=1, at=earlier, row=False)  # a blocker without its review row holds as well
    _checks(ops, repo, "pending", built=now, more={"visual_carried": [{"base": OLD, "record": approval}]})
    assert _counted(ops, task, now) == [("defects" if blockers else "no_defect", earlier), None]


def _baselines(ops: Ops) -> tuple[tuple[str, str, str], datetime, dict[str, Any]]:
    """A head that changes only approved baselines after clean reviews of `OLD`: its task, session and repository, the
    time of the approval and the kept fact that names it."""
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    for run in (1, 2):
        _record(ops, ids, run, OLD, blockers=0, at=now - timedelta(minutes=9))
    return ids, now, {"visual_carried": [{"base": OLD, "record": _visual(ops, ids, "approved", now)}]}


def _merged_reviews(ops: Ops, repo: str) -> tuple[str, str]:
    """Review 1 and Review 2 of the head as every merge reads them (`review_columns.COLUMNS`)."""
    with ops.hub.pool.connection() as connection:
        row = connection.execute(
            f"SELECT {review_columns.COLUMNS} FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s",
            (repo, NUMBER),
        ).fetchone()
    assert row is not None
    return review_columns.words(row)


def test_a_failed_build_of_the_same_head_keeps_the_carry_of_the_baselines_for_the_coordinator(ops: Ops) -> None:
    """Review 1 of #4833: a build that fails later leaves the facts of the head's last build that worked, so the
    coordinator still counts both reviews; red before, it ordered a full Review 1. A merge counts none beside the
    failure, a later head none of them, and a rejection still withdraws both at once."""
    (task, session, repo), now, carried = _baselines(ops)
    _checks(ops, repo, "pending", built=now, more=carried)
    assert _merged_reviews(ops, repo) == ("clean", "clean")
    _checks(ops, repo, "pending", built=now, failure="unavailable", more=carried)
    assert _counted(ops, task, now) == [("no_defect", now), ("no_defect", now)]
    assert _merged_reviews(ops, repo) == ("missing", "missing")
    _session(ops, session, "idle")
    _sweep(ops, now)
    assert (_state(ops, task).step, _state(ops, task).order) == ("checks", None)
    _set(ops, repo, head_sha="d" * 40)
    assert _counted(ops, task, now) == [None, None]
    _set(ops, repo, head_sha=HEAD)
    later = now + timedelta(minutes=1)
    _visual(ops, (task, session, repo), "rejected", later)
    assert _counted(ops, task, later) == [None, None]


def test_workflow_runs_that_did_not_read_only_make_the_head_wait_for_the_next_build(ops: Ops) -> None:
    """ADR-1468, amendment of 2026-12-31: such a build keeps `light_missing` false with `light_unread` and checks that
    are no `success`. The carried Review 1 counts, the coordinator orders nothing, and the next build that reads that
    no light check ran gives the head its own Review 1."""
    (task, session, repo), now, carried = _baselines(ops)
    _checks(ops, repo, "failure", built=now, more={**carried, hubfacts.LIGHT_UNREAD: True})
    assert _counted(ops, task, now) == [("no_defect", now), ("no_defect", now)]
    _session(ops, session, "idle")
    _sweep(ops, now)
    assert (_state(ops, task).step, _state(ops, task).order) == ("checks", None)
    later = now + timedelta(seconds=hubfacts.REBUILD_S)
    _checks(ops, repo, "pending", built=later, light_missing=True, more=carried)
    _sweep(ops, later)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == ("review_1", HEAD)


def test_a_carried_review_1_alone_waits_while_the_light_checks_are_unread(ops: Ops) -> None:
    """Review 1 of #4856: only Review 1 is carried and the rows of the heavy runs are green. Red before, Review 2 was
    ordered although nobody knew the light checks; it comes once a build read them as passed."""
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    _record(ops, ids, 1, OLD, blockers=0, at=now - timedelta(minutes=9))
    carried = {"visual_carried": [{"base": OLD, "record": _visual(ops, ids, "approved", now)}]}
    _session(ops, session, "idle")
    later = now + machine.CARRY_WAIT + timedelta(minutes=1)  # no wait for a judgement holds the run any more
    _checks(ops, repo, "failure", built=later, more={**carried, hubfacts.LIGHT_UNREAD: True})
    assert _counted(ops, task, later) == [("no_defect", now), None]
    _sweep(ops, later)
    assert (_state(ops, task).step, _state(ops, task).order) == ("checks", None)
    read = later + timedelta(seconds=hubfacts.REBUILD_S)
    _checks(ops, repo, "success", built=read, more=carried)
    _sweep(ops, read)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == ("review_2", HEAD)


@pytest.mark.parametrize(
    "case",
    [
        ("model-a", 0, True, True),
        ("model-a", 1, True, False),  # a merge blocker holds whoever recorded it
        ("model-a", 0, False, False),  # nobody knows yet whether the head's own one counts
        ("model-c", 0, True, False),  # the carried one is of no model that counts either
        (None, 0, True, False),  # no model named for the base: the head's own one counts
    ],
)
def test_a_review_2_of_a_model_that_does_not_count_hides_no_carried_one(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, case: tuple[str | None, int, bool, bool]
) -> None:
    """Review 1 of #4833: the head has a Review 2 of `model-b` of its own, the carried one is of `model-a`. The merge
    counts the carried one where only that model counts; red before, the coordinator ordered another Review 2. `case`:
    the policy's model, the merge blockers of the head's own one, whether its model was read, and whether the carried
    one counts."""
    policy_model, blockers, read, counts = case
    monkeypatch.setattr(texts, "review2_model", lambda _repo, _base: policy_model)
    (task, session, repo), now, carried = _baselines(ops)
    own = now + timedelta(seconds=30)
    record = _record(ops, (task, session, repo), 2, HEAD, blockers=blockers, at=own)
    ops.desk.execute(
        "UPDATE hub.core_review SET model = %s, model_read = %s WHERE record_id = %s",
        "model-b" if read else None,
        read,
        record,
    )
    _checks(ops, repo, "pending", built=now, more=carried)
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), RECORDS_ON, now)
    assert found is not None
    assert found[0].review1 is not None
    second = found[0].review2
    if policy_model is None:
        assert second is not None
        assert second.at == own
    else:
        assert (second is not None and second.at == now) is counts
        assert counts or second is None
    assert found[0].review2_unread is not read


VOLUME_PULLS, VOLUME_HEADS, OWN_HEADS, VISUALS = 5_000, 20, 200, 100
"""Other pull requests of the repository and the reviewed heads of each, reviewed heads of the measured pull request and
visual records of its head: 200,000 review records with their review rows beside the measured ones."""
READS = 50


def _many_reviews(ops: Ops, owner: psycopg.Connection[Any], ids: tuple[str, str, str], now: datetime) -> None:
    """The review records and review rows of `VOLUME_PULLS` other pull requests and of `OWN_HEADS` further heads of the
    measured one, the kept facts of the others, and earlier visual records of the measured head."""
    task, session, repo = ids
    ids_of = {"org": ops.desk.org, "wg": ops.desk.wg, "repo": repo, "session": session, "task": task}
    named: dict[str, Any] = {name: UUID(value) for name, value in ids_of.items()}
    named |= {"at": now, "own": NUMBER, "head": HEAD, "base": OLD}
    for pulls, heads in ((f"generate_series(1001, {1000 + VOLUME_PULLS})", VOLUME_HEADS), ("(SELECT 1)", OWN_HEADS)):
        number = "%(own)s" if heads == OWN_HEADS else "n.n"
        owner.execute(
            "WITH r AS (INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id,"
            " task_id, at, run, passes, models, blockers, todos, hints) SELECT gen_random_uuid(), %(org)s, %(wg)s,"
            f" %(repo)s, {number}, 'review', lpad(to_hex(h), 40, '0'), %(session)s, %(task)s,"
            " %(at)s::timestamptz - h * interval '1 minute', k, 1, ARRAY['model-a'], 0, 0, 0"
            f" FROM {pulls} AS n(n), generate_series(1, {heads}) AS h, generate_series(1, 2) AS k"
            " RETURNING id, number, run, head_sha, at)"
            " INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects,"
            " model, model_read, author, at, read_at) SELECT gen_random_uuid(), %(org)s, %(repo)s, r.number, r.id,"
            " r.run, r.head_sha, 'no_defect', 0, CASE WHEN r.run = 2 THEN 'model-a' END, true, 'dev-one', r.at, r.at"
            " FROM r",
            named,
        )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %(repo)s, n, %(org)s, %(head)s, 'develop', jsonb_build_object('checks', 'pending',"
        " 'text', repeat('x', 4000)), true, %(at)s, %(at)s"
        f" FROM generate_series(1001, {1000 + VOLUME_PULLS}) AS n",
        named,
    )
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
        " visual_base_sha, visual_result, visual_defects, visual_files, visual_digest) SELECT gen_random_uuid(),"
        " %(org)s, %(wg)s, %(repo)s, %(own)s, 'visual_review', %(head)s, %(session)s, %(task)s,"
        " %(at)s::timestamptz - n * interval '1 second', %(base)s, 'approved', 0, 2, repeat('e', 64)"
        f" FROM generate_series(1, {VISUALS}) AS n",
        named,
    )


@pytest.mark.timing
def test_the_read_of_the_carried_reviews_is_measured_at_volume(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """ADR-1191: the coordinator's read of the reviews the baselines carry (`review_columns.CARRIED_REVIEWS`) beside
    200,000 review records of other pull requests, 200 reviewed heads of its own and 100 visual records of its head
    reads by key; its slowest call is the row `WORK coordinator.carried_reviews` of the response times, judged there
    alone (ADR-3753)."""
    ids, now, carried = _baselines(ops)
    _many_reviews(ops, owner, ids, now)
    _checks(ops, ids[2], "pending", built=now, more=carried)
    quiet(migrated_db, "hub.pull_record", "hub.core_review", "hub.core_pull_facts", "hub.core_pull")
    head = (UUID(ids[2]), NUMBER, HEAD)
    spent: list[float] = []
    with ops.hub.pool.connection() as connection:
        lines = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {review_columns.CARRIED_REVIEWS}", head).fetchall()
        for _ in range(READS):
            started = time.perf_counter()
            rows = connection.execute(review_columns.CARRIED_REVIEWS, head).fetchall()
            spent.append(time.perf_counter() - started)
            assert [(row[0], row[1], row[3]) for row in rows] == [(1, "no_defect", now), (2, "no_defect", now)]
    plan = "\n".join(str(line) for (line,) in lines)
    print(f"\n{plan}")
    assert "Seq Scan on pull_record" not in plan
    assert "Seq Scan on core_review" not in plan
    measured("coordinator.carried_reviews", max(spent), f"200,000 review records, the slowest of {READS}")


@pytest.mark.parametrize("module", [carry, scope], ids=["carry-over", "scope"])
def test_a_pass_looks_at_a_bounded_number_of_tasks_and_starves_none(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, module: Any
) -> None:
    """Review 2 of #4833: a pass reads the driver states of at most `LOOKED` tasks and the next one goes on behind them,
    also when it found none. Red before, one pass went through all of them. One task is judged and scoped already, the
    other is due."""
    task, _session_id, repo, now = _observed(ops)
    at = store.in_ms(now)
    judged = [machine.Carry(run, "changed", OLD, 300 + run, at, "patch_id") for run in (1, 2)]
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert carry.keep(connection, UUID(task), JUDGED, judged, now)
        assert scope.keep(connection, UUID(task), JUDGED, machine.Scope("full", OLD, 301, at, reason="wide"), now)
    second, session = _on(ops)
    _another(ops, second, repo, NUMBER + 1, "d" * 40)
    _session(ops, session, "working")
    _sweep(ops, now)
    _reviewed(ops, repo, 1, "no_defect", comment=303, head=OLD, at=now, author="dev-one", number=NUMBER + 1)
    monkeypatch.setattr(carry, "LOOKED", 1)
    found: list[str] = []
    seen: list[UUID] = []
    with ops.hub.pool.connection() as connection:
        while not seen or seen[-1] != store.FIRST:
            items, after = module.due(connection, after=seen[-1] if seen else store.FIRST)
            found += [str(item.task_id) for item in items]
            seen.append(after)
    assert found == [second]
    assert seen == [*sorted((UUID(task), UUID(second))), store.FIRST]


JUDGED_TASKS = 5_000
"""The open tasks in the mode whose two reviews are judged and whose Review 1 is scoped already, and as many closed ones
with the mode still on."""


def _judged_tasks(ops: Ops, owner: psycopg.Connection[Any], ids: tuple[str, str, str], now: datetime) -> None:
    """`JUDGED_TASKS` judged tasks and as many closed ones, all before the measured one, each with an open pull request
    of its own and a driver state that also keeps twenty closed pull requests."""
    task, _session_id, repo = ids
    own = "('01940000-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid"
    many = f"generate_series(1, {2 * JUDGED_TASKS}) AS n"
    judged = [machine.Carry(run, "changed", OLD, run, store.in_ms(now), "patch_id").json() for run in (1, 2)]
    named: dict[str, Any] = {"task": UUID(task), "repo": UUID(repo), "head": HEAD, "name": REPO, "at": now}
    files = tuple(f"src/invented/file_{n}.py" for n in range(20))
    scoped = machine.Scope("scoped", OLD, 1, store.in_ms(now), files=files).json()
    named |= {"judged": json.dumps(judged), "scoped": json.dumps(scoped), "since": "2026-12-31T08:00:00.000Z"}
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)"
        f" SELECT {own}, t.org_id, t.wg_id, t.owner_id, CASE WHEN n %% 2 = 0 THEN 'closed' ELSE 'working' END, %(at)s,"
        f" %(at)s, %(at)s, CASE WHEN n %% 2 = 0 THEN %(at)s::timestamptz END FROM hub.task t, {many}"
        " WHERE t.id = %(task)s",
        named,
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " mergeable, mergeable_head_sha, mergeable_current, created_at, updated_at, class, counted, merge_ready,"
        f" release, read_at, written_by, changed_files, changed_files_head) SELECT {own}, r.org_id, r.id, 1000 + n,"
        " 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %(head)s, 'clean', %(head)s, true, %(at)s,"
        f" %(at)s, 'draft', true, false, false, %(at)s, 'reconcile', 1, %(head)s FROM hub.core_repo r, {many}"
        " WHERE r.id = %(repo)s",
        named,
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        f" SELECT {own}, r.org_id, r.id, 1000 + n, {own}, 'title', %(at)s FROM hub.core_repo r, {many}"
        " WHERE r.id = %(repo)s",
        named,
    )
    owner.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
        f" SELECT {own}, 'coordinator', 1, 'on', t.owner_id, 'web', %(at)s, jsonb_build_object('step', 'checks',"
        " 'repo', %(name)s::text, 'number', 1000 + n, 'head', %(head)s::text, 'since', %(since)s::text, 'order', NULL,"
        " 'carry', %(judged)s::jsonb, 'scope', %(scoped)s::jsonb, 'others', o.kept)"
        f" FROM hub.task t, {many}, (SELECT jsonb_object_agg('invented-org/old#' || k, jsonb_build_object('step',"
        " 'closed', 'number', k, 'carry', (SELECT string_agg(md5(k::text || '-' || m), '')"
        " FROM generate_series(1, 20) AS m))) AS kept FROM generate_series(1, 20) AS k) o WHERE t.id = %(task)s",
        named,
    )


def _passes(ops: Ops, owner: psycopg.Connection[Any], database: HubDatabase, due_of: Any) -> list[float]:
    """The seconds of each pass of `due_of` (`carry.due`, `scope.due`) over the tasks of `_judged_tasks`, from the first
    task to the last; they find the one task that is due, behind all the others."""
    task, session, repo, now = _observed(ops)
    _judged_tasks(ops, owner, (task, session, repo), now)
    quiet(database, "hub.task", "hub.task_mode", "hub.core_pull", "hub.core_pull_task")
    spent: list[float] = []
    found: list[str] = []
    after = store.FIRST
    with ops.hub.pool.connection() as connection:
        while not spent or after != store.FIRST:
            started = time.perf_counter()
            items, after = due_of(connection, after=after)
            spent.append(time.perf_counter() - started)
            found += [str(item.task_id) for item in items]
    assert found == [task]
    assert len(spent) == JUDGED_TASKS // carry.LOOKED + 1
    return spent


@pytest.mark.timing
def test_a_pass_over_judged_tasks_alone_is_measured_at_volume(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """ADR-1191, Review 2 of #4833: the passes over 5,000 tasks whose reviews are judged already, beside as many closed
    ones, find the one that is due; the slowest pass is the row `WORK coordinator.carry_due` of the response times,
    judged there alone (ADR-3753)."""
    spent = _passes(ops, owner, migrated_db, carry.due)
    measured("coordinator.carry_due", max(spent), f"5,000 judged tasks, the slowest of {len(spent)} passes")


@pytest.mark.timing
def test_a_pass_over_scoped_tasks_alone_is_measured_at_volume(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The same for the scope of a later Review 1 (`scope.due`) over 5,000 tasks that have theirs already: the row
    `WORK coordinator.scope_due`."""
    spent = _passes(ops, owner, migrated_db, scope.due)
    measured("coordinator.scope_due", max(spent), f"5,000 scoped tasks, the slowest of {len(spent)} passes")


def test_a_newest_record_without_its_review_row_leaves_its_run_without_a_candidate(ops: Ops) -> None:
    """Review 2 of #2429: a record stored while `records_decide` was off has no review row. As the newest record of
    its run on another head it names no result, so the run has no candidate, and the older clean record with its row
    does not carry over in its place; the other run keeps its candidate."""
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    clean = {run: _record(ops, ids, run, OLD, blockers=0, at=now - timedelta(minutes=2)) for run in (1, 2)}
    _record(ops, ids, 1, "e" * 40, blockers=1, at=now - timedelta(minutes=1), row=False)
    with ops.hub.pool.connection() as connection:
        found = carry.candidates(connection, UUID(repo), NUMBER, HEAD, "dev-one", records=True)
    assert {run: candidate.record_id for run, candidate in found.items()} == {2: UUID(clean[2])}


RECORDS_ON = Switches("local", frozenset({RECORDS_DECIDE}))


GITHUB_REPO, GITHUB_PULL = 71, 7100
"""GitHub's IDs of the repository and the pull request in the mirror (`_delivered`)."""
SEEN = "6" * 40
"""The tip of the base the comparison kept (`_compared`); the deliveries name another commit (`MB`)."""
TIP = "7" * 40
"""The proved tip of the base: the newest delivered push left it, and the reader keeps it (`_delivered`)."""


def _delivered(
    ops: Ops, repo: str, action: str, at: datetime, *, head: str, base: str = "develop", **more: Any
) -> None:
    """A delivery of the pull request as the webhook route stores it and the projector mirrors it: `head` and `base`
    the ones it names; `previous` the base `edited` names as the previous one, `text` the pull request's text."""
    ops.desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", GITHUB_REPO, repo)
    owner, name = REPO.split("/")
    side = Repo(owner, name, GITHUB_REPO, 70, "Organization", False, "develop", None, 0)
    side.refs.update({"refs/heads/feature": head, f"refs/heads/{base}": MB})
    text = more.get("text", "Text.")
    pull = Pull(NUMBER, GITHUB_PULL, "Invented", text, "feature", base, True, "open", "dev-one", 1000)
    extra: dict[str, Any] = {"after": head} if action == "synchronize" else {}
    if "previous" in more:
        extra = {"changes": {"base": {"ref": {"from": more["previous"]}, "sha": {"from": MB}}}}
    payload = gh.pull_request(side, pull, action, int(at.timestamp()), **extra)
    # the listed base only moved by pushes that were not forced since the day before the first delivery, and the reader
    # keeps the head the newest one left
    ops.desk.execute(
        "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, linear_since, pushed_sha, head_sha)"
        " VALUES (%s, %s, %s, 'develop', %s, %s, %s, %s) ON CONFLICT (repo_id, name) DO NOTHING",
        str(uuid7()),
        ops.desk.org,
        repo,
        at,
        at - timedelta(days=1),
        TIP,
        TIP,
    )
    with ops.hub.pool.connection() as connection, connection.transaction():
        mirrored.deliver(connection, [mirrored.Sent("pull_request", payload)], at)


def _proved(ops: Ops, repo: str, now: datetime, *heads: str) -> None:
    """What `store.reviewed_of` needs beside the records: the deliveries of the earlier `heads` and of the present one
    into the unchanged base, and the usable facts of the present head without a change request."""
    first, *later = heads or (OLD,)
    start = now - timedelta(hours=2)
    _delivered(ops, repo, "opened", start, head=first)
    for minute, head in enumerate([*later, HEAD], 1):
        _delivered(ops, repo, "synchronize", start + timedelta(minutes=minute), head=head)
    _checks(ops, repo, "pending", built=now, more={"changes_requested": False})


@pytest.fixture
def model_a(monkeypatch: pytest.MonkeyPatch) -> None:
    """The approval policy names the model of the seeded Review 2 records (`_record`) and no fallback."""
    monkeypatch.setattr(carry, "_model", lambda _repo, _base: "model-a")
    monkeypatch.setattr(carry, "_fallback", lambda _repo, _base: None)


def _compared(ops: Ops, *reasons: str, kept: bool = True) -> None:
    """The reader's comparisons of the present head with the newest clean record of each run on another head, as
    `agent_hub.pulls.review_carry.keep` stores them: one per run and head, never changed, and none while either run's
    newest record names a merge blocker. `reasons` are the answers by run (`own_change` without one); without `kept` the
    rows of the hub before it kept what the history of the base says."""
    rows = ops.desk.rows(
        "SELECT DISTINCT ON (run) run, id, org_id, repo_id, head_sha, blockers FROM hub.pull_record WHERE number = %s"
        " AND kind = 'review' AND head_sha <> %s ORDER BY run, at DESC, id DESC",
        NUMBER,
        HEAD,
    )
    if any(row[5] for row in rows):
        return
    for run, record, org, repo, head, _blockers in rows:
        reason = reasons[int(run) - 1] if reasons else "own_change"
        ops.desk.execute(
            "INSERT INTO hub.pull_record_comparison (org_id, repo_id, number, head_sha, run, reviewed_head, record_id,"
            " reason, old_base, new_base, kept_base, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())"
            " ON CONFLICT DO NOTHING",
            *(
                org,
                repo,
                NUMBER,
                HEAD,
                run,
                head,
                record,
                reason,
                MB,
                MB,
                SEEN if kept and reason == "own_change" else None,
            ),
        )


def _named(ops: Ops, task: str, now: datetime, switches: Switches = RECORDS_ON, *, compared: bool = True) -> Any:
    """What the facts name, once the reader compared the head (`_compared`) and the hub built the head's facts again
    after the newest change of the pull request."""
    if compared:
        _compared(ops)
    ops.desk.execute(
        "UPDATE hub.core_pull_facts f SET source_read_at = GREATEST(p.read_at, p.changed_at) FROM hub.core_pull p"
        " WHERE p.repo_id = f.repo_id AND p.number = f.number"
    )
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), switches, now)
    assert found is not None
    return found[0].reviewed


def _waits(ops: Ops, task: str, now: datetime) -> bool:
    """Whether a new review job waits for what the earlier head still lacks (`machine.Facts.reviewed_unread`)."""
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), RECORDS_ON, now)
    assert found is not None
    return found[0].reviewed_unread


@pytest.mark.usefixtures("model_a")
def test_the_facts_name_the_last_clean_record_of_each_run(ops: Ops) -> None:
    """ADR-3099 (`store.reviewed_of`): per run the newest record on another head, each run for itself; a run without a
    record names none, and while the comments decide nothing is named."""
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    _proved(ops, repo, now, OLD, "e" * 40)
    assert _named(ops, task, now) == (None, None)  # the review comments of `OLD` are no records
    _record(ops, ids, 1, OLD, blockers=0, at=now - timedelta(minutes=9))
    newer = _record(ops, ids, 1, "e" * 40, blockers=0, at=now - timedelta(minutes=7))
    assert _named(ops, task, now) == (("e" * 40, newer, SEEN, TIP), None)
    second = _record(ops, ids, 2, OLD, blockers=0, at=now - timedelta(minutes=8))
    assert _named(ops, task, now) == (("e" * 40, newer, SEEN, TIP), (OLD, second, SEEN, TIP))
    _record(ops, ids, 1, HEAD, blockers=0, at=now)
    # Review 2 of the head still lacks
    assert _named(ops, task, now) == (("e" * 40, newer, SEEN, TIP), (OLD, second, SEEN, TIP))
    _record(ops, ids, 2, HEAD, blockers=0, at=now)
    assert _named(ops, task, now) == (None, None)  # both runs of the head are there: no job is left to name it
    assert _named(ops, task, now, Switches("local")) == (None, None)


@pytest.mark.parametrize(
    "case",
    [
        ("model-a", None, False, True),
        (None, None, False, True),  # no model named for the base: every record counts
        ("model-b", None, False, False),
        ("model-b", "model-a", True, True),  # a task of the pull request fell back to the base's model
        ("model-b", "model-a", False, False),
        ("model-b", "model-c", True, False),
    ],
)
def test_an_earlier_review_2_of_a_model_that_does_not_count_is_none(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, case: tuple[str | None, str | None, bool, bool]
) -> None:
    """ADR-3099 with ADR-1882: a clean Review 2 record is the base of a reduced Review 2 only when its model counts, by
    the check of the carry-over (`carry.record_counts`); Review 1 keeps its own record. The task's fallback is read only
    for a record of the fallback's model."""
    policy_model, fallback, fell_back, counts = case
    task, session, repo, now = _observed(ops)
    record = {run: _record(ops, (task, session, repo), run, OLD, blockers=0, at=now) for run in (1, 2)}
    _proved(ops, repo, now)
    asked = []

    def for_pull(_connection: Any, repo_id: UUID, number: int) -> bool:
        asked.append((str(repo_id), number))
        return fell_back

    monkeypatch.setattr(carry, "_model", lambda _repo, _base: policy_model)
    monkeypatch.setattr(carry, "_fallback", lambda _repo, _base: fallback)
    monkeypatch.setattr(review2_fallback, "for_pull", for_pull)
    assert _named(ops, task, now) == ((OLD, record[1], SEEN, TIP), (OLD, record[2], SEEN, TIP) if counts else None)
    assert asked == ([(repo, NUMBER)] if fallback == "model-a" else [])


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("row", [True, False], ids=["a merge blocker", "no result"])
def test_an_open_merge_blocker_of_either_run_names_no_reviewed_head(ops: Ops, run: int, row: bool) -> None:
    """The earlier reviews must be clean and complete: a newest record of either run with a merge blocker, or without a
    review row, ends the reduced review of both runs; a clean record after it opens it again."""
    task, session, repo, now = _observed(ops)
    ids = (task, session, repo)
    _proved(ops, repo, now, OLD, "e" * 40, "f" * 40)
    for each in (1, 2):
        _record(ops, ids, each, OLD, blockers=0, at=now - timedelta(minutes=9))
    _record(ops, ids, run, "e" * 40, blockers=1, at=now - timedelta(minutes=8), row=row)
    assert _named(ops, task, now) == (None, None)
    fixed = _record(ops, ids, run, "f" * 40, blockers=0, at=now - timedelta(minutes=7))
    assert _named(ops, task, now)[run - 1] == ("f" * 40, fixed, SEEN, TIP)


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize(
    ("column", "value", "held"),
    [
        ("review_decision", "CHANGES_REQUESTED", True),
        ("review_decision", "APPROVED", False),
        ("base", "staging", True),
        ("base", "main", True),
        ("base", "develop", False),
    ],
)
def test_a_change_request_or_a_release_base_names_no_reviewed_head(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, column: str, value: str, held: bool
) -> None:
    task, session, repo, now = _observed(ops)
    record = {run: _record(ops, (task, session, repo), run, OLD, blockers=0, at=now) for run in (1, 2)}
    _proved(ops, repo, now)
    ops.desk.execute(f"UPDATE hub.core_pull SET {column} = %s WHERE repo_id = %s", value, repo)
    if value in {"staging", "main"}:  # the mirror agrees with the reader: the release base alone holds it
        ops.desk.execute("UPDATE hub.gh_pull SET base_ref = %s", value)
        monkeypatch.setattr(basehold, "held", lambda *_args, **_named: dict.fromkeys(record.values(), (SEEN, TIP)))
    assert _named(ops, task, now) == (
        (None, None) if held else ((OLD, record[1], SEEN, TIP), (OLD, record[2], SEEN, TIP))
    )


def _clean(ops: Ops) -> tuple[str, str, datetime, tuple[Any, Any]]:
    """The task, the repository, the time and what the facts name for clean records of both runs on `OLD`."""
    task, session, repo, now = _observed(ops)
    record = {run: _record(ops, (task, session, repo), run, OLD, blockers=0, at=now) for run in (1, 2)}
    return task, repo, now, ((OLD, record[1], SEEN, TIP), (OLD, record[2], SEEN, TIP))


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize("facts", ["requested", "without the fact", "none", "failed", "of another head"])
def test_a_change_request_the_review_decision_does_not_name_ends_the_reduced_review(
    ops: Ops, owner: psycopg.Connection[Any], facts: str
) -> None:
    """GitHub's review decision is empty also where a repository asks for no review: the facts the hub built for the
    head must say that nobody requests changes. Facts that are not there yet hold the job for a while."""
    task, repo, now, named = _clean(ops)
    _proved(ops, repo, now)
    assert ops.desk.rows("SELECT review_decision FROM hub.core_pull WHERE repo_id = %s", repo) == [(None,)]
    assert _named(ops, task, now) == named
    if facts == "requested":
        _checks(ops, repo, "pending", built=now, more={"changes_requested": True})
    elif facts == "without the fact":
        _checks(ops, repo, "pending", built=now)
    elif facts == "none":
        owner.execute("DELETE FROM hub.core_pull_facts WHERE repo_id = %s", (repo,))
    elif facts == "failed":
        _checks(ops, repo, "pending", built=now, failure="unavailable", more={"changes_requested": False})
    else:
        _checks(ops, repo, "pending", built=now, head=OLD, more={"changes_requested": False})
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), RECORDS_ON, now)
    assert found is not None
    unread = facts not in {"requested", "without the fact"}
    assert (found[0].reviewed, found[0].reviewed_unread) == ((None, None), unread)


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize(
    "case", ["moved", "moved without an event", "moved and back", "moved before that head", "no delivery", "a gap"]
)
def test_a_changed_base_names_no_reviewed_head(ops: Ops, case: str) -> None:
    """ADR-3099 point 3: `OLD` was reviewed against another feature branch and the pull request moved to `develop`
    since: its diff holds that branch's code, so no job may offer the reduced review. A base moved away and back, a
    delivery the hub does not hold and a mirror that is not current prove nothing either; a change of the base before
    the reviewed head came does no harm."""
    task, repo, now, named = _clean(ops)
    start = now - timedelta(hours=2)
    first = "develop" if case in {"moved and back", "a gap"} else "feature/other"
    if case != "no delivery":
        before = "9" * 40 if case == "moved before that head" else OLD
        _delivered(ops, repo, "opened", start, head=before, base=first)
    later = start + timedelta(minutes=1)
    if case == "moved and back":
        _delivered(ops, repo, "edited", later, head=OLD, base="feature/other", previous="develop")
        later += timedelta(minutes=1)
    if case not in {"moved without an event", "no delivery", "a gap"}:
        head = "9" * 40 if case == "moved before that head" else OLD
        _delivered(ops, repo, "edited", later, head=head, previous="feature/other")
    if case == "moved before that head":
        _delivered(ops, repo, "synchronize", later + timedelta(minutes=1), head=OLD)
    if case != "a gap":
        _delivered(ops, repo, "synchronize", start + timedelta(minutes=9), head=HEAD)
    _checks(ops, repo, "pending", built=now, more={"changes_requested": False})
    assert _named(ops, task, now) == (named if case == "moved before that head" else (None, None))


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize(
    "case", ["rewritten since", "rewritten before", "no history", "no longer listed", "not listed"]
)
def test_a_rewritten_base_names_no_reviewed_head(ops: Ops, owner: psycopg.Connection[Any], case: str) -> None:
    """ADR-3099 point 3: a base force-pushed under its own name after the reviewed head came leaves its former commits
    in the pull request's diff, which no review of it read. Without the history of its pushes nothing is proved; a
    rewrite before the reviewed head came does no harm."""
    task, repo, now, named = _clean(ops)
    _proved(ops, repo, now)  # `OLD` came two hours ago
    assert _named(ops, task, now) == named
    since = {"rewritten since": now - timedelta(hours=1), "rewritten before": now - timedelta(hours=3)}
    if case in since or case == "no history":
        owner.execute("UPDATE hub.core_branch SET linear_since = %s WHERE repo_id = %s", (since.get(case), repo))
    elif case == "no longer listed":
        owner.execute("UPDATE hub.core_branch SET unlisted_at = %s WHERE repo_id = %s", (now, repo))
    else:
        owner.execute("UPDATE hub.core_branch SET name = 'other' WHERE repo_id = %s", (repo,))
    assert _named(ops, task, now) == (named if case == "rewritten before" else (None, None))


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize(
    ("pushed", "kept"),
    [(None, TIP), (TIP, None), (None, None), (TIP, "8" * 40), ("8" * 40, TIP)],
    ids=["no push", "no head", "neither", "the reader is ahead", "the push is ahead"],
)
def test_a_base_whose_tip_is_not_proved_names_no_reviewed_head(
    ops: Ops, owner: psycopg.Connection[Any], pushed: str | None, kept: str | None
) -> None:
    """ADR-3099 point 3: the newest delivered push and the head the reader keeps must be known and the same: else a
    push, perhaps a forced one, is late or lost. Once both agree again the job names the new tip. While both are known
    and differ only the tip is not proved, and a new job waits for it; a head the hub never had is no wait."""
    task, repo, now, named = _clean(ops)
    _proved(ops, repo, now)
    assert _named(ops, task, now) == named
    change = "UPDATE hub.core_branch SET pushed_sha = %s, head_sha = %s WHERE repo_id = %s"
    owner.execute(change, (pushed, kept, repo))
    assert _named(ops, task, now) == (None, None)
    differ = pushed is not None and kept is not None
    assert _waits(ops, task, now) is differ
    since = "UPDATE hub.core_branch SET linear_since = %s WHERE repo_id = %s"
    owner.execute(since, (now, repo))
    assert not _waits(ops, task, now)  # rewritten since the reviewed head came: more than the tip is not proved
    owner.execute(since, (now - timedelta(days=1), repo))
    owner.execute(change, ("8" * 40, "8" * 40, repo))
    assert not _waits(ops, task, now)
    assert _named(ops, task, now) == tuple((*found[:3], "8" * 40) for found in named)


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize("case", ["none", "retargeted", "own_commit", "unreadable", "before kept_base"])
def test_a_head_without_github_s_own_history_of_the_base_names_no_reviewed_head(ops: Ops, case: str) -> None:
    """ADR-3099 point 3: two missing deliveries that undo each other show in nothing the hub was sent, so only a
    comparison that ended with `own_change`, after GitHub named no change of the base, offers the reduced review. An
    `own_change` stored before the hub kept `kept_base` was stored without that read."""
    task, repo, now, named = _clean(ops)
    _proved(ops, repo, now)
    if case == "before kept_base":
        _compared(ops, kept=False)
    elif case != "none":
        _compared(ops, case, case)
    assert _named(ops, task, now, compared=False) == (None, None)
    if case == "none":  # everything else is proved
        assert _named(ops, task, now) == named


@pytest.mark.usefixtures("model_a")
@pytest.mark.parametrize("lapsed", [1, 2])
def test_the_comparison_of_one_run_names_no_reviewed_head_of_the_other(ops: Ops, lapsed: int) -> None:
    """The records of both runs name the same head, and their comparisons, made one after the other, disagree: the base
    was changed in between. Each run counts by the comparison of its own record alone."""
    task, repo, now, named = _clean(ops)
    _proved(ops, repo, now)
    _compared(ops, *("retargeted" if run == lapsed else "own_change" for run in (1, 2)))
    assert _named(ops, task, now) == tuple(None if run == lapsed else named[run - 1] for run in (1, 2))


@pytest.mark.usefixtures("model_a")
def test_a_mirror_with_an_open_reason_or_a_body_out_of_form_proves_no_base(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, repo, now, named = _clean(ops)
    _proved(ops, repo, now)
    assert _named(ops, task, now) == named
    for body in (b"no json", b"[]", b"{}", b'{"pull_request": null}', b'{"pull_request": {"head": {}}}'):
        assert basehold._named(body) is None
    with monkeypatch.context() as patched:
        patched.setattr(basehold, "_named", lambda _body: None)
        assert _named(ops, task, now) == (None, None)
    ops.desk.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, owner)"
        " VALUES (%s, 'pull', %s, %s, 'failed', 1, %s, %s)",
        str(uuid7()),
        GITHUB_PULL,
        GITHUB_REPO,
        now,
        REPO.split("/")[0].lower(),
    )
    assert _named(ops, task, now) == (None, None)


def replace_outcome(found: machine.Carry) -> machine.Carry:
    return machine.Carry(found.run, "carried", found.head, found.comment_id, found.at, "tree", TREE)


def test_the_facts_name_the_candidates_and_whether_the_light_checks_ran(ops: Ops) -> None:
    task, _session_id, repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), ON, now)
        assert found is not None
        assert (found[0].carriable, found[0].light_ran) == (frozenset({1, 2}), False)
        off = store.facts(connection, UUID(task), Switches("local"), now)
        assert off is not None
        assert off[0].carriable == frozenset()
    # a repository the reader does not read gets no judgement: a new head does not wait for one
    for reader in (
        "reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now()",
        "reader = 'ok', reconcile_seconds = 60, reader_reset_at = NULL, read_error = 'forbidden'",
        "read_error = NULL, private = true",  # a private repository carries nothing (its suite needs a comment)
    ):
        ops.desk.execute(f"UPDATE hub.core_repo SET {reader} WHERE id = %s", repo)
        with ops.hub.pool.connection() as connection:
            unread = store.facts(connection, UUID(task), ON, now)
            assert unread is not None
            assert unread[0].carriable == frozenset(), reader
    with ops.hub.pool.connection() as connection:
        assert carry.due(connection) == ([], store.FIRST)  # the private repository is not judged
    ops.desk.execute("UPDATE hub.core_repo SET private = false WHERE id = %s", repo)
    _checks(ops, repo, "pending", built=now)
    with ops.hub.pool.connection() as connection:
        ran = store.facts(connection, UUID(task), None, now)
    assert ran is not None
    assert ran[0].light_ran
    _checks(ops, repo, "pending", built=now, light_missing=True)
    with ops.hub.pool.connection() as connection:
        missing = store.facts(connection, UUID(task), None, now)
    assert missing is not None
    assert not missing[0].light_ran


# ------------------------------------------------------------------------------------------------- the merge obligation


def _carried_and_merged(ops: Ops, task: str, repo: str, now: datetime, *runs: int) -> None:
    """The task's driver state carries `runs` over to the head; the pull request is then merged at that head with
    review comments of an older head only, read by the reconciliation after the merge."""
    state = _state(ops, task)
    judged = tuple(
        machine.Carry(run, "carried", OLD, 300 + run, now, "tree", TREE)
        if run in runs
        else machine.Carry(run, "changed", OLD, 300 + run, now, "patch_id")
        for run in (1, 2)
    )
    stored = json.dumps({**state.json(now), "carry": [item.json() for item in judged]})
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s::jsonb WHERE task_id = %s AND mode = 'coordinator'", stored, task
    )
    _set(
        ops,
        repo,
        state="merged",
        merged_at=now - timedelta(minutes=1),
        read_at=now,  # read by the reconciliation after the merge: the review counts are known
        review1_count=1,
        review1_result="no_defect",
        review1_head_sha=OLD,
        review2_count=1,
        review2_result="no_defect",
        review2_head_sha=OLD,
    )


def test_a_merged_head_with_carried_reviews_owes_nothing(ops: Ops) -> None:
    """ADR-1153 as amended on 2026-12-17: the hub's facts of the merged head count the carried runs - stale reviews of
    the older head become the merged head's -, so no obligation opens; a missing run that was not carried still opens
    one."""
    task, _session_id, repo, now = _observed(ops)
    _carried_and_merged(ops, task, repo, now, 1, 2)
    pull = (UUID(repo), NUMBER)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert obligations.observe_core(connection, pull, now) is None
        assert obligations.carried(connection, pull, obligations.Facts("stale", "stale")) == obligations.Facts(
            "ok", "clean"
        )
        kept = obligations.Facts("ok", "defects")
        assert obligations.carried(connection, pull, kept) == kept  # nothing missing or stale: no read
        own = obligations.Facts("ok", "missing")  # Review 1 of the head itself, Review 2 carried
        assert obligations.carried(connection, pull, own) == obligations.Facts("ok", "clean")
    _carried_and_merged(ops, task, repo, now, 1)
    _set(ops, repo, review2_count=0, review2_result=None, review2_head_sha=None)  # no Review 2 at all
    with ops.hub.pool.connection() as connection, connection.transaction():
        opened = obligations.observe_core(connection, pull, now)
        assert opened is not None
        assert opened.facts == obligations.Facts("ok", "missing")


def test_a_carry_kept_for_a_head_without_a_change_counts_for_nothing(ops: Ops) -> None:
    """A judgement `carried` kept before the hub judged such a head `changed`: the merged head owes both reviews."""
    task, _session_id, repo, now = _observed(ops)
    _carried_and_merged(ops, task, repo, now, 1, 2)
    pull, names = (UUID(repo), NUMBER), ([UUID(ops.desk.org)], [REPO], [NUMBER])
    [(head,)] = ops.desk.rows("SELECT head_sha FROM hub.core_pull WHERE repo_id = %s", repo)
    for files, runs in ((1, frozenset({1, 2})), (0, frozenset[int]())):
        _set(ops, repo, changed_files=files, changed_files_head=head)
        with ops.hub.pool.connection() as connection, connection.transaction():
            assert carry.carried_runs(connection, *pull) == runs
            assert carry.carried_runs_sent(connection, names)().get(0, frozenset()) == runs
    with ops.hub.pool.connection() as connection, connection.transaction():
        stale = obligations.Facts("stale", "stale")
        assert obligations.carried(connection, pull, stale) == stale


def test_a_device_s_facts_of_a_carried_head_open_nothing(ops: Ops) -> None:
    """The device reads only the review comments on GitHub (`stale` at the merged head); the hub counts the carried
    runs before it opens an obligation, and keeps the device's words as read."""
    task, _session_id, repo, now = _observed(ops)
    _carried_and_merged(ops, task, repo, now, 1, 2)
    [(wg,)] = ops.desk.rows("SELECT wg_id FROM hub.task WHERE id = %s", task)
    link = obligations.Link(UUID(ops.desk.org), wg, UUID(task), 1, "carried-link")
    with ops.hub.pool.connection() as connection, connection.transaction():
        found = obligations.observe(connection, link, obligations.Facts("stale", "stale"), now, (UUID(repo), NUMBER))
        assert found is None
        [(words,)] = connection.execute(
            "SELECT array[review1, review2] FROM hub.merge_review WHERE tag = 'carried-link'"
        ).fetchall()
    assert words == ["stale", "stale"]
