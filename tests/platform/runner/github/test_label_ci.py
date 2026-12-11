"""U-RUN-github (ADR-983): the label `ci` only after a defect-free Review 1 of the pull request's current head.

The runner's side of the owner's decision of 2026-12-11: the formal check of `github.create_issue`, the pre-check of
every type that sets labels (the facts it reads at a mocked GitHub, the refusal `label_forbidden`, fail closed when a
fact cannot be read), the executors' check on the target read just before the write, the guard of every write request
of the GitHub client and of `web.request` (`label_guard`), the facts in the registration (`label_ci`, only towards a
hub that takes them), the answer for an older guest, and the incident of DFXswiss/agent#980 (the label `CI` added
while Review 1 of the head had found two defects). The reading of a Review 1 comment is held equal to the gate's
script in `.github/workflows/ci-after-review-1.yml`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from agent_runner.github import label_ci, label_guard, pull_update, text_gate
from agent_runner.github.client import GitHubClient, LabelRefused, RateGate
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.subagents import guest_features
from agent_runner.vaultuse import web

from ..credentials.kit import Env
from ..operations.kit import OKit
from .conftest import GitHub as Double
from .test_executors import execute, fails, precheck_request
from .test_issues import mocked_env
from .test_pipeline import pipeline_run

ROOT = Path(__file__).resolve().parents[4]
REPO = "octo-org/hello"
HEAD = "a" * 40
OLDER = "b" * 40
PULL = f"/repos/{REPO}/pulls/1"
ISSUE = f"/repos/{REPO}/issues/2"
ISSUE_URL = f"https://api.github.com/repos/{REPO}/issues/5"
GRAPHQL_URL = "https://api.github.com/graphql"
SPELLINGS = ("ci", "CI", " Ci ", "\tcI\n")
"""The label `ci` as the owner named it: any case, with surrounding whitespace."""
OTHERS = ("cic", "ci-light", "a ci", "c i", "bug", "CI ✓")
LABEL_TYPES = ("github.create_issue", "github.update_issue", "github.update_pull_request")


# --- the reading of a Review 1 comment, equal to the gate's -------------------------------------------------------


def review(
    head: str = HEAD,
    defects: object = 0,
    *,
    title: str = "First review with Review session 01a26645-9d13-774f-9d33-e76444fd9b3f",
    login: str = "octo-user",
    kind: str = "User",
    association: str = "MEMBER",
    compact: bool = True,
) -> dict[str, Any]:
    """A Review 1 comment as the platform posts it (`defects` and `head` in its machine block)."""
    data = {"schema": "a38-review/v1", "head": head, "passes": 2, "defects": defects, "lanes": []}
    block = json.dumps(data, separators=(",", ":") if compact else (", ", ": "))
    body = f"EN:\n{title}\nReady.\n\n<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"
    return {"id": 7, "body": body, "user": {"login": login, "type": kind, "id": 5}, "author_association": association}


def gate_module() -> dict[str, Any]:
    """The gate's script of `.github/workflows/ci-after-review-1.yml`, loaded without running it."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci-after-review-1.yml").read_text("utf-8"))
    script = workflow["jobs"]["dispatch"]["steps"][0]["run"]
    namespace: dict[str, Any] = {"__name__": "gate"}
    exec(compile(script, "ci-after-review-1.yml", "exec"), namespace)  # the committed gate script of this repository
    return namespace


def job_condition(comment: dict[str, Any]) -> bool:
    """The gate's job condition (`if:` of the job `dispatch`) for an `issue_comment` event."""
    body, user = comment["body"], comment["user"]
    person = user["type"] != "Bot" and comment["author_association"] in {
        "OWNER",
        "MEMBER",
        "COLLABORATOR",
        "CONTRIBUTOR",
    }
    app = user["type"] == "Bot" and user["login"] == "dfx-agent[bot]"
    titled = "First review with " in body or "Erster Review mit " in body
    return "<!-- A38-REVIEW:v1 -->" in body and titled and '"defects":0' in body and (person or app)


def quoting_zero(defects: object = 2) -> dict[str, Any]:
    """A Review 1 comment whose visible text quotes `"defects":0` while its block reports `defects`: the text passes the
    gate's job condition, only the block decides."""
    found = review(defects=defects)
    return {**found, "body": found["body"].replace("Ready.", 'Ready; the last run said "defects":0.')}


