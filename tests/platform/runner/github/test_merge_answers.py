"""U-RUN-github (KOR-51, ADR-094 sections 4-6): how `github.merge`, `github.list_reviews` and `github.get_checks` treat
GitHub's answers (a mock transport), and the push guard of the merge rules."""

from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_hub import compat
from agent_hub.operations import releases
from agent_runner.github import access, merge, merge_answer, merge_release, push
from agent_runner.github.client import GitHubOptions
from agent_runner.operations.extensions import CheckFailed, PrecheckResult
from agent_runner.operations.settings import MergeCriteria

from . import light_answers
from .conftest import REPO
from .light_answers import base
from .run10_kit import R10, MockDouble, hub_requested, known_user, refused, run10

HEAD = "a" * 40
PULL = {
    "state": "open",
    "merged": False,
    "draft": False,
    "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": REPO}},
    "base": base("develop", "main", REPO),
}
MERGE = {"repo": REPO, "number": 1, "head_sha": HEAD}
MERGED = (200, {"merged": True, "sha": "b" * 40})


def mock(
    pulls: list[dict[str, Any]] | None = None, **answers: tuple[int, Any]
) -> Callable[[httpx.Request], httpx.Response]:
    """Answers by the last path part (`pull`, `merge`, `reviews`, `runs`, `status`); `pulls`: the answers of
    `GET …/pulls/1` in turn, the last one for every later read; the other reads of the light-check rule find a green
    light check on the head (`light_answers`)."""
    reads = iter(pulls or [])
    last: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if pulls is not None and path.endswith("/pulls/1") and request.method == "GET":
            last[:] = [next(reads, last[0] if last else pulls[-1])]
            return httpx.Response(200, json=last[0])
        for key, suffix in (
            ("merge", "/pulls/1/merge"),
            ("reviews", "/pulls/1/reviews"),
            ("pull", "/pulls/1"),
            ("runs", "/check-runs"),
            ("status", "/status"),
        ):
            if path.endswith(suffix):
                status, body = answers.get(key, (200, PULL if key == "pull" else light_answers.answer(path) or {}))
                return httpx.Response(status, json=body)
        light = light_answers.answer(path)
        if light is not None:
            return httpx.Response(200, json=light)
        if path.endswith(f"/repos/{REPO}"):
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main", "private": True})
        return httpx.Response(404, json={})

    return handle


def scenario(
    store_dsn: str,
    tmp_path: Path,
    answers: dict[str, Any],
    body: Callable[[R10], Any],
    pulls: list[dict[str, Any]] | None = None,
) -> None:
    async def run(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(mock(pulls, **answers)))
        await body(r)

    run10(store_dsn, MockDouble(), tmp_path, run)


def pull(base: object = "develop", head: object = "feature", repo: object = REPO) -> dict[str, Any]:
    """The pull request with another base and head branch, and the head's repository (None: a deleted fork; a
    string: its `full_name`; anything else as it is)."""
    owner = None if repo is None else {"full_name": repo} if isinstance(repo, str) else repo
    branch = {"ref": base, "repo": {"full_name": REPO, "default_branch": "main"}}
    return {**PULL, "head": {"sha": HEAD, "ref": head, "repo": owner}, "base": branch}


NAMES = {"release_bases": ["staging", "main"], "release_heads": ["develop", "staging", "main"]}
DESIRED = {"limits": {"api": 8, **NAMES}}
"""A hub that names the release branches, takes `merge_release` and `merge_target` (ADR-1905) and answers its merge
request (`agent_hub.operations.device_state`)."""


