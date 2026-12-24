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
- one start per head of a light check: a queued, running or passed run of the workflow on the head refuses the
  dispatch in the pre-check, a failed, cancelled or timed-out run or none lets it start, and a failed read holds it;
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
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_guest.schema import SchemaSet
from agent_hub.operations import types as hub_types
from agent_hub.profiles import model as profiles
from agent_runner.crypto import context as crypto_context
from agent_runner.github import dispatch, dispatch_facts
from agent_runner.github.client import GitHubError, GitHubOptions
from agent_runner.operations import checks, contract, register
from agent_runner.operations import dedupe as op_dedupe
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed

from ..operations.test_checks import SETTINGS, request
from ..reconcile.rig import scope_key
from .conftest import REPO, GitHub
from .run10_kit import R10, MockDouble, hub_links, known_user, refused, run10, tags_of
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


def allow(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, entries: dict[str, frozenset[str]]) -> None:
    """The runner validates with a copy of `contracts/workflow-dispatch.json` whose allowlist also names `entries`
    (repository -> workflows, the repository in any case as in the contract); the hard deny and the ref rules stay."""
    document = json.loads((contract.ROOT / CONTRACT).read_text(encoding="utf-8"))
    template = document["$defs"]["allowed"]["anyOf"][0]
    for repo, workflows in entries.items():
        for workflow in sorted(workflows):
            entry = copy.deepcopy(template)
            entry["properties"]["repo"]["pattern"] = "^" + "".join(any_case(char) for char in repo) + "$"
            entry["properties"]["workflow"]["const"] = workflow
            document["$defs"]["allowed"]["anyOf"].append(entry)
    (tmp_path / CONTRACT).write_text(json.dumps(document), encoding="utf-8")
    monkeypatch.setattr(contract, "SCHEMAS", SchemaSet(tmp_path))


def any_case(char: str) -> str:
    return f"[{char.upper()}{char.lower()}]" if char.isalpha() else char


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The allowlist names the workflows of `octo-org/hello` the tests start."""
    allow(monkeypatch, tmp_path_factory.mktemp("contract"), LISTED)


# -- the formal rules: the contract's allowlist, hard deny and ref rules ---------------------------------------------

ALL = replace(SETTINGS, repositories=frozenset({"dfxswiss/app", "realunitch/app", "octo-org/hello"}))
APP = {"repo": "DFXswiss/app", "workflow": VISUAL, "ref": "feat/x"}
CONTRACT = "workflow-dispatch.json"
SOURCE = Path(__file__).resolve().parents[4] / "contracts"
SENTENCE = contract.SENTENCES["github.workflow_dispatch"]


def checked(params: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return checks.check(request("github.workflow_dispatch", params, **{"settings": ALL, **changes}))


def refusal(params: dict[str, Any], **changes: Any) -> CheckFailed:
    with pytest.raises(CheckFailed) as caught:
        checked(params, **changes)
    return caught.value


def contract_refusal(params: dict[str, Any], pointer: str) -> None:
    """`params_invalid` with the contract's sentence: exactly the field `pointer`, or for `""` (the pair is no entry
    of the allowlist) the parameters as a whole after the fields of the closest entry."""
    found = refusal(params)
    assert (found.code, found.message) == ("params_invalid", SENTENCE)
    if pointer:
        assert found.pointers == [f"/params{pointer}"]
    else:
        assert found.pointers is not None
        assert found.pointers[-1] == "/params"
        assert set(found.pointers[:-1]) <= {"/params/repo", "/params/workflow"}, found.pointers


def test_the_runner_ships_the_contract_byte_for_byte() -> None:
    """Rule E-76: the runner holds no list of its own - its copy is `contracts/workflow-dispatch.json` itself, and
    the operation's parameters apply it (`ops/objects.json#/$defs/params_github_workflow_dispatch`)."""
    assert (contract.ROOT / CONTRACT).read_bytes() == (SOURCE / CONTRACT).read_bytes()
    assert sorted(path.name for path in contract.ROOT.iterdir()) == [CONTRACT]
    objects = json.loads((SOURCE / "ops" / "objects.json").read_text(encoding="utf-8"))
    assert objects["$defs"]["params_github_workflow_dispatch"]["$ref"] == f"../{CONTRACT}#/$defs/params"
    assert set(contract.PARTS) == set(contract.SENTENCES) == {"github.workflow_dispatch"}
    assert contract.PARTS["github.workflow_dispatch"] == f"{CONTRACT}#/$defs/params"


def test_the_allowlist_names_the_workflows_of_the_two_apps() -> None:
    """The initial entries (ADR-1259 section 2): the visual baselines of DFXswiss/app and the goldens of
    RealUnitCH/app, the repository in any case, the file name exactly."""
    found = checked({**APP, "inputs": {"update": "all", "_b-2": ""}})
    assert found == {**APP, "inputs": {"update": "all", "_b-2": ""}}
    assert checked({"repo": "RealUnitCH/app", "workflow": "golden-regenerate.yaml", "ref": "fix-goldens"})
    assert checked({**APP, "repo": "dfxswiss/APP"})
    assert checked({"repo": "REALUNITCH/App", "workflow": "golden-regenerate.yaml", "ref": "x"})
    for repo, workflow in (
        ("DFXswiss/app", "golden-regenerate.yaml"),
        ("DFXswiss/app", "Visual-Update.yml"),
        ("DFXswiss/app", "visual-update.yaml"),
        ("DFXswiss/app", "ci.yml"),
        ("RealUnitCH/app", VISUAL),
        ("octo-org/hello", VISUAL),
        ("DFXswiss/app2", VISUAL),
        ("DFXswiss/ap", VISUAL),
    ):
        contract_refusal({**APP, "repo": repo, "workflow": workflow}, "")


TYPE = "github.workflow_dispatch"
LIGHT_PAIRS = (
    ("DFXswiss/agent", "platform-pr-check.yml"),
    ("DFXswiss/agent", "platform-static.yml"),
    ("DFXswiss/app", "pr.yml"),
)
"""The light checks of the CI gate in the contract (`$defs/light`, ADR-1478)."""


