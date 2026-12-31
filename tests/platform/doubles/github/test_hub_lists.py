"""The GitHub double answers the hub reader's queries of the lists of test runs and response times (ADR-2784): the blob
IDs of the asked files and of the values of production beside them on the first page of ``query Reconcile`` and their
content in ``query Lists``."""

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


def test_the_double_names_and_reads_the_folder_of_a_list(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    """The entries beside a list (ADR-3245): the ID of the folder with the page, its files with the lists."""
    world = seed()
    files = {"docs/list.csv": "x\n", "docs/list/a.csv": "1\n", "docs/list/more/b.csv": "2\n"}
    world["repositories"][0]["branches"][0]["commits"].append({"files": files})
    gh = start_github(world)
    asked = {
        "entries0": "refs/heads/main:docs/list",
        "entries1": "refs/heads/main:docs/list.csv",
        "entries2": "refs/heads/main:none/list",
        "entries3": "refs/heads/none:docs/list",
    }
    lists = {f"list{index}": "refs/heads/main:docs/list.csv" for index in range(4)}
    page = ask(gh, reconcile_query(0, 4), first=True, guard=False, guardPath="", **lists, **asked)
    assert [page[f"entries{index}"] for index in (2, 3)] == [None, None]
    tree, blob = page["entries0"]["oid"], page["list0"]["oid"]
    assert page["entries1"] == {"oid": blob}  # GitHub names any object, also a file
    found = ask(gh, lists_query(2), list0=blob, entries0=tree, list1=blob, entries1="f" * 40)
    file = {"name": "a.csv", "object": {"isTruncated": False, "text": "1\n"}}
    assert found["entries0"] == {"entries": [file, {"name": "more", "object": {}}]}
    assert found["entries1"] is None
    assert ask(gh, lists_query(1, [0]), list0=blob, entries0=blob)["entries0"] == {}


def test_the_double_names_and_reads_the_values_of_production_beside_a_list(
    start_github: Callable[..., Any], seed: Callable[[], Any]
) -> None:
    """Without the field the hub's reader takes the whole page as invalid and reads no pull request."""
    gh = start_github(seed())
    lists = {f"list{index}": "refs/heads/feature:src/app.py" for index in range(3)}
    beside = {"production1": "refs/heads/feature:src/app.py", "production2": "refs/heads/main:docs/none.csv"}
    page = ask(gh, reconcile_query(0, 3, 0, [1, 2]), first=True, guard=False, guardPath="", **lists, **beside)
    assert (page["production1"], page["production2"]) == (page["list1"], None)
    sha = page["production1"]["oid"]
    found = ask(gh, lists_query(2, (), [1]), list0=sha, list1=sha, production1=sha)
    assert found["production1"] == {"isTruncated": False, "text": "x = 2\n"}


def test_a_binary_file_has_no_text(start_github: Callable[..., Any], seed: Callable[[], Any]) -> None:
    world = seed()
    world["repositories"][0]["branches"][0]["commits"].append({"files": {"docs/list.csv": {"base64": "/w=="}}})
    gh = start_github(world)
    page = ask(gh, reconcile_query(0, 1), first=True, guard=False, guardPath="", list0="refs/heads/main:docs/list.csv")
    found = ask(gh, lists_query(1), list0=page["list0"]["oid"])
    assert found == {"list0": {"isTruncated": False, "text": None}}
