"""U-RUN-github (ADR-983): the facts of the label `ci` the runner reads for the hub, which decides.

The owner's decision of 2026-12-11: the label `ci` is added to a pull request only once a defect-free Review 1 of its
current head exists, and the hub alone refuses (the runner gets no admission rule of its own, KONZEPT E-76 and E-78).
Here: the reading of a Review 1 comment, held equal to the gate's script in `.github/workflows/ci-after-review-1.yml`;
what a request is (`label_names`); the facts the pre-check of every type that sets labels reads at a mocked GitHub
(unknown where a read fails); that the runner refuses nothing itself; the facts in the registration (`label_ci`, only
towards a hub that takes them), also of `web.request`; the allowed path through the GitHub double; the answer for an
older guest; and the incident of DFXswiss/agent#980 (the label `CI` added while Review 1 of the head had found two
defects)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import httpx
import pytest
import yaml

from agent_doubles.github.repos import User
from agent_runner.github import label_ci, label_names, labeller, pull_update, text_gate
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.operations import checks
from agent_runner.subagents import guest_features
from agent_runner.vaultuse import web

from ..credentials.kit import Env
from ..operations.kit import OKit
from .conftest import TOKEN
from .conftest import GitHub as Double
from .test_executors import execute, precheck_request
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
VARIABLES_MUTATION = {
    "query": "mutation M($i:UpdatePullRequestInput!){updatePullRequest(input:$i){clientMutationId}}",
    "variables": {"i": {"pullRequestId": "P", "labelIds": ["L"]}},
}
"""A GraphQL label write with its label IDs in the variables (Review 2 of #983)."""
BY_ID = "https://api.github.com/repositories/1/issues/5"
"""An issue of a repository named by its ID, as GitHub's redirects of a renamed repository name it."""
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


def deep_review(depth: int = 20_000, value: str | None = None) -> dict[str, Any]:
    """A Review 1 comment whose machine block nests lists deeper than `json.loads` parses (or holds `value`)."""
    found = review(kind="Bot", login="dfx-agent[bot]")
    inner = "[" * depth + "]" * depth if value is None else value
    block = '{"head":"' + HEAD + '","defects":0,"x":' + inner + "}"
    start, end = found["body"].index("```json\n") + 8, found["body"].index("\n```\n<!-- /A38")
    return {**found, "body": found["body"][:start] + block + found["body"][end:]}


def test_a_review_block_nested_too_deep_does_not_count_and_the_others_are_read() -> None:
    """Review 2 of #983 at 7438216: such a comment is no Review 1 - it neither raises nor hides a later clean one."""
    long_int = deep_review(value="9" * 5000)  # longer than Python's int-string limit (Review 1 of #983 at d11ad00)
    for broken in (deep_review(), long_int):
        assert len(broken["body"]) < 65536  # GitHub's comment limit
        assert label_ci.review1_head(broken) is None

    class Client:
        async def items(self, path: str, max_pages: int) -> list[dict[str, Any]]:
            return [deep_review(), long_int, review(kind="Bot", login="dfx-agent[bot]")]

    found = asyncio.run(label_ci._reviews(Client(), REPO, 5, HEAD))  # type: ignore[arg-type]
    assert found == (True, (HEAD,), False)
    gate = gate_module()
    assert gate["review1_head"](long_int) is None  # the gate skips it as well


# --- the name and what a request is ----------------------------------------------------------------------------


def test_ci_in_any_case_and_with_surrounding_whitespace_is_the_label_ci() -> None:
    assert all(label_names.is_ci(name) for name in SPELLINGS)
    assert not any(label_names.is_ci(name) for name in (*OTHERS, "", None, 7))
    assert label_names.has_ci(["bug", {"name": " CI "}])
    assert not label_names.has_ci("ci")  # not a list
    assert not label_names.has_ci([{"title": "ci"}])


@pytest.mark.parametrize("name", SPELLINGS)
def test_every_write_that_puts_ci_on_an_issue_is_named(name: str) -> None:
    writes: list[tuple[str, str, object]] = [
        ("POST", f"/repos/{REPO}/issues", {"title": "T", "labels": ["bug", name]}),
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": [name]}),
        ("PATCH", f"/repos/{REPO}/issues/5/", {"labels": [{"name": name}]}),
        ("POST", f"/repos/{REPO}/issues/5/labels", {"labels": [name]}),
        ("PUT", f"/repos/{REPO}/issues/5/labels", [name]),
        ("PATCH", f"/repos/{REPO}/labels/light", {"new_name": name}),
        ("PATCH", f"/api/v3/repos/{REPO}/issues/5", {"labels": [name]}),
        ("POST", f"/api/v1/repos/{REPO}/issues/5/labels", {"labels": [name]}),
        # GitHub serves a repository under its ID too, and a server decodes escapes and merges slashes
        ("POST", "/repositories/1/issues/5/labels", [name]),
        ("PATCH", "/repositories/1/issues/5", {"labels": [name]}),
        ("POST", "/repositories/1/issues", {"title": "T", "labels": [name]}),
        ("PATCH", "/repositories/1/labels/light", {"new_name": name}),
        ("PATCH", f"/repos/{REPO}//issues/5", {"labels": [name]}),
        ("PATCH", "/repos/octo-org/hello/%69ssues/5", {"labels": [name]}),
        ("PATCH", "/repos/octo-org/hello/%2569ssues/5", {"labels": [name]}),
        ("PATCH", "/REPOS/octo-org/hello/ISSUES/5", {"labels": [name]}),
        # a single label as a string, which GitHub takes as well
        ("PUT", f"/repos/{REPO}/issues/5/labels", name),
        ("POST", f"/repos/{REPO}/issues/5/labels", name),
        ("POST", f"/repos/{REPO}/issues/5/labels", {"labels": name}),
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": name}),
        ("POST", f"/repos/{REPO}/issues", {"title": "T", "labels": name}),
        # GitHub routes POST like PATCH on an issue and a label, and resolves a number with a suffix or a sign
        ("POST", f"/repos/{REPO}/issues/5", {"labels": [name]}),
        ("POST", f"/repos/{REPO}/labels/light", {"new_name": name}),
        ("PATCH", f"/repos/{REPO}/issues/5abc", {"labels": [name]}),
        ("PATCH", f"/repos/{REPO}/issues/5.json", {"labels": [name]}),
        ("PATCH", f"/repos/{REPO}/issues/+5", {"labels": [name]}),
        ("POST", f"/repos/{REPO}/issues/5abc/labels", [name]),
        ("PATCH", "/repositories/1abc/issues/5", {"labels": [name]}),
        # a label given by its ID tells nothing of its name: it counts as ci
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": [{"id": 123}]}),
        ("POST", f"/repos/{REPO}/issues", {"title": "T", "labels": [{"name": "bug", "id": 1}]}),
        ("POST", f"/repos/{REPO}/issues/5/labels", {"labels": [{"node_id": "LA_x"}]}),
        ("PUT", f"/repos/{REPO}/issues/5/labels", [{"color": "fff"}]),
        # the HTTP client removes dot segments before it sends the request
        ("POST", f"/repos/{REPO}/issues/5/x/../labels", [name]),
        ("POST", f"/repos/{REPO}/issues/5/./labels", [name]),
        ("POST", f"/repos/{REPO}/issues/5/x/%2e%2e/labels", [name]),
        ("PATCH", f"/repos/{REPO}/pulls/../issues/5", {"labels": [name]}),
        ("POST", "/GraphQL", {"query": "mutation { addLabelsToLabelable }"}),
        # fail closed: a list body anywhere on an issue or label path, and a label named ci being created
        ("PATCH", f"/repos/{REPO}/issues/5", [name]),
        ("PATCH", f"/repos/{REPO}/labels/light", [name]),
        ("POST", f"/repos/{REPO}/labels", {"name": name}),
    ]
    for method, path, body in writes:
        assert label_names.adds_ci(method, path, body), (method, path)
        assert label_names.adds_ci(method.lower(), path, body)


@pytest.mark.parametrize("name", SPELLINGS)
def test_a_path_is_never_read_by_github_s_routes(name: str) -> None:
    """Escaped slashes, escaped dots and deep escapes (Review 1 of #983 at ad87710): a server routes on the raw path and
    decodes a segment afterwards, so `%2F` stays inside a segment. The path is not matched against routes at all: every
    write whose path names issues or labels in any reading counts when its body may name `ci`."""
    for method, path, body in (
        ("PATCH", f"/repos/{REPO}/labels/x%2Fy", {"new_name": name}),
        ("POST", f"/repos/{REPO}/labels/x%2Fy", {"new_name": name}),
        ("PATCH", f"/repos/{REPO}/issues/5%2Fx", {"labels": [name]}),
        ("POST", f"/repos/{REPO}/issues/5%2Fx", {"labels": [name]}),
        ("PATCH", f"/repos/{REPO}/issues/5%252Fx", {"labels": [name]}),
        ("PATCH", f"/repos/{REPO}/issues/5%2F%2E%2E", {"labels": [name]}),
        ("PATCH", f"/repos/{REPO}/issues/5%2f..", {"labels": [name]}),
        ("PATCH", "/repos/o/r/%252569ssues/5", {"labels": [name]}),
        ("PUT", f"/repos/{REPO}/issues/5/labels;x", [name]),
    ):
        assert label_names.adds_ci(method, path, body), (method, path)


def test_other_shapes_of_labels_and_a_query_string_count() -> None:
    """Fail closed (Review 2 of #983 at 0b8802b): labels that are neither names nor label objects, and a `ci` in the
    query string of a write to an issue or label path."""
    path = f"/repos/{REPO}/issues/5/labels"
    for body in ({"labels": {"0": "ci"}}, {"labels": [["ci"]]}, {"labels": 7}, [["ci"]]):
        assert label_names.adds_ci("POST", path, body), body
    assert not label_names.adds_ci("POST", path, {"labels": None})
    # at any depth: the Issue Import API takes the labels inside `issue` (Review 1 of #983 at 42220d5)
    imported = f"/repos/{REPO}/import/issues"
    for name in SPELLINGS:
        assert label_names.adds_ci("POST", imported, {"issue": {"title": "t", "body": "b", "labels": [name]}})
        assert label_names.adds_ci("POST", imported, {"issues": [{"Label": name}]})
        assert label_names.adds_ci("POST", imported, {"x": [{"y": {"new_name": name}}]})
    text = json.dumps({"issue": {"title": "t", "body": "b", "labels": ["ci"]}})
    assert label_names.adds_ci_text("POST", imported, text)
    assert not label_names.adds_ci("POST", imported, {"issue": {"title": "ci", "labels": ["bug"]}, "comments": [1]})
    assert label_names.adds_ci("POST", path, None, "labels[]=ci")
    assert label_names.adds_ci("POST", path, None, "labels=bug,%20CI")
    assert label_names.adds_ci("POST", path, None, "labels=%2543%2549")  # escaped twice
    assert label_names.adds_ci("POST", path, None, "x=%" + "25" * label_names.DECODE_ROUNDS + "41")
    assert not label_names.adds_ci("POST", path, None, "labels=bug")
    assert not label_names.adds_ci("POST", f"/repos/{REPO}/pulls/5", None, "labels=ci")
    assert label_ci.web_facts({"url": f"https://api.github.com{path}?labels=ci", "method": "POST"}).requested
    # a label by its ID in the query string counts as in the body (Review 2 of #983 at 7438216)
    issue = f"/repos/{REPO}/issues/5"
    for query in (
        "labels[][id]=5",
        "labels[][node_id]=LA_x",
        "labels[0][id]=5",
        "Labels%5B%5D%5Bid%5D=5",
        "label_id=5",
    ):
        assert label_names.adds_ci_text("PATCH", issue, "", query), query
        assert label_names.adds_ci_text("PATCH", issue, '{"title":"x"}', query), query
    for query in ("labels[]=bug", "labels[0]=bug", "label=bug", "Labels=bug,x", "state=open"):
        assert not label_names.adds_ci_text("PATCH", issue, '{"title":"x"}', query), query
    assert label_ci.web_facts({"url": f"https://api.github.com{issue}?labels[][id]=5", "method": "PATCH"}).requested


@pytest.mark.parametrize("depth", [600, 1200, 5000, 100_000])  # 100000: deeper than `json.loads` parses
def test_a_body_nested_too_deep_counts_and_never_raises(depth: int) -> None:
    """Review 1 of #983 at af67556: a deep body must give an answer - counted as ci (fail closed) on a label or GraphQL
    path, and the hub refuses - instead of a `RecursionError` that leaves the operation unanswered."""
    lists = "[" * depth + "]" * depth
    objects = '{"a":' * depth + "1" + "}" * depth
    for url in (ISSUE_URL, GRAPHQL_URL):
        for body in (lists, objects):
            found = label_ci.web_facts({"url": url, "method": "PATCH" if url == ISSUE_URL else "POST", "body": body})
            assert found.requested, (url, depth)
    pulls = f"https://api.github.com/repos/{REPO}/pulls/5"
    assert not label_ci.web_facts({"url": pulls, "method": "PATCH", "body": lists}).requested
    nested: object = ["ci"]
    for _ in range(depth):
        nested = [nested]
    assert label_names.adds_ci("PATCH", f"/repos/{REPO}/issues/5", {"labels": ["bug"], "x": nested})
    assert label_names.adds_ci("POST", "/graphql", {"query": "mutation", "x": nested})


def test_a_body_within_the_depth_is_walked() -> None:
    """Up to `MAX_DEPTH` the body is judged as it is: a deep body without labels passes, a deep `ci` counts."""
    plain: object = {"a": 1}  # MAX_DEPTH objects nested: the deepest at depth MAX_DEPTH - 1
    for _ in range(label_names.MAX_DEPTH - 1):
        plain = {"a": plain}
    named: object = {"labels": ["ci"]}  # the list at depth MAX_DEPTH - 1
    for _ in range(label_names.MAX_DEPTH - 2):
        named = {"a": named}
    assert not label_names.too_deep(plain)
    assert not label_names.too_deep(named)
    assert not label_names.adds_ci("PATCH", f"/repos/{REPO}/issues/5", plain)
    assert label_names.adds_ci("PATCH", f"/repos/{REPO}/issues/5", named)
    assert label_names.too_deep({"a": plain})
    assert label_names.too_deep([[{"b": [plain]}]])


def test_a_path_escaped_deeper_than_the_rounds_counts_as_a_label_path() -> None:
    deep = "/repos/o/r/%" + "25" * label_names.DECODE_ROUNDS + "41/5"  # needs one decode more than the rounds
    found, escaped = label_names.readings(deep)
    assert escaped
    assert len(found) == label_names.DECODE_ROUNDS + 1
    assert label_names.adds_ci("PATCH", deep, {"labels": ["ci"]})
    assert not label_names.adds_ci("PATCH", deep, {"labels": ["bug"]})
    assert label_names.readings("/repos/o/r/%zz") == (["/repos/o/r/%zz"], False)


def test_other_labels_removals_and_reads_are_not_named() -> None:
    passing: list[tuple[str, str, object]] = [
        ("POST", f"/repos/{REPO}/issues", {"title": "T", "labels": list(OTHERS)}),
        ("POST", f"/repos/{REPO}/issues", {"title": "ci"}),
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": ["bug"], "title": "ci"}),
        ("PATCH", f"/repos/{REPO}/issues/5", {"labels": []}),
        ("DELETE", f"/repos/{REPO}/issues/5/labels/ci", None),
        ("DELETE", f"/repos/{REPO}/issues/5/labels", None),
        ("POST", f"/repos/{REPO}/issues/5/comments", {"body": "labels: ci"}),
        ("PATCH", f"/repos/{REPO}/labels/ci", {"new_name": "light"}),
        ("PATCH", f"/repos/{REPO}/pulls/5", {"title": "ci", "labels": ["ci"]}),  # no issue, label or repository path
        ("POST", f"/repos/{REPO}/statuses/{HEAD}", {"context": "ci"}),
        ("GET", f"/repos/{REPO}/issues/5", None),
        ("POST", "/graphql", {"query": "query { repository { labels { nodes { name } } } }"}),
        (
            "POST",
            "/graphql",
            {"query": "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { a } }"},
        ),
        ("POST", "/graphql", {"query": pull_update.TO_DRAFT}),
    ]
    for method, path, body in passing:
        assert not label_names.adds_ci(method, path, body), (method, path, body)


def test_every_graphql_mutation_that_names_a_label_is_named() -> None:
    for query in (
        "mutation($id: ID!, $l: [ID!]!) { addLabelsToLabelable(input: {labelableId: $id, labelIds: $l}) { x } }",
        'mutation { createIssue(input: {repositoryId: "R", title: "T", labelIds: ["L"]}) { issue { id } } }',
        'mutation { updatePullRequest(input: {pullRequestId: "P", labelIds: ["L"]}) { clientMutationId } }',
        'mutation { createLabel(input: {repositoryId: "R", name: "ci", color: "fff"}) { label { id } } }',
    ):
        for path in ("/graphql", "/api/graphql"):
            assert label_names.adds_ci("POST", path, {"query": query, "variables": {}})
    assert label_names.adds_ci("POST", "/graphql", ["mutation", "addLabelsToLabelable"])
    # the label IDs in the variables, as such a mutation is usually written, and a batch of operations
    for name, kind in (("updateIssue", "UpdateIssueInput"), ("updatePullRequest", "UpdatePullRequestInput")):
        query = f"mutation M($i:{kind}!){{{name}(input:$i){{clientMutationId}}}}"
        body = {"query": query, "variables": {"i": {"id": "x", "labelIds": ["L"]}}}
        assert label_names.adds_ci("POST", "/graphql", body), name
        assert label_names.adds_ci("POST", "/graphql", [body]), name
    # the keyword after a newline, a tab, a comment line or another operation (Review 2 of #983 at 0b8802b)
    add = 'addLabelsToLabelable(input:{labelableId:"x",labelIds:["y"]}){clientMutationId}'
    for query in (
        f"\nmutation {{ {add} }}",
        f"\tmutation M{{ {add} }}",
        f"\r\nmutation{{ {add} }}",
        f"#c\nmutation{{ {add} }}",
        f"query Q{{viewer{{login}}}}\nmutation M{{ {add} }}",
    ):
        assert label_names.adds_ci("POST", "/graphql", {"query": query}), repr(query)
        assert label_names.adds_ci_text("POST", "/graphql", json.dumps({"query": query})), repr(query)
    numbers = {"query": "mutation M($n:Int){x(n:$n){y}}", "variables": {"n": 1, "f": None, "b": True}}
    assert not label_names.adds_ci("POST", "/graphql", numbers)
    created = {"query": "mutation C($i:CreateIssueInput!){createIssue(input:$i){issue{id}}}", "variables": {"i": {}}}
    assert not label_names.adds_ci("POST", "/graphql", created)
    created["variables"] = {"i": {"repositoryId": "R", "title": "T", "labelIds": ["L"]}}
    assert label_names.adds_ci("POST", "/graphql", created)
    # an issue template assigns its labels (Review 1 of #983 at 506991c)
    template = 'mutation{createIssue(input:{repositoryId:"R",title:"t",issueTemplate:"x"}){issue{id}}}'
    assert label_names.adds_ci("POST", "/graphql", {"query": template})
    created["variables"] = {"i": {"repositoryId": "R", "title": "T", "issueTemplate": "x"}}
    assert label_names.adds_ci("POST", "/graphql", created)
    sent = {"url": GRAPHQL_URL, "method": "POST", "body": json.dumps({"query": template})}
    assert label_ci.web_facts(sent).requested


def test_a_graphql_mutation_in_the_query_string_or_in_a_json_text_is_named() -> None:
    """Review 2 of #983 at 89feab4: the operation in the query string, and variables as a JSON text with an escaped
    key, also inside a JSON text inside a JSON text; what cannot be read to the end counts."""
    add = 'mutation{addLabelsToLabelable(input:{labelableId:"x",labelIds:["y"]}){clientMutationId}}'
    for body in ("{}", ""):
        assert label_names.adds_ci_text("POST", "/graphql", body, "query=" + quote(add))
        assert label_names.adds_ci_text("POST", "/graphql", body, "x=1;query=" + quote(quote(add)))
        url = f"https://api.github.com/graphql?query={quote(add)}"
        assert label_ci.web_facts({"url": url, "method": "POST", "body": body}).requested
    escaped = json.dumps({"i": {"\\u006cabelIds": ["L"]}}).replace("\\\\u006c", "\\u006c")
    assert "label" not in escaped
    mutation = "mutation M($i:UpdateIssueInput!){updateIssue(input:$i){clientMutationId}}"
    assert label_names.adds_ci("POST", "/graphql", {"query": mutation, "variables": escaped})
    assert label_names.adds_ci("POST", "/graphql", {"query": mutation, "v": json.dumps({"w": escaped})})
    assert label_names.adds_ci("POST", "/graphql", {"query": mutation}, "variables=" + quote(escaped))
    assert label_names.adds_ci("POST", "/graphql", {"query": "mutation"}, "variables=" + quote(json.dumps(escaped)))
    # a JSON text nested deeper than the rounds, a key twice, escapes left in the query string: counted
    deep = "x"
    for _ in range(label_names.JSON_ROUNDS):
        deep = json.dumps([deep])
    assert label_names.graphql_texts({"q": deep}, "") is None
    assert label_names.graphql_texts({"q": json.dumps([deep])[1:-1]}, "") is None
    within = "x"
    for _ in range(label_names.JSON_ROUNDS - 1):
        within = json.dumps([within])
    assert label_names.graphql_texts({"q": within}, "") is not None
    assert label_names.graphql_texts({"q": '{"a":1,"a":2}'}, "") is None
    assert label_names.graphql_texts({"q": "[" * 100 + "]" * 100}, "") is None
    assert label_names.graphql_texts({"q": "[" * 100_000 + "]" * 100_000}, "") is None
    assert label_names.graphql_texts(None, "q=%" + "25" * label_names.DECODE_ROUNDS + "41") is None
    assert label_names.adds_ci("POST", "/graphql", {"q": '{"a":1,"a":2}'})
    # JSON with an integer too long for Python counts, it hides the escaped key (Review 1 of #983 at d11ad00)
    hidden = escaped[:-1] + ',"n":' + "9" * 5000 + "}"
    assert label_names.graphql_texts({"v": hidden}, "") is None
    assert label_names.adds_ci("POST", "/graphql", {"query": mutation, "variables": hidden})
    assert label_names.adds_ci_text("POST", "/graphql", json.dumps({"query": mutation, "variables": hidden}))
    assert label_names.graphql_texts({"v": "not json {"}, "") is not None
    # a GraphQL query or a mutation without a label passes, also with JSON variables and a query string
    assert not label_names.adds_ci_text("POST", "/graphql", json.dumps({"query": "query{viewer{login}}"}), "a=label")
    reaction = {"query": 'mutation{addReaction(input:{subjectId:"x",content:HOORAY}){clientMutationId}}'}
    assert not label_names.adds_ci("POST", "/graphql", {**reaction, "variables": json.dumps({"n": [1, "x"]})}, "a=1;b")


def test_a_query_string_is_split_on_semicolons_and_a_key_twice_is_unreadable() -> None:
    path = f"/repos/{REPO}/issues/5"
    assert label_names.adds_ci("POST", path, None, "a=1;labels[]=ci")
    assert label_names.params("a=1;b=2&c") == [("a", "1"), ("b", "2"), ("c", "")]
    assert label_names.adds_ci_text("PATCH", path, '{"labels":["ci"],"labels":["x"]}')
    assert label_names.adds_ci_text("PATCH", path, '{"issue":{"labels":["x"],"labels":["y"]}}')
    assert not label_names.adds_ci_text("PATCH", path, '{"labels":["x"],"title":"labels"}')
    with pytest.raises(label_names.DuplicateKeyError):
        label_names.load('{"a":{"b":1,"b":1}}')
    assert label_names.load('{"a":{"b":1}}') == {"a": {"b": 1}}


def test_a_text_body_is_judged_as_json_or_counts_on_every_label_write() -> None:
    path = f"/repos/{REPO}/issues/5"
    assert label_names.adds_ci_text("PATCH", path, json.dumps({"labels": [" Ci "]}))
    assert not label_names.adds_ci_text("PATCH", path, json.dumps({"labels": ["bug"]}))
    # a body that is no JSON counts as naming ci on every label-write path (fail closed)
    for method, target in (
        ("PATCH", path),
        ("POST", path),
        ("POST", f"/repos/{REPO}/issues"),
        ("PUT", f"{path}/labels"),
        ("PATCH", f"/repos/{REPO}/labels/light"),
        ("POST", "/graphql"),
        ("POST", f"{path}/comments"),  # an issue path: no JSON counts there too (GitHub takes JSON only)
    ):
        assert label_names.adds_ci_text(method, target, "labels=cicd"), (method, target)
    assert not label_names.adds_ci_text("POST", f"/repos/{REPO}/pulls/5/reviews", "labels=CI")
    assert not label_names.adds_ci_text("DELETE", f"{path}/labels/ci", "x")
    assert not label_names.adds_ci_text("PATCH", path, "")


# --- the pre-checks against a mocked GitHub -------------------------------------------------------------------------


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


async def facts_of(env: Env, op_type: str, params: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = (await checked(env, op_type, params))["label_ci"]
    return found


def unknown(**changes: Any) -> dict[str, Any]:
    return {"requested": True, "present": None, "review1": None, "person": False, **changes}


def test_every_type_that_sets_labels_names_its_facts() -> None:
    contracts = json.loads((ROOT / "contracts/ops/objects.json").read_text("utf-8"))["$defs"]
    setting = {
        f"github.{name[len('params_github_') :]}"
        for name, schema in contracts.items()
        if name.startswith("params_github_")
        and "labels" in schema.get("properties", {})
        and name != "params_github_list_issues"
    }
    assert setting == set(LABEL_TYPES) == set(label_ci.LABEL_TYPES)
    assert (*label_ci.LABEL_TYPES, "web.request") == label_ci.HUB_TYPES
    for op_type in label_ci.LABEL_TYPES:
        assert PRECHECKS[op_type].__wrapped__ in (text_gate.checked, text_gate.issue_checked)  # type: ignore[attr-defined]


@pytest.mark.parametrize("name", SPELLINGS)
def test_ci_on_a_pull_request_without_a_review_1_is_named_for_the_hub(store_dsn: str, name: str) -> None:
    """The pre-check refuses nothing (KONZEPT E-76): it names the facts, and the hub refuses on them."""
    github = GitHub()

    async def body(env: Env) -> None:
        found = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["bug", name]})
        assert found == {"requested": True, "present": False, "review1": False, "person": False}
        assert f"GET /repos/{REPO}/issues/1/comments" in github.seen
        assert github.writes == []

    with_github(store_dsn, github, body)


