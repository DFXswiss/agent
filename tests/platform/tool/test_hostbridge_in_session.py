"""The laptop bridge from a session (ADR-5429, ADR-5552): the person's hosted orchestrator sets the switch and the
release of its person's bridge at the hub with the commands its person uses, and serves a bridge on its own computer.
There the tool only takes and answers: every operation goes to the guest, which carries it out apart from the tool's
account (`tests/platform/guest/orchestrator/test_bridge.py`, `tests/platform/guest_linux/test_bridge_linux.py`).
The gate of a laptop from a session is an order the agent signs (ADR-5576, `test_hostorder.py`)."""

from __future__ import annotations

import json
import socket
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import eventio, hostbridge, hostchrome, hostgate, relay
from agent_platform.errors import PlatformError
from agent_platform.hostbridge import Refusal
from agent_platform.relay import GuestRefused
from agent_platform.state import Home
from tests.platform.tool.test_hostbridge import REQUEST, FakeAccount, fresh, view

WG = "01930060-0000-7000-8000-000000000501"
RELAY = {relay.RELAY_ENV: "/run/agent/relay.sock"}
ON = SimpleNamespace(once=False, respect_off=False)
IN_SESSION: Any = SimpleNamespace(environ=RELAY)
OUTSIDE: Any = SimpleNamespace(environ={})
RESULT = {"exit_code": 0, "stdout": "out\n", "stderr": "", "stdout_bytes": 4, "stderr_bytes": 0, "truncated": False}


@pytest.fixture
def guest(tmp_path: Path) -> Home:
    found = Home(tmp_path / "guest", "/nonexistent/security", keychain=False)
    found.ensure_dir()
    return found


class Guest:
    """The guest's control process as the tool reaches it (`relay.guest_op`): records the ops and answers them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answer: Any = None) -> None:
        self.ops: list[tuple[str, dict[str, Any], float]] = []
        self.answer = answer
        monkeypatch.setattr(hostbridge, "guest_op", self)

    def __call__(self, op: str, args: dict[str, Any], timeout: float) -> dict[str, Any]:
        self.ops.append((op, dict(args), timeout))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return dict(self.answer if self.answer is not None else {"serving": args.get("enabled")})


@pytest.fixture
def nothing_runs_here(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Everything that would carry an operation out in the tool's own account, or ask a person there."""
    ran: list[Any] = []

    def forbidden(*args: Any, **_options: Any) -> Any:
        ran.append(args)
        raise AssertionError("the tool's account carries nothing out in a session")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    for name in ("run_command", "run_script", "file_operation", "_carried_out", "_execute"):
        monkeypatch.setattr(hostbridge, name, forbidden)
    monkeypatch.setattr(hostgate, "ask", forbidden)
    monkeypatch.setattr(hostchrome, "operate", forbidden)
    monkeypatch.setattr(hostchrome, "close_all", forbidden)
    return ran


def sealing(monkeypatch: pytest.MonkeyPatch, params: dict[str, Any]) -> list[Any]:
    sealed: list[Any] = []
    monkeypatch.setattr(hostbridge, "params_of", lambda account, request, now=None: dict(params))

    def seal(account: Any, org: str, scope: Any, kind: str, body: Any, **_named: Any) -> dict[str, Any]:
        sealed.append(body)
        return {"header": {}, "ct": "x", "sig": "y"}

    monkeypatch.setattr(eventio, "seal", seal)
    return sealed


def test_host_on_in_a_session_switches_and_has_the_guest_start_the_polling(
    guest: Home, monkeypatch: pytest.MonkeyPatch, nothing_runs_here: list[Any]
) -> None:
    hostgate.off_marker(guest).touch()
    found = Guest(monkeypatch)
    account: Any = FakeAccount(guest, {("PUT", "/v1/me/host"): view(True)})
    with relay.session_mode(RELAY):
        answer = hostbridge._on(account, ON, IN_SESSION)
    assert (answer["enabled"], answer["serving"]) == (True, True)
    assert account.calls == [("PUT", "/v1/me/host", {"enabled": True})]  # no poll by this command
    assert [(op, args) for op, args, _ in found.ops] == [("bridge.serve", {"enabled": True})]
    assert not hostgate.is_off(guest)
    assert nothing_runs_here == []


