"""U-DBL-github (ADR-809 section 3): the background rounds' GraphQL query of many pull requests of one repository
(`query BackgroundPulls`) and GraphQL's own rate-limit budget."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.github import pullbatch

from .test_server import OTHER, issue_seed


def ask(gh: Any, owner: str, name: str, *numbers: object, token: str | None = None) -> Any:
    variables: dict[str, object] = {"owner": owner, "name": name}
    variables |= {f"n{index}": number for index, number in enumerate(numbers)}
    kwargs = {} if token is None else {"token": token}
    response = gh.api("POST", "/graphql", {"query": pullbatch.query(len(numbers)), "variables": variables}, **kwargs)
    assert response.status == 200, response.body
    assert response.headers["x-ratelimit-resource"] == "graphql"
    return response.json()


def test_a_query_answers_each_pull_request_and_an_error_for_each_missing_one(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(issue_seed(seed))
    answer = ask(gh, "octo-org", "hello", 4, 999)
    found = answer["data"]["repository"]
    assert found["p1"] is None
    assert answer["errors"] == [
        {
            "type": "NOT_FOUND",
            "path": ["repository", "p1"],
            "message": "Could not resolve to a PullRequest with the number of 999.",
        }
    ]
    pull = found["p0"]
    assert (pull["number"], pull["state"], pull["merged"], pull["mergeable"]) == (4, "OPEN", False, "UNKNOWN")
    assert ask(gh, "octo-org", "hello", 4)["data"]["repository"]["p0"]["mergeable"] in ("MERGEABLE", "CONFLICTING")
    assert gh.state()["ok"] is True


def test_a_repository_the_token_does_not_reach_is_not_found(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(issue_seed(seed))
    for owner, name, token in (
        ("octo-org", "missing", None),
        ("octo-org", "hidden", None),
        ("octo-org", "hello", OTHER),
    ):
        answer = ask(gh, owner, name, 1, token=token)
        assert answer["data"] == {"repository": None}
        assert answer["errors"][0]["type"] == "NOT_FOUND"
    assert gh.state()["ok"] is True


def test_a_background_query_of_another_form_is_a_failure(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(issue_seed(seed))
    for variables, query in (
        ({"owner": "octo-org"}, pullbatch.query(1)),
        ({"owner": "octo-org", "name": "hello"}, f"query {pullbatch.NAME}($owner: String!) {{ x }}"),
        ({"owner": "octo-org", "name": "hello", "n0": 4}, pullbatch.query(1).replace("mergeable ", "")),
    ):
        answer = gh.api("POST", "/graphql", {"query": query, "variables": variables})
        assert answer.json()["errors"][0]["type"] == "UNSUPPORTED"
    assert gh.state()["failures"] == ["POST /graphql: malformed background query"] * 3