def test_the_incident_of_980_is_named_for_the_hub(store_dsn: str) -> None:
    """DFXswiss/agent#980, 2026-12-11T17:57:53Z: `dfx-agent[bot]` added the label `CI` while Review 1 of the head had
    found two defects. The facts say so, and the hub refuses on them (`hub/operations/test_labels.py`)."""
    github = GitHub()
    github.comments = [review(defects=2, kind="Bot", login="dfx-agent[bot]", association="CONTRIBUTOR")]

    async def body(env: Env) -> None:
        found = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["CI"]})
        assert found == {"requested": True, "present": False, "review1": False, "person": False}
        async with _client(env) as client:
            read = await label_ci.read_facts(client, REPO, 1, "github.update_pull_request")
        assert read == label_ci.Facts(requested=True, present=False, review1=False)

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
def test_ci_after_a_clean_review_1_of_the_current_head_is_named(store_dsn: str, name: str) -> None:
    github = GitHub()
    github.comments = [{"id": 1, "body": "hi", "user": {"login": "x", "type": "User"}}, review()]

    async def body(env: Env) -> None:
        found = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["bug", name]})
        assert found == {"requested": True, "present": False, "review1": True, "person": False}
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
        {**review(), "user": {"type": "User"}},  # a poster without a login
    ],
)
def test_no_clean_review_1_of_the_current_head_is_named_as_none(store_dsn: str, comment: dict[str, Any]) -> None:
    github = GitHub()
    github.permissions["reader"] = "read"
    github.comments = [comment]

    async def body(env: Env) -> None:
        found = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})
        assert found["review1"] is False

    with_github(store_dsn, github, body)


