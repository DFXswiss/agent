"""The auto-fix of merge conflicts in the agent tool (ADR-1088 sections 1, 7, 8, 9, 10 and 13): the instruction v2 as a
person sends it, the `pull_id` and `auto_fix` of a link in `pr show` and `pr list` as the hub decided them, `pr
auto-fix` once per pull request of the hub's central state, no recheck of any read, and the chat line of
`pr.fix_instruction` in `task follow` - against the hub double of `fakes/pulls.py`, with the feature switch
`auto_fix_conflicts` of `GET /v1/config` on and off."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import autofix, devicereq, pulls, tasks
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import fix_instruction

from .conftest import Tool
from .fakes.pulls import NO_FIX, device_link, index, keep_pull
from .fakes.relay import relay
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, User
from .seeding import assign_device, default_wg, new_task

BRIEF = """Platform instruction "fix merge conflicts" (v2, priority 1) for pull request Octo/Repo#5:
0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits until \
step 9.
1. Call github.merge_base with {"repo": "Octo/Repo", "number": 5}.
2. If the result says up_to_date, say so and go on with step 9.
3. If it is refused with merge_unsupported, branch_protected or repo_not_allowed, say so with the refusal's message \
and go on with step 9.
4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both sides; \
remove every conflict marker; record a decision for every conflict without markers.
5. Run the targeted tests of the files the merge changed, as far as the repository's rules allow them before a \
review, and fix what the merge broke before you commit.
6. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the same \
branch.
7. The merge commit is a new head: repeat the reviews the repository's rules require for it (a new Review 1 comment \
for the new head before any CI of it), as for every new head.
8. Never merge, close or force-push the pull request; if a resolution needs a decision of a person, ask with \
human.question and wait for the answer.
9. Then go back to the work you were doing before this instruction."""
"""ADR-1088 section 9, as a person sends it (without the reason line of the hub's order)."""
ORDER = "01930033-0000-7000-8000-0000000000aa"
FIX = {
    "setting": "on",
    "effective": True,
    "state": "handed",
    "reason": None,
    "last_ordered_at": "2026-12-14T10:02:33.000Z",
    "order": {"id": ORDER, "state": "handed", "at": "2026-12-14T10:02:33.000Z"},
    "step": None,
}
INSTALL = "https://github.com/apps/dfx-agent/installations/new/permissions?target_id=7"
"""The hub's step for a fork it cannot write (ADR-1088 section 8), in the clear."""
BLOCKED = {
    **FIX,
    "state": "blocked",
    "reason": "fork_unwritable",
    "order": None,
    "last_ordered_at": None,
    "step": {"reason": "fork_unwritable", "url": INSTALL},
}
STEP = {"reason": "fork_unwritable", "text": autofix.STEPS["fork_unwritable"], "url": INSTALL}
ENUMS = Path(__file__).resolve().parents[3] / "contracts" / "enums"
CHAT = {
    "order_id": ORDER,
    "repo": "Octo/Repo",
    "number": 5,
    "head_sha": "a" * 40,
    "base_ref": "develop",
    "base_sha": "b" * 40,
    "instruction_version": 2,
    "priority": 1,
    "session_id": "01930033-0000-7000-8000-0000000000bb",
}
LINE = (
    "agent.dfx.swiss sent the instruction 'fix merge conflicts' (priority 1) for Octo/Repo#5: head aaaaaaaaaaaa, base"
    " develop at bbbbbbbbbbbb"
)


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devicereq, "POLL_S", 0.01)
    monkeypatch.setattr(pulls, "RECHECK_S", 0.0)
    monkeypatch.setattr(tasks, "FOLLOW_POLL_S", 0.01)


def switch(hub: HubFake, on: bool) -> None:
    hub.features = {"work_management": True, autofix.FEATURE: on}


def pull_state(repo: str, number: int, **changes: Any) -> dict[str, Any]:
    """A found `pull_state` with a conflict (changed by `changes`), as `test_pulls.state`."""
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


