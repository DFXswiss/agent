"""A step of the tool's own upkeep that needs the person's confirmation (ADR-5858): it holds no command, repeated
commands and several sessions leave one confirmation, a confirmed one takes effect with the next command; and a command
whose own act is the step sends it again only when the person confirmed it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import hub as tool_hub
from agent_platform import upkeep
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.hub import AgentClient
from agent_platform.state import Home
from agent_platform.stepmemory import StepMemory

from .confirming import Confirming, browser_rotates, owe_a_rotation
from .conftest import Tool
from .hubfake import HubFake, User
from .teams import assign


def forbid_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    def waited(seconds: float) -> None:
        raise AssertionError(f"the tool waited {seconds} s")

    # the client's clock alone: `subprocess` of the same process waits with `time.sleep` too
    monkeypatch.setattr("agent_platform.hub.time", SimpleNamespace(sleep=waited))


def while_waiting(monkeypatch: pytest.MonkeyPatch, act: Callable[[], None]) -> list[float]:
    """`act` happens during the first wait of the tool; the waits."""
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 1:
            act()

    monkeypatch.setattr("agent_platform.hub.time", SimpleNamespace(sleep=sleep))
    return waits


def step(answer: dict[str, Any]) -> dict[str, Any]:
    """The one refused step of an answer."""
    (found,) = answer["refused"]
    return dict(found)


def test_a_refused_upkeep_step_does_not_hold_the_command(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`task create` runs without one wait or look at the confirmation, and its answer names the step that is open."""
    wg, _device, _lost = owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    forbid_waiting(monkeypatch)
    capsys.readouterr()
    code, answer = tool.run("task", "create", "--wg", wg, "--text", "Hello")
    assert answer["task_id"] in hub.tasks
    assert (code, answer["ok"], answer["error"]) == (1, False, "partly_refused")
    (row,) = gate.rows
    found = step(answer)
    assert (found["step"], found["reason"]) == ("upkeep.credentials", "confirmation_required")
    assert found["confirmation_id"] == row.id
    assert "do not repeat the command" in found["next"]
    assert "credentials rotate" in found["next"]
    assert not [request for request in hub.requests if "step-confirmations" in request.path]
    printed = capsys.readouterr().err
    assert printed.count("waits for your user until") == 1
    assert "credentials rotate" in printed


def test_commands_in_a_row_leave_one_confirmation(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each command reports the same open step; only after the confirmation expired is the person asked again."""
    owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    forbid_waiting(monkeypatch)
    answers = [step(tool.run("status")[1]) for _ in range(5)]
    assert len(gate.rows) == len(gate.sent) == 1
    assert all(found == answers[0] for found in answers)
    gate.expire()
    assert step(tool.run("status")[1])["confirmation_id"] == gate.rows[1].id
    assert len(gate.rows) == len(gate.sent) == 2


def test_a_confirmed_step_takes_effect_with_the_next_command(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exactly one more request, with exactly the body the person confirmed."""
    owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    forbid_waiting(monkeypatch)
    tool.run("status")
    gate.decide("confirmed")
    code, answer = tool.run("status")
    assert (code, answer["upkeep"]["credentials"]["status"]) == (0, "rotated")
    assert gate.sent == [gate.rows[0].body] * 2
    assert (len(gate.rows), gate.rows[0].state, account.cred_epoch) == (1, "used", 2)
    assert tool.run("status")[0] == 0
    assert len(gate.sent) == 2
    assert json.loads((tool.home / "steps.json").read_text())["steps"] == {}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("epoch", 9),
        ("wraps", [{"recipient_id": "x"}]),
        ("wraps", None),
        ("wraps", [7]),
        ("replaced", [{"id": "x", "sig": "y"}]),
    ],
)
def test_a_kept_body_of_another_rotation_is_not_sent(
    tool: Tool, hub: HubFake, account: User, name: str, value: object
) -> None:
    """The confirmed body is no second path: when this check would rotate otherwise, it asks for its own rotation."""
    owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    tool.run("status")
    gate.decide("confirmed")
    path = tool.home / "steps.json"
    stored = json.loads(path.read_text())
    ((key, entry),) = stored["steps"].items()
    stored["steps"][key]["body"] = json.dumps({**json.loads(entry["body"]), name: value})
    path.write_text(json.dumps(stored))
    assert step(tool.run("status")[1])["reason"] == "confirmation_required"
    assert [row.body for row in gate.rows] == gate.sent
    assert len(set(gate.sent)) == 2


