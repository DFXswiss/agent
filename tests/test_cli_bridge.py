from __future__ import annotations

import contextlib
import json
import os
import socket
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_cli import cli_bridge, stub
from agent_cli import main as agent_main
from agent_cli.cli_bridge import allowed, handle_request, load_or_create_token, serve
from agent_cli.runtime import Completed
from agent_cli.store import StoreError
from agent_cli.stub import parse_endpoint, request_proof

TOKEN = "0123456789abcdef" * 4
NONCE = "fedcba9876543210" * 4
_SIGNED = object()


def _request(argv: Any, proof: Any = _SIGNED, nonce: str = NONCE) -> bytes:
    body: dict[str, Any] = {"argv": argv}
    if proof is _SIGNED:
        proof = request_proof(TOKEN, nonce, argv)
    if proof is not None:
        body = {"proof": proof, **body}
    return (json.dumps(body) + "\n").encode("utf-8")


def _nonce_line(nonce: str = NONCE) -> bytes:
    return (json.dumps({"nonce": nonce}) + "\n").encode("utf-8")


@pytest.mark.no_pg
def test_allowed_store_and_spine() -> None:
    assert allowed(["task", "list"]) is True
    assert allowed(["next"]) is True
    assert allowed(["close-step"]) is True
    assert allowed(["session", "register", "--id", "s1", "--kind", "runner"]) is True
    assert allowed(["session", "skill", "attach", "--id", "s1", "--skill", "spine"]) is True
    assert allowed(["skills", "path"]) is True
    assert allowed(["status"]) is True
    assert allowed(["gate", "record"]) is True
    assert allowed(["models", "first", "--task", "t1"]) is True


@pytest.mark.no_pg
def test_denied_control_git_hub() -> None:
    assert allowed(["task", "close-from-pr", "--id", "t1"]) is False
    assert allowed(["session", "start", "--id", "s1"]) is False
    assert allowed(["session", "input", "--id", "s1", "--data", "x"]) is False
    assert allowed(["session", "keep-working", "--id", "s1"]) is False
    assert allowed(["run"]) is False
    assert allowed(["github", "pending"]) is False
    assert allowed(["watch", "assigned"]) is False
    assert allowed(["pair"]) is False
    assert allowed(["sync", "--follow"]) is False
    assert allowed([]) is False
    assert allowed(["session"]) is False


@pytest.mark.no_pg
def test_request_proof_binds_token_nonce_and_argv() -> None:
    proof = request_proof(TOKEN, NONCE, ["task", "list"])
    assert len(proof) == 64
    assert int(proof, 16) >= 0
    assert TOKEN not in proof
    assert request_proof(TOKEN, NONCE, ["task", "list"]) == proof
    assert request_proof("f" * 64, NONCE, ["task", "list"]) != proof
    assert request_proof(TOKEN, "0" * 64, ["task", "list"]) != proof
    assert request_proof(TOKEN, NONCE, ["task", "list", "--all"]) != proof
    assert request_proof(TOKEN, NONCE, ["tas", "klist"]) != proof