def device_answers(hub: HubFake, *changes: dict[str, Any]) -> None:
    """The device's answers to the next reads: per read every named pull request with `changes[i]`."""

    def answer(extra: dict[str, Any]) -> Any:
        def read(body: dict[str, Any]) -> dict[str, Any]:
            return {"step": "done", "pulls": [pull_state(i["repo"], i["number"]) | extra for i in body["pulls"]]}

        return read

    relay(hub).script["github.pull_status"] = [[(answer(extra), True)] for extra in changes]


def puts(hub: HubFake) -> list[tuple[str, Any]]:
    """`(path, body)` of every request to a setting route of auto-fix, in order."""
    return [(r.path, json.loads(r.raw)) for r in hub.requests if r.method == "PUT" and r.path.endswith("/auto-fix")]


def setting_path(pull: dict[str, Any]) -> str:
    return f"/v1/orgs/{pull['org']}/pulls/{pull['id']}/auto-fix"


# --- the instruction v2 ---


def test_the_instruction_is_v2_of_the_shared_module() -> None:
    assert pulls.INSTRUCTION is fix_instruction.INSTRUCTION
    assert pulls.INSTRUCTION_VERSION == fix_instruction.INSTRUCTION_VERSION == 2
    assert pulls.instruction("Octo/Repo", 5) == BRIEF
    assert "Sent by agent.dfx.swiss" not in pulls.instruction("Octo/Repo", 5)