def test_the_light_checks_are_entries_and_a_fact_for_the_hub() -> None:
    """ADR-1478: the light checks of the CI gate pass the contract, the repository in any case, and are the fact
    `light` (`contract.light`); every other pair is no light check, and a light workflow of another repository is no
    entry at all."""
    for repo, workflow in LIGHT_PAIRS:
        params = {"repo": repo, "workflow": workflow, "ref": "feature", "inputs": {"pr": "7", "head": "a" * 40}}
        contract.check(TYPE, params)  # the contract admits the pair (the workgroup's repository list is another check)
        assert contract.light(params)
        assert contract.light({**params, "repo": repo.upper()})
    assert not contract.light(APP)
    assert not contract.light({"repo": "RealUnitCH/app", "workflow": "golden-regenerate.yaml", "ref": "x"})
    for repo, workflow in (("DFXswiss/agent", "pr.yml"), ("DFXswiss/app", "platform-pr-check.yml")):
        with pytest.raises(CheckFailed) as refused_here:
            contract.check(TYPE, {"repo": repo, "workflow": workflow, "ref": "feature"})
        assert refused_here.value.code == "params_invalid"
        assert not contract.light({"repo": repo, "workflow": workflow, "ref": "feature"})


def test_no_entry_of_the_allowlist_falls_under_the_hard_deny() -> None:
    """Each entry passes the hard deny of the contract (`$defs/workflow`); a future entry that did not would never
    admit anything, as the deny is an assertion of its own (next test)."""
    document = json.loads((SOURCE / CONTRACT).read_text(encoding="utf-8"))
    allowed = document["$defs"]["allowed"]["anyOf"]
    # the light checks of the CI gate are one entry of the allowlist that names `$defs/light` (ADR-1478)
    assert allowed[-1] == {"$ref": "#/$defs/light"}
    entries = [*allowed[:-1], *document["$defs"]["light"]["anyOf"]]
    assert len(entries) == 5
    schemas = SchemaSet(SOURCE)
    for entry in entries:
        workflow = entry["properties"]["workflow"]["const"]
        assert schemas.is_valid(f"{CONTRACT}#/$defs/workflow", workflow), workflow
        assert entry["required"] == ["repo", "workflow"]


@pytest.mark.parametrize(
    "workflow",
    [
        "deploy-preview.yml",
        "Release.yaml",
        "app-prd.yml",
        "prod-smoke.yml",
        "PRODUCTION.yml",
        "publish_docs.yaml",
        "visual-update-DePlOy.yml",
        "pReLeAsE.yml",
        "x.prod.yml",
    ],
)
def test_the_hard_deny_holds_whatever_the_allowlist_says(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, workflow: str
) -> None:
    """Even an entry that names the workflow exactly does not lift the deny: `params_invalid` on `/workflow`."""
    allow(monkeypatch, tmp_path, {"dfxswiss/app": frozenset({workflow})})
    contract_refusal({**APP, "workflow": workflow}, "/workflow")


@pytest.mark.parametrize(
    ("ref", "pointer"),
    [
        ("develop", "/ref"),
        ("Develop", "/ref"),
        ("STAGING", "/ref"),
        ("main", "/ref"),
        ("Main", "/ref"),
        ("mAsTeR", "/ref"),
        ("refs/heads/feat/x", "/ref"),
        ("refs/heads/Main", "/ref"),
        ("refs/tags/v1.2.3", "/ref"),
        ("Refs/x", "/ref"),
        ("REFS/heads/x", "/ref"),
        # a name GitHub or git could read as another ref than the branch (Review 1 of #1259)
        ("heads/feature", "/ref"),
        ("Heads/feature", "/ref"),
        ("tags/v1", "/ref"),
        ("TAGS/v1", "/ref"),
        ("remotes/origin/feature", "/ref"),
        ("Remotes/origin/x", "/ref"),
        ("abc1234", "/ref"),
        ("ABCDEF0", "/ref"),
        ("A" * 40, "/ref"),
        ("0" * 64, "/ref"),
    ],
)
def test_a_dispatch_never_names_a_release_branch_a_ref_name_or_a_sha(ref: str, pointer: str) -> None:
    contract_refusal({**APP, "ref": ref}, pointer)


@pytest.mark.parametrize(
    "ref",
    [
        "developer",
        "main-fix",
        "feat/main",
        "abc123",
        "abc1234x",
        "0" * 65,
        "feat/heads/x",
        "headsup",
        "tagsx/y",
        "remote/x",
        "refsx/y",
        "feat/tags/v1",
    ],
)
def test_a_branch_that_only_resembles_them_passes(ref: str) -> None:
    assert checked({**APP, "ref": ref})["ref"] == ref


def test_the_guest_and_the_runner_validate_the_same_contract() -> None:
    """The guest refuses a request locally against `ops/github.workflow_dispatch.params.json` of its bundled contracts;
    the same parameters are what the runner's copy refuses."""
    guest = SchemaSet(SOURCE)
    rel = "ops/github.workflow_dispatch.params.json"
    for params in (
        APP,
        {"repo": "RealUnitCH/app", "workflow": "golden-regenerate.yaml", "ref": "fix", "inputs": {"a": "b"}},
    ):
        assert guest.errors(rel, params) == []
        assert checked(params)
    for params in (
        {**APP, "workflow": "ci.yml"},
        {**APP, "repo": "octo-org/hello"},
        {**APP, "ref": "MAIN"},
        {**APP, "ref": "refs/heads/x"},
        {**APP, "ref": "deadbeef"},
    ):
        assert guest.errors(rel, params), params
        assert refusal(params).code == "params_invalid", params
    violations = guest.errors(rel, {**APP, "ref": "main"})
    assert [(found.pointer, found.keyword) for found in violations] == [("/ref", "not")]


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
        ({"inputs": {f"k{n}": "v" for n in range(checks.MAX_INPUTS + 1)}}, "/params/inputs"),
        ({"inputs": {"k": "v" * (checks.MAX_INPUT_LENGTH + 1)}}, "/params/inputs"),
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
    most = {f"k{n}": "v" * checks.MAX_INPUT_LENGTH for n in range(checks.MAX_INPUTS)}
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


def open_heads(answer: Any, status: int = 200) -> tuple[Any, list[dict[str, str]]]:
    """The heads `_open_heads` finds for branch `feature` of `REPO` against GitHub's answer `answer` to the list; the
    queries it sent."""
    found, queries = open_pulls(answer, status)
    return found[0], queries


