"""`repos list|allow|disallow` and `wg settings` against the hub double: the `settings.workgroup` event sealed for the
workgroup, the newest verified one wins, the contract's limits, and the write right."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_platform import eventio, wgsettings
from agent_platform.errors import PlatformError
from agent_runner.crypto.encoding import body_json, format_time, parse_time
from agent_runner.crypto.event import new_header, seal_event
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.sync.http import TIME_WINDOW_S
from tests.platform.runner.sync.fakehub import SCHEMAS

from .conftest import Tool
from .hubfake import HubFake, User, now_ms_text
from .seeding import default_wg, private_org, reader

CONSTRAINTS = r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/merge-constraints"


@pytest.fixture(autouse=True)
def _constraints_are_kept(hub: HubFake) -> None:
    """The hub takes the merge constraints of every save: a save whose constraints it refuses is no success."""
    hub.add_route("PUT", CONSTRAINTS, lambda _request, _body, wg: (200, {}))


def own_event(hub: HubFake, user: User, wg: str, body: object, *, ts: str | None = None, event_id: str = "") -> str:
    """A `settings.workgroup` event of the user written by another client, signed at `ts` (default: after every event
    of the scope); its ID."""
    org = private_org(hub, user)
    log = hub.orgs[org].log
    newest = max((item["event"]["header"]["ts"] for item in hub.events.get(wg, [])), default=None)
    event_id = event_id or uuid7()
    header = new_header(
        id=event_id,
        org=org,
        scope=WG,
        scope_id=wg,
        epoch=log.state.epoch(WG, wg),
        author=user.id,
        kind=wgsettings.KIND,
        ts=ts or wgsettings.signed_after(newest),
        lh=log.head.seq,
        wg=wg,
    )
    hub.store_event(wg, seal_event(hub.org_key(org, user, WG, wg), header, body_json(body), user.identity.sig))
    return event_id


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
    # one event per page: the reader follows `next_after` to the newest one
    stored = [item for item in hub.events[wg] if item["event"]["header"]["kind"] == wgsettings.KIND]
    assert len(stored) > 1

    def one_per_page(body: Any, request: Any) -> tuple[int, Any]:
        after = int(request.query["after"])
        rest = [item for item in stored if item["scope_seq"] > after]
        return 200, {"events": rest[:1], "next_after": rest[0]["scope_seq"] if len(rest) > 1 else None}

    hub.hooks[("GET", f"/v1/scopes/{wg}/events")] = one_per_page
    paged = tool.run("wg", "settings", "--wg", wg)[1]
    assert (paged["settings"], paged["seq"]) == (only, stored[-1]["scope_seq"])
    # a page without its list of events does not verify
    hub.hooks[("GET", f"/v1/scopes/{wg}/events")] = lambda body, request: (200, {"events": "x"})
    assert tool.run("wg", "settings", "--wg", wg)[1]["reason"] == "response_invalid"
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


def test_the_signed_time_decides_the_newest_settings(tool: Tool, hub: HubFake, account: User) -> None:
    """The newest event by its signed header (`ts`, then the ID) wins, never by its scope position; a change is signed
    after the newest one shown, also when this device's clock is behind it."""
    wg = default_wg(hub, account)
    ahead = now_ms_text(timedelta(minutes=1))
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": ["acme/ahead"]}, ts=ahead)
    position = len(hub.events[wg])
    earlier = {**wgsettings.DEFAULTS, "repositories": ["acme/earlier"]}
    own_event(hub, account, wg, earlier, ts=now_ms_text(-timedelta(hours=1)))
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["settings"]["repositories"], shown["seq"], shown["ts"]) == (["acme/ahead"], position, ahead)
    changed = tool.run("repos", "allow", "--wg", wg, "--repo", "acme/new")[1]
    assert (changed["repositories"], changed["changed"]) == (["acme/ahead", "acme/new"], True)
    signed = hub.events[wg][-1]["event"]["header"]["ts"]
    assert signed == format_time(parse_time(ahead) + timedelta(milliseconds=1))
    assert tool.run("repos", "list", "--wg", wg)[1]["repositories"] == ["acme/ahead", "acme/new"]
    # the same signed time: the greater event ID wins
    same = now_ms_text(timedelta(minutes=1, seconds=40))
    low, high = sorted([uuid7(), uuid7()])
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": ["acme/high"]}, ts=same, event_id=high)
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": ["acme/low"]}, ts=same, event_id=low)
    assert tool.run("repos", "list", "--wg", wg)[1]["repositories"] == ["acme/high"]


