"""`repos list|allow|disallow` and `wg settings` against the hub double: the `settings.workgroup` event sealed for the
workgroup, the newest verified one wins, the contract's limits, the write right, and the publication of the merge
constraints after every save."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_platform import eventio, wgsettings
from agent_platform.account import Account
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.encoding import body_json, format_time, parse_time
from agent_runner.crypto.event import new_header, seal_event
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.sync.http import TIME_WINDOW_S

from .conftest import Tool
from .fakes.merge_constraints import kept_constraints
from .fakes.merge_constraints import newest as newest_event
from .hubfake import HubFake, User, now_ms_text
from .seeding import default_wg, private_org, reader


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


def test_a_settings_event_names_the_digest_of_its_merge_constraints(tool: Tool, hub: HubFake, account: User) -> None:
    """Every settings event this tool writes names the digest of its merge constraints in its signed header field
    `ref`, in the form of the publication; the hub's and the web client's tests hold the same two digests. Red without
    it: the header's `ref` is empty, and the hub sets nothing for an event a connected agent signed."""
    none = "mc1:deb6065397e7c59616ac33c47ccc317306d2e42b2816c1fdaf3929745c52276b"
    strict = "mc1:f7fc62578af52012121bbdb733faee5c2e9db03a6c40252aafb38b6a73a6b4cd"
    assert wgsettings.constraints_ref(wgsettings.DEFAULTS) == none
    assert wgsettings.constraints_ref({**wgsettings.DEFAULTS, "merge_criteria": {}, "separate_duties": False}) == none
    settings = {
        **wgsettings.DEFAULTS,
        "protected_branches": ["main", "release/*"],
        "merge_criteria": {"passed_verdicts": 1, "checks_green": True, "github_approvals": 2},
        "separate_duties": True,
    }
    assert wgsettings.constraints_ref(settings) == strict
    assert wgsettings.constraints_ref({**settings, "protected_branches": ["release/*", "main"]}) != strict
    wg = default_wg(hub, account)
    code, saved = tool.run(
        "wg",
        "settings",
        "--wg",
        wg,
        "--protected-branch",
        "main",
        "--protected-branch",
        "release/*",
        "--merge-verdicts",
        "1",
        "--merge-checks-green",
        "true",
        "--merge-approvals",
        "2",
        "--separate-duties",
        "true",
    )
    assert code == 0, saved
    header = hub.events[wg][-1]["event"]["header"]
    assert (header["kind"], header["ref"]) == (wgsettings.KIND, strict)
    assert wgsettings.constraints_ref(saved["settings"]) == strict


def test_a_save_the_hub_does_not_take_for_its_form_names_the_update(tool: Tool, hub: HubFake, account: User) -> None:
    """The hub refuses a settings event for its form (`409 client_outdated`): the command fails, says that nothing was
    stored and that a newer `agent-platform` saves it, and publishes nothing."""
    wg = default_wg(hub, account)
    hub.hooks[("POST", "/v1/events")] = lambda body, request: (409, {"error": "client_outdated"})
    code, failed = tool.run("wg", "settings", "--wg", wg, "--merge-approvals", "1")
    assert code != 0
    assert (failed["error"], failed["hub_error"], failed["reason"]) == (
        "hub_refused",
        "client_outdated",
        wgsettings.TOOL_OUTDATED,
    )
    assert failed["next"] == NEXT_FOR_REASON[("hub_refused", wgsettings.TOOL_OUTDATED)]
    assert "Update `agent-platform`" in failed["next"]
    assert sent_constraints(hub, wg) == []
    assert settings_events(hub, wg) == []


