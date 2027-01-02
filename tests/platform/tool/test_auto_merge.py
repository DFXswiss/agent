"""Auto-merge per task and per pull request (ADR-695 sections 1 and 10, contracts/changes/ADR-695.md) in the agent
tool: `task create --auto-merge` (the working mode `auto_merge`), `pr auto-merge` on the task's link, the link's
`auto_merge` in `pr show` and `pr list` as the hub decided it, and `wg auto-merge` (the workgroup's switch and merge
account) - against the hub double of `fakes/pulls.py`."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import automerge, pulls
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes.pulls import device_link, index
from .hubfake import HubFake, User
from .seeding import default_wg, new_task, private_org, reader

MERGE = {
    "setting": "on",
    "conditions": None,
    "effective": True,
    "state": "waiting",
    "reason": "checks",
    "refusals": 0,
    "updated_at": "2026-12-11T10:00:00.000Z",
}
THROTTLED = {
    "code": "rate_limited",
    "status": 403,
    "message": "API rate limit exceeded for installation ID 1.",
    "at": "2026-12-15T18:30:30.000Z",
    "remaining": 0,
    "reset_at": "2026-12-15T19:13:01.000Z",
}
"""The hub's detail of `read_throttled` in the incident of 2026-12-15 (ADR-1316 P5)."""


def bodies(hub: HubFake, method: str, suffix: str) -> list[Any]:
    """The bodies of the requests `method` whose path ends with `suffix`, oldest first."""
    found = [r for r in hub.requests if r.method == method and r.path.endswith(suffix)]
    return [json.loads(r.raw) if r.raw else None for r in found]


def created_modes(hub: HubFake) -> Any:
    return bodies(hub, "POST", "/v1/tasks")[-1].get("modes")


# --- task create --auto-merge ---


def test_with_auto_merge() -> None:
    assert automerge.with_auto_merge(None, False) is None
    assert automerge.with_auto_merge(["a38"], False) == ["a38"]
    assert automerge.with_auto_merge(None, True) == ["auto_merge"]
    assert automerge.with_auto_merge(["a38"], True) == ["a38", "auto_merge"]
    assert automerge.with_auto_merge(["auto_merge", "a38"], True) == ["auto_merge", "a38"]


