"""U-RUN-github (ADR-1259): `github.workflow_dispatch` - the formal rules, the pre-check, the hub's decision, the
executor and the pipeline (a real PostgreSQL, the GitHub double, and a mock transport for the answers the double does
not give).

- the allowlist (a hit, a miss in the repository and in the workflow), the hard deny no entry lifts, the release
  branches in any case, a tag, a full ref name and a SHA, the parameter rules of `workflow` and `inputs`;
- the pre-check reads the open pull requests of the branch in the repository itself (`?head=<owner>:<ref>`; a closed
  one, a fork's branch, another branch name are not reported) and names them to the hub as link tags; the hub decides
  from its own links of the task (rule E-76, check H4c, emulated here on the facts of the registration as
  `agent_hub.operations.dispatch` decides - its own suite is `tests/platform/hub/operations/test_dispatch.py`): a task
  without a pull request, a branch without one, another task's pull request, a closed one are refused with the
  sentence; a missing branch, a workflow file that is missing, a directory, too big to send or without the trigger, one
  the branch changed or added (also through a stacked pull request) are refused by the facts of GitHub;
- the executor carries out only the hub's decision: an answer that names no tag of the registration, or a hub that
  takes no facts, fails `upstream_error` with `decision_missing` and nothing is read or started;
- the dispatch with GitHub's run details, without them (`run_id` null with a note) and GitHub's refusals; the tip and
  the run held to the checked head; the run's status read with `github.get_job_logs`;
- the rights profiles that allow the type, its dedupe fields and its windows.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_hub.operations import types as hub_types
from agent_hub.profiles import model as profiles
from agent_runner.crypto import context as crypto_context
from agent_runner.github import dispatch, dispatch_facts, dispatch_policy
from agent_runner.github.client import GitHubError, GitHubOptions
from agent_runner.operations import checks, register
from agent_runner.operations import dedupe as op_dedupe
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed

from ..operations.test_checks import SETTINGS, request
from ..reconcile.rig import scope_key
from .conftest import REPO, GitHub
from .run10_kit import R10, MockDouble, known_user, refused, run10
from .test_actions import PULL, actions_world, client, failed, hello, ok

VISUAL = "visual-update.yml"
TRIGGERED = "on:\n  pull_request:\n  workflow_dispatch:\n    inputs:\n      update:\n        type: string\n"
COMMENTED = "on: [push]  # workflow_dispatch is not wanted here\n# workflow_dispatch:\njobs: {}\n"
OWN = {"repo": REPO, "workflow": VISUAL, "ref": "feature"}
LISTED = {
    REPO: frozenset(
        {VISUAL, "lint.yml", "missing.yml", "nested.yml", "big.yml", "binary.yml", "changed.yml", "fresh.yml"}
    )
}
TAG_A = "A" * 43
TAG_B = "B" * 42 + "A"


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The allowlist names the workflows of `octo-org/hello` the tests start."""
    monkeypatch.setattr(dispatch_policy, "ALLOWED", LISTED)


# -- the formal rules ------------------------------------------------------------------------------------------------

ALL = replace(SETTINGS, repositories=frozenset({"dfxswiss/app", "realunitch/app", "octo-org/hello"}))
APP = {"repo": "DFXswiss/app", "workflow": VISUAL, "ref": "feat/x"}


