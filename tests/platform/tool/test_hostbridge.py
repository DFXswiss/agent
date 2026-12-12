"""The laptop bridge of the agent tool (ADR-904 section 4, stage S4a; `agent_platform.hostbridge`): what it does with a
request the hub handed over - the parameters only from the session device's sealed event, the gate before anything
runs, a command in the owner's account with its timeout, bounded output and the off switch, a file read or written
within its bounds - and how it answers: the sealed result or a reason of the closed list, never a laptop text. The
hub's side and the path end to end are `tests/platform/hub/hostbridge` and `realhub/test_hostbridge_realhub.py`."""

from __future__ import annotations

import base64
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import eventio, hostbridge, hostgate
from agent_platform.errors import PlatformError
from agent_platform.hostbridge import Refusal
from agent_platform.state import Home

Json = dict[str, Any]
OP = "0193002d-0000-7000-8000-0000000000d1"
ORG = "0193002d-0000-7000-8000-0000000000d5"
WG = "0193002d-0000-7000-8000-0000000000d4"
TASK = "0193002d-0000-7000-8000-0000000000d6"
SESSION = "0193002d-0000-7000-8000-0000000000d3"
DEVICE = "0193002d-0000-7000-8000-0000000000d7"
REQUEST: Json = {
    "operation_id": OP,
    "attempt": 1,
    "type": "host.exec",
    "org_id": ORG,
    "wg_id": WG,
    "task_id": TASK,
    "session_id": SESSION,
    "device_id": DEVICE,
    "created_at": "2026-12-12T08:00:00.000Z",
}


class FakeAccount:
    """The paired account as the bridge uses it: its home and its calls to the hub (answered from `answers`)."""

    def __init__(self, home: Home, answers: dict[tuple[str, str], Any] | None = None) -> None:
        self.home = home
        self.answers = answers or {}
        self.calls: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: object | None = None) -> Json:
        self.calls.append((method, path, body))
        found = self.answers.get((method, path), {"recorded": True})
        if isinstance(found, list):
            found = found.pop(0)
        if isinstance(found, BaseException):
            raise found
        return dict(found)


@pytest.fixture
def home(tmp_path: Path) -> Home:
    found = Home(tmp_path / "home", "/nonexistent/security", keychain=False)
    found.ensure_dir()
    return found


@pytest.fixture
def user_home(tmp_path: Path) -> Path:
    found = tmp_path / "user"
    found.mkdir()
    return found


def view(enabled: bool = True) -> Json:
    return {"enabled": enabled, "seen_at": None, "online": enabled, "releases": []}


# --- reading the request ---------------------------------------------------------------------------------------------