def open_pulls(answer: Any, status: int = 200) -> tuple[Any, list[dict[str, str]]]:
    """`_open_heads` (the heads and the base repository) against GitHub's answer; the queries it sent."""
    queries: list[dict[str, str]] = []

    def handle(http: httpx.Request) -> httpx.Response:
        assert http.url.path == "/repos/octo-org/hello/pulls"
        queries.append(dict(http.url.params))
        return httpx.Response(status, json=answer)

    async def main() -> Any:
        async with client(handle) as github:
            return await dispatch._open_heads(github, REPO, "feature")

    return asyncio.run(main()), queries


def pull(number: Any = 1, *, state: str = "open", **head: Any) -> dict[str, Any]:
    found = {"repo": {"full_name": "Octo-Org/Hello"}, "ref": "feature", "sha": "b" * 40, **head}
    return {"number": number, "state": state, "head": found, "base": {"ref": "feature-a", "repo": BASE_REPO}}


def test_the_open_pull_requests_of_the_branch_of_the_repository_itself() -> None:
    """The device reads facts and decides nothing about the task: every open pull request whose head is the branch of
    the repository itself, whatever its base; whether one is the task's is the hub's (`dispatch_facts`). The first
    one's base names the repository with its default branch, so `GET /repos/{r}` is not read (rule E-93)."""
    (found, base), queries = open_pulls([pull(state="closed"), pull(1), pull(2, sha="b" * 40)])
    assert (found, base) == ([(1, "b" * 40), (2, "b" * 40)], BASE_REPO)
    assert dispatch._default_branch(base) == "main"
    assert open_pulls([pull(state="closed")])[0] == ([], {})  # no pull request, no base
    # GitHub refuses the list: an access refusal keeps its next step, any other error is passed on
    with pytest.raises(CheckFailed) as caught:
        open_pulls({"message": "Not Found"}, 404)
    assert caught.value.code == "repo_not_accessible"
    with pytest.raises(GitHubError):
        open_pulls({"message": "boom"}, 500)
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
    assert dispatch_facts.hub_takes_facts({"limits": {"api": 4}})
    assert dispatch_facts.hub_takes_facts({"limits": {"api": 4}})
    for desired in (None, {}, {"limits": {"api": 3}}, {"limits": {"api": True}}, {"limits": 3}):
        assert not dispatch_facts.hub_takes_facts(desired)
    key = scope_key("wg", "01930001-0000-7000-8000-000000000001", 2)
    facts = dispatch_facts.registration("Octo-Org/Hello", [1, 7], workgroup_key=key, epoch=2)
    link_key = crypto_context.pr_link_key(key)
    tags = [crypto_context.pr_link_tag(link_key, REPO, number) for number in (1, 7)]
    assert facts == {"epoch": 2, "tags": tags}  # the tags a device registers its links with (`contexts.prlinks`)
    with_fact = dispatch_facts.registration("Octo-Org/Hello", [1], workgroup_key=key, epoch=2, workflow="changed")
    assert with_fact == {"epoch": 2, "tags": tags[:1], "workflow": "changed"}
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


def test_a_refusal_of_the_hub_names_its_reason() -> None:
    """Check H4c answers the reason of a refusal (`dispatch_pull: {refused}`); the session reads its sentence."""
    rejected = {"state": "rejected", "error_code": "rights_denied"}
    for reason in ("not_own", "workflow_changed", "workflow_new"):
        found = register.parse_decision({**rejected, "dispatch_pull": {"refused": reason}})
        assert (found.state, found.error_code, found.dispatch_refused) == ("rejected", "rights_denied", reason)
    assert register.parse_decision(rejected).dispatch_refused is None
    for broken in ({"refused": "other"}, {"refused": "not_own", "tag": TAG_A}, {}, "not_own"):
        with pytest.raises(ValueError, match="decision"):
            register.parse_decision({**rejected, "dispatch_pull": broken})
    assert dispatch_facts.sentence("not_own", "main") == dispatch_facts.NOT_OWN
    assert dispatch_facts.sentence(None, "main") == dispatch_facts.NOT_OWN  # a refusal answered without a reason
    assert dispatch_facts.sentence("workflow_changed", "develop") == dispatch.CHANGED.format(base="develop")
    assert dispatch_facts.sentence("workflow_new", "main") == dispatch.NEW.format(base="main")
    assert dispatch_facts.sentence("workflow_new", None) == dispatch.NEW.format(base="the default branch")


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
        ({dispatch_facts.DATA: TAG_A}, {}),  # the registration named no facts: a hub before `limits.api` 4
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
    # the full ref: a bare name GitHub may resolve to a tag of the same name
    assert posted == [b'{"ref":"refs/heads/feature","return_run_details":true,"inputs":{"update":"all"}}']
    # a GitHub without the run details: the dispatch went through, the run is not named
    for answer in (httpx.Response(204), httpx.Response(200, json={"workflow_run_id": None})):
        found, posted = dispatch_with(answer)
        assert found["run_id"] is None
        assert found["note"] == dispatch.NO_RUN_ID
        assert found["html_url"] == "https://github.example/octo-org/hello/actions/workflows/visual-update.yml"
        assert posted == [b'{"ref":"refs/heads/feature","return_run_details":true}']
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
    # a GitHub without the run details (204): only the read of the tip holds the head, no run is read or cancelled
    found, posted = dispatch_with(httpx.Response(204), run=(500, {}))
    assert (found["run_id"], found["note"], len(posted), CANCELS) == (None, dispatch.NO_RUN_ID, 1, [])


def test_a_run_whose_head_github_does_not_name_yet_is_kept_and_named_unconfirmed() -> None:
    """Evidence run of #2149 (2026-12-22, 22:57Z): GitHub answers the dispatch before every replica lists the run, so
    the one read right after it found no run, and a run on the checked head was refused as one on "an unreadable head"
    (its cancel failed and it ran to its success). Such a run is neither refused nor cancelled and the device reads it
    no second time (E-76, E-93): the operation succeeds and names the run unconfirmed in `note`. A run of another head
    is still cancelled and refused (ADR-1259 section 4, amendment of 2026-12-23)."""
    url = "https://github.example/octo-org/hello/actions/runs/77"
    started = httpx.Response(200, json={"workflow_run_id": 77, "html_url": url})
    for run in ((404, {"message": "Not Found"}), (200, {"id": 77, "head_sha": None}), (500, {})):
        found, posted = dispatch_with(started, run=run)
        assert found == {
            "run_id": 77,
            "html_url": url,
            "workflow": VISUAL,
            "ref": "feature",
            "head_sha": CHECKED,
            "note": dispatch.UNCONFIRMED.format(run_id=77),
        }
        assert (len(posted), CANCELS) == (1, [])
        assert READS.count("/repos/octo-org/hello/actions/runs/77") == 1  # one read, never a second
    assert not hasattr(dispatch, "RUN_READ_DELAYS")  # no retry schedule of the device
    error, _posted = dispatch_with(started, run=(200, {"id": 77, "head_sha": "c" * 40}))
    assert isinstance(error, OperationFailed)
    assert error.message == dispatch.OTHER_HEAD.format(run_id=77, head="c" * 40)
    assert READS.count("/repos/octo-org/hello/actions/runs/77") == 1