def test_the_platform_app_s_clean_review_1_counts_without_a_permission_read(store_dsn: str) -> None:
    github = GitHub()
    github.comments = [review(kind="Bot", login="dfx-agent[bot]", association="CONTRIBUTOR")]

    async def body(env: Env) -> None:
        assert (await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]}))["review1"] is True
        assert not any("/collaborators/" in line for line in github.seen)

    with_github(store_dsn, github, body)


def test_keeping_a_ci_a_person_set_and_removing_ci_are_named(store_dsn: str) -> None:
    github = GitHub()
    github.labels = ["bug", "CI"]

    async def body(env: Env) -> None:
        kept = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["bug", "ci"]})
        assert kept == {"requested": True, "present": True, "review1": None, "person": False}
        assert f"GET /repos/{REPO}/issues/1/comments" not in github.seen  # nothing more to read
        removed = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["bug"]})
        assert removed == {"requested": False, "present": None, "review1": None, "person": False}
        title = await facts_of(env, "github.update_pull_request", {"number": 1, "title": "T"})
        assert title["requested"] is False

    with_github(store_dsn, github, body)


def test_other_labels_need_no_read(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        found = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": list(OTHERS)})
        assert found["requested"] is False
        assert github.seen == ["GET /user", f"GET /repos/{REPO}"]

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("failing", "expected"),
    [
        (PULL, unknown()),
        (f"/repos/{REPO}/issues/1/comments", unknown(present=False)),
        # a permission that does not read counts as none (`automerge.may_write`): no Review 1
        (f"/repos/{REPO}/collaborators/octo-user/permission", unknown(present=False, review1=False)),
    ],
)
def test_a_fact_that_cannot_be_read_stays_unknown(store_dsn: str, failing: str, expected: dict[str, Any]) -> None:
    github = GitHub()
    github.comments = [review()]
    github.failing.add(failing)

    async def body(env: Env) -> None:
        assert await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]}) == expected
        assert github.writes == []

    with_github(store_dsn, github, body)