def test_a_save_publishes_the_merge_constraints_to_the_hub(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1316 D-7: right after the save the merge constraints go to the hub in the clear with the event's number and
    ID (`PUT /v1/workgroups/{wg}/merge-constraints`), every criterion named."""
    wg = default_wg(hub, account)
    assert tool.run("wg", "settings", "--wg", wg, "--merge-checks-green", "true")[0] == 0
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
    assert code == 0, saved
    assert saved["merge_constraints"] == {"state": "current", "scope_seq": saved["seq"], "newest_seq": saved["seq"]}
    event = hub.events[wg][-1]["event"]["header"]["id"]
    assert saved["event_id"] == event
    assert sent_constraints(hub, wg)[-1] == {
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
    }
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


# --- a save and its publication never come apart unnoticed ---

PUBLISH = "agent-platform wg settings publish --wg <wg_id>"
SAVE_AGAIN = "agent-platform wg settings --wg <wg_id> --pr-draft-default"
SAVES = {
    "wg settings": ("wg", "settings", "--merge-checks-green", "true"),
    "repos allow": ("repos", "allow", "--repo", "acme/lib"),
    "repos disallow": ("repos", "disallow", "--repo", "acme/app"),
}
"""Every command that saves workgroup settings, on a workgroup whose list holds `acme/app`."""


def constraints_path(wg: str) -> str:
    return f"/v1/workgroups/{wg}/merge-constraints"


def sent_constraints(hub: HubFake, wg: str) -> list[Any]:
    """The bodies of every publication the hub got."""
    return [json.loads(r.raw) for r in hub.requests if (r.method, r.path) == ("PUT", constraints_path(wg))]


def settings_events(hub: HubFake, wg: str) -> list[Any]:
    return [item for item in hub.events.get(wg, []) if item["event"]["header"]["kind"] == wgsettings.KIND]


def refuse(hub: HubFake, wg: str, *answers: tuple[Any, ...]) -> None:
    """The next publications get `answers`, each once and the last one from then on; `()` is the fake's own answer."""
    left = list(answers)

    def hook(body: Any, request: Any) -> tuple[Any, ...] | None:
        return (left.pop(0) if len(left) > 1 else left[0]) or None

    hub.hooks[("PUT", constraints_path(wg))] = hook


def conflict(reason: str) -> tuple[int, Any]:
    return 409, {"error": "conflict", "detail": {"reason": reason}}


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits between the attempts of a publication, not slept."""
    found: list[float] = []
    monkeypatch.setattr(wgsettings, "SLEEP", found.append)
    return found


@pytest.fixture
def listed(tool: Tool, hub: HubFake, account: User) -> str:
    """A workgroup whose published settings allow `acme/app`."""
    wg = default_wg(hub, account)
    code, saved = tool.run("repos", "allow", "--wg", wg, "--repo", "acme/app")
    assert (code, saved["merge_constraints"]["state"]) == (0, "current"), saved
    return wg


@pytest.mark.parametrize("command", SAVES)
@pytest.mark.parametrize(
    ("answer", "reason", "step"),
    [
        (conflict("not_settings_author"), "not_settings_author", PUBLISH),
        (conflict("settings_stale"), "settings_stale", PUBLISH),
        (conflict("constraints_mismatch"), "constraints_mismatch", SAVE_AGAIN),
        (conflict("constraints_not_of_event"), "constraints_not_of_event", PUBLISH),
        (conflict("settings_event_unbound"), "settings_event_unbound", SAVE_AGAIN),
        ((404, {"error": "not_found"}), "not_found", PUBLISH),
        ((409, {"error": "conflict", "detail": {"reason": "A text, no code"}}), "conflict", PUBLISH),
    ],
    ids=["not-author", "stale", "mismatch", "not-of-event", "unbound", "no-route", "no-code"],
)
def test_a_refused_publication_fails_every_command_that_saves(
    tool: Tool,
    hub: HubFake,
    listed: str,
    waits: list[float],
    *,
    command: str,
    answer: Any,
    reason: str,
    step: str,
) -> None:
    before = len(settings_events(hub, listed))
    refuse(hub, listed, answer)
    code, failed = tool.run(*SAVES[command], "--wg", listed)
    assert (code, failed["ok"], failed["error"], failed["reason"]) == (1, False, "constraints_unpublished", reason)
    assert step in failed["next"]
    assert "merges nothing for this workgroup" in " ".join(failed["next"].split())
    if ("constraints_unpublished", reason) in NEXT_FOR_REASON:
        # the repair a refusal of the hub names is one the person's connected agent does as well, and the text says so
        assert "connected agent with full access" in failed["next"]
        assert "alike" in failed["next"]
    text = " ".join(failed["next"].split())
    if reason == "settings_stale":
        # the hub takes a publication only from whoever made the save: the text names the step of everybody else too
        assert "The person who made the newest save, or their connected agent with full access, runs" in text
        assert "Everybody else with write access to the workgroup" in text
        assert SAVE_AGAIN in text
        # no publication settles a dispute: there the author saves again too
        assert "While `merge_constraints` is `disputed`, the hub takes no publication for that save" in text
        assert "then the person who made it saves the settings once more as well." in text
    elif reason == "not_settings_author":
        # the author's publication is refused too for a save that names no constraints: the text names the fresh save
        assert "unless the hub answers that with `settings_event_unbound`" in text
        assert "only a fresh save, yours or theirs, publishes any" in text
    elif reason == "constraints_not_of_event":
        # the same command sends the same constraints again, so the text names what changes the answer
        assert "update `agent-platform` first" in text
        assert SAVE_AGAIN in text
    elif ("constraints_unpublished", reason) not in NEXT_FOR_REASON:
        assert "When the save is somebody else's, save the settings once more as your own instead" in text
        assert SAVE_AGAIN in text
    # the settings event is stored, once, and the failure names it; the hub's decision is not asked for again
    stored = settings_events(hub, listed)
    assert len(stored) == before + 1
    assert (failed["stored"], failed["seq"]) == (True, stored[-1]["scope_seq"])
    assert (failed["wg_id"], failed["event_id"]) == (listed, stored[-1]["event"]["header"]["id"])
    assert failed["hub_error"] == answer[1]["error"]
    assert waits == []


@pytest.mark.parametrize("command", SAVES)
def test_a_failure_that_passes_is_repeated_with_one_event_only(
    tool: Tool, hub: HubFake, listed: str, waits: list[float], command: str
) -> None:
    before, sent = len(settings_events(hub, listed)), len(sent_constraints(hub, listed))
    busy = (503, {"error": "unavailable"})
    refuse(hub, listed, busy, (*busy, {"Retry-After": "2"}), (*busy, {"Retry-After": "600"}), ())
    code, saved = tool.run(*SAVES[command], "--wg", listed)
    assert (code, saved["merge_constraints"]["state"]) == (0, "current"), saved
    assert len(settings_events(hub, listed)) == before + 1
    bodies = sent_constraints(hub, listed)[sent:]
    assert len(bodies) == 1 + wgsettings.PUBLISH_RETRIES
    assert all(body == bodies[0] for body in bodies)
    # the backoff's own first wait, then the hub's, at most the cap
    assert 0.8 <= waits[0] <= 1.2
    assert waits[1:] == [2.0, wgsettings.PUBLISH_BACKOFF_CAP_S]


@pytest.mark.parametrize("lost", ["hub_unreachable", "hub_timeout"])
@pytest.mark.parametrize("command", SAVES)
def test_a_lost_publication_names_the_stored_event_and_is_published_again(
    tool: Tool,
    hub: HubFake,
    listed: str,
    waits: list[float],
    *,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    lost: str,
) -> None:
    before = len(settings_events(hub, listed))
    real = Account.call

    def call(self: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        if (method, path) == ("PUT", constraints_path(listed)):
            raise PlatformError(lost)
        return real(self, method, path, body)

    with monkeypatch.context() as patched:
        patched.setattr(Account, "call", call)
        code, failed = tool.run(*SAVES[command], "--wg", listed)
    assert (code, failed["error"], failed["reason"], failed["stored"]) == (1, "constraints_unpublished", lost, True)
    assert "hub_error" not in failed
    assert PUBLISH in failed["next"]
    assert len(waits) == wgsettings.PUBLISH_RETRIES
    [stored] = settings_events(hub, listed)[before:]
    assert failed["seq"] == stored["scope_seq"]
    # the read shows it, and the step the failure names repairs it without another event
    shown = tool.run("wg", "settings", "--wg", listed)[1]
    assert shown["merge_constraints"]["state"] == "stale"
    code, again = tool.run("wg", "settings", "publish", "--wg", listed)
    assert code == 0, again
    assert (again["seq"], again["event_id"]) == (failed["seq"], failed["event_id"])
    assert again["merge_constraints"] == {"state": "current", "scope_seq": again["seq"], "newest_seq": again["seq"]}
    assert len(settings_events(hub, listed)) == before + 1
    assert tool.run("wg", "settings", "--wg", listed)[1]["merge_constraints"] == again["merge_constraints"]


def test_an_answer_that_does_not_verify_is_repeated(
    tool: Tool, hub: HubFake, listed: str, waits: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Such as the page of a proxy before the hub: nobody knows whether the hub took the publication."""
    real, failures = Account.call, [PlatformError("hub_refused", reason="response_unsigned")]

    def call(self: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        answer = real(self, method, path, body)
        if method == "PUT" and failures:
            raise failures.pop()
        return answer

    monkeypatch.setattr(Account, "call", call)
    code, saved = tool.run("repos", "allow", "--wg", listed, "--repo", "acme/lib")
    assert (code, saved["merge_constraints"]["state"], len(waits)) == (0, "current", 1), saved


def test_the_repetition_of_a_failed_change_is_no_success(tool: Tool, hub: HubFake, listed: str) -> None:
    """The list already holds the repository after a save that was not published, so the same command again changes
    nothing; it still fails until the constraints are published."""
    refuse(hub, listed, conflict("not_settings_author"))
    seq = tool.run("repos", "allow", "--wg", listed, "--repo", "acme/lib")[1]["seq"]
    del hub.hooks[("PUT", constraints_path(listed))]
    code, failed = tool.run("repos", "allow", "--wg", listed, "--repo", "acme/lib")
    assert (code, failed["error"], failed["reason"]) == (1, "constraints_unpublished", "stale")
    assert (failed["changed"], failed["stored"], failed["seq"]) == (False, True, seq)
    assert PUBLISH in failed["next"]
    kept_constraints(hub).rows[listed].update(scope_seq=seq, disputed=True)
    failed = tool.run("repos", "allow", "--wg", listed, "--repo", "acme/lib")[1]
    assert failed["reason"] == "constraints_mismatch"
    assert SAVE_AGAIN in failed["next"]
    # a dispute ends with a new event
    assert tool.run("wg", "settings", "publish", "--wg", listed)[1]["reason"] == "constraints_mismatch"
    assert tool.run("wg", "settings", "--wg", listed, "--pr-draft-default", "true")[0] == 0
    code, unchanged = tool.run("repos", "allow", "--wg", listed, "--repo", "acme/lib")
    assert (code, unchanged["changed"], unchanged["merge_constraints"]["state"]) == (0, False, "current")


def test_a_change_of_nothing_without_any_settings_succeeds(tool: Tool, hub: HubFake, account: User) -> None:
    """No save was ever made, so none is unpublished; the state still names the step."""
    wg = default_wg(hub, account)
    code, unchanged = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/none")
    assert (code, unchanged["changed"], unchanged["merge_constraints"]["state"]) == (0, False, "unpublished")


def test_publishing_a_workgroup_without_settings_sends_the_defaults(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    code, done = tool.run("wg", "settings", "publish", "--wg", wg)
    assert code == 0, done
    assert (done["status"], done["seq"], done["event_id"]) == ("none", 0, None)
    assert sent_constraints(hub, wg) == [wgsettings.constraints_body(wgsettings.DEFAULTS, 0, None)]
    assert (done["separate_duties"], done["protected_branches"]) == (False, [])
    assert done["merge_criteria"]["verdict_profile"] == "review"
    assert settings_events(hub, wg) == []
    refuse(hub, wg, conflict("settings_stale"))
    failed = tool.run("wg", "settings", "publish", "--wg", wg)[1]
    assert (failed["error"], failed["stored"], failed["seq"]) == ("constraints_unpublished", False, 0)


def test_publishing_takes_no_setting_and_needs_write_access(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    other, _bob, _org, wg = reader(tool, hub, tmp_path)
    for option in (
        ("--protected-branch", "main"),
        ("--pr-draft-default", "true"),
        ("--fixed-task", "acme/app="),
        ("--merge-verdicts", "0"),
    ):
        code, refused = tool.run("wg", "settings", "publish", "--wg", wg, *option)
        assert (code, refused["error"], refused["reason"]) == (1, "invalid_argument", "publish_options"), option
    assert tool.run("wg", "settings", "nothing", "--wg", wg)[1]["error"] == "invalid_argument"
    assert other.run("wg", "settings", "publish", "--wg", wg)[1]["error"] == "no_write_access"
    assert (sent_constraints(hub, wg), settings_events(hub, wg)) == ([], [])


def test_settings_that_do_not_fit_the_contract_are_not_published(tool: Tool, hub: HubFake, account: User) -> None:
    """Readers apply the defaults for them, which may be weaker than what was meant."""
    wg = default_wg(hub, account)
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, "pr_draft_default": "yes"})
    code, failed = tool.run("wg", "settings", "publish", "--wg", wg)
    assert (code, failed["error"], failed["reason"]) == (1, "constraints_unpublished", "settings_invalid")
    assert sent_constraints(hub, wg) == []


@pytest.mark.parametrize("old_hub", [False, True], ids=["named", "derived"])
def test_the_read_shows_the_state_of_the_kept_constraints(
    tool: Tool, hub: HubFake, account: User, old_hub: bool
) -> None:
    """The state the hub names, or for a hub from before the field the one its other fields say; one more request."""
    wg = default_wg(hub, account)
    kept = kept_constraints(hub)
    kept.old_hub = old_hub

    def shown() -> dict[str, Any]:
        seen = len(hub.requests)
        found = tool.run("wg", "settings", "--wg", wg)[1]
        asked = [r.path for r in hub.requests[seen:] if r.path.endswith("/merge-constraints")]
        assert asked == [constraints_path(wg)]
        state: dict[str, Any] = found["merge_constraints"]
        return state

    found = shown()
    assert (found["state"], found["scope_seq"], found["newest_seq"]) == ("unpublished", None, 0)
    assert PUBLISH in found["next"]
    seq = tool.run("wg", "settings", "--wg", wg, "--pr-draft-default", "false")[1]["seq"]
    assert shown() == {"state": "current", "scope_seq": seq, "newest_seq": seq}
    kept.rows[wg]["disputed"] = True
    found = shown()
    assert found["state"] == "disputed"
    assert SAVE_AGAIN in found["next"]
    # the dispute was one of its own event: a newer save makes it stale
    own_event(hub, account, wg, wgsettings.DEFAULTS)
    found = shown()
    assert (found["state"], found["scope_seq"], found["newest_seq"]) == ("stale", seq, seq + 1)
    assert PUBLISH in found["next"]
    # nothing kept although settings are stored
    del kept.rows[wg]
    found = shown()
    assert (found["state"], found["scope_seq"], found["newest_seq"]) == ("stale", None, seq + 1)


def test_the_read_never_fails_for_the_state(
    tool: Tool, hub: HubFake, listed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[tuple[tuple[int, Any], str]] = [
        ((404, {"error": "not_found"}), "not_found"),
        ((200, {"newest_seq": 1}), "response_invalid"),
        ((200, {"constraints": None}), "response_invalid"),
        ((200, {"constraints": "x", "newest_seq": 1}), "response_invalid"),
    ]
    for answer, reason in answers:

        def fixed(body: Any, request: Any, answer: tuple[int, Any] = answer) -> tuple[int, Any]:
            return answer

        hub.hooks[("GET", constraints_path(listed))] = fixed
        code, shown = tool.run("wg", "settings", "--wg", listed)
        assert (code, shown["settings"]["repositories"]) == (0, ["acme/app"])
        assert shown["merge_constraints"] == {"state": None, "reason": reason}
    real = Account.call

    def failing(code: str) -> Any:
        def call(self: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
            if path == constraints_path(listed):
                raise PlatformError(code)
            return real(self, method, path, body)

        return call

    monkeypatch.setattr(Account, "call", failing("hub_unreachable"))
    shown = tool.run("wg", "settings", "--wg", listed)[1]
    assert shown["merge_constraints"] == {"state": None, "reason": "hub_unreachable"}
    # but a change of nothing may repeat a save that was not published: without the state it is no success
    code, failed = tool.run("repos", "allow", "--wg", listed, "--repo", "acme/app")
    assert (code, failed["reason"], failed["cause"]) == (1, "state_unconfirmed", "hub_unreachable")
    # a revoked agent is no missing state
    monkeypatch.setattr(Account, "call", failing("agent_revoked"))
    assert tool.run("wg", "settings", "--wg", listed)[1]["error"] == "agent_revoked"


UNCHANGED = {
    "allow": ("repos", "allow", "--repo", "acme/app"),
    "disallow": ("repos", "disallow", "--repo", "acme/none"),
}
"""The changes that change nothing on a workgroup whose list holds `acme/app`."""


def kept_answer(state: object, *, seq: int = 1, newest: object = 1, disputed: object = False) -> tuple[int, Any]:
    kept = {"scope_seq": seq, "current": seq == newest, "disputed": disputed}
    return 200, {"constraints": kept, "newest_seq": newest, "state": state}


@pytest.mark.parametrize("command", UNCHANGED)
@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        ((403, {"error": "forbidden"}), "forbidden"),
        ((404, {"error": "not_found"}), "not_found"),
        ((503, {"error": "unavailable"}), "unavailable"),
        ((200, {}), "response_invalid"),
        ((200, {"state": "current"}), "response_invalid"),
        ((200, {"constraints": None, "newest_seq": 1, "state": "current"}), "response_invalid"),
        (kept_answer("paused"), "response_invalid"),
        (kept_answer(None), "response_invalid"),
        (kept_answer("current", newest="1"), "response_invalid"),
        (kept_answer("current", newest=2), "response_invalid"),
        (kept_answer("current", disputed=None), "response_invalid"),
    ],
    ids=[
        "forbidden",
        "not-readable",
        "unavailable",
        "empty",
        "state-alone",
        "current-of-none",
        "unknown-state",
        "null-state",
        "malformed-seq",
        "current-of-older",
        "malformed-dispute",
    ],
)
def test_a_change_of_nothing_needs_the_confirmed_state(
    tool: Tool, hub: HubFake, listed: str, *, command: str, answer: tuple[int, Any], cause: str
) -> None:
    hub.hooks[("GET", constraints_path(listed))] = lambda body, request: answer
    before = len(settings_events(hub, listed)), len(sent_constraints(hub, listed))
    code, failed = tool.run(*UNCHANGED[command], "--wg", listed)
    assert (code, failed["ok"], failed["error"]) == (1, False, "constraints_unpublished"), failed
    assert (failed["reason"], failed["cause"]) == ("state_unconfirmed", cause)
    assert (failed["changed"], failed["stored"]) == (False, True)
    assert failed["seq"] == settings_events(hub, listed)[-1]["scope_seq"]
    assert PUBLISH in failed["next"]
    assert (len(settings_events(hub, listed)), len(sent_constraints(hub, listed))) == before


@pytest.mark.parametrize("command", UNCHANGED)
def test_a_change_of_nothing_by_the_state_the_hub_names(tool: Tool, hub: HubFake, listed: str, command: str) -> None:
    code, unchanged = tool.run(*UNCHANGED[command], "--wg", listed)
    assert (code, unchanged["changed"], unchanged["merge_constraints"]["state"]) == (0, False, "current")
    row = kept_constraints(hub).rows[listed]
    row["disputed"] = True
    code, failed = tool.run(*UNCHANGED[command], "--wg", listed)
    assert (code, failed["reason"], failed["changed"], failed["stored"]) == (1, "constraints_mismatch", False, True)
    assert SAVE_AGAIN in failed["next"]
    row.update(disputed=False, scope_seq=0)
    code, failed = tool.run(*UNCHANGED[command], "--wg", listed)
    assert (code, failed["reason"], failed["changed"], failed["stored"]) == (1, "stale", False, True)
    assert PUBLISH in failed["next"]


def test_a_change_of_nothing_at_a_hub_without_the_route_succeeds(tool: Tool, hub: HubFake, listed: str) -> None:
    """The hub answers a missing route as it answers a workgroup the caller may not read; that it serves the workgroup
    itself tells them apart."""
    hub.hooks[("GET", constraints_path(listed))] = lambda body, request: (404, {"error": "not_found"})
    hub.hooks[("GET", f"/v1/workgroups/{listed}")] = lambda body, request: (200, {"id": listed})
    code, unchanged = tool.run("repos", "allow", "--wg", listed, "--repo", "acme/app")
    assert (code, unchanged["changed"]) == (0, False), unchanged
    assert unchanged["merge_constraints"] == {"state": None, "reason": "hub_outdated"}


def test_settings_only_the_hub_names_are_stored_settings(tool: Tool, hub: HubFake, account: User) -> None:
    """Such as an event this user cannot open: the workgroup is not one without settings."""
    wg = default_wg(hub, account)
    hub.hooks[("GET", constraints_path(wg))] = lambda body, request: (
        200,
        {"constraints": None, "newest_seq": 7, "state": "stale"},
    )
    code, failed = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/none")
    assert (code, failed["reason"], failed["stored"], failed["seq"]) == (1, "stale", True, 7)


@pytest.mark.parametrize("command", [*SAVES.values(), ("wg", "settings", "publish")], ids=[*SAVES, "publish"])
@pytest.mark.parametrize("field", ["scope_seq", "current", "disputed"])
def test_a_publication_counts_only_with_the_answer_that_confirms_it(
    tool: Tool, hub: HubFake, listed: str, command: tuple[str, ...], field: str
) -> None:
    def hook(body: Any, request: Any) -> tuple[int, Any]:
        answer = {"scope_seq": body["scope_seq"], "current": True, "disputed": False}
        del answer[field]
        return 200, answer

    hub.hooks[("PUT", constraints_path(listed))] = hook
    code, failed = tool.run(*command, "--wg", listed)
    assert (code, failed["error"], failed["reason"]) == (1, "constraints_unpublished", "state_unconfirmed")
    assert (failed["cause"], failed["stored"]) == ("response_invalid", True)
    assert failed["seq"] == settings_events(hub, listed)[-1]["scope_seq"]
    assert PUBLISH in failed["next"]


# ------------------------------------------------------------ the kept constraints are those of the saved settings


def kept_row(hub: HubFake, wg: str, **values: Any) -> dict[str, Any]:
    """The constraints the hub keeps for the newest settings event of `wg`, published by somebody else: every default
    written out unless `values` say otherwise."""
    seq, event = newest_event(hub, wg)
    published = {"published_kind": "user", "published_by": uuid7(), "published_at": now_ms_text()}
    row = {**wgsettings.constraints_body({}, seq, event), **values, **published, "disputed": False}
    kept_constraints(hub).rows[wg] = row
    return row


@pytest.mark.parametrize("unset", [{}, {"merge_criteria": None, "separate_duties": None}], ids=["absent", "null"])
def test_settings_that_name_no_criterion_equal_the_kept_defaults(
    tool: Tool, hub: HubFake, account: User, unset: dict[str, Any]
) -> None:
    """Saved settings without merge criteria and without the separation of duties, and kept constraints with every
    default written out, are the same: reading them publishes nothing and disputes nothing, and the state stays
    `current`. Settings that hold nulls there do not fit the contract and are not compared at all."""
    wg = default_wg(hub, account)
    own_event(hub, account, wg, {**wgsettings.DEFAULTS, **unset})
    row = kept_row(hub, wg)
    assert row["merge_criteria"] == {
        "passed_verdicts": 0,
        "verdict_profile": "review",
        "checks_green": False,
        "github_approvals": 0,
    }
    assert (row["separate_duties"], row["protected_branches"]) == (False, [])
    code, shown = tool.run("wg", "settings", "--wg", wg)
    assert (code, shown["status"]) == (0, "invalid" if unset else "set"), shown
    assert shown["merge_constraints"] == {"state": "current", "scope_seq": 1, "newest_seq": 1}
    code, unchanged = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/none")
    assert (code, unchanged["changed"], unchanged["merge_constraints"]["state"]) == (0, False, "current"), unchanged
    assert (sent_constraints(hub, wg), row["disputed"], len(settings_events(hub, wg))) == ([], False, 1)


def test_kept_constraints_other_than_the_saved_ones_are_contested(tool: Tool, hub: HubFake, account: User) -> None:
    """Whoever reads the settings with write access compares what the hub keeps for that settings event with them, the
    patterns in their order: on a difference the constraints of the saved settings are published, which the hub answers
    with the dispute, and no command reports `current` until the settings are saved again."""
    wg = default_wg(hub, account)
    code, saved = tool.run(
        "wg", "settings", "--wg", wg, "--protected-branch", "main", "--protected-branch", "release/*"
    )
    assert code == 0, saved
    own = wgsettings.constraints_body(saved["settings"], saved["seq"], saved["event_id"])
    assert tool.run("wg", "settings", "--wg", wg)[1]["merge_constraints"]["state"] == "current"
    assert sent_constraints(hub, wg) == [own]  # the save's own publication: the read of equal ones sends none
    row = kept_constraints(hub).rows[wg]
    row["protected_branches"] = ["release/*", "main"]
    code, shown = tool.run("wg", "settings", "--wg", wg)
    found = shown["merge_constraints"]
    assert (found["state"], found["scope_seq"], found["newest_seq"]) == ("disputed", saved["seq"], saved["seq"])
    assert SAVE_AGAIN in found["next"]
    assert (sent_constraints(hub, wg), row["disputed"]) == ([own, own], True)
    # the dispute is the effect the read wanted: the hub's answer to its publication is no part left undone
    assert (code, shown["ok"], "refused" in shown) == (0, True, False), shown
    code, failed = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/none")
    assert (code, failed["reason"], failed["changed"]) == (1, "constraints_mismatch", False)
    # the next save ends the dispute; a change of nothing finds a difference as well
    assert tool.run("wg", "settings", "--wg", wg, "--merge-checks-green", "true")[0] == 0
    kept_constraints(hub).rows[wg]["merge_criteria"] = own["merge_criteria"]  # without the green checks
    code, failed = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/none")
    assert (code, failed["error"], failed["reason"]) == (1, "constraints_unpublished", "constraints_mismatch"), failed
    assert kept_constraints(hub).rows[wg]["disputed"] is True
    assert tool.run("wg", "settings", "--wg", wg, "--pr-draft-default", "true")[0] == 0
    code, unchanged = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/none")
    assert (code, unchanged["merge_constraints"]["state"]) == (0, "current"), unchanged


@pytest.mark.parametrize("last", ["constraints_mismatch", "not_settings_author"])
def test_a_contest_repeated_after_a_failure_that_passes_counts_once(
    tool: Tool, hub: HubFake, account: User, waits: list[float], last: str
) -> None:
    """The publication of a contest that first meets a busy hub is sent again, and only the answer to the repetition
    stands for it: the dispute it reaches is a success, and a refusal is named once."""
    wg = default_wg(hub, account)
    assert tool.run("wg", "settings", "--wg", wg, "--protected-branch", "main")[0] == 0
    kept_constraints(hub).rows[wg]["protected_branches"] = ["release/*"]
    refuse(hub, wg, (503, {"error": "unavailable"}), conflict(last))
    code, shown = tool.run("wg", "settings", "--wg", wg)
    assert len(waits) == 1
    if last == "constraints_mismatch":
        assert (code, shown["ok"], "refused" in shown) == (0, True, False), shown
        assert shown["merge_constraints"]["state"] == "disputed"
    else:
        assert (code, shown["error"]) == (1, "partly_refused"), shown
        assert [(item["step"], item["reason"]) for item in shown["refused"]] == [("contest_merge_constraints", last)]


def test_a_contest_that_fails_in_every_attempt_is_named_once_with_the_last_failure(
    tool: Tool, hub: HubFake, account: User, waits: list[float]
) -> None:
    wg = default_wg(hub, account)
    assert tool.run("wg", "settings", "--wg", wg, "--protected-branch", "main")[0] == 0
    kept_constraints(hub).rows[wg]["protected_branches"] = ["release/*"]
    refuse(hub, wg, (503, {"error": "unavailable"}), (502, {"error": "unavailable"}))
    code, shown = tool.run("wg", "settings", "--wg", wg)
    assert (code, shown["error"], len(waits)) == (1, "partly_refused", wgsettings.PUBLISH_RETRIES), shown
    [named] = shown["refused"]
    assert (named["step"], named["status"]) == ("contest_merge_constraints", 502)
    found = shown["merge_constraints"]
    assert (found["state"], found["reason"]) == (None, "constraints_differ")


def test_a_difference_that_is_not_contested_is_never_shown_as_current(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """A reader publishes nothing, and a publication the hub refuses for another reason disputes nothing: the read
    names the difference instead of `current`, and a change of nothing fails."""
    other, _bob, _org, wg = reader(tool, hub, tmp_path)
    assert tool.run("wg", "settings", "--wg", wg, "--merge-checks-green", "true")[0] == 0
    row = kept_constraints(hub).rows[wg]
    row["separate_duties"] = True
    sent = len(sent_constraints(hub, wg))
    found = other.run("wg", "settings", "--wg", wg)[1]["merge_constraints"]
    assert (found["state"], found["reason"], found["cause"]) == (None, "constraints_differ", "no_write_access")
    assert (len(sent_constraints(hub, wg)), row["disputed"]) == (sent, False)
    refuse(hub, wg, conflict("not_settings_author"))
    code, shown = tool.run("wg", "settings", "--wg", wg)
    found = shown["merge_constraints"]
    assert (found["state"], found["reason"], found["cause"]) == (None, "constraints_differ", "not_settings_author")
    named = [(item["step"], item["reason"]) for item in shown["refused"]]
    assert (code, shown["error"]) == (1, "partly_refused")
    assert named == [("contest_merge_constraints", "not_settings_author")]
    code, failed = tool.run("repos", "disallow", "--wg", wg, "--repo", "acme/none")
    assert (code, failed["error"], failed["reason"]) == (1, "constraints_unpublished", "constraints_differ"), failed
    assert (failed["cause"], failed["changed"], failed["stored"]) == ("not_settings_author", False, True)
    assert SAVE_AGAIN in failed["next"]


def test_settings_this_user_cannot_read_are_never_compared(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the key of the settings event there is nothing to compare: the defaults this user sees instead are
    never published, whatever the hub keeps and whichever event it names."""
    wg = default_wg(hub, account)
    hidden = own_event(hub, account, wg, {**wgsettings.DEFAULTS, "protected_branches": ["main"]})
    row = kept_row(hub, wg, protected_branches=["main"], separate_duties=True)
    real = eventio.open_all

    def without_key(*args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        events, skipped = real(*args, **kwargs)
        locked = [{**{k: v for k, v in e.items() if k != "body"}, "locked": True} for e in events if e["id"] == hidden]
        return [e for e in events if e["id"] != hidden] + locked, skipped

    monkeypatch.setattr(wgsettings, "open_all", without_key)
    shown = tool.run("wg", "settings", "--wg", wg)[1]
    assert (shown["status"], shown["seq"], shown["merge_constraints"]["state"]) == ("none", 0, "current"), shown
    # also when the hub names no settings event and keeps other constraints than the defaults
    kept = {**wgsettings.constraints_body({"separate_duties": True}, 0, None), "current": True, "disputed": False}
    hub.hooks[("GET", constraints_path(wg))] = lambda body, request: (
        200,
        {"constraints": kept, "newest_seq": 0, "state": "current"},
    )
    assert tool.run("wg", "settings", "--wg", wg)[1]["merge_constraints"]["state"] == "current"
    assert (sent_constraints(hub, wg), row["disputed"]) == ([], False)
