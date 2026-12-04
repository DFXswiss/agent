"""`repos list|allow|disallow` and `wg settings` against the hub double: the `settings.workgroup` event sealed for the
workgroup, the newest verified one wins, the contract's limits, and the write right."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_platform import wgsettings
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import body_json
from agent_runner.crypto.event import new_header, seal_event
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

from .conftest import Tool
from .hubfake import HubFake, User, now_ms_text
from .seeding import default_wg, private_org, reader


def own_event(hub: HubFake, user: User, wg: str, body: object) -> None:
    """A `settings.workgroup` event of the user written by another client."""
    org = private_org(hub, user)
    log = hub.orgs[org].log
    header = new_header(
        id=uuid7(),
        org=org,
        scope=WG,
        scope_id=wg,
        epoch=log.state.epoch(WG, wg),
        author=user.id,
        kind=wgsettings.KIND,
        ts=now_ms_text(),
        lh=log.head.seq,
        wg=wg,
    )
    hub.store_event(wg, seal_event(hub.org_key(org, user, WG, wg), header, body_json(body), user.identity.sig))


def test_repository_list(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    listed = tool.run("repos", "list", "--wg", wg)[1]
    assert (listed["repositories"], listed["all_repositories_allowed"], listed["seq"]) == ([], True, 0)
    code, allowed = tool.run("repos", "allow", "--wg", wg, "--repo", "Acme/App", "--repo", " acme/app ")
    assert code == 0, allowed
    assert (allowed["repositories"], allowed["changed"], allowed["all_repositories_allowed"]) == (
        ["acme/app"],
        True,
        False,
    )
    assert b"acme/app" not in b"".join(hub.bodies)
    assert hub.events[wg][-1]["event"]["header"]["kind"] == "settings.workgroup"
    assert tool.run("repos", "allow", "--wg", wg, "--repo", "acme/app")[1]["changed"] is False
    tool.run("repos", "allow", "--wg", wg, "--repo", "acme/lib")
    assert tool.run("repos", "list", "--wg", wg)[1]["repositories"] == ["acme/app", "acme/lib"]
    removed = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/app", "--repo", "acme/none")[1]
    assert (removed["repositories"], removed["changed"]) == (["acme/lib"], True)
    assert tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/lib")[1]["all_repositories_allowed"] is True
    # the other settings stay as they were
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert shown["settings"]["protected_branches"] == list(wgsettings.DEFAULT_PROTECTED)
    for argv in (("--repo", "no slash"), ("--repo", "a" * 40 + "/b"), ()):
        assert tool.run("repos", "allow", "--wg", wg, *argv)[1]["error"] == "invalid_argument", argv
    many = [arg for index in range(wgsettings.MAX_REPOSITORIES + 1) for arg in ("--repo", f"acme/r{index}")]
    assert tool.run("repos", "allow", "--wg", wg, *many)[1]["reason"] == "too_many"
    assert tool.run("repos", "list", "--wg", "x")[1]["error"] == "invalid_argument"
    assert tool.run("repos", "list", "--wg", uuid7())[1]["error"] == "no_org"


def test_workgroup_settings(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["status"], shown["settings"], shown["writable"]) == ("none", wgsettings.DEFAULTS, True)
    code, saved = tool.run(
        "wg",
        "settings",
        "--wg",
        wg,
        "--protected-branch",
        "main",
        "--protected-branch",
        "release/*",
        "--protected-branch",
        "main",
        "--pr-draft-default",
        "false",
    )
    assert code == 0, saved
    expected = {"repositories": [], "protected_branches": ["main", "release/*"], "pr_draft_default": False}
    assert (saved["status"], saved["settings"], saved["author"]) == ("set", expected, account.id)
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["status"], shown["settings"], shown["seq"]) == ("set", expected, saved["seq"])
    assert tool.run("wg", "settings", "--wg", wg, "--pr-draft-default", "true")[1]["settings"]["pr_draft_default"]
    only = tool.run("wg", "settings", "--wg", wg, "--protected-branch", "main")[1]["settings"]
    assert (only["protected_branches"], only["pr_draft_default"]) == (["main"], True)
    # events of another scope that a hub hands over are left out
    org_events = hub.events[private_org(hub, account)]
    hub.hooks[("GET", f"/v1/scopes/{wg}/events")] = lambda body, request: (
        200,
        {"events": org_events, "next_after": None},
    )
    foreign = tool.run("wg", "settings", "--wg", wg)[1]
    assert (foreign["status"], foreign["unverified"]) == ("none", len(org_events))
    del hub.hooks[("GET", f"/v1/scopes/{wg}/events")]
    assert tool.run("wg", "settings", "--wg", wg, "--protected-branch", "bad branch")[1]["reason"] == "pattern_invalid"
    many = [arg for index in range(wgsettings.MAX_PATTERNS + 1) for arg in ("--protected-branch", f"b{index}")]
    assert tool.run("wg", "settings", "--wg", wg, *many)[1]["reason"] == "too_many"
    # a newer event whose body breaks the contract: invalid, the defaults apply
    own_event(hub, account, wg, {"repositories": ["Not Lower/Case"], "protected_branches": [], "pr_draft_default": 1})
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["status"], shown["settings"]) == ("invalid", wgsettings.DEFAULTS)
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "pr_draft_default": "yes"})
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": ["x"]})
    own_event(hub, account, wg, ["not", "an", "object"])
    assert tool.run("wg", "settings", "--wg", wg)[1]["status"] == "invalid"
    # without the workgroup key every event is locked; a save cannot be sealed
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["scope"] != "wg"]
    assert tool.run("wg", "settings", "--wg", wg)[1]["status"] == "none"
    assert tool.run("repos", "allow", "--wg", wg, "--repo", "acme/app")[1]["reason"] == "epoch_stale"


def test_settings_need_write_access(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, _bob, _org, wg = reader(tool, hub, tmp_path)
    assert tool.run("repos", "allow", "--wg", wg, "--repo", "acme/app")[1]["changed"] is True
    shown = other.run("repos", "list", "--wg", wg)[1]
    assert shown["repositories"] == ["acme/app"]
    assert other.run("wg", "settings", "--wg", wg)[1]["writable"] is False
    assert other.run("repos", "allow", "--wg", wg, "--repo", "acme/lib")[1]["error"] == "no_write_access"


def test_answers_must_name_the_event(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    answers: list[Any] = [{"results": []}, {"results": [{"id": "x"}]}, {"results": "x"}]
    for answer in answers:

        def fixed(body: Any, request: Any, answer: Any = answer) -> tuple[int, Any]:
            return 200, answer

        hub.hooks[("POST", "/v1/events")] = fixed
        assert tool.run("repos", "allow", "--wg", wg, "--repo", "acme/app")[1]["reason"] == "response_invalid"

    def wrong_seq(body: Any, request: Any) -> tuple[int, Any]:
        event = body["events"][0]["event"]
        return 200, {"results": [{"id": event["header"]["id"], "scope_seq": True}]}

    hub.hooks[("POST", "/v1/events")] = wrong_seq
    assert tool.run("repos", "allow", "--wg", wg, "--repo", "acme/app")[1]["reason"] == "response_invalid"
    assert wgsettings.check_body({**wgsettings.DEFAULTS, "repositories": "x"}) is None


def test_workgroup_rename(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    other, _bob, org, wg = reader(tool, hub, tmp_path)
    code, renamed = tool.run("wg", "rename", "--wg", wg, "--name", "  Research and Development ")
    assert code == 0, renamed
    assert renamed["name"] == "Research and Development"
    listed = {row["wg_id"]: row["name"] for row in tool.run("wg", "list", "--org", org)[1]["workgroups"]}
    assert listed[wg] == "Research and Development"
    assert other.run("wg", "rename", "--wg", wg, "--name", "Mine")[1]["error"] == "not_admin"
    assert tool.run("wg", "rename", "--wg", wg, "--name", " ")[1]["error"] == "invalid_argument"
    hub.wraps[:] = [wrap for wrap in hub.wraps if wrap["scope"] != "org" or wrap["recipient_id"] != account.id]
    assert tool.run("wg", "rename", "--wg", wg, "--name", "X")[1]["reason"] == "epoch_stale"


def test_merge_criteria_and_separate_duties(tool: Tool, hub: HubFake, account: User) -> None:
    """KOR-51 (ADR-094 sections 5 and 6): optional, off by default, set one by one."""
    wg = default_wg(hub, account)
    code, saved = tool.run(
        "wg",
        "settings",
        "--wg",
        wg,
        "--merge-verdicts",
        "1",
        "--merge-checks-green",
        "true",
        "--separate-duties",
        "true",
    )
    assert code == 0, saved
    assert saved["settings"]["merge_criteria"] == {"passed_verdicts": 1, "checks_green": True}
    assert saved["settings"]["separate_duties"] is True
    more = tool.run(
        "wg",
        "settings",
        "--wg",
        wg,
        "--merge-verdict-profile",
        "qa",
        "--merge-approvals",
        "2",
        "--separate-duties",
        "false",
    )[1]["settings"]
    assert more["merge_criteria"] == {
        "passed_verdicts": 1,
        "checks_green": True,
        "verdict_profile": "qa",
        "github_approvals": 2,
    }
    assert more["separate_duties"] is False
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["status"], shown["settings"]["merge_criteria"]["verdict_profile"]) == ("set", "qa")
    assert tool.run("wg", "settings", "--wg", wg, "--merge-verdicts", "-1")[1]["reason"] == "count_invalid"
    assert tool.run("wg", "settings", "--wg", wg, "--merge-verdict-profile", "Bad")[1]["reason"] == "profile_invalid"
    bads: list[dict[str, Any]] = [
        {"merge_criteria": []},
        {"merge_criteria": {"other": 1}},
        {"merge_criteria": {"passed_verdicts": True}},
        {"merge_criteria": {"verdict_profile": "Bad"}},
        {"merge_criteria": {"checks_green": 1}},
        {"separate_duties": "yes"},
        {"unsigned_commits": "yes"},
    ]
    for bad in bads:
        assert wgsettings.check_body({**wgsettings.DEFAULTS, **bad}) is None, bad
    assert wgsettings.merge_settings({"repositories": []}, {}) == {"repositories": []}


def test_unsigned_commits_on_request(tool: Tool, hub: HubFake, account: User) -> None:
    """FIX-03: off by default; set and cleared with `--unsigned-commits`, the other settings kept."""
    wg = default_wg(hub, account)
    assert "unsigned_commits" not in tool.run("wg", "settings", "--wg", wg)[1]["settings"]
    code, saved = tool.run("wg", "settings", "--wg", wg, "--unsigned-commits", "true")
    assert code == 0, saved
    assert saved["settings"]["unsigned_commits"] is True
    assert wgsettings.check_body(saved["settings"]) == saved["settings"]
    cleared = tool.run("wg", "settings", "--wg", wg, "--unsigned-commits", "false")[1]
    assert cleared["settings"]["unsigned_commits"] is False
    assert cleared["settings"]["pr_draft_default"] is True


def test_fixed_tasks_of_repositories(tool: Tool, hub: HubFake, account: User) -> None:
    """CI-02: none by default; set, replaced and removed per repository with `--fixed-task`, the other settings kept."""
    wg = default_wg(hub, account)
    task, other = uuid7(), uuid7()
    assert "fixed_tasks" not in tool.run("wg", "settings", "--wg", wg)[1]["settings"]
    code, saved = tool.run(
        "wg", "settings", "--wg", wg, "--fixed-task", f"Acme/App={task}", "--fixed-task", f"acme/lib= {task} "
    )
    assert code == 0, saved
    assert saved["settings"]["fixed_tasks"] == {"acme/app": task, "acme/lib": task}
    assert wgsettings.check_body(saved["settings"]) == saved["settings"]
    assert b"acme/app" not in b"".join(hub.bodies)
    changes = ("--fixed-task", f"acme/app={other}", "--fixed-task", "acme/lib=", "--pr-draft-default", "false")
    changed = tool.run("wg", "settings", "--wg", wg, *changes)[1]["settings"]
    assert (changed["fixed_tasks"], changed["pr_draft_default"]) == ({"acme/app": other}, False)
    assert tool.run("wg", "settings", "--wg", wg)[1]["settings"]["fixed_tasks"] == {"acme/app": other}
    removed = tool.run("wg", "settings", "--wg", wg, "--fixed-task", "acme/app=", "--fixed-task", "acme/none=")[1]
    assert "fixed_tasks" not in removed["settings"]
    assert removed["settings"]["pr_draft_default"] is False
    assert tool.run("wg", "settings", "--wg", wg, "--fixed-task", "acme/app")[1]["reason"] == "fixed_task_invalid"
    for item in (f"acme/app={task.upper()}", "acme/app=ci-task"):
        answer = tool.run("wg", "settings", "--wg", wg, "--fixed-task", item)[1]
        assert (answer["error"], "reason" in answer) == ("invalid_argument", False), item
    assert tool.run("wg", "settings", "--wg", wg, "--fixed-task", f"no slash={task}")[1]["reason"] == "repo_invalid"
    many = [f"acme/r{index}={task}" for index in range(wgsettings.MAX_REPOSITORIES + 1)]
    assert wgsettings.fixed_task_settings({}, many[:2]) == {"fixed_tasks": {"acme/r0": task, "acme/r1": task}}
    with pytest.raises(PlatformError) as refused:
        wgsettings.fixed_task_settings({}, many)
    assert (refused.value.code, refused.value.fields) == ("invalid_argument", {"reason": "too_many"})
    bads: list[Any] = [
        [],
        {"Acme/App": task},
        {"acme/app": "ci-task"},
        {"acme/app": 7},
        {f"acme/r{index}": task for index in range(wgsettings.MAX_REPOSITORIES + 1)},
    ]
    for bad in bads:
        assert wgsettings.check_body({**wgsettings.DEFAULTS, "fixed_tasks": bad}) is None, bad
