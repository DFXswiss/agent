"""U-RUN-github (ADR-3800, rule E-76): the facts of a `github.rerun` the runner names to the hub (`rerun_target`), the
sentence of the hub's refusal (check H4d), and the re-run of a run that belongs to no pull request of the task through
the operation pipeline with the GitHub double. Towards a hub before `limits.api` 20 the runner keeps the rule of
ADR-552 (`tests/platform/runner/github/test_actions.py`)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from agent_doubles.github.repos import WorkflowJob, WorkflowRun
from agent_runner.github import actions, rerun_facts
from agent_runner.github.client import GitHubError, GitHubOptions
from agent_runner.operations import register

from .conftest import REPO, GitHub
from .run10_kit import R10, MockDouble, known_user, refused, run10
from .test_actions import PULL, actions_world, client, hello, ok, run_answer, runs_of_feature

MINE = {"full_name": "Octo-Org/Hello"}
PUSH = {
    "event": "push",
    "head_branch": "develop",
    "head_repository": MINE,
    "path": ".github/workflows/release.yml",
}
PUSHED = {
    "repo": REPO,
    "own": False,
    "fork": False,
    "event": "push",
    "branch": "develop",
    "tag": None,
    "workflow": "release.yml",
}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, {}),
        ({"head_repository": {"full_name": "other-user/hello"}}, {"fork": True}),
        ({"head_repository": None}, {"fork": True}),
        ({"head_repository": {"full_name": None}}, {"fork": True}),
        ({"event": None}, {"event": None}),
        ({"event": "Not An Event"}, {"event": None}),
        ({"head_branch": None}, {"branch": None}),
        ({"head_branch": ""}, {"branch": None}),
        ({"head_branch": "b" * 256}, {"branch": None}),
        ({"path": ".github/workflows/ci.yml@refs/heads/develop"}, {"workflow": "ci.yml"}),
        ({"path": "dynamic/pages/pages-build-deployment"}, {"workflow": None}),
        ({"path": None}, {"workflow": None}),
    ],
)
def test_the_facts_of_a_run(changes: dict[str, Any], expected: dict[str, Any]) -> None:
    assert rerun_facts.facts(REPO, {**PUSH, **changes}, own=False) == {**PUSHED, **expected}


@pytest.mark.parametrize(
    ("changes", "reads"),
    [
        ({}, True),
        ({"event": None}, True),
        ({"own": True}, False),
        ({"fork": True}, False),
        ({"branch": None}, False),
        ({"event": "release"}, False),
        ({"event": "pull_request_target"}, False),
    ],
)
def test_the_refs_are_read_only_where_the_hub_needs_them(changes: dict[str, Any], reads: bool) -> None:
    assert rerun_facts.reads_tag({**PUSHED, **changes}) is reads


@pytest.mark.parametrize(
    ("tags", "heads", "found"),
    [
        (404, 200, False),
        (200, 200, True),
        (200, 404, True),
        (404, 404, None),  # the branch is gone, and no tag has its name
        (404, 403, None),
        (403, 200, None),
    ],
)
def test_a_tag_of_the_branch_s_name(tags: int, heads: int, found: bool | None) -> None:
    codes = {"tags": tags, "heads": heads}

    def handle(request: httpx.Request) -> httpx.Response:
        kind, name = request.url.path.removeprefix(f"/repos/{REPO}/git/ref/").split("/", 1)
        assert name == "feature/x"
        return httpx.Response(codes[kind], json={"message": "x"})

    async def main() -> bool | None:
        async with client(handle) as github:
            return await actions._tag(github, REPO, "feature/x")

    assert asyncio.run(main()) is found


def test_a_failure_of_the_moment_is_no_answer_about_the_refs() -> None:
    """It is held and checked again by the pipeline, never named as a fact."""

    async def main() -> None:
        async with client(lambda _request: httpx.Response(502, json={"message": "x"})) as github:
            await actions._tag(github, REPO, "develop")

    with pytest.raises(GitHubError):
        asyncio.run(main())


def test_the_registration_names_the_facts_only_to_a_hub_that_takes_them() -> None:
    noted = {"run_attempt": 1, rerun_facts.DATA: PUSHED}
    assert rerun_facts.field(rerun_facts.TYPE, noted, enabled=True) == {"rerun_target": PUSHED}
    assert rerun_facts.field(rerun_facts.TYPE, noted, enabled=False) == {}
    assert rerun_facts.field(rerun_facts.TYPE, {}, enabled=True) == {}
    assert rerun_facts.field("github.comment", noted, enabled=True) == {}
    for desired, takes in (
        (None, False),
        ({}, False),
        ({"limits": {"api": 19}}, False),
        ({"limits": {"api": True}}, False),
        ({"limits": {"api": 20}}, True),
    ):
        assert rerun_facts.hub_takes(desired) is takes


def test_towards_an_older_hub_only_the_task_s_own_run_passes() -> None:
    older, own = {"limits": {"api": 19}}, {**PUSHED, "own": True}
    error = rerun_facts.older_hub(rerun_facts.TYPE, {rerun_facts.DATA: PUSHED}, older)
    assert error is not None
    assert (error["code"], error["message"]) == ("rights_denied", rerun_facts.NOT_OWN)
    assert rerun_facts.older_hub(rerun_facts.TYPE, {rerun_facts.DATA: own}, older) is None
    assert rerun_facts.older_hub(rerun_facts.TYPE, {rerun_facts.DATA: PUSHED}, {"limits": {"api": 20}}) is None
    assert rerun_facts.older_hub(rerun_facts.TYPE, {}, older) is None
    assert rerun_facts.older_hub("github.comment", {rerun_facts.DATA: PUSHED}, older) is None


def test_every_reason_has_a_sentence_that_names_the_way_that_works() -> None:
    for reason, text in rerun_facts.SENTENCES.items():
        assert rerun_facts.parse_refused({"refused": reason}) == reason
        assert rerun_facts.sentence(reason) == text
        assert "agent-platform workflow-run rerun" in text
        assert "on GitHub" in text
    assert rerun_facts.sentence(None) == rerun_facts.GENERAL
    assert rerun_facts.parse_refused(None) is None


@pytest.mark.parametrize("value", [{}, {"refused": "never"}, {"refused": ["tag"]}, {"refused": "tag", "x": 1}, "tag"])
def test_an_answer_of_another_form_is_no_decision(value: Any) -> None:
    with pytest.raises(ValueError, match="decision"):
        rerun_facts.parse_refused(value)


def test_an_accepted_answer_names_nothing_of_it() -> None:
    answer = {"state": "rejected", "error_code": "rights_denied", "rerun_target": {"refused": "tag"}}
    assert register.parse_decision(answer).rerun_refused == "tag"
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "accepted", "rerun_target": {"refused": "tag"}})


# -- the pipeline with the GitHub double ------------------------------------------------------------------------------


def hub_decides(r: R10, reason: str | None) -> None:
    """A hub of `limits.api` 20 that refuses every re-run that names a run of another than the task's own pull request
    with `reason` (None: it passes), as `agent_hub.operations.rerun` answers."""

    def decide(body: dict[str, Any]) -> dict[str, Any] | None:
        named = body.get("rerun_target")
        if named is None or named["own"] or reason is None:
            return None
        return {"state": "rejected", "error_code": "rights_denied", "rerun_target": {"refused": reason}}

    r.ok.hub.decider = decide
    r.ok.pipeline.env.desired = {"limits": {"api": rerun_facts.HUB_API}}


def named(r: R10) -> dict[str, Any]:
    return dict(r.ok.hub.requests[-1]["rerun_target"])


def test_a_run_of_another_branch_runs_again_when_the_hub_lets_it(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    """The measured case: a failed push run on a branch that belongs to no pull request of the task."""
    github = start_github(world=actions_world())
    repo = hello(github)
    pushed = WorkflowRun(8100, "release", str(repo.branch("topic")), "topic", event="push", created=70)
    pushed.jobs.append(WorkflowJob(7100, "release", conclusion="failure"))
    repo.workflow_runs.append(pushed)
    repo.refs["refs/tags/v1"] = str(repo.branch("topic"))
    tagged = WorkflowRun(8200, "release", str(repo.branch("topic")), "v1", event="push", created=80)
    repo.workflow_runs.append(tagged)

    async def body(r: R10) -> None:
        sid = await r.session()
        hub_decides(r, None)
        done = ok(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 8100}), "github.rerun")
        assert (done["run_attempt"], done["failed_only"], pushed.run_attempt) == (2, True, 2)
        assert named(r) == {**PUSHED, "branch": "topic", "tag": False}
        hub_decides(r, "tag")
        held = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 8200})
        assert refused(held) == "rights_denied"
        assert held.answer is not None
        assert held.answer["error"]["message"] == rerun_facts.SENTENCES["tag"]
        assert named(r) == {**PUSHED, "branch": "v1", "tag": True}
        assert tagged.run_attempt == 1

    run10(store_dsn, github, tmp_path, body)


class RolledBack:
    """A sealer without a workgroup key for the first attempt, during whose wait the hub goes back to `limits.api`
    19."""

    def __init__(self, r: R10) -> None:
        self.r = r
        self.sealer = r.ok.pipeline.sealer
        self.waited = False

    async def seal(self, conn: Any, draft: Any, **more: Any) -> Any:
        if not self.waited:
            self.waited = True
            self.r.ok.pipeline.env.desired = {"limits": {"api": rerun_facts.HUB_API - 1}}
            return None
        return await self.sealer.seal(conn, draft, **more)


def test_a_hub_rolled_back_during_the_wait_for_the_key_lets_no_other_run_pass(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    """Red on the old state: the version was judged once before the wait, so the run was registered without its facts
    and the older hub accepted it."""
    github = start_github(world=actions_world())
    _sha, run = runs_of_feature(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        hub_decides(r, None)
        pipeline: Any = r.ok.pipeline
        pipeline.sealer = RolledBack(r)
        held = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001})
        assert refused(held) == "rights_denied"
        assert held.answer is not None
        assert held.answer["error"]["message"] == rerun_facts.NOT_OWN
        sent = r.ok.hub.requests[-1]
        assert (sent["local_check"], "rerun_target" in sent) == ("rejected", False)
        assert run.run_attempt == 1

    run10(store_dsn, github, tmp_path, body)


def test_the_hub_s_refusal_reaches_the_session_and_the_own_run_goes_on(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    github = start_github(world=actions_world())
    _sha, run = runs_of_feature(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        hub_decides(r, "coordinated")
        held = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001})
        assert refused(held) == "rights_denied"
        assert held.answer is not None
        assert held.answer["error"]["message"] == rerun_facts.SENTENCES["coordinated"]
        assert named(r)["tag"] is False  # a pull request's run: no ref is read
        assert not any("/git/ref/" in line for line in r.journal())
        assert run.run_attempt == 1
        ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        ok(await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001}, key="own"), "github.rerun")
        assert (named(r)["own"], run.run_attempt) == (True, 2)

    run10(store_dsn, github, tmp_path, body)


def test_a_run_of_a_deleted_fork_is_named_a_fork_s(store_dsn: str, tmp_path: Path) -> None:
    posted: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response | None:
        path = request.url.path
        if request.method == "POST":
            posted.append(path)
            return httpx.Response(201, json={})
        if path == f"/repos/{REPO}":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == f"/repos/{REPO}/actions/runs/9001":
            return httpx.Response(200, json=run_answer(head_branch="patch-1", head_repository=None))
        return httpx.Response(404, json={"message": "Not Found"})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        sid = await r.session()
        hub_decides(r, "fork")
        held = await r.run(sid, "github.rerun", {"repo": REPO, "run_id": 9001})
        assert refused(held) == "rights_denied"
        assert (named(r)["fork"], named(r)["tag"]) == (True, None)
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)