def checked(params: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return checks.check(request("github.workflow_dispatch", params, **{"settings": ALL, **changes}))


def refusal(params: dict[str, Any], **changes: Any) -> CheckFailed:
    with pytest.raises(CheckFailed) as caught:
        checked(params, **changes)
    return caught.value


def test_the_allowlist_names_the_workflows_of_the_two_apps() -> None:
    """The initial entries (ADR-1259 section 2): the visual baselines of DFXswiss/app and the goldens of
    RealUnitCH/app, the repository in any case, the file name exactly; no entry falls under the hard deny."""
    found = checked({**APP, "ref": "refs/heads/feat/x", "inputs": {"update": "all", "_b-2": ""}})
    assert found == {**APP, "inputs": {"update": "all", "_b-2": ""}}
    assert checked({"repo": "RealUnitCH/app", "workflow": "golden-regenerate.yaml", "ref": "fix-goldens"})
    assert dispatch_policy.listed("dfxswiss/APP", VISUAL)
    for repo, workflow in (
        ("DFXswiss/app", "golden-regenerate.yaml"),
        ("DFXswiss/app", "Visual-Update.yml"),
        ("DFXswiss/app", "ci.yml"),
        ("RealUnitCH/app", VISUAL),
        ("octo-org/hello", VISUAL),
    ):
        miss = refusal({**APP, "repo": repo, "workflow": workflow})
        assert (miss.code, miss.message) == ("rights_denied", dispatch_policy.NOT_LISTED), (repo, workflow)
    assert not any(dispatch_policy.denied(name) for names in dispatch_policy.ALLOWED.values() for name in names)


@pytest.mark.parametrize(
    "workflow",
    ["deploy-preview.yml", "Release.yaml", "app-prd.yml", "prod-smoke.yml", "PRODUCTION.yml", "publish_docs.yaml"],
)
def test_the_hard_deny_holds_whatever_the_allowlist_says(monkeypatch: pytest.MonkeyPatch, workflow: str) -> None:
    monkeypatch.setattr(dispatch_policy, "ALLOWED", {"dfxswiss/app": frozenset({workflow})})
    denied = refusal({**APP, "workflow": workflow})
    assert (denied.code, denied.message) == ("rights_denied", dispatch_policy.DENIED)


@pytest.mark.parametrize(
    ("ref", "message"),
    [
        ("develop", dispatch_policy.RELEASE_REF),
        ("Develop", dispatch_policy.RELEASE_REF),
        ("STAGING", dispatch_policy.RELEASE_REF),
        ("main", dispatch_policy.RELEASE_REF),
        ("refs/heads/Main", dispatch_policy.RELEASE_REF),
        ("mAsTeR", dispatch_policy.RELEASE_REF),
        ("refs/tags/v1.2.3", dispatch_policy.NOT_BRANCH),
        ("abc1234", dispatch_policy.NOT_BRANCH),
        ("A" * 40, dispatch_policy.NOT_BRANCH),
    ],
)
def test_a_dispatch_never_names_a_release_branch_a_tag_or_a_sha(ref: str, message: str) -> None:
    found = refusal({**APP, "ref": ref})
    assert (found.code, found.message) == ("rights_denied", message)


def test_the_other_formal_rules_of_a_dispatch() -> None:
    """A protected branch of the workgroup, a repository outside its list, no GitHub connection."""
    assert refusal({**APP, "ref": "release/1.2"}).code == "branch_protected"
    narrow = replace(SETTINGS, repositories=frozenset({"example-org/example-repo"}))
    assert refusal(APP, settings=narrow).code == "repo_not_allowed"
    assert refusal(APP, connected=False).code == "github_not_connected"


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"workflow": ".github/workflows/visual-update.yml"}, "/params/workflow"),
        ({"workflow": "sub/visual-update.yml"}, "/params/workflow"),
        ({"workflow": "visual-update.json"}, "/params/workflow"),
        ({"workflow": "-x.yml"}, "/params/workflow"),
        ({"workflow": "x" * 96 + ".yml"}, "/params/workflow"),
        ({"workflow": 7}, "/params/workflow"),
        ({"ref": "a..b"}, "/params/ref"),
        ({"inputs": {f"k{n}": "v" for n in range(dispatch_policy.MAX_INPUTS + 1)}}, "/params/inputs"),
        ({"inputs": {"k": "v" * (dispatch_policy.MAX_INPUT_LENGTH + 1)}}, "/params/inputs"),
        ({"inputs": {"k": 1}}, "/params/inputs"),
        ({"inputs": {"1k": "v"}}, "/params/inputs"),
        ({"inputs": {"k k": "v"}}, "/params/inputs"),
        ({"inputs": ["k"]}, "/params/inputs"),
        ({"run_id": 1}, "/params/run_id"),
    ],
)
def test_the_parameters_of_a_dispatch(changes: dict[str, Any], pointer: str) -> None:
    found = refusal({**APP, **changes})
    assert (found.code, found.pointers) == ("params_invalid", [pointer])


def test_the_bounds_of_the_inputs() -> None:
    most = {f"k{n}": "v" * dispatch_policy.MAX_INPUT_LENGTH for n in range(dispatch_policy.MAX_INPUTS)}
    assert checked({**APP, "inputs": most})["inputs"] == most
    assert checked({**APP, "inputs": {}})["inputs"] == {}


def test_the_trigger_is_read_outside_comments() -> None:
    assert dispatch.declares(TRIGGERED)
    assert dispatch.declares("on: [push, workflow_dispatch]\n")
    assert dispatch.declares("on: workflow_dispatch")
    assert not dispatch.declares(COMMENTED)
    assert not dispatch.declares("on:\n  my_workflow_dispatcher:\n  workflow_dispatch-x:\n")
    assert not dispatch.declares("")


# -- the open pull requests of the branch: the facts the hub decides on ---------------------------------------------


def open_heads(answer: Any) -> tuple[Any, list[dict[str, str]]]:
    """`_open_heads` of branch `feature` of `REPO` against GitHub's answer `answer` to the list; the queries it sent."""
    queries: list[dict[str, str]] = []

    def handle(http: httpx.Request) -> httpx.Response:
        assert http.url.path == "/repos/octo-org/hello/pulls"
        queries.append(dict(http.url.params))
        return httpx.Response(200, json=answer)

    async def main() -> Any:
        async with client(handle) as github:
            return await dispatch._open_heads(github, REPO, "feature")

    return asyncio.run(main()), queries


def pull(number: Any = 1, *, state: str = "open", **head: Any) -> dict[str, Any]:
    found = {"repo": {"full_name": "Octo-Org/Hello"}, "ref": "feature", "sha": "b" * 40, **head}
    return {"number": number, "state": state, "head": found, "base": {"ref": "feature-a"}}


