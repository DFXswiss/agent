"""`pr list|show|link|unlink|fix-conflicts` (KOR-48, ADR-084 sections 1-3 and 6, 11-agent-access.md section 8.4)
against the hub double: the sealed pull-request index opened and checked on this computer, the fresh state read
through the device request `github.pull_status`, and the fixed platform instruction sent as an ordinary prompt; the
instruction is the same text as the web client's `web/src/core/pulls/instruction.ts`."""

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

from agent_platform import devicereq, involvement, pulls, pullstate, tickets
from agent_platform import state as tool_state
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_runner.crypto import context as crypto
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

from .conftest import Tool
from .fakes import pulls as pulls_fake
from .fakes.pulls import device_link, index
from .fakes.relay import opened, relay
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
BRIEF_TEXT = """Platform instruction "fix merge conflicts" (v1) for pull request Octo/Repo#5:
1. Call github.merge_base with {"repo": "Octo/Repo", "number": 5}.
2. If the result says up_to_date, say so and stop.
3. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both sides; \
remove every conflict marker; record a decision for every conflict without markers.
4. If the repository has tests, run them with test.run on the resolved workspace and fix what the merge broke \
before you commit.
5. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the same \
branch.
6. Never merge, close or force-push the pull request.
7. If a resolution needs a decision of a person, ask with human.question and wait for the answer."""
JS_STRING = re.compile(r"'((?:\\.|[^'\\])*)'|\"((?:\\.|[^\"\\])*)\"|`((?:\\.|[^`\\])*)`")


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    monkeypatch.setattr(pulls, "RECHECK_S", 0.0)


def state(repo: str, number: int, **changes: Any) -> dict[str, Any]:
    """A found `pull_state` with a conflict (changed by `changes`)."""
    return {
        "repo": repo,
        "number": number,
        "found": True,
        "title": "Add the login",
        "state": "open",
        "draft": False,
        "merged": False,
        "mergeable": False,
        "mergeable_state": "dirty",
        "head_ref": "feature/login",
        "head_sha": "a" * 40,
        "head_repo": repo,
        "base_ref": "main",
        "url": f"https://github.com/{repo}/pull/{number}",
        "updated_at": "2026-11-24T10:00:00Z",
    } | changes


def answers(**changes: dict[str, Any]) -> Any:
    """A device answer for whatever the request names: a conflict, or `changes[<lower repo>_<number>]`."""

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        found = []
        for item in body["pulls"]:
            key = f"{item['repo'].lower().replace('/', '_').replace('-', '_')}_{item['number']}"
            found.append(state(item["repo"], item["number"]) | changes.get(key, {}))
        return {"step": "done", "pulls": found}

    return answer


def script(hub: HubFake, *bodies: object) -> None:
    relay(hub).script["github.pull_status"] = [[(body, True)] for body in bodies]


def setup(tool: Tool, hub: HubFake, user: User) -> tuple[str, str, str, str]:
    """`(org, wg, device, task)`: a device of the default workgroup and a task in it."""
    org, wg, device = assign_device(tool, hub, user)
    return org, wg, device, new_task(tool, wg)


def body_of(hub: HubFake, request: dict[str, Any]) -> dict[str, Any]:
    """The request body as the device opens it."""
    found = opened(hub, request["request_id"])
    assert isinstance(found, dict)
    return found


def requests_of(hub: HubFake) -> list[dict[str, Any]]:
    return [stored for stored in relay(hub).requests.values() if stored["kind"] == "github.pull_status"]


# --- the instruction ---


def test_instruction_is_the_fixed_text_v1() -> None:
    assert pulls.instruction("Octo/Repo", 5) == BRIEF_TEXT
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


