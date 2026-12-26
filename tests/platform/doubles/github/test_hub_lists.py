"""The GitHub double answers the hub reader's queries of the lists of test runs and response times (ADR-2784): the blob
IDs of the asked files on the first page of ``query Reconcile`` and their content in ``query Lists``."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_hub.pulls.graphql import lists_query, reconcile_query


def ask(gh: Any, query: str, **variables: Any) -> dict[str, Any]:
    body = {"query": query, "variables": {"owner": "octo-org", "name": "hello", **variables}}
    answer = gh.api("POST", "/graphql", body)
    assert answer.status == 200, answer.body
    repository: dict[str, Any] = answer.json()["data"]["repository"]
    return repository


def test_the_double_names_and_reads_the_files_of_a_branch(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    gh = start_github(seed())
    page = ask(
        gh,
        reconcile_query(0, 3),
        first=True,
        guard=False,
        guardPath="",
        list0="refs/heads/feature:src/app.py",
        list1="refs/heads/main:docs/none.csv",
        list2="refs/heads/none:src/app.py",
    )
    assert (page["list1"], page["list2"]) == (None, None)
    sha = page["list0"]["oid"]
    found = ask(gh, lists_query(2), list0=sha, list1="f" * 40)
    assert found == {"list0": {"isTruncated": False, "text": "x = 2\n"}, "list1": None}


def test_a_binary_file_has_no_text(start_github: Callable[..., Any], seed: Callable[[], Any]) -> None:
    world = seed()
    world["repositories"][0]["branches"][0]["commits"].append({"files": {"docs/list.csv": {"base64": "/w=="}}})
    gh = start_github(world)
    page = ask(gh, reconcile_query(0, 1), first=True, guard=False, guardPath="", list0="refs/heads/main:docs/list.csv")
    found = ask(gh, lists_query(1), list0=page["list0"]["oid"])
    assert found == {"list0": {"isTruncated": False, "text": None}}