def test_the_open_pull_requests_of_the_branch_of_the_repository_itself() -> None:
    """The device reads facts and decides nothing about the task: every open pull request whose head is the branch of
    the repository itself, whatever its base; whether one is the task's is the hub's (`dispatch_facts`)."""
    found, queries = open_heads([pull(1), pull(2, sha="b" * 40)])
    assert found == [(1, "b" * 40), (2, "b" * 40)]
    assert queries == [{"head": "octo-org:feature", "state": "open", "per_page": "20"}]
    assert open_heads([pull(state="closed")])[0] == []
    assert open_heads([pull(repo={"full_name": "other-user/hello"})])[0] == []  # a fork's branch of the same name
    assert open_heads([pull(repo=None)])[0] == []  # a deleted fork
    assert open_heads([pull(ref="Feature")])[0] == []
    assert open_heads({"message": "not a list"})[0] == []
    assert len(open_heads([pull(n) for n in range(1, 30)])[0]) == dispatch.MAX_PULLS
    for broken in (pull(sha="not-a-sha"), pull(number="1")):
        with pytest.raises(GitHubError):
            open_heads([broken])


def test_the_comparison_is_with_the_repository_s_default_branch() -> None:
    assert dispatch._default_branch({"default_branch": "develop"}) == "develop"
    for broken in ({}, {"default_branch": 7}, {"default_branch": "a..b"}):
        with pytest.raises(GitHubError):
            dispatch._default_branch(broken)


def test_the_facts_and_the_decision_of_the_hub() -> None:
    """`dispatch_facts`: the gate of the hub's interface, the tags of the registration, the hub's answer and the
    executor's check that the hub decided (rule E-76: no record of the device, no default)."""
    assert dispatch_facts.hub_takes_facts({"limits": {"api": 3}})
    assert dispatch_facts.hub_takes_facts({"limits": {"api": 4}})
    for desired in (None, {}, {"limits": {"api": 2}}, {"limits": {"api": True}}, {"limits": 3}):
        assert not dispatch_facts.hub_takes_facts(desired)
    key = scope_key("wg", "01930001-0000-7000-8000-000000000001", 2)
    facts = dispatch_facts.registration("Octo-Org/Hello", [1, 7], workgroup_key=key, epoch=2)
    link_key = crypto_context.pr_link_key(key)
    tags = [crypto_context.pr_link_tag(link_key, REPO, number) for number in (1, 7)]
    assert facts == {"epoch": 2, "tags": tags}  # the tags a device registers its links with (`contexts.prlinks`)
    assert dispatch_facts.parse(None) is None
    assert dispatch_facts.parse({"tag": TAG_A}) == TAG_A
    for broken in ({"tag": "short"}, {"tag": 7}, {"tag": TAG_A, "x": 1}, [TAG_A], TAG_A):
        with pytest.raises(ValueError, match="decision"):
            dispatch_facts.parse(broken)
    registered = {dispatch_facts.DATA: {"epoch": 1, "tags": [TAG_A, TAG_B]}}
    dispatch_facts.carried_out({dispatch_facts.DATA: TAG_B}, registered)
    for answered, sent in (
        ({}, registered),  # the hub named no tag
        (None, registered),
        ({dispatch_facts.DATA: "C" * 43}, registered),  # a tag the registration did not report
        ({dispatch_facts.DATA: TAG_A}, {}),  # a registration without facts (a hub before them)
        ({dispatch_facts.DATA: TAG_A}, None),
        ({dispatch_facts.DATA: TAG_A}, {dispatch_facts.DATA: {"epoch": 1}}),
    ):
        with pytest.raises(OperationFailed) as caught:
            dispatch_facts.carried_out(answered, sent)
        assert (caught.value.code, caught.value.message) == ("upstream_error", dispatch_facts.NO_DECISION)


def test_the_hub_s_answer_names_the_tag_it_matched() -> None:
    found = register.parse_decision({"state": "accepted", "dispatch_pull": {"tag": TAG_A}})
    assert found.dispatch_pull == TAG_A
    assert register.parse_decision({"state": "accepted"}).dispatch_pull is None
    for broken in ({"tag": "short"}, {}, "x"):
        with pytest.raises(ValueError, match="decision"):
            register.parse_decision({"state": "accepted", "dispatch_pull": broken})
    with pytest.raises(ValueError, match="decision"):  # only with an accepted decision
        register.parse_decision({"state": "rejected", "error_code": "rights_denied", "dispatch_pull": {"tag": TAG_A}})


# -- the executor ----------------------------------------------------------------------------------------------------


CHECKED = "b" * 40
CANCELS: list[str] = []
"""The runs the last `dispatch_with` cancelled."""
REGISTERED = {dispatch_facts.DATA: {"epoch": 1, "tags": [TAG_A]}}