def test_pull_states() -> None:
    found = state("Octo/Repo", 5)
    assert pullstate.valid_response({"step": "done", "pulls": [found, {**found, "number": 6, "mergeable": None}]})
    missing = {"repo": "Octo/Repo", "number": 7, "found": False, "code": "repo_not_allowed"}
    assert pullstate.valid_response({"step": "done", "pulls": [missing]})
    assert pullstate.valid_pull({**found, "head_repo": None, "url": "http://127.0.0.1:9/a/b/pull/1"})
    assert pullstate.valid_pull({**found, "head_sha": "a" * 64})  # the head of a SHA-256 repository
    for wrong in (
        "x",
        {**found, "repo": "no repo"},
        {**found, "number": 0},
        {**found, "number": True},
        {**found, "found": "yes"},
        {**found, "extra": 1},
        {**found, "title": "t" * 1025},
        {**found, "state": "draft"},
        {**found, "draft": 1},
        {**found, "merged": None},
        {**found, "mergeable": 0},
        {**found, "mergeable_state": "Dirty"},
        {**found, "head_ref": ""},
        {**found, "head_sha": "a" * 39},
        {**found, "head_sha": "a" * 41},
        {**found, "head_sha": "a" * 63},
        {**found, "head_sha": "a" * 65},
        {**found, "head_sha": "A" * 40},
        {**found, "head_sha": "A" * 64},
        {**found, "head_repo": "x"},
        {**found, "base_ref": "a b"},
        {**found, "url": "ftp://x"},
        {**found, "updated_at": 1},
        {**found, "updated_at": "yesterday"},
        {**missing, "code": "gone"},
        {**missing, "title": "x"},
    ):
        assert not pullstate.valid_pull(wrong), wrong
    for body in (
        {"step": "done", "pulls": []},
        {"step": "done", "pulls": [found] * 51},
        {"step": "done", "pulls": "x"},
        {"step": "done", "pulls": [found], "x": 1},
        {"step": "done", "pulls": ["x"]},
    ):
        assert not pullstate.valid_response(body)
    assert devicereq.response_body("github.pull_status", {"step": "failed", "code": "github_not_connected"})
    assert devicereq.response_body("github.pull_status", {"step": "failed", "code": "forbidden"})
    cases: list[tuple[dict[str, Any], str, bool]] = [
        ({}, "conflict", True),
        ({"mergeable": True}, "clean", False),
        ({"mergeable": None}, "checking", False),
        ({"state": "closed"}, "closed", False),
        ({"state": "closed", "merged": True}, "merged", False),
        ({"head_repo": "Fork/Repo"}, "conflict", False),
        ({"head_repo": None}, "conflict", False),
        ({"head_repo": "octo/repo"}, "conflict", True),
    ]
    for changes, merge, fix in cases:
        assert (pullstate.merge_state(found | changes), pullstate.fixable(found | changes)) == (merge, fix), changes
    assert (pullstate.merge_state(missing), pullstate.fixable(missing)) == (None, False)


def test_pull_states_with_the_migration_check() -> None:
    """HOT-54: `migrations` is optional and checked like every other field."""
    found = state("Octo/Repo", 5)
    check = {
        "blocked": True,
        "findings": [{"series": "runner", "code": "taken", "file": "0049_x.sql", "free": 50}],
        "added": [{"series": "runner", "version": 49}],
        "overlaps": [{"number": 7, "series": "runner", "version": 49}],
    }
    assert pullstate.valid_pull({**found, "migrations": check})
    changed = {"series": "hub", "code": "changed", "file": "0001_hub.sql", "free": None}
    assert pullstate.valid_pull({**found, "migrations": {**check, "findings": [changed]}})
    # ADR-504 section 6: an ID of 14 digits, the finding `requires` and a late new migration
    ids = {
        "blocked": True,
        "findings": [
            {"series": "hub", "code": "requires", "file": "20261203101530_x.sql", "free": None},
            {"series": "hub", "code": "duplicate", "file": "20261203101530_y.sql", "free": 20261203120001},
        ],
        "added": [{"series": "hub", "version": 20261203101530, "late": 20261203120000}],
        "overlaps": [{"number": 7, "series": "runner", "version": 99_999_999_999_999}],
    }
    assert pullstate.valid_pull({**found, "migrations": ids})
    finding, added, overlap = check["findings"][0], check["added"][0], check["overlaps"][0]  # type: ignore[index]
    for wrong in (
        "x",
        {**check, "extra": 1},
        {**check, "blocked": "yes"},
        {**check, "findings": "x"},
        {**check, "findings": [finding] * 21},
        {**check, "findings": ["x"]},
        {**check, "findings": [{**finding, "series": "Runner"}]},
        {**check, "findings": [{**finding, "code": "other"}]},
        {**check, "findings": [{**finding, "file": ""}]},
        {**check, "findings": [{**finding, "file": "x" * 256}]},
        {**check, "findings": [{**finding, "free": 0}]},
        {**check, "added": [{**added, "version": 100_000_000_000_000}]},
        {**check, "added": [{**added, "version": True}]},
        {**check, "added": [{"series": "runner"}]},
        {**check, "added": [{**added, "late": 9999}]},
        {**check, "added": [{**added, "late": 100_000_000_000_000}]},
        {**check, "added": [{**added, "late": True}]},
        {**check, "added": [{**added, "late": None}]},
        {**check, "added": [{**added, "other": 1}]},
        {**check, "overlaps": [{**overlap, "number": 0}]},
        {**check, "overlaps": [{**overlap, "series": 1}]},
        {**check, "overlaps": [{**overlap, "version": -1}]},
        {**check, "overlaps": [5]},
    ):
        assert not pullstate.valid_migrations(wrong), wrong
        assert not pullstate.valid_pull({**found, "migrations": wrong}), wrong


