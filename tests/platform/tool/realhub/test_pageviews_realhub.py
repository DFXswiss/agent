"""The commands of `agent_platform.pageviews` against the real hub (ADR-4749 section 4, the actions that had only the
raw signed call): the agent of a person reads with each command what the person's browser reads from the same route,
and stores the repositories of the overview as the person's page does; the agent of another person is refused as that
person is, and a revoked agent reads and writes nothing. The hub judges every request by the key that signed it: no
command gives a right."""

from __future__ import annotations

from typing import Any

import pytest

from .support import STEP_CONFIRMATION_OFF, Person, RealHub, pair, person, run_ok

STEP_OFF = pytest.mark.parametrize("switches", [STEP_CONFIRMATION_OFF], ids=["step-confirmation-off"])
UNKNOWN = "01900000-0000-7000-8000-000000000001"
"""A well-formed ID of nothing."""


def scene(real: RealHub, name: str) -> tuple[Person, str, str]:
    """A person with its paired agent, an organization it administers and a task of a workgroup of it."""
    who = person(real, name)
    pair(real, who)
    tool = who.tool
    made = run_ok(tool, "org", "create", "--session-vm-cpus", "4", "--name", f"{name} Org", "--display-name", name)
    org = str(made["org_id"])
    wg = str(run_ok(tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    task = str(run_ok(tool, "task", "capture", "--wg", wg, "--title", "Read the pages")["task_id"])
    return who, org, task


def reads(org: str, task: str) -> list[tuple[tuple[str, ...], str, str | None]]:
    """Each reading command with the route the page asks and the name of its list (None: an answer without one)."""
    return [
        (("orchestrator", "show"), "/v1/me/orchestrator", "orchestrators"),
        (("task", "sessions", "--task", task), f"/v1/tasks/{task}/sessions", "sessions"),
        (("task", "ci-runs", "--task", task), f"/v1/tasks/{task}/ci-runs", "runs"),
        (("pulls", "counts", "--org", org), f"/v1/orgs/{org}/pulls/open-counts?form=3", "repos"),
        (
            ("pulls", "list", "--org", org, "--repo", "octo-org/demo"),
            f"/v1/orgs/{org}/pulls/open-list?repo=octo-org%2Fdemo&form=3",
            "pulls",
        ),
        (("pulls", "history", "--org", org), f"/v1/orgs/{org}/pulls/open-history?form=3", "points"),
        (("pulls", "all", "--org", org), f"/v1/orgs/{org}/pulls/open-all?form=3", "pulls"),
        (("pulls", "states", "--org", org), f"/v1/orgs/{org}/pulls/states", "pulls"),
        (("pulls", "overview", "show", "--org", org), f"/v1/orgs/{org}/pull-overview", "repos"),
        (("github", "owner", "show", "--org", org, "--owner", "octo-org"), f"/v1/orgs/{org}/github/octo-org", "repos"),
        (
            ("github", "owner", "entries", "--org", org, "--owner", "octo-org"),
            f"/v1/orgs/{org}/github/octo-org/entries",
            "entries",
        ),
        (("pr", "records", "octo-org/demo#7", "--org", org), f"/v1/orgs/{org}/pulls/octo-org/demo/7", None),
        (
            ("pr", "findings", "--org", org, "--record", UNKNOWN),
            f"/v1/orgs/{org}/records/{UNKNOWN}/findings",
            "findings",
        ),
    ]


def same(who: Person, argv: tuple[str, ...], path: str, rows: str | None) -> bool:
    """The command answers what the person's browser reads from the route: the same fields and the same list, or the
    same refusal. True when the hub answered the list."""
    seen = who.actor.browser.get(path)
    code, document = who.tool.run(*argv)
    if seen.status_code != 200:
        refused = (document["error"], document["hub_error"])  # the tool names the hub's own code beside its own
        assert (code != 0, document["ok"], refused) == (True, False, ("hub_refused", seen.json()["error"])), document
        return False
    page: dict[str, Any] = seen.json()
    assert (code, document["ok"]) == (0, True), (argv, document)
    assert set(page) <= set(document), (argv, sorted(set(page) - set(document)))
    if rows is not None:
        assert document[rows] == page[rows], argv
    return True


def test_the_agent_reads_with_each_command_what_its_person_reads_on_the_page(real: RealHub) -> None:
    ada, org, task = scene(real, "Ada")
    answered = [argv[:2] for argv, path, rows in reads(org, task) if same(ada, argv, path, rows)]
    # the pages of a task, of the overview and of its setting need nothing outside the platform: they are answered
    for command in (
        ("orchestrator", "show"),
        ("task", "sessions"),
        ("task", "ci-runs"),
        ("pulls", "counts"),
        ("pulls", "history"),
        ("pulls", "all"),
        ("pulls", "overview"),
    ):
        assert command in answered, (command, answered)
    sessions = run_ok(ada.tool, "task", "sessions", "--task", task, "--all")
    page = ada.actor.browser.get(f"/v1/tasks/{task}/sessions").json()
    assert (sessions["pages"], sessions["sessions"]) == (1, page["sessions"])


def test_the_agent_stores_the_repositories_of_the_overview_as_its_person_does(real: RealHub) -> None:
    ada, org, _task = scene(real, "Ada")
    stored = run_ok(ada.tool, "pulls", "overview", "set", "--org", org, "octo-org/demo", "octo-org/other")
    assert stored["repos"] == ["octo-org/demo", "octo-org/other"]
    page = ada.actor.browser.get(f"/v1/orgs/{org}/pull-overview").json()
    assert (page["repos"], page["set_at"]) == (stored["repos"], stored["set_at"])
    assert run_ok(ada.tool, "pulls", "overview", "show", "--org", org)["repos"] == stored["repos"]
    # what the page refuses is refused before anything is sent, and the stored list stays
    code, twice = ada.tool.run("pulls", "overview", "set", "--org", org, "octo-org/demo", "Octo-Org/Demo")
    assert (code != 0, twice["error"], twice["reason"]) == (True, "invalid_argument", "overview_repos")
    assert ada.actor.browser.get(f"/v1/orgs/{org}/pull-overview").json()["repos"] == stored["repos"]
    cleared = run_ok(ada.tool, "pulls", "overview", "set", "--org", org, "--clear")
    assert cleared["repos"] == []
    assert ada.actor.browser.get(f"/v1/orgs/{org}/pull-overview").json()["repos"] == []


def test_the_agent_of_another_person_is_refused_as_that_person_is(real: RealHub) -> None:
    ada, org, task = scene(real, "Ada")
    run_ok(ada.tool, "pulls", "overview", "set", "--org", org, "octo-org/demo")
    bob = person(real, "Bob")
    pair(real, bob)
    for argv, path, _rows in reads(org, task):
        if argv[:2] == ("orchestrator", "show"):
            continue  # the agent's own page: it names nothing of another person
        seen = bob.actor.browser.get(path)
        code, document = bob.tool.run(*argv)
        assert seen.status_code in (403, 404), (argv, seen.status_code)
        refused = (document["error"], document["hub_error"])  # the tool names the hub's own code beside its own
        assert (code != 0, document["ok"], refused) == (True, False, ("hub_refused", seen.json()["error"])), document
    code, document = bob.tool.run("pulls", "overview", "set", "--org", org, "--clear")
    assert (code != 0, document["ok"]) == (True, False), document
    assert ada.actor.browser.get(f"/v1/orgs/{org}/pull-overview").json()["repos"] == ["octo-org/demo"]
    # bob's own page names nothing of ada
    assert str(ada.id) not in str(run_ok(bob.tool, "orchestrator", "show"))


@STEP_OFF  # the subject is what a revoked agent reads and writes, not the person's confirmation of the revoke
def test_a_revoked_agent_reads_and_writes_nothing(real: RealHub) -> None:
    ada, org, task = scene(real, "Ada")
    run_ok(ada.tool, "pulls", "overview", "set", "--org", org, "octo-org/demo")
    assert ada.actor.browser.delete(f"/v1/me/agents/{ada.agent_id}").status_code == 200
    for argv, _path, _rows in reads(org, task):
        code, document = ada.tool.run(*argv)
        assert (code != 0, document["ok"], document["error"]) == (True, False, "agent_revoked"), (argv, document)
    code, document = ada.tool.run("pulls", "overview", "set", "--org", org, "--clear")
    assert (code != 0, document["error"]) == (True, "agent_revoked"), document
    assert ada.actor.browser.get(f"/v1/orgs/{org}/pull-overview").json()["repos"] == ["octo-org/demo"]
