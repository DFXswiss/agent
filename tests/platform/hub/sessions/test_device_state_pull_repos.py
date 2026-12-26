"""U-HUB-sessions (contracts/changes/PULL-REPOS.md, `agent_hub.sessions.pull_repos`): the entry of a main session in the
device state names the repositories in which the session's task has an open pull request the hub knows (`pull_repos`),
so the guest of a new VM does not tell the session to open a pull request its task has.

The repositories are those of the open core pull requests whose responsible task is the session's task (ADR-1137
section 6, `hub.core_pull.responsible_task`, kept by the database from the links and the title): a pull request the task
created, or whose title names it, counts; one of another task does not, also when the task only read or reviewed it; a
merged or closed one does not; a subagent's entry and a task without one carry no field. A main session names them in
every state, `suspended` included: the runner builds every start and resume from the device state it holds."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub.sessions import pull_repos
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.sessions.test_device_state import org_desk, state
from tests.platform.hub.tasks.support import Desk

SHA = "a" * 40


def repo(desk: Desk, full_name: str) -> str:
    """A listed core repository of the scene's organization."""
    row_id, now = new_id(), desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        row_id, desk.org, full_name, now,
    )  # fmt: skip
    return row_id


def pull(desk: Desk, repo_id: str, number: int, *, state_: str = "open", title: str = "A change") -> None:
    """A core pull request in `state_` (`merged` and `closed` with their times)."""
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, %s, %s, 'someone', true, %s, 'develop', 'feature', %s, %s, %s, %s, %s, 'draft', false,"
        " false, false, %s, 'read')",
        new_id(), desk.org, repo_id, number, title, state_, SHA, now, now,
        now if state_ == "merged" else None, now if state_ != "open" else None, now,
    )  # fmt: skip


def link(desk: Desk, repo_id: str, number: int, task: str, role: str) -> None:
    """A device's involvement link of `task` with the pull request in `role`."""
    operation = new_id()
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', %s)",
        operation, desk.org, repo_id, number, task, operation, role, desk.hub.clock() + timedelta(seconds=1),
    )  # fmt: skip


def entries(fleet: Fleet, desk: Desk) -> dict[str, dict[str, Any]]:
    return {item["session_id"]: item for item in state(fleet, desk.scene.device)["sessions"]}


def test_a_main_session_names_the_repositories_of_its_tasks_open_pull_requests(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, main = desk.started()
    other_task, other_main = desk.started()
    api, web, docs = repo(desk, "example-org/api"), repo(desk, "example-org/web"), repo(desk, "example-org/docs")
    assert "pull_repos" not in entries(fleet, desk)[main]  # no pull request yet
    pull(desk, api, 1)
    link(desk, api, 1, task, "created")
    pull(desk, web, 2)
    link(desk, web, 2, other_task, "created")  # another task's pull request
    link(desk, web, 2, task, "reviewed")  # which the task only reviewed
    pull(desk, docs, 3, state_="merged")
    link(desk, docs, 3, task, "created")  # merged: a further change belongs in a new pull request
    found = entries(fleet, desk)
    assert found[main]["pull_repos"] == ["example-org/api"]
    assert found[other_main]["pull_repos"] == ["example-org/web"]


def test_a_closed_pull_request_and_a_subagent_name_nothing(world: World, fleet: Fleet) -> None:
    desk = org_desk(world)
    task, main = desk.started()
    child = new_id()
    desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'requested', %s)",
        child, task, desk.org, desk.wg, desk.scene.writer.id, desk.scene.device.id, main,
        desk.hub.clock() + timedelta(seconds=1),
    )  # fmt: skip
    api = repo(desk, "example-org/api")
    pull(desk, api, 1, state_="closed")
    link(desk, api, 1, task, "created")
    assert "pull_repos" not in entries(fleet, desk)[main]
    pull(desk, api, 2)
    link(desk, api, 2, task, "created")
    found = entries(fleet, desk)
    assert found[main]["pull_repos"] == ["example-org/api"]
    assert "pull_repos" not in found[child]  # the subagent works for its main session, which opens the draft
    # a pull request without a link whose title names the task (its only one in the organization) counts as well
    # (the title's task prefix, ADR-1137 section 6); the repositories are sorted and each named once
    web = repo(desk, "example-org/web")
    pull(desk, web, 3, title=f"{task[:8]} - Another change")
    pull(desk, api, 4, title=f"{task[:8]} - A third change")
    assert entries(fleet, desk)[main]["pull_repos"] == ["example-org/api", "example-org/web"]