def test_a_guest_that_cannot_start_the_polling_leaves_the_bridge_off(
    guest: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    Guest(monkeypatch, GuestRefused("unavailable"))
    account: Any = FakeAccount(guest, {("PUT", "/v1/me/host"): [view(True), view(False)]})
    with relay.session_mode(RELAY), pytest.raises(PlatformError) as failed:
        hostbridge._on(account, ON, IN_SESSION)
    assert (failed.value.code, failed.value.fields["reason"]) == ("bridge_unavailable", "unavailable")
    assert [call[2] for call in account.calls] == [{"enabled": True}, {"enabled": False}]
    assert hostgate.is_off(guest)


def test_host_off_in_a_session_ends_the_polling_and_the_switch(
    guest: Home, monkeypatch: pytest.MonkeyPatch, nothing_runs_here: list[Any]
) -> None:
    found = Guest(monkeypatch)
    account: Any = FakeAccount(guest, {("PUT", "/v1/me/host"): view(False)})
    with relay.session_mode(RELAY):
        assert hostbridge._off(account, SimpleNamespace(), IN_SESSION)["enabled"] is False
    assert [(op, args) for op, args, _ in found.ops] == [("bridge.serve", {"enabled": False})]
    assert account.calls == [("PUT", "/v1/me/host", {"enabled": False})]
    assert hostgate.is_off(guest)
    # a guest that does not answer never keeps the switch on
    found.answer = GuestRefused("unanswered")
    with relay.session_mode(RELAY):
        assert hostbridge._off(account, SimpleNamespace(), IN_SESSION)["enabled"] is False
    assert nothing_runs_here == []


def test_host_off_outside_a_session_stops_the_bridge_of_this_computer(
    guest: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    closing: list[Any] = []
    monkeypatch.setattr(hostchrome, "close_all", lambda *args, **options: closing.append(args))
    found = Guest(monkeypatch)
    account: Any = FakeAccount(guest, {("PUT", "/v1/me/host"): view(False)})
    with relay.session_mode({}):
        assert hostbridge._off(account, SimpleNamespace(), OUTSIDE)["enabled"] is False
    assert (len(closing), found.ops, hostgate.is_off(guest)) == (1, [], True)


@pytest.mark.parametrize("off", [False, True])
def test_host_release_in_a_session_is_the_release_at_the_hub(guest: Home, off: bool) -> None:
    path = f"/v1/workgroups/{WG}/host"
    account: Any = FakeAccount(guest, {("PUT", path): {"wg_id": WG, "enabled": not off, "set_at": "t"}})
    context: Any = SimpleNamespace(environ=RELAY)
    with relay.session_mode(RELAY):
        found = hostbridge._release(account, SimpleNamespace(wg=WG, off=off), context)
    assert found["enabled"] is not off
    assert account.calls == [("PUT", path, {"enabled": not off})]


def test_an_operation_taken_in_a_session_is_carried_out_by_the_guest_alone(
    guest: Home, monkeypatch: pytest.MonkeyPatch, nothing_runs_here: list[Any]
) -> None:
    """End to end on the tool's side: the request the hub handed over, its verified parameters, the guest's op, the
    sealed answer. Nothing runs in the tool's account and nobody is asked, also while the gate's file says so."""
    params = {"command": "echo out", "stdin": "typed", "timeout_seconds": 40}
    sealed = sealing(monkeypatch, params)
    found = Guest(monkeypatch, RESULT)
    account: Any = FakeAccount(guest)
    request = fresh()
    assert hostgate.load(guest).confirm is True
    with relay.session_mode(RELAY):
        assert hostbridge.handle(account, RELAY, request, Path("/nonexistent")) == "ok"
    ((op, args, timeout),) = found.ops
    assert op == "bridge.run"
    assert args == {"operation_id": request["operation_id"], "document": {**params, "type": "host.exec"}}
    assert timeout == 40 + hostbridge.HOSTED_WAIT
    assert sealed == [RESULT]
    (method, path, body) = account.calls[-1]
    assert (method, path) == ("POST", "/v1/me/host/answer")
    assert set(body) == {"operation_id", "attempt", "answer"}
    assert nothing_runs_here == []
    # the same request handed over again never runs twice
    with relay.session_mode(RELAY):
        assert hostbridge.handle(account, RELAY, request, Path("/nonexistent")) == "unverified"
    assert len(found.ops) == 1


def test_a_file_operation_in_a_session_goes_the_same_way(
    guest: Home, monkeypatch: pytest.MonkeyPatch, nothing_runs_here: list[Any]
) -> None:
    params = {"action": "read", "path": "~/a.txt"}
    sealed = sealing(monkeypatch, params)
    read = {"action": "read", "path": "~/a.txt", "bytes": 4, "content": "text", "encoding": "utf8"}
    found = Guest(monkeypatch, read)
    account: Any = FakeAccount(guest)
    with relay.session_mode(RELAY):
        assert hostbridge.handle(account, RELAY, fresh(type="host.file"), Path("/nonexistent")) == "ok"
    assert found.ops[0][1]["document"] == {**params, "type": "host.file"}
    assert found.ops[0][2] == hostbridge.HOSTED_FILE_TIMEOUT + hostbridge.HOSTED_WAIT
    assert sealed == [read]
    assert nothing_runs_here == []


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"reason": "not_found"}, "not_found"),
        ({"reason": "no_permission"}, "no_permission"),
        ({"reason": "a text of the guest"}, "failed"),
        ({"exit_code": 0}, "failed"),
        (GuestRefused("unavailable"), "failed"),
        (GuestRefused("refused"), "failed"),
        (GuestRefused("unanswered"), "failed"),
    ],
)
def test_what_the_guest_does_not_carry_out_is_a_reason_of_the_closed_list(
    monkeypatch: pytest.MonkeyPatch, answer: Any, reason: str
) -> None:
    Guest(monkeypatch, answer)
    with pytest.raises(Refusal) as refused:
        hostbridge.hosted_operation(REQUEST, {"command": "ls"})
    assert refused.value.reason == reason