def test_a_change_is_signed_after_an_event_this_user_cannot_open(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An event sealed under an epoch this user holds no key of (`locked`) still has a checked signed time: the shown
    settings come from the readable event, and a change is signed after the locked one."""
    wg = default_wg(hub, account)
    shown_ts = now_ms_text(-timedelta(hours=1))
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": ["acme/shown"]}, ts=shown_ts)
    ahead = now_ms_text(timedelta(minutes=1))
    hidden = own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": ["acme/hidden"]}, ts=ahead)
    real = eventio.open_all

    def without_key(*args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        events, skipped = real(*args, **kwargs)
        locked = [{**{k: v for k, v in e.items() if k != "body"}, "locked": True} for e in events if e["id"] == hidden]
        return [e for e in events if e["id"] != hidden] + locked, skipped

    monkeypatch.setattr(wgsettings, "open_all", without_key)
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["settings"]["repositories"], shown["ts"], shown["newest_ts"]) == (["acme/shown"], shown_ts, ahead)
    changed = tool.run("repos", "allow", "--wg", wg, "--repo", "acme/new")[1]
    assert changed["repositories"] == ["acme/shown", "acme/new"]
    signed = hub.events[wg][-1]["event"]["header"]["ts"]
    assert signed == format_time(parse_time(ahead) + timedelta(milliseconds=1))


def test_a_new_settings_event_is_signed_now_or_after_the_newest() -> None:
    before = parse_time(format_time(datetime.now(UTC)))  # header times hold milliseconds
    for newest in (None, format_time(before - timedelta(hours=1))):
        assert before <= parse_time(wgsettings.signed_after(newest)) <= datetime.now(UTC)
    ahead = format_time(before + timedelta(minutes=1))
    assert wgsettings.signed_after(ahead) == format_time(parse_time(ahead) + timedelta(milliseconds=1))


def test_no_settings_event_is_signed_after_one_two_minutes_or_more_ahead_of_the_clock() -> None:
    for newest in (now_ms_text(timedelta(seconds=TIME_WINDOW_S + 1)), "9999-12-31T23:59:59.999Z"):
        with pytest.raises(PlatformError) as refused:
            wgsettings.signed_after(newest)
        assert (refused.value.code, refused.value.fields) == ("hub_refused", {"hub_error": "time_skew"})


def test_a_settings_event_signed_ahead_of_its_receipt_is_left_out(tool: Tool, hub: HubFake, account: User) -> None:
    """An event signed more than two minutes after the hub received it counts nowhere: neither as the shown settings
    nor as the time a change is signed after (module docstring)."""
    wg = default_wg(hub, account)
    shown_ts = now_ms_text(-timedelta(hours=1))
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": ["acme/shown"]}, ts=shown_ts)
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "repositories": []}, ts="9999-12-31T23:59:59.999Z")
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["settings"]["repositories"], shown["ts"], shown["newest_ts"]) == (["acme/shown"], shown_ts, shown_ts)
    assert shown["unverified"] == 1
    changed = tool.run("repos", "allow", "--wg", wg, "--repo", "acme/new")[1]
    assert changed["repositories"] == ["acme/shown", "acme/new"]
    assert tool.run("repos", "list", "--wg", wg)[1]["repositories"] == ["acme/shown", "acme/new"]
    assert wgsettings.signed_in_time("2026-11-21T12:22:00.000Z", "2026-11-21T12:20:00.000Z")
    assert not wgsettings.signed_in_time("2026-11-21T12:22:00.001Z", "2026-11-21T12:20:00.000Z")
    assert not wgsettings.signed_in_time("2026-11-21T12:00:00.000Z", None)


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
    """CI-04: none by default; set, replaced and removed per repository with `--fixed-task`, the other settings kept."""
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


def test_a_save_publishes_the_merge_constraints_to_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1316 D-7: right after the save the merge constraints go to the hub in the clear with the event's number and
    ID (`PUT /v1/workgroups/{wg}/merge-constraints`); a refusal never undoes the save."""
    wg = default_wg(hub, account)
    sent: list[Any] = []
    answers: list[tuple[int, Any]] = []

    def put(request: Any, body: Any, wg: str) -> tuple[int, Any]:
        assert SCHEMAS.errors("api/workgroup-merge-constraints-put.request.json", body) == []
        sent.append((wg, body))
        return answers.pop(0) if answers else (200, {})

    hub.routes[:] = [route for route in hub.routes if route[1] != CONSTRAINTS]
    code, missing = tool.run("wg", "settings", "--wg", wg, "--merge-checks-green", "true")
    # a hub without the route: the save stands, and the command is no success
    assert (code, missing["ok"], missing["merge_constraints"]) == (1, False, "not_found")
    assert [item["hub_error"] for item in missing["refused"]] == ["not_found"]
    hub.add_route("PUT", CONSTRAINTS, put)
    code, saved = tool.run(
        "wg",
        "settings",
        "--wg",
        wg,
        "--protected-branch",
        "main",
        "--merge-approvals",
        "2",
        "--separate-duties",
        "true",
    )
    assert (code, saved["merge_constraints"]) == (0, "published"), saved
    [(target, body)] = sent
    event = hub.events[wg][-1]["event"]["header"]["id"]
    assert (target, body) == (
        wg,
        {
            "scope_seq": saved["seq"],
            "event_id": event,
            "merge_criteria": {
                "passed_verdicts": 0,
                "verdict_profile": "review",
                "checks_green": True,
                "github_approvals": 2,
            },
            "separate_duties": True,
            "protected_branches": ["main"],
        },
    )
    answers.append((409, {"error": "conflict", "detail": {"reason": "settings_stale"}}))
    code, stale = tool.run("wg", "settings", "--wg", wg, "--pr-draft-default", "false")
    assert (code, stale["status"], stale["merge_constraints"]) == (1, "set", "settings_stale")
    assert [item["reason"] for item in stale["refused"]] == ["settings_stale"]
    assert wgsettings.constraints_body(wgsettings.DEFAULTS, 0, None) == {
        "scope_seq": 0,
        "event_id": None,
        "merge_criteria": {
            "passed_verdicts": 0,
            "verdict_profile": "review",
            "checks_green": False,
            "github_approvals": 0,
        },
        "separate_duties": False,
        "protected_branches": [],
    }
