"""`pr list|show|link|unlink|fix-conflicts` (KOR-48, ADR-084 sections 1-3 and 6, 11-agent-access.md section 8.4)
against the hub double: the sealed pull-request index opened and checked on this computer, the state of a pull request
read from the hub alone (ADR-1137, ADR-1316 work package P2: the hub's row of a core repository's pull request, its
reader and what it could not read - never a device), and the fixed platform instruction sent as an ordinary prompt;
the instruction is the same text as the web client's `web/src/core/pulls/instruction.ts`."""

from __future__ import annotations

import base64
import json
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from agent_platform import involvement, pulls, pullstate, tickets
from agent_platform import state as tool_state
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_runner.crypto import context as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

from .conftest import Tool
from .fakes import pulls as pulls_fake
from .fakes.pulls import READ_AT, core_pull, device_link, index, keep_core
from .hubfake import HubFake, User
from .seeding import assign_device, new_task, reader
from .test_admit import paired, team

REPO_ROOT = Path(__file__).resolve().parents[3]
INSTRUCTION_TS = REPO_ROOT / "web" / "src" / "core" / "pulls" / "instruction.ts"
FIXTURES = REPO_ROOT / "contracts" / "fixtures" / "api"
SHARED = FIXTURES / "workgroup-pr-links.response" / "valid" / "outcomes.json"
"""The links of one task with their outcomes (contracts/changes/PR-LINKS.md)."""
COUNTS = FIXTURES / "task-get.response" / "valid" / "pr-links.json"
FIXTURE_WG = "01930033-0000-7000-8000-000000000003"
_VECTOR_KEY = json.loads((REPO_ROOT / "contracts" / "vectors" / "context.json").read_text())["workgroup_key"]
FIXTURE_KEY = base64.urlsafe_b64decode(_VECTOR_KEY + "=" * (-len(_VECTOR_KEY) % 4))
"""The workgroup key the shared fixture's links are sealed under."""
JS_STRING = re.compile(r"'((?:\\.|[^'\\])*)'|\"((?:\\.|[^\"\\])*)\"|`((?:\\.|[^`\\])*)`")
RESET = "2026-12-15T11:00:00.000Z"
"""When GitHub resets the budget of a throttled reader of the hub."""


def setup(tool: Tool, hub: HubFake, user: User) -> tuple[str, str, str, str]:
    """`(org, wg, device, task)`: a device of the default workgroup and a task in it."""
    org, wg, device = assign_device(tool, hub, user)
    return org, wg, device, new_task(tool, wg)


def device_requests(hub: HubFake) -> list[str]:
    """The paths of every device request the tool created or asked a device for: none, ever (ADR-1316)."""
    return [r.path for r in hub.requests if r.path.startswith(("/v1/device-requests", "/v1/me/devices"))]


def core_paths(hub: HubFake) -> list[str]:
    """The paths of every read of the hub's core pull requests (ADR-1137 routes)."""
    return [r.path for r in hub.requests if "/pulls" in r.path and r.path.startswith("/v1/orgs/")]


# --- the instruction ---


def test_instruction_is_the_fixed_text() -> None:
    """The text v2 itself is checked in `test_auto_fix.py` (ADR-1088 section 9)."""
    assert pulls.instruction("Octo/Repo", 5).startswith('Platform instruction "fix merge conflicts" (v3, priority 1)')
    assert not pulls.instruction("a/b", 1).endswith("\n")


def test_instruction_equals_the_web_clients_text() -> None:
    assert INSTRUCTION_TS.exists(), f"the web client's instruction is missing: {INSTRUCTION_TS}"
    source = INSTRUCTION_TS.read_text(encoding="utf-8")
    version = re.search(r"export const INSTRUCTION_VERSION = (\d+);", source)
    assert version is not None
    assert version.group(1) == str(pulls.INSTRUCTION_VERSION)
    array = source.split("return [", 1)[1].split("].join('\\n')", 1)[0]
    lines = []
    for match in JS_STRING.finditer(array):
        single, double, template = match.groups()
        text = (single if single is not None else double if double is not None else template).replace("\\'", "'")
        lines.append(
            text.replace("${INSTRUCTION_VERSION}", str(pulls.INSTRUCTION_VERSION))
            .replace("${repo}", "{repo}")
            .replace("${number}", "{number}")
        )
    assert "\n".join(lines) == pulls.INSTRUCTION


# --- addresses and states ---


@pytest.mark.parametrize(
    ("text", "pull"),
    [
        ("https://github.com/Octo/Repo/pull/5", ("Octo/Repo", 5)),
        ("  https://www.github.com/octo/re.po/pull/12/files?x=1#y ", ("octo/re.po", 12)),
        ("HTTPS://GITHUB.COM/a-b/c_d/pull/7#discussion", ("a-b/c_d", 7)),
        ("Octo/Repo#2147483647", ("Octo/Repo", 2147483647)),
    ],
)
def test_addresses(text: str, pull: tuple[str, int]) -> None:
    assert pulls.parse_ref(text) == pull


@pytest.mark.parametrize(
    "text",
    [
        "Octo/Repo#2147483648",
        "Octo/Repo#0",
        "octo/..#1",
        "octo/.#1",
        "http://github.com/a/b/pull/1",
        "https://github.com/a/b/issues/1",
        "o_x/r#1",
        "a/b",
        "",
    ],
)
def test_addresses_refused(text: str) -> None:
    with pytest.raises(PlatformError) as refused:
        pulls.parse_ref(text)
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "pull_request")


def row(**changes: Any) -> dict[str, Any]:
    """A row of the hub's core pull requests as far as the tool reads it: an open conflict, changed by `changes`."""
    return {
        "repo": "octo/repo",
        "number": 5,
        "state": "open",
        "draft": False,
        "head": "feature/login",
        "head_sha": "a" * 40,
        "mergeable": "conflict",
        "mergeable_current": True,
        "read_at": READ_AT,
    } | changes


def test_the_hubs_rows() -> None:
    """The tool reads the fields of `pullstate.PULL_KEYS` of the hub's row and nothing else decides its state."""
    assert pullstate.valid_pull(row())
    assert pullstate.valid_pull(row(read_at=None, mergeable=None, extra="kept"))
    for wrong in (
        {"repo": 5},
        {"number": "5"},
        {"number": True},
        {"state": "dirty"},
        {"draft": "no"},
        {"head": None},
        {"head_sha": 5},
        {"mergeable": "dirty"},
        {"mergeable_current": None},
        {"read_at": 5},
    ):
        assert not pullstate.valid_pull(row(**wrong)), wrong
    assert not pullstate.valid_pull("x")
    assert not pullstate.valid_pull({k: v for k, v in row().items() if k != "mergeable"})
    for changes, merge, fix in (
        ({}, "conflict", True),
        ({"mergeable": "clean"}, "clean", False),
        ({"mergeable": None}, "checking", False),
        # a conflict that is not current for the head and base (GitHub computes it again): checking, not fixable
        ({"mergeable_current": False}, "checking", False),
        ({"mergeable": "clean", "mergeable_current": False}, "checking", False),
        ({"state": "merged"}, "merged", False),
        ({"state": "closed", "mergeable": "conflict"}, "closed", False),
    ):
        assert (pullstate.merge_state(row(**changes)), pullstate.fixable(row(**changes))) == (merge, fix), changes
    assert pullstate.fixable(None) is False


def summary_entry(**changes: Any) -> dict[str, Any]:
    reader = {"state": "ok", "reconcile_seconds": 60, "reset_at": None}
    return {"repo": "Octo/Repo", "read_error": None, "read_at": READ_AT, "reader": reader} | changes