@pytest.mark.parametrize("kind", ["host.applescript", "host.browser.open"])
def test_what_is_not_on_the_orchestrators_computer_fails_without_the_guest(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    found = Guest(monkeypatch, RESULT)
    with pytest.raises(Refusal) as refused:
        hostbridge.hosted_operation({**REQUEST, "type": kind}, {"script": "x"})
    assert (refused.value.reason, found.ops) == ("failed", [])


def test_a_refused_command_never_reaches_the_guest(
    guest: Home, monkeypatch: pytest.MonkeyPatch, nothing_runs_here: list[Any]
) -> None:
    sealing(monkeypatch, {"command": "security find-generic-password -s x"})
    found = Guest(monkeypatch, RESULT)
    account: Any = FakeAccount(guest)
    with relay.session_mode(RELAY):
        assert hostbridge.handle(account, RELAY, fresh(), Path("/nonexistent")) == "refused_tool"
    assert found.ops == []
    assert account.calls[-1][2]["reason"] == "refused_tool"


@pytest.mark.parametrize("argv", [["host", "confirm", "off"], ["host", "allow"], ["host", "revoke"]], ids=" ".join)
def test_a_session_runs_the_commands_of_the_gate(argv: list[str]) -> None:
    """ADR-5576: the commands of the gate run in a session, as an order for the person's laptop
    (`test_hostorder.py`); the person's choice on that computer does not."""
    assert relay.refused_in_session(argv) is False
    assert relay.refused_in_session(["host", "local", "on"]) is True
    assert relay.refused_in_session(["host", "on"]) is False
    assert relay.refused_in_session(["host", "off"]) is False
    assert relay.refused_in_session(["host", "release", "--wg", WG]) is False


def test_the_guests_socket_answers_one_op(tmp_path: Path) -> None:
    """`relay.guest_op` on a real socket: the frame of `agent_guest.apisock` and its answers."""
    path = str(tmp_path / "orch.sock")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(4)
    answers = [
        b'{"id":1,"ok":true,"result":{"serving":true}}\n',
        b'{"id":1,"ok":false,"error":"refused"}\n',
        b"no json\n",
        b"",
    ]
    seen: list[Any] = []

    def serve() -> None:
        for answer in answers:
            connection, _ = server.accept()
            with connection:
                seen.append(json.loads(connection.makefile("rb").readline()))
                connection.sendall(answer)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    with relay.session_mode({relay.RELAY_ENV: path}):
        assert relay.guest_op("bridge.serve", {"enabled": True}, 5) == {"serving": True}
        for code in ("refused", "unanswered", "unanswered"):
            with pytest.raises(GuestRefused) as refused:
                relay.guest_op("bridge.serve", {"enabled": True}, 5)
            assert refused.value.code == code
    thread.join(5)
    server.close()
    assert seen[0] == {"id": 1, "op": "bridge.serve", "args": {"enabled": True}}
    with relay.session_mode({}), pytest.raises(GuestRefused):
        relay.guest_op("bridge.serve", {"enabled": True}, 1)
