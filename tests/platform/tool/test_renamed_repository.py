"""The commands answer by the old and the new name of a repository GitHub renamed alike (`agent_platform.reponames`): a
link made under either name is found, and a repository that took the old name has its own."""

from __future__ import annotations

from typing import Any

from agent_platform import reponames

from .conftest import Tool
from .fakes.pulls import device_involvement, device_link, index
from .hubfake import HubFake, User
from .seeding import assign_device, new_task
from .test_pr_who import GitHub, at, github
from .test_repo_overview import core, place

__all__ = ["github"]

OLD, NEW = ("Octo/Before", 7), ("Octo/After", 7)
RENAMED = {"repo": "octo/before", "present": "octo/after", "taken_at": None}


def ref(pull: tuple[str, int]) -> str:
    return f"https://github.com/{pull[0]}/pull/{pull[1]}"


def linked(hub: HubFake, account: User, task: str, pull: tuple[str, int], *, number: int) -> None:
    """A task whose session made the pull request in the minute `number`."""
    session, when = f"01a2d308-0000-7000-8000-{number:012d}", at(number)
    device_link(hub, account, task, *pull, session=session)["created_at"] = when
    device_involvement(hub, account, task, pull, "created", session=session, at=when)


def named(tool: Tool, pull: tuple[str, int]) -> dict[str, Any]:
    code, found = tool.run("pr", "responsible", ref(pull))
    assert code == 0, found
    # the name comes back as it was typed when it is the present one, else as the hub spells it
    return {**found, "repo": found["repo"].lower()}


def test_a_link_from_before_the_rename_is_found_by_either_name(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    linked(hub, account, task, OLD, number=1)
    assert named(tool, NEW)["linked"] is False  # a hub that does not know the rename
    hub.former_repos = (RENAMED,)
    asked = index(hub).who_calls
    by_new = named(tool, NEW)
    assert index(hub).who_calls == asked + 1  # both names in one read
    assert (by_new["linked"], by_new["task"]["task_id"]) == (True, task)
    assert named(tool, OLD) == by_new


def test_a_link_is_shown_as_it_was_sealed_and_under_the_present_name_after_a_rename(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    linked(hub, account, new_task(tool, wg), OLD, number=1)

    def repos(pull: tuple[str, int]) -> list[str]:
        code, found = tool.run("pr", "show", ref(pull), "--no-status")
        assert code == 0, found
        return [link["repo"] for link in found["links"]]

    assert repos(("octo/before", 7)) == ["Octo/Before"]  # not as it was typed
    hub.former_repos = (RENAMED,)
    assert repos(OLD) == ["octo/after"]
    assert repos(NEW) == ["Octo/After"]


def test_the_links_of_both_names_are_the_links_of_one_pull_request(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    first, second = new_task(tool, wg), new_task(tool, wg, "After the rename")
    linked(hub, account, first, OLD, number=1)
    linked(hub, account, second, NEW, number=2)
    hub.former_repos = (RENAMED,)
    found = named(tool, NEW)
    assert found["task"]["task_id"] == first  # the one that made it leads, as without a rename
    assert [task["task_id"] for task in found["others"]] == [second]
    assert named(tool, OLD) == found


def test_a_repository_that_took_the_old_name_has_its_own_links(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    renamed, other = new_task(tool, wg), new_task(tool, wg, "Of the other repository")
    linked(hub, account, renamed, OLD, number=1)
    device_involvement(hub, account, other, OLD, "created", session="01a2d308-0000-7000-8000-000000000002", at=at(9))
    hub.former_repos = ({**RENAMED, "taken_at": at(5)},)
    assert named(tool, NEW)["task"]["task_id"] == renamed
    assert named(tool, NEW)["others"] == []
    assert named(tool, OLD)["task"]["task_id"] == other
    assert named(tool, OLD)["others"] == []


def test_three_repositories_that_had_one_name_have_their_own_links_of_one_number(
    tool: Tool, hub: HubFake, account: User, github: GitHub
) -> None:
    _org, wg, _device = assign_device(tool, hub, account)
    tasks = [new_task(tool, wg, f"Of the repository {name}") for name in ("first", "second", "third")]
    linked(hub, account, tasks[0], OLD, number=1)
    for task, minute in ((tasks[1], 7), (tasks[2], 12)):
        session = f"01a2d308-0000-7000-8000-{minute:012d}"
        device_involvement(hub, account, task, OLD, "created", session=session, at=at(minute))
    hub.former_repos = (
        {"repo": "octo/before", "present": "octo/second", "held_from": at(5), "taken_at": at(10)},
        {"repo": "octo/before", "present": "octo/first", "held_from": None, "taken_at": at(5)},
    )
    for name, task in zip(("Octo/First", "Octo/Second", "Octo/Before"), tasks, strict=True):
        found = named(tool, (name, 7))
        assert (found["task"]["task_id"], found["others"]) == (task, [])


def test_a_name_a_repository_has_again_is_looked_under_once_for_both_times() -> None:
    former = reponames.parsed(
        [
            {"repo": "octo/before", "present": "octo/other", "held_from": at(5), "taken_at": at(10)},
            {"repo": "octo/before", "present": "octo/before", "held_from": None, "taken_at": at(5)},
        ]
    )
    (span,) = reponames.spans(former, "Octo/Before")
    assert [span.holds(at(minute)) for minute in (1, 7, 12)] == [True, False, True]
    assert span.shown("Octo/Before") == "Octo/Before"


def test_the_overview_of_a_repository_by_either_name(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _keys = place(hub, account)
    core(hub, org)
    hub.former_repos = ({"repo": "dfxswiss/before", "present": "dfxswiss/app", "taken_at": None},)
    by_old = tool.run("repo", "overview", "--org", org, "--repo", "DFXswiss/Before", "--fields", "number")
    by_new = tool.run("repo", "overview", "--org", org, "--repo", "DFXswiss/App", "--fields", "number")
    assert by_old == by_new
    assert [row["repo"] for row in by_old[1]["repos"]] == ["dfxswiss/app"]