# -- the pipeline with the GitHub double (the hub's check H4c emulated: `run10_kit.Links`) --------------------------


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
    # a tag named like the branch `feature`, on `main`: GitHub runs a bare name's tag (git's order), so the dispatch
    # names the full ref (Review 1 of #1259)
    data["repositories"][0]["tags"] = {"feature": "main"}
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
        # the branch has an open pull request (#1 of the world), but none of this task: the device names its tag, the
        # hub has no link of the task for it and refuses
        lonely = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(lonely), message(lonely)) == ("rights_denied", dispatch.NOT_OWN)
        registration = r.ok.hub.requests[-1]
        assert registration[dispatch_facts.DATA] == {**tags_of(registration, 1), "workflow": "same"}
        number = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")["number"]
        # the task found the pull request, but the hub does not link it (yet): refused, whatever this device recorded
        mine = await r.run(sid, "github.workflow_dispatch", OWN, key="before-link")
        assert (refused(mine), message(mine)) == ("rights_denied", dispatch.NOT_OWN)
        links.numbers.add(number)  # the hub's link of the task (`POST /v1/device/pr-links`)

        params = {**OWN, "inputs": {"update": "all"}}
        started = ok(await r.run(sid, "github.workflow_dispatch", params), "github.workflow_dispatch")
        registration = r.ok.hub.requests[-1]
        assert registration[dispatch_facts.DATA] == {**tags_of(registration, number), "workflow": "same"}
        run = repo.workflow_runs[-1]
        assert repo.refs["refs/tags/feature"] != sha  # the tag of the same name was not run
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
        repo.pulls[number].state = "closed"
        closed = await r.run(sid, "github.workflow_dispatch", OWN, key="closed")
        assert (refused(closed), message(closed)) == ("rights_denied", dispatch.NOT_OWN)
        # without a pull request the device reads nothing more: no fact `workflow`
        facts = r.ok.hub.requests[-1][dispatch_facts.DATA]
        assert (facts["tags"], dispatch_facts.WORKFLOW in facts) == ([], False)
        assert len(repo.workflow_runs) == count

    run10(store_dsn, github, tmp_path, body)


