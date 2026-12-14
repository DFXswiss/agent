"""`agent-platform milestone …` against the real hub (ADR-1049 sections 2, 5, 7, 10 and 11): the sealed title, goal
and checklist texts the tool builds are stored by `agent_hub`'s own milestone routes and opened again by the tool, the
pull requests are found through their link rows (`pr link`) and opened again, the state and figures are the hub's, and
the hub's refusals reach the user in the tool's words. With the switch off every command ends before its first
request to a milestone route."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agent_hub import features
from agent_platform.errors import NEXT, NEXT_FOR_REASON
from agent_runner.crypto.ids import uuid7
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, pair, person, real_hub, run_ok

ADDRESS = "https://github.com/Octo-Org/Login.Service/pull/42"
OFF = {
    "ok": False,
    "error": "hub_refused",
    "reason": "milestones_off",
    "next": NEXT_FOR_REASON[("hub_refused", "milestones_off")],
}


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub with every feature off, milestones included (`feature_switches.all_off`, whatever the shipped
    file says)."""
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def _setup(real: RealHub) -> tuple[Person, str, str, str]:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    ops = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Ops")["wg_id"])
    return ada, org, wg, ops


def _task(who: Person, wg: str, text: str) -> str:
    return str(run_ok(who.tool, "task", "create", "--wg", wg, "--text", text)["task_id"])


def _refused(who: Person, error: str, *argv: str) -> dict[str, Any]:
    code, document = who.tool.run("milestone", *argv)
    assert (code, document["ok"], document["error"]) == (1, False, error), (argv, document)
    return dict(document)


def _rows(real: RealHub, query: str, *params: object) -> list[tuple[Any, ...]]:
    with real.harness.pool.connection() as connection:
        return list(connection.execute(query, params).fetchall())


@dataclass
class Scene:
    """An organization milestone of Ada's with two workgroups, a task in each and the IDs the steps hand on."""

    ada: Person
    org: str
    wg: str
    ops: str
    research: str
    other: str
    milestone: str = ""
    pr: str = ""
    item: str = ""

    @property
    def one(self) -> tuple[str, ...]:
        return ("--org", self.org, "--milestone", self.milestone)


TITLE, GOAL = "YubiKey login live", "Staff sign in with a YubiKey only"