def test_the_hubs_repositories_and_the_line_that_names_the_state() -> None:
    """Each answer names `state_source: hub`, the hub's reader and what it could not read (ADR-1316: loud, never an
    opaque `upstream_error`)."""
    name, kept = pullstate._repo(summary_entry())  # type: ignore[misc]
    assert (name, kept) == (
        "octo/repo",
        {"reader": "ok", "reset_at": None, "reconcile_seconds": 60, "read_error": None, "read_at": READ_AT},
    )
    throttled = {"state": "throttled", "reconcile_seconds": None, "reset_at": RESET}
    assert pullstate._repo(summary_entry(reader=throttled))[1]["reset_at"] == RESET  # type: ignore[index]
    for wrong in (
        {"repo": None},  # an alias the hub could not map names no pull request
        {"reader": "ok"},
        {"reader": {"state": "busy"}},
        {"reader": {"state": "ok", "reset_at": 5}},
        {"reader": {"state": "ok", "reconcile_seconds": True}},
        {"read_error": "gone"},
        {"read_at": 5},
    ):
        assert pullstate._repo(summary_entry(**wrong)) is None, wrong
    assert pullstate._repo("x") is None
    ok = cast(dict[str, Any], kept)
    found = pullstate.answer("Octo/Repo", 5, ok, row())
    assert found == {
        "pull": row(),
        "merge_state": "conflict",
        "state_source": "hub",
        "state_current": True,
        "status_error": None,
        "hub": ok,
        "state_line": f"state_source: hub, reader: ok (every 60 s), read at {READ_AT}",
    }
    assert pullstate.answer("Octo/Repo", 5, ok, row(mergeable_current=False))["state_current"] is False
    assert pullstate.answer("Octo/Repo", 5, ok, row(state="merged", mergeable_current=False))["state_current"] is True
    # the quota of the hub's GitHub App is used up: the row as the hub last read it, and until when
    held = {**ok, "reader": "throttled", "reset_at": RESET, "reconcile_seconds": None}
    found = pullstate.answer("Octo/Repo", 5, held, row())
    assert (found["merge_state"], found["status_error"]) == ("conflict", "throttled")
    assert found["state_line"] == (
        f"state_source: hub, reader: throttled until {RESET}, read at {READ_AT} (the hub's last read)"
    )
    off = {**ok, "reader": "not_configured", "reconcile_seconds": None}
    assert pullstate.answer("Octo/Repo", 5, off, row())["state_line"] == (
        "state_source: hub, reader: not_configured (the hub has no GitHub App to read with), read at"
        f" {READ_AT} (the hub's last read)"
    )
    refused = pullstate.answer("Octo/Repo", 5, {**ok, "read_error": "not_installed"}, None)
    assert (refused["pull"], refused["merge_state"], refused["status_error"]) == (None, None, "not_installed")
    assert refused["state_line"] == (
        "state_source: hub, reader: ok (every 60 s), GitHub error: not_installed (the hub's GitHub App is not installed"
        " on it), the hub holds no row of Octo/Repo#5 (no such pull request, or not read yet)"
    )
    missing = pullstate.answer("Octo/Repo", 5, ok, None)
    assert (missing["status_error"], missing["state_current"]) == ("no_row", False)
    outside = pullstate.answer("Other/Repo", 5, None, None)
    assert (outside["status_error"], outside["hub"], outside["state_source"]) == ("not_kept", None, "hub")
    assert outside["state_line"] == (
        "state_source: hub, the hub keeps no state row of Other/Repo this command reads: it reads the core repositories"
        " of this organization alone; `agent-platform pr show` shows what the hub keeps of any other pull request"
    )
    assert set(pullstate.STATUS_ERRORS) >= {"not_kept", "no_row", "throttled", "not_configured", *pullstate.READ_ERRORS}


# --- list and show ---