def dispatch_with(
    answer: httpx.Response,
    *,
    company_app: str | None = None,
    tip: tuple[int, Any] = (200, {"ref": "refs/heads/feature", "object": {"sha": CHECKED, "type": "commit"}}),
    run: tuple[int, Any] = (200, {"id": 77, "head_sha": CHECKED}),
    cancel: tuple[int, Any] = (202, {}),
    decided: dict[str, Any] | None = None,
    registered: dict[str, Any] | None = None,
    **params: Any,
) -> Any:
    """The executor against the branch's tip `tip`, the answer `answer` to its post, the run `run` GitHub reads back
    and the answer `cancel` to a cancel, with the hub's decision `decided` (default: the tag the registration
    `registered` reported); the posted dispatch bodies are kept, the cancels in `CANCELS`, every request in `READS`
    (`ops.executor` is left out: the error the body raises is returned)."""
    posted: list[bytes] = []
    CANCELS.clear()
    READS.clear()
    path = "/repos/octo-org/hello/actions/workflows/visual-update.yml/dispatches"
    routes = {
        ("GET", "/repos/octo-org/hello/git/ref/heads/feature"): tip,
        ("GET", "/repos/octo-org/hello/actions/runs/77"): run,
        ("POST", "/repos/octo-org/hello/actions/runs/77/cancel"): cancel,
    }

    def handle(http: httpx.Request) -> httpx.Response:
        READS.append(http.url.path)
        if (http.method, http.url.path) == ("POST", path):
            posted.append(http.content)
            return answer
        if http.url.path.endswith("/cancel"):
            CANCELS.append(http.url.path)
        status, payload = routes[(http.method, http.url.path)]
        return httpx.Response(status, json=payload)

    data = {"head_sha": CHECKED, dispatch_facts.DATA: [1]}
    operation = SimpleNamespace(
        checked={dispatch_facts.DATA: TAG_A} if decided is None else decided,
        registration=REGISTERED if registered is None else registered,
    )
    context = OperationContext(None, operation, None, {**OWN, **params}, data, 1, None)  # type: ignore[arg-type]

    async def main() -> Any:
        async with client(handle) as github:
            github.company_app = company_app
            return await dispatch.dispatch(context, github)

    try:
        return asyncio.run(main()), posted
    except (OperationFailed, GitHubError) as error:
        return error, posted


READS: list[str] = []
"""Every request the last `dispatch_with` sent."""


def test_the_executor_carries_out_only_the_hub_s_decision() -> None:
    """Rule E-76: without the hub's tag of one of the registration's pull requests nothing is read or started - the
    device never falls back on its own records or a default."""
    started = httpx.Response(200, json={"workflow_run_id": 77, "html_url": "https://github.example/x/77"})
    for decided, registered in (
        ({}, REGISTERED),  # the hub answered no tag (a repetition after the link was removed)
        ({dispatch_facts.DATA: TAG_B}, REGISTERED),  # a tag the registration did not report
        ({dispatch_facts.DATA: TAG_A}, {}),  # the registration named no facts: a hub before `limits.api` 3
    ):
        error, posted = dispatch_with(started, decided=decided, registered=registered)
        assert isinstance(error, OperationFailed)
        assert (error.code, error.message, posted, READS) == ("upstream_error", dispatch_facts.NO_DECISION, [], [])


def test_the_executor_of_a_dispatch() -> None:
    url = "https://github.example/octo-org/hello/actions/runs/77"
    found, posted = dispatch_with(
        httpx.Response(200, json={"workflow_run_id": 77, "run_url": "https://api.x/77", "html_url": url}),
        inputs={"update": "all"},
    )
    assert found == {"run_id": 77, "html_url": url, "workflow": VISUAL, "ref": "feature", "head_sha": "b" * 40}
    assert posted == [b'{"ref":"feature","return_run_details":true,"inputs":{"update":"all"}}']
    # a GitHub without the run details: the dispatch went through, the run is not named
    for answer in (httpx.Response(204), httpx.Response(200, json={"workflow_run_id": None})):
        found, posted = dispatch_with(answer)
        assert found["run_id"] is None
        assert found["note"] == dispatch.NO_RUN_ID
        assert found["html_url"] == "https://github.example/octo-org/hello/actions/workflows/visual-update.yml"
        assert posted == [b'{"ref":"feature","return_run_details":true}']
    # GitHub's refusal: an input the workflow does not declare, a conflict, a 403 that is no access refusal
    for status, message in ((422, "Unexpected inputs provided"), (409, "x"), (403, "Must have admin rights")):
        error, _posted = dispatch_with(httpx.Response(status, json={"message": message}))
        assert isinstance(error, OperationFailed), status
        assert (error.code, error.message) == ("rights_denied", dispatch.REFUSED)
    # an access refusal and a company App's missing permission are passed on (the executor names the step)
    refusal_403 = httpx.Response(403, json={"message": "Resource not accessible by integration"})
    for app in (None, "octo-agent"):
        error, _posted = dispatch_with(refusal_403, company_app=app)
        assert isinstance(error, GitHubError)
        assert error.kind == "forbidden"
    error, _posted = dispatch_with(httpx.Response(500, json={}))
    assert (type(error), error.kind) == (GitHubError, "server_error")
    error, _posted = dispatch_with(httpx.Response(200, json={"workflow_run_id": 77, "html_url": "http://x"}))
    assert (type(error), error.kind) == (GitHubError, "invalid_response")
    assert CANCELS == []