def test_a_milestone_of_the_organization_from_create_to_close(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada, org, wg, ops = _setup(real)
    scene = Scene(ada, org, wg, ops, _task(ada, wg, "Build the YubiKey login"), _task(ada, ops, "Roll it out"))
    monkeypatch.setenv("TZ", "Europe/Zurich")
    _create_and_list(real, scene)
    _link_pull_requests(scene)
    _tasks_and_checklist(scene)
    _edits(scene)
    _unlink_and_close(real, scene)


def _create_and_list(real: RealHub, scene: Scene) -> None:
    ada, org = scene.ada, scene.org
    title, goal = TITLE, GOAL
    create = ("create", "--title", title, "--goal", goal, "--target", "2027-01-15", "--responsible", "me")
    # Ada is a member of her private organization and of Acme: the organization must be named
    assert _refused(ada, "invalid_argument", *create)["reason"] == "org_ambiguous"
    made = run_ok(ada.tool, "milestone", *create, "--org", org, "--time", "12:00")["milestone"]
    milestone = scene.milestone = str(made["id"])
    assert (made["title"], made["goal"], made["profile"]) == (title, goal, "available")
    assert made["target"] == {"day": "2027-01-15", "time": "12:00", "zone": "Europe/Zurich"}
    assert (made["state"], made["reasons"], made["wg_id"], made["responsible_id"]) == (
        "open",
        ["empty"],
        None,
        ada.id,
    )
    stored = _rows(real, "SELECT kind, scope FROM hub.event WHERE ref = %s", milestone)
    assert stored == [("milestone.profile", "org")]
    assert title not in str(_rows(real, "SELECT * FROM hub.event WHERE ref = %s", milestone))
    listed = run_ok(ada.tool, "milestone", "list", "--org", org)
    assert (listed["counts"], listed["complete"], listed["state"]) == (
        {"open": 1, "at_risk": 0, "overdue": 0, "live": 1, "ended": 0, "all": 1},
        True,
        "open",
    )
    assert [(item["id"], item["title"]) for item in listed["milestones"]] == [(milestone, title)]


def _link_pull_requests(scene: Scene) -> None:
    ada, wg, ops, research, one = scene.ada, scene.wg, scene.ops, scene.research, scene.one
    # a pull request linked to no task is linked first
    assert _refused(ada, "pr_not_linked", "link-pr", ADDRESS, *one)["next"] == NEXT["pr_not_linked"]
    run_ok(ada.tool, "pr", "link", ADDRESS, "--task", research)
    run_ok(ada.tool, "pr", "link", ADDRESS, "--task", scene.other)  # the same pull request in a second workgroup
    ambiguous = _refused(ada, "invalid_argument", "link-pr", ADDRESS, *one)
    assert (ambiguous["reason"], ambiguous["wgs"]) == ("ambiguous", sorted([wg, ops]))
    linked = run_ok(ada.tool, "milestone", "link-pr", "octo-org/login.service#42", *one, "--wg", wg)
    assert linked["created"] is True
    pr = linked["pr"]
    scene.pr = str(pr["id"])
    assert (pr["repo"], pr["number"], pr["task_id"], pr["state"], pr["details"]) == (
        "Octo-Org/Login.Service",
        42,
        research,
        "open",
        "available",
    )
    assert (linked["milestone"]["state"], linked["milestone"]["figures"]["prs"]["total"]) == ("open", 1)
    again = run_ok(ada.tool, "milestone", "link-pr", ADDRESS, *one, "--wg", wg)
    assert (again["created"], again["pr"]["id"]) == (False, pr["id"])
    # the same pull request under its other link row: the tool compares the opened links, the hub cannot
    twin = _refused(ada, "invalid_argument", "link-pr", ADDRESS, *one, "--wg", ops)
    assert (twin["reason"], twin["link_id"]) == ("pr_in_milestone", pr["id"])


def _tasks_and_checklist(scene: Scene) -> None:
    ada, org, research, one, milestone = scene.ada, scene.org, scene.research, scene.one, scene.milestone
    task_link = run_ok(ada.tool, "milestone", "link-task", *one, "--task", research)
    assert (task_link["created"], task_link["task"]["task_id"]) == (True, research)
    # the task's page (`agent_platform.weblinks`), as `task show` names it
    research_url = run_ok(ada.tool, "task", "show", "--task", research)["task"]["url"]
    assert research_url.endswith(f"/o/{org}/t/{research}")
    assert task_link["task"]["url"] == research_url
    assert run_ok(ada.tool, "milestone", "link-task", *one, "--task", research)["created"] is False
    by_task = run_ok(ada.tool, "milestone", "list", "--org", org, "--task", research)["milestones"]
    assert [item["id"] for item in by_task] == [milestone]
    assert run_ok(ada.tool, "milestone", "list", "--org", org, "--task", scene.other)["milestones"] == []
    # the checklist
    item = run_ok(ada.tool, "milestone", "item", "add", *one, "--text", "Rotate the staff keys")["item"]
    assert (item["text"], item["position"], item["done"]) == ("Rotate the staff keys", 1, False)
    ticked = run_ok(ada.tool, "milestone", "item", "done", *one, "--item", item["id"])
    assert ticked["item"]["done"] is True
    assert run_ok(ada.tool, "milestone", "item", "done", *one, "--item", item["id"], "--undo")["item"]["done"] is False
    shown = run_ok(ada.tool, "milestone", "show", *one)
    assert (shown["milestone"]["title"], shown["milestone"]["state"]) == (TITLE, "open")
    assert [(row["repo"], row["number"], row["details"]) for row in shown["prs"]] == [
        ("Octo-Org/Login.Service", 42, "available")
    ]
    assert [(row["task_id"], row["url"]) for row in shown["tasks"]] == [(research, research_url)]
    assert [row["url"] for row in shown["prs"]] == [research_url]
    assert [(row["text"], row["text_state"]) for row in shown["items"]] == [("Rotate the staff keys", "available")]
    assert shown["hidden"] == {"prs": 0, "tasks": 0}
    assert shown["missing"] == {"prs": [scene.pr], "items": [item["id"]]}
    assert milestone == shown["milestone"]["id"]
    removed = run_ok(ada.tool, "milestone", "item", "remove", *one, "--item", item["id"])
    assert removed["milestone"]["figures"]["items"]["total"] == 0


def _edits(scene: Scene) -> None:
    ada, one = scene.ada, scene.one
    # one of title and goal keeps the other, the target keeps what is not given
    edited = run_ok(ada.tool, "milestone", "edit", *one, "--title", "YubiKey only")["milestone"]
    assert (edited["title"], edited["goal"], edited["profile"]) == ("YubiKey only", GOAL, "available")
    moved = run_ok(ada.tool, "milestone", "edit", *one, "--no-time", "--target", "2027-02-01")["milestone"]
    assert moved["target"] == {"day": "2027-02-01", "time": None, "zone": "Europe/Zurich"}
    assert moved["title"] == "YubiKey only"
    zoned = run_ok(ada.tool, "milestone", "edit", *one, "--tz", "UTC", "--time", "09:30", "--responsible", ada.id)
    assert zoned["milestone"]["target"] == {"day": "2027-02-01", "time": "09:30", "zone": "UTC"}
    assert _refused(ada, "invalid_argument", "edit", *one)["reason"] == "nothing_to_change"
    late = _refused(ada, "invalid_argument", "edit", *one, "--time", "25:00")
    assert (late["reason"], late["field"]) == ("milestone_field", "time")
    # a local time the clock skips, and a responsible member who is none: the hub's refusals in the tool's words
    skipped = _refused(
        ada, "hub_refused", "edit", *one, "--target", "2027-03-28", "--time", "02:30", "--tz", "Europe/Zurich"
    )
    assert (skipped["reason"], skipped["field"], skipped["hub_error"]) == ("milestone_field", "time", "request_invalid")
    assert skipped["next"] == NEXT_FOR_REASON[("hub_refused", "milestone_field")]
    stranger = _refused(ada, "hub_refused", "edit", *one, "--responsible", uuid7())
    assert (stranger["reason"], stranger["field"]) == ("milestone_field", "responsible")


def _unlink_and_close(real: RealHub, scene: Scene) -> None:
    ada, org, research, one, milestone = scene.ada, scene.org, scene.research, scene.one, scene.milestone
    # unlinking ends rows, it deletes nothing
    unlinked = run_ok(ada.tool, "milestone", "unlink-pr", ADDRESS, *one)
    assert [row["id"] for row in unlinked["unlinked"]] == [scene.pr]
    assert _refused(ada, "not_found", "unlink-pr", ADDRESS, *one)["reason"] == "not_in_milestone"
    unlinked = run_ok(ada.tool, "milestone", "unlink-task", *one, "--task", research)["unlinked"]
    assert unlinked["task_id"] == research
    assert unlinked["url"].endswith(f"/o/{scene.org}/t/{research}")  # the task's page (`agent_platform.weblinks`)
    assert _refused(ada, "not_found", "unlink-task", *one, "--task", research)["reason"] == "not_in_milestone"
    assert len(_rows(real, "SELECT id FROM hub.milestone_pr WHERE milestone_id = %s", milestone)) == 1
    # cancelled: in the ended list, no change of its scope, its title may still be corrected
    closed = run_ok(ada.tool, "milestone", "close", *one)["milestone"]
    assert (closed["state"], closed["cancelled_by"]) == ("cancelled", ada.id)
    ended = run_ok(ada.tool, "milestone", "list", "--org", org, "--state", "ended")["milestones"]
    assert [(row["id"], row["state"], row["title"]) for row in ended] == [(milestone, "cancelled", "YubiKey only")]
    assert run_ok(ada.tool, "milestone", "list", "--org", org)["milestones"] == []
    refused = _refused(ada, "hub_refused", "link-task", *one, "--task", research)
    assert (refused["reason"], refused["hub_error"], refused["status"]) == ("milestone_ended", "conflict", 409)
    assert _refused(ada, "hub_refused", "close", *one)["reason"] == "milestone_ended"
    corrected = run_ok(ada.tool, "milestone", "edit", *one, "--goal", "Only YubiKeys")["milestone"]
    assert (corrected["title"], corrected["goal"]) == ("YubiKey only", "Only YubiKeys")


def test_a_milestone_of_a_workgroup(real: RealHub) -> None:
    ada, org, wg, ops = _setup(real)
    task = _task(ada, wg, "Build it")
    run_ok(ada.tool, "pr", "link", ADDRESS, "--task", task)
    made = run_ok(
        ada.tool,
        "milestone",
        "create",
        "--wg",
        wg,
        "--title",
        "Research done",
        "--goal",
        "Everything merged",
        "--target",
        "2027-06-30",
        "--tz",
        "UTC",
        "--responsible",
        ada.id,
    )
    milestone = made["milestone"]
    assert (made["org_id"], milestone["wg_id"], milestone["target"]["zone"]) == (org, wg, "UTC")
    assert _rows(real, "SELECT kind, scope, scope_id::text FROM hub.event WHERE ref = %s", milestone["id"]) == [
        ("milestone.profile", "wg", wg)
    ]
    one = ("--org", org, "--milestone", milestone["id"])
    # only its own workgroup: found there without --wg, another one refused before the hub is asked
    assert run_ok(ada.tool, "milestone", "link-pr", ADDRESS, *one)["pr"]["wg_id"] == wg
    assert run_ok(ada.tool, "milestone", "link-pr", ADDRESS, *one, "--wg", wg)["created"] is False
    wrong = _refused(ada, "invalid_argument", "link-pr", ADDRESS, *one, "--wg", ops)
    assert (wrong["reason"], wrong["field"]) == ("milestone_field", "wg")
    item = run_ok(ada.tool, "milestone", "item", "add", *one, "--text", "Write the runbook")["item"]
    assert _rows(real, "SELECT scope FROM hub.event WHERE ref = %s", item["id"]) == [("wg",)]
    shown = run_ok(ada.tool, "milestone", "show", *one)
    assert [row["text"] for row in shown["items"]] == ["Write the runbook"]
    assert [row["id"] for row in run_ok(ada.tool, "milestone", "list", "--wg", wg)["milestones"]] == [milestone["id"]]
    assert run_ok(ada.tool, "milestone", "list", "--wg", ops)["milestones"] == []
    # a task of another workgroup is no task of this milestone
    foreign = _task(ada, ops, "Elsewhere")
    refused = _refused(ada, "hub_refused", "link-task", *one, "--task", foreign)
    assert (refused["reason"], refused["field"]) == ("milestone_field", "task")
    # fields out of form never reach the hub
    base = ("create", "--org", org, "--goal", "g", "--target", "2027-01-01", "--responsible", "me")
    for argv, field in (
        (("--title", "two\nlines"), "title"),
        (("--title", "x" * 121), "title"),
        (("--title", "ok", "--goal", ""), "goal"),
        (("--title", "ok", "--target", "2027-02-30"), "target"),
        (("--title", "ok", "--tz", "Mars/Olympus"), "tz"),
    ):
        refused = _refused(ada, "invalid_argument", *base, *argv)
        assert (refused["reason"], refused["field"]) == ("milestone_field", field), argv
    assert _refused(ada, "invalid_argument", "item", "add", *one, "--text", "x" * 301)["field"] == "text"


def test_switched_off_every_command_ends_before_its_request(real_off: RealHub) -> None:
    """Off: every milestone command ends with the one refusal and no milestone route is asked (ADR-1049 §10)."""
    ada, org, wg, _ops = _setup(real_off)
    milestone, item, task = uuid7(), uuid7(), uuid7()
    one = ("--org", org, "--milestone", milestone)
    for argv in (
        ("create", "--org", org, "--title", "t", "--goal", "g", "--target", "2027-01-01", "--responsible", "me"),
        ("list", "--org", org),
        ("list", "--wg", wg),
        ("show", *one),
        ("edit", *one, "--title", "t"),
        ("close", *one),
        ("link-pr", ADDRESS, *one),
        ("unlink-pr", ADDRESS, *one),
        ("link-task", *one, "--task", task),
        ("unlink-task", *one, "--task", task),
        ("item", "add", *one, "--text", "x"),
        ("item", "done", *one, "--item", item),
        ("item", "remove", *one, "--item", item),
    ):
        assert ada.tool.run("milestone", *argv) == (1, OFF), argv
    assert _rows(real_off, "SELECT id FROM hub.milestone") == []
    audited = _rows(real_off, "SELECT count(*) FROM hub.audit WHERE action IN ('read.milestone', 'read.milestones')")
    assert audited == [(0,)]