def test_list_and_show_read_the_state_from_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1316 work package P2: `pr list` (also `--fresh`) and `pr show` take the state of a pull request from the
    hub's row of the core repository alone and never ask a device (the incident of
    `pr show DFXswiss/agent#1190 --fresh`: `upstream_error` from a device whose GitHub quota was used up)."""
    org, wg, _device, task = setup(tool, hub, account)
    first = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    keep_core(hub, org, "Octo/Repo")
    keep_core(hub, org, "Octo/Other")
    core_pull(hub, org, "Octo/Repo", 5)
    core_pull(hub, org, "Octo/Other", 6, mergeable="clean")
    code, listed = tool.run("pr", "list", "--wg", wg)
    assert code == 0, listed
    assert listed["unverified"] == 0
    assert "fresh" not in listed
    assert [(i["repo"], i["number"], i["merge_state"], i["state_source"], i["origin"]) for i in listed["links"]] == [
        ("Octo/Other", 6, "clean", "hub", "device"),
        ("Octo/Repo", 5, "conflict", "hub", "device"),
    ]
    item = listed["links"][1]
    assert (item["org_id"], item["wg_id"], item["task_id"], item["title"]) == (org, wg, task, "Fix the login bug")
    # every link with the page of its task (`agent_platform.weblinks`)
    assert [i["url"] for i in listed["links"]] == [f"{hub.origin}/o/{org}/t/{task}"] * 2
    assert (item["session_id"], item["linked_by"], item["details"], item["status_error"]) == (
        first["session_id"],
        None,
        "available",
        None,
    )
    assert (item["pull"]["head"], item["state_current"], item["hub"]["reader"]) == ("feature/login", True, "ok")
    assert item["state_line"] == f"state_source: hub, reader: ok (every 60 s), read at {READ_AT}"
    assert index(hub).list_queries[-1] == {"limit": "200", "state": "open"}
    # one summary of the organization, the open rows of each repository by one page
    assert index(hub).core_reads == ["summary", "list", "list"]
    assert device_requests(hub) == []
    # --fresh reads the same rows and says why there is nothing fresher than the hub's row
    fresh = tool.run("pr", "list", "--wg", wg, "--fresh")[1]
    assert fresh["fresh"] == pullstate.FRESH_NOTE
    assert [i["merge_state"] for i in fresh["links"]] == ["clean", "conflict"]
    # without the state, by task, by org; --limit cuts the list
    before = len(index(hub).core_reads)
    bare = tool.run("pr", "list", "--task", task, "--no-status")[1]
    assert [i["number"] for i in bare["links"]] == [6, 5]
    assert "pull" not in bare["links"][0]
    assert len(index(hub).core_reads) == before
    by_org = tool.run("pr", "list", "--org", org, "--limit", "1")[1]
    assert (len(by_org["links"]), by_org["limited"]) == (1, {"links": 2})
    assert tool.run("pr", "list", "--org", uuid7())[1]["error"] == "no_org"
    # show: the link with its task and session, the state, whether "Fix conflicts" applies
    code, shown = tool.run("pr", "show", "https://github.com/octo/repo/pull/5")
    assert code == 0, shown
    assert (shown["repo"], shown["number"], shown["merge_state"], shown["fixable"], shown["status_error"]) == (
        "octo/repo",
        5,
        "conflict",
        True,
        None,
    )
    assert (shown["state_source"], shown["state_current"], shown["pull"]["number"]) == ("hub", True, 5)
    assert shown["state_line"] == f"state_source: hub, reader: ok (every 60 s), read at {READ_AT}"
    assert "fresh" not in shown
    assert [(link["task_id"], link["repo"], link["title"]) for link in shown["links"]] == [
        (task, "Octo/Repo", "Fix the login bug")
    ]
    # its row, and whether it merges after Review 1 (ADR-1153), which this hub does not know
    one = f"/v1/orgs/{org}/pulls"
    assert core_paths(hub)[-2:] == [f"{one}/Octo/Repo/5", f"{one}/octo/repo/5/merge-release"]
    assert (shown["merge_release"], shown["merge_release_error"]) == (None, None)
    assert tool.run("pr", "show", "Octo/Repo#5", "--fresh")[1]["fresh"] == pullstate.FRESH_NOTE
    assert "pull" not in tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]
    # a pull request nobody linked: the hub's row in the organizations of the user
    core_pull(hub, org, "Octo/Repo", 9, mergeable=None, mergeable_current=False)
    checking = tool.run("pr", "show", "Octo/Repo#9")[1]
    assert (checking["links"], checking["merge_state"], checking["fixable"], checking["state_current"]) == (
        [],
        "checking",
        False,
        False,
    )
    assert tool.run("pr", "show", "Octo/Repo#9", "--wg", wg)[1]["merge_state"] == "checking"
    assert device_requests(hub) == []


def test_rows_that_do_not_verify_are_left_out(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, _device, task = setup(tool, hub, account)
    other = new_task(tool, wg, "Other")
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Old", 4, sealed=False)
    moved = device_link(hub, account, other, "Octo/Moved", 3)
    moved["task_id"] = task  # a hub that moves a link to another task
    rows = index(hub).rows
    rows.append({**rows[0], "epoch": 99})  # an epoch whose key the user does not hold
    for broken in ({"epoch": True}, {"tag": "short"}, {"task_id": "x"}, {"linked_by": uuid7()}, {"sealed": 5}):
        rows.append({**rows[0], **broken})
    rows.append({**rows[0], "session_id": None, "linked_by": None})
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert listed["unverified"] == 7
    assert [(i["details"], i["repo"], i["number"], i["epoch"]) for i in listed["links"]] == [
        ("locked", None, None, 99),
        ("unavailable", None, None, 1),
        ("available", "Octo/Repo", 5, 1),
    ]
    # a hub that answers rows of another task for this one
    foreign = device_link(hub, account, other, "Octo/Foreign", 8)
    path = f"/v1/workgroups/{wg}/pr-links"
    only = {k: v for k, v in foreign.items() if k != "wg"}
    hub.hooks[("GET", path)] = lambda body, request: (200, {"items": [only], "next_cursor": None})
    assert tool.run("pr", "list", "--task", task, "--no-status")[1] == {
        "ok": True,
        "links": [],
        "unverified": 1,
        "auto_fix_unverified": 0,
        "auto_fix_error": None,
    }
    # nothing to read when no link names a pull request
    old = {k: v for k, v in rows[1].items() if k != "wg"}
    hub.hooks[("GET", path)] = lambda body, request: (200, {"items": [old], "next_cursor": None})
    unread = tool.run("pr", "list", "--wg", wg)[1]["links"][0]
    assert (unread["status_error"], unread["merge_state"], unread["state_line"]) == (None, None, None)
    assert core_paths(hub) == []
    del hub.hooks[("GET", path)]
    # an older runner's link: found by its tag, the details from the address, the state by that address
    keep_core(hub, org, "Octo/Old")
    core_pull(hub, org, "Octo/Old", 4)
    shown = tool.run("pr", "show", "octo/old#4")[1]
    assert [(link["details"], link["repo"]) for link in shown["links"]] == [("unavailable", "octo/old")]
    assert shown["merge_state"] == "conflict"


def test_the_rows_of_a_repository_page_by_page(tool: Tool, hub: HubFake, account: User) -> None:
    """`pr list` reads the open rows of a repository a page at a time (`after` the last one) and every other one by
    itself: one the caller ignores (the list leaves it out) and one that ended on GitHub."""
    org, wg, _device, task = setup(tool, hub, account)
    keep_core(hub, org, "Octo/Repo")
    for number in range(1, 202):
        device_link(hub, account, task, "Octo/Repo", number)
        core_pull(hub, org, "Octo/Repo", number)
    index(hub).core_page = 100
    index(hub).core_ignored.add((org, "octo/repo", 7))
    core_pull(hub, org, "Octo/Repo", 8, state="merged", mergeable=None)
    listed = tool.run("pr", "list", "--wg", wg)[1]
    assert [i["number"] for i in listed["links"]] == list(range(201, 0, -1))
    states = {i["number"]: i["merge_state"] for i in listed["links"]}
    assert (states[7], states[8], {states[n] for n in states if n not in (7, 8)}) == (
        "conflict",
        "merged",
        {"conflict"},
    )
    reads = index(hub).core_reads
    assert reads == ["summary", "list", "list", "pull", "pull"]  # 199 open rows in pages of 100, then 8 and 7
    lists = [r.query for r in hub.requests if r.path == f"/v1/orgs/{org}/pulls"]
    assert [q.get("after") is None for q in lists] == [True, False]
    assert {q["repo"] for q in lists} == {"octo/repo"}
    cursors = [r.query.get("cursor") for r in hub.requests if r.path == f"/v1/workgroups/{wg}/pr-links"]
    assert cursors == [None, "200"]
    # a hub that answers the same page again ends the paging
    first = {"pulls": [core_pull(hub, org, "Octo/Repo", 5)], "more": True, "next": "x"}
    hub.hooks[("GET", f"/v1/orgs/{org}/pulls")] = lambda body, request: (200, first)
    assert len(tool.run("pr", "list", "--wg", wg)[1]["links"]) == 201
    assert [r.query.get("after") for r in hub.requests if r.path == f"/v1/orgs/{org}/pulls"][-2:] == [None, "x"]
    # a hub that answers the same cursor again ends the paging of the links
    hub.hooks[("GET", f"/v1/workgroups/{wg}/pr-links")] = lambda body, request: (
        200,
        {"items": [], "next_cursor": request.query.get("cursor", "x")},
    )
    assert tool.run("pr", "list", "--wg", wg, "--no-status")[1]["links"] == []


def test_the_kept_watch_is_shown_and_decides_nothing(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-608: `watch` of a link (what the device of the task's session last reported) is printed as the hub serves
    it; the state is the hub's own row of the pull request (ADR-1137, ADR-1316), whatever the watch says."""
    org, wg, _device, task = setup(tool, hub, account)
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    kept = device_link(hub, account, task, "Octo/Repo", 5)
    keep_core(hub, org, "Octo/Repo")
    core_pull(hub, org, "Octo/Repo", 5, mergeable="clean")
    watch = {"state": "conflict", "checked_at": recent, "conflict_since": recent, "told_at": recent, "current": True}
    kept["watch"] = watch
    (listed,) = tool.run("pr", "list", "--wg", wg)[1]["links"]
    assert (listed["watch"], listed["merge_state"], listed["state_source"]) == (watch, "clean", "hub")
    shown = tool.run("pr", "show", "Octo/Repo#5")[1]
    assert (shown["watch"], shown["merge_state"], shown["fixable"]) == (watch, "clean", False)
    # a watch that does not have the contract's shape is not printed
    for wrong in ({"state": "dirty"}, {"checked_at": 5}, {"told_at": 5}, {"current": "yes"}):
        kept["watch"] = {**watch, **wrong}
        (found,) = tool.run("pr", "list", "--wg", wg)[1]["links"]
        assert (found["watch"], found["merge_state"]) == (None, "clean"), wrong
    # the open list leaves a link with a kept `merged` out; --all shows it with the hub's row
    kept["watch"] = {**watch, "state": "merged"}
    assert tool.run("pr", "list", "--wg", wg)[1]["links"] == []
    assert tool.run("pr", "list", "--wg", wg, "--all")[1]["links"][0]["merge_state"] == "clean"
    assert device_requests(hub) == []