def test_the_executor_holds_the_checked_head() -> None:
    """ADR-1259 section 4: the dispatch names the branch and GitHub runs its tip, so a push after the check must never
    run a workflow file nobody checked."""
    url = "https://github.example/octo-org/hello/actions/runs/77"
    started = httpx.Response(200, json={"workflow_run_id": 77, "html_url": url})
    # the tip moved before the post, or the branch is gone: nothing is started
    for tip in ((200, {"object": {"sha": "c" * 40}}), (404, {"message": "Not Found"})):
        error, posted = dispatch_with(started, tip=tip)
        assert isinstance(error, OperationFailed)
        assert (error.code, error.message, posted) == ("rights_denied", dispatch.MOVED, [])
    error, posted = dispatch_with(started, tip=(500, {}))
    assert (type(error), error.kind, posted) == (GitHubError, "server_error", [])
    # a push between the read of the tip and the post: GitHub ran the other head, the run is cancelled
    error, posted = dispatch_with(started, run=(200, {"id": 77, "head_sha": "c" * 40}))
    assert isinstance(error, OperationFailed)
    assert (error.code, error.message) == ("rights_denied", dispatch.OTHER_HEAD.format(run_id=77, head="c" * 40))
    assert (len(posted), CANCELS) == (1, ["/repos/octo-org/hello/actions/runs/77/cancel"])
    # the cancel fails: the operation still fails and names the run to cancel by hand
    error, _posted = dispatch_with(started, run=(200, {"id": 77, "head_sha": "c" * 40}), cancel=(409, {"message": "x"}))
    assert isinstance(error, OperationFailed)
    assert error.message == dispatch.NOT_CANCELLED.format(run_id=77, head="c" * 40, url=url)
    # the run's head cannot be read (no run, no head): cancelled as well
    for run in ((404, {"message": "Not Found"}), (200, {"id": 77, "head_sha": None})):
        error, _posted = dispatch_with(started, run=run)
        assert isinstance(error, OperationFailed)
        assert error.message == dispatch.OTHER_HEAD.format(run_id=77, head="an unreadable head")
        assert CANCELS == ["/repos/octo-org/hello/actions/runs/77/cancel"]
    # a GitHub without the run details (204): only the read of the tip holds the head, no run is read or cancelled
    found, posted = dispatch_with(httpx.Response(204), run=(500, {}))
    assert (found["run_id"], found["note"], len(posted), CANCELS) == (None, dispatch.NO_RUN_ID, 1, [])


# -- the hub's decision, emulated on the facts of the registration --------------------------------------------------


class Links:
    """The hub's links of the task (`hub.pr_link`): the pull requests of `REPO` linked to the task; check H4c decides
    on them as `agent_hub.operations.dispatch` does (the tags under the registration's epoch, the first that
    matches)."""

    def __init__(self, *numbers: int) -> None:
        self.numbers = set(numbers)

    def decide(self, body: dict[str, Any]) -> dict[str, Any] | None:
        if body["type"] != dispatch_facts.TYPE or body["local_check"] != "passed":
            return None
        facts = body.get(dispatch_facts.DATA)
        if facts is None:
            return {"state": "rejected", "error_code": "params_invalid"}
        key = crypto_context.pr_link_key(scope_key("wg", body["wg_id"], facts["epoch"]))
        mine = {crypto_context.pr_link_tag(key, REPO, number) for number in self.numbers}
        for found in facts["tags"]:
            if found in mine:
                return {"state": "accepted", dispatch_facts.DATA: {"tag": found}}
        return {"state": "rejected", "error_code": "rights_denied"}


def hub_links(r: R10, *numbers: int, api: int = 3) -> Links:
    """Installs the emulated check H4c and a hub of `limits.api` `api`."""
    links = Links(*numbers)
    r.ok.hub.decider = links.decide
    r.ok.pipeline.env.desired = {"limits": {"api": api}}
    return links


def tags_of(body: dict[str, Any], *numbers: int) -> dict[str, Any]:
    """`dispatch_pull` a registration names for the pull requests `numbers`."""
    epoch = body[dispatch_facts.DATA]["epoch"]
    key = crypto_context.pr_link_key(scope_key("wg", body["wg_id"], epoch))
    return {"epoch": epoch, "tags": [crypto_context.pr_link_tag(key, REPO, number) for number in numbers]}


# -- the pipeline with the GitHub double -----------------------------------------------------------------------------


def dispatch_world() -> dict[str, Any]:
    """The world of `test_actions`; `main` carries the workflows `visual-update.yml` (with the trigger), `lint.yml`
    (the trigger only in comments) and `changed.yml`, which `feature` (pull request #1) and `topic` (no pull request)
    take from it; `feature` changes `changed.yml` and adds `fresh.yml`, both with the trigger."""
    data = actions_world()
    files = {
        f".github/workflows/{VISUAL}": TRIGGERED,
        ".github/workflows/lint.yml": COMMENTED,
        ".github/workflows/changed.yml": TRIGGERED,
    }
    for branch in data["repositories"][0]["branches"]:
        if branch["name"] == "main":
            branch["commits"].append({"files": copy.deepcopy(files)})
        if branch["name"] == "feature":
            changed = {
                ".github/workflows/changed.yml": TRIGGERED + "jobs: {}\n",
                ".github/workflows/fresh.yml": TRIGGERED,
            }
            branch["commits"].append({"files": changed})
    # a branch stacked on `feature`: it takes the changed `changed.yml` from there unchanged
    stacked = {"name": "stacked", "from": "feature", "commits": [{"files": {"docs/stacked.md": "stacked\n"}}]}
    data["repositories"][0]["branches"].append(stacked)
    return data