def test_task_create_auto_merge_is_the_mode_and_nothing_else(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    code, created = tool.run("task", "create", "--wg", wg, "--text", "Hello", "--auto-merge")
    assert code == 0, created
    assert created_modes(hub) == ["auto_merge"]
    tool.run("task", "create", "--wg", wg, "--text", "Two", "--mode", "a38", "--auto-merge")
    assert created_modes(hub) == ["a38", "auto_merge"]
    tool.run("task", "create", "--wg", wg, "--text", "Once", "--mode", "auto_merge", "--auto-merge")
    assert created_modes(hub) == ["auto_merge"]
    # never on by default
    tool.run("task", "create", "--wg", wg, "--text", "Plain")
    assert created_modes(hub) is None
    assert "--auto-merge" in tool.run("task", "create", "--help")[1]["help"]


# --- the link's auto_merge ---


def test_valid_auto_merge_and_conditions() -> None:
    assert pulls.valid_auto_merge(MERGE)
    conditions = {"github_approvals": 10, "checks": ["lint", "unit tests"], "quiet_minutes": 1440}
    assert pulls.valid_auto_merge({**MERGE, "conditions": conditions, "updated_at": None, "state": None})
    assert pulls.valid_auto_merge({**MERGE, "reason": None, "state": "merged", "refusals": 3})
    for reason in pulls.AUTO_MERGE_REASONS:
        assert pulls.valid_auto_merge({**MERGE, "reason": reason})
    assert pulls.valid_auto_merge({**MERGE, "reason": "read_throttled", "detail": THROTTLED})
    assert pulls.valid_auto_merge({**MERGE, "reason": "not_tied", "detail": {}})
    # the person's merge order that covers the link (ADR-1433)
    assert pulls.valid_auto_merge({**MERGE, "merge_order": uuid7()})
    for wrong in (
        "x",
        {**MERGE, "merge_order": "x"},
        {**MERGE, "merge_order": None},
        {**MERGE, "extra": 1},
        {**MERGE, "detail": "x"},
        {**MERGE, "detail": None},  # absent, never null (contracts/changes/ADR-695.md, "Reasons without facts")
        {**MERGE, "detail": {"secret": 1}},
        {key: value for key, value in MERGE.items() if key != "reason"},
        {**MERGE, "setting": "auto"},
        {**MERGE, "conditions": "x"},
        {**MERGE, "effective": 1},
        {**MERGE, "state": "done"},
        {**MERGE, "reason": "unknown"},
        {**MERGE, "refusals": -1},
        {**MERGE, "refusals": True},
        {**MERGE, "refusals": "1"},
        {**MERGE, "updated_at": 5},
    ):
        assert not pulls.valid_auto_merge(wrong), wrong
    assert pulls.valid_conditions(None)
    assert pulls.valid_conditions({})
    wrong_conditions: object
    for wrong_conditions in (
        [],
        {"other": 1},
        {"github_approvals": 11},
        {"github_approvals": -1},
        {"github_approvals": True},
        {"quiet_minutes": 1441},
        {"checks": "lint"},
        {"checks": ["lint"] * 21},
        {"checks": [""]},
        {"checks": [" lint"]},
        {"checks": ["x" * 201]},
        {"checks": [1]},
    ):
        assert not pulls.valid_conditions(wrong_conditions), wrong_conditions


def test_auto_merge_line_shows_the_hubs_answer() -> None:
    assert pulls.auto_merge_line(None) is None
    assert pulls.auto_merge_line({**MERGE, "reason": "guard"}) == "Auto-merge: waiting - guard"
    assert pulls.auto_merge_line({**MERGE, "state": "stopped", "reason": "stopped", "refusals": 3}) == (
        "Auto-merge: stopped - stopped (refusals: 3) (next: a person sets auto-merge again (pr auto-merge), or a new"
        " head comes)"
    )
    off = {**MERGE, "setting": "inherit", "effective": False, "state": None, "reason": "workgroup_off"}
    assert pulls.auto_merge_line(off) == "Auto-merge: inherit (not in effect) - workgroup_off"
    assert pulls.auto_merge_line({**MERGE, "state": None, "reason": None}) == "Auto-merge: on (in effect)"


def test_a_head_in_no_class_shows_why() -> None:
    """ADR-1276: `not_eligible` with the hub's `class_reason`; a hub before it sends no field."""
    waiting = {**MERGE, "reason": "not_eligible", "class_reason": "no_class"}
    assert pulls.valid_auto_merge(waiting)
    who = f" ({pulls.AUTO_MERGE_PERSON['not_eligible']})"
    assert pulls.auto_merge_line(waiting) == f"Auto-merge: waiting - not_eligible: no_class{who}"
    for why in pulls.AUTO_MERGE_CLASS_REASONS:
        assert pulls.valid_auto_merge({**waiting, "class_reason": why})
    assert pulls.valid_auto_merge({**MERGE, "class_reason": None})
    assert pulls.auto_merge_line({**waiting, "class_reason": None}) == f"Auto-merge: waiting - not_eligible{who}"
    assert pulls.auto_merge_line({**MERGE, "reason": "not_eligible"}) == f"Auto-merge: waiting - not_eligible{who}"
    for wrong in ("because", 1, "not_eligible"):
        assert not pulls.valid_auto_merge({**waiting, "class_reason": wrong}), wrong


def test_auto_merge_line_names_who_can_merge_what_the_hub_does_not() -> None:
    """A head that waits for a reason only a person ends names who can merge it; every other reason, and a link the hub
    no longer waits for, stays the hub's answer alone."""
    assert pulls.auto_merge_line({**MERGE, "reason": "not_admin"}) == (
        "Auto-merge: waiting - not_admin (the hub could not confirm that a task of an admin created it: an admin or a"
        " person with a merge grant asks for the merge (pr merge), or an admin sets a merge order (wg merge-orders))"
    )
    assert pulls.auto_merge_line({**MERGE, "reason": "protected_path"}) == (
        "Auto-merge: waiting - protected_path (it changes a protected path, or the hub could not rule that out: a"
        " person merges it)"
    )
    assert set(pulls.AUTO_MERGE_PERSON) <= set(pulls.AUTO_MERGE_REASONS)
    for reason in pulls.AUTO_MERGE_REASONS:
        line = pulls.auto_merge_line({**MERGE, "reason": reason}) or ""
        who = pulls.AUTO_MERGE_PERSON.get(reason)
        assert line.endswith(f" ({who})") is (who is not None), reason
    off = {**MERGE, "effective": False, "state": None, "reason": "not_admin"}
    assert pulls.auto_merge_line(off) == "Auto-merge: on (not in effect) - not_admin"


def test_auto_merge_line_names_what_comes_next_and_who_does_it() -> None:
    """What holds a draft, and an attempt that was refused or stopped, name the next step and who does it; a reason
    only a person ends names that person instead, and a link the hub does not wait for names nothing."""
    assert pulls.auto_merge_line({**MERGE, "reason": "heavy_rows"}) == (
        "Auto-merge: waiting - heavy_rows (next: the task enters the results of the heavy test runs)"
    )
    assert pulls.auto_merge_line({**MERGE, "reason": "refused", "refusals": 1}) == (
        "Auto-merge: waiting - refused (refusals: 1) (next: the hub tries again when the pull request changes, since"
        " GitHub or a check of the hub refused the merge)"
    )
    assert pulls.auto_merge_line({**MERGE, "reason": "outdated"}) == (
        "Auto-merge: waiting - outdated (next: the hub checks again by itself: the last attempt ended without a"
        " decision on this head, the hub itself merged the base into it, or another merge request or a merge freeze"
        " comes first)"
    )
    assert pulls.auto_merge_line({**MERGE, "reason": "ready_writer_unavailable"}) == (
        "Auto-merge: waiting - ready_writer_unavailable (next: a person marks it ready, or the hub once it can write"
        " again)"
    )
    # red before: the line of a draft held by the merge method alone named neither a step nor a person
    assert pulls.auto_merge_line({**MERGE, "reason": "merge_method"}) == (
        "Auto-merge: waiting - merge_method (next: a person allows a merge commit or a squash on the base in GitHub's"
        " settings, or the hub reads them again)"
    )
    # `draft` also shows while the hub has no facts of a new head: the step promises no Ready at once
    assert pulls.auto_merge_line({**MERGE, "reason": "draft"}) == (
        "Auto-merge: waiting - draft (next: the hub marks it ready once nothing else holds it)"
    )
    # the hub refuses its Ready until it has read them, so the step does not promise it
    assert pulls.auto_merge_line({**MERGE, "reason": "ready_unread"}) == (
        "Auto-merge: waiting - ready_unread (next: the hub reads the draft hold, the approval rules and the"
        " heavy test runs again, or a person marks it ready)"
    )
    # one reason for a review that is missing and one that found defects: the step is true of both
    for reason in ("review1", "review2"):
        assert re.search(r"repairs what a \w+ review found, if there is one, and gets", pulls.AUTO_MERGE_NEXT[reason])
    assert set(pulls.AUTO_MERGE_NEXT) <= set(pulls.AUTO_MERGE_REASONS)
    assert not set(pulls.AUTO_MERGE_NEXT) & set(pulls.AUTO_MERGE_PERSON)
    for reason, step in pulls.AUTO_MERGE_NEXT.items():
        assert step.startswith(("the hub ", "the task ", "a person ")), reason
        assert (pulls.auto_merge_line({**MERGE, "reason": reason}) or "").endswith(f" (next: {step})"), reason
        off = {**MERGE, "effective": False, "state": None, "reason": reason}
        assert pulls.auto_merge_line(off) == f"Auto-merge: on (not in effect) - {reason}"


@pytest.mark.parametrize(
    ("reason", "detail", "line"),
    [
        (
            "read_throttled",
            THROTTLED,
            "Auto-merge: waiting - read_throttled until 2026-12-15 19:13 UTC, GitHub: rate_limited, HTTP 403,"
            ' "API rate limit exceeded for installation ID 1.", 0 points left, at 2026-12-15 18:30 UTC',
        ),
        (
            "read_failed",
            {"source": "hub", "code": "unavailable", "status": 502, "at": "2026-12-15T18:30:30.000Z"},
            "Auto-merge: waiting - read_failed the hub's read, GitHub: unavailable, HTTP 502, at 2026-12-15 18:30 UTC",
        ),
        ("read_failed", {"source": "device"}, "Auto-merge: waiting - read_failed the device's read, no cause named"),
        (
            "read_throttled",
            {"source": "device", "code": "rate_limited", "status": 403, "remaining": 0},
            "Auto-merge: waiting - read_throttled the device's read, GitHub: rate_limited, HTTP 403, 0 points left",
        ),
        ("not_read_yet", {"reconcile_seconds": 60}, "Auto-merge: waiting - not_read_yet within 60 s"),
        ("not_tied", {}, "Auto-merge: waiting - not_tied"),
        # values out of their form are left out, never shown raw
        (
            "read_throttled",
            {"reset_at": "soon", "at": 5, "status": True, "remaining": False, "reconcile_seconds": True, "code": 7},
            "Auto-merge: waiting - read_throttled",
        ),
    ],
    ids=["throttled", "hub-failed", "device-no-cause", "device-held", "not-read-yet", "not-tied", "out-of-form"],
)
def test_auto_merge_line_names_why_the_hub_has_no_facts(reason: str, detail: dict[str, Any], line: str) -> None:
    """ADR-1316 P5: `pr show` names why the hub has no facts of the head, with what the hub knows."""
    assert pulls.auto_merge_line({**MERGE, "reason": reason, "detail": detail}) == line


def test_pr_show_and_list_carry_the_links_auto_merge(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    # a hub before ADR-695 sends no field: null
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]["links"]
    assert [(i["auto_merge"], i["auto_merge_line"]) for i in listed] == [(None, None), (None, None)]
    index(hub).rows[0]["auto_merge"] = MERGE
    shown = tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]
    assert (shown["links"][0]["auto_merge"], shown["links"][0]["auto_merge_line"]) == (
        MERGE,
        f"Auto-merge: waiting - checks (next: {pulls.AUTO_MERGE_NEXT['checks']})",
    )
    listed = tool.run("pr", "list", "--task", task, "--no-status")[1]["links"]
    assert [i["auto_merge"] for i in listed] == [None, MERGE]
    # a link whose auto_merge is of another form is left out and counted
    index(hub).rows[0]["auto_merge"] = {**MERGE, "reason": "because"}
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert ([i["number"] for i in listed["links"]], listed["unverified"]) == ([6], 1)