CASES = [
    review(),
    quoting_zero(),
    quoting_zero(None),
    quoting_zero(0),
    review(OLDER),
    review(defects=2),
    review(defects=False),
    review(defects=None),
    review(defects="0"),
    review(title="Erster Review mit Review session x"),
    review(title="Second review with Review session x"),
    review(title="First review with "),
    review(compact=False),
    review(kind="Bot", login="dfx-agent[bot]", association="CONTRIBUTOR"),
    review(kind="Bot", login="renovate[bot]", association="CONTRIBUTOR"),
    review(association="NONE"),
    review(HEAD[:12]),
    {**review(), "body": review()["body"].replace("```json\n", "```json\n[").replace("}\n```", "}]\n```")},
    {**review(), "body": review()["body"] * 2},
    {**review(), "body": review()["body"].replace("<!-- /A38-REVIEW:v1 -->", "")},
]


@pytest.mark.parametrize("comment", CASES, ids=[str(index) for index in range(len(CASES))])
def test_a_review_1_comment_is_read_exactly_as_the_gate_reads_it(comment: dict[str, Any]) -> None:
    gate = gate_module()
    expected = gate["review1_head"](comment) if job_condition(comment) else None
    assert label_ci.review1_head(comment) == expected


def test_only_a_clean_review_1_of_a_trusted_poster_names_a_head() -> None:
    assert label_ci.review1_head(review()) == HEAD
    assert label_ci.review1_head(review(kind="Bot", login="dfx-agent[bot]")) == HEAD
    for refused in (
        review(defects=2),
        quoting_zero(),
        review(compact=False),
        review(association="NONE"),
        review(kind="Bot"),
    ):
        assert label_ci.review1_head(refused) is None
    assert label_ci.review1_head(quoting_zero(0)) == HEAD
    assert label_ci.review1_head("not a comment") is None
    assert label_ci.review1_head({"body": None}) is None


# --- the name, the facts and the guard ------------------------------------------------------------------------------


def test_ci_in_any_case_and_with_surrounding_whitespace_is_the_label_ci() -> None:
    assert all(label_guard.is_ci(name) for name in SPELLINGS)
    assert not any(label_guard.is_ci(name) for name in (*OTHERS, "", None, 7))
    assert label_guard.has_ci(["bug", {"name": " CI "}])
    assert not label_guard.has_ci("ci")  # not a list
    assert not label_guard.has_ci([{"title": "ci"}])


@pytest.mark.parametrize(
    ("facts", "blocked"),
    [
        (label_ci.Facts(requested=False), False),
        (label_ci.Facts(requested=True, present=True), False),
        (label_ci.Facts(requested=True, present=False, review1=True), False),
        (label_ci.Facts(requested=True, present=False, review1=False), True),
        (label_ci.Facts(requested=True), True),
        (label_ci.Facts(requested=None, present=False, review1=False), True),  # type: ignore[arg-type]
    ],
)
def test_the_rule_fails_closed(facts: label_ci.Facts, blocked: bool) -> None:
    assert facts.blocked() is blocked


def test_the_hub_takes_the_facts_only_from_limits_api_2() -> None:
    assert label_ci.hub_takes_facts({"limits": {"api": 2}})
    assert label_ci.hub_takes_facts({"limits": {"api": 3}})
    for desired in (None, {}, {"limits": {"api": 1}}, {"limits": {"api": True}}, {"limits": 2}):
        assert not label_ci.hub_takes_facts(desired)


@pytest.mark.parametrize("name", SPELLINGS)
def test_the_guard_refuses_every_write_that_puts_ci_on_an_issue(name: str) -> None:
    writes: list[tuple[str, str, object]] = [
        ("POST", f"/repos/{REPO}/issues", {"title": "T", "labels": ["bug", name]}),
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": [name]}),
        ("PATCH", f"/repos/{REPO}/issues/5/", {"labels": [{"name": name}]}),
        ("POST", f"/repos/{REPO}/issues/5/labels", {"labels": [name]}),
        ("PUT", f"/repos/{REPO}/issues/5/labels", [name]),
        ("PATCH", f"/repos/{REPO}/labels/light", {"new_name": name}),
        ("PATCH", f"/api/v3/repos/{REPO}/issues/5", {"labels": [name]}),
        ("POST", f"/api/v1/repos/{REPO}/issues/5/labels", {"labels": [name]}),
    ]
    for method, path, body in writes:
        assert label_guard.outgoing(method, path, body) == label_guard.SENT, (method, path)
        assert label_guard.outgoing(method.lower(), path, body) == label_guard.SENT