def test_why_no_session_was_told_is_listed_as_the_hub_says(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-608, amendment of 2026-12-12: `untold` of a link - since when and why no session of the task was told of its
    current conflict, or nobody read it, past the bound - is listed as the hub sends it (the reason is the hub's, the
    tool decides nothing, KONZEPT E-58); a link without it (within the bound, or an older hub) and one that does not
    have the contract's shape list none."""
    _org, wg, _device, task = setup(tool, hub, account)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)  # an older hub's row: no `untold` at all
    shown = {"since": "2026-12-12T14:00:00.000Z", "basis": "conflict", "reason": "device_away"}
    link["untold"] = shown
    found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert (found[5]["untold"], found[6]["untold"]) == (shown, None)
    reason_only = {"since": shown["since"], "reason": shown["reason"]}  # the form before `basis`
    for wrong in (
        None,
        "x",
        {"since": "t"},
        reason_only,
        {**shown, "extra": 1},
        {**shown, "since": 5},
        {**shown, "reason": None},
        {**shown, "basis": 1},
        {**shown, "reason": "reader", "read": "throttled"},
    ):
        link["untold"] = wrong
        found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
        assert found[5]["untold"] is None, wrong
    # ADR-1316 P3, D2 of Review 2: the hub's own reason `reader` with its reader's cause, listed as the hub sends it
    reader = {
        "since": shown["since"],
        "basis": "read",
        "reason": "reader",
        "read": {"source": "hub", "code": "rate_limited", "status": 403, "remaining": 0},
    }
    link["untold"] = reader
    found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert found[5]["untold"] == reader