def test_a_pull_request_github_does_not_know_leaves_the_facts_unknown(store_dsn: str) -> None:
    """`text_gate.labelled` on a pull request GitHub answers `404` (`text_gate._pull_of` answers None): the facts stay
    unknown, nothing more is read and nothing is written; the hub refuses on them (ADR-983)."""

    class Unknown(GitHub):
        def read(self, path: str) -> httpx.Response | None:
            return None if path == PULL else super().read(path)

    github = Unknown()

    async def body(env: Env) -> None:
        assert await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]}) == unknown()
        assert github.seen.count(f"GET {PULL}") == 1
        assert f"GET /repos/{REPO}/issues/1/comments" not in github.seen
        assert github.writes == []

    with_github(store_dsn, github, body)


def test_a_pull_request_without_a_head_or_an_answer_without_an_object_is_unknown(store_dsn: str) -> None:
    github = GitHub()
    github.head = "not a sha"

    async def body(env: Env) -> None:
        found = await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]})
        assert found == unknown(present=False)

    with_github(store_dsn, github, body)

    class Listing(GitHub):
        def read(self, path: str) -> httpx.Response | None:
            return httpx.Response(200, json=[]) if path == PULL else super().read(path)

    async def listing(env: Env) -> None:
        assert await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]}) == unknown()

    with_github(store_dsn, Listing(), listing)