def test_the_parameters_come_only_from_the_session_devices_sealed_event(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    account: Any = FakeAccount(home)
    asked: list[Any] = []
    good: dict[str, Any] = {
        "task": TASK,
        "body": {"operation_id": OP, "type": "host.exec", "params": {"command": "ls"}},
    }
    events: list[Any] = [None, {"task": TASK, "locked": True}, {**good, "task": "other"}, good]

    def pull(account: Any, scope: str, query: Any, after: int = 0) -> tuple[list[Any], int]:
        asked.append((scope, dict(query)))
        return ["a", "b", "c", "d"], 4

    def open_item(account: Any, org: str, scope: Any, item: Any, session_device: Any = None) -> Any:
        assert (org, scope, session_device) == (ORG, ("wg", WG), DEVICE)
        return events["abcd".index(item)]

    monkeypatch.setattr(eventio, "pull", pull)
    monkeypatch.setattr(eventio, "open_item", open_item)
    assert hostbridge.params_of(account, REQUEST) == {"command": "ls"}
    assert asked == [(WG, {"kinds": "operation.params", "session": SESSION, "ref": OP})]
    for wrong in (
        {**good["body"], "operation_id": "other"},
        {**good["body"], "type": "host.file"},
        {**good["body"], "params": "ls"},
    ):
        events[3] = {"task": TASK, "body": wrong}
        with pytest.raises(Refusal) as refused:
            hostbridge.params_of(account, REQUEST)
        assert refused.value.reason == "unverified"

    def unreadable(*args: Any, **kwargs: Any) -> Any:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(eventio, "pull", unreadable)
    with pytest.raises(Refusal) as refused:
        hostbridge.params_of(account, REQUEST)
    assert refused.value.reason == "unverified"


def test_paths_are_absolute_or_below_the_home(user_home: Path) -> None:
    assert hostbridge.expand("~/a/b", user_home) == user_home / "a" / "b"
    assert hostbridge.expand("/tmp/x", user_home) == Path("/tmp/x")
    for wrong in ("a", "~", "/a\x00b"):
        with pytest.raises(Refusal):
            hostbridge.expand(wrong, user_home)


# --- host.exec -------------------------------------------------------------------------------------------------------


def test_a_command_runs_in_the_owners_account_with_its_input(home: Home, user_home: Path) -> None:
    (user_home / "work").mkdir()
    result = hostbridge.run_command(
        home, {"command": "pwd; cat; echo oops >&2; exit 3", "cwd": "~/work", "stdin": "in"}, user_home
    )
    assert result["stdout"] == f"{user_home / 'work'}\nin"
    assert (result["stderr"], result["exit_code"], result["timed_out"], result["truncated"]) == (
        "oops\n",
        3,
        False,
        False,
    )
    assert (result["stdout_bytes"], result["stderr_bytes"]) == (len(result["stdout"]), 5)
    assert hostbridge.run_command(home, {"command": "true"}, user_home)["exit_code"] == 0  # default ~/
    assert hostbridge.run_command(home, {"command": "kill -9 $$"}, user_home)["exit_code"] is None  # a signal


def test_the_output_is_bounded_and_the_rest_counted(home: Home, user_home: Path) -> None:
    result = hostbridge.run_command(home, {"command": "head -c 200000 /dev/zero | tr '\\0' a"}, user_home)
    assert (len(result["stdout"]), result["stdout_bytes"], result["truncated"]) == (hostbridge.MAX_OUTPUT, 200000, True)
    escaped = {**result, "stdout": "\x01" * hostbridge.MAX_OUTPUT, "stderr": "\x02" * 1000}
    fitted = hostbridge.bounded(escaped)
    assert fitted["truncated"] is True
    assert len(fitted["stdout"]) < hostbridge.MAX_OUTPUT
    many_errors = {**result, "stdout": "", "stderr": "\x02" * hostbridge.MAX_OUTPUT, "truncated": False}
    assert len(hostbridge.bounded(many_errors)["stderr"]) < hostbridge.MAX_OUTPUT
    small = {**result, "stdout": "ok", "truncated": False}
    assert hostbridge.bounded(small) == small


def test_a_command_is_stopped_by_its_timeout(home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    started = time.monotonic()
    result = hostbridge.run_command(home, {"command": "echo started; sleep 30", "timeout_seconds": 1}, user_home)
    assert time.monotonic() - started < 10
    assert (result["exit_code"], result["timed_out"], result["stdout"]) == (None, True, "started\n")


def test_the_off_switch_stops_a_running_command_at_once(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    switch = threading.Timer(0.3, lambda: hostgate.off_marker(home).touch())
    switch.start()
    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, {"command": "sleep 30"}, user_home)
    switch.join()
    assert refused.value.reason == hostgate.OFF


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({"command": ""}, "invalid"),
        ({"command": 5}, "invalid"),
        ({"command": "a\x00b"}, "invalid"),
        ({"command": "ls", "cwd": "work"}, "invalid"),
        ({"command": "ls", "timeout_seconds": 0}, "invalid"),
        ({"command": "ls", "timeout_seconds": True}, "invalid"),
        ({"command": "ls", "stdin": "x" * 65537}, "invalid"),
        ({"command": "gh auth token"}, "refused_tool"),
        ({"command": "ls", "cwd": "~/missing"}, "not_found"),
    ],
)
def test_a_command_the_bridge_does_not_run(home: Home, user_home: Path, params: Json, reason: str) -> None:
    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, params, user_home)
    assert refused.value.reason == reason


@pytest.mark.parametrize(("error", "reason"), [(PermissionError(), "no_permission"), (OSError(), "failed")])
def test_a_shell_that_does_not_start(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, reason: str
) -> None:
    def popen(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr("agent_platform.hostbridge.subprocess.Popen", popen)
    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, {"command": "ls"}, user_home)
    assert refused.value.reason == reason


def test_input_the_command_does_not_read_is_dropped(home: Home, user_home: Path) -> None:
    result = hostbridge.run_command(home, {"command": "exec 0<&-; echo done", "stdin": "x" * 65536}, user_home)
    assert result["stdout"] == "done\n"


# --- host.file -------------------------------------------------------------------------------------------------------