def test_a_light_check_is_named_to_the_hub_which_decides(
    store_dsn: str,
    start_github: Callable[..., GitHub],
    tmp_path: Path,
    listed: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-1478: a dispatch of a light check of the CI gate carries the fact `light`; the hub (here its emulation)
    refuses it for a task that is not in the working mode coordinator with the reason's sentence, and admits it for
    one; every other dispatch names no `light`. The pair of the world's repository stands in for a light check
    (`contract.light`, which `test_the_light_checks_are_entries_and_a_fact_for_the_hub` covers)."""
    github = start_github(world=dispatch_world())
    repo = hello(github)
    monkeypatch.setattr(
        contract, "light", lambda params: str(params.get("inputs", {}).get("update", "")).startswith("light")
    )

    async def body(r: R10) -> None:
        sid = await r.session()
        number = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")["number"]
        links = hub_links(r, number)
        before = await r.run(sid, "github.workflow_dispatch", {**OWN, "inputs": {"update": "light"}})
        assert (refused(before), message(before)) == ("rights_denied", dispatch_facts.LIGHT_REFUSED)
        registration = r.ok.hub.requests[-1]
        assert registration[dispatch_facts.DATA] == {**tags_of(registration, number), "workflow": "same", "light": True}
        links.coordinated = True
        params = {**OWN, "inputs": {"update": "light-coordinated"}}
        ok(await r.run(sid, "github.workflow_dispatch", params), "github.workflow_dispatch")
        assert repo.workflow_runs[-1].event == "workflow_dispatch"
        # one start per head: the queued run of this head refuses a second light start in the pre-check (a fact of
        # GitHub, before the hub decides)
        first = repo.workflow_runs[-1]
        again = await r.run(sid, "github.workflow_dispatch", {**OWN, "inputs": {"update": "light-again"}})
        url = f"https://github.example/octo-org/hello/actions/runs/{first.id}"
        assert (refused(again), message(again)) == (
            "rights_denied",
            dispatch.ALREADY_STARTED.format(workflow=VISUAL, url=url),
        )
        assert (r.ok.hub.requests[-1]["local_check"], repo.workflow_runs[-1]) == ("rejected", first)
        # the run was cancelled: a retry starts
        first.status, first.conclusion = "completed", "cancelled"
        retry = {**OWN, "inputs": {"update": "light-retry"}}
        ok(await r.run(sid, "github.workflow_dispatch", retry), "github.workflow_dispatch")
        assert repo.workflow_runs[-1] is not first
        ok(await r.run(sid, "github.workflow_dispatch", OWN), "github.workflow_dispatch")
        assert dispatch_facts.LIGHT not in r.ok.hub.requests[-1][dispatch_facts.DATA]

    run10(store_dsn, github, tmp_path, body)


def started_with(status: int, answer: Any) -> tuple[Any, list[dict[str, str]]]:
    """`_started` for `VISUAL` on `CHECKED` against GitHub's answer `answer` with `status` to the runs of the workflow;
    the found address or the error it raised, and the queries it sent."""
    queries: list[dict[str, str]] = []

    def handle(http: httpx.Request) -> httpx.Response:
        assert http.url.path == f"/repos/octo-org/hello/actions/workflows/{VISUAL}/runs"
        queries.append(dict(http.url.params))
        return httpx.Response(status, json=answer)

    async def main() -> Any:
        async with client(handle) as github:
            return await dispatch._started(github, REPO, VISUAL, CHECKED)

    try:
        return asyncio.run(main()), queries
    except (CheckFailed, GitHubError) as error:
        return error, queries


def run_of(number: int, status: str, conclusion: str | None = None) -> dict[str, Any]:
    """A run of `VISUAL` on `CHECKED` as GitHub lists it."""
    url = f"https://github.example/octo-org/hello/actions/runs/{number}"
    return {"id": number, "head_sha": CHECKED, "status": status, "conclusion": conclusion, "html_url": url}


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [
        ("queued", None),
        ("waiting", None),
        ("requested", None),
        ("pending", None),
        ("in_progress", None),
        ("completed", "success"),
    ],
)
def test_a_queued_running_or_passed_run_holds_a_second_light_start(status: str, conclusion: str | None) -> None:
    """One light start per head (evidence of #2602 and #2725: the hub's start and a session's start 23 to 31 seconds
    later, whose concurrency group cancelled the first run and left its status `error`): a run of the workflow on the
    head that has not ended or passed is named, also behind a failed one."""
    runs = [run_of(9, "completed", "failure"), run_of(8, status, conclusion)]
    found, queries = started_with(200, {"total_count": 2, "workflow_runs": runs})
    assert found == "https://github.example/octo-org/hello/actions/runs/8"
    assert queries == [{"head_sha": CHECKED, "per_page": str(dispatch.MAX_RUNS)}]


@pytest.mark.parametrize(
    "runs",
    [
        [],
        [run_of(9, "completed", "failure")],
        [run_of(9, "completed", "cancelled")],
        [run_of(9, "completed", "timed_out"), run_of(8, "completed", "cancelled")],
    ],
)
def test_a_failed_cancelled_or_timed_out_run_or_none_lets_a_retry_start(runs: list[dict[str, Any]]) -> None:
    found, _queries = started_with(200, {"total_count": len(runs), "workflow_runs": runs})
    assert found is None
    # a workflow GitHub does not know has no run, as the CI controller reads it
    assert started_with(404, {"message": "Not Found"})[0] is None


def test_a_failed_read_of_the_runs_holds_the_start() -> None:
    """Fail closed: a read that failed, or an answer out of form, is no "no run"; an access refusal keeps its next
    step."""
    for status, answer in ((500, {}), (200, {"workflow_runs": "x"}), (200, []), (200, {"workflow_runs": ["x"]})):
        error, _queries = started_with(status, answer)
        assert isinstance(error, GitHubError), (status, answer)
    error, _queries = started_with(200, {"workflow_runs": [{**run_of(8, "queued"), "html_url": "http://x"}]})
    assert isinstance(error, GitHubError)
    error, _queries = started_with(403, {"message": "Resource not accessible by personal access token"})
    assert isinstance(error, CheckFailed | GitHubError)


def test_the_registration_names_light_only_for_a_light_check() -> None:
    key = b"k" * 32
    plain = dispatch_facts.registration(REPO, [3], workgroup_key=key, epoch=2, workflow="same")
    assert dispatch_facts.LIGHT not in plain
    light = dispatch_facts.registration(REPO, [3], workgroup_key=key, epoch=2, workflow="same", light=True)
    assert light == {**plain, "light": True}
    assert dispatch_facts.parse_refused({"refused": "light_not_coordinated"}) == "light_not_coordinated"
    assert dispatch_facts.sentence("light_not_coordinated", "main") == dispatch_facts.LIGHT_REFUSED


def test_the_workflow_file_of_a_dispatch(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, listed: None
) -> None:
    """On the branch of the task's pull request: a workflow without the trigger, one that is missing, one the branch
    changed or added (also through a stacked pull request), and the formal rules before the pre-check."""
    github = start_github(world=dispatch_world())
    repo = hello(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        number = ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")["number"]
        links = hub_links(r, number)
        # the trigger only in comments, a workflow that is not on the branch
        lint = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "lint.yml"})
        assert (refused(lint), message(lint)) == ("rights_denied", dispatch.NO_TRIGGER)
        missing = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "missing.yml"})
        assert (refused(missing), message(missing)) == ("not_found", dispatch.NO_WORKFLOW)
        # the branch changed the workflow, or added it: the device names the fact, the hub refuses (rule E-76), and only
        # a person dispatches it
        changed = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "changed.yml"})
        assert (refused(changed), message(changed)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        assert r.ok.hub.requests[-1][dispatch_facts.DATA][dispatch_facts.WORKFLOW] == "changed"
        assert r.ok.hub.requests[-1]["local_check"] == "passed"  # the refusal is the hub's, not this device's
        fresh = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "fresh.yml"})
        assert (refused(fresh), message(fresh)) == ("rights_denied", dispatch.NEW.format(base="main"))
        assert r.ok.hub.requests[-1][dispatch_facts.DATA][dispatch_facts.WORKFLOW] == "new"
        assert r.ok.hub.requests[-1]["local_check"] == "passed"
        # a pull request stacked on `feature`: its base holds the same changed file, the default branch does not
        on_feature = {**PULL, "head": "stacked", "base": "feature", "title": "Stacked"}
        on_it = ok(await r.run(sid, "github.create_pull_request", on_feature), "github.create_pull_request")
        links.numbers.add(on_it["number"])
        stacked = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "stacked", "workflow": "changed.yml"})
        assert (refused(stacked), message(stacked)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        # refused by the contract before the pre-check asks GitHub: a workflow outside the allowlist, a release branch
        asked = len(github.journal())
        unlisted = await r.run(sid, "github.workflow_dispatch", {**OWN, "workflow": "other.yml"})
        assert (refused(unlisted), message(unlisted)) == ("params_invalid", SENTENCE)
        main = await r.run(sid, "github.workflow_dispatch", {**OWN, "ref": "Main"})
        assert (refused(main), message(main)) == ("params_invalid", SENTENCE)
        assert len(github.journal()) == asked
        assert repo.workflow_runs == []

    run10(store_dsn, github, tmp_path, body)


def test_without_the_hub_s_decision_nothing_is_started(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, listed: None
) -> None:
    """A hub before `limits.api` 4 gets no facts and names no tag, a hub that answers without one decided nothing: the
    operation fails `upstream_error` (`decision_missing`), the device never falls back on its own records."""
    github = start_github(world=dispatch_world())
    repo = hello(github)

    async def body(r: R10) -> None:
        sid = await r.session()
        ok(await r.run(sid, "github.create_pull_request", PULL), "github.create_pull_request")
        for api in (3, 4):
            r.ok.pipeline.env.desired = {"limits": {"api": api}}
            r.ok.hub.decisions.append({"state": "accepted"})
            op = await r.run(sid, "github.workflow_dispatch", OWN, key=f"api-{api}")
            assert (failed(op), message(op)) == ("upstream_error", dispatch_facts.NO_DECISION)
            assert (dispatch_facts.DATA in r.ok.hub.requests[-1]) is (api == 4)
        assert repo.workflow_runs == []

    run10(store_dsn, github, tmp_path, body)


# (a company App's token without `contents`, whose read of the workflow file is held with the step to install the
# permission, is `test_app_minimal.test_a_workflow_dispatch_needs_each_permission_of_its_set`)


# -- answers the double does not give --------------------------------------------------------------------------------


def listing(*pulls: dict[str, Any]) -> tuple[int, Any]:
    """GitHub's answer to `GET /repos/octo-org/hello/pulls?head=octo-org:feature&state=open`; each base names the
    repository with its default branch `main`, as GitHub's pull requests do."""
    return 200, [{**item, "base": {**item.get("base", {}), "repo": BASE_REPO}} for item in pulls]


BASE_REPO = {"full_name": REPO, "default_branch": "main"}
"""The base repository of a pull request as GitHub names it in the list: with its default branch."""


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
        if path == "/repos/octo-org/hello/pulls":
            status, payload = listing({"number": 1, "state": "open", "head": head, "base": {"ref": "main"}})
            return httpx.Response(status, json=payload)
        fixed = {
            "/repos/octo-org/hello/git/ref/heads/feature": {"object": {"sha": sha, "type": "commit"}},
            f"/repos/octo-org/hello/compare/refs/heads/main...{sha}": compared(),
            f"/repos/octo-org/hello/compare/{sha}...refs/heads/main": develop_since(),
        }
        if path in fixed:
            return httpx.Response(200, json=fixed[path])
        prefix = "/repos/octo-org/hello/contents/.github/workflows/"
        if path.startswith(prefix) and http.url.params.get("ref") == sha:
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
        heads = [{"repo": {"full_name": REPO}, "ref": "feature", "sha": sha} for sha in ("b" * 40, "c" * 40)]
        status, payload = listing(*({"number": n, "state": "open", "head": h} for n, h in enumerate(heads, 1)))
        return httpx.Response(status, json=payload)

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1, 2)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(op), message(op)) == ("rights_denied", dispatch.MOVED)
        assert reads == ["/repos/octo-org/hello/pulls"]

    run10(store_dsn, MockDouble(), tmp_path, body)