def test_the_guard_passes_other_labels_removals_and_reads() -> None:
    passing: list[tuple[str, str, object]] = [
        ("POST", f"/repos/{REPO}/issues", {"title": "T", "labels": list(OTHERS)}),
        ("POST", f"/repos/{REPO}/issues", {"title": "ci"}),
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": ["bug"], "title": "ci"}),
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": []}),
        ("DELETE", f"/repos/{REPO}/issues/5/labels/ci", None),
        ("POST", f"/repos/{REPO}/issues/5/comments", {"body": "labels: ci"}),
        ("POST", f"/repos/{REPO}/labels", {"name": "ci"}),  # a label of the repository puts it on nothing
        ("PATCH", f"/repos/{REPO}/labels/ci", {"new_name": "light"}),
        ("PATCH", f"/repos/{REPO}/pulls/5", {"title": "ci"}),
        ("GET", f"/repos/{REPO}/issues/5", None),
        ("POST", "/graphql", {"query": "query { repository { labels { nodes { name } } } }"}),
        ("POST", "/graphql", {"query": pull_update.TO_READY}),
        ("POST", "/graphql", {"query": pull_update.TO_DRAFT}),
    ]
    for method, path, body in passing:
        assert label_guard.outgoing(method, path, body) is None, (method, path, body)


def test_the_guard_refuses_every_graphql_mutation_that_names_a_label() -> None:
    for query in (
        "mutation($id: ID!, $l: [ID!]!) { addLabelsToLabelable(input: {labelableId: $id, labelIds: $l}) { x } }",
        'mutation { createIssue(input: {repositoryId: "R", title: "T", labelIds: ["L"]}) { issue { id } } }',
        'mutation { updatePullRequest(input: {pullRequestId: "P", labelIds: ["L"]}) { clientMutationId } }',
        'mutation { createLabel(input: {repositoryId: "R", name: "ci", color: "fff"}) { label { id } } }',
    ):
        for path in ("/graphql", "/api/graphql"):
            assert label_guard.outgoing("POST", path, {"query": query, "variables": {}}) == label_guard.SENT
    assert label_guard.outgoing("POST", "/graphql", ["mutation", "addLabelsToLabelable"]) == label_guard.SENT


def test_an_allowance_lets_exactly_that_issue_through_in_its_context() -> None:
    write = ("PATCH", f"/repos/{REPO}/issues/5", {"labels": ["CI"]})
    with label_guard.allowed("Octo-Org/Hello", 5):
        assert label_guard.outgoing(*write) is None
        assert label_guard.outgoing("POST", f"/repos/{REPO}/issues/5/labels", ["ci"]) is None
        assert label_guard.outgoing("PATCH", f"/repos/{REPO}/issues/6", {"labels": ["ci"]}) == label_guard.SENT
        assert label_guard.outgoing("POST", f"/repos/{REPO}/issues", {"labels": ["ci"]}) == label_guard.SENT
    assert label_guard.outgoing(*write) == label_guard.SENT


def test_a_text_body_is_judged_as_json_or_by_the_word_ci() -> None:
    path = f"/repos/{REPO}/issues/5"
    assert label_guard.outgoing_text("PATCH", path, json.dumps({"labels": [" Ci "]})) == label_guard.SENT
    assert label_guard.outgoing_text("PATCH", path, json.dumps({"labels": ["bug"]})) is None
    assert label_guard.outgoing_text("PATCH", path, "labels=CI") == label_guard.SENT  # no JSON: fail closed
    assert label_guard.outgoing_text("PATCH", path, "labels=cicd") is None
    assert label_guard.outgoing_text("PATCH", path, "") is None
    assert label_guard.outgoing_text("POST", "/graphql", "mutation { addLabelsToLabelable }") == label_guard.SENT


def test_the_client_refuses_the_write_before_it_is_sent() -> None:
    sent: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={})

    async def main() -> None:
        async with client_of(httpx.MockTransport(handle)) as client:
            for name in SPELLINGS:
                with pytest.raises(LabelRefused) as refused:
                    await client.request("PATCH", f"/repos/{REPO}/issues/1", body={"labels": [name]})
                assert (refused.value.kind, refused.value.retryable) == ("unprocessable", False)
            with pytest.raises(LabelRefused):
                await client.graphql("mutation { addLabelsToLabelable(input: {}) { clientMutationId } }", {})
            assert sent == []
            await client.request("PATCH", f"/repos/{REPO}/issues/1", body={"labels": ["bug"]})
            with label_guard.allowed(REPO, 1):
                await client.request("PATCH", f"/repos/{REPO}/issues/1", body={"labels": ["ci"]})
            assert sent == [f"PATCH /repos/{REPO}/issues/1"] * 2

    asyncio.run(main())