def test_fix_conflicts_sends_v2_without_the_reason_line(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, _wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    device_answers(hub, {})
    sent = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (sent["instruction"], sent["instruction_version"]) == (BRIEF, 2)
    assert tool.run("task", "show", "--task", task)[1]["events"][-1]["body"]["text"] == BRIEF


# --- the pull request's auto_fix ---


def test_valid_auto_fix() -> None:
    assert autofix.valid_auto_fix(NO_FIX)
    assert autofix.valid_auto_fix(FIX)
    assert autofix.valid_auto_fix(BLOCKED)
    for state in autofix.ORDER_STATES:
        assert autofix.valid_auto_fix({**FIX, "order": {**FIX["order"], "state": state}}), state  # type: ignore[dict-item]
    for reason in autofix.REASONS:
        assert autofix.valid_auto_fix({**BLOCKED, "reason": reason, "step": {"reason": reason, "url": None}}), reason
    order = FIX["order"]
    step = BLOCKED["step"]
    assert isinstance(order, dict)
    assert isinstance(step, dict)
    for wrong in (
        "x",
        None,
        {**FIX, "extra": 1},
        {key: value for key, value in FIX.items() if key != "order"},
        {key: value for key, value in FIX.items() if key != "step"},
        {**FIX, "setting": "inherit"},
        {**FIX, "effective": 1},
        {**FIX, "state": "done"},
        {**BLOCKED, "reason": "because"},
        {**BLOCKED, "step": "x"},
        {**BLOCKED, "step": {**step, "extra": 1}},
        {**BLOCKED, "step": {"reason": "fork_unwritable"}},
        {**BLOCKED, "step": {**step, "reason": "because"}},
        {**BLOCKED, "step": {**step, "url": 5}},
        {**BLOCKED, "step": {**step, "url": "http://github.com/apps/x"}},
        {**BLOCKED, "step": {**step, "url": "https://github.com/a b"}},
        {**BLOCKED, "step": {**step, "url": "https://github.com/\n"}},
        {**BLOCKED, "step": {**step, "url": "https://" + "a" * autofix.URL_MAX}},
        {**BLOCKED, "step": {"task_id": ORDER, "sealed": "AAAA"}},
        {**FIX, "last_ordered_at": 5},
        {**FIX, "order": "x"},
        {**FIX, "order": {**order, "extra": 1}},
        {**FIX, "order": {**order, "id": 5}},
        {**FIX, "order": {**order, "id": "not-an-id"}},
        {**FIX, "order": {**order, "state": "done"}},
        {**FIX, "order": {**order, "at": None}},
    ):
        assert not autofix.valid_auto_fix(wrong), wrong


def test_valid_pull_id() -> None:
    assert autofix.valid_pull_id(None)
    assert autofix.valid_pull_id(ORDER)
    for wrong in (5, "x", "01930033-0000-4000-8000-0000000000aa", ""):
        assert not autofix.valid_pull_id(wrong), wrong


def test_the_closed_lists_are_the_contracts() -> None:
    states = json.loads((ENUMS / "auto-fix-states.json").read_text(encoding="utf-8"))
    assert (list(autofix.ORDER_STATES), list(autofix.STATES)) == (states["states"], states["link_states"])
    reasons = json.loads((ENUMS / "auto-fix-reasons.json").read_text(encoding="utf-8"))["reasons"]
    assert set(autofix.REASONS) == set(reasons)
    assert len(autofix.REASONS) == len(reasons)


def test_the_line_and_the_step_show_the_hubs_answer() -> None:
    assert autofix.auto_fix_line(None) is None
    assert autofix.auto_fix_line(NO_FIX) == "Auto-fix: on"
    assert autofix.auto_fix_line(FIX) == "Auto-fix: on - handed - last sent 2026-12-14 10:02 UTC"
    assert autofix.auto_fix_line({**FIX, "state": "idle"}) == "Auto-fix: on - last sent 2026-12-14 10:02 UTC"
    assert autofix.auto_fix_line({**NO_FIX, "setting": "off", "effective": False}) == "Auto-fix: off"
    assert autofix.auto_fix_line({**NO_FIX, "effective": False}) == "Auto-fix: on (not in effect)"
    assert autofix.auto_fix_line(BLOCKED) == "Auto-fix: on - blocked: fork_unwritable"
    assert autofix.auto_fix_line({**BLOCKED, "reason": None}) == "Auto-fix: on - blocked"
    assert autofix.auto_fix_line({**NO_FIX, "last_ordered_at": "yesterday"}) == "Auto-fix: on - last sent yesterday"
    assert autofix.step_of(None) is None
    assert autofix.step_of(FIX) is None
    # the hub's step as it is: its reason, the fixed text of that reason and its link
    assert autofix.step_of(BLOCKED) == STEP
    assert autofix.step_of({**BLOCKED, "reason": "no_task"}) == STEP
    # a step without a link, and a blocked state without a step: the fixed text alone
    refused = {**BLOCKED, "reason": "branch_protected", "step": {"reason": "branch_protected", "url": None}}
    fixed = {"reason": "branch_protected", "text": autofix.STEPS["branch_protected"], "url": None}
    assert autofix.step_of(refused) == fixed
    assert autofix.step_of({**refused, "step": None}) == fixed
    assert "GitHub App" in autofix.STEPS["fork_unwritable"]
    assert set(autofix.STEPS) == set(autofix.REASONS)
    assert autofix.fields(None) == {"auto_fix": None, "auto_fix_line": None, "auto_fix_step": None}
    assert autofix.fields({**FIX, "state": 1}) is None
    assert autofix.fields(BLOCKED) == {
        "auto_fix": BLOCKED,
        "auto_fix_line": "Auto-fix: on - blocked: fork_unwritable",
        "auto_fix_step": STEP,
    }


def test_pr_show_and_list_carry_the_pull_requests_auto_fix(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    first = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    # the feature off (the hub sends no field): null
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]["links"]
    assert [(i["pull_id"], i["auto_fix"], i["auto_fix_line"], i["auto_fix_step"]) for i in listed] == [
        (None, None, None, None)
    ] * 2
    pull = keep_pull(hub, [first], BLOCKED)
    shown = tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0]
    assert (shown["pull_id"], shown["auto_fix"], shown["auto_fix_line"], shown["auto_fix_step"]) == (
        pull["id"],
        BLOCKED,
        "Auto-fix: on - blocked: fork_unwritable",
        STEP,
    )
    listed = tool.run("pr", "list", "--task", task, "--no-status")[1]["links"]
    assert [(i["pull_id"], i["auto_fix_line"]) for i in listed] == [
        (None, None),
        (pull["id"], "Auto-fix: on - blocked: fork_unwritable"),
    ]
    assert listed[1]["auto_fix_step"] == STEP
    assert [i["auto_fix_dropped"] for i in listed] == [False, False]
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert (listed["unverified"], listed["auto_fix_unverified"]) == (0, 0)
    assert tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["auto_fix_unverified"] == 0
    # a link whose auto_fix or pull_id is of another form stays, without any auto-fix field, and is counted (as the
    # web client keeps it)
    dropped = {
        "pull_id": None,
        "auto_fix": None,
        "auto_fix_line": None,
        "auto_fix_step": None,
        "auto_fix_dropped": True,
    }
    switch(hub, True)
    for broken in ("auto_fix", "pull_id"):
        if broken == "auto_fix":
            first["auto_fix"] = {**FIX, "state": "fixing"}
        else:
            del first["auto_fix"]
            pull["id"] = "not-an-id"
        listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
        assert ([i["number"] for i in listed["links"]], listed["unverified"], listed["auto_fix_unverified"]) == (
            [6, 5],
            0,
            1,
        ), broken
        kept = listed["links"][1]
        assert ({key: kept[key] for key in dropped}, kept["task_id"], kept["repo"]) == (dropped, task, "Octo/Repo")
        assert listed["links"][0]["auto_fix_dropped"] is False
        shown = tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]
        assert (shown["unverified"], shown["auto_fix_unverified"]) == (0, 1), broken
        assert {key: shown["links"][0][key] for key in dropped} == dropped
        # a dropped pull_id offers no setting
        assert tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]["reason"] == autofix.NOT_KEPT
    assert puts(hub) == []