def test_an_identity_that_cannot_open_leaves_the_facts_unknown(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        with patch.object(label_ci, "read_facts", side_effect=GitHubError("unreachable")):
            assert await facts_of(env, "github.update_pull_request", {"number": 1, "labels": ["ci"]}) == unknown()

    with_github(store_dsn, github, body)


def test_an_issue_and_a_new_issue_are_named(store_dsn: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        for name in SPELLINGS:
            assert await facts_of(env, "github.update_issue", {"number": 2, "labels": [name]}) == {
                "requested": True,
                "present": False,
                "review1": False,
                "person": False,
            }
            assert await facts_of(env, "github.create_issue", {"title": "T", "labels": [name]}) == {
                "requested": True,
                "present": False,
                "review1": False,
                "person": False,
            }
        github.issue_labels = ["ci"]
        kept = await facts_of(env, "github.update_issue", {"number": 2, "labels": ["CI", "bug"]})
        assert kept == {"requested": True, "present": True, "review1": None, "person": False}
        assert (await facts_of(env, "github.update_issue", {"number": 2, "labels": []}))["requested"] is False
        assert (await facts_of(env, "github.create_issue", {"title": "T", "labels": ["bug"]}))["requested"] is False

    with_github(store_dsn, github, body)


def test_the_runner_refuses_nothing_itself(store_dsn: str) -> None:
    """KONZEPT E-76, E-78: the executors carry out what the hub accepted - the label `ci` too - and the formal checks
    and `web.request` have no rule of the label."""
    github = GitHub()

    async def body(env: Env) -> None:
        params = {"repo": REPO, "number": 1, "labels": ["bug", "ci"]}
        # an identity that may label (the pre-check's fact) writes them itself; else the company App (`labeller`)
        result = await execute(env, "github.update_pull_request", params, data={labeller.MAY_LABEL: True})
        assert result["labels"] == ["bug", "ci"]
        assert github.writes == [("PATCH", f"/repos/{REPO}/issues/1", {"labels": ["bug", "ci"]})]

    with_github(store_dsn, github, body)
    assert "github.create_issue" not in checks.BETWEEN
    web.check({"item": "i", "url": ISSUE_URL, "method": "PATCH", "body": '{"labels":["CI"]}'})


# --- the registration, the older guest and the pipeline ---------------------------------------------------------


def test_an_older_guest_reads_label_forbidden_as_params_invalid() -> None:
    answer = {"operation_id": "o", "status": "rejected", "error": {"code": "label_forbidden", "message": "m"}}
    assert guest_features.without_label_codes(answer)["error"] == {"code": "params_invalid", "message": "m"}
    assert guest_features.without_label_codes({"status": "ok"}) == {"status": "ok"}
    assert guest_features.code_for("label_forbidden", forks=True, moves=True, labels=False) == "params_invalid"
    assert guest_features.code_for("label_forbidden", forks=True, moves=True) == "label_forbidden"
    assert guest_features.label_code(None) is None
    assert guest_features.LABELS.name == "ADR-983"


def test_the_operation_answer_of_an_older_guest_names_params_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """`answer_for`: a guest without the change `ADR-983` gets `params_invalid` for the hub's `label_forbidden`, one
    with every change gets the code as it is."""
    everything = [path.stem for path in (ROOT / "src/agent_guest/contract_changes").glob("*.json")]
    changes: dict[str, list[str]] = {"vm-old": [name for name in everything if name != "ADR-983"], "vm-new": everything}

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        return vm_id is None or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    refused = {"operation_id": "o", "status": "rejected", "error": {"code": "label_forbidden"}}
    nothing: Any = None
    assert asyncio.run(guest_features.answer_for(nothing, "vm-old", refused))["error"] == {"code": "params_invalid"}
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", refused)) == refused


def test_through_the_pipeline_the_hub_refuses_ci_without_review_1(store_dsn: str, github: Double) -> None:
    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 2}}
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "label_forbidden"})
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": ["CI"]})
        assert (op.state, op.error_code) == ("rejected", "label_forbidden")
        (registration,) = kit.hub.requests
        assert registration["local_check"] == "passed"  # the runner refuses nothing itself
        assert registration["label_ci"] == {"requested": True, "present": False, "review1": False}
        assert not any(line.startswith("PATCH") for line in github.paths())

    pipeline_run(store_dsn, github, body)