def message(op: Any) -> str:
    text: str = op.answer["error"]["message"]
    return text


def test_a_dispatch_on_the_head_branch_of_the_task_s_pull_request(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, listed: None
) -> None:
    github = start_github(world=dispatch_world())
    repo = hello(github)
    sha = repo.branch("feature")

    async def body(r: R10) -> None:
        links = hub_links(r)
        sid = await r.session()
        # a task without a pull request starts nothing: the device names no tag, the hub refuses
        lonely = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(lonely), message(lonely)) == ("rights_denied", dispatch.NOT_OWN)
        assert r.ok.hub.requests[-1][dispatch_facts.DATA]["tags"] == []
        ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        # the pull request is open but not (yet) the task's at the hub: refused, whatever this device recorded
        mine = await r.run(sid, "github.workflow_dispatch", OWN, key="before-link")
        assert (refused(mine), message(mine)) == ("rights_denied", dispatch.NOT_OWN)
        links.numbers.add(1)  # the hub's link of the task (`POST /v1/device/pr-links`)

        params = {**OWN, "inputs": {"update": "all"}}
        started = ok(await r.run(sid, "github.workflow_dispatch", params), "github.workflow_dispatch")
        registration = r.ok.hub.requests[-1]
        assert registration[dispatch_facts.DATA] == tags_of(registration, 1)
        run = repo.workflow_runs[-1]
        assert started == {
            "run_id": run.id,
            "html_url": f"https://github.example/octo-org/hello/actions/runs/{run.id}",
            "workflow": VISUAL,
            "ref": "feature",
            "head_sha": sha,
        }
        assert (run.event, run.head_branch, run.head_sha, run.status) == ("workflow_dispatch", "feature", sha, "queued")
        # the run's status and conclusion: github.get_job_logs with its ID
        status = ok(await r.run(sid, "github.get_job_logs", {"repo": REPO, "run_id": run.id}), "github.get_job_logs")
        state = status["runs"][0]
        assert (status["head_sha"], state["status"], state["conclusion"]) == (sha, "queued", None)

        count = len(repo.workflow_runs)
        # a branch without a pull request: the hub refuses; a branch that does not exist: GitHub's fact
        topic = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "topic"})
        assert (refused(topic), message(topic)) == ("rights_denied", dispatch.NOT_OWN)
        nope = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "nope"})
        assert (refused(nope), message(nope)) == ("not_found", dispatch.NO_BRANCH)
        # another task's pull request (#2 of `topic`, no link of this task): refused by the hub
        ok(await r.run(sid, "github.create_pull_request", {**PULL, "head": "topic"}), "github.create_pull_request")
        other = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "topic"}, key="other-task")
        assert (refused(other), message(other)) == ("rights_denied", dispatch.NOT_OWN)
        # the pull request was closed: the device reports it no more, the hub refuses
        repo.pulls[1].state = "closed"
        closed = await r.run(sid, "github.workflow_dispatch", OWN, key="closed")
        assert (refused(closed), message(closed)) == ("rights_denied", dispatch.NOT_OWN)
        assert r.ok.hub.requests[-1][dispatch_facts.DATA]["tags"] == []
        assert len(repo.workflow_runs) == count

    run10(store_dsn, github, tmp_path, body)


def test_the_workflow_file_of_a_dispatch(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, listed: None
) -> None:
    """On the branch of the task's pull request: a workflow without the trigger, one that is missing, one the branch
    changed or added (also through a stacked pull request), and the formal rules before the pre-check."""
    github = start_github(world=dispatch_world())
    repo = hello(github)

    async def body(r: R10) -> None:
        links = hub_links(r, 1)
        sid = await r.session()
        ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        # the trigger only in comments, a workflow that is not on the branch
        lint = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "lint.yml"})
        assert (refused(lint), message(lint)) == ("rights_denied", dispatch.NO_TRIGGER)
        missing = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "missing.yml"})
        assert (refused(missing), message(missing)) == ("not_found", dispatch.NO_WORKFLOW)
        # the branch changed the workflow, or added it: only a person dispatches it
        changed = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "changed.yml"})
        assert (refused(changed), message(changed)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        fresh = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "fresh.yml"})
        assert (refused(fresh), message(fresh)) == ("rights_denied", dispatch.NEW.format(base="main"))
        # a pull request stacked on `feature`: its base holds the same changed file, the default branch does not
        on_feature = {**PULL, "head": "stacked", "base": "feature", "title": "Stacked"}
        ok(await r.run(sid, "github.create_pull_request", on_feature), "github.create_pull_request")
        links.numbers.add(2)
        stacked = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "stacked", "workflow": "changed.yml"})
        assert (refused(stacked), message(stacked)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        # refused before the pre-check: a workflow outside the allowlist, a release branch
        unlisted = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "other.yml"})
        assert (refused(unlisted), message(unlisted)) == ("rights_denied", dispatch_policy.NOT_LISTED)
        main = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "Main"})
        assert (refused(main), message(main)) == ("rights_denied", dispatch_policy.RELEASE_REF)
        assert repo.workflow_runs == []

    run10(store_dsn, github, tmp_path, body)