# --- what holds it (contracts/changes/PR-LINK-HELD.md) ---

PERSON, TASK = uuid7(), uuid7()
SET_OFF = {
    "kind": "off",
    "link": "own",
    "by": PERSON,
    "at": "2027-01-02T00:51:00.000Z",
    "via": "person",
    "task_id": TASK,
    "reason": "guard",
}
CLOSED = {"kind": "task_closed", "at": "2027-01-02T00:51:00.000Z", "reason": None}
RELEASE = {"kind": "rules_release", "head_sha": "a" * 40}
NO_STATE = {**MERGE, "setting": "off", "effective": False, "state": None, "reason": None}
PULL = ("Octo/Repo", 5)
TAKE_BACK = f"agent-platform pr auto-merge --task {TASK} --pr Octo/Repo#5 inherit"
RELEASE_COMMAND = f"agent-platform pr release-rules --repo Octo/Repo --pr 5 --head {'a' * 40}"


def test_valid_held() -> None:
    elsewhere = {**SET_OFF, "link": "other_workgroup", "task_id": None}
    unnamed = {**elsewhere, "by": None}  # a support person is not told who set a link of another workgroup
    other = {**SET_OFF, "via": None, "link": "other", "reason": None}
    for right in (SET_OFF, other, elsewhere, unnamed, CLOSED, RELEASE):
        assert pulls.valid_held(right) == right
    for wrong in (
        None,
        "off",
        {},
        {"kind": 1},
        {"kind": ["off"]},
        {**SET_OFF, "kind": "frozen"},
        {**SET_OFF, "extra": 1},
        {key: value for key, value in SET_OFF.items() if key != "by"},
        {**SET_OFF, "by": "Alice"},
        {**SET_OFF, "by": None},
        {**SET_OFF, "at": "soon"},
        {**SET_OFF, "via": "agent"},
        {**SET_OFF, "link": "x"},
        {**SET_OFF, "task_id": None},
        {**SET_OFF, "link": "other_workgroup"},
        {**SET_OFF, "reason": "because"},
        {**CLOSED, "at": None},
        {**CLOSED, "reason": "because"},
        {**RELEASE, "head_sha": "a" * 39},
        {**RELEASE, "head_sha": None},
    ):
        assert pulls.valid_held(wrong) is None, wrong