# --- the formal checks and web.request ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", SPELLINGS)
def test_a_new_issue_never_carries_ci(name: str) -> None:
    with pytest.raises(CheckFailed) as failed:
        checks._create_issue_check({"repo": REPO, "title": "T", "labels": ["bug", name]})
    assert failed.value.error() == {
        "code": "label_forbidden",
        "message": label_ci.REFUSED,
        "pointers": ["/params/labels"],
    }
    assert checks.BETWEEN["github.create_issue"] is checks._create_issue_check


def test_a_new_issue_with_other_labels_passes_the_formal_check() -> None:
    checks._create_issue_check({"repo": REPO, "title": "T", "labels": list(OTHERS)})
    checks._create_issue_check({"repo": REPO, "title": "T"})


@pytest.mark.parametrize(
    ("url", "method", "body"),
    [
        (f"https://api.github.com/repos/{REPO}/issues/5", "PATCH", json.dumps({"labels": ["CI"]})),
        (f"https://api.github.com/repos/{REPO}/issues/5/labels?x=1", "POST", json.dumps({"labels": [" ci "]})),
        (f"https://api.github.com/repos/{REPO}/issues", "POST", json.dumps({"title": "T", "labels": ["Ci"]})),
        ("https://api.github.com/graphql", "POST", json.dumps({"query": "mutation { addLabelsToLabelable }"})),
        (f"https://git.example/api/v1/repos/{REPO}/issues/5/labels", "PUT", "ci"),
    ],
)
def test_a_web_request_never_puts_ci_on_an_issue(url: str, method: str, body: str) -> None:
    with pytest.raises(CheckFailed) as failed:
        web.check({"item": "i", "url": url, "method": method, "body": body})
    assert (failed.value.code, failed.value.pointers) == ("label_forbidden", ["/params/body"])


def test_other_web_requests_pass_the_label_check() -> None:
    web.check({"item": "i", "url": f"https://api.github.com/repos/{REPO}/issues/5", "method": "GET"})
    web.check({"item": "i", "url": f"https://api.github.com/repos/{REPO}/issues/5", "method": "PATCH", "body": "{}"})
    web.check(
        {"item": "i", "url": "https://api.example/v1/ci", "method": "POST", "body": json.dumps({"labels": ["ci"]})}
    )


# --- the pre-checks against a mocked GitHub -----------------------------------------------------------------------


