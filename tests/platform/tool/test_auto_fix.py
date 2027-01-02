"""The auto-fix of merge conflicts in the agent tool (ADR-1088 sections 1, 7, 8, 9, 10 and 13): the instruction v2 as a
person sends it, the `auto_fix` of the linked pull requests in `pr show` and `pr list` read by repository and number as
the hub decided it, `pr auto-fix` by repository and number, no recheck of any read, and the chat line of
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
from .fakes.pulls import NO_FIX, core_pull, device_link, index, keep_core, keep_pull
from .fakes.sessions import add_session, device_event
from .hubfake import HubFake, User
from .seeding import assign_device, default_wg, new_task, reader

BRIEF = """Platform instruction "fix merge conflicts" (v3, priority 1) for pull request Octo/Repo#5:
0. Priority 1: finish the step you are in, then do this before any other work; the work you were doing waits until \
step 9.
1. Call github.merge_base with {"repo": "Octo/Repo", "number": 5} yourself, at once; never leave the merge to a \
subagent whose turn still runs, because an instruction reaches it only when that turn ends.
2. If the result says up_to_date, say so and go on with step 9.
3. If it is refused with workspace_dirty, neither wait nor discard anything: commit and push files that are finished \
work of this pull request and call it again; for any other files start a new subagent (subagent.request) at once, \
whose empty workspace takes steps 1 to 5 under the rules of step 8 and which then ends its turn with the pushed SHA \
as its answer. If it is refused with merge_unsupported, \
branch_protected or repo_not_allowed, say so with the refusal's message and go on with step 9.
4. Resolve every listed conflict in the workspace directory of the repository, keeping the intent of both sides; \
remove every conflict marker; record a decision for every conflict without markers.
5. Call github.commit with merge: true on the pull request's branch, then github.push of that commit to the same \
branch, both at once and before any test: the base moves while a test run waits. Then tell a subagent that works \
on this branch that the branch moved (subagent.instruct); for the new subagent of step 3 the session that \
started it does this.
6. After the push run the targeted tests of the files the merge changed, as far as the repository's rules allow \
them before a review, and repair what the merge broke in a further commit; the subagent of step 3 \
does this only as the next instruction of the session that started it.
7. The merge commit is a new head. When nothing conflicted, or only Markdown and CSV files did, and nothing else was \
changed by hand, order no new review and post none: agent.dfx.swiss compares the two heads itself and keeps the \
reviews, and only the checks of the new head have to be green. Repeat the reviews the repository's rules require for \
a new head only when anything else changed, or when agent.dfx.swiss asks for one.
8. Never merge, close or force-push the pull request; decide a resolution you are unsure of consistent with both \
sides and the repository, record it in the pull request and go on; where the sides exclude each other, keep \
what the newest order of a person decided. Ask nothing and leave no conflict to a person.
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
    "instruction_version": 3,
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
    monkeypatch.setattr(tasks, "FOLLOW_POLL_S", 0.01)


def switch(hub: HubFake, on: bool) -> None:
    hub.features = {"work_management": True, autofix.FEATURE: on}


def hub_conflict(hub: HubFake, org: str) -> None:
    """The hub keeps `Octo/Repo` for `org` and holds #5 of it as an open conflict (ADR-1137; the state of a pull request
    comes from the hub alone, ADR-1316)."""
    keep_core(hub, org, "Octo/Repo")
    core_pull(hub, org, "Octo/Repo", 5)


def puts(hub: HubFake) -> list[tuple[str, Any]]:
    """`(path, body)` of every request to a setting route of auto-fix, in order."""
    return [(r.path, json.loads(r.raw)) for r in hub.requests if r.method == "PUT" and r.path.endswith("/auto-fix")]


def setting_path(org: str, repo: str = "Octo/Repo", number: int = 5) -> str:
    """The setting route of a pull request by repository and number (ADR-1088 section 13)."""
    return f"/v1/orgs/{org}/pulls/{repo}/{number}/auto-fix"