@pytest.mark.parametrize(
    ("held", "named", "says"),
    [
        (
            SET_OFF,
            {"task": TASK, "pull": PULL, "name": "Alice"},
            " - this link was set off by Alice on 2027-01-02 00:51 UTC; the last reason before was guard; a person"
            f" takes it back with: {TAKE_BACK}",
        ),
        (
            {**SET_OFF, "link": "other", "via": "session", "reason": None},
            {"task": TASK, "pull": PULL},
            f" - another link of the pull request, of task {TASK}, was set off by {PERSON} through a session on"
            f" 2027-01-02 00:51 UTC; a person takes it back with: {TAKE_BACK}",
        ),
        (
            {**SET_OFF, "link": "other_workgroup", "via": None, "task_id": None, "reason": None},
            {"task": TASK, "pull": PULL},
            f" - a link of the pull request in another workgroup was set off by {PERSON} on 2027-01-02 00:51 UTC; a"
            " person who may write in that workgroup takes it back there",
        ),
        (
            {**SET_OFF, "link": "other_workgroup", "by": None, "task_id": None, "reason": None},
            {"task": TASK, "pull": PULL},
            " - a link of the pull request in another workgroup was set off on 2027-01-02 00:51 UTC; a person who may"
            " write in that workgroup takes it back there",
        ),
        # a link whose pull request the tool cannot open names no command
        (
            {**SET_OFF, "reason": None},
            {},
            f" - this link was set off by {PERSON} on 2027-01-02 00:51 UTC",
        ),
        (
            CLOSED,
            {"task": TASK, "pull": PULL},
            " - its task is closed since 2027-01-02 00:51 UTC; the hub merges only for an open task",
        ),
    ],
    ids=["own", "other-session", "other-workgroup", "unnamed", "locked", "task-closed"],
)
def test_auto_merge_line_names_who_holds_a_link(held: dict[str, Any], named: dict[str, Any], says: str) -> None:
    """Red before: `Auto-merge: off (not in effect)` and nothing else."""
    assert pulls.auto_merge_line(NO_STATE, held, **named) == f"Auto-merge: off (not in effect){says}"