class GitHub:
    """A mocked GitHub: the account, the repository, pull request 1 (its head and labels), its comments, the
    permissions of their posters and issue 2; writes change the labels and are recorded."""

    def __init__(self) -> None:
        self.labels: list[str] = ["bug"]
        self.head = HEAD
        self.comments: list[dict[str, Any]] = []
        self.permissions: dict[str, str] = {"octo-user": "write"}
        self.issue_labels: list[str] = ["bug"]
        self.failing: set[str] = set()
        self.seen: list[str] = []
        self.writes: list[tuple[str, str, Any]] = []

    def issue(self, number: int, labels: list[str]) -> dict[str, Any]:
        return {
            "number": number,
            "title": "T",
            "state": "open",
            "state_reason": None,
            "user": {"login": "octo-user"},
            "labels": [{"name": name} for name in labels],
            "assignees": [],
            "comments": 0,
            "created_at": "2026-12-11T17:00:00Z",
            "updated_at": "2026-12-11T17:00:00Z",
            "closed_at": None,
            "html_url": f"https://github.com/{REPO}/issues/{number}",
        }

    def pull(self) -> dict[str, Any]:
        return {
            "number": 1,
            "node_id": "PR_kwDOAbc123",
            "title": "T",
            "state": "open",
            "draft": True,
            "base": {"ref": "develop"},
            "head": {"sha": self.head, "ref": "feature"},
            "labels": [{"name": name} for name in self.labels],
            "html_url": f"https://github.com/{REPO}/pull/1",
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        self.seen.append(f"{method} {path}")
        if path in self.failing:
            return httpx.Response(502, json={"message": "Bad Gateway"})
        found = self.read(path) if method == "GET" else self.write(method, path, request)
        return found if found is not None else httpx.Response(404, json={"message": "Not Found"})

    def write(self, method: str, path: str, request: httpx.Request) -> httpx.Response | None:
        body = json.loads(request.content) if request.content else {}
        self.writes.append((method, path, body or None))
        if path == f"/repos/{REPO}/issues/1":
            self.labels = list(body["labels"])
            return httpx.Response(200, json=self.issue(1, self.labels))
        if path == ISSUE:
            self.issue_labels = list(body.get("labels", self.issue_labels))
            return httpx.Response(200, json=self.issue(2, self.issue_labels))
        if path == f"/repos/{REPO}/issues":
            return httpx.Response(201, json={"number": 3, "id": 33, "html_url": f"https://github.com/{REPO}/issues/3"})
        return None

    def read(self, path: str) -> httpx.Response | None:
        prefix = f"/repos/{REPO}/collaborators/"
        login = path[len(prefix) :].split("/", 1)[0] if path.startswith(prefix) else None
        answers: dict[str, Any] = {
            "/user": {"id": 101, "login": "octo-user"},
            f"/repos/{REPO}": {"full_name": REPO, "permissions": {"push": True}},
            PULL: self.pull(),
            f"/repos/{REPO}/issues/1/comments": self.comments,
            ISSUE: self.issue(2, self.issue_labels),
        }
        if login in self.permissions:
            return httpx.Response(200, json={"permission": self.permissions[str(login)]})
        return httpx.Response(200, json=answers[path]) if path in answers else None


def with_github(dsn: str, github: GitHub, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with mocked_env(dsn, github) as env:
            await body(env)

    asyncio.run(main())


async def checked(env: Env, op_type: str, params: dict[str, Any]) -> dict[str, Any]:
    found = await PRECHECKS[op_type](precheck_request(env, op_type, {"repo": REPO, **params}))
    return dict(found.data)


async def refusal(env: Env, op_type: str, params: dict[str, Any]) -> CheckFailed:
    with pytest.raises(CheckFailed) as failed:
        await PRECHECKS[op_type](precheck_request(env, op_type, {"repo": REPO, **params}))
    return failed.value


def test_every_type_that_sets_labels_is_judged() -> None:
    contracts = json.loads((ROOT / "contracts/ops/objects.json").read_text("utf-8"))["$defs"]
    setting = {
        f"github.{name[len('params_github_') :]}"
        for name, schema in contracts.items()
        if name.startswith("params_github_")
        and "labels" in schema.get("properties", {})
        and name != "params_github_list_issues"
    }
    assert setting == set(LABEL_TYPES) == set(label_ci.LABEL_TYPES)
    for op_type in label_ci.LABEL_TYPES:
        assert PRECHECKS[op_type].__wrapped__ in (text_gate.checked, text_gate.issue_checked)  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", SPELLINGS)
def test_ci_on_a_pull_request_without_a_review_1_is_refused(store_dsn: str, name: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        refused = await refusal(env, "github.update_pull_request", {"number": 1, "labels": ["bug", name]})
        assert refused.error() == {
            "code": "label_forbidden",
            "message": label_ci.REFUSED,
            "pointers": ["/params/labels"],
        }
        assert f"GET /repos/{REPO}/issues/1/comments" in github.seen
        assert github.writes == []

    with_github(store_dsn, github, body)


def test_the_incident_of_980_is_refused(store_dsn: str) -> None:
    """DFXswiss/agent#980, 2026-12-11T17:57:53Z: `dfx-agent[bot]` added the label `CI` while Review 1 of the head had
    found two defects. The pre-check refuses it, and so does the hub on the facts the registration would carry."""
    github = GitHub()
    github.comments = [review(defects=2, kind="Bot", login="dfx-agent[bot]", association="CONTRIBUTOR")]

    async def body(env: Env) -> None:
        refused = await refusal(env, "github.update_pull_request", {"number": 1, "labels": ["CI"]})
        assert refused.code == "label_forbidden"
        async with _client(env) as client:
            found = await label_ci.read_facts(client, REPO, 1, "github.update_pull_request")
        assert found == label_ci.Facts(requested=True, present=False, review1=False, head=HEAD)
        assert found.blocked()
        assert github.writes == []

    with_github(store_dsn, github, body)


def _client(env: Env) -> GitHubClient:
    return client_of(env.context.github_options.transport)


def client_of(transport: httpx.AsyncBaseTransport) -> GitHubClient:
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.mock",
        web_url="https://web.mock",
        token="t",
        wall=lambda: 0.0,
        sleep=sleep,
        gate=RateGate(),
        transport=transport,
    )


@pytest.mark.parametrize("name", SPELLINGS)
def test_ci_after_a_clean_review_1_of_the_current_head_passes(store_dsn: str, name: str) -> None:
    github = GitHub()
    github.comments = [{"id": 1, "body": "hi", "user": {"login": "x", "type": "User"}}, review()]

    async def body(env: Env) -> None:
        data = await checked(env, "github.update_pull_request", {"number": 1, "labels": ["bug", name]})
        assert data["label_ci"] == {"requested": True, "present": False, "review1": True}
        assert data["label_ci_head"] == HEAD
        assert f"GET /repos/{REPO}/collaborators/octo-user/permission" in github.seen

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    "comment",
    [
        review(OLDER),  # an older head: a new commit voids Review 1
        review(defects=1),
        quoting_zero(),  # the block's defects decide, not a quoted text
        review(compact=False),
        review(association="NONE"),
        review(kind="Bot", login="renovate[bot]"),
        review(login="reader"),  # a person without write access
        review(login="stranger"),  # no collaborator (404)
        review(title="Second review with Review session x"),
    ],
)
def test_ci_without_a_clean_review_1_of_the_current_head_is_refused(store_dsn: str, comment: dict[str, Any]) -> None:
    github = GitHub()
    github.permissions["reader"] = "read"
    github.comments = [comment]

    async def body(env: Env) -> None:
        assert (
            await refusal(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})
        ).code == "label_forbidden"

    with_github(store_dsn, github, body)