# --- list and show ---


def test_list_and_show_with_the_fresh_state(tool: Tool, hub: HubFake, account: User) -> None:
    org, wg, device, task = setup(tool, hub, account)
    first = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    # without --fresh the list answers from the hub alone: no device request, no state the platform does not keep
    plain = tool.run("pr", "list", "--wg", wg)[1]
    assert [(i["number"], i["merge_state"], i["state_source"], i["state_current"]) for i in plain["links"]] == [
        (6, None, None, False),
        (5, None, None, False),
    ]
    assert requests_of(hub) == []
    assert index(hub).list_queries[-1] == {"limit": "200", "state": "open"}
    script(hub, answers(octo_other_6={"mergeable": True}))
    code, listed = tool.run("pr", "list", "--wg", wg, "--fresh")
    assert code == 0, listed
    assert listed["unverified"] == 0
    assert [(i["repo"], i["number"], i["merge_state"], i["origin"]) for i in listed["links"]] == [
        ("Octo/Other", 6, "clean", "device"),
        ("Octo/Repo", 5, "conflict", "device"),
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
    assert item["pull"]["head_ref"] == "feature/login"
    (request,) = requests_of(hub)
    assert request["device_id"] == device
    assert body_of(hub, request) == {
        "org_id": org,
        "wg_id": wg,
        "pulls": [{"repo": "Octo/Other", "number": 6}, {"repo": "Octo/Repo", "number": 5}],
    }
    # the hub never saw a repository or a number
    assert b"Octo" not in b"".join(hub.bodies)
    # without the state, by task, by org; --limit cuts the list
    bare = tool.run("pr", "list", "--task", task, "--no-status")[1]
    assert [i["number"] for i in bare["links"]] == [6, 5]
    assert "pull" not in bare["links"][0]
    assert len(requests_of(hub)) == 1
    script(hub, answers())
    by_org = tool.run("pr", "list", "--org", org, "--limit", "1", "--fresh")[1]
    assert (len(by_org["links"]), by_org["limited"]) == (1, {"links": 2})
    assert body_of(hub, requests_of(hub)[-1])["wg_id"] == wg
    assert tool.run("pr", "list", "--org", uuid7())[1]["error"] == "no_org"
    # show: the link with its task and session, the state, whether "Fix conflicts" applies
    script(hub, answers())
    code, shown = tool.run("pr", "show", "https://github.com/octo/repo/pull/5")
    assert code == 0, shown
    assert (shown["repo"], shown["number"], shown["merge_state"], shown["fixable"], shown["status_error"]) == (
        "octo/repo",
        5,
        "conflict",
        True,
        None,
    )
    assert [(link["task_id"], link["repo"], link["title"]) for link in shown["links"]] == [
        (task, "Octo/Repo", "Fix the login bug")
    ]
    assert body_of(hub, requests_of(hub)[-1]) == {
        "org_id": org,
        "wg_id": wg,
        "task_id": task,
        "pulls": [{"repo": "Octo/Repo", "number": 5}],
    }
    assert "pull" not in tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]
    # an unknown pull request: no links; its state only with a workgroup
    unknown = tool.run("pr", "show", "Octo/Repo#9")[1]
    assert (unknown["links"], unknown["pull"], unknown["status_error"]) == ([], None, "no_workgroup")
    script(hub, answers(octo_repo_9={"mergeable": None}), answers(octo_repo_9={"mergeable": None}))
    checking = tool.run("pr", "show", "Octo/Repo#9", "--wg", wg)[1]
    assert (checking["merge_state"], checking["fixable"]) == ("checking", False)
    assert "task_id" not in body_of(hub, requests_of(hub)[-1])
    assert len(requests_of(hub)) == 5  # asked once more after RECHECK_S