def test_what_a_merge_left_open_is_listed_as_the_hub_says(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1153: `obligation` of a merged link - "merged, review pending" or "merged, fix pending" - is listed as the
    hub sends it with its line in the web client's words; a met one has no line, and a link without it (an older hub)
    or of another shape lists none. A merged link is no open pull request: plain `pr list` does not list it,
    `pr list --obligations` (`state=obligation`) lists exactly those whose obligation is open, and `pr show` names
    it."""
    _org, wg, _device, task = setup(tool, hub, account)
    ended = "2026-12-14T13:00:00.000Z"
    link = device_link(hub, account, task, "Octo/Repo", 5, outcome="merged", outcome_at=ended)
    # an older hub's row: no `obligation` at all
    device_link(hub, account, task, "Octo/Other", 6, outcome="merged", outcome_at=ended)
    device_link(hub, account, task, "Octo/Open", 7)
    at = "2026-12-14T14:00:00.000Z"
    for state, line in (("review", "Merged, review pending"), ("fix", "Merged, fix pending"), ("met", None)):
        link["obligation"] = {
            "state": state,
            "opened_at": at,
            "fix": {"epoch": 1, "tag": "t"} if state == "met" else None,
        }
        found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--all")[1]["links"]}
        assert (found[5]["obligation"]["state"], found[5]["obligation_line"]) == (state, line)
        assert (found[6]["obligation"], found[6]["obligation_line"]) == (None, None)
        assert [i["number"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]] == [7]
        owed = [i["number"] for i in tool.run("pr", "list", "--wg", wg, "--obligations")[1]["links"]]
        assert owed == ([] if state == "met" else [5])
    assert found[5]["obligation"]["fix"] == {"epoch": 1, "tag": "t"}
    for wrong in (
        None,
        "x",
        {"state": "waived", "opened_at": at, "fix": None},
        {"state": "fix", "opened_at": 5, "fix": None},
        {"state": "fix"},
    ):
        link["obligation"] = wrong
        found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--all")[1]["links"]}
        assert (found[5]["obligation"], found[5]["obligation_line"]) == (None, None), wrong
    link["obligation"] = {"state": "review", "opened_at": at, "fix": "x"}
    shown = tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0]
    assert (shown["obligation"]["fix"], shown["obligation_line"]) == (None, "Merged, review pending")
    assert tool.run("pr", "list", "--wg", wg, "--all", "--obligations")[0] != 0  # one list at a time


def test_the_open_list_and_an_older_hub(tool: Tool, hub: HubFake, account: User) -> None:
    """PR-LIST-OPEN: `pr list` asks the hub for the open links alone (`state=open`) and `--task` reads only that task's
    titles; a hub before it refuses `state` without a pointer and answers every link, a refusal with a pointer fails
    the command."""
    _org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5, outcome="closed", outcome_at="2026-12-05T08:30:00.000Z")
    device_link(hub, account, task, "Octo/Open", 6)
    listed = tool.run("pr", "list", "--task", task)[1]["links"]
    assert [(i["number"], i["title"]) for i in listed] == [(6, "Fix the login bug")]
    assert index(hub).list_queries[-1] == {"limit": "200", "task": task, "state": "open"}
    # a hub without the list's `titles`: `--task` reads only that task's title events
    index(hub).older_titles = True
    assert tool.run("pr", "list", "--task", task)[1]["links"][0]["title"] == "Fix the login bug"
    titles = [r.query for r in hub.requests if r.path == f"/v1/scopes/{wg}/events"]
    assert titles
    assert titles[-1].get("task") == task
    index(hub).older_titles = False
    index(hub).older_list = True
    before = len(index(hub).list_queries)
    older = tool.run("pr", "list", "--wg", wg)[1]["links"]
    assert [i["number"] for i in older] == [6, 5]
    assert index(hub).list_queries[before:] == [{"limit": "200"}]
    index(hub).older_list = False
    path = f"/v1/workgroups/{wg}/pr-links"
    # a hub that refuses `state` with a pointer is no older hub: nothing is read without it
    hub.hooks[("GET", path)] = lambda body, request: (
        (400, {"error": "request_invalid", "detail": {"pointers": ["/state"]}})
        if "state" in request.query
        else (200, {"items": [], "next_cursor": None})
    )
    assert tool.run("pr", "list", "--wg", wg)[1]["hub_error"] == "request_invalid"
    assert tool.run("pr", "list", "--wg", wg, "--all")[1]["links"] == []


def test_a_link_the_hub_knows_no_state_of_is_listed_apart_with_its_reason(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """PULLS-LINK-STATES: plain `pr list` holds the open links alone, `--unknown` those without a known state, each
    with the hub's reason; every link carries the stored state and age, null from a hub before them, whose refusal of
    `state=unknown` lists none."""
    _org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Open", 6).update(state="open", state_reason=None, age="3d")
    device_link(hub, account, task, "Octo/Repo", 5).update(state="unknown", state_reason="not_tied", age=None)
    device_link(hub, account, task, "Octo/Older", 7)

    def states(*options: str) -> list[tuple[int, str | None, str | None, str | None]]:
        links = tool.run("pr", "list", "--wg", wg, "--no-status", *options)[1]["links"]
        return [(i["number"], i["link_state"], i["link_state_reason"], i["link_age"]) for i in links]

    opened, unknown, older = (6, "open", None, "3d"), (5, "unknown", "not_tied", None), (7, None, None, None)
    assert states() == [older, opened]
    assert states("--unknown") == [unknown]
    assert states("--all") == [older, unknown, opened]
    assert tool.run("pr", "list", "--wg", wg, "--unknown", "--all")[0] != 0  # one list at a time
    assert "unknown" not in tool.run("pr", "list", "--wg", wg, "--unknown")[1]
    index(hub).older_states = True
    # an older hub: nothing is listed, and the answer says why
    empty = tool.run("pr", "list", "--wg", wg, "--unknown")[1]
    assert (empty["links"], empty["unknown"]) == ([], pulls.NO_STATES_NOTE)
    assert "unknown" not in tool.run("pr", "list", "--wg", wg)[1]


STALE_PEOPLE = FIXTURES / "workgroup-pr-links.response" / "valid" / "stale-people.json"
"""The first page of an open list with `stale_people` (contracts/changes/PR-STALE-BY-PERSON.md)."""


def test_the_old_open_pull_requests_per_person_as_the_hub_counts_them(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-STALE-BY-PERSON: `pr list --by-person` reads one row of the open list per workgroup and prints the hub's
    `stale_people` with the names of the member directory (null for a person it does not name) and the hub's `stale`;
    without `stale_people` (the switch off, an older hub that refuses `state`) the workgroup's `people` is null; a
    malformed answer is refused (`hub_refused`, `response_invalid`), and `--task`, `--all`, `--obligations`, `--fresh`
    and `--no-status` are refused with it (`invalid_argument`, `by_person`)."""
    org, wg, _device, task = setup(tool, hub, account)
    shared = json.loads(STALE_PEOPLE.read_text())
    named, unnamed = (item["person_id"] for item in shared["stale_people"])
    directory_reads: list[str] = []

    def person_names(_account: Any, place: str) -> dict[str, str]:
        directory_reads.append(place)
        return {named: "Ada"}

    monkeypatch.setattr(tickets, "person_names", person_names)
    path = f"/v1/workgroups/{wg}/pr-links"
    answer: dict[str, Any] = {"value": shared}
    queries: list[dict[str, str]] = []

    def hook(_body: Any, request: Any) -> tuple[int, Any]:
        queries.append(dict(request.query))
        value = answer["value"]
        return (400, {"error": "request_invalid"}) if value is None else (200, value)

    hub.hooks[("GET", path)] = hook
    expected = {
        "org_id": org,
        "wg_id": wg,
        "stale": 3,
        "people": [
            {"person_id": named, "count": 2, "name": "Ada"},
            {"person_id": unnamed, "count": 1, "name": None},
        ],
    }
    assert tool.run("pr", "list", "--wg", wg, "--by-person")[1]["workgroups"] == [expected]
    assert queries == [{"state": "open", "limit": "1"}]
    # the same for every workgroup of the org the user reads, the org's member directory read once for all of them
    other = uuid7()
    hub.hooks[("GET", f"/v1/workgroups/{other}/pr-links")] = hook
    monkeypatch.setattr(pulls, "_readable", lambda _account, _org: [wg, other])
    directory_reads.clear()
    assert tool.run("pr", "list", "--org", org, "--by-person")[1]["workgroups"] == [
        expected,
        {**expected, "wg_id": other},
    ]
    assert directory_reads == [org]
    # no `stale_people`: the switch is off (the figure stays) or the hub is older (it refuses `state`)
    answer["value"] = {key: value for key, value in shared.items() if key != "stale_people"}
    assert tool.run("pr", "list", "--wg", wg, "--by-person")[1]["workgroups"] == [{**expected, "people": None}]
    answer["value"] = None
    assert tool.run("pr", "list", "--wg", wg, "--by-person")[1]["workgroups"] == [
        {"org_id": org, "wg_id": wg, "stale": None, "people": None}
    ]
    # a malformed `stale_people`, or one without the figure it adds up to, is refused
    for wrong in (
        {**shared, "stale_people": {}},
        {**shared, "stale_people": [{"person_id": named, "count": 0}]},
        {**shared, "stale_people": [{"person_id": "nobody", "count": 1}]},
        {**shared, "stale_people": [{"person_id": named, "count": True}]},
        {**shared, "stale_people": [{"person_id": named}]},
        {**shared, "stale_people": ["x"]},
        # a person twice, as the web client refuses it
        {**shared, "stale_people": [{"person_id": named, "count": 2}, {"person_id": named, "count": 1}]},
        {key: value for key, value in shared.items() if key != "counts"},
        {**shared, "counts": {**shared["counts"], "stale": -1}},
    ):
        answer["value"] = wrong
        refusal = tool.run("pr", "list", "--wg", wg, "--by-person")[1]
        assert (refusal["error"], refusal["reason"]) == ("hub_refused", "response_invalid"), wrong
    # a refusal with a pointer is no older hub
    hub.hooks[("GET", path)] = lambda _body, _request: (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/state"]}},
    )
    assert tool.run("pr", "list", "--wg", wg, "--by-person")[1]["hub_error"] == "request_invalid"
    # an option of the list of links is refused, never ignored: the breakdown reads no link and no state
    for refused in (
        ("--task", task),
        ("--wg", wg, "--all"),
        ("--wg", wg, "--obligations"),
        ("--wg", wg, "--fresh"),
        ("--wg", wg, "--no-status"),
    ):
        found = tool.run("pr", "list", *refused, "--by-person")[1]
        assert (found["error"], found["reason"]) == ("invalid_argument", "by_person"), refused


def test_the_old_open_pull_requests_per_person_are_named_from_the_member_directory(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """PR-STALE-BY-PERSON through the real name lookup (`tickets.person_names` over the organization's verified log and
    its sealed `member.name` events): a member admitted with a name is named, a person the directory does not know is
    null."""
    hub.anchor_user(account)
    org = team(tool)
    bob, _bob_tool = paired(hub, tmp_path, "Bob")
    assert tool.run("org", "admit", "--org", org, "--user", bob.id, "--name", "Bob Example")[0] == 0
    stranger = uuid7()
    wg = pulls._readable(Account.open(tool_state.Home.from_env(tool.env)), org)[0]
    answer = {
        "items": [],
        "next_cursor": None,
        "counts": {"open": 3, "conflict": 0, "untold": 0, "waiting": 0, "stale": 3},
        "stale_people": [{"person_id": bob.id, "count": 2}, {"person_id": stranger, "count": 1}],
    }
    hub.hooks[("GET", f"/v1/workgroups/{wg}/pr-links")] = lambda _body, _request: (200, answer)
    found = tool.run("pr", "list", "--org", org, "--by-person")[1]["workgroups"]
    assert found == [
        {
            "org_id": org,
            "wg_id": wg,
            "stale": 3,
            "people": [
                {"person_id": bob.id, "count": 2, "name": "Bob Example"},
                {"person_id": stranger, "count": 1, "name": None},
            ],
        }
    ]


def test_the_listed_tasks_are_named_from_the_hubs_titles_each_verified_once(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-LIST-OPEN: `pr list` names its tasks from the list's `titles` (the newest stored title of each listed task)
    instead of reading every title event of the workgroup; a title verified once is taken from `titles.json` while its
    event is unchanged, a changed one is verified again, `--fresh` verifies every one, and one that does not verify
    names no title and is not kept."""
    _org, wg, _device, task = setup(tool, hub, account)
    other = new_task(tool, wg, "Other work")
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, other, "Octo/Repo", 6)
    opened: list[str] = []
    real = involvement.open_title

    def counted(account_: Any, place: tuple[str, str], task_id: str, item: object) -> str | None:
        opened.append(task_id)
        return real(account_, place, task_id, item)

    monkeypatch.setattr(involvement, "open_title", counted)
    reads = len([r for r in hub.requests if r.path == f"/v1/scopes/{wg}/events"])
    names = {i["number"]: i["title"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert names == {5: "Fix the login bug", 6: "Other work"}
    assert sorted(opened) == sorted([task, other])
    assert len([r for r in hub.requests if r.path == f"/v1/scopes/{wg}/events"]) == reads  # no title read at all
    cache = Path(tool.env["AGENT_PLATFORM_HOME"]) / "titles.json"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    assert "Fix the login bug" in cache.read_text()
    # the same events again: nothing is verified
    opened.clear()
    assert {i["number"]: i["title"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]} == names
    assert opened == []
    # --fresh verifies every one again
    assert {i["title"] for i in tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]} == set(names.values())
    assert sorted(opened) == sorted([task, other])
    # a changed event is another key: verified again; one that does not verify names no title and is not kept
    opened.clear()
    stored = pulls_fake.newest_title(hub, other)
    assert stored is not None
    stored["event"]["ct"] = stored["event"]["ct"][:-4] + "AAAA"
    found = {i["number"]: i["title"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert (found, opened) == ({5: "Fix the login bug", 6: None}, [other])
    assert len(json.loads(cache.read_text())["titles"]) == 2
    # a cache of another form is ignored, one of another mode is refused like every file of the state
    cache.write_text("not json")
    opened.clear()
    found = {i["number"]: i["title"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert (found[5], task in opened) == ("Fix the login bug", True)
    cache.chmod(0o644)
    assert tool.run("pr", "list", "--wg", wg)[1]["error"] == "state_damaged"
    cache.chmod(0o600)
    cache.write_text(json.dumps({"titles": ["x"]}))
    assert tool.run("pr", "list", "--wg", wg)[0] == 0
    # a listed task the hub names no title event for has no title, and nothing is verified for it
    hub.events[wg] = [
        item
        for item in hub.events[wg]
        if not (item["event"]["header"]["kind"] == "task.meta" and item["event"]["header"]["task"] == task)
    ]
    opened.clear()
    found = {i["number"]: i["title"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert (found[5], task in opened) == (None, False)


def test_a_cache_that_cannot_be_written_never_fails_the_list(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1: the title cache is written through a temporary file of its own name, so two `pr list` at once never
    remove each other's file, and a write that fails (`OSError`) costs only the next verification."""
    _org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)

    def broken(self: Any, titles: Any) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patched:
        patched.setattr(tool_state.Home, "save_titles", broken)
        code, listed = tool.run("pr", "list", "--wg", wg)
        assert (code, listed["links"][0]["title"]) == (0, "Fix the login bug")
    home = tool_state.Home(Path(tool.env["AGENT_PLATFORM_HOME"]), "", keychain=False)
    assert not home.titles_file.exists()
    # the write itself: a temporary file of its own name each time, removed when the replace fails, never left behind
    home.save_titles({"a": "one"})
    home.save_titles({"a": "one", "b": "two"})
    assert home.load_titles() == {"a": "one", "b": "two"}
    names: list[str] = []
    real = os.replace

    def failing(source: str, target: Any) -> None:
        names.append(Path(source).name)
        raise OSError("busy")

    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", failing)
        for _ in range(2):
            with pytest.raises(OSError, match="busy"):
                home.save_titles({"c": "three"})
    assert len(set(names)) == 2  # never the same temporary name twice
    assert all(name.startswith(".titles.json.") and name.endswith(".tmp") for name in names)
    assert sorted(path.name for path in home.path.iterdir() if path.name.startswith(".titles")) == []
    assert home.load_titles() == {"a": "one", "b": "two"}
    assert real is os.replace


def test_what_the_hub_could_not_read_is_named(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1316: a read failure is loud. A reader that is `throttled` (the GitHub quota of the hub's App used up) or
    `not_configured` keeps the row as the hub last read it and names the reader's state and its reset time; a
    repository GitHub does not let the hub read names GitHub's error; a repository the hub keeps without that pull
    request says so; one the hub keeps no state row of (`pullstate.NOT_COVERED_LINE`) says that the hub does
    not keep it - and no device reads any of them instead."""
    org, wg, _device, task = setup(tool, hub, account)
    for number, repo in ((1, "Octo/Held"), (2, "Octo/Off"), (3, "Octo/Refused"), (4, "Octo/Empty"), (5, "Else/Where")):
        device_link(hub, account, task, repo, number)
    keep_core(hub, org, "Octo/Held", reader="throttled", reset_at=RESET)
    keep_core(hub, org, "Octo/Off", reader="not_configured")
    keep_core(hub, org, "Octo/Refused", read_error="forbidden")
    keep_core(hub, org, "Octo/Empty")
    core_pull(hub, org, "Octo/Held", 1)
    core_pull(hub, org, "Octo/Off", 2, mergeable="clean")
    found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert {n: (i["merge_state"], i["status_error"], i["state_source"]) for n, i in found.items()} == {
        1: ("conflict", "throttled", "hub"),
        2: ("clean", "not_configured", "hub"),
        3: (None, "forbidden", "hub"),
        4: (None, "no_row", "hub"),
        5: (None, "not_kept", "hub"),
    }
    assert found[1]["state_line"] == (
        f"state_source: hub, reader: throttled until {RESET}, read at {READ_AT} (the hub's last read)"
    )
    assert found[1]["hub"]["reset_at"] == RESET
    assert "GitHub error: forbidden (GitHub refuses the hub's GitHub App)" in found[3]["state_line"]
    assert found[4]["state_line"].endswith(
        "the hub holds no row of Octo/Empty#4 (no such pull request, or not read yet)"
    )
    assert "the hub keeps no state row of Else/Where" in found[5]["state_line"]
    shown = tool.run("pr", "show", "Octo/Held#1")[1]
    assert (shown["merge_state"], shown["status_error"], shown["fixable"]) == ("conflict", "throttled", True)
    shown = tool.run("pr", "show", "Else/Where#5")[1]
    assert (shown["pull"], shown["status_error"], shown["fixable"]) == (None, "not_kept", False)
    assert device_requests(hub) == []


def test_a_pull_request_of_no_kept_repository(tool: Tool, hub: HubFake, account: User) -> None:
    """`pr show` of a pull request nobody linked reads the organizations of the user, the first that keeps its
    repository; an organization whose summary the hub refuses with `404` keeps nothing for the caller; none at all is
    `not_kept`, with no organization to read in as well."""
    org, wg, _device, _task = setup(tool, hub, account)
    second = str(tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")[1]["org_id"])
    keep_core(hub, second, "Octo/Repo")
    core_pull(hub, second, "Octo/Repo", 3, mergeable="clean")
    shown = tool.run("pr", "show", "Octo/Repo#3")[1]
    assert (shown["merge_state"], shown["status_error"]) == ("clean", None)
    assert tool.run("pr", "show", "Octo/Repo#3", "--wg", wg)[1]["status_error"] == "not_kept"
    summary = f"/v1/orgs/{org}/pulls/summary"
    hub.hooks[("GET", summary)] = lambda body, request: (404, {"error": "not_found"})
    assert tool.run("pr", "show", "Octo/Repo#3")[1]["merge_state"] == "clean"
    hub.hooks[("GET", summary)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("pr", "show", "Octo/Repo#3")[1]["hub_error"] == "forbidden"
    del hub.hooks[("GET", summary)]
    # no organization to read in at all
    lonely = pulls._shown_state(cast(Any, None), [], "Octo/Repo", 3)
    assert (lonely["status_error"], lonely["pull"]) == ("not_kept", None)


def answering(answer: object) -> Any:
    """A hook of the hub double that answers `answer`."""
    return lambda body, request: (200, answer)


def test_answers_of_another_form_fail_the_read(tool: Tool, hub: HubFake, account: User) -> None:
    """A summary, list or row of the hub in another form is `response_invalid`; another refusal of a read fails the
    command as the hub answered it."""
    org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)
    keep_core(hub, org, "Octo/Repo")
    core_pull(hub, org, "Octo/Repo", 5)
    paths = {
        "summary": f"/v1/orgs/{org}/pulls/summary",
        "list": f"/v1/orgs/{org}/pulls",
        "pull": f"/v1/orgs/{org}/pulls/Octo/Repo/5",
    }
    for name, answer in (
        ("summary", {"repos": "x"}),
        ("list", {"pulls": [{"number": 5}], "more": False, "next": None}),
        ("list", {"more": False}),
        ("pull", {"repo": "octo/repo"}),
        ("pull", {**core_pull(hub, org, "Octo/Repo", 5), "number": 6}),
        ("pull", {**core_pull(hub, org, "Octo/Repo", 5), "repo": "octo/other"}),
    ):
        hub.hooks[("GET", paths[name])] = answering(answer)
        argv = ("pr", "show", "Octo/Repo#5") if name == "pull" else ("pr", "list", "--wg", wg)
        refused = tool.run(*argv)[1]
        assert (refused["error"], refused["reason"]) == ("hub_refused", "response_invalid"), (name, answer)
        del hub.hooks[("GET", paths[name])]
    hub.hooks[("GET", paths["pull"])] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("pr", "show", "Octo/Repo#5")[1]["hub_error"] == "forbidden"
    # a summary entry of another form is no kept repository
    index(hub).core[org][0]["reader"] = "ok"
    assert tool.run("pr", "show", "Octo/Repo#5")[1]["status_error"] == "not_kept"


# --- link and unlink ---


def test_link_and_unlink(tool: Tool, hub: HubFake, account: User) -> None:  # noqa: PLR0915
    org, wg, _device, task = setup(tool, hub, account)
    other = new_task(tool, wg, "Other")
    code, linked = tool.run("pr", "link", "https://github.com/Octo/Repo/pull/5", "--task", task)
    assert code == 0, linked
    link = linked["link"]
    assert linked["created"] is True
    assert (link["task_id"], link["linked_by"], link["origin"], link["repo"], link["number"]) == (
        task,
        account.id,
        "person",
        "Octo/Repo",
        5,
    )
    assert (link["org_id"], link["wg_id"], link["title"]) == (org, wg, "Fix the login bug")
    url = f"{hub.origin}/o/{org}/t/{task}"  # the page of the linked task (`agent_platform.weblinks`)
    assert link["url"] == url
    assert link["details"] == "available"
    assert b"Octo" not in b"".join(hub.bodies)
    # linked already: reported with its task (and its link), never moved
    again = tool.run("pr", "link", "octo/repo#5", "--task", other)[1]
    assert (again["created"], again["link"]["task_id"], again["link"]["url"]) == (False, task, url)
    # the hub found it linked meanwhile (the lookup missed it): its answer names the task that keeps it
    epoch = hub.orgs[org].log.state.epoch(WG, wg)
    tag = crypto.pr_link_tag(crypto.pr_link_key(hub.org_key(org, account, WG, wg)), "octo/repo", 5)
    single = f"/v1/workgroups/{wg}/pr-links/{epoch}/{tag}"
    hub.hooks[("GET", single)] = lambda body, request: (404, {"error": "not_found"})
    raced = tool.run("pr", "link", "octo/repo#5", "--task", other)[1]
    assert (raced["created"], raced["link"]["task_id"]) == (False, task)
    # the lookup of `pr unlink`: a row that does not verify is no link, another refusal fails the command
    hub.hooks[("GET", single)] = lambda body, request: (200, {"task_id": task, "sealed": None})
    assert tool.run("pr", "unlink", "octo/repo#5")[1]["error"] == "pr_not_linked"
    hub.hooks[("GET", single)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("pr", "unlink", "octo/repo#5")[1]["hub_error"] == "forbidden"
    del hub.hooks[("GET", single)]
    # a row that does not verify is no link (`pr show` reads the link with the involvement, ADR-650)
    involved = f"/v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}"
    broken = {"link": {"task_id": task, "sealed": None}, "involved": [], "tasks": []}
    hub.hooks[("GET", involved)] = lambda body, request: (200, broken)
    shown = tool.run("pr", "show", "octo/repo#5", "--no-status")[1]
    assert (shown["links"], shown["unverified"]) == ([], 1)
    # a lookup the hub refuses otherwise fails the command
    hub.hooks[("GET", involved)] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("pr", "show", "octo/repo#5", "--no-status")[1]["hub_error"] == "forbidden"
    del hub.hooks[("GET", involved)]
    # answers that do not name the pull request just linked
    path = f"/v1/workgroups/{wg}/pr-links"
    stored = {k: v for k, v in index(hub).rows[0].items() if k != "wg"}
    hub.hooks[("POST", path)] = lambda body, request: (
        200,
        {"created": False, "link": {**stored, "tag": (body or {})["tag"]}},
    )
    assert tool.run("pr", "link", "octo/repo#6", "--task", other)[1]["reason"] == "response_invalid"
    hub.hooks[("POST", path)] = lambda body, request: (200, {"created": True, "link": "x"})
    assert tool.run("pr", "link", "octo/repo#6", "--task", other)[1]["reason"] == "response_invalid"
    del hub.hooks[("POST", path)]
    # a device link stays, a person's link goes
    device_link(hub, account, other, "Octo/Repo", 7)
    tool.run("pr", "link", "Octo/Repo#7", "--task", other)  # reported, nothing new
    code, unlinked = tool.run("pr", "unlink", "Octo/Repo#5")
    assert code == 0, unlinked
    assert ([i["task_id"] for i in unlinked["unlinked"]], unlinked["kept"]) == ([task], [])
    assert [i["url"] for i in unlinked["unlinked"]] == [url]
    kept = tool.run("pr", "unlink", "Octo/Repo#7", "--wg", wg)[1]
    assert (kept["unlinked"], [i["origin"] for i in kept["kept"]]) == ([], ["device"])
    assert [i["url"] for i in kept["kept"]] == [f"{hub.origin}/o/{org}/t/{other}"]
    assert tool.run("pr", "unlink", "Octo/Repo#5")[1]["error"] == "pr_not_linked"
    assert tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"] == []


def test_link_refusals(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _org, _wg, _device, task = setup(tool, hub, account)
    assert tool.run("pr", "link", "nonsense", "--task", task)[1]["reason"] == "pull_request"
    assert tool.run("pr", "link", "a/b#1", "--task", "x")[1]["error"] == "invalid_argument"
    # without the key of the workgroup's current epoch nothing is sealed
    with monkeypatch.context() as patch:
        patch.setattr(pulls, "seal_epoch", lambda state, scope, wg: 99)
        assert tool.run("pr", "link", "a/b#1", "--task", task)[1]["reason"] == "epoch_stale"
    # a reader may look, not link
    other, _bob, _org2, read_wg = reader(tool, hub, tmp_path)
    shared = new_task(tool, read_wg, "Shared")
    refused = other.run("pr", "link", "a/b#1", "--task", shared)[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    assert other.run("pr", "show", "a/b#1", "--wg", read_wg, "--no-status")[1]["links"] == []


# --- fix conflicts ---


def test_fix_conflicts_sends_the_instruction(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)
    keep_core(hub, org, "Octo/Repo")
    core_pull(hub, org, "Octo/Repo", 5)
    code, sent = tool.run("pr", "fix-conflicts", "https://github.com/octo/repo/pull/5")
    assert code == 0, sent
    text = pulls.instruction("Octo/Repo", 5)
    assert (sent["task_id"], sent["repo"], sent["instruction"], sent["instruction_version"]) == (
        task,
        "Octo/Repo",
        text,
        3,
    )
    assert (sent["merge_state"], sent["pull"]["mergeable"], sent["status_error"]) == ("conflict", "conflict", None)
    assert sent["state_line"] == f"state_source: hub, reader: ok (every 60 s), read at {READ_AT}"
    assert isinstance(sent["scope_seq"], int)
    shown = tool.run("task", "show", "--task", task)[1]
    assert shown["events"][-1]["body"]["text"] == text
    assert shown["events"][-1]["author"] == account.id
    assert text.encode() not in b"".join(hub.bodies)
    assert device_requests(hub) == []
    # a throttled reader: the conflict as the hub last read it, named as such
    index(hub).core[org][0]["reader"] = {"state": "throttled", "reconcile_seconds": None, "reset_at": RESET}
    held = tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--task", task)[1]
    assert (held["merge_state"], held["status_error"]) == ("conflict", "throttled")


def test_fix_conflicts_needs_a_conflict(tool: Tool, hub: HubFake, account: User) -> None:
    """The hub's row decides (ADR-1316): a pull request without a conflict is `pr_no_conflict`; one the hub holds no
    row of is `pr_state_unavailable` with the reason and the line that names it; no device reads it instead."""
    org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)
    keep_core(hub, org, "Octo/Repo")
    for changes, reason in (
        ({"mergeable": "clean"}, "clean"),
        ({"mergeable": None}, "checking"),
        ({"mergeable_current": False}, "checking"),  # a stale conflict is no conflict to fix (Review 1 of 79eb338)
        ({"state": "closed"}, "closed"),
        ({"state": "merged"}, "merged"),
    ):
        core_pull(hub, org, "Octo/Repo", 5, **changes)
        refused = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
        assert (refused["error"], refused["reason"]) == ("pr_no_conflict", reason), changes
        assert refused["state_line"].startswith("state_source: hub, reader: ok"), changes
    del index(hub).core_pulls[(org, "octo/repo", 5)]
    missing = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (missing["error"], missing["reason"]) == ("pr_state_unavailable", "no_row")
    assert missing["state_line"].endswith("the hub holds no row of Octo/Repo#5 (no such pull request, or not read yet)")
    index(hub).core[org][0]["read_error"] = "not_installed"
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]["reason"] == "not_installed"
    index(hub).core[org].clear()
    outside = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (outside["error"], outside["reason"]) == ("pr_state_unavailable", "not_kept")
    assert "the hub keeps no state row of Octo/Repo" in outside["state_line"]
    # --anyway sends it without a read
    before = len(core_paths(hub))
    anyway = tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--anyway", "--wg", wg)[1]
    assert (anyway["repo"], anyway["pull"], anyway["merge_state"], anyway["state_line"]) == (
        "Octo/Repo",
        None,
        None,
        None,
    )
    assert len(core_paths(hub)) == before
    assert device_requests(hub) == []


# --- PR-LINKS: what the hub knows became of a pull request, and the links of a task on its row ---


def test_the_tool_prints_the_hubs_outcomes_of_the_shared_fixture() -> None:
    """The fixture the hub produces (`tests/platform/hub/contexts/test_pr_links.py`) and the web client renders
    (`web/tests/ui/pull-outcomes.test.tsx`): every link with the outcome as served; a merged or closed one takes it
    as its `merge_state` and is never read (no account is needed for them)."""
    shared = json.loads(SHARED.read_text())
    ring = {(WG, FIXTURE_WG, 1): FIXTURE_KEY}
    items = [pulls.open_row("org", FIXTURE_WG, row["epoch"], row["tag"], row, ring=ring) for row in shared["items"]]
    assert all(item is not None for item in items)
    opened = [item for item in items if item is not None]
    assert [(i["repo"], i["number"], i["details"]) for i in opened] == [
        ("Example-Org/Example-Repo", number, "available") for number in (21, 22, 23, 24)
    ]
    assert [(i["outcome"], i["outcome_at"]) for i in opened] == [
        (r["outcome"], r["outcome_at"]) for r in shared["items"]
    ]
    ended = opened[:2]
    pulls._with_states(cast(Any, None), ended)
    assert [(i["merge_state"], i["pull"], i["status_error"], i["state_source"]) for i in ended] == [
        ("merged", None, None, "hub"),
        ("closed", None, None, "hub"),
    ]
    assert ended[0]["state_line"] == "state_source: hub, the link's outcome: merged"


def test_a_link_the_hub_knows_as_ended_is_not_read(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5, outcome="merged", outcome_at="2026-12-05T08:30:00.000Z")
    device_link(hub, account, task, "Octo/Other", 6)
    keep_core(hub, org, "Octo/Repo")
    keep_core(hub, org, "Octo/Other")
    core_pull(hub, org, "Octo/Other", 6)
    # the open list holds only the link without an outcome (PR-LIST-OPEN); --all also the ended one
    assert [i["number"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]] == [6]
    listed = tool.run("pr", "list", "--wg", wg, "--all")[1]
    assert [(i["number"], i["merge_state"], i["outcome"], i["outcome_at"]) for i in listed["links"]] == [
        (6, "conflict", None, None),
        (5, "merged", "merged", "2026-12-05T08:30:00.000Z"),
    ]
    assert (listed["links"][1]["pull"], listed["links"][1]["state_current"]) == (None, True)
    assert [q["repo"] for q in (r.query for r in hub.requests if r.path == f"/v1/orgs/{org}/pulls")] == [
        "octo/other",
        "octo/other",
    ]
    # show and fix-conflicts take the outcome without a read of its row
    before = len(core_paths(hub))
    shown = tool.run("pr", "show", "Octo/Repo#5", "--fresh")[1]
    assert (shown["merge_state"], shown["pull"], shown["fixable"], shown["status_error"], shown["state_source"]) == (
        "merged",
        None,
        False,
        None,
        "hub",
    )
    assert shown["links"][0]["outcome"] == "merged"
    refused = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (refused["error"], refused["reason"]) == ("pr_no_conflict", "merged")
    # only the release, which stands after the merge too (ADR-1153)
    core = f"/v1/orgs/{org}/pulls"
    assert core_paths(hub)[before:] == [f"{core}/summary", f"{core}/octo/repo/5/merge-release"]
    # a link of an older hub without the fields counts as one without an outcome
    dropped = ("wg", "outcome", "outcome_at")
    older_rows = [{k: v for k, v in row.items() if k not in dropped} for row in reversed(index(hub).rows)]
    hub.hooks[("GET", f"/v1/workgroups/{wg}/pr-links")] = lambda body, request: (
        200,
        {"items": older_rows, "next_cursor": None},
    )
    core_pull(hub, org, "Octo/Repo", 5, state="merged", mergeable=None)
    older = tool.run("pr", "list", "--wg", wg)[1]
    assert [(i["merge_state"], i["outcome"]) for i in older["links"]] == [("conflict", None), ("merged", None)]


@pytest.mark.parametrize(
    "changes",
    [
        {"outcome": "open", "outcome_at": "2026-12-05T08:30:00.000Z"},
        {"outcome": "merged", "outcome_at": None},
        {"outcome": None, "outcome_at": "2026-12-05T08:30:00.000Z"},
        {"outcome": "merged", "outcome_at": 5},
        {"outcome": ["merged"], "outcome_at": "2026-12-05T08:30:00.000Z"},
    ],
)
def test_an_outcome_of_another_form_is_left_out(
    tool: Tool, hub: HubFake, account: User, changes: dict[str, Any]
) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)
    index(hub).rows[0].update(changes)
    assert tool.run("pr", "list", "--wg", wg, "--no-status", "--all")[1] == {
        "ok": True,
        "links": [],
        "unverified": 1,
        "auto_fix_unverified": 0,
        "auto_fix_error": None,
    }


def test_task_show_prints_the_counts_of_the_task_row(tool: Tool, hub: HubFake, account: User) -> None:
    """`pr_links` and `pr_open` as the hub serves them on the task row (the fixture the hub test checks)."""
    _org, _wg, _device, task = setup(tool, hub, account)
    counts = json.loads(COUNTS.read_text())["task"]
    hub.tasks[task]["task"] |= {"pr_links": counts["pr_links"], "pr_open": counts["pr_open"]}
    shown = tool.run("task", "show", "--task", task)[1]
    assert (shown["pr_links"], shown["pr_open"]) == (4, 2)
    del hub.tasks[task]["task"]["pr_links"], hub.tasks[task]["task"]["pr_open"]  # an older hub
    shown = tool.run("task", "show", "--task", task)[1]
    assert (shown["pr_links"], shown["pr_open"]) == (None, None)


def test_fix_conflicts_chooses_the_task(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
    other = new_task(tool, wg, "Other")
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]["error"] == "pr_not_linked"
    sent = tool.run("pr", "fix-conflicts", "octo/repo#5", "--task", other, "--anyway")[1]
    assert (sent["task_id"], sent["repo"]) == (other, "octo/repo")
    device_link(hub, account, task, "Octo/Repo", 5)
    elsewhere = tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--task", other, "--anyway")[1]
    assert (elsewhere["reason"], elsewhere["tasks"]) == ("linked_elsewhere", [task])
    # linked in two workgroups to two tasks: the task must be named
    team = str(tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")[1]["org_id"])
    second_wg = str(tool.run("wg", "create", "--session-vm-cpus", "4", "--org", team, "--name", "Research")[1]["wg_id"])
    second = new_task(tool, second_wg, "Second")
    device_link(hub, account, second, "Octo/Repo", 5)
    ambiguous = tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--anyway")[1]
    assert (ambiguous["reason"], sorted(ambiguous["tasks"])) == ("ambiguous", sorted([task, second]))
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--task", second, "--anyway")[1]["task_id"] == second
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--wg", wg, "--anyway")[1]["task_id"] == task
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--task", "x")[1]["error"] == "invalid_argument"