@pytest.mark.parametrize("old", [False, True])
def test_a_declined_step_is_not_asked_again_until_it_expires(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, old: bool
) -> None:
    """Also with a hub that does not serve the state of one confirmation: it answers the same body with the decline."""
    owe_a_rotation(tool, hub, account)
    gate = Confirming(hub, old=old)
    forbid_waiting(monkeypatch)
    tool.run("status")
    gate.decide("declined")
    for _ in range(3):
        found = step(tool.run("status")[1])
        assert (found["step"], found["reason"]) == ("upkeep.credentials", "confirmation_declined")
        assert "declined this step" in found["next"]
    assert len(gate.rows) == 1
    assert len(gate.sent) == (4 if old else 1)
    gate.expire()
    if not old:  # the older hub's list does not tell an expiry; the memory ends by the local clock there
        assert step(tool.run("status")[1])["reason"] == "confirmation_required"
        assert len(gate.rows) == 2


def test_sessions_that_share_a_home_leave_one_confirmation(tool: Tool, hub: HubFake, account: User) -> None:
    """Six threads and three processes at once."""
    owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    answers: list[dict[str, Any]] = []
    threads = [threading.Thread(target=lambda: answers.append(tool.run("status")[1])) for _ in range(6)]
    argv = [sys.executable, "-m", "agent_platform", "status"]
    environ = {**os.environ, **tool.env}
    processes = [
        subprocess.Popen(argv, env=environ, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        for _ in range(3)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    answers += [json.loads(process.communicate(timeout=60)[0]) for process in processes]
    assert len(answers) == 9
    (row,) = gate.rows
    assert {step(answer)["confirmation_id"] for answer in answers} == {row.id}
    assert len(gate.sent) == 1


def test_a_rotation_made_while_waiting_for_the_lock_asks_nobody(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another session rotated after this one decided that it has to: no request for an epoch that exists already."""
    _wg, _device, lost = owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    taken = StepMemory._lock

    def late(self: StepMemory) -> int | None:
        if account.cred_epoch == 1:
            browser_rotates(hub, account, lost + timedelta(seconds=25))
        return taken(self)

    monkeypatch.setattr(StepMemory, "_lock", late)
    code, answer = tool.run("status")
    assert (code, account.cred_epoch) == (0, 2), answer
    assert (gate.rows, gate.sent) == ([], [])


def test_an_unassigned_device_does_not_hold_the_command(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unassignment is the command's act; the rotation that follows it is not and waits for nobody."""
    wg, _device, _lost = owe_a_rotation(tool, hub, account)
    assert tool.run("credentials", "rotate")[1]["status"] == "rotated"
    device, _ = assign(tool, hub, wg)
    gate = Confirming(hub)
    forbid_waiting(monkeypatch)
    code, answer = tool.run("device", "unassign", "--wg", wg, "--device", device)
    assert (code, answer["error"]) == (1, "partly_refused")
    assert (step(answer)["step"], step(answer)["reason"]) == ("credentials", "confirmation_required")
    assert len(gate.rows) == 1
    tool.run("status")
    assert len(gate.rows) == 1


def test_the_command_itself_waits_and_ignores_the_memory(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    tool.run("status")
    waits = while_waiting(monkeypatch, lambda: gate.decide("confirmed"))
    code, answer = tool.run("credentials", "rotate")
    assert (code, answer["status"]) == (0, "rotated")
    assert waits == [tool_hub.CONFIRM_POLL_S]
    assert [row.state for row in gate.rows] == ["open", "used"]
    assert gate.sent[1:] == [gate.rows[1].body] * 2


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize(
    ("decision", "reason", "sent"),
    [("confirmed", None, 2), ("declined", "confirmation_declined", 1), ("expired", "confirmation_required", 1)],
)
def test_only_a_confirmed_step_is_sent_again(
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    old: bool,
    decision: str,
    reason: str | None,
    sent: int,
) -> None:
    """One request and, when confirmed, exactly one more; a second confirmation never follows. A hub from before the
    read of one state does not tell a decline from a confirmation, so the repetition of the declined body finds it."""
    gate = Confirming(hub, old=old)

    def decide() -> None:
        if decision != "expired":
            gate.decide(decision)
            return
        gate.expire()

        class Later(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> Any:
                return datetime.now(tz) + timedelta(minutes=5, seconds=1)

        monkeypatch.setattr(tool_hub, "datetime", Later)

    while_waiting(monkeypatch, decide)
    code, answer = tool.run("credentials", "rotate", "--force")
    assert (code, answer.get("reason")) == (0 if reason is None else 1, reason)
    assert len(gate.sent) == (2 if old and decision == "declined" else sent)
    assert len(gate.rows) == 1


@pytest.mark.parametrize("old", [False, True])
def test_an_undecided_step_ends_with_the_first_refusal(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, old: bool
) -> None:
    gate = Confirming(hub, old=old)
    monkeypatch.setattr(tool_hub, "CONFIRM_WAIT_MAX_S", 2 * tool_hub.CONFIRM_POLL_S)
    waits = while_waiting(monkeypatch, lambda: None)
    answer = tool.run("credentials", "rotate", "--force")[1]
    assert (answer["reason"], answer["confirmation_id"]) == ("confirmation_required", gate.rows[0].id)
    assert (len(waits), len(gate.sent)) == (2, 1)


@pytest.mark.parametrize(
    "answers",
    [
        [(200, {"state": "maybe"})],
        [(200, {})],
        [(403, {"error": "forbidden"})],
        [(404, {"error": "not_found"}), (200, {"confirmations": "none"})],
    ],
)
def test_an_answer_that_names_no_state_is_no_decision(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, answers: list[tuple[int, Any]]
) -> None:
    gate = Confirming(hub)

    def unclear() -> None:
        hub.hooks[("GET", f"/v1/me/step-confirmations/{gate.rows[0].id}")] = lambda body, request: answers[0]
        hub.hooks[("GET", "/v1/me/step-confirmations")] = lambda body, request: answers[-1]

    while_waiting(monkeypatch, unclear)
    assert tool.run("credentials", "rotate", "--force")[1]["reason"] == "confirmation_required"
    assert len(gate.sent) == 1


def test_a_read_without_an_answer_is_repeated(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = Confirming(hub)
    found: list[str | PlatformError] = [PlatformError("hub_timeout"), "open", "confirmed"]

    def state(self: AgentClient, ident: str, expires_at: object) -> str:
        following = found.pop(0)
        if isinstance(following, PlatformError):
            raise following
        return following

    monkeypatch.setattr(AgentClient, "confirmation_state", state)
    waits = while_waiting(monkeypatch, lambda: gate.decide("confirmed"))
    assert tool.run("credentials", "rotate", "--force")[1]["status"] == "rotated"
    assert (len(waits), len(gate.sent)) == (3, 2)


def test_a_revoked_agent_ends_the_wait(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    Confirming(hub)
    agent = next(iter(hub.agents))
    while_waiting(monkeypatch, lambda: hub.revoke(agent))
    assert tool.run("credentials", "rotate", "--force")[1]["error"] == "agent_revoked"


def test_the_command_may_wait_again_after_the_upkeep_failed(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever the upkeep raises, the block ends; within it the client does not wait, outside it does."""
    opened = Account.open(Home.from_env(tool.env))
    seen: list[bool] = []

    def broken(found: Account, report: upkeep.Report) -> None:
        seen.append(found.steps is not None)
        with found.unattended():
            seen.append(found.steps is not None)
        raise RuntimeError("broken")

    monkeypatch.setattr(upkeep, "prepare", broken)
    try:
        with pytest.raises(RuntimeError):
            upkeep.around(opened, lambda: {})
        assert (opened.steps, opened.client.wait_confirmation) == (None, True)
        with pytest.raises(RuntimeError):
            upkeep.sync(opened)
        assert (opened.steps, opened.client.wait_confirmation) == (None, True)
    finally:
        opened.close()
    assert seen == [True, True, True, True]


def test_an_older_hub_and_no_expiry_name_no_decision(tool: Tool, hub: HubFake, account: User) -> None:
    """Without the time of the expiry, having left the open list proves nothing, so nothing is sent again."""
    Confirming(hub, old=True)
    opened = Account.open(Home.from_env(tool.env))
    try:
        assert opened.client.confirmation_state("x", None) == tool_hub.UNKNOWN
    finally:
        opened.close()


def test_the_reads_of_the_block_are_the_reads_of_the_command(tool: Tool, hub: HubFake, account: User) -> None:
    """Only the writes go another way: a repeated read within `cached_reads` still reaches the hub once."""
    opened = Account.open(Home.from_env(tool.env))
    hub.requests.clear()
    try:
        with opened.cached_reads(), opened.unattended():
            assert opened.call("GET", "/v1/me") == opened.call("GET", "/v1/me")
    finally:
        opened.close()
    assert [(request.method, request.path) for request in hub.requests] == [("GET", "/v1/me")]


def test_a_blocked_rotation_asks_nobody_and_is_named(tool: Tool, hub: HubFake, account: User) -> None:
    """A record the tool cannot open blocks the rotation before the hub sees it."""
    owe_a_rotation(tool, hub, account)
    gate = Confirming(hub)
    header = {"author": account.id, "owner": "another", "kind": "github", "epoch": 1}
    hub.credentials[(account.id, "github")] = {"record": {"header": header}, "version": 1}
    found = step(tool.run("status")[1])
    assert (found["step"], found["error"], found["kinds"]) == ("credentials", "credentials_blocked", ["github"])
    assert gate.rows == []


def test_the_work_runs_outside_the_block(tool: Tool, hub: HubFake, account: User) -> None:
    opened = Account.open(Home.from_env(tool.env))
    try:
        result = upkeep.around(opened, lambda: {"waits": opened.steps is None and opened.client.wait_confirmation})
    finally:
        opened.close()
    assert result["waits"] is True