def reads(hub: HubFake) -> list[list[str]]:
    """The `pull` parameters of every answered auto-fix read, in order."""
    return index(hub).fix_reads


# --- the instruction v2 ---


def test_the_instruction_is_v2_of_the_shared_module() -> None:
    assert pulls.INSTRUCTION is fix_instruction.INSTRUCTION
    assert pulls.INSTRUCTION_VERSION == fix_instruction.INSTRUCTION_VERSION == 3
    assert pulls.instruction("Octo/Repo", 5) == BRIEF
    assert "Sent by agent.dfx.swiss" not in pulls.instruction("Octo/Repo", 5)


def test_fix_conflicts_sends_v2_without_the_reason_line(tool: Tool, hub: HubFake, account: User) -> None:
    org, _wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, _wg)
    device_link(hub, account, task, "Octo/Repo", 5)
    hub_conflict(hub, org)
    sent = tool.run("pr", "fix-conflicts", "Octo/Repo#5")[1]
    assert (sent["instruction"], sent["instruction_version"]) == (BRIEF, 3)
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


# --- the read by repository and number (pr show, pr list) ---


def fix_of(item: dict[str, Any]) -> tuple[Any, Any, Any]:
    return item["auto_fix"], item["auto_fix_line"], item["auto_fix_step"]


SHOWN = (BLOCKED, "Auto-fix: on - blocked: fork_unwritable", STEP)
NOTHING = (None, None, None)


def test_pr_show_and_list_read_the_auto_fix_by_repository_and_number(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    org = str(hub.org_of_wg(wg))
    task = new_task(tool, wg)
    first = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    keep_pull(hub, first, "Octo/Repo", 5, BLOCKED)
    # the feature off: nothing is read, every field null
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert [fix_of(i) for i in listed["links"]] == [NOTHING, NOTHING]
    assert (listed["auto_fix_unverified"], listed["auto_fix_error"], reads(hub)) == (0, None, [])
    assert all("pull_id" not in i for i in listed["links"])
    switch(hub, True)
    tool.forget_kept()
    # pr show: the pull request's own fields and its link's, named in lower case (an unquoted `#` would end the
    # address before the number, which the double refuses)
    shown = tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]
    assert (fix_of(shown), fix_of(shown["links"][0])) == (SHOWN, SHOWN)
    assert (shown["auto_fix_unverified"], shown["auto_fix_error"]) == (0, None)
    asked = [r.path for r in hub.requests if r.method == "GET" and r.path.endswith("/pulls/auto-fix")]
    assert (reads(hub), asked) == ([["octo/repo#5"]], [f"/v1/orgs/{org}/pulls/auto-fix"])
    # pr list: one read for the pull requests of the listed links, in their order; one the hub does not hold is null
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert [(i["number"], fix_of(i)) for i in listed["links"]] == [(6, NOTHING), (5, SHOWN)]
    assert reads(hub)[-1] == ["octo/other#6", "octo/repo#5"]
    # a pull request not shown by pr show is null at the top as well
    assert fix_of(tool.run("pr", "show", "Octo/Other#6", "--no-status")[1]) == NOTHING