def test_a_stacked_pull_request_is_compared_with_the_default_branch(
    store_dsn: str, tmp_path: Path, listed: None
) -> None:
    """Pull request #1 goes from `feature` into `feature-a`, a branch that changed the workflow: GitHub's comparison of
    the default branch `main` with the head lists the file among the changes since their merge base - refused, nothing
    is posted; the pull request's base is never read."""
    sha = "d" * 40
    posted: list[str] = []
    reads: list[str] = []
    changed = compared({"filename": WORKFLOW_PATH, "status": "modified"})

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        reads.append(f"{path}?ref={http.url.params.get('ref')}")
        if http.method == "POST":
            posted.append(path)
            return httpx.Response(204)
        if path == "/repos/octo-org/hello/pulls":
            head = {"repo": {"full_name": REPO}, "ref": "feature", "sha": sha}
            status, payload = listing({"number": 1, "state": "open", "head": head, "base": {"ref": "feature-a"}})
            return httpx.Response(status, json=payload)
        if path == f"/repos/octo-org/hello/compare/refs/heads/main...{sha}":
            return httpx.Response(200, json=changed)
        assert http.url.params.get("ref") == sha
        content = base64.b64encode(TRIGGERED.encode()).decode()
        return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": content, "sha": "1" * 40})

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert (refused(op), message(op)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        assert posted == []
        # every name of a branch went to GitHub as its full ref (Review 1 of #1259); three reads for a workflow the
        # branch changed, the repository itself is not read (rule E-93)
        assert reads == [
            "/repos/octo-org/hello/pulls?ref=None",
            f"/repos/octo-org/hello/contents/.github/workflows/{VISUAL}?ref={sha}",
            f"/repos/octo-org/hello/compare/refs/heads/main...{sha}?ref=None",
        ]

    run10(store_dsn, MockDouble(), tmp_path, body)


MERGE_BASE = "8" * 40
"""The merge base of the head with `main` in the comparisons of the tests below."""
WORKFLOW_PATH = f".github/workflows/{VISUAL}"
OTHER = {"filename": "src/app.py", "status": "modified"}


def compared(*files: dict[str, Any], merge_base: str | None = MERGE_BASE) -> dict[str, Any]:
    """GitHub's comparison of `main` with the head: its merge base and the files the head changed since."""
    return {"merge_base_commit": None if merge_base is None else {"sha": merge_base}, "files": list(files)}


def develop_since(
    *files: dict[str, Any], commits: tuple[dict[str, Any], ...] = (), total: int | None = None, **extra: Any
) -> dict[str, Any]:
    """GitHub's comparison of the head with `main`: the merge base, the files and the commits of `main` since then
    (`total_commits` their number unless `total` names another)."""
    return {
        **compared(*files),
        "commits": list(commits),
        "total_commits": len(commits) if total is None else total,
        **extra,
    }


def commit(sha: str, *parents: str) -> dict[str, Any]:
    """A commit of a comparison with its parents, the first parent first."""
    return {"sha": sha, "parents": [{"sha": parent} for parent in parents]}


@pytest.mark.parametrize(
    "case",
    [
        # the branch did not change the workflow, and develop did not since the merge base
        ((200, compared(OTHER)), "same"),
        ((200, compared()), "same"),
        # the branch copied the workflow to another name: the workflow itself stays as it was
        ((200, compared({"filename": "b.yml", "status": "copied", "previous_filename": WORKFLOW_PATH})), "same"),
        # the branch changed the workflow, or renamed another file to it or it to another name
        ((200, compared(OTHER, {"filename": WORKFLOW_PATH, "status": "modified"})), "changed"),
        ((200, compared({"filename": WORKFLOW_PATH, "status": "renamed", "previous_filename": "a.yml"})), "changed"),
        ((200, compared({"filename": "b.yml", "status": "renamed", "previous_filename": WORKFLOW_PATH})), "changed"),
        # the branch added the workflow, or copied another one to it
        ((200, compared({"filename": WORKFLOW_PATH, "status": "added"})), "new"),
        ((200, compared({"filename": WORKFLOW_PATH, "status": "copied", "previous_filename": "a.yml"})), "new"),
    ],
)
def test_the_fact_is_the_branch_s_own_change_of_the_workflow(
    store_dsn: str, tmp_path: Path, listed: None, case: tuple[tuple[int, Any], str]
) -> None:
    """ADR-1259 amendment of 2026-12-21: GitHub's comparison of the default branch with the head lists the files the
    branch changed since its merge base; the workflow file among them is `changed` or `new` and the hub refuses it. A
    file the branch kept is `same` once the comparison in the other direction shows the default branch held it (here
    the default branch did not move). These are the reads of step 3: the file on the default branch's tip and
    `GET /repos/{r}` are no longer read (rule E-93)."""
    answer, fact = case
    posted: list[str] = []
    reads: list[str] = []
    handle = precheck_world(answer, posted, reads)

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert r.ok.hub.requests[-1][dispatch_facts.DATA][dispatch_facts.WORKFLOW] == fact
        assert [path for path in reads if "/contents/" in path] == [f"/contents/{HEAD}"]  # only the head's file
        # rule E-93: no read of the repository; the comparison in the other direction only for a file the branch kept
        assert [path for path in reads if "/contents/" not in path and "/git/ref/" not in path] == [
            "/repos/octo-org/hello/pulls",
            MINE,
            *([THEIRS] if fact == "same" else []),
        ]
        if fact == "same":
            assert ok(op, "github.workflow_dispatch")["head_sha"] == HEAD
            assert posted == ["/repos/octo-org/hello/actions/workflows/visual-update.yml/dispatches"]
            return
        sentence = dispatch.CHANGED if fact == "changed" else dispatch.NEW
        assert (refused(op), message(op)) == ("rights_denied", sentence.format(base="main"))
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)