def test_through_the_pipeline_ci_after_a_clean_review_1_reaches_the_double(store_dsn: str, github: Double) -> None:
    """The allowed path against the GitHub double: a defect-free Review 1 of the pull request's head by a collaborator
    with write access (`GET …/collaborators/{login}/permission` of the double) is named, and the hub accepts."""

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": 2}}
        world = github.double.world
        with world.lock:
            repo = world.repo("octo-org", "hello")
            assert repo is not None
            head = repo.head_of(repo.pulls[1])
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


def test_the_double_answers_the_permission_of_an_account(github: Double) -> None:
    """`GET /repos/{r}/collaborators/{login}/permission` of the GitHub double: the owner `admin`, a user of the
    installation with `contents: write` `write`, a read-only account `read`, any other account `none`, an unknown login
    `404`."""
    world = github.double.world
    with world.lock:
        world.users["octo-org"] = User("octo-org", 900, None, None)
        world.users["reader"] = User("reader", 901, None, None, readonly=[REPO])
        world.users["outsider"] = User("outsider", 902, None, None)
    answers = {}
    for login in ("octo-org", "octo-user", "reader", "outsider", "nobody"):
        found = httpx.get(
            f"{github.url}/repos/{REPO}/collaborators/{login}/permission", headers={"Authorization": f"Bearer {TOKEN}"}
        )
        answers[login] = found.json().get("permission") if found.status_code == 200 else found.status_code
    assert answers == {"octo-org": "admin", "octo-user": "write", "reader": "read", "outsider": "none", "nobody": 404}