def test_the_read_never_fails_the_command(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(hub, True)
    wg = default_wg(hub, account)
    org = str(hub.org_of_wg(wg))
    task = new_task(tool, wg)
    first = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    keep_pull(hub, first, "Octo/Repo", 5, BLOCKED)
    path = f"/v1/orgs/{org}/pulls/auto-fix"

    def answer(items: list[dict[str, Any]]) -> Any:
        return lambda body, request: (200, {"items": items})

    # an auto_fix of another form: null and counted, the rest shown
    hub.hooks[("GET", path)] = answer(
        [{"pull": "octo/other#6", "auto_fix": {**FIX, "state": "fixing"}}, {"pull": "octo/repo#5", "auto_fix": BLOCKED}]
    )
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert [fix_of(i) for i in listed["links"]] == [NOTHING, SHOWN]
    assert (listed["auto_fix_unverified"], listed["auto_fix_error"]) == (1, None)
    # an answer that names other pull requests, in another order, or none: response_invalid, every field null
    for items in (
        [{"pull": "octo/repo#5", "auto_fix": None}, {"pull": "octo/other#6", "auto_fix": None}],
        [{"pull": "octo/other#6", "auto_fix": None}],
        ["octo/other#6", "octo/repo#5"],
    ):
        hub.hooks[("GET", path)] = answer(items)  # type: ignore[arg-type]
        code, listed = tool.run("pr", "list", "--wg", wg, "--no-status")
        assert (code, listed["auto_fix_error"], [fix_of(i) for i in listed["links"]]) == (
            0,
            "response_invalid",
            [NOTHING, NOTHING],
        ), items
    hub.hooks[("GET", path)] = lambda body, request: (200, {"elements": []})
    assert tool.run("pr", "list", "--wg", wg, "--no-status")[1]["auto_fix_error"] == "response_invalid"
    # a refusal of the hub, and a config that cannot be read
    hub.hooks[("GET", path)] = lambda body, request: (403, {"error": "forbidden"})
    shown = tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]
    assert (shown["auto_fix_error"], fix_of(shown)) == ("forbidden", NOTHING)
    del hub.hooks[("GET", path)]

    def unreadable(account: object) -> bool:
        raise PlatformError("hub_refused", hub_error="unavailable")

    monkeypatch.setattr(autofix, "enabled", unreadable)
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert (listed["auto_fix_error"], [fix_of(i) for i in listed["links"]]) == ("unavailable", [NOTHING, NOTHING])


def test_the_read_goes_in_batches_and_names_each_pull_request_once(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch(hub, True)
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    other = new_task(tool, wg)
    first = device_link(hub, account, task, "Octo/Repo", 5)
    device_link(hub, account, task, "Octo/Other", 6)
    device_link(hub, account, other, "Octo/Third", 7)
    keep_pull(hub, first, "Octo/Repo", 5, BLOCKED)
    monkeypatch.setattr(autofix, "PULLS_MAX", 2)
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert reads(hub) == [["octo/third#7", "octo/other#6"], ["octo/repo#5"]]
    assert [fix_of(i) for i in listed["links"]] == [NOTHING, NOTHING, SHOWN]

    asked: list[str] = []

    class Hub:
        def call(self, method: str, path: str, body: object = None) -> dict[str, Any]:
            asked.append(path)
            return {"items": [{"pull": "a/b#1", "auto_fix": None}]}

    found, dropped = autofix.read(Hub(), ORDER, [("A/B", 1), ("a/b", 1)])  # type: ignore[arg-type]
    assert (found, dropped, asked) == ({"a/b#1": None}, 0, [f"/v1/orgs/{ORDER}/pulls/auto-fix?pull=a%2Fb%231"])


def test_a_locked_link_reads_nothing(tool: Tool, hub: HubFake, account: User) -> None:
    switch(hub, True)
    wg = default_wg(hub, account)
    task = new_task(tool, wg)
    device_link(hub, account, task, "Octo/Old", 4, sealed=False)
    listed = tool.run("pr", "list", "--wg", wg, "--no-status")[1]
    assert ([fix_of(i) for i in listed["links"]], reads(hub), listed["auto_fix_error"]) == ([NOTHING], [], None)


def test_no_read_sends_a_recheck(tool: Tool, hub: HubFake, account: User) -> None:
    """ADR-1088 Part D: the hub reads GitHub itself; the state is the hub's own row, and the tool names nothing more
    to the hub."""
    switch(hub, True)
    org, wg, _device = assign_device(tool, hub, account)
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    link["watch"] = {
        "state": "clean",
        "checked_at": "2026-12-14T10:00:00.000Z",
        "conflict_since": None,
        "told_at": None,
        "current": True,
    }
    keep_pull(hub, link, "Octo/Repo", 5)
    hub_conflict(hub, org)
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
    org = str(hub.org_of_wg(wg))
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    ordered = {**FIX, "state": "ordered", "order": {**FIX["order"], "state": "ordered"}}  # type: ignore[dict-item]
    pull = keep_pull(hub, link, "Octo/Repo", 5, ordered)
    code, shown = tool.run("pr", "auto-fix", "Octo/Repo#5")
    assert code == 0, shown
    assert (shown["set"], shown["repo"], shown["number"], puts(hub), reads(hub)) == (
        False,
        "Octo/Repo",
        5,
        [],
        [["octo/repo#5"]],
    )
    assert shown["links"] == [{"wg_id": wg, "epoch": link["epoch"], "tag": link["tag"], "task_id": task}]
    assert [(i["org_id"], i["pull"], i["auto_fix"]) for i in shown["pulls"]] == [(org, "octo/repo#5", ordered)]
    assert shown["pulls"][0]["auto_fix_line"] == "Auto-fix: on - ordered - last sent 2026-12-14 10:02 UTC"
    # by repository and number, as the link names it
    off = tool.run("pr", "auto-fix", "https://github.com/octo/repo/pull/5", "off")[1]
    assert puts(hub) == [(setting_path(org), {"setting": "off"})]
    assert off["set"] is True
    assert off["pulls"][0]["auto_fix"]["order"]["state"] == "outdated"
    assert off["pulls"][0]["auto_fix_line"] == "Auto-fix: off - last sent 2026-12-14 10:02 UTC"
    on = tool.run("pr", "auto-fix", "Octo/Repo#5", "on", "--wg", wg)[1]
    assert (puts(hub)[-1], on["pulls"][0]["auto_fix"]["effective"]) == ((setting_path(org), {"setting": "on"}), True)
    # the hub's answer is what pr show reads afterwards
    assert tool.run("pr", "show", "Octo/Repo#5", "--no-status")[1]["auto_fix"] == on["pulls"][0]["auto_fix"]
    # the answer's step is shown as the hub sends it
    pull["auto_fix"] = BLOCKED
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "on")[1]["pulls"][0]["auto_fix_step"] == STEP