def test_auto_merge_line_names_the_command_that_releases_the_rules_documents() -> None:
    """The one command that ends the wait, with the exact head; without one (an older hub) it releases the present head,
    and without the pull request the line stays as it was."""
    waiting, who = {**MERGE, "reason": "rules_release"}, pulls.AUTO_MERGE_PERSON["rules_release"]
    line = "Auto-merge: waiting - rules_release"
    assert pulls.auto_merge_line(waiting, RELEASE, pull=PULL) == f"{line} ({who} with: {RELEASE_COMMAND})"
    command = "agent-platform pr release-rules --repo Octo/Repo --pr 5"
    assert pulls.auto_merge_line(waiting, pull=PULL) == f"{line} ({who} with: {command})"
    assert pulls.auto_merge_line(waiting) == f"{line} ({who})"


def test_pr_show_names_the_person_who_holds_the_link(tool: Tool, hub: HubFake, account: User) -> None:
    """`pr show` carries the field as the hub serves it and names the person by the verified names of the organization;
    a form this tool does not know is left out, and the link stays."""
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    row = index(hub).rows[0]
    row["auto_merge"] = NO_STATE

    def shown() -> dict[str, Any]:
        return dict(tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0])

    row["auto_merge_held"] = {**SET_OFF, "by": account.id, "task_id": task}
    found = shown()
    assert found["auto_merge_held"] == row["auto_merge_held"]
    assert " - this link was set off by " in found["auto_merge_line"]
    assert f"--task {task} --pr Octo/Repo#5 inherit" in found["auto_merge_line"]
    row["auto_merge_held"] = {**SET_OFF, "kind": "frozen"}
    found = shown()
    assert (found["auto_merge_held"], found["auto_merge_line"]) == (None, "Auto-merge: off (not in effect)")
    row["auto_merge"], row["auto_merge_held"] = {**MERGE, "reason": "rules_release"}, RELEASE
    assert RELEASE_COMMAND in shown()["auto_merge_line"]


def test_the_holder_is_named_by_the_verified_names() -> None:
    """Nothing is read for a link no `off` holds or whose pull request is locked."""
    asked: list[str] = []

    def names(org: str) -> SimpleNamespace:
        asked.append(org)
        return SimpleNamespace(members={PERSON: "Alice"})

    account: Any = SimpleNamespace(names=names)
    base = {"org_id": "org", "task_id": TASK, "repo": PULL[0], "number": PULL[1], "auto_merge": NO_STATE}
    links = [
        {**base, "auto_merge_held": SET_OFF, "auto_merge_line": "x"},
        {**base, "auto_merge_held": None, "auto_merge_line": "x"},
        {**base, "auto_merge_held": CLOSED, "auto_merge_line": "x"},
        {**base, "auto_merge_held": SET_OFF, "auto_merge_line": "x", "repo": None, "number": None},
    ]
    pulls._with_holders(account, links)
    assert asked == ["org"]
    assert "was set off by Alice on" in str(links[0]["auto_merge_line"])
    assert [link["auto_merge_line"] for link in links[1:]] == ["x"] * 3


