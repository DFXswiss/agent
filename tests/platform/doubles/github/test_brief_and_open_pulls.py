"""U-DBL-github (ADR-1052 sections 2 and 5): the brief read of one pull request (`query BriefPull`) and the CI
controller's list of the open pull requests of a repository (`query CiOpenPulls`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.ci import github as ci_github
from agent_runner.github import pullquery

from .test_server import OTHER, issue_seed


def ask(gh: Any, query: str, variables: dict[str, object], token: str | None = None) -> Any:
    kwargs = {} if token is None else {"token": token}
    response = gh.api("POST", "/graphql", {"query": query, "variables": variables}, **kwargs)
    assert response.status == 200, response.body
    return response.json()


def open_pulls(gh: Any, after: object = None, token: str | None = None, name: str = "hello") -> Any:
    return ask(gh, ci_github.OPEN_PULLS_QUERY, {"owner": "octo-org", "name": name, "after": after}, token)


def test_the_open_pull_requests_are_answered_newest_first_by_the_cursor(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(issue_seed(seed))
    found = open_pulls(gh)["data"]["repository"]
    assert isinstance(found["databaseId"], int)
    assert found["pullRequests"]["pageInfo"] == {"hasNextPage": False, "endCursor": None}
    node = found["pullRequests"]["nodes"][0]
    assert node["number"] == 4
    assert node["fullDatabaseId"].isdigit()  # GraphQL's BigInt, a decimal text
    assert set(node) == {
        "number",
        "fullDatabaseId",
        "title",
        "isDraft",
        "createdAt",
        "headRefName",
        "headRefOid",
        "baseRefName",
        "headRepository",
        "labels",
    }
    assert node["labels"]["pageInfo"] == {"hasNextPage": False}
    assert open_pulls(gh, after="100")["data"]["repository"]["pullRequests"]["nodes"] == []
    assert gh.state()["ok"] is True


def test_the_open_pull_requests_of_a_repository_the_token_does_not_reach_are_not_found(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(issue_seed(seed))
    for name, token in (("missing", None), ("hidden", None), ("hello", OTHER)):
        answer = open_pulls(gh, token=token, name=name)
        assert answer["data"] == {"repository": None}
        assert answer["errors"][0]["type"] == "NOT_FOUND"
    assert gh.state()["ok"] is True


def test_an_open_pulls_query_of_another_form_is_a_failure(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(issue_seed(seed))
    malformed: list[dict[str, object]] = [{"owner": "octo-org"}, {"owner": "octo-org", "name": "hello", "after": 100}]
    for variables in malformed:
        answer = ask(gh, ci_github.OPEN_PULLS_QUERY, variables)
        assert answer["errors"][0]["type"] == "UNSUPPORTED"
    assert gh.state()["failures"] == ["POST /graphql: malformed open pulls query"] * 2


def test_the_brief_query_of_a_repository_the_token_does_not_reach_is_not_found(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(issue_seed(seed))
    for name, token in (("missing", None), ("hidden", None), ("hello", OTHER)):
        answer = ask(gh, pullquery.QUERY, {"owner": "octo-org", "name": name, "number": 4}, token)
        assert answer["data"] == {"repository": None}
        assert answer["errors"][0]["type"] == "NOT_FOUND"
    assert ask(gh, pullquery.QUERY, {"owner": "octo-org", "name": "hello", "number": 4})["data"]["repository"]
    assert gh.state()["ok"] is True


def test_a_brief_query_of_another_form_is_a_failure(start_github: Callable[..., Any], seed: Callable[[], Any]) -> None:
    gh = start_github(issue_seed(seed))
    malformed: list[tuple[dict[str, object], str]] = [
        ({"owner": "octo-org", "name": "hello"}, pullquery.QUERY),
        ({"owner": "octo-org", "name": "hello", "number": True}, pullquery.QUERY),
        ({"owner": "octo-org", "name": "hello", "number": 4}, pullquery.QUERY.replace("mergeStateStatus ", "")),
    ]
    for variables, query in malformed:
        assert ask(gh, query, variables)["errors"][0]["type"] == "UNSUPPORTED"
    assert gh.state()["failures"] == ["POST /graphql: malformed brief query"] * 3