def test_pr_auto_fix_works_for_an_admin_who_only_reads(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """ADR-1660, amendment of 2026-12-29: as for auto-merge; a member who only reads is refused."""
    switch(hub, True)
    other, bob, org, wg = reader(tool, hub, tmp_path)
    link = device_link(hub, account, new_task(tool, wg), "Octo/Repo", 5)
    keep_pull(hub, link, "Octo/Repo", 5)
    assert other.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]["hub_error"] == "forbidden"
    assert tool.run("member", "role", "--org", org, "--user", bob.id, "--role", "admin")[1]["ok"] is True
    code, off = other.run("pr", "auto-fix", "Octo/Repo#5", "off")
    assert (code, off["pulls"][0]["auto_fix"]["setting"]) == (0, "off")


def test_pr_auto_fix_asks_each_organization_once(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Links of several epochs or workgroups of one organization name the pull request once there."""
    switch(hub, True)
    wg = default_wg(hub, account)
    org = str(hub.org_of_wg(wg))
    task = new_task(tool, wg)
    link = device_link(hub, account, task, "Octo/Repo", 5)
    keep_pull(hub, link, "Octo/Repo", 5)
    real = pulls.lookup

    def doubled(account: Any, pull_ref: Any, wg: Any = None) -> list[dict[str, Any]]:
        found = real(account, pull_ref, wg)
        return [*found, {**found[0], "epoch": 2}]

    monkeypatch.setattr(pulls, "lookup", doubled)
    answer = tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]
    assert (puts(hub), [i["org_id"] for i in answer["pulls"]]) == ([(setting_path(org), {"setting": "off"})], [org])
    assert [i["epoch"] for i in answer["links"]] == [link["epoch"], 2]
    tool.run("pr", "auto-fix", "Octo/Repo#5")
    assert reads(hub) == [["octo/repo#5"]]


def test_pr_auto_fix_refusals(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    org = str(hub.org_of_wg(wg))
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
    # a pull request the hub does not hold: the read answers null, the setting 404 - both auto_fix_not_kept
    for wanted in ((), ("off",)):
        refused = tool.run("pr", "auto-fix", "Octo/Repo#5", *wanted)[1]
        assert (refused["reason"], refused["next"]) == (
            autofix.NOT_KEPT,
            NEXT_FOR_REASON[("hub_refused", autofix.NOT_KEPT)],
        ), wanted
    assert ([path for path, _body in puts(hub)], len(reads(hub))) == ([setting_path(org)], 1)
    keep_pull(hub, link, "Octo/Repo", 5)
    path = setting_path(org)
    # a session is refused by the hub, and the tool says so as the hub answered
    hub.hooks[("PUT", path)] = lambda body, request: (403, {"error": "forbidden"})
    refused = tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]
    assert (refused["error"], refused["hub_error"]) == ("hub_refused", "forbidden")
    # an answer of another form, of the setting and of the read
    hub.hooks[("PUT", path)] = lambda body, request: (200, {**FIX, "state": "fixing"})
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[1]["reason"] == "response_invalid"
    del hub.hooks[("PUT", path)]
    read = f"/v1/orgs/{org}/pulls/auto-fix"
    hub.hooks[("GET", read)] = lambda body, request: (
        200,
        {"items": [{"pull": "octo/repo#5", "auto_fix": {**FIX, "state": "fixing"}}]},
    )
    assert tool.run("pr", "auto-fix", "Octo/Repo#5")[1]["reason"] == "response_invalid"
    del hub.hooks[("GET", read)]
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "off")[0] == 0
    # the double: a pull request held in another organization is not found in this one
    index(hub).pulls["octo/repo#5"]["org"] = uuid7()
    assert tool.run("pr", "auto-fix", "Octo/Repo#5", "on")[1]["reason"] == autofix.NOT_KEPT
    assert tool.run("pr", "auto-fix", "Octo/Repo#5")[1]["reason"] == autofix.NOT_KEPT


def test_an_answer_of_another_form_is_invalid() -> None:
    class Empty:
        def call(self, method: str, path: str, body: object = None) -> None:
            return None

    with pytest.raises(PlatformError) as caught:
        autofix.put(Empty(), ORDER, ("Octo/Repo", 5), "on")  # type: ignore[arg-type]
    assert caught.value.fields.get("reason") == "response_invalid"

    class Bare:
        def call(self, method: str, path: str, body: object = None) -> dict[str, Any]:
            return {"items": [5]}

    with pytest.raises(PlatformError) as caught:
        autofix.read(Bare(), ORDER, [("Octo/Repo", 5)])  # type: ignore[arg-type]
    assert caught.value.fields.get("reason") == "response_invalid"


# --- the chat line of task follow ---


def test_the_chat_line() -> None:
    """The body of `body_pr_fix_instruction` exactly (note (c) of Review 2 at 8d37cda): instruction v2 or v3, priority
    1, full commits and a base branch of the contract's characters, as the web's `parseFixInstruction`."""
    assert autofix.chat_line(CHAT) == autofix.chat_line({**CHAT, "instruction_version": 2}) == LINE
    assert autofix.chat_line({**CHAT, "number": 2147483647, "base_ref": "release/v1.2_x"}) == LINE.replace(
        "Repo#5", "Repo#2147483647"
    ).replace("develop", "release/v1.2_x")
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
        {**CHAT, "number": 2147483648},
        {**CHAT, "instruction_version": 0},
        {**CHAT, "instruction_version": 1},
        {**CHAT, "instruction_version": 4},
        {**CHAT, "priority": 0},
        {**CHAT, "priority": 2},
        {**CHAT, "head_sha": "xyz"},
        {**CHAT, "head_sha": "abc1234"},
        {**CHAT, "head_sha": "a" * 39},
        {**CHAT, "head_sha": "a" * 41},
        {**CHAT, "base_sha": "b" * 64},
        {**CHAT, "base_ref": "dev elop"},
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