# --- pr auto-merge ---


def test_pr_auto_merge_sets_the_link(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    code, done = tool.run(
        "pr",
        "auto-merge",
        "--task",
        task,
        "--pr",
        "https://github.com/octo/repo/pull/5",
        "on",
        "--approvals",
        "1",
        "--check",
        "lint",
        "--check",
        "lint",
        "--check",
        "unit",
        "--quiet-minutes",
        "30",
    )
    assert code == 0, done
    conditions = {"github_approvals": 1, "checks": ["lint", "unit"], "quiet_minutes": 30}
    assert bodies(hub, "PUT", "/auto-merge")[-1] == {"setting": "on", "conditions": conditions}
    assert (done["task_id"], done["wg_id"], done["repo"], done["number"]) == (task, wg, "Octo/Repo", 5)
    # the task's page (`agent_platform.weblinks`), from the organization of the link
    assert done["url"] == f"{hub.origin}/o/{private_org(hub, account)}/t/{task}"
    assert done["auto_merge"]["conditions"] == conditions
    # the workgroup's switch is off: the hub has it not in effect, and the tool says so as the hub decided
    assert (done["auto_merge"]["effective"], done["auto_merge_line"]) == (
        False,
        "Auto-merge: on (not in effect) - workgroup_off",
    )
    stored = index(hub).rows[0]
    assert (done["epoch"], done["tag"]) == (stored["epoch"], stored["tag"])
    # switched on for the workgroup with a merge account: in effect, waiting; a bare number names the task's link
    assert tool.run("wg", "auto-merge", "--wg", wg, "--on", "--identity", uuid7())[0] == 0
    done = tool.run("pr", "auto-merge", "--task", task, "--pr", "5", "on")[1]
    assert bodies(hub, "PUT", "/auto-merge")[-1] == {"setting": "on"}
    assert (done["auto_merge"]["effective"], done["auto_merge_line"]) == (True, "Auto-merge: waiting - guard")
    assert tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0]["auto_merge"] == done["auto_merge"]
    for setting in ("off", "inherit"):
        done = tool.run("pr", "auto-merge", "--task", task, "--pr", "Octo/Repo#5", setting)[1]
        assert (done["auto_merge"]["setting"], done["auto_merge"]["effective"]) == (setting, False)


def test_pr_auto_merge_finds_only_the_tasks_link(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    other = new_task(tool, wg, "Other")
    device_link(hub, account, other, "Octo/Repo", 7)

    def refused(*argv: str) -> dict[str, Any]:
        return tool.run("pr", "auto-merge", "--task", task, *argv)[1]

    assert refused("--pr", "Octo/Repo#9", "on")["error"] == "pr_not_linked"
    assert refused("--pr", "9", "on")["error"] == "pr_not_linked"
    elsewhere = refused("--pr", "Octo/Repo#7", "on")
    assert (elsewhere["error"], elsewhere["reason"], elsewhere["tasks"]) == (
        "invalid_argument",
        "linked_elsewhere",
        [other],
    )
    assert refused("--pr", "7", "on")["error"] == "pr_not_linked"  # a bare number names only the task's own links
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 5)
    ambiguous = refused("--pr", "5", "on")
    assert (ambiguous["reason"], ambiguous["repos"]) == ("ambiguous", ["Octo/Other", "Octo/Repo"])
    assert refused("--pr", "nonsense", "on")["reason"] == "pull_request"
    assert refused("--pr", "0", "on")["reason"] == "pull_request"
    assert refused("--pr", "2147483648", "on")["reason"] == "pull_request"
    assert tool.run("pr", "auto-merge", "--task", "x", "--pr", "5", "on")[1]["error"] == "invalid_argument"
    assert tool.run("pr", "auto-merge", "--task", task, "--pr", "5", "maybe")[0] != 0
    for option, value in (("--approvals", "11"), ("--approvals", "-1"), ("--quiet-minutes", "1441")):
        assert refused("--pr", "Octo/Repo#5", "on", option, value)["reason"] == "conditions", option
    many = [word for number in range(21) for word in ("--check", f"c{number}")]
    assert refused("--pr", "Octo/Repo#5", "on", *many)["reason"] == "conditions"
    assert not [r for r in hub.requests if r.method == "PUT" and r.path.endswith("/auto-merge")]