@pytest.mark.no_pg
def test_handle_request_runs_allowlisted(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        seen.append(list(argv))
        return Completed(0, "ok\n", "")

    monkeypatch.setattr("agent_cli.cli_bridge.agent_argv", lambda: ["agent"])
    out = handle_request(_request(["task", "list"]), token=TOKEN, nonce=NONCE, runner=runner)
    assert out == {"exit_code": 0, "stdout": "ok\n", "stderr": ""}
    assert seen == [["agent", "task", "list"]]


_WRONG_PROOFS: dict[str, Callable[[], Any]] = {
    "absent": lambda: None,
    "number": lambda: 7,
    "empty": lambda: "",
    "plain-token": lambda: TOKEN,
    "other-nonce": lambda: request_proof(TOKEN, "0" * 64, ["session", "list"]),
    "other-argv": lambda: request_proof(TOKEN, NONCE, ["session", "list", "--all"]),
    "other-token": lambda: request_proof("f" * 64, NONCE, ["session", "list"]),
    "short": lambda: request_proof(TOKEN, NONCE, ["session", "list"])[:-1],
    "long": lambda: request_proof(TOKEN, NONCE, ["session", "list"]) + "0",
    "non-ascii": lambda: "ä" * 64,
    "lone-surrogate": lambda: "\ud800" * 64,
}


@pytest.mark.no_pg
@pytest.mark.parametrize("kind", list(_WRONG_PROOFS))
def test_handle_request_requires_the_proof_of_the_bridge_token(kind: str) -> None:
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        seen.append(list(argv))
        return Completed(0, "", "")

    raw = _request(["session", "list"], proof=_WRONG_PROOFS[kind]())
    out = handle_request(raw, token=TOKEN, nonce=NONCE, runner=runner)
    assert out == {"exit_code": 2, "stdout": "", "stderr": "cli-bridge: proof missing or wrong"}
    assert seen == []


@pytest.mark.no_pg
def test_handle_request_refuses_the_plain_token() -> None:
    raw = (json.dumps({"token": TOKEN, "argv": ["session", "list"]}) + "\n").encode("utf-8")
    out = handle_request(raw, token=TOKEN, nonce=NONCE, runner=lambda _a: pytest.fail("must not run"))
    assert out["stderr"] == "cli-bridge: proof missing or wrong"


@pytest.mark.no_pg
def test_handle_request_checks_the_proof_before_argv() -> None:
    out = handle_request(b'{"argv":"not-a-list"}', token=TOKEN, nonce=NONCE, runner=lambda _a: Completed(0, "", ""))
    assert "proof" in out["stderr"]


@pytest.mark.no_pg
def test_handle_request_rejects_denied() -> None:
    out = handle_request(_request(["run"]), token=TOKEN, nonce=NONCE, runner=lambda _a: Completed(0, "", ""))
    assert out["exit_code"] == 2
    assert "not allowed" in out["stderr"]


@pytest.mark.no_pg
def test_handle_request_rejects_bad_json() -> None:
    out = handle_request(b"{", token=TOKEN, nonce=NONCE, runner=lambda _a: Completed(0, "", ""))
    assert out["exit_code"] == 2
    assert "invalid JSON" in out["stderr"]


@pytest.mark.no_pg
def test_handle_request_rejects_non_object() -> None:
    out = handle_request(b"[]", token=TOKEN, nonce=NONCE, runner=lambda _a: Completed(0, "", ""))
    assert out["exit_code"] == 2
    assert "object" in out["stderr"]


@pytest.mark.no_pg
@pytest.mark.parametrize("argv", [[""], "task", None, [1]], ids=["empty-item", "string", "absent", "number"])
def test_handle_request_rejects_bad_argv(argv: Any) -> None:
    out = handle_request(_request(argv), token=TOKEN, nonce=NONCE, runner=lambda _a: Completed(0, "", ""))
    assert out["exit_code"] == 2
    assert "argv" in out["stderr"]


@pytest.mark.no_pg
def test_load_or_create_token_creates_a_private_file(tmp_path: Path) -> None:
    agent_home = tmp_path / "missing" / "home"
    token = load_or_create_token(agent_home)
    path = agent_home / "cli-bridge.token"
    assert len(token) == 64
    assert int(token, 16) >= 0
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(agent_home.stat().st_mode) == 0o700
    assert path.read_text(encoding="ascii") == token
    assert load_or_create_token(agent_home) == token
    assert load_or_create_token(tmp_path / "other") != token


@pytest.mark.no_pg
def test_load_or_create_token_keeps_an_existing_home(tmp_path: Path) -> None:
    os.chmod(tmp_path, 0o755)
    load_or_create_token(tmp_path)
    assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o755


@pytest.mark.no_pg
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o602])
def test_load_or_create_token_refuses_a_file_others_can_access(tmp_path: Path, mode: int) -> None:
    path = tmp_path / "cli-bridge.token"
    path.write_text(TOKEN, encoding="ascii")
    os.chmod(path, mode)
    with pytest.raises(StoreError, match="grants group or other permissions; run chmod 600"):
        load_or_create_token(tmp_path)


@pytest.mark.no_pg
def test_load_or_create_token_refuses_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.write_text(TOKEN, encoding="ascii")
    os.chmod(target, 0o600)
    (tmp_path / "cli-bridge.token").symlink_to(target)
    with pytest.raises(StoreError, match="regular file"):
        load_or_create_token(tmp_path)