def test_rows_that_do_not_verify_are_left_out(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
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
    assert tool.run("pr", "list", "--task", task, "--no-status")[1] == {"ok": True, "links": [], "unverified": 1}
    # nothing to read when no link names a pull request
    old = {k: v for k, v in rows[1].items() if k != "wg"}
    hub.hooks[("GET", path)] = lambda body, request: (200, {"items": [old], "next_cursor": None})
    before = len(requests_of(hub))
    assert tool.run("pr", "list", "--wg", wg)[1]["links"][0]["status_error"] is None
    assert len(requests_of(hub)) == before
    del hub.hooks[("GET", path)]
    # an older runner's link: found by its tag, the details from the address
    script(hub, answers())
    shown = tool.run("pr", "show", "octo/old#4")[1]
    assert [(link["details"], link["repo"]) for link in shown["links"]] == [("unavailable", "octo/old")]
    assert shown["merge_state"] == "conflict"


def test_paging_and_batches(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
    for number in range(1, 202):
        device_link(hub, account, task, "Octo/Repo", number)
    script(hub, *[answers()] * 5)
    listed = tool.run("pr", "list", "--wg", wg, "--fresh")[1]
    assert [i["number"] for i in listed["links"]] == list(range(201, 0, -1))
    assert {i["merge_state"] for i in listed["links"]} == {"conflict"}
    assert [len(body_of(hub, r)["pulls"]) for r in requests_of(hub)] == [50, 50, 50, 50, 1]
    cursors = [r.query.get("cursor") for r in hub.requests if r.path == f"/v1/workgroups/{wg}/pr-links"]
    assert cursors == [None, "200"]
    # a hub that answers the same cursor again ends the paging
    hub.hooks[("GET", f"/v1/workgroups/{wg}/pr-links")] = lambda body, request: (
        200,
        {"items": [], "next_cursor": request.query.get("cursor", "x")},
    )
    assert tool.run("pr", "list", "--wg", wg, "--no-status")[1]["links"] == []


def test_the_state_the_platform_keeps_needs_no_device(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-608: `watch` of a link is the state the device of the task's session reported; `pr list` and `pr show`
    use it while the hub says it is current (`watch.current`, the hub's decision on its own clock - the tool computes
    no age, KONZEPT E-58) and read only the other links through a device (on 2026-12-04 `pr list --org` read 500 links
    live and answered `status_error: timeout` for all of them)."""
    _org, wg, _device, task = setup(tool, hub, account)
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    kept = device_link(hub, account, task, "Octo/Repo", 5)
    old = device_link(hub, account, task, "Octo/Old", 6)
    device_link(hub, account, task, "Octo/New", 7)
    long_ago = "2026-01-01T00:00:00.000Z"
    kept["watch"] = {
        "state": "conflict",
        "checked_at": long_ago,  # the tool takes the hub's word, whatever the time says
        "conflict_since": recent,
        "told_at": recent,
        "current": True,
    }
    old["watch"] = {"state": "clean", "checked_at": recent, "conflict_since": None, "told_at": None, "current": False}
    # PR-LIST-OPEN: `pr list` reads no device without --fresh - a kept state the hub does not call current is shown as
    # it is (`state_current` false), a link without one has no state
    listed = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert (listed[5]["merge_state"], listed[5]["state_source"], listed[5]["pull"]) == ("conflict", "platform", None)
    assert listed[5]["watch"]["told_at"] == recent
    assert [(listed[n]["merge_state"], listed[n]["state_source"], listed[n]["state_current"]) for n in (5, 6, 7)] == [
        ("conflict", "platform", True),
        ("clean", "platform", False),
        (None, None, False),
    ]
    assert requests_of(hub) == []
    # --fresh reads every link without an outcome through a device
    script(hub, answers())
    fresh = tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]
    assert {i["state_source"] for i in fresh} == {"device"}
    assert len(body_of(hub, requests_of(hub)[-1])["pulls"]) == 3
    # show: a kept conflict is read fresh, as "Fix conflicts" needs the pull request (a fork is not known otherwise)
    script(hub, answers())
    shown = tool.run("pr", "show", "Octo/Repo#5")[1]
    assert (shown["merge_state"], shown["state_source"], shown["fixable"], shown["watch"]) == (
        "conflict",
        "device",
        True,
        kept["watch"],
    )
    # any other kept state (also an ended pull request) needs no device
    for value in ("clean", "merged", "closed"):
        kept["watch"] = {**kept["watch"], "state": value, "conflict_since": None, "told_at": None}
        before = len(requests_of(hub))
        shown = tool.run("pr", "show", "Octo/Repo#5")[1]
        assert (shown["merge_state"], shown["state_source"], shown["fixable"]) == (value, "platform", False)
        assert len(requests_of(hub)) == before
    # a state the hub does not call current (a kept `checking`, an old one) is shown as kept, read fresh with --fresh
    kept["watch"] = {**kept["watch"], "state": "checking", "current": False}
    found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    assert (found[5]["merge_state"], found[5]["state_source"], found[5]["state_current"]) == (
        "checking",
        "platform",
        False,
    )
    script(hub, answers())
    found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]}
    assert (found[5]["merge_state"], found[5]["state_source"], found[5]["state_current"]) == (
        "conflict",
        "device",
        True,
    )
    # a `merged` the hub calls current is used whatever its time (review 1 round 19: every ended link was read through a
    # device on every call once its state was old)
    # (the open list leaves a kept `merged` out; --all shows it)
    old["watch"] = {**old["watch"], "state": "merged", "checked_at": long_ago, "current": True}
    assert 6 not in {i["number"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
    found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--all")[1]["links"]}
    assert (found[6]["merge_state"], found[6]["state_source"]) == ("merged", "platform")
    # a watch that does not have the contract's shape is not used
    shaped = {"state": "conflict", "checked_at": recent, "conflict_since": None, "told_at": None, "current": True}
    for wrong in ({"state": "dirty"}, {"checked_at": 5}, {"told_at": 5}, {"current": "yes"}):
        kept["watch"] = {**shaped, **wrong}
        found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
        assert (found[5]["watch"], found[5]["merge_state"], found[5]["state_source"]) == (None, None, None), wrong
        script(hub, answers())
        found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]}
        assert found[5]["state_source"] == "device", wrong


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
    ):
        link["untold"] = wrong
        found = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg)[1]["links"]}
        assert found[5]["untold"] is None, wrong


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


STALE_PEOPLE = FIXTURES / "workgroup-pr-links.response" / "valid" / "stale-people.json"
"""The first page of an open list with `stale_people` (contracts/changes/PR-STALE-BY-PERSON.md)."""


def test_the_old_open_pull_requests_per_person_as_the_hub_counts_them(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR-STALE-BY-PERSON: `pr list --by-person` reads one row of the open list per workgroup and prints the hub's
    `stale_people` with the names of the member directory (null for a person it does not name) and the hub's `stale`;
    without `stale_people` (the switch off, an older hub that refuses `state`) the workgroup's `people` is null; a
    malformed answer is refused (`hub_refused`, `response_invalid`), and `--task`, `--all`, `--obligations`, `--fresh`,
    `--no-status` and `--wait` are refused with it (`invalid_argument`, `by_person`)."""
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
        ("--wg", wg, "--wait", "30"),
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
    # --fresh verifies every one again (its device reads find no device here)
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


def test_a_failed_batch_names_only_its_own_links(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
    for number in range(1, 52):
        device_link(hub, account, task, "Octo/Repo", number)
    script(hub, {"step": "failed", "code": "github_not_connected"}, answers())
    listed = tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]
    errors = [i["status_error"] for i in listed]
    assert errors.count("github_not_connected") == 50
    assert errors.count(None) == 1


def test_status_errors(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)

    def status_error(*argv: str) -> object:
        return tool.run("pr", "list", "--wg", wg, "--fresh", *argv)[1]["links"][0]["status_error"]

    script(hub, {"step": "failed", "code": "github_not_connected"})
    assert status_error() == "github_not_connected"
    assert status_error("--wait", "0") == "timeout"
    script(hub, {"step": "done", "pulls": [state("Octo/Other", 1)]})
    assert status_error() == "response_invalid"
    hub.devices[account.id] = []
    assert status_error() == "no_device"
    # anything else fails the command
    del hub.devices[account.id]
    hub.hooks[("GET", "/v1/me/devices")] = lambda body, request: (403, {"error": "forbidden"})
    assert tool.run("pr", "list", "--wg", wg, "--fresh")[1]["hub_error"] == "forbidden"
    assert tool.run("pr", "list", "--wg", wg)[1]["links"][0]["status_error"] is None  # no device asked
    for argv in (("--wait", "601"), ("--wait", "-1")):
        assert tool.run("pr", "list", "--wg", wg, *argv)[1]["error"] == "invalid_argument"


def test_the_device_of_the_task_first(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)
    session = uuid7()
    hub.tasks[task]["task"]["main_session_id"] = session
    hub.tasks[task]["sessions"] = [{"session": {"session_id": session, "state": "working", "device_id": device}}]
    script(hub, answers())
    assert tool.run("pr", "show", "Octo/Repo#5")[1]["merge_state"] == "conflict"
    hub.tasks[task]["sessions"] = [{"session": {"session_id": session, "state": "working", "device_id": None}}]
    script(hub, answers())
    assert tool.run("pr", "list", "--task", task, "--fresh")[1]["links"][0]["merge_state"] == "conflict"


def test_the_hub_chooses_the_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-58: the hub's `preferred` device of `pull_status` (its order: `agent_hub.requests.purposes`), used only when
    the verified logs confirm its keys."""
    wg, task, keys = uuid7(), uuid7(), (b"k" * 32, b"s" * 32)
    a, b = sorted(uuid7() for _ in range(2))
    asked: list[str] = []
    can = ["pull_status"]
    answer: dict[str, Any] = {"devices": [{"device_id": a, "can": can}, {"device_id": b, "can": can}], "preferred": b}

    class Stub:
        def call(self, method: str, path: str) -> dict[str, Any]:
            asked.append(path)
            return answer

    known = {b: keys}
    monkeypatch.setattr(devicereq, "device_keys", lambda account, device: known.get(device))
    stub: Any = Stub()
    assert pulls.status_device(stub, wg, task) == (b, keys)
    assert asked == [f"/v1/me/devices?purpose=pull_status&wg={wg}&task={task}"]
    assert pulls.status_device(stub, wg, None) == (b, keys)
    assert asked[-1] == f"/v1/me/devices?purpose=pull_status&wg={wg}"
    known.clear()  # the logs do not confirm the device the hub prefers: none is used
    with pytest.raises(PlatformError, match="no_device"):
        pulls.status_device(stub, wg, None)
    answer["preferred"] = None
    with pytest.raises(PlatformError, match="no_device"):
        pulls.status_device(stub, wg, None)
    answer["preferred"] = 5  # a malformed answer of the hub
    with pytest.raises(PlatformError) as caught:
        pulls.status_device(stub, wg, None)
    assert caught.value.fields["reason"] == "response_invalid"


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
    _org, _wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)
    script(hub, answers())
    code, sent = tool.run("pr", "fix-conflicts", "https://github.com/octo/repo/pull/5")
    assert code == 0, sent
    text = pulls.instruction("Octo/Repo", 5)
    assert (sent["task_id"], sent["repo"], sent["instruction"], sent["instruction_version"]) == (
        task,
        "Octo/Repo",
        text,
        1,
    )
    assert (sent["merge_state"], sent["pull"]["mergeable"]) == ("conflict", False)
    assert isinstance(sent["scope_seq"], int)
    shown = tool.run("task", "show", "--task", task)[1]
    assert shown["events"][-1]["body"]["text"] == text
    assert shown["events"][-1]["author"] == account.id
    assert text.encode() not in b"".join(hub.bodies)
    # GitHub's spelling from the state wins
    script(hub, answers(octo_repo_5={"repo": "OCTO/repo"}))
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--task", task)[1]["repo"] == "OCTO/repo"


def test_fix_conflicts_needs_a_conflict(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5)
    for changes, reason in (
        ({"mergeable": True}, "clean"),
        ({"state": "closed"}, "closed"),
        ({"merged": True, "state": "closed"}, "merged"),
        ({"head_repo": "Fork/Repo"}, "fork"),
    ):
        script(hub, answers(octo_repo_5=changes))
        refused = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
        assert (refused["error"], refused["reason"]) == ("pr_no_conflict", reason), changes
    script(hub, answers(octo_repo_5={"mergeable": None}), answers(octo_repo_5={"mergeable": None}))
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]["reason"] == "checking"
    script(hub, answers(octo_repo_5={"mergeable": None}), answers())
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]["merge_state"] == "conflict"
    missing = {"repo": "Octo/Repo", "number": 5, "found": False, "code": "repo_not_accessible"}
    script(hub, {"step": "done", "pulls": [missing]})
    assert tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]["reason"] == "repo_not_accessible"
    # a failed read fails the command, with the step for a missing connection
    script(hub, {"step": "failed", "code": "github_not_connected"})
    failed = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (failed["error"], failed["failure"], failed["reason"]) == (
        "device_request_failed",
        "github_not_connected",
        "github_not_connected",
    )
    assert "github connect --from-gh" in failed["next"]
    script(hub, {"step": "failed", "code": "forbidden"})
    assert "reason" not in tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    # --anyway sends it without a read
    before = len(requests_of(hub))
    anyway = tool.run("pr", "fix-conflicts", "Octo/Repo#5", "--anyway", "--wg", wg)[1]
    assert (anyway["repo"], anyway["pull"], anyway["merge_state"]) == ("Octo/Repo", None, None)
    assert len(requests_of(hub)) == before


# --- PR-LINKS: what the hub knows became of a pull request, and the links of a task on its row ---


def test_the_tool_prints_the_hubs_outcomes_of_the_shared_fixture() -> None:
    """The fixture the hub produces (`tests/platform/hub/contexts/test_pr_links.py`) and the web client renders
    (`web/tests/ui/pull-outcomes.test.tsx`): every link with the outcome as served; a merged or closed one takes it
    as its `merge_state` and is never read through a device (no account is needed for them)."""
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
    pulls._with_states(cast(Any, None), ("org", FIXTURE_WG, None), ended, 30)
    assert [(i["merge_state"], i["pull"], i["status_error"]) for i in ended] == [
        ("merged", None, None),
        ("closed", None, None),
    ]


def test_a_link_the_hub_knows_as_ended_is_not_read(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, _device, task = setup(tool, hub, account)
    device_link(hub, account, task, "Octo/Repo", 5, outcome="merged", outcome_at="2026-12-05T08:30:00.000Z")
    device_link(hub, account, task, "Octo/Other", 6)
    # the open list holds only the link without an outcome (PR-LIST-OPEN); --all also the ended one
    assert [i["number"] for i in tool.run("pr", "list", "--wg", wg)[1]["links"]] == [6]
    script(hub, answers())
    listed = tool.run("pr", "list", "--wg", wg, "--all", "--fresh")[1]
    assert [(i["number"], i["merge_state"], i["outcome"], i["outcome_at"]) for i in listed["links"]] == [
        (6, "conflict", None, None),
        (5, "merged", "merged", "2026-12-05T08:30:00.000Z"),
    ]
    assert listed["links"][1]["pull"] is None
    assert listed["links"][1]["state_current"] is True
    (request,) = requests_of(hub)
    assert body_of(hub, request)["pulls"] == [{"repo": "Octo/Other", "number": 6}]
    # show and fix-conflicts take the outcome without a device request
    shown = tool.run("pr", "show", "Octo/Repo#5")[1]
    assert (shown["merge_state"], shown["pull"], shown["fixable"], shown["status_error"]) == (
        "merged",
        None,
        False,
        None,
    )
    assert shown["links"][0]["outcome"] == "merged"
    refused = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (refused["error"], refused["reason"]) == ("pr_no_conflict", "merged")
    assert len(requests_of(hub)) == 1
    # also with --fresh the outcome stands, as the platform's state (ADR-608: `state_source`)
    script(hub, answers())
    again = tool.run("pr", "list", "--wg", wg, "--fresh", "--all")[1]["links"]
    assert [(i["merge_state"], i["state_source"]) for i in again] == [("conflict", "device"), ("merged", "platform")]
    assert tool.run("pr", "show", "Octo/Repo#5", "--fresh")[1]["state_source"] == "platform"
    assert len(requests_of(hub)) == 2
    # a link of an older hub without the fields counts as one without an outcome
    dropped = ("wg", "outcome", "outcome_at")
    older_rows = [{k: v for k, v in row.items() if k not in dropped} for row in reversed(index(hub).rows)]
    hub.hooks[("GET", f"/v1/workgroups/{wg}/pr-links")] = lambda body, request: (
        200,
        {"items": older_rows, "next_cursor": None},
    )
    script(hub, answers())
    older = tool.run("pr", "list", "--wg", wg, "--fresh")[1]
    assert [(i["merge_state"], i["outcome"]) for i in older["links"]] == [("conflict", None), ("conflict", None)]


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
    assert tool.run("pr", "list", "--wg", wg, "--no-status", "--all")[1] == {"ok": True, "links": [], "unverified": 1}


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