def test_the_platform_app_s_clean_review_1_counts_without_a_permission_read(store_dsn: str) -> None:
    github = GitHub()
    github.comments = [review(kind="Bot", login="dfx-agent[bot]", association="CONTRIBUTOR")]

    async def body(env: Env) -> None:
        data = await checked(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})
        assert data["label_ci"]["review1"] is True
        assert not any("/collaborators/" in line for line in github.seen)

    with_github(store_dsn, github, body)


def test_keeping_a_ci_a_person_set_and_removing_ci_pass(store_dsn: str) -> None:
    github = GitHub()
    github.labels = ["bug", "CI"]

    async def body(env: Env) -> None:
        kept = await checked(env, "github.update_pull_request", {"number": 1, "labels": ["bug", "ci"]})
        assert kept["label_ci"] == {"requested": True, "present": True, "review1": None}
        assert f"GET /repos/{REPO}/issues/1/comments" not in github.seen  # nothing more to read
        removed = await checked(env, "github.update_pull_request", {"number": 1, "labels": ["bug"]})
        assert removed["label_ci"] == {"requested": False, "present": None, "review1": None}
        title = await checked(env, "github.update_pull_request", {"number": 1, "title": "T"})
        assert title["label_ci"]["requested"] is False

    with_github(store_dsn, github, body)


def test_other_labels_need_no_read(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        data = await checked(env, "github.update_pull_request", {"number": 1, "labels": list(OTHERS)})
        assert data["label_ci"]["requested"] is False
        assert github.seen == ["GET /user", f"GET /repos/{REPO}"]

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("failing", "message"),
    [
        (PULL, label_ci.UNREAD),
        (f"/repos/{REPO}/issues/1/comments", label_ci.UNREAD),
        # a permission that does not read counts as none (`automerge.may_write`): no Review 1, refused all the same
        (f"/repos/{REPO}/collaborators/octo-user/permission", label_ci.REFUSED),
    ],
)
def test_a_fact_that_cannot_be_read_refuses_ci(store_dsn: str, failing: str, message: str) -> None:
    github = GitHub()
    github.comments = [review()]
    github.failing.add(failing)

    async def body(env: Env) -> None:
        refused = await refusal(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})
        assert (refused.code, refused.message) == ("label_forbidden", message)

    with_github(store_dsn, github, body)


def test_a_pull_request_without_a_head_refuses_ci(store_dsn: str) -> None:
    github = GitHub()
    github.head = "not a sha"

    async def body(env: Env) -> None:
        assert (
            await refusal(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})
        ).message == label_ci.UNREAD

    with_github(store_dsn, github, body)