def test_a_file_is_read_and_written_within_its_bounds(user_home: Path) -> None:
    written = hostbridge.file_operation({"action": "write", "path": "~/a.txt", "content": "grüße"}, user_home)
    assert written == {"action": "write", "path": "~/a.txt", "bytes": len("grüße".encode())}
    assert hostbridge.file_operation({"action": "read", "path": "~/a.txt"}, user_home) == {
        "action": "read",
        "path": "~/a.txt",
        "bytes": 7,
        "content": "grüße",
        "encoding": "utf8",
    }
    raw = bytes(range(256))
    encoded = base64.b64encode(raw).decode()
    path = str(user_home / "b.bin")
    hostbridge.file_operation({"action": "write", "path": path, "content": encoded, "encoding": "base64"}, user_home)
    found = hostbridge.file_operation({"action": "read", "path": path, "encoding": "base64"}, user_home)
    assert (found["content"], found["bytes"]) == (encoded, 256)


def test_a_file_the_bridge_does_not_touch(user_home: Path) -> None:
    (user_home / "big").write_bytes(b"x" * (hostbridge.MAX_FILE + 1))
    (user_home / ".ssh").mkdir()
    (user_home / ".ssh" / "id").write_text("secret")
    (user_home / "dir").mkdir()
    locked = user_home / "locked.txt"
    locked.write_text("x")
    locked.chmod(0)
    big = base64.b64encode(b"x" * (hostbridge.MAX_FILE + 1)).decode()
    cases: list[tuple[Json, str]] = [
        ({"action": "delete", "path": "~/a"}, "invalid"),
        ({"action": "read"}, "invalid"),
        ({"action": "read", "path": "~/a", "encoding": "latin1"}, "invalid"),
        ({"action": "read", "path": "~/a", "content": ""}, "invalid"),
        ({"action": "write", "path": "~/a"}, "invalid"),
        ({"action": "write", "path": "~/a", "content": "%%%", "encoding": "base64"}, "invalid"),
        ({"action": "write", "path": "~/a", "content": big, "encoding": "base64"}, "too_large"),
        ({"action": "read", "path": "~/big"}, "too_large"),
        ({"action": "read", "path": "~/.ssh/id"}, "refused_tool"),
        ({"action": "read", "path": "~/missing"}, "not_found"),
        ({"action": "write", "path": "~/missing/a", "content": "x"}, "not_found"),
        ({"action": "read", "path": "~/dir"}, "failed"),
    ]
    if os.geteuid() != 0:  # root reads everything: the permission case needs a person's account
        cases.append(({"action": "read", "path": "~/locked.txt"}, "no_permission"))
    for params, reason in cases:
        with pytest.raises(Refusal) as refused:
            hostbridge.file_operation(params, user_home)
        assert refused.value.reason == reason, params