@pytest.mark.parametrize(
    ("params", "requested"),
    [
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":["CI"]}'}, True),
        ({"url": GRAPHQL_URL, "method": "POST", "body": "mutation { addLabelsToLabelable }"}, True),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":["bug"]}'}, False),
        ({"url": ISSUE_URL}, False),
        ({"url": "not a url"}, False),
        ({"url": f"{BY_ID}/labels", "method": "POST", "body": '["ci"]'}, True),
        ({"url": BY_ID, "method": "PATCH", "body": '{"labels":["ci"]}'}, True),
        ({"url": f"{ISSUE_URL}/x/../labels", "method": "POST", "body": '["ci"]'}, True),
        ({"url": GRAPHQL_URL, "method": "POST", "body": json.dumps(VARIABLES_MUTATION)}, True),
        ({"url": f"{ISSUE_URL}/labels", "method": "PUT", "body": '"CI"'}, True),
        ({"url": f"{ISSUE_URL}/labels", "method": "PUT", "body": '"bug"'}, False),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":[{"id":123}]}'}, True),
        ({"url": ISSUE_URL, "method": "POST", "body": '{"labels":["ci"]}'}, True),
        ({"url": f"{ISSUE_URL}abc", "method": "PATCH", "body": '{"labels":["ci"]}'}, True),
        ({"url": ISSUE_URL, "method": "PATCH", "body": "labels=ci"}, True),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":[{"name":"bug"}]}'}, False),
        ({"url": "https://api.github.com/repos/o/r/%69ssues/5?x=1", "method": "PATCH", "body": '["CI"]'}, True),
        (
            {"url": "https://api.github.com/repos/o/r/%69ssues/5?x=1", "method": "PATCH", "body": '{"labels":["CI"]}'},
            True,
        ),
    ],
)
def test_the_facts_of_a_web_request(params: dict[str, Any], requested: bool) -> None:
    assert label_ci.web_facts(params) == label_ci.Facts(requested=requested, present=None, review1=False)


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


def test_the_hub_takes_the_facts_only_from_limits_api_2() -> None:
    assert label_ci.hub_takes_facts({"limits": {"api": 2}})
    assert label_ci.hub_takes_facts({"limits": {"api": 3}})
    for desired in (None, {}, {"limits": {"api": 1}}, {"limits": {"api": True}}, {"limits": 2}):
        assert not label_ci.hub_takes_facts(desired)


# --- a label that names who waits for whom (#3317) ----------------------------------------------------------------

API = "https://api.github.com"
GRAPHQL_REPO = f"{API}/repos/octo-org/graphql-client"
WAIT_SPELLINGS = ("waits-for:owner-login", "Waits-For:dev-one", " waits-for:dev-one ", "waits-for:")


@pytest.mark.parametrize("name", WAIT_SPELLINGS)
def test_a_label_that_names_a_person_is_named_for_the_hub(store_dsn: str, name: str) -> None:
    github = GitHub()

    async def body(env: Env) -> None:
        for op_type, params in (
            ("github.update_pull_request", {"number": 1, "labels": ["bug", name]}),
            ("github.update_issue", {"number": 2, "labels": [name]}),
            ("github.create_issue", {"title": "T", "labels": [name]}),
        ):
            assert (await facts_of(env, op_type, params))["person"] is True, op_type

    with_github(store_dsn, github, body)