@pytest.mark.no_pg
def test_load_or_create_token_refuses_a_file_of_another_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    load_or_create_token(tmp_path)
    owner = os.geteuid()
    monkeypatch.setattr("agent_cli.keys.os.geteuid", lambda: owner + 1)
    with pytest.raises(StoreError, match="belongs to another user"):
        load_or_create_token(tmp_path)


@pytest.mark.no_pg
@pytest.mark.parametrize("swap", ["symlink", "shared-file"])
def test_load_or_create_token_checks_the_file_it_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swap: str
) -> None:
    path = tmp_path / "cli-bridge.token"
    load_or_create_token(tmp_path)
    other = tmp_path / "other"
    other.write_text("f" * 64, encoding="ascii")
    real_open = os.open

    def open_after_swap(file: Any, flags: int, *args: Any) -> int:
        if Path(file) == path and flags & os.O_NOFOLLOW:
            path.unlink()
            if swap == "symlink":
                os.chmod(other, 0o600)
                path.symlink_to(other)
            else:
                os.link(other, path)
                os.chmod(path, 0o644)
        return real_open(file, flags, *args)

    monkeypatch.setattr("agent_cli.cli_bridge.os.open", open_after_swap)
    expected: type[BaseException] = OSError if swap == "symlink" else StoreError
    with pytest.raises(expected):
        load_or_create_token(tmp_path)


@pytest.mark.no_pg
def test_load_or_create_token_names_the_token_only_once_it_is_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cli-bridge.token"
    stale = tmp_path / f".cli-bridge.token.tmp.{os.getpid()}"
    stale.write_bytes(b"")
    seen: list[tuple[str, bool]] = []
    real_link = os.link

    def link(src: Any, dst: Any) -> None:
        seen.append((Path(src).read_text(encoding="ascii"), path.exists()))
        real_link(src, dst)

    monkeypatch.setattr("agent_cli.cli_bridge.os.link", link)
    token = load_or_create_token(tmp_path)
    assert seen == [(token, False)]
    assert path.read_text(encoding="ascii") == token
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cli-bridge.token"]


