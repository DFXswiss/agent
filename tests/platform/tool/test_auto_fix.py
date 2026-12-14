"""The auto-fix of merge conflicts in the agent tool (ADR-1088 sections 1, 2, 7, 8, 9 and 10): the instruction v2 with
and without the reason line of the hub's order, the link's `auto_fix` in `pr show` and `pr list` as the hub decided it,
`pr auto-fix`, the recheck after a fresh read and the chat line of `pr.fix_instruction` in `task follow` - against the
hub double of `fakes/pulls.py`, with the feature switch `auto_fix_conflicts` of `GET /v1/config` on and off."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import autofix, devicereq, pulls, tasks
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_runner.crypto import prnotice
from agent_runner.crypto.log.state import WG
from agent_runner.github import fix_instruction

from .conftest import Tool
from .fakes.pulls import NO_FIX, device_link, index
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
"""ADR-1088 section 9, as a person sends it (without the reason line)."""
ORDER = "01930033-0000-7000-8000-0000000000aa"
REASON_LINE = (
    "Sent by agent.dfx.swiss because the pull request no longer merges into develop at bbbbbbbbbbbb on head"
    f" aaaaaaaaaaaa (order {ORDER})."
)
FIX = {
    "setting": "on",
    "effective": True,
    "state": "handed",
    "reason": None,
    "last_ordered_at": "2026-12-14T10:02:33.000Z",
    "order": {"id": ORDER, "state": "handed", "at": "2026-12-14T10:02:33.000Z"},
    "step": None,
}
BLOCKED = {**FIX, "state": "blocked", "reason": "fork_unwritable", "order": None, "last_ordered_at": None}
FIXED_STEP = {
    "reason": "fork_unwritable",
    "text": autofix.STEPS["fork_unwritable"],
    "url": None,
    "owner": None,
    "opened": False,
}
"""The step of a blocked state without a sealed step that opens: the fixed text of its reason."""
SEALED_STEP = {"task_id": "01930033-0000-7000-8000-0000000000cc", "sealed": "A" * 40}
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


def puts(hub: HubFake) -> list[Any]:
    return [json.loads(r.raw) for r in hub.requests if r.method == "PUT" and r.path.endswith("/auto-fix")]


# --- the instruction v2 ---


def test_the_instruction_is_v2_of_the_device_module() -> None:
    assert pulls.INSTRUCTION is fix_instruction.INSTRUCTION
    assert pulls.INSTRUCTION_VERSION == fix_instruction.INSTRUCTION_VERSION == 2
    assert pulls.instruction("Octo/Repo", 5) == BRIEF
    reason = {"base_ref": "develop", "base_sha": "b" * 40, "head_sha": "a" * 40, "order_id": ORDER}
    assert pulls.instruction("Octo/Repo", 5, reason) == BRIEF + "\n" + REASON_LINE
    assert "{" + "base_ref}" not in pulls.instruction("Octo/Repo", 5, reason)


def test_fix_conflicts_sends_v2_without_the_reason_line(tool: Tool, hub: HubFake, account: User) -> None:
    _org, _wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, _wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    device_answers(hub, {})
    sent = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (sent["instruction"], sent["instruction_version"]) == (BRIEF, 2)
    assert tool.run("task", "show", "--task", task)[1]["events"][-1]["body"]["text"] == BRIEF


# --- the link's auto_fix ---


def test_valid_auto_fix() -> None:
    assert autofix.valid_auto_fix(NO_FIX)
    assert autofix.valid_auto_fix(FIX)
    assert autofix.valid_auto_fix(BLOCKED)
    for state in autofix.ORDER_STATES:
        assert autofix.valid_auto_fix({**FIX, "order": {**FIX["order"], "state": state}}), state  # type: ignore[dict-item]
    for reason in autofix.REASONS:
        assert autofix.valid_auto_fix({**BLOCKED, "reason": reason}), reason
    assert autofix.valid_auto_fix({**BLOCKED, "step": SEALED_STEP})
    order = FIX["order"]
    assert isinstance(order, dict)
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
        {**BLOCKED, "step": {**SEALED_STEP, "extra": 1}},
        {**BLOCKED, "step": {**SEALED_STEP, "task_id": "x"}},
        {**BLOCKED, "step": {**SEALED_STEP, "task_id": 5}},
        {**BLOCKED, "step": {**SEALED_STEP, "sealed": "not b64u!"}},
        {**BLOCKED, "step": {**SEALED_STEP, "sealed": 5}},
        {**BLOCKED, "step": {**SEALED_STEP, "sealed": "a" * 4001}},
        {**FIX, "last_ordered_at": 5},
        {**FIX, "order": "x"},
        {**FIX, "order": {**order, "extra": 1}},
        {**FIX, "order": {**order, "id": 5}},
        {**FIX, "order": {**order, "id": "not-an-id"}},
        {**FIX, "order": {**order, "state": "done"}},
        {**FIX, "order": {**order, "at": None}},
    ):
        assert not autofix.valid_auto_fix(wrong), wrong


def test_the_closed_lists_are_the_contracts() -> None:
    states = json.loads((ENUMS / "auto-fix-states.json").read_text(encoding="utf-8"))
    assert (list(autofix.ORDER_STATES), list(autofix.STATES)) == (states["states"], states["link_states"])
    reasons = json.loads((ENUMS / "auto-fix-reasons.json").read_text(encoding="utf-8"))["reasons"]
    assert list(autofix.REASONS) == reasons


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
    assert autofix.step_of(BLOCKED) == FIXED_STEP
    assert "GitHub App" in autofix.STEPS["fork_unwritable"]
    assert set(autofix.STEPS) == set(autofix.REASONS)
    assert autofix.fields(None) == {"auto_fix": None, "auto_fix_line": None, "auto_fix_step": None}
    assert autofix.fields({**FIX, "state": 1}) is None
    assert autofix.fields(BLOCKED) == {
        "auto_fix": BLOCKED,
        "auto_fix_line": "Auto-fix: on - blocked: fork_unwritable",
        "auto_fix_step": FIXED_STEP,
    }
    # a sealed step without a place or a key to open it: the fixed text alone
    sealed = {**BLOCKED, "step": SEALED_STEP}
    assert autofix.step_of(sealed) == FIXED_STEP
    assert autofix.step_of(sealed, ("wg", 1, "tag", None)) == FIXED_STEP


def test_the_sealed_step_is_opened_with_the_links_key() -> None:
    key = bytes(range(32))
    wg, task, tag = "01930033-0000-7000-8000-000000000003", "01930033-0000-7000-8000-0000000000cc", "t" * 43
    url = "https://github.com/apps/example/installations/new/permissions?target_id=7"
    sealed = prnotice.seal_step(
        prnotice.fix_step_key(key),
        wg_id=wg,
        epoch=2,
        tag=tag,
        task_id=task,
        reason="fork_unwritable",
        url=url,
        owner="Fork",
    )
    value = {**BLOCKED, "step": {"task_id": task, "sealed": sealed}}
    assert autofix.step_of(value, (wg, 2, tag, key)) == {**FIXED_STEP, "url": url, "owner": "Fork", "opened": True}
    # bound to the workgroup, epoch, tag and task: another one, or another key, does not open it
    for place in ((wg, 3, tag, key), (wg, 2, "u" * 43, key), (wg, 2, tag, bytes(32))):
        assert autofix.step_of(value, place) == FIXED_STEP, place
    other = {**value, "step": {"task_id": ORDER, "sealed": sealed}}
    assert autofix.step_of(other, (wg, 2, tag, key)) == FIXED_STEP
    assert autofix.step_of({**value, "step": {"task_id": task, "sealed": "AAAA"}}, (wg, 2, tag, key)) == FIXED_STEP


def test_pr_show_and_list_carry_the_links_auto_fix(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    # the feature off (the hub sends no field): null
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]["links"]
    assert [(i["auto_fix"], i["auto_fix_line"], i["auto_fix_step"]) for i in listed] == [(None, None, None)] * 2
    index(hub).rows[0]["auto_fix"] = BLOCKED
    shown = tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0]
    assert (shown["auto_fix"], shown["auto_fix_line"], shown["auto_fix_step"]) == (
        BLOCKED,
        "Auto-fix: on - blocked: fork_unwritable",
        FIXED_STEP,
    )
    listed = tool.run("pr", "list", "--task", task, "--no-status")[1]["links"]
    assert [i["auto_fix_line"] for i in listed] == [None, "Auto-fix: on - blocked: fork_unwritable"]
    # the device's sealed step, opened with the user's key of the link's epoch: the App's install link and the owner
    row = index(hub).rows[0]
    key = hub.org_key(hub.tasks[task]["task"]["org_id"], account, WG, wg)
    url = "https://github.com/apps/example/installations/new"
    sealed = prnotice.seal_step(
        prnotice.fix_step_key(key),
        wg_id=wg,
        epoch=row["epoch"],
        tag=row["tag"],
        task_id=task,
        reason="fork_unwritable",
        url=url,
        owner="Fork",
    )
    row["auto_fix"] = {**BLOCKED, "step": {"task_id": task, "sealed": sealed}}
    for found in (
        tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0],
        tool.run("pr", "list", "--wg", wg, "--no-status")[1]["links"][-1],
    ):
        assert found["auto_fix_step"] == {**FIXED_STEP, "url": url, "owner": "Fork", "opened": True}
    # a link whose auto_fix is of another form is left out and counted
    index(hub).rows[0]["auto_fix"] = {**FIX, "state": "fixing"}
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert ([i["number"] for i in listed["links"]], listed["unverified"]) == ([6], 1)


# --- pr auto-fix ---


def test_pr_auto_fix_shows_and_sets_every_link(tool: Tool, hub: HubFake, account: User) -> None:
    switch(hub, True)
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    link["auto_fix"] = {**FIX, "state": "ordered", "order": {**FIX["order"], "state": "ordered"}}  # type: ignore[dict-item]
    code, shown = tool.run("pr", "auto-fix", "Octo/Repo#5")
    assert code == 0, shown
    assert (shown["set"], shown["repo"], shown["number"], puts(hub)) == (False, "Octo/Repo", 5, [])
    assert [(i["wg_id"], i["epoch"], i["tag"], i["task_id"]) for i in shown["links"]] == [
        (wg, link["epoch"], link["tag"], task)
    ]
    assert shown["links"][0]["auto_fix_line"] == "Auto-fix: on - ordered - last sent 2026-12-14 10:02 UTC"
    off = tool.run("pr", "auto-fix", "https://github.com/octo/repo/pull/5", "off")[1]
    assert puts(hub) == [{"setting": "off"}]
    assert off["set"] is True
    assert off["links"][0]["auto_fix"]["order"]["state"] == "outdated"
    assert off["links"][0]["auto_fix_line"] == "Auto-fix: off - last sent 2026-12-14 10:02 UTC"
    on = tool.run("pr", "auto-fix", "Octo/Repo#5", "on", "--wg", wg)[1]
    assert (puts(hub)[-1], on["links"][0]["auto_fix"]["effective"]) == ({"setting": "on"}, True)
    # the hub's answer is what pr show carries afterwards
    assert tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["links"][0]["auto_fix"] == on["links"][0]["auto_fix"]
    # the answer's sealed step is opened with the key of the link's epoch
    key = hub.org_key(hub.tasks[task]["task"]["org_id"], account, WG, wg)
    sealed = prnotice.seal_step(
        prnotice.fix_step_key(key),
        wg_id=wg,
        epoch=link["epoch"],
        tag=link["tag"],
        task_id=task,
        reason="fork_unwritable",
        url="https://example.com/install",
        owner="Fork",
    )
    link["auto_fix"] = {**BLOCKED, "step": {"task_id": task, "sealed": sealed}}
    step = tool.run("pr", "auto-fix", "Octo/Repo#5", "on")[1]["links"][0]["auto_fix_step"]
    assert (step["url"], step["owner"], step["opened"]) == ("https://example.com/install", "Fork", True)
    # a link from a hub that sends no auto_fix is shown as null
    del link["auto_fix"]
    assert tool.run("pr", "auto-fix", "Octo/Repo#5")[1]["links"][0]["auto_fix"] is None


def test_pr_auto_fix_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    # the feature off: refused before anything else is asked
    before = len(hub.requests)
    refused = tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]
    assert (refused["error"], refused["reason"]) == ("hub_refused", autofix.SWITCHED_OFF)
    assert refused["next"] == NEXT_FOR_REASON[("hub_refused", autofix.SWITCHED_OFF)]
    assert [r.path for r in hub.requests[before:] if "/pr-" in r.path] == []
    hub.features = None  # a hub from before the switches
    assert tool.run("pr", "auto-fix", "Octo/Repo#5")[1]["reason"] == autofix.SWITCHED_OFF
    switch(hub, True)
    assert tool.run("pr", "auto-fix", "Octo/Repo#9", "on")[1]["error"] == "pr_not_linked"
    assert tool.run("pr", "auto-fix", "nonsense", "on")[1]["reason"] == "pull_request"
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "maybe")[0] != 0
    with pytest.raises(PlatformError) as caught:
        pulls.pr_auto_fix(None, "Octo/Repo#5", "inherit", None)  # type: ignore[arg-type]
    assert caught.value.fields["reason"] == "setting"
    path = f"/v1/workgroups/{wg}/pr-links/{link['epoch']}/{link['tag']}/auto-fix"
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


# --- the recheck after a fresh read ---


def test_a_fresh_conflict_the_hub_does_not_keep_is_rechecked(tool: Tool, hub: HubFake, account: User) -> None:
    switch(hub, True)
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    clean = {"state": "clean", "checked_at": "2026-12-14T10:00:00.000Z", "conflict_since": None, "told_at": None}
    kept = device_link(hub, account, task, "Octo/Repo", 5)
    kept["watch"] = {**clean, "state": "conflict", "conflict_since": clean["checked_at"], "current": True}
    other = device_link(hub, account, task, "Octo/Other", 6)
    other["watch"] = {**clean, "current": True}
    unread = device_link(hub, account, task, "Octo/New", 7)
    # pr list without --fresh reads no device and sends no recheck
    assert "recheck" not in str(tool.run("pr", "list", "--wg", wg)[1])
    assert index(hub).rechecks == []
    # --fresh: all three conflict; only the two whose kept state is not `conflict` are named
    device_answers(hub, {})
    links = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]}
    assert [links[n].get("recheck") for n in (5, 6, 7)] == [None, "sent", "sent"]
    assert sorted(index(hub).rechecks) == sorted((wg, r["epoch"], r["tag"]) for r in (other, unread))
    # a fresh read that finds no conflict sends none
    index(hub).rechecks.clear()
    device_answers(hub, {"mergeable": True, "mergeable_state": "clean"})
    links = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]}
    assert ([links[n].get("recheck") for n in (5, 6, 7)], index(hub).rechecks) == ([None] * 3, [])
    # pr show: a kept clean state read fresh as a conflict is named; a kept conflict is not
    device_answers(hub, {})
    shown = tool.run("pr", "show", "Octo/Other#6", "--fresh")[1]
    assert (shown["merge_state"], shown["links"][0]["recheck"]) == ("conflict", "sent")
    assert index(hub).rechecks == [(wg, other["epoch"], other["tag"])]
    device_answers(hub, {})
    shown = tool.run("pr", "show", "Octo/Repo#5")[1]
    assert (shown["state_source"], "recheck" in shown["links"][0]) == ("device", False)
    assert len(index(hub).rechecks) == 1
    # a refusal never fails the read: its code is the link's recheck
    path = f"/v1/workgroups/{wg}/pr-links/{other['epoch']}/{other['tag']}/recheck"
    hub.hooks[("POST", path)] = lambda body, request: (403, {"error": "forbidden"})
    device_answers(hub, {})
    shown = tool.run("pr", "show", "Octo/Other#6", "--fresh")[1]
    assert (shown["merge_state"], shown["links"][0]["recheck"]) == ("conflict", "forbidden")
    del hub.hooks[("POST", path)]
    # the feature off: nothing is sent, the link says so
    switch(hub, False)
    index(hub).rechecks.clear()
    device_answers(hub, {})
    links = {i["number"]: i for i in tool.run("pr", "list", "--wg", wg, "--fresh")[1]["links"]}
    assert ([links[n].get("recheck") for n in (5, 6, 7)], index(hub).rechecks) == ([None, "off", "off"], [])


def test_a_config_that_cannot_be_read_never_fails_the_read(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(hub, True)
    _org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Repo", 5)

    def unreadable(account: object) -> bool:
        raise PlatformError("hub_refused", hub_error="unavailable")

    monkeypatch.setattr(autofix, "enabled", unreadable)
    device_answers(hub, {})
    code, listed = tool.run("pr", "list", "--wg", wg, "--fresh")
    assert code == 0, listed
    assert listed["links"][0]["recheck"] == "unavailable"
    assert index(hub).rechecks == []


def test_recheck_skips_ended_links() -> None:
    ended = {"outcome": "merged", "watch": None}
    pulls.recheck(None, [ended])  # type: ignore[arg-type]
    assert "recheck" not in ended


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