def test_no_read_sends_a_recheck(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1088 Part D: the hub reads GitHub itself; a fresh read through a device names nothing to the hub."""
    switch(hub, True)
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    link["watch"] = {
        "state": "clean",
        "checked_at": "2026-12-14T10:00:00.000Z",
        "conflict_since": None,
        "told_at": None,
        "current": True,
    }
    keep_pull(hub, [link])
    device_answers(hub, {}, {})
    listed = tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]
    assert (listed[0]["merge_state"], "recheck" in listed[0]) == ("conflict", False)
    shown = tool.run("pr", "show", "Octo/Repo#5", "--fresh")[1]
    assert (shown["merge_state"], "recheck" in shown["links"][0]) == ("conflict", False)
    assert [r.path for r in hub.requests if r.method == "POST" and "/pr-links/" in r.path] == []
    assert not hasattr(pulls, "recheck")


# --- pr auto-fix ---


def test_pr_auto_fix_shows_and_sets_the_pull_request(tool: Tool, hub: HubFake, account: User) -> None:
    switch(hub, True)
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    ordered = {**FIX, "state": "ordered", "order": {**FIX["order"], "state": "ordered"}}  # type: ignore[dict-item]
    pull = keep_pull(hub, [link], ordered)
    code, shown = tool.run("pr", "auto-fix", "Octo/Repo#5")
    assert code == 0, shown
    assert (shown["set"], shown["repo"], shown["number"], puts(hub)) == (False, "Octo/Repo", 5, [])
    assert shown["links"] == [
        {"wg_id": wg, "epoch": link["epoch"], "tag": link["tag"], "task_id": task, "pull_id": pull["id"]}
    ]
    assert [(i["org_id"], i["pull_id"], i["auto_fix"]) for i in shown["pulls"]] == [(pull["org"], pull["id"], ordered)]
    assert shown["pulls"][0]["auto_fix_line"] == "Auto-fix: on - ordered - last sent 2026-12-14 10:02 UTC"
    off = tool.run("pr", "auto-fix", "https://github.com/octo/repo/pull/5", "off")[1]
    assert puts(hub) == [(setting_path(pull), {"setting": "off"})]
    assert off["set"] is True
    assert off["pulls"][0]["auto_fix"]["order"]["state"] == "outdated"
    assert off["pulls"][0]["auto_fix_line"] == "Auto-fix: off - last sent 2026-12-14 10:02 UTC"
    on = tool.run("pr", "auto-fix", "Octo/Repo#5", "on", "--wg", wg)[1]
    assert (puts(hub)[-1], on["pulls"][0]["auto_fix"]["effective"]) == ((setting_path(pull), {"setting": "on"}), True)
    # the hub's answer is what pr show carries afterwards
    assert tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0]["auto_fix"] == on["pulls"][0]["auto_fix"]
    # the answer's step is shown as the hub sends it
    pull["auto_fix"] = BLOCKED
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "on")[1]["pulls"][0]["auto_fix_step"] == STEP


def test_pr_auto_fix_sets_each_pull_request_once(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Links of several workgroups or epochs that map to one pull request set it once; a link the hub keeps no pull
    request for is listed and not set."""
    switch(hub, True)
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    pull = keep_pull(hub, [link])
    real = pulls.lookup

    def doubled(account: Any, pull_ref: Any, wg: Any = None) -> list[dict[str, Any]]:
        found = real(account, pull_ref, wg)
        return [*found, {**found[0], "epoch": 2}, {**found[0], "epoch": 3, "pull_id": None}]

    monkeypatch.setattr(pulls, "lookup", doubled)
    answer = tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]
    assert puts(hub) == [(setting_path(pull), {"setting": "off"})]
    assert [i["pull_id"] for i in answer["pulls"]] == [pull["id"]]
    assert [(i["epoch"], i["pull_id"]) for i in answer["links"]] == [
        (link["epoch"], pull["id"]),
        (2, pull["id"]),
        (3, None),
    ]