HEAD = "d" * 40
"""The head of the pull request in `precheck_world`."""


MINE = f"/repos/octo-org/hello/compare/refs/heads/main...{HEAD}"
THEIRS = f"/repos/octo-org/hello/compare/{HEAD}...refs/heads/main"


def precheck_world(
    answer: tuple[int, Any], posted: list[str], reads: list[str], theirs: tuple[int, Any] | None = None
) -> Callable[..., httpx.Response]:
    """GitHub for one pull request of `feature` at `HEAD` whose workflow file declares the trigger, `answer` to the
    comparison of `main` with the head (one commit per page) and `theirs` to the comparison in the other direction
    (`dispatch.MAX_COMMITS` per page; default: `main` did not move); posts are kept in `posted`, the `ref` of every read
    of a file in `reads` (with the paths of the other reads)."""
    pull = {"number": 1, "state": "open", "head": {"repo": {"full_name": REPO}, "ref": "feature", "sha": HEAD}}
    routes: dict[str, tuple[int, Any]] = {
        "/repos/octo-org/hello/pulls": listing(pull),
        "/repos/octo-org/hello/git/ref/heads/feature": (200, {"object": {"sha": HEAD, "type": "commit"}}),
        MINE: answer,
        THEIRS: (200, develop_since()) if theirs is None else theirs,
    }
    pages = {MINE: "1", THEIRS: str(dispatch.MAX_COMMITS)}
    content = base64.b64encode(TRIGGERED.encode()).decode()

    def handle(http: httpx.Request) -> httpx.Response:
        path = http.url.path
        if http.method == "POST":
            posted.append(path)
            return httpx.Response(204)
        if path in pages:
            assert http.url.params.get("per_page") == pages[path]
        if path in routes:
            reads.append(path)
            status, payload = routes[path]
            return httpx.Response(status, json=payload)
        reads.append(f"/contents/{http.url.params.get('ref')}")
        return httpx.Response(200, json={"type": "file", "encoding": "base64", "content": content, "sha": "1" * 40})

    return handle


@pytest.mark.parametrize(
    "case",
    [
        # no common history with the default branch: `not_found` with its sentence
        ((404, {"message": "No common ancestor"}), "not_found", dispatch.NO_HISTORY),
        # 300 files: the list may be cut, so nothing tells whether the branch changed the workflow
        ((200, compared(*({"filename": f"f{n}.py", "status": "added"} for n in range(300)))), "size_exceeded", None),
        # out of form: no merge base, no list of files
        ((200, compared(merge_base=None)), "upstream_error", None),
        ((200, {"merge_base_commit": {"sha": MERGE_BASE}}), "upstream_error", None),
    ],
)
def test_a_comparison_that_tells_nothing_fails_visibly(
    store_dsn: str, tmp_path: Path, listed: None, case: tuple[tuple[int, Any], str, str | None]
) -> None:
    """Rule E-76 (no silent default of the device): a comparison without a common history, with a list that may be cut,
    out of form, refused or failed is no fact - the pre-check fails with its code and nothing is posted."""
    answer, code, sentence = case
    posted: list[str] = []
    handle = precheck_world(answer, posted, [])

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert refused(op) == code
        if sentence is not None:
            assert message(op) == sentence
        if code == "size_exceeded":
            assert message(op) == dispatch.CUT
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)


TIP, FIRST, SIDE, OLDER = "1" * 40, "2" * 40, "3" * 40, "4" * 40
"""Commits of `main` since the merge base in the comparisons below: its tip, its first parent, the side of a merge and
a commit not listed."""
DEVELOP_CHANGED = {"filename": WORKFLOW_PATH, "status": "modified"}