def test_without_the_hub_s_decision_nothing_is_started(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, listed: None
) -> None:
    """A hub before `limits.api` 3 gets no facts and names no tag, a hub that answers without one decided nothing: the
    operation fails `upstream_error` (`decision_missing`), the device never falls back on its own records."""
    github = start_github(world=dispatch_world())
    repo = hello(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        for api in (2, 3):
            r.ok.pipeline.env.desired = {"limits": {"api": api}}
            r.ok.hub.decisions.append({"state": "accepted"})
            op = await r.run(sid, "github.workflow_dispatch", OWN, key=f"api-{api}")
            assert (failed(op), message(op)) == ("upstream_error", dispatch_facts.NO_DECISION)
            assert (dispatch_facts.DATA in r.ok.hub.requests[-1]) is (api == 3)
        assert repo.workflow_runs == []

    run10(store_dsn, github, tmp_path, body)


# (a company App's token without `contents`, whose read of the workflow file is held with the step to install the
# permission, is `test_app_minimal.test_a_workflow_dispatch_needs_each_permission_of_its_set`)


# -- answers the double does not give --------------------------------------------------------------------------------


def listing(*pulls: dict[str, Any]) -> tuple[int, Any]:
    """GitHub's answer to `GET /repos/octo-org/hello/pulls?head=octo-org:feature&state=open`."""
    return 200, list(pulls)


def test_workflow_files_github_answers_in_other_forms(store_dsn: str, tmp_path: Path, listed: None) -> None:
    """A directory of that name, a file too big for its content, a content that is no base64 UTF-8 text, a read GitHub
    refuses, and a dispatch GitHub answers without run details (`204`): the operation succeeds with `run_id` null."""
    posted: list[str] = []
    sha = "b" * 40
    head = {"repo": {"full_name": REPO}, "ref": "feature", "sha": sha}

    def contents(text: bytes | None, blob: str = "f" * 40) -> tuple[int, Any]:
        payload: dict[str, Any] = {"type": "file", "encoding": "base64", "sha": blob}
        if text is not None:
            payload["content"] = base64.b64encode(text).decode()
        return 200, payload

    files = {
        "nested.yml": (200, [{"type": "file", "name": "a.yml"}]),
        "big.yml": contents(None),
        "binary.yml": contents(b"\xff\xfe workflow_dispatch"),
        "lint.yml": (403, {"message": "Forbidden"}),
        VISUAL: contents(TRIGGERED.encode()),
    }

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        if http.method == "POST":
            posted.append(path)
            return httpx.Response(204)
        if path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == "/repos/octo-org/hello/pulls":
            status, payload = listing({"number": 1, "state": "open", "head": head, "base": {"ref": "main"}})
            return httpx.Response(status, json=payload)
        if path == "/repos/octo-org/hello/git/ref/heads/feature":
            return httpx.Response(200, json={"object": {"sha": sha, "type": "commit"}})
        prefix = "/repos/octo-org/hello/contents/.github/workflows/"
        if path.startswith(prefix) and http.url.params.get("ref") in (sha, "main"):
            status, payload = files[path.removeprefix(prefix)]
            return httpx.Response(status, json=payload)
        return httpx.Response(404, json={"message": "Not Found"})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        nested = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "nested.yml"})
        assert (refused(nested), message(nested)) == ("not_found", dispatch.NO_WORKFLOW)
        for name in ("big.yml", "binary.yml"):
            unread = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": name})
            assert (refused(unread), message(unread)) == ("rights_denied", dispatch.NO_TRIGGER), name
        forbidden = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "lint.yml"})
        assert refused(forbidden) == "upstream_error"
        assert posted == []
        started = ok(await r.run(sid, "github.workflow_dispatch", OWN), "github.workflow_dispatch")
        assert (started["run_id"], started["note"], started["head_sha"]) == (None, dispatch.NO_RUN_ID, sha)
        assert posted == ["/repos/octo-org/hello/actions/workflows/visual-update.yml/dispatches"]

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_pull_requests_of_the_branch_on_two_heads_are_refused(store_dsn: str, tmp_path: Path, listed: None) -> None:
    """Two open pull requests of the branch whose heads differ: the branch moved while it was read - refused, nothing
    is read further or posted."""
    reads: list[str] = []

    def handle(http: httpx.Request) -> httpx.Response:
        reads.append(http.url.path)
        if http.url.path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        heads = [{"repo": {"full_name": REPO}, "ref": "feature", "sha": sha} for sha in ("b" * 40, "c" * 40)]
        status, payload = listing(*({"number": n, "state": "open", "head": h} for n, h in enumerate(heads, 1)))
        return httpx.Response(status, json=payload)

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1, 2)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(op), message(op)) == ("rights_denied", dispatch.MOVED)
        assert reads == ["/repos/octo-org/hello", "/repos/octo-org/hello/pulls"]

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_a_stacked_pull_request_is_compared_with_the_default_branch(
    store_dsn: str, tmp_path: Path, listed: None
) -> None:
    """Pull request #1 goes from `feature` into `feature-a`, a branch that changed the workflow: the head's file is the
    same blob as on `feature-a`, but not as on the default branch `main` - refused, nothing is posted."""
    sha = "d" * 40
    posted: list[str] = []
    blobs = {sha: "1" * 40, "feature-a": "1" * 40, "main": "2" * 40}

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        if http.method == "POST":
            posted.append(path)
            return httpx.Response(204)
        if path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == "/repos/octo-org/hello/pulls":
            head = {"repo": {"full_name": REPO}, "ref": "feature", "sha": sha}
            status, payload = listing({"number": 1, "state": "open", "head": head, "base": {"ref": "feature-a"}})
            return httpx.Response(status, json=payload)
        content = base64.b64encode(TRIGGERED.encode()).decode()
        blob = blobs[str(http.url.params.get("ref"))]
        return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": content, "sha": blob})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(op), message(op)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_a_refused_dispatch_fails_with_its_sentence(store_dsn: str, tmp_path: Path, listed: None) -> None:
    """GitHub refuses the dispatch itself (`422`): the operation fails `rights_denied` after the pre-check passed."""
    sha = "c" * 40

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        if http.method == "POST":
            return httpx.Response(422, json={"message": 'Unexpected inputs provided: ["x"]'})
        if path == "/repos/octo-org/hello":
            return httpx.Response(200, json={"full_name": REPO, "default_branch": "main"})
        if path == "/repos/octo-org/hello/pulls":
            head = {"repo": {"full_name": REPO}, "ref": "feature", "sha": sha}
            status, payload = listing({"number": 1, "state": "open", "head": head, "base": {"ref": "develop"}})
            return httpx.Response(status, json=payload)
        if path == "/repos/octo-org/hello/git/ref/heads/feature":
            return httpx.Response(200, json={"object": {"sha": sha, "type": "commit"}})
        content = base64.b64encode(TRIGGERED.encode()).decode()
        payload = {"type": "file", "encoding": "base64", "content": content, "sha": "e" * 40}
        return httpx.Response(200, json=payload)

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", {**OWN, "inputs": {"x": "1"}})
        assert failed(op) == "rights_denied"
        assert message(op) == dispatch.REFUSED

    run10(store_dsn, MockDouble(), tmp_path, body)