def hub_decides(r: R10) -> None:
    """The hub's own rule on each registration (`agent_hub.operations.releases.refusal`, checks H3c and H3d)."""
    original = r.ok.hub.handle

    def handle(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        found, target = body.get("merge_release"), body.get("merge_target")
        code = releases.refusal(
            body["type"],
            None if found is None else releases.ReleaseFacts(**found),
            None if target is None else releases.MergeTarget(**target),
        )
        if code is not None:
            r.ok.hub.decisions.insert(0, {"state": "rejected", "error_code": code})
        return original(body)

    r.ok.hub.handle = handle  # type: ignore[method-assign]


def released(
    store_dsn: str, tmp_path: Path, answers: dict[str, Any], body: Callable[[R10], Any], calls: list[str] | None = None
) -> None:
    """`scenario` against a hub that names the release branches and decides on the facts; `calls` takes every
    request to GitHub."""
    handler = mock(answers.pop("pulls", None), **answers)

    def record(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(f"{request.method} {request.url.path}")
        return handler(request)

    async def run(r: R10) -> None:
        await r.ok.settings([REPO], protected=[])
        r.ok.pipeline.env.desired = DESIRED
        hub_decides(r)
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(record))
        await body(r)

    run10(store_dsn, MockDouble(), tmp_path, run)


@pytest.mark.parametrize(
    ("found", "facts"),
    [
        (pull(base="staging"), (True, False)),  # into staging, from a feature branch
        (pull(base="main"), (True, False)),  # into main
        (pull(base="Main"), (True, False)),  # in any case
        (pull(base="staging", head="develop"), (True, True)),  # #1223: the release pull request develop -> staging
        (pull(base="main", head="staging"), (True, True)),  # the release pull request staging -> main
        (pull(base="develop", head="main"), (False, True)),  # a release branch of the repository into develop
        (pull(base="feature-y", head="develop"), (False, True)),  # develop into any other base
        (pull(base="feature-y", head="Staging", repo="OCTO-ORG/HELLO"), (False, True)),  # names in any case
        (pull(head=None), (False, None)),  # the head branch does not read
        (pull(head="develop", repo={"name": "hello"}), (False, None)),  # nor does the release head's repository
    ],
)
def test_the_hub_refuses_a_release_on_the_facts_of_the_pre_check(
    store_dsn: str, tmp_path: Path, found: dict[str, Any], facts: tuple[bool | None, bool | None]
) -> None:
    """Owner order of 2026-12-14 (#1223): the platform merges no release. The device's pre-check reads the branches and
    names the facts against the hub's names (`merge_release.release_facts`), the hub refuses (`merge_release_base`), and
    nothing is merged; the device refuses nothing itself (ADR-820)."""
    calls: list[str] = []

    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        (registration,) = r.ok.hub.requests
        assert registration["local_check"] == "passed"  # the runner refuses nothing itself
        assert registration["merge_release"] == {"base_release": facts[0], "head_release": facts[1]}
        assert refused(op) == "merge_release_base"

    released(store_dsn, tmp_path, {"pull": (200, found), "merge": MERGED}, body, calls)
    assert f"PUT /repos/{REPO}/pulls/1/merge" not in calls


@pytest.mark.parametrize("found", [pull(base=None), pull(base="")])
def test_a_base_that_does_not_read_is_refused_by_the_pre_check(
    store_dsn: str, tmp_path: Path, found: dict[str, Any]
) -> None:
    """A base that does not read fails closed before the hub's release check: the checks of the merge (protected
    branches, agent CI's gate, the migration and text checks) cannot read the rules of an unnamed base, so the pre-check
    refuses it (`upstream_error`, `merge._pull`; since WP-29c without the review and light-check rules that refused it
    before), no release fact is sent and nothing is merged."""
    calls: list[str] = []

    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        (registration,) = r.ok.hub.requests
        assert registration["local_check"] == "rejected"
        assert "merge_release" not in registration or registration["merge_release"] is None
        assert op.answer is not None
        assert (op.answer["status"], op.answer["error"]["code"]) == ("rejected", "upstream_error")

    released(store_dsn, tmp_path, {"pull": (200, found), "merge": MERGED}, body, calls)
    assert f"PUT /repos/{REPO}/pulls/1/merge" not in calls


@pytest.mark.parametrize(
    "found",
    [
        PULL,  # a feature branch into develop
        pull(base="develop", head="develop", repo="fork/hello"),  # develop of a fork is no release of this repository
        pull(base="develop", head="main", repo=None),  # a release-named branch of a deleted fork
    ],
)
def test_a_pull_request_that_is_no_release_is_the_hub_s_merge_request(
    store_dsn: str, tmp_path: Path, found: dict[str, Any]
) -> None:
    """ADR-1905: the registration names the release facts and the merge target, the hub answers its merge request,
    and the executor returns it - the device never calls GitHub's merge."""
    calls: list[str] = []

    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        hub_requested(r, op, HEAD)
        (registration,) = r.ok.hub.requests
        assert registration["merge_release"] == {"base_release": False, "head_release": False}
        target = dict(registration["merge_target"])
        pull = target.pop("pull")
        assert target == {"repo": REPO, "number": 1, "head_sha": HEAD}
        assert pull["epoch"] >= 1  # the link tag of the pull request under the workgroup's key (`target_field`)
        assert isinstance(pull["tag"], str)

    released(store_dsn, tmp_path, {"pull": (200, found), "merge": MERGED}, body, calls)
    assert f"PUT /repos/{REPO}/pulls/1/merge" not in calls


def test_a_hub_that_names_no_release_branches_gets_no_facts(store_dsn: str, tmp_path: Path) -> None:
    """An older hub (`limits.api` 2) takes no `merge_release`; a hub of this change refuses a merge without it with
    `runner_outdated` (#1308, `agent_hub.operations.releases`), which this runner knows (`code.runner_outdated`); only a
    device that does not know that code reads `rights_denied` (`agent_hub.compat`)."""
    from agent_runner.sync.ws import FEATURES  # noqa: PLC0415 - the announcement of the live channel

    async def body(r: R10) -> None:
        r.ok.pipeline.env.desired = {"limits": {"api": 2}}
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert "merge_release" not in r.ok.hub.requests[0]
        assert refused(op) == "runner_outdated"

    assert "code.runner_outdated" in FEATURES
    assert compat.device_code(releases.OUTDATED_CODE, knows=False, op_type="github.merge") == "rights_denied"

    released(store_dsn, tmp_path, {"merge": MERGED}, body)


def test_a_hub_before_the_merge_request_gets_no_target_and_nothing_merges(store_dsn: str, tmp_path: Path) -> None:
    """A hub of `limits.api` 5 to 7 takes no `merge_target`: the runner sends none, and a hub of this change refuses
    such a merge (`runner_outdated`); the device never merges in its place."""
    calls: list[str] = []

    async def body(r: R10) -> None:
        r.ok.pipeline.env.desired = {"limits": {"api": 7, **NAMES}}
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert "merge_target" not in r.ok.hub.requests[0]
        assert refused(op) == "runner_outdated"

    released(store_dsn, tmp_path, {"pull": (200, PULL), "merge": MERGED}, body, calls)
    assert f"PUT /repos/{REPO}/pulls/1/merge" not in calls


@pytest.mark.parametrize(
    ("answer", "code", "text"),
    [
        ({"error": "rights_denied", "reason": "no_grant"}, "rights_denied", merge_answer.MESSAGES["no_grant"]),
        ({"error": "rights_denied", "reason": "release_pull"}, "rights_denied", merge_answer.MESSAGES["release_pull"]),
        ({"error": "merge_outdated", "reason": "stale_head"}, "merge_outdated", merge_answer.MESSAGES["stale_head"]),
        ({"error": "not_found"}, "not_found", merge_answer.NOT_KEPT),
        ({"error": "rights_denied", "reason": "other"}, "rights_denied", merge_answer.MESSAGES["refused"]),
    ],
)
def test_the_hub_s_refusal_of_the_merge_request_is_the_answer(
    store_dsn: str, tmp_path: Path, answer: dict[str, Any], code: str, text: str
) -> None:
    """ADR-1905: the hub refused to ask the merge request (no grant of the person, a release, a moved head, a pull
    request it does not keep): the operation fails with the hub's code and sentence, and nothing merges."""
    calls: list[str] = []

    async def body(r: R10) -> None:
        r.ok.hub.decisions.append({"state": "accepted", "merge_request": answer})
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert op.state == "failed", op.answer
        assert op.answer is not None
        assert (op.answer["error"]["code"], op.answer["error"]["message"]) == (code, text)

    released(store_dsn, tmp_path, {"pull": (200, PULL), "merge": MERGED}, body, calls)
    assert f"PUT /repos/{REPO}/pulls/1/merge" not in calls


@pytest.mark.parametrize(
    "answer",
    [None, {"merge_request": {"id": "x"}}, {"reason": "no_grant"}],
)
def test_without_the_hub_s_merge_request_nothing_merges(
    store_dsn: str, tmp_path: Path, answer: dict[str, Any] | None
) -> None:
    """An accepted merge whose answer names no merge request (a broken hub), names one out of form or names no error:
    the operation fails `upstream_error` and the device merges nothing in the hub's place."""
    calls: list[str] = []

    async def body(r: R10) -> None:
        # a broken hub: answers out of its contract go past the kit's check (`raw`)
        r.ok.hub.raw.append({"state": "accepted"} if answer is None else {"state": "accepted", "merge_request": answer})
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert op.state == "failed", op.answer
        assert op.answer is not None
        assert (op.answer["error"]["code"], op.answer["error"]["message"]) == ("upstream_error", merge_answer.NO_ANSWER)

    released(store_dsn, tmp_path, {"pull": (200, PULL), "merge": MERGED}, body, calls)
    assert f"PUT /repos/{REPO}/pulls/1/merge" not in calls


def test_the_facts_and_the_names() -> None:
    """`release_names` reads the hub's names without case, None from a hub that names none or names them out of form;
    `release_facts` of branches that do not tell anything is unknown, never a pass."""
    names = merge_release.release_names(DESIRED)
    assert names == (frozenset({"staging", "main"}), frozenset({"develop", "staging", "main"}))
    for desired in (None, {}, {"limits": 3}, {"limits": {"api": 3}}, {"limits": {**NAMES, "release_heads": [1]}}):
        assert merge_release.release_names(desired) is None
    assert merge_release.release_names({"limits": {**NAMES, "release_bases": ["MAIN"]}}) == (
        frozenset({"main"}),
        frozenset({"develop", "staging", "main"}),
    )
    assert names is not None
    assert merge_release.release_facts(None, names) == {"base_release": None, "head_release": None}
    assert merge_release.branches_of({"head": "x", "base": None}, REPO) == {
        "base_ref": None,
        "head_ref": None,
        "same_repo": None,
    }


@pytest.mark.parametrize(
    "module", ["agent_runner.operations.pipeline", "agent_runner.operations.register", "agent_runner.github.merge"]
)
def test_the_release_facts_import_without_a_cycle(module: str) -> None:
    """The registration and the pipeline read the release facts from `merge_release`, which imports nothing of the
    runner: `merge` reaches back into the pipeline (`merge_base` -> `archives` -> `snapshot` ->
    `pipeline.existing`), so a module-level import of `merge` there fails in a fresh interpreter."""
    found = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=120, check=False
    )
    assert found.returncode == 0, found.stderr
    tree = ast.parse(Path(merge_release.__file__).read_text(encoding="utf-8"))
    imported = {str(node.module) for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert sorted(imported) == ["__future__", "collections.abc", "typing"]


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({"pull": (404, {})}, "not_found"),
        ({"pull": (500, {})}, "upstream_error"),
        ({"pull": (200, {**PULL, "draft": True})}, "merge_unsupported"),
    ],
)
def test_the_pre_check(store_dsn: str, tmp_path: Path, answers: dict[str, Any], code: str) -> None:
    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        if any(status >= 500 for status, _ in answers.values()):
            op = await r.ok.gave_up(op)  # GitHub failed: held first (HOT-52)
        assert refused(op) == code

    scenario(store_dsn, tmp_path, answers, body)