@pytest.mark.parametrize(
    "case",
    [
        # develop changed the workflow after the branch left it at a state develop held: the live test of ADR-1478
        (develop_since(DEVELOP_CHANGED, commits=(commit(FIRST, MERGE_BASE), commit(TIP, FIRST))), "same"),
        # ... also behind a merge commit whose first parent leads back to the merge base
        (
            develop_since(
                DEVELOP_CHANGED,
                commits=(commit(SIDE, OLDER), commit(FIRST, MERGE_BASE), commit(TIP, FIRST, SIDE)),
            ),
            "same",
        ),
        # ... and with a list of develop's files GitHub may have cut: the walk decides
        (
            develop_since(*([OTHER] * dispatch.MAX_FILES), commits=(commit(TIP, MERGE_BASE),)),
            "same",
        ),
        # ... and develop renamed the workflow away (its tip has no such file): the walk decides
        (
            develop_since(
                {"filename": "x.yml", "status": "renamed", "previous_filename": WORKFLOW_PATH},
                commits=(commit(TIP, MERGE_BASE),),
            ),
            "same",
        ),
        # Review 2 of #1949: the branch left develop at a commit of a branch merged into develop with a merge commit
        # (a1 changed the workflow, a2 restored it): the merge base is no state develop held, so the file is changed
        (
            develop_since(DEVELOP_CHANGED, commits=(commit(SIDE, MERGE_BASE), commit(TIP, FIRST, SIDE))),
            "changed",
        ),
    ],
)
def test_the_merge_base_is_a_state_the_default_branch_held(
    store_dsn: str, tmp_path: Path, listed: None, case: tuple[dict[str, Any], str]
) -> None:
    """The branch did not change the workflow (`compared` lists other files); the comparison in the other direction
    tells whether the merge base's file is a state the default branch held: its tip has the same file, or its
    first-parent chain leads to the merge base (`same`); a merge base off that chain is `changed`."""
    theirs, fact = case
    posted: list[str] = []
    handle = precheck_world((200, compared(OTHER)), posted, [], theirs=(200, theirs))

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert r.ok.hub.requests[-1][dispatch_facts.DATA][dispatch_facts.WORKFLOW] == fact
        if fact == "same":
            assert ok(op, "github.workflow_dispatch")["head_sha"] == HEAD
            return
        assert (refused(op), message(op)) == ("rights_denied", dispatch.CHANGED.format(base="main"))
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)


@pytest.mark.parametrize(
    "case",
    [
        # a count that does not match the list is out of form; more commits of develop than one page lists cannot tell
        (develop_since(DEVELOP_CHANGED, commits=(commit(TIP, MERGE_BASE),), total=2), "upstream_error"),
        (
            develop_since(
                DEVELOP_CHANGED,
                commits=tuple(commit(f"{n:040x}", MERGE_BASE) for n in range(1, dispatch.MAX_COMMITS + 2)),
            ),
            "size_exceeded",
        ),
        # develop changed too many files to tell (a cut list, the workflow not among them) and moved too far to walk
        (
            develop_since(
                *([OTHER] * dispatch.MAX_FILES),
                commits=tuple(commit(f"{n:040x}", MERGE_BASE) for n in range(1, dispatch.MAX_COMMITS + 2)),
            ),
            "size_exceeded",
        ),
        # a first-parent chain that cycles without reaching the merge base: bounded, never a hang
        (
            develop_since(DEVELOP_CHANGED, commits=(commit(TIP, FIRST), commit(FIRST, SIDE), commit(SIDE, FIRST))),
            "upstream_error",
        ),
        # out of form: another merge base, no unique tip, no list of commits or files
        ({**develop_since(DEVELOP_CHANGED), "merge_base_commit": {"sha": OLDER}}, "upstream_error"),
        (
            develop_since(DEVELOP_CHANGED, commits=(commit(TIP, MERGE_BASE), commit(FIRST, MERGE_BASE))),
            "upstream_error",
        ),
        ({**develop_since(DEVELOP_CHANGED), "commits": None}, "upstream_error"),
        ({"merge_base_commit": {"sha": MERGE_BASE}, "commits": []}, "upstream_error"),
        # no common history in the other direction
        (None, "not_found"),
    ],
)
def test_a_walk_that_cannot_tell_fails_visibly(
    store_dsn: str, tmp_path: Path, listed: None, case: tuple[dict[str, Any] | None, str]
) -> None:
    """Rule E-76: a comparison in the other direction that cannot tell whether the merge base is a state the default
    branch held is no fact - the pre-check fails with its code and nothing is posted."""
    theirs, code = case
    posted: list[str] = []
    answer = (404, {"message": "No common ancestor"}) if theirs is None else (200, theirs)
    handle = precheck_world((200, compared(OTHER)), posted, [], theirs=answer)

    async def body(r: R10) -> None:
        r.ok.env.context.github_options = GitHubOptions(transport=known_user(handle))
        hub_links(r, 1)
        sid = await r.session()
        op = await r.run(sid, "github.workflow_dispatch", OWN)
        assert refused(op) == code
        if code == "size_exceeded":
            assert message(op) == dispatch.UNTOLD
        assert posted == []

    run10(store_dsn, MockDouble(), tmp_path, body)


NOT_BY_APP = "Resource not accessible by integration"


@pytest.mark.parametrize(
    "case",
    [
        # a company App lacks a permission: its own sentence (`reach.refusal`)
        (403, NOT_BY_APP, "octo-agent", "upstream_error"),
        # no access refusal: GitHub's error is passed on
        (403, "Must have admin rights", None, "forbidden"),
        # GitHub's own failure is passed on; the pipeline holds it as a failure of GitHub
        (500, "boom", None, "server_error"),
    ],
)
def test_a_comparison_github_refuses_or_fails_is_passed_on(case: tuple[int, str, str | None, str]) -> None:
    """A refused or failed comparison is never a fact: `_own_change` raises the refusal of `reach.refusal` (with its
    next step or sentence) or GitHub's error, and names no `workflow`."""
    status, text, app, kind = case
    asked: list[str] = []

    def handle(http: httpx.Request) -> httpx.Response:
        asked.append(f"{http.url.path}?per_page={http.url.params.get('per_page')}")
        return httpx.Response(status, json={"message": text})

    async def main() -> str:
        async with client(handle) as github:
            github.company_app = app
            return await dispatch._own_change(github, REPO, "main", HEAD, VISUAL)

    with pytest.raises((CheckFailed, GitHubError)) as caught:
        asyncio.run(main())
    error = caught.value
    found = error.code if isinstance(error, CheckFailed) else error.kind if isinstance(error, GitHubError) else None
    assert found == kind
    assert asked[0] == f"/repos/octo-org/hello/compare/refs/heads/main...{HEAD}?per_page=1"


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
        if "/compare/" in path:
            return httpx.Response(200, json=develop_since())  # the branch and develop kept the workflow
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
