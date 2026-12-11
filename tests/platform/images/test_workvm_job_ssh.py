"""ADR-904 decision 9 (stage S1d): the relay of a job's SSH agent socket in the job helper (`workvm-job agent`, helper
version 7).

`start` names `ssh_agent` in the job's spec and the supervisor gives the command `SSH_AUTH_SOCK`; `agent ID` creates the
socket (0600 in a 0700 directory of a tmpfs), answers `(0, "ready")`, relays each whole agent message of a client to
the runner as one frame and each frame of the runner to its client, and ends - removing the directory - when the job
ends, when it never starts, when the runner ends its stream or sends a frame outside the protocol. The helper is
imported from its path (no systemd, no VM); the clients are real Unix sockets, the runner's stream a pipe."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import stat
import struct
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_runner.workvm import jobs

from .test_workvm_job_vault import HELPER, job, start, systemd

__all__ = ["job"]
JOB = "j-00000000f001"


@pytest.fixture
def short(monkeypatch: pytest.MonkeyPatch, job: Any) -> Iterator[Path]:
    """`SSH_ROOT` below a short temporary directory (a Unix socket's path has at most 107 bytes)."""
    base = Path(tempfile.mkdtemp(prefix="wj", dir="/tmp"))
    monkeypatch.setattr(job, "SSH_ROOT", str(base / "ssh"))
    yield base
    shutil.rmtree(base, ignore_errors=True)


def frame(channel: int, payload: bytes) -> bytes:
    return struct.pack(">II", channel, len(payload)) + payload


def message(payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + payload


class Sink(io.BytesIO):
    """The relay's stdout as the runner reads it, safe to read while the relay writes."""

    def __init__(self) -> None:
        super().__init__()
        self.lock = threading.Lock()

    def write(self, data: Any) -> int:
        with self.lock:
            return super().write(data)

    def frames(self) -> list[tuple[int, bytes]]:
        with self.lock:
            data = self.getvalue()
        found, at = [], 0
        while at + 8 <= len(data):
            channel, size = struct.unpack(">II", data[at : at + 8])
            found.append((channel, data[at + 8 : at + 8 + size]))
            at += 8 + size
        return found


def wait_for(check: Any, timeout: float = 5.0) -> None:
    ends = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < ends, "timed out"
        time.sleep(0.01)


class Running:
    """`cmd_agent` in a thread: its stdin a pipe the test writes the runner's frames into, its stdout a `Sink`."""

    def __init__(self, job: Any, monkeypatch: pytest.MonkeyPatch, job_id: str = JOB) -> None:
        reader, self.writer = os.pipe()
        self.source = os.fdopen(reader, "rb", buffering=0)
        self.sink = Sink()
        monkeypatch.setattr(job.sys, "stdin", type("Stdin", (), {"buffer": self.source})())
        monkeypatch.setattr(job.sys, "stdout", type("Stdout", (), {"buffer": self.sink})())
        monkeypatch.setattr(job, "AGENT_POLL", 0.02)
        self.error: BaseException | None = None
        self.thread = threading.Thread(target=self._run, args=(job, job_id), daemon=True)
        self.thread.start()
        wait_for(lambda: (0, b"ready") in self.sink.frames())
        self.socket = Path(job.agent_socket(job_id))

    def _run(self, job: Any, job_id: str) -> None:
        try:
            job.cmd_agent(job_id)
        except BaseException as error:  # reported by the test
            self.error = error

    def send(self, data: bytes) -> None:
        os.write(self.writer, data)

    def close(self) -> None:
        os.close(self.writer)

    def joined(self) -> None:
        self.thread.join(5.0)
        assert not self.thread.is_alive()
        assert self.error is None
        self.source.close()


def client(path: Path) -> socket.socket:
    found = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    found.connect(str(path))
    found.settimeout(5.0)
    return found


def mark_final(job: Any, job_id: str = JOB) -> None:
    directory = Path(job.ROOT) / job_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "state.json").write_text(json.dumps({"state": "exited", "exit_code": 0}))


def test_the_relay_carries_whole_messages_both_ways_and_ends_with_the_job(
    job: Any, short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (Path(job.ROOT) / JOB).mkdir(parents=True)  # the job started and runs
    (Path(job.ROOT) / JOB / "spec.json").write_text(json.dumps({"created_at": job.now_ms()}))
    monkeypatch.setattr(job, "unit_active", lambda _name: True)
    relay = Running(job, monkeypatch)
    directory = relay.socket.parent
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(relay.socket.stat().st_mode) == 0o600
    first, second = client(relay.socket), client(relay.socket)
    # a message in two pieces reaches the runner whole, two in one piece as two frames
    first.sendall(message(b"\x0b")[:3])
    time.sleep(0.05)
    first.sendall(message(b"\x0b")[3:] + message(b"\x0dabc"))
    second.sendall(message(b"\x0b"))
    wait_for(lambda: len(relay.sink.frames()) == 4)
    assert sorted(relay.sink.frames()[1:]) == [(1, b"\x0b"), (1, b"\x0dabc"), (2, b"\x0b")]
    # the runner's answers reach their clients as agent messages; one in two pieces as well
    answer = frame(1, b"\x0c\x00\x00\x00\x00")
    relay.send(answer[:5])
    time.sleep(0.05)
    relay.send(answer[5:] + frame(2, b"\x05") + frame(9, b"\x05"))  # channel 9 is gone: dropped
    assert first.recv(64) == message(b"\x0c\x00\x00\x00\x00")
    assert second.recv(64) == message(b"\x05")
    # the runner closes a client; a client that ends is told to the runner
    relay.send(frame(2, b""))
    assert second.recv(64) == b""
    first.close()
    wait_for(lambda: (1, b"") in relay.sink.frames())
    # a client beyond the bound or with an empty message is ended and told
    third = client(relay.socket)
    third.sendall(struct.pack(">I", job.AGENT_MAX + 1))
    wait_for(lambda: (3, b"") in relay.sink.frames())
    assert third.recv(64) == b""
    fourth = client(relay.socket)
    fourth.sendall(struct.pack(">I", 0))
    wait_for(lambda: (4, b"") in relay.sink.frames())
    fifth = client(relay.socket)
    # the job ends: the relay ends, its clients and its directory go
    mark_final(job)
    relay.joined()
    assert fifth.recv(64) == b""
    assert not directory.exists()


def test_the_clients_open_at_once_are_bounded(job: Any, short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #921: beyond `AGENT_CLIENTS` open clients a further one is closed at once and gets no channel."""
    monkeypatch.setattr(job, "AGENT_CLIENTS", 2)
    relay = Running(job, monkeypatch)
    first, second = client(relay.socket), client(relay.socket)
    first.sendall(message(b"\x0b"))
    second.sendall(message(b"\x0b"))
    wait_for(lambda: len(relay.sink.frames()) == 3)
    third = client(relay.socket)
    assert third.recv(64) == b""  # closed at once
    second.close()
    wait_for(lambda: (2, b"") in relay.sink.frames())
    fourth = client(relay.socket)  # one ended: a new one is taken again
    fourth.sendall(message(b"\x0b"))
    wait_for(lambda: (3, b"\x0b") in relay.sink.frames())
    relay.close()
    relay.joined()


def test_the_relay_ends_with_the_runners_stream(job: Any, short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = Running(job, monkeypatch)
    relay.close()
    relay.joined()
    assert not relay.socket.parent.exists()


@pytest.mark.parametrize(
    "broken", [frame(0, b"x"), struct.pack(">II", 1, 256 * 1024 + 1)], ids=["channel-0", "too-large"]
)
def test_a_frame_outside_the_protocol_ends_the_relay(
    job: Any, short: Path, monkeypatch: pytest.MonkeyPatch, broken: bytes
) -> None:
    relay = Running(job, monkeypatch)
    relay.send(broken)
    relay.joined()
    relay.close()
    assert not relay.socket.parent.exists()


def test_a_job_that_never_starts_ends_the_relay(job: Any, short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job, "START_GRACE_MS", 50)
    relay = Running(job, monkeypatch)
    relay.joined()
    relay.close()
    assert not relay.socket.parent.exists()


def test_a_client_whose_runner_answer_cannot_be_written_is_ended(
    job: Any, short: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = Running(job, monkeypatch)
    gone = client(relay.socket)
    gone.sendall(message(b"\x0b"))
    wait_for(lambda: (1, b"\x0b") in relay.sink.frames())
    original = socket.socket.sendall

    def refused(self: socket.socket, data: Any, *args: Any) -> None:
        if self.family == socket.AF_UNIX and data.startswith(b"\x00\x00\x00\x01"):
            raise BrokenPipeError
        original(self, data, *args)

    monkeypatch.setattr(job.socket.socket, "sendall", refused)
    relay.send(frame(1, b"\x05"))
    wait_for(lambda: (1, b"") in relay.sink.frames())
    relay.close()
    relay.joined()


def test_a_runner_that_cannot_read_ends_the_relay(job: Any, short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = Running(job, monkeypatch)

    def gone(_data: Any) -> int:  # the runner's end of the stream is gone
        raise BrokenPipeError

    monkeypatch.setattr(relay.sink, "write", gone)
    lost = client(relay.socket)
    lost.sendall(message(b"\x0b"))
    relay.joined()
    relay.close()
    assert not relay.socket.parent.exists()


def test_a_client_that_fails_to_read_is_ended(job: Any, short: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    relay = Running(job, monkeypatch)
    original = socket.socket.recv

    def broken(self: socket.socket, size: int, *args: Any) -> bytes:
        if self.family == socket.AF_UNIX:
            raise ConnectionResetError
        return original(self, size, *args)

    monkeypatch.setattr(job.socket.socket, "recv", broken)
    failing = client(relay.socket)
    failing.sendall(b"\x00")
    wait_for(lambda: (1, b"") in relay.sink.frames())
    relay.close()
    relay.joined()


class Batch:
    """A `Relay` with one client on channel 1 whose `run` sees exactly one `select` with the runner's and the client's
    events in a chosen order, then the job ends (Review 2 of #921: events of one `select` are handled in order)."""

    def __init__(self, job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        reader, self.writer = os.pipe()
        self.source = os.fdopen(reader, "rb", buffering=0)
        self.sink = Sink()
        self.relay = job.Relay(JOB, self.source, self.sink)
        self.inside, self.outside = socket.socketpair()
        self.relay.clients[1] = self.inside
        self.relay.channels[self.inside] = 1
        self.relay.pending[1] = b""
        self.relay.next_channel = 2
        self.relay.selector.register(self.inside, job.selectors.EVENT_READ, "client")
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        rounds = iter([False, True])
        monkeypatch.setattr(job, "job_over", lambda _job_id, _begun: next(rounds))
        self.job = job

    def run(self, runner_first: bool) -> None:
        def select(_timeout: float) -> list[tuple[Any, int]]:
            keys = [self.relay.selector.get_key(self.source), self.relay.selector.get_key(self.inside)]
            return [(key, self.job.selectors.EVENT_READ) for key in (keys if runner_first else keys[::-1])]

        self.relay.selector.select = select
        self.relay.run(self.listener)  # no KeyError: the relay ends with the job, not with an exception

    def frames(self) -> list[tuple[int, bytes]]:
        return [entry for entry in self.sink.frames() if entry[0] != 0]

    def end(self) -> None:
        self.relay.end()
        for item in (self.outside, self.listener, self.source):
            item.close()
        os.close(self.writer)


@pytest.mark.parametrize("runner_first", [True, False], ids=["runner-first", "client-first"])
@pytest.mark.parametrize(
    ("answer", "client_sends"),
    [(b"", False), (b"", True), (b"\x05", False), (b"\x05", True)],
    ids=["close-frame+client-ends", "close-frame+client-sends", "answer+client-ends", "answer+client-sends"],
)
def test_a_runner_frame_and_a_client_event_in_one_select_never_end_the_relay(
    job: Any, monkeypatch: pytest.MonkeyPatch, runner_first: bool, answer: bytes, client_sends: bool
) -> None:
    """Review 2 of #921: the runner's part of a `select` may close a client (an empty frame, a send that fails because
    the client went) before its own event of the same `select` is handled, and a client may end before the runner's
    frame for it is read; the relay skips what is gone and goes on - it never dies with a `KeyError` and leaves the job
    a dead `SSH_AUTH_SOCK`."""
    batch = Batch(job, monkeypatch)
    os.write(batch.writer, frame(1, answer))
    if client_sends:
        batch.outside.sendall(message(b"\x0b"))
        if answer:  # the client went right after sending: the runner's answer cannot be written to it
            original = socket.socket.sendall

            def gone(self: socket.socket, data: Any, *args: Any) -> None:
                if self is batch.inside:
                    raise BrokenPipeError
                original(self, data, *args)

            monkeypatch.setattr(job.socket.socket, "sendall", gone)
    else:
        batch.outside.close()
    batch.run(runner_first)
    frames = batch.frames()
    assert 1 not in batch.relay.clients
    assert batch.inside not in batch.relay.channels
    if runner_first:
        # the runner's frame came first: a close frame closes the client untold, a failed answer closes it told;
        # the client's own event of the same select is skipped (no message of it reaches the runner)
        assert frames == ([] if not answer else [(1, b"")])
    elif client_sends:
        # the client's message came first and reached the runner; the runner's frame then closed it
        assert frames[0] == (1, b"\x0b")
        assert frames[1:] == ([] if not answer else [(1, b"")])
    else:
        # the client ended first and was told; the runner's frame for the gone channel is dropped
        assert frames == [(1, b"")]
    batch.end()


def test_the_pieces_of_a_message_and_of_a_frame_wait_for_the_rest(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A client's message whose length is read but whose body is not complete waits for the rest, and so does a
    runner frame whose header is read but whose payload is not; closing a channel that is gone does nothing."""
    batch = Batch(job, monkeypatch)
    relay = batch.relay
    whole = message(b"\x0dabcdef")
    batch.outside.sendall(whole[:6])  # length and two bytes of the body
    relay.from_client(batch.inside)
    assert (batch.frames(), relay.pending[1]) == ([], whole[:6])
    batch.outside.sendall(whole[6:])
    relay.from_client(batch.inside)
    assert batch.frames() == [(1, b"\x0dabcdef")]
    answer = frame(1, b"\x0c\x00\x00\x00\x00")
    os.write(batch.writer, answer[:10])  # the frame's header and two bytes of its payload
    assert relay.from_runner() is True
    assert relay.inbound == answer[:10]
    os.write(batch.writer, answer[10:])
    assert relay.from_runner() is True
    assert batch.outside.recv(64) == message(b"\x0c\x00\x00\x00\x00")
    relay.close(7, tell=True)  # no such channel: nothing happens, nothing is told
    assert batch.frames() == [(1, b"\x0dabcdef")]
    batch.end()


def test_start_names_the_agent_and_the_command_gets_its_socket(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    systemd(monkeypatch, job)
    spec = {"command": 'echo "sock=$SSH_AUTH_SOCK"', "env": {}, "ssh_agent": True}
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps(spec)))
    job.cmd_start(JOB, "/", "0")
    capsys.readouterr()
    directory = Path(job.ROOT) / JOB
    assert json.loads((directory / "spec.json").read_text())["ssh_agent"] is True
    job.cmd_run(JOB)
    assert (directory / "output").read_text() == f"sock={job.SSH_ROOT}/{JOB}/agent.sock\n"
    # without it the command gets no socket; another value than true or false is refused
    plain = start(job, monkeypatch, "j-00000000f002", 'echo "sock=${SSH_AUTH_SOCK-none}"', [])
    capsys.readouterr()
    assert "ssh_agent" not in json.loads((plain / "spec.json").read_text())
    job.cmd_run("j-00000000f002")
    assert (plain / "output").read_text() == "sock=none\n"
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps({"command": "true", "ssh_agent": "yes"})))
    with pytest.raises(SystemExit):
        job.cmd_start("j-00000000f003", "/", "0")


def test_the_relay_takes_only_a_job_id(job: Any) -> None:
    with pytest.raises(SystemExit):
        job.agent_dir("../x")
    with pytest.raises(SystemExit):
        job.main(["agent"])


def test_the_helper_relays_from_version_7_on(job: Any) -> None:
    assert job.HELPER_VERSION >= jobs.SSH_HELPER == 7
    assert job.AGENT_MAX == 256 * 1024
    assert HELPER.name == "workvm-job"