def test_the_refusal_of_a_draft_names_the_page_and_the_command(store_dsn: str, tmp_path: Path) -> None:
    """ADR-3819: no session merges a draft; its refusal names the two ways a person does."""

    async def body(r: R10) -> None:
        op = await r.run(await r.session(), "github.merge", MERGE)
        assert refused(op) == "merge_unsupported"
        assert op.answer is not None
        text = op.answer["error"]["message"]
        assert text == merge.NOT_OPEN
        assert "on the pull request's page at agent.dfx.swiss" in text
        assert "`agent-platform pr merge <owner/name#number> --own-account`" in text

    scenario(store_dsn, tmp_path, {"pull": (200, {**PULL, "draft": True})}, body)


def test_a_protected_base(store_dsn: str, tmp_path: Path) -> None:
    async def body(r: R10) -> None:
        await r.ok.settings([REPO], protected=["develop"])
        assert refused(await r.run(await r.session(), "github.merge", MERGE)) == "branch_protected"

    scenario(store_dsn, tmp_path, {}, body)


def test_malformed_reviews_and_checks(store_dsn: str, tmp_path: Path) -> None:
    reviews = [{"id": 5, "user": {"login": "x"}, "state": "APPROVED", "commit_id": HEAD, "body": None}, {"id": "bad"}]
    answers = {"reviews": (200, reviews), "runs": (200, {"check_runs": "x"}), "status": (200, {"statuses": []})}

    async def body(r: R10) -> None:
        sid = await r.session()
        listed = await r.run(sid, "github.list_reviews", {"repo": REPO, "number": 1})
        assert listed.result is not None, listed.answer
        assert [item["id"] for item in listed.result["reviews"]] == [5]
        checks = await r.run(sid, "github.get_checks", {"repo": REPO, "ref": HEAD})
        assert checks.state == "failed"

    scenario(store_dsn, tmp_path, answers, body)


def test_the_push_guard_of_the_merge_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    async def checked(_request: Any) -> PrecheckResult:
        return PrecheckResult(dedupe={"x": 1})

    class Client:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *_exc: object) -> None:
            return None

    async def repository(_github: object, _repo: str) -> dict[str, Any]:
        return {"default_branch": "main"}

    monkeypatch.setattr(push, "check", checked)
    monkeypatch.setattr(access, "client", lambda _request: Client())
    monkeypatch.setattr(access, "repository", repository)

    def request(branch: str, rules: MergeCriteria, separate: bool = False) -> Any:
        settings = SimpleNamespace(merge_criteria=rules, separate_duties=separate)
        return SimpleNamespace(params={"repo": REPO, "branch": branch}, settings=settings)

    assert asyncio.run(merge.guarded_push(request("main", MergeCriteria()))).dedupe == {"x": 1}
    assert asyncio.run(merge.guarded_push(request("feature", MergeCriteria(passed_verdicts=1)))).dedupe == {"x": 1}
    with pytest.raises(CheckFailed) as failed:
        asyncio.run(merge.guarded_push(request("main", MergeCriteria(), separate=True)))
    assert failed.value.code == "branch_protected"