@pytest.mark.parametrize(
    ("params", "person"),
    [
        ({"url": f"{ISSUE_URL}/labels", "method": "POST", "body": '["waits-for:dev-one"]'}, True),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":["\\u0077aits-for:dev-one"]}'}, True),
        (
            {"url": GRAPHQL_URL, "method": "POST", "body": '{"query":"mutation{createLabel(name:\\"Waits-for:a\\")}"}'},
            True,
        ),
        (
            {
                "url": GRAPHQL_URL,
                "method": "POST",
                "body": '{"query":"mutation($n:ID!){updateLabel(name:$n){id}}","variables":{"n":"waits-for:a"}}',
            },
            True,
        ),
        ({"url": f"{ISSUE_URL}/labels?labels[]=waits-for%3Aa", "method": "POST"}, True),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"issue":{"labels":[{"name":"waits-for:a"}]}}'}, True),
        # a text or a search that mentions such a label sends none
        (
            {"url": GRAPHQL_URL, "method": "POST", "body": '{"query":"{search(query:\\"label:waits-for:a\\"){id}}"}'},
            False,
        ),
        (
            {
                "url": GRAPHQL_URL,
                "method": "POST",
                "body": '{"query":"mutation{addComment(input:{body:\\"label waits-for:a is gone\\"}){id}}"}',
            },
            False,
        ),
        ({"url": f"{ISSUE_URL}/comments", "method": "POST", "body": '{"body":"waits-for:dev-one is gone"}'}, False),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"title":"waits-for: ends","labels":["bug"]}'}, False),
        ({"url": f"{ISSUE_URL}/labels", "method": "POST", "body": "labels[]=waits-for%3Adev-one"}, True),
        ({"url": f"{ISSUE_URL}/labels", "method": "POST", "body": "labels[]=bug%3Adev-one"}, False),
        ({"url": ISSUE_URL, "method": "PATCH", "body": '{"labels":["bug"]}'}, False),
        ({"url": f"{ISSUE_URL}/labels/waits-for%3Adev-one", "method": "GET"}, False),
        ({"url": "https://example.com/x", "method": "POST", "body": "waits-for:dev-one"}, False),
        # a repository whose name holds the word GraphQL is written by REST
        ({"url": f"{GRAPHQL_REPO}/issues/5/labels", "method": "POST", "body": '["waits-for:dev-one"]'}, True),
        ({"url": f"{GRAPHQL_REPO}/issues/5", "method": "PATCH", "body": '{"labels":["waits-for:dev-one"]}'}, True),
        ({"url": f"{GRAPHQL_REPO}/issues/5/labels", "method": "POST", "body": '["bug"]'}, False),
        ({"url": f"{GRAPHQL_REPO}/issues/5/comments", "method": "POST", "body": '{"body":"waits-for:a"}'}, False),
        # a repository whose name holds the words of a label route is no label route by itself
        ({"url": f"{GRAPHQL_REPO}-issues/releases", "method": "POST", "body": '{"name":"waits-for:dev-one"}'}, False),
        ({"url": f"{GRAPHQL_REPO}-issues", "method": "PATCH", "body": '{"name":"waits-for:dev-one"}'}, False),
        ({"url": f"{API}/repos/octo-org/labels/releases", "method": "POST", "body": '{"name":"waits-for:a"}'}, False),
        ({"url": f"{GRAPHQL_REPO}-issues/labels", "method": "POST", "body": '{"name":"waits-for:dev-one"}'}, True),
        ({"url": f"{API}/%72epos/o/./issues//tags", "method": "POST", "body": '{"name":"waits-for:a"}'}, False),
        (
            {
                "url": f"{GRAPHQL_REPO}/actions/workflows/issues.yml/dispatches",
                "method": "POST",
                "body": '{"ref":"main","inputs":{"name":"waits-for:dev-one"}}',
            },
            False,
        ),
        ({"url": f"{GRAPHQL_REPO}/contents/labels/a.md", "method": "PUT", "body": '{"name":"waits-for:a"}'}, False),
        ({"url": f"{GRAPHQL_REPO}/issues", "method": "POST", "body": '{"labels":["waits-for:dev-one"]}'}, True),
        ({"url": f"{GRAPHQL_REPO}/labels/old", "method": "PATCH", "body": '{"new_name":"waits-for:dev-one"}'}, True),
        ({"url": f"{API}/repos/octo-org/x/../y/%69ssues//5/labels", "method": "PUT", "body": '["waits-for:a"]'}, True),
        # a comma belongs to the name of a label; only a query string or a form lists names by it
        ({"url": f"{GRAPHQL_REPO}/labels", "method": "POST", "body": '{"name":"docs, waits-for:a"}'}, False),
        ({"url": f"{ISSUE_URL}/labels", "method": "POST", "body": '["docs, waits-for:a"]'}, False),
        ({"url": f"{API}/repos/octo-org/x/labels", "method": "POST", "body": "name=docs, waits-for:a"}, False),
        ({"url": f"{ISSUE_URL}/labels", "method": "POST", "body": "labels=docs, waits-for:a"}, True),
        ({"url": f"{API}/repositories/7/issues/5/labels", "method": "POST", "body": '["waits-for:dev-one"]'}, True),
    ],
)
def test_a_web_request_that_writes_such_a_label_is_named(params: dict[str, Any], person: bool) -> None:
    assert label_ci.web_facts(params).person is person


@pytest.mark.parametrize(("api", "sent"), [(19, True), (18, False)])
def test_through_the_pipeline_the_label_of_3240_is_refused(
    store_dsn: str, github: Double, api: int, sent: bool
) -> None:
    """DFXswiss/agent#3240: the platform's account set `waits-for:owner-login` on the pull request. The registration
    names it to a hub that takes the fact, the hub refuses, nothing reaches GitHub and the session reads what to do."""

    async def body(kit: OKit) -> None:
        kit.pipeline.env.desired = {"limits": {"api": api}}
        sid = await kit.session()
        kit.hub.decisions.append({"state": "rejected", "error_code": "label_forbidden"})
        labels = ["ci", "waits-for:owner-login"]
        op = await kit.run(sid, "github.update_pull_request", {"repo": REPO, "number": 1, "labels": labels})
        assert (op.state, op.error_code) == ("rejected", "label_forbidden")
        (registration,) = kit.hub.requests
        assert registration["label_ci"].get("person") is (True if sent else None)
        assert not any(line.startswith("PATCH") for line in github.paths())

    pipeline_run(store_dsn, github, body)


def test_the_refusal_of_such_a_label_sends_the_session_back_to_work() -> None:
    assert "do the work" in label_ci.PERSON_REFUSED
    assert "agent.dfx.swiss" in label_ci.PERSON_REFUSED
    assert label_ci.PERSON_REFUSED.isascii()