def test_an_issue_gets_ci_only_while_it_carries_it(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        for name in SPELLINGS:
            assert (
                await refusal(env, "github.update_issue", {"number": 2, "labels": [name]})
            ).code == "label_forbidden"
            assert (
                await refusal(env, "github.create_issue", {"title": "T", "labels": [name]})
            ).code == "label_forbidden"
        github.issue_labels = ["ci"]
        data = await checked(env, "github.update_issue", {"number": 2, "labels": ["CI", "bug"]})
        assert data["label_ci"] == {"requested": True, "present": True, "review1": None}
        removed = await checked(env, "github.update_issue", {"number": 2, "labels": []})
        assert removed["label_ci"]["requested"] is False
        created = await checked(env, "github.create_issue", {"title": "T", "labels": ["bug"]})
        assert created["label_ci"]["requested"] is False

    with_github(store_dsn, github, body)


# --- the executors on fresh facts --------------------------------------------------------------------------------


def facts(review1: bool | None, head: str | None = HEAD) -> dict[str, Any]:
    return {"label_ci": {"requested": True, "present": False, "review1": review1}, "label_ci_head": head}


def test_the_executor_adds_ci_after_a_clean_review_1_of_the_head_it_reads(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        result = await execute(
            env, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["bug", "ci"]}, data=facts(True)
        )
        assert result["labels"] == ["bug", "ci"]
        assert github.writes == [("PATCH", f"/repos/{REPO}/issues/1", {"labels": ["bug", "ci"]})]

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (facts(True, OLDER), label_ci.MOVED),  # a commit after the pre-check voids its Review 1
        (facts(False), label_ci.REFUSED),
        (facts(None), label_ci.REFUSED),
        ({}, label_ci.REFUSED),  # no facts: nothing is allowed
    ],
)
def test_the_executor_refuses_ci_before_anything_is_written(store_dsn: str, data: dict[str, Any], message: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "title": "New", "labels": ["CI"]}
        failed = await fails(env, "github.update_pull_request", params, data=data)
        assert (failed.code, failed.message, failed.retryable) == ("label_forbidden", message, False)
        assert github.writes == []

    with_github(store_dsn, github, body)


def test_the_executor_refuses_ci_of_a_pull_request_without_a_head(store_dsn: str) -> None:
    github = GitHub()
    github.head = "x"

    async def body(env: Env) -> None:
        failed = await fails(
            env, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["ci"]}, data=facts(True)
        )
        assert (failed.code, failed.message) == ("label_forbidden", label_ci.UNREAD)

    with_github(store_dsn, github, body)


def test_the_executor_keeps_a_ci_the_target_carries_and_removes_it(store_dsn: str) -> None:
    github = GitHub()
    github.labels = ["CI"]
    github.issue_labels = ["ci"]

    async def body(env: Env) -> None:
        kept = await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["ci", "bug"]})
        assert kept["labels"] == ["ci", "bug"]
        removed = await execute(env, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": []})
        assert removed["labels"] == []
        issue = await execute(env, "github.update_issue", {"repo": REPO, "number": 2, "labels": [" CI "]})
        assert issue["labels"] == [" CI "]
        assert [write[1] for write in github.writes] == [f"/repos/{REPO}/issues/1"] * 2 + [ISSUE]

    with_github(store_dsn, github, body)


def test_the_executors_of_issues_refuse_ci(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        update = await fails(
            env, "github.update_issue", {"repo": REPO, "number": 2, "labels": ["ci"]}, data=facts(True)
        )
        assert (update.code, update.message) == ("label_forbidden", label_ci.REFUSED)
        # a new issue: the formal check refuses it first; the client's guard refuses it once more
        create = await fails(env, "github.create_issue", {"repo": REPO, "title": "T", "labels": ["Ci"]})
        assert (create.code, create.message) == ("label_forbidden", label_guard.SENT)
        assert github.writes == []

    with_github(store_dsn, github, body)


# --- the registration, the older guest and the pipeline ---------------------------------------------------------


def test_an_older_guest_reads_label_forbidden_as_params_invalid() -> None:
    answer = {"operation_id": "o", "status": "rejected", "error": {"code": "label_forbidden", "message": "m"}}
    assert guest_features.without_label_codes(answer)["error"] == {"code": "params_invalid", "message": "m"}
    assert guest_features.without_label_codes({"status": "ok"}) == {"status": "ok"}
    assert guest_features.code_for("label_forbidden", forks=True, moves=True, labels=False) == "params_invalid"
    assert guest_features.code_for("label_forbidden", forks=True, moves=True) == "label_forbidden"
    assert guest_features.label_code(None) is None


def test_through_the_pipeline_ci_without_review_1_is_rejected_locally(store_dsn: str, github: Double) -> None:
    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 2}}
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "label_forbidden"})
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["CI"]})
        assert (op.state, op.error_code) == ("rejected", "label_forbidden")
        (registration,) = kit.hub.requests
        assert (registration["local_check"], registration["error_code"]) == ("rejected", "label_forbidden")
        assert "label_ci" not in registration
        assert not any(line.startswith("PATCH") for line in github.paths())

    pipeline_run(store_dsn, github, body)