def test_pr_auto_fix_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    # the feature off: refused before anything else is asked
    before = len(hub.requests)
    refused = tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", autofix.SWITCHED_OFF)
    assert refused["next"] == NEXT_FOR_REASON[("hub_refused", autofix.SWITCHED_OFF)]
    assert [r.path for r in hub.requests[before:] if "/pr-" in r.path or "/pulls/" in r.path] == []
    hub.features = None  # a hub from before the switches
    assert tool.run("pr", "auto-fix", "Octo/Repo#5")[1]["reason"] == autofix.SWITCHED_OFF
    switch(hub, True)
    assert tool.run("pr", "auto-fix", "Octo/Repo#9", "on")[1]["error"] == "pr_not_linked"
    assert tool.run("pr", "auto-fix", "nonsense", "on")[1]["reason"] == "pull_request"
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "maybe")[0] != 0
    with pytest.raises(PlatformError) as caught:
        pulls.pr_auto_fix(None, "Octo/Repo#5", "inherit", None)  # type: ignore[arg-type]
    assert caught.value.fields["reason"] == "setting"
    # a link the hub keeps no pull request for: nothing to set, nothing sent
    for wanted in (None, "off"):
        args = ("pr", "auto-fix", "Octo/Repo#5") + (() if wanted is None else (wanted,))
        refused = tool.run(*args)[1]
        assert (refused["reason"], refused["next"]) == (
            autofix.NOT_KEPT,
            NEXT_FOR_REASON[("hub_refused", autofix.NOT_KEPT)],
        )
    assert puts(hub) == []
    pull = keep_pull(hub, [link])
    path = setting_path(pull)
    # a session is refused by the hub, and the tool says so as the hub answered
    hub.hooks[("PUT", path)] = lambda body, request: (403, {"error": "forbidden"})
    refused = tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    # an older hub without the route
    hub.hooks[("PUT", path)] = lambda body, request: (404, {"error": "not_found"})
    older = tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]
    assert (older["reason"], older["next"]) == (
        "auto_fix_unavailable",
        NEXT_FOR_REASON[("hub_refused", "auto_fix_unavailable")],
    )
    hub.hooks[("PUT", path)] = lambda body, request: (200, {**FIX, "state": "fixing"})
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]["reason"] == "response_invalid"
    del hub.hooks[("PUT", path)]
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[0] == 0
    # the double itself: a pull request of another org, and an unknown one, are not found
    other = {**pull, "org": uuid7()}
    assert tool.run("pr", "auto-fix", "Octo/Repo#5")[0] == 0
    index(hub).pulls[pull["id"]] = other
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "on")[1]["reason"] == "auto_fix_unavailable"