def test_a_main_session_names_them_in_every_state(world: World, fleet: Fleet) -> None:
    """The runner builds every resume from the device state it holds, also the platform's own resumes of a `suspended`
    session without a prompt (a working mode's job, a ping, the auto-fix, the conflict watch): the entry names the
    repositories at rest as well."""
    desk = org_desk(world)
    task, main = desk.started()
    api = repo(desk, "example-org/api")
    pull(desk, api, 1)
    link(desk, api, 1, task, "created")
    assert entries(fleet, desk)[main]["pull_repos"] == ["example-org/api"]  # still to start
    desk.walk(main, "vm_assigning", "prompt_delivering", "working", "idle")
    assert entries(fleet, desk)[main]["pull_repos"] == ["example-org/api"]  # at rest on its VM
    desk.transition(main, "suspended", "device_restart")
    found = state(fleet, desk.scene.device)
    assert found["pending_prompts"] == []
    assert {item["session_id"]: item for item in found["sessions"]}[main]["pull_repos"] == ["example-org/api"]
    desk.transition(main, "resuming")
    assert entries(fleet, desk)[main]["pull_repos"] == ["example-org/api"]


def test_the_read_is_driven_from_the_open_pull_requests_of_the_organizations(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One statement over the open pull requests of the listed sessions' organizations: every task of them with one,
    each repository once and sorted; an organization that is not listed, and no organization name nothing."""
    desk = org_desk(world)
    task, _main = desk.started()
    other, _other_main = desk.started()
    api = repo(desk, "example-org/api")
    pull(desk, api, 1)
    link(desk, api, 1, task, "created")
    pull(desk, api, 2)
    link(desk, api, 2, other, "created")
    for number, name in enumerate(("web", "app", "docs"), start=3):  # more than one: sorted by name
        repo_id = repo(desk, f"example-org/{name}")
        for twice in (number, number + 10):  # two open pull requests of one repository name it once
            pull(desk, repo_id, twice)
            link(desk, repo_id, twice, other, "created")
    named = ["example-org/api", "example-org/app", "example-org/docs", "example-org/web"]
    with desk.hub.pool.connection() as conn:
        assert pull_repos.of_tasks(conn, {desk.org}) == {task: ["example-org/api"], other: named}
        assert pull_repos.of_tasks(conn, {desk.org, new_id()}) == {task: ["example-org/api"], other: named}
        assert pull_repos.of_tasks(conn, {new_id()}) == {}  # another organization's core repositories
        assert pull_repos.of_tasks(conn, set()) == {}
        monkeypatch.setattr(pull_repos, "MAX_REPOS", 2)
        assert pull_repos.of_tasks(conn, {desk.org}) == {task: ["example-org/api"], other: named[:2]}


def test_an_open_pull_request_of_a_repository_off_the_core_list_names_nothing(world: World, fleet: Fleet) -> None:
    """A repository removed from the core list keeps its open rows, which nothing reads any more, and one the hub reads
    only for the overview (`coordinated` false, ADR-1516 section 2) takes no part in coordination: neither names
    anything (contracts/changes/PULL-REPOS.md), like the other reads of a task's open pull requests."""
    desk = org_desk(world)
    task, main = desk.started()
    api, old = repo(desk, "example-org/api"), repo(desk, "example-org/old")
    overview = repo(desk, "example-org/overview")
    for number, repo_id in ((1, api), (2, old), (3, overview)):
        pull(desk, repo_id, number)
        link(desk, repo_id, number, task, "created")
    named = ["example-org/api", "example-org/old", "example-org/overview"]
    assert entries(fleet, desk)[main]["pull_repos"] == named
    desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", overview)
    assert entries(fleet, desk)[main]["pull_repos"] == ["example-org/api", "example-org/old"]
    desk.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", desk.hub.clock(), old)
    assert entries(fleet, desk)[main]["pull_repos"] == ["example-org/api"]
    desk.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", desk.hub.clock(), api)
    assert "pull_repos" not in entries(fleet, desk)[main]
    with desk.hub.pool.connection() as conn:
        assert pull_repos.of_tasks(conn, {desk.org}) == {}