def test_through_the_pipeline_ci_after_a_clean_review_1_reaches_the_double(store_dsn: str, github: Double) -> None:
    """The allowed path against the GitHub double: a defect-free Review 1 of the pull request's head by a collaborator
    with write access (`GET …/collaborators/{login}/permission` of the double) lets the label `ci` through, and the
    registration names the facts."""

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 2}}
        world = github.double.world
        with world.lock:
            repo = world.repo("octo-org", "hello")
            assert repo is not None
            head = repo.head_of(repo.pulls[1])  # type: ignore[index]
            assert head is not None
            world.add_comment(repo, 1, review(head)["body"], "octo-user")
        sid = await kit.session()
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["bug", " CI "]})
        assert op.state == "succeeded", op.answer
        (registration,) = kit.hub.requests
        assert registration["label_ci"] == {"requested": True, "present": False, "review1": True}
        assert f"GET /repos/{REPO}/collaborators/octo-user/permission" in github.paths()
        assert f"PATCH /repos/{REPO}/issues/1" in github.paths()

    pipeline_run(store_dsn, github, body)


def test_the_double_answers_the_permission_of_a_collaborator(store_dsn: str, github: Double) -> None:
    async def body(kit: OKit) -> None:
        world = github.double.world
        with world.lock:
            repo = world.repo("octo-org", "hello")
            assert repo is not None
            head = repo.head_of(repo.pulls[1])  # type: ignore[index]
            assert head is not None
            world.add_comment(repo, 1, review(head)["body"], "nobody-known")
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "label_forbidden"})
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["ci"]})
        assert (op.state, op.error_code) == ("rejected", "label_forbidden")

    pipeline_run(store_dsn, github, body)


@pytest.mark.parametrize(
    ("params", "requested"),
    [
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":["CI"]}'}, True),
        ({"url": GRAPHQL_URL, "method": "POST", "body": "mutation { addLabelsToLabelable }"}, True),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":["bug"]}'}, False),
        ({"url": ISSUE_URL}, False),
        ({"url": "not a url"}, False),
    ],
)
def test_the_facts_of_a_web_request(params: dict[str, Any], requested: bool) -> None:
    found = label_ci.web_facts(params)
    assert found == label_ci.Facts(requested=requested, present=None, review1=False)
    assert found.blocked() is requested


def test_the_registration_of_a_web_request_names_its_facts(store_dsn: str, github: Double) -> None:
    """`web.request` reaches a GitHub API with a vault item: the hub judges it on its facts as well (ADR-983)."""

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 2}}
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "rights_denied"})
        params = {"item": "0193002d-0000-7000-8000-0000000000c3", "url": "https://api.example/v1/x", "method": "GET"}
        await kit.run(sid, "web.request", params)
        (registration,) = kit.hub.requests
        if registration["local_check"] == "passed":
            assert registration["label_ci"] == {"requested": False, "present": None, "review1": False}
        else:
            assert "label_ci" not in registration

    pipeline_run(store_dsn, github, body)


def test_a_poster_without_a_login_or_an_answer_without_an_object_refuses(store_dsn: str) -> None:
    github = GitHub()
    nameless = review()
    nameless["user"] = {"type": "User"}
    github.comments = [nameless]

    async def body(env: Env) -> None:
        assert (await refusal(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})).message == (
            label_ci.REFUSED
        )

    with_github(store_dsn, github, body)

    class Listing(GitHub):
        def read(self, path: str) -> httpx.Response | None:
            return httpx.Response(200, json=[]) if path == PULL else super().read(path)

    listing = Listing()

    async def unread(env: Env) -> None:
        assert (await refusal(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})).message == (
            label_ci.UNREAD
        )

    with_github(store_dsn, listing, unread)


@pytest.mark.parametrize(("api", "sent"), [(2, True), (1, False)])
def test_the_registration_names_the_facts_to_a_hub_that_takes_them(
    store_dsn: str, github: Double, api: int, sent: bool
) -> None:
    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": api}}
        sid = await kit.session()
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["bug"]})
        assert op.state == "succeeded"
        (registration,) = kit.hub.requests
        assert registration["local_check"] == "passed"
        if sent:
            assert registration["label_ci"] == {"requested": False, "present": None, "review1": None}
        else:
            assert "label_ci" not in registration

    pipeline_run(store_dsn, github, body)