def test_an_empty_answer_of_the_setting_is_invalid() -> None:
    class Empty:
        def call(self, method: str, path: str, body: object = None) -> None:
            return None

    with pytest.raises(PlatformError) as caught:
        pulls._set_auto_fix(Empty(), ORDER, ORDER, "on")  # type: ignore[arg-type]
    assert caught.value.fields.get("reason") == "response_invalid"


# --- the chat line of task follow ---


def test_the_chat_line() -> None:
    assert autofix.chat_line(CHAT) == LINE
    assert autofix.chat_line({**CHAT, "head_sha": "abc1234"}) == LINE.replace("aaaaaaaaaaaa", "abc1234")
    for wrong in (
        "x",
        {**CHAT, "extra": 1},
        {key: value for key, value in CHAT.items() if key != "priority"},
        {**CHAT, "order_id": "x"},
        {**CHAT, "order_id": 5},
        {**CHAT, "session_id": "x"},
        {**CHAT, "session_id": None},
        {**CHAT, "repo": "no repo"},
        {**CHAT, "repo": 5},
        {**CHAT, "number": 0},
        {**CHAT, "number": True},
        {**CHAT, "number": "5"},
        {**CHAT, "instruction_version": 0},
        {**CHAT, "priority": 0},
        {**CHAT, "head_sha": "xyz"},
        {**CHAT, "base_sha": None},
        {**CHAT, "base_ref": ""},
        {**CHAT, "base_ref": "x" * 256},
        {**CHAT, "base_ref": 5},
        {**CHAT, "base_ref": "dev\nelop"},
    ):
        assert autofix.chat_line(wrong) is None, wrong


def test_task_follow_shows_the_hand_over_in_one_line(tool: Tool, hub: HubFake, account: User) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    session = add_session(hub, task, device=device)
    device_event(hub, account, device, autofix.CHAT_KIND, CHAT, wg=wg, task=task, session=session)
    device_event(hub, account, device, autofix.CHAT_KIND, {**CHAT, "priority": 0}, wg=wg, task=task, session=session)
    # the feature off: the kind is no kind of the hub, so it is not asked for
    followed = tool.run("task", "follow", "--task", task, "--wait", "0")[1]
    assert autofix.CHAT_KIND not in {event["kind"] for event in followed["events"]}
    kinds = [r.query.get("kinds", "") for r in hub.requests if r.path == f"/v1/scopes/{wg}/events"]
    assert all(autofix.CHAT_KIND not in found.split(",") for found in kinds)
    switch(hub, True)
    followed = tool.run("task", "follow", "--task", task, "--wait", "0")[1]
    shown = [event for event in followed["events"] if event["kind"] == autofix.CHAT_KIND]
    assert [event["line"] for event in shown] == [LINE, None]
    assert [event["body"]["order_id"] for event in shown] == [ORDER, ORDER]
    # other events carry no line
    assert all("line" not in event for event in followed["events"] if event["kind"] != autofix.CHAT_KIND)