def test_a_path_that_does_not_resolve_is_still_checked(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = Path.resolve

    def broken(self: Path, strict: bool = False) -> Path:
        if str(self) == "/nonexistent/x":
            raise OSError("loop")
        return original(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", broken)
    with pytest.raises(Refusal) as refused:
        hostbridge.file_operation({"action": "read", "path": "/nonexistent/x"}, user_home)
    assert refused.value.reason == "not_found"


def test_the_owner_sees_what_a_session_asks() -> None:
    text = hostbridge.describe(REQUEST, {"command": "ls"})
    assert text == f"A session of your task {TASK} wants to run this command in ~/:\n\nls\n\nAllow it?"
    file_request = {**REQUEST, "type": "host.file"}
    assert "write the file /tmp/x" in hostbridge.describe(file_request, {"action": "write", "path": "/tmp/x"})
    assert "read the file ~/a" in hostbridge.describe(file_request, {"action": "read", "path": "~/a"})


# --- one request -----------------------------------------------------------------------------------------------------


@pytest.fixture
def requested(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The request's parameters as `params_of` reads them (tested above), and what `eventio.seal` sealed."""
    state: dict[str, Any] = {"params": {"command": "echo hi"}, "sealed": []}
    monkeypatch.setattr(hostbridge, "params_of", lambda account, request: dict(state["params"]))

    def seal(account: Any, org: str, scope: Any, kind: str, body: Any, **extra: str) -> Json:
        if state.get("seal_fails"):
            raise PlatformError("hub_refused", reason="epoch_stale")
        state["sealed"].append((org, scope, kind, body, extra))
        return {"sealed": kind}

    monkeypatch.setattr(eventio, "seal", seal)
    return state


def _answers(account: FakeAccount) -> list[Any]:
    return [body for method, path, body in account.calls if path == "/v1/me/host/answer"]


def test_an_allowed_command_is_answered_sealed(
    home: Home, user_home: Path, tmp_path: Path, requested: dict[str, Any]
) -> None:
    account: Any = FakeAccount(home)
    allow = tmp_path / "allow"
    allow.write_text("#!/bin/sh\nexit 0\n")
    allow.chmod(0o700)
    assert hostbridge.handle(account, {hostgate.CONFIRMER_ENV: str(allow)}, REQUEST, user_home) == "ok"
    [(org, scope, kind, body, extra)] = requested["sealed"]
    assert (org, scope, kind, body["stdout"]) == (ORG, ("wg", WG), "host.answer", "hi\n")
    assert extra == {"wg": WG, "task": TASK, "session": SESSION, "ref": OP}
    assert _answers(account) == [{"operation_id": OP, "attempt": 1, "answer": {"sealed": "host.answer"}}]


def test_the_gate_decides_on_the_laptop(home: Home, user_home: Path, tmp_path: Path, requested: dict[str, Any]) -> None:
    account: Any = FakeAccount(home)
    deny = tmp_path / "deny"
    deny.write_text("#!/bin/sh\nexit 1\n")
    deny.chmod(0o700)
    environ = {hostgate.CONFIRMER_ENV: str(deny)}
    assert hostbridge.handle(account, environ, REQUEST, user_home) == "denied"
    # a standing permission of the task and category runs it without a question
    hostgate.permit(home, TASK, "shell", 10, hostbridge._now())
    assert hostbridge.handle(account, environ, REQUEST, user_home) == "ok"
    assert hostbridge.handle(account, environ, {**REQUEST, "type": "host.file"}, user_home) == "denied"
    # the owner switched the confirmation off (an optional setting, E-11)
    hostgate.revoke(home, None)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    requested["params"] = {"action": "write", "path": "~/c.txt", "content": "c"}
    assert hostbridge.handle(account, environ, {**REQUEST, "type": "host.file"}, user_home) == "ok"
    assert (user_home / "c.txt").read_text() == "c"
    reasons = [body.get("reason") for body in _answers(account)]
    assert reasons == ["denied", None, "denied", None]


def test_a_refusal_is_answered_with_its_reason_and_off_with_nothing(
    home: Home, user_home: Path, tmp_path: Path, requested: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    account: Any = FakeAccount(home)
    assert hostbridge.handle(account, {}, {**REQUEST, "type": "host.browser"}, user_home) == "invalid"
    requested["params"] = {"command": "ssh somewhere"}
    assert hostbridge.handle(account, {}, REQUEST, user_home) == "refused_tool"  # never asked
    requested["params"] = {"command": "ls"}
    monkeypatch.setattr(hostgate, "ask", lambda home, environ, text: hostgate.OFF)
    assert hostbridge.handle(account, {}, REQUEST, user_home) == "off"
    assert [body.get("reason") for body in _answers(account)] == ["invalid", "refused_tool"]  # the hub ended it
    monkeypatch.setattr(hostgate, "ask", lambda home, environ, text: hostgate.ALLOW)
    requested["seal_fails"] = True
    assert hostbridge.handle(account, {}, REQUEST, user_home) == "failed"
    assert _answers(account)[-1] == {"operation_id": OP, "attempt": 1, "reason": "failed"}
    account.answers[("POST", "/v1/me/host/answer")] = {"stored": True}
    with pytest.raises(PlatformError) as refused:
        hostbridge.handle(account, {}, {**REQUEST, "type": "host.browser"}, user_home)
    assert refused.value.fields.get("reason") == "response_invalid"


# --- the loop and the commands ---------------------------------------------------------------------------------------


def test_the_bridge_serves_until_it_is_switched_off(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handled: list[Any] = []

    def handle(account: Any, environ: Any, request: Any, where: Path) -> str:
        handled.append(request["operation_id"])
        if request["attempt"] == 2:
            raise PlatformError("hub_unreachable")
        return "ok"

    monkeypatch.setattr(hostbridge, "handle", handle)
    polls = [
        PlatformError("hub_unreachable"),
        {"enabled": True, "request": None},
        {"enabled": True, "request": {**REQUEST, "device_id": "not-an-id"}},
        {"enabled": True, "request": REQUEST},
        {"enabled": True, "request": {**REQUEST, "attempt": 2}},
        {"enabled": False, "request": None},
    ]
    account: Any = FakeAccount(home, {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): polls})
    hostgate.off_marker(home).touch()  # an earlier `host off`
    # the LaunchAgent's start (`--respect-off`) leaves the bridge off and switches nothing on
    assert hostbridge.serve(account, {}, respect_off=True, user_home=user_home) == {
        "enabled": False,
        "stopped": "off",
        "handled": {},
    }
    assert account.calls == []
    # a person's `host on` starts afresh
    slept: list[float] = []
    found = hostbridge.serve(account, {}, user_home=user_home, sleep=slept.append)
    assert found == {"enabled": False, "stopped": "switched_off", "handled": {"ok": 1, "error": 1}}
    assert slept == [5.0]
    assert handled == [OP, OP]
    assert account.calls[0] == ("PUT", "/v1/me/host", {"enabled": True})


def test_one_poll_and_its_failures(home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hostbridge, "handle", lambda *args: "denied")
    account: Any = FakeAccount(
        home, {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): {"enabled": True, "request": REQUEST}}
    )
    assert hostbridge.serve(account, {}, once=True, user_home=user_home) == {
        "enabled": True,
        "stopped": "once",
        "handled": {"denied": 1},
    }
    account.answers[("POST", "/v1/me/host/poll")] = PlatformError("hub_unreachable")
    with pytest.raises(PlatformError):
        hostbridge.serve(account, {}, once=True, user_home=user_home)
    account.answers[("POST", "/v1/me/host/poll")] = PlatformError("hub_refused")
    with pytest.raises(PlatformError):
        hostbridge.serve(account, {}, user_home=user_home)

    def fails(*args: Any) -> str:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(hostbridge, "handle", fails)
    account.answers[("POST", "/v1/me/host/poll")] = {"enabled": True, "request": REQUEST}
    with pytest.raises(PlatformError):
        hostbridge.serve(account, {}, once=True, user_home=user_home)
    # switched off on this laptop while serving
    account.answers[("POST", "/v1/me/host/poll")] = {"enabled": True, "request": None}
    looks = iter([False, True, True])
    monkeypatch.setattr(hostgate, "is_off", lambda home: next(looks))
    assert hostbridge.serve(account, {}, user_home=user_home)["stopped"] == "off"
    account.answers[("PUT", "/v1/me/host")] = {"enabled": "yes"}
    with pytest.raises(PlatformError):
        hostbridge.switch(account, True)


def _args(**fields: Any) -> Any:
    return SimpleNamespace(**fields)


def test_the_commands(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    context: Any = SimpleNamespace(environ={})
    account: Any = FakeAccount(
        home,
        {
            ("PUT", "/v1/me/host"): view(False),
            ("GET", "/v1/me/host"): view(),
            ("PUT", f"/v1/workgroups/{WG}/host"): {"wg_id": WG, "enabled": True, "set_at": "2026-12-12T08:00:00.000Z"},
        },
    )
    assert hostbridge._off(account, _args(), context)["enabled"] is False
    assert hostgate.is_off(home)
    status = hostbridge._status(account, _args(), context)
    assert status["laptop"] == {"confirm": True, "permissions": [], "off": True}
    assert hostbridge._release(account, _args(wg=WG, off=False), context)["enabled"] is True
    for wrong in ({"wg_id": WG, "enabled": False}, {"wg_id": TASK, "enabled": True}):
        account.answers[("PUT", f"/v1/workgroups/{WG}/host")] = wrong
        with pytest.raises(PlatformError):
            hostbridge._release(account, _args(wg=WG, off=False), context)
    with pytest.raises(PlatformError) as refused:
        hostbridge._release(account, _args(wg="nope", off=True), context)
    assert refused.value.fields == {"reason": "wg"}
    assert hostbridge._confirm(account, _args(state="off"), context) == {"confirm": False, "permissions": []}
    assert hostbridge._allow(account, _args(task=TASK, category="files", minutes=5), context)["category"] == "files"
    with pytest.raises(PlatformError):
        hostbridge._allow(account, _args(task="nope", category="files", minutes=5), context)
    assert hostbridge._revoke(account, _args(task=TASK), context) == {"revoked": 1}
    assert hostbridge._revoke(account, _args(task=None), context) == {"revoked": 0}
    with pytest.raises(PlatformError):
        hostbridge._revoke(account, _args(task="nope"), context)
    seen: list[Any] = []

    def serve(account: Any, environ: Any, once: bool, respect_off: bool) -> dict[str, Any]:
        seen.append((once, respect_off))
        return {"stopped": "once"}

    monkeypatch.setattr(hostbridge, "serve", serve)
    assert hostbridge._on(account, _args(once=True, respect_off=False), context) == {"stopped": "once"}
    assert seen == [(True, False)]