def test_pr_auto_merge_works_for_an_admin_who_only_reads(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """ADR-1660, amendment of 2026-12-29: the tool asks the hub and stands in no admin's way; an archived workgroup
    takes no setting, and a member who only reads is refused."""
    other, bob, org, wg = reader(tool, hub, tmp_path)
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    argv = ("pr", "auto-merge", "--task", task, "--pr", "Octo/Repo#5")
    assert other.run(*argv, "off")[1]["hub_error"] == "forbidden"
    assert tool.run("member", "role", "--org", org, "--user", bob.id, "--role", "admin")[1]["ok"] is True
    state = hub.orgs[org].log.state
    assert (state.is_admin(bob.id), state.can_write_wg(bob.id, wg)) == (True, False)
    code, done = other.run(*argv, "off")
    assert (code, done["auto_merge"]["setting"]) == (0, "off")
    hub.append(org, account, [{"type": "wg_archive", "wg": wg}])
    assert other.run(*argv, "inherit")[1]["hub_error"] == "forbidden"


def test_pr_auto_merge_refusals_of_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    path = f"/v1/workgroups/{wg}/pr-links/{link['epoch']}/{link['tag']}/auto-merge"
    hub.hooks[("PUT", path)] = lambda body, request: (403, {"error": "forbidden"})
    refused = tool.run("pr", "auto-merge", "--task", task, "--pr", "Octo/Repo#5", "on")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    hub.hooks[("PUT", path)] = lambda body, request: (200, {**MERGE, "reason": "because"})
    assert tool.run("pr", "auto-merge", "--task", task, "--pr", "Octo/Repo#5", "on")[1]["reason"] == "response_invalid"
    with pytest.raises(PlatformError) as caught:
        automerge.pr_auto_merge(None, task, "5", "auto", None)  # type: ignore[arg-type]
    assert caught.value.fields["reason"] == "setting"


def test_conditions_of() -> None:
    assert automerge.conditions_of(None, None, None) is None
    assert automerge.conditions_of(None, [], None) is None
    assert automerge.conditions_of(0, None, 0) == {"github_approvals": 0, "quiet_minutes": 0}
    assert automerge.conditions_of(None, ["b", "a", "b"], None) == {"checks": ["b", "a"]}


# --- wg auto-merge ---


def test_wg_auto_merge_shows_and_sets(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    shown = tool.run("wg", "auto-merge", "--wg", wg)[1]
    assert shown == {"ok": True, "wg_id": wg, "enabled": False, "identity_id": None, "set_by": None, "set_at": None}
    on = tool.run("wg", "auto-merge", "--wg", wg, "--on")[1]
    assert (on["enabled"], on["identity_id"], on["set_by"]) == (True, None, account.id)
    identity = uuid7()
    named = tool.run("wg", "auto-merge", "--wg", wg, "--identity", identity)[1]
    assert (named["enabled"], named["identity_id"]) == (True, identity)
    off = tool.run("wg", "auto-merge", "--wg", wg, "--off")[1]
    assert (off["enabled"], off["identity_id"]) == (False, identity)
    both = tool.run("wg", "auto-merge", "--wg", wg, "--on", "--no-identity")[1]
    assert (both["enabled"], both["identity_id"]) == (True, None)
    assert bodies(hub, "PUT", f"/v1/workgroups/{wg}/auto-merge") == [
        {"enabled": True, "identity_id": None},
        {"enabled": True, "identity_id": identity},
        {"enabled": False, "identity_id": identity},
        {"enabled": True, "identity_id": None},
    ]
    # both values given: no read first
    reads = len(bodies(hub, "GET", f"/v1/workgroups/{wg}/auto-merge"))
    tool.run("wg", "auto-merge", "--wg", wg, "--off", "--identity", identity)
    assert len(bodies(hub, "GET", f"/v1/workgroups/{wg}/auto-merge")) == reads


def test_wg_auto_merge_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    assert tool.run("wg", "auto-merge", "--wg", "x")[1]["error"] == "invalid_argument"
    assert tool.run("wg", "auto-merge", "--wg", wg, "--identity", "x")[1]["error"] == "invalid_argument"
    assert tool.run("wg", "auto-merge", "--wg", wg, "--on", "--off")[0] != 0
    assert tool.run("wg", "auto-merge", "--wg", wg, "--identity", uuid7(), "--no-identity")[0] != 0
    with pytest.raises(PlatformError):
        automerge.wg_auto_merge(None, wg, None, uuid7(), True)  # type: ignore[arg-type]
    path = f"/v1/workgroups/{wg}/auto-merge"
    hub.hooks[("PUT", path)] = lambda body, request: (403, {"error": "forbidden"})
    refused = tool.run("wg", "auto-merge", "--wg", wg, "--on", "--no-identity")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    for answer in (
        {"enabled": "yes", "identity_id": None, "set_by": None, "set_at": None},
        {"enabled": True, "identity_id": 1, "set_by": None, "set_at": None},
        {"enabled": True, "identity_id": None, "set_by": 1, "set_at": None},
        {"enabled": True, "identity_id": None, "set_by": None, "set_at": 1},
        {"enabled": True},
    ):

        def served(body: Any, request: Any, answer: dict[str, Any] = answer) -> tuple[int, Any]:
            return 200, answer

        hub.hooks[("GET", path)] = served
        assert tool.run("wg", "auto-merge", "--wg", wg)[1]["reason"] == "response_invalid", answer


# --- wg merge-orders (ADR-1433) ---


def _order(**changes: Any) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": uuid7(),
        "person_id": uuid7(),
        "repo": "octo/repo",
        "base": "develop",
        "until": None,
        "set_by": uuid7(),
        "set_at": "2026-12-16T20:00:00.000Z",
        "ended_by": None,
        "ended_at": None,
    }
    return {**found, **changes}


def test_wg_merge_orders_lists_sets_and_ends(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    path = f"/v1/workgroups/{wg}/merge-orders"
    stored = _order()
    ended = {**stored, "ended_by": account.id, "ended_at": "2026-12-16T21:00:00.000Z"}
    hub.hooks[("GET", path)] = lambda body, request: (200, {"orders": [stored], "cut": True})
    hub.hooks[("POST", path)] = lambda body, request: (200, stored)
    hub.hooks[("POST", f"{path}/{stored['id']}/end")] = lambda body, request: (200, ended)
    assert tool.run("wg", "merge-orders", "--wg", wg)[1] == {"ok": True, "wg_id": wg, "orders": [stored], "cut": True}
    person = str(stored["person_id"])
    found = tool.run("wg", "merge-orders", "--wg", wg, "--person", person, "--repo", "Octo/Repo")[1]
    assert found == {"ok": True, "wg_id": wg, "order": stored}
    tool.run(
        "wg", "merge-orders", "--wg", wg, "--person", person, "--repo", "Octo/Repo", "--base", "next",
        "--until", "2027-01-01T00:00:00.000Z",
    )  # fmt: skip
    assert bodies(hub, "POST", path) == [
        {"person_id": person, "repo": "Octo/Repo"},
        {"person_id": person, "repo": "Octo/Repo", "base": "next", "until": "2027-01-01T00:00:00.000Z"},
    ]
    assert tool.run("wg", "merge-orders", "--wg", wg, "--end", stored["id"])[1] == {
        "ok": True,
        "wg_id": wg,
        "order": ended,
    }


def test_wg_merge_orders_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    person = uuid7()
    for args in (
        ("--wg", "x"),
        ("--wg", wg, "--person", person),
        ("--wg", wg, "--repo", "octo/repo"),
        ("--wg", wg, "--person", "x", "--repo", "octo/repo"),
        ("--wg", wg, "--end", "x"),
        ("--wg", wg, "--person", person, "--repo", "octo/repo", "--end", uuid7()),
    ):
        assert tool.run("wg", "merge-orders", *args)[1]["error"] == "invalid_argument", args
    path = f"/v1/workgroups/{wg}/merge-orders"
    hub.hooks[("POST", path)] = lambda body, request: (403, {"error": "mode_needs_instruction"})
    refused = tool.run("wg", "merge-orders", "--wg", wg, "--person", person, "--repo", "octo/repo")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "mode_needs_instruction")
    answers: tuple[Any, ...] = (
        [],
        {"orders": "x", "cut": False},
        {"orders": [], "cut": False, "more": 1},
        {"orders": []},
        {"orders": [], "cut": 1},
        {"orders": [{"id": "x"}], "cut": False},
        {"orders": [_order(repo=1)], "cut": False},
        {"orders": [_order(until=1)], "cut": False},
    )
    for answer in answers:

        def served(body: Any, request: Any, answer: Any = answer) -> tuple[int, Any]:
            return 200, answer

        hub.hooks[("GET", path)] = served
        assert tool.run("wg", "merge-orders", "--wg", wg)[1]["reason"] == "response_invalid", answer