# -- rights, dedupe and windows --------------------------------------------------------------------------------------


def test_the_profiles_that_allow_a_dispatch() -> None:
    """Class write: only the development role allows it; read_only, review, merge, security, the analysis, the
    coordinating writes of an orchestrator session (ADR-1012 section 2, ADR-1259 section 5: a dispatch runs code) and
    the hosted orchestrator do not."""
    assert profiles.CLASSES["github.workflow_dispatch"] == profiles.WRITE == profiles.CLASSES["github.rerun"]
    for role, classes in profiles.ROLE_CLASSES.items():
        allowed = "github.workflow_dispatch" in profiles.of_classes(classes)
        assert allowed == (role == "development"), role
    assert "github.workflow_dispatch" not in profiles.COORDINATION_WRITES
    assert "github.rerun" in profiles.COORDINATION_WRITES
    assert "github.workflow_dispatch" not in profiles.ORCHESTRATOR_OPERATIONS


def dispatch_fields(**changes: Any) -> Any:
    params = {**OWN, "repo": "Octo-Org/Hello", "ref": "refs/heads/feature", **changes}
    return op_dedupe.fields_for(
        "github.workflow_dispatch",
        {key: value for key, value in params.items() if value is not None},
        session_id="01930005-0000-7000-8000-000000000001",
        task_id="01930004-0000-7000-8000-000000000001",
        idempotency_key=None,
        extra={"head_sha": "B" * 40},
    )


def test_a_dispatch_is_a_duplicate_only_for_the_same_head_and_inputs_within_ten_minutes() -> None:
    """The coordinator's decision of ADR-1259 section 3: the inputs are a dedupe field, as the digest of their body
    JSON (sorted keys), `{}` when left out."""
    fields = dispatch_fields(inputs={"update": "all", "a": "ü"})
    digest = hashlib.sha256('{"a":"ü","update":"all"}'.encode()).hexdigest()
    assert fields == {"repo": REPO, "workflow": VISUAL, "ref": "feature", "head_sha": "b" * 40, "inputs": digest}
    assert dispatch_fields(inputs={"a": "ü", "update": "all"}) == fields  # the order of the names does not count
    assert dispatch_fields(inputs={"update": "changed"})["inputs"] != digest
    empty = hashlib.sha256(b"{}").hexdigest()
    assert dispatch_fields()["inputs"] == dispatch_fields(inputs={})["inputs"] == empty
    assert op_dedupe.WINDOWS["github.workflow_dispatch"] == hub_types.WINDOWS["github.workflow_dispatch"] == 600
    assert "github.workflow_dispatch" in hub_types.OPERATION_TYPES