@pytest.mark.no_pg
def test_load_or_create_token_leaves_no_partial_file_when_the_sync_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fsync(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("agent_cli.cli_bridge.os.fsync", fsync)
    with pytest.raises(OSError, match="disk full"):
        load_or_create_token(tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.no_pg
@pytest.mark.parametrize("content", [b"", b"abc", TOKEN.upper().encode("ascii"), b"\xff" * 64])
def test_load_or_create_token_refuses_a_malformed_file(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "cli-bridge.token"
    path.write_bytes(content)
    os.chmod(path, 0o600)
    with pytest.raises(StoreError, match="malformed"):
        load_or_create_token(tmp_path)


@pytest.mark.no_pg
def test_parse_endpoint() -> None:
    assert parse_endpoint("127.0.0.1:7846") == ("127.0.0.1", 7846)
    with pytest.raises(SystemExit):
        parse_endpoint("")
    with pytest.raises(SystemExit):
        parse_endpoint("no-port")
    with pytest.raises(SystemExit):
        parse_endpoint(":7846")
    with pytest.raises(SystemExit):
        parse_endpoint("127.0.0.1:0")
    with pytest.raises(SystemExit):
        parse_endpoint("127.0.0.1:x")


@pytest.mark.no_pg
def test_stub_token_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_HOME", str(tmp_path / "home"))
    assert stub.token_path() == tmp_path / "home" / "cli-bridge.token"
    monkeypatch.delenv("AGENT_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert stub.token_path() == tmp_path / ".local" / "share" / "agent" / "cli-bridge.token"


@pytest.mark.no_pg
def test_stub_read_token_prefers_the_variable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_CLI_BRIDGE_TOKEN", f" {TOKEN}\n")
    assert stub.read_token() == TOKEN


@pytest.mark.no_pg
def test_stub_read_token_from_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGENT_CLI_BRIDGE_TOKEN", "  ")
    with pytest.raises(SystemExit, match="cannot read the bridge token"):
        stub.read_token()
    (tmp_path / "cli-bridge.token").write_bytes(b"\xff")
    with pytest.raises(SystemExit, match="cannot read the bridge token"):
        stub.read_token()
    (tmp_path / "cli-bridge.token").write_text("\n", encoding="ascii")
    with pytest.raises(SystemExit, match="is empty"):
        stub.read_token()
    (tmp_path / "cli-bridge.token").unlink()
    token = load_or_create_token(tmp_path)
    assert stub.read_token() == token


class _FakeSock:
    """Answers each ``recv`` with the next chunk of ``replies``; empty once they are used up."""

    def __init__(self, replies: list[bytes]) -> None:
        self.sent = b""
        self.replies = list(replies)
        self.closed = False
        self.timeouts: list[float] = []

    def settimeout(self, value: float) -> None:
        self.timeouts.append(value)

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, _n: int) -> bytes:
        return self.replies.pop(0) if self.replies else b""

    def close(self) -> None:
        self.closed = True


def _stub_with(monkeypatch: pytest.MonkeyPatch, replies: list[bytes]) -> tuple[_FakeSock, list[Any]]:
    fake = _FakeSock(replies)
    targets: list[Any] = []

    def connect(address: Any, **kwargs: Any) -> _FakeSock:
        targets.append(address)
        fake.timeouts.append(kwargs["timeout"])
        return fake

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setenv("AGENT_CLI_BRIDGE_TOKEN", TOKEN)
    return fake, targets


@pytest.mark.no_pg
def test_stub_call_answers_the_nonce_with_a_proof(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = json.dumps({"exit_code": 0, "stdout": "hi\n", "stderr": ""}) + "\n"
    fake, targets = _stub_with(monkeypatch, [_nonce_line(), reply.encode("utf-8")])
    code = stub.call(["task", "list"], endpoint="127.0.0.1:7846")
    assert code == 0
    assert targets == [("127.0.0.1", 7846)]
    assert fake.sent == _request(["task", "list"])
    assert TOKEN.encode("ascii") not in fake.sent
    assert fake.closed is True
    assert capsys.readouterr().out == "hi\n"


@pytest.mark.no_pg
def test_stub_call_default_endpoint(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    reply = json.dumps({"exit_code": 3, "stdout": "out", "stderr": "err"}) + "\n" + "tail"
    _fake, targets = _stub_with(monkeypatch, [_nonce_line(), reply.encode("utf-8")])
    monkeypatch.setenv("AGENT_CLI_BRIDGE", "")
    assert stub.call(["status"]) == 3
    assert targets == [("127.0.0.1", 7846)]
    captured = capsys.readouterr()
    assert captured.out == "out\n"
    assert captured.err == "err\n"


@pytest.mark.no_pg
def test_stub_call_endpoint_variable_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = json.dumps({"exit_code": 0, "stdout": "", "stderr": "warn\n"}) + "\n"
    _fake, targets = _stub_with(monkeypatch, [_nonce_line(), reply.encode("utf-8")])
    monkeypatch.setenv("AGENT_CLI_BRIDGE", "127.0.0.2:9")
    assert stub.call(["status"]) == 0
    assert targets == [("127.0.0.2", 9)]


@pytest.mark.no_pg
@pytest.mark.parametrize(
    ("challenge", "expected"),
    [
        (b"[]\n", "invalid response"),
        (b'{"nonce": 5}\n', "invalid response"),
        (b'{"nonce": ""}\n', "invalid response"),
        (b"{}\n", "invalid response"),
        (b"{\n", "invalid response"),
        (b"\xff\n", "invalid response"),
        (b"", "invalid response"),
        (b"x" * (stub.MAX_REQUEST_BYTES + 4096), "too large"),
    ],
    ids=["non-object", "number", "empty", "missing", "bad-json", "bad-utf8", "closed", "too-large"],
)
def test_stub_call_sends_nothing_without_a_nonce(
    monkeypatch: pytest.MonkeyPatch, challenge: bytes, expected: str
) -> None:
    fake, _targets = _stub_with(monkeypatch, [challenge])
    with pytest.raises(SystemExit, match=expected):
        stub.call(["status"], endpoint="127.0.0.1:7846")
    assert fake.sent == b""
    assert fake.closed is True


@pytest.mark.no_pg
@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (b"[]\n", "invalid response"),
        (b"{\n", "invalid response"),
        (b"\xff\n", "invalid response"),
        (b"x" * (stub.MAX_REQUEST_BYTES + 4096), "too large"),
    ],
    ids=["non-object", "bad-json", "bad-utf8", "too-large"],
)
def test_stub_call_refuses_bad_responses(monkeypatch: pytest.MonkeyPatch, reply: bytes, expected: str) -> None:
    fake, _targets = _stub_with(monkeypatch, [_nonce_line(), reply])
    with pytest.raises(SystemExit, match=expected):
        stub.call(["status"], endpoint="127.0.0.1:7846")
    assert fake.sent == _request(["status"])
    assert fake.closed is True


@pytest.mark.no_pg
def test_stub_call_non_integer_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_with(monkeypatch, [_nonce_line(), b'{"exit_code": "0", "stdout": 1}'])
    assert stub.call(["status"], endpoint="127.0.0.1:7846") == 2


@pytest.mark.no_pg
def test_stub_call_without_a_token_connects_nowhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake, targets = _stub_with(monkeypatch, [])
    monkeypatch.delenv("AGENT_CLI_BRIDGE_TOKEN")
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    with pytest.raises(SystemExit, match="bridge token"):
        stub.call(["status"], endpoint="127.0.0.1:7846")
    assert targets == []


@pytest.mark.no_pg
def test_stub_call_names_a_bridge_that_sends_no_nonce(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, _targets = _stub_with(monkeypatch, [])

    def silent(_n: int) -> bytes:
        raise TimeoutError("timed out")

    monkeypatch.setattr(fake, "recv", silent)
    with pytest.raises(SystemExit, match=r"busy with other requests.*restart the agent daemon"):
        stub.call(["status"], endpoint="127.0.0.1:7846")
    assert fake.sent == b""
    assert fake.closed is True
    assert fake.timeouts == [stub.CHALLENGE_TIMEOUT]


@pytest.mark.no_pg
def test_stub_waits_less_for_the_nonce_than_an_old_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    # The client must give up on a missing nonce before a bridge from before the request proof closes the connection.
    reply = json.dumps({"exit_code": 0, "stdout": "", "stderr": ""}) + "\n"
    fake, _targets = _stub_with(monkeypatch, [_nonce_line(), reply.encode("utf-8")])
    assert stub.call(["status"], endpoint="127.0.0.1:7846") == 0
    assert fake.timeouts == [stub.CHALLENGE_TIMEOUT, stub.ANSWER_TIMEOUT]
    assert stub.CHALLENGE_TIMEOUT < 30


@pytest.mark.no_pg
def test_challenge_line_is_an_answer_for_a_client_without_the_proof(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A client from before the request proof sends only argv and prints the first line as its answer.
    line = (json.dumps(cli_bridge.challenge_line(NONCE)) + "\n").encode("utf-8")
    _stub_with(monkeypatch, [line])
    monkeypatch.setattr(stub, "_exchange", lambda _h, _p, _t, _a: json.loads(line))
    assert stub.call(["status"], endpoint="127.0.0.1:7846") == 2
    assert capsys.readouterr().err == cli_bridge.OUTDATED_CLIENT + "\n"
    assert cli_bridge.challenge_line(NONCE)["nonce"] == NONCE


@pytest.mark.no_pg
def test_stub_connect_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise ConnectionRefusedError("down")

    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setenv("AGENT_CLI_BRIDGE_TOKEN", TOKEN)
    with pytest.raises(SystemExit, match="invalid response"):
        stub.call(["status"], endpoint="127.0.0.1:7846")


@pytest.mark.no_pg
def test_stub_main(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def call(argv: list[str]) -> int:
        seen.append(argv)
        return 4

    monkeypatch.setattr(stub, "call", call)
    with pytest.raises(SystemExit) as exc:
        stub.main(["status"])
    assert exc.value.code == 4
    assert seen == [["status"]]


@pytest.mark.no_pg
def test_serve_rejects_non_loopback() -> None:
    with pytest.raises(StoreError, match=r"127\.0\.0\.1"):
        serve(host="0.0.0.0", port=7846, token=TOKEN)


@pytest.mark.no_pg
def test_serve_rejects_an_empty_token() -> None:
    with pytest.raises(StoreError, match="token is empty"):
        serve(port=7846, token="")


class _Stop(BaseException):
    pass


class _Conn:
    def __init__(
        self,
        data: bytes = b"",
        *,
        recv_error: bool = False,
        send_error_from: int | None = None,
        close_error: bool = False,
    ) -> None:
        self.data = data
        self.recv_error = recv_error
        self.send_error_from = send_error_from
        self.close_error = close_error
        self.sends = 0
        self.sent = b""
        self.timeout: float | None = None
        self.closed = False

    def settimeout(self, value: float) -> None:
        self.timeout = value

    def recv(self, _n: int) -> bytes:
        if self.recv_error:
            raise OSError("recv")
        piece, self.data = self.data, b""
        return piece

    def sendall(self, data: bytes) -> None:
        self.sends += 1
        if self.send_error_from is not None and self.sends > self.send_error_from:
            raise OSError("send")
        self.sent += data

    def close(self) -> None:
        self.closed = True
        if self.close_error:
            raise OSError("close")

    def lines(self) -> list[Any]:
        return [json.loads(line) for line in self.sent.splitlines()]


class _Listener:
    def __init__(self, events: list[Any]) -> None:
        self.events = list(events)
        self.family: int | None = None
        self.bound: Any = None
        self.backlog: int | None = None
        self.options: list[tuple[int, int, int]] = []

    def setsockopt(self, level: int, name: int, value: int) -> None:
        self.options.append((level, name, value))

    def bind(self, address: Any) -> None:
        self.bound = address

    def listen(self, backlog: int) -> None:
        self.backlog = backlog

    def accept(self) -> tuple[_Conn, Any]:
        if not self.events:
            raise _Stop
        event = self.events.pop(0)
        if isinstance(event, BaseException):
            raise event
        return event, ("127.0.0.1", 40000)


def _serve_fake(listener: _Listener, host: str, runner: Any) -> None:
    def opener(family: int, _kind: int) -> _Listener:
        listener.family = family
        return listener

    with pytest.raises(_Stop):
        serve(host=host, port=7846, token=TOKEN, runner=runner, bind=opener)  # type: ignore[arg-type]


@pytest.mark.no_pg
def test_serve_answers_each_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_cli.cli_bridge.agent_argv", lambda: ["agent"])
    monkeypatch.setattr("agent_cli.cli_bridge.secrets.token_hex", lambda _n: NONCE)
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        seen.append(list(argv))
        if "boom" in argv:
            raise RuntimeError("runner failed")
        return Completed(0, "ok", "")

    good = _Conn(_request(["task", "list"]))
    anonymous = _Conn(_request(["session", "list"], proof=None))
    stale = _Conn(_request(["session", "list"], nonce="0" * 64))
    broken = _Conn(recv_error=True, close_error=True)
    mute = _Conn(_request(["task", "list"]), send_error_from=0)
    failing = _Conn(_request(["check", "boom"]))
    failing_silent = _Conn(_request(["check", "boom"]), send_error_from=1)
    empty = _Conn(b"")
    oversized = _Conn(b"x" * (cli_bridge.MAX_REQUEST_BYTES + 1))
    connections = (good, anonymous, stale, broken, mute, failing, failing_silent, empty, oversized)
    listener = _Listener([OSError("accept"), *connections])
    _serve_fake(listener, "127.0.0.1", runner)

    assert listener.family == socket.AF_INET
    assert listener.bound == ("127.0.0.1", 7846)
    assert listener.backlog == 16
    assert listener.options == [(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)]
    challenge = {"nonce": NONCE, "exit_code": 2, "stdout": "", "stderr": cli_bridge.OUTDATED_CLIENT}
    assert good.lines() == [challenge, {"exit_code": 0, "stdout": "ok", "stderr": ""}]
    assert anonymous.lines()[1]["stderr"] == "cli-bridge: proof missing or wrong"
    assert stale.lines()[1]["stderr"] == "cli-bridge: proof missing or wrong"
    assert broken.lines() == [challenge]
    assert mute.sent == b""
    assert failing.lines()[1] == {"exit_code": 2, "stdout": "", "stderr": "cli-bridge: RuntimeError"}
    assert failing_silent.lines() == [challenge]
    assert empty.lines()[1]["stderr"] == "cli-bridge: invalid JSON"
    assert oversized.lines()[1]["stderr"] == "cli-bridge: invalid JSON"
    assert seen == [["agent", "task", "list"], ["agent", "check", "boom"], ["agent", "check", "boom"]]
    assert all(c.closed and c.timeout == 30 for c in connections)


@pytest.mark.no_pg
def test_serve_sends_a_new_nonce_on_each_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = _Conn(b""), _Conn(b"")
    _serve_fake(_Listener([first, second]), "127.0.0.1", lambda _a: Completed(0, "", ""))
    nonces = [first.lines()[0]["nonce"], second.lines()[0]["nonce"]]
    assert all(len(n) == 64 and int(n, 16) >= 0 for n in nonces)
    assert nonces[0] != nonces[1]


@pytest.mark.no_pg
def test_serve_binds_ipv6_loopback() -> None:
    listener = _Listener([])
    _serve_fake(listener, "::1", lambda _a: Completed(0, "", ""))
    assert listener.family == socket.AF_INET6
    assert listener.bound == ("::1", 7846)


class _StoppableSocket:
    """A real listening socket whose accept ends the serve loop once ``stop`` is set.

    ``listening`` is set once ``listen`` returned: only then does a connect reach the bridge, while the port is known
    already after ``bind``.
    """

    def __init__(self, family: int, kind: int) -> None:
        self.real = socket.socket(family, kind)
        self.stop = threading.Event()
        self.listening = threading.Event()

    def setsockopt(self, *args: Any) -> None:
        self.real.setsockopt(*args)

    def bind(self, address: Any) -> None:
        self.real.bind(address)

    def listen(self, backlog: int) -> None:
        self.real.listen(backlog)
        self.listening.set()

    def accept(self) -> tuple[socket.socket, Any]:
        if self.stop.is_set():
            raise _Stop
        conn, addr = self.real.accept()
        if self.stop.is_set():
            conn.close()
            self.real.close()
            raise _Stop
        return conn, addr


def _recv_line(conn: socket.socket) -> bytes:
    out = b""
    while not out.endswith(b"\n"):
        piece = conn.recv(65536)
        if not piece:
            break
        out += piece
    return out


def _raw(port: int, build: Callable[[str], bytes]) -> dict[str, Any]:
    """Connect to the bridge, read its nonce, send ``build(nonce)`` and return the decoded answer."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
        nonce = json.loads(_recv_line(conn))["nonce"]
        conn.sendall(build(nonce))
        answer: dict[str, Any] = json.loads(_recv_line(conn))
    return answer


def _capture_one_stub_request(argv: list[str]) -> bytes:
    """Run the stub against a plain listener that is not the bridge and return what the stub sent it."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    captured: list[bytes] = []

    def answer_once() -> None:
        conn, _addr = listener.accept()
        with conn:
            conn.sendall(_nonce_line("1" * 64))
            captured.append(_recv_line(conn))
            conn.sendall(b'{"exit_code": 0, "stdout": "", "stderr": ""}\n')

    thread = threading.Thread(target=answer_once, daemon=True)
    thread.start()
    try:
        assert stub.call(argv, endpoint=f"127.0.0.1:{port}") == 0
    finally:
        thread.join(timeout=10)
        listener.close()
    return captured[0]


@pytest.mark.no_pg
def test_bridge_over_loopback_runs_only_requests_with_the_owner_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    monkeypatch.delenv("AGENT_CLI_BRIDGE_TOKEN", raising=False)
    monkeypatch.setattr("agent_cli.cli_bridge.agent_argv", lambda: ["agent"])
    token = load_or_create_token(tmp_path)
    seen: list[list[str]] = []

    def runner(argv: list[str]) -> Completed:
        seen.append(list(argv))
        return Completed(0, "s1 human active\n", "")

    sockets: list[_StoppableSocket] = []

    def opener(family: int, kind: int) -> _StoppableSocket:
        sock = _StoppableSocket(family, kind)
        sockets.append(sock)
        return sock

    def run() -> None:
        try:
            serve(host="127.0.0.1", port=0, token=token, runner=runner, bind=opener)  # type: ignore[arg-type]
        except _Stop:
            return

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not sockets and time.monotonic() < deadline:
        time.sleep(0.01)
    assert sockets
    # Connect only once serve() is listening: the port exists after bind, a connect before listen is refused.
    assert sockets[0].listening.wait(timeout=max(0.0, deadline - time.monotonic()))
    port = sockets[0].real.getsockname()[1]
    assert port != 0
    refused = "cli-bridge: proof missing or wrong"
    try:
        unsigned = _raw(port, lambda _n: _request(["session", "list"], proof=None))
        assert unsigned == {"exit_code": 2, "stdout": "", "stderr": refused}
        plain = _raw(port, lambda _n: (json.dumps({"token": token, "argv": ["session", "list"]}) + "\n").encode())
        assert plain["stderr"] == refused
        other_key = _raw(port, lambda n: _request(["session", "list"], nonce=n))
        assert other_key["stderr"] == refused
        captured = _capture_one_stub_request(["session", "list"])
        assert token.encode("ascii") not in captured
        assert _raw(port, lambda _n: captured)["stderr"] == refused
        assert seen == []
        assert stub.call(["session", "list"], endpoint=f"127.0.0.1:{port}") == 0
        assert capsys.readouterr().out == "s1 human active\n"
        assert seen == [["agent", "session", "list"]]
    finally:
        sockets[0].stop.set()
        with contextlib.suppress(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=5).close()
        thread.join(timeout=10)
    assert not thread.is_alive()


@pytest.mark.no_pg
def test_cmd_cli_bridge_serves_with_the_owner_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr("agent_cli.cli_bridge.serve", lambda **kw: calls.append(kw))
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    monkeypatch.delenv("AGENT_CLI_BRIDGE_BIND", raising=False)
    agent_main.cmd_cli_bridge([])
    token = (tmp_path / "cli-bridge.token").read_text(encoding="ascii")
    monkeypatch.setenv("AGENT_CLI_BRIDGE_BIND", "::1")
    agent_main.cmd_cli_bridge(["--port", "9000"])
    assert calls == [
        {"host": "127.0.0.1", "port": 7846, "token": token},
        {"host": "::1", "port": 9000, "token": token},
    ]


@pytest.mark.no_pg
@pytest.mark.parametrize(
    ("args", "bind", "expected"),
    [
        (["--port"], None, "Usage"),
        (["--port", "x"], None, "Usage"),
        (["--host", "1"], None, "Usage"),
        ([], "", "set but empty"),
        ([], "0.0.0.0", "127.0.0.1 or ::1"),
    ],
)
def test_cmd_cli_bridge_refuses_bad_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], bind: str | None, expected: str
) -> None:
    monkeypatch.setattr("agent_cli.cli_bridge.serve", lambda **_kw: pytest.fail("serve must not run"))
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    if bind is None:
        monkeypatch.delenv("AGENT_CLI_BRIDGE_BIND", raising=False)
    else:
        monkeypatch.setenv("AGENT_CLI_BRIDGE_BIND", bind)
    with pytest.raises(SystemExit, match=expected):
        agent_main.cmd_cli_bridge(args)
    assert not (tmp_path / "cli-bridge.token").exists()


@pytest.mark.no_pg
def test_cmd_cli_bridge_stops_when_the_token_is_unusable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_cli.cli_bridge.serve", lambda **_kw: pytest.fail("serve must not run"))
    monkeypatch.delenv("AGENT_CLI_BRIDGE_BIND", raising=False)
    token_file = tmp_path / "cli-bridge.token"
    token_file.write_text(TOKEN, encoding="ascii")
    os.chmod(token_file, 0o640)
    monkeypatch.setenv("AGENT_HOME", str(tmp_path))
    with pytest.raises(SystemExit, match="grants group or other permissions"):
        agent_main.cmd_cli_bridge([])
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="ascii")
    monkeypatch.setenv("AGENT_HOME", str(blocker / "home"))
    with pytest.raises(SystemExit, match="agent: "):
        agent_main.cmd_cli_bridge([])
