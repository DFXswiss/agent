"""U-GST-sessions: the root tmux server and the pane launcher of ``tmux.py`` (05-runner.md section 7)."""

from __future__ import annotations

import json
import os
import re
import signal
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_guest import tmux
from tests.platform.guest.sessions.conftest import SESSION, TmuxRunner

NAME = f"s-{SESSION}"


@pytest.fixture
def runner() -> TmuxRunner:
    return TmuxRunner()


@pytest.fixture
def restore_sighup() -> Iterator[None]:
    previous = signal.getsignal(signal.SIGHUP)
    try:
        yield
    finally:
        signal.signal(signal.SIGHUP, previous)


def test_session_name_is_s_and_the_session_id() -> None:
    assert tmux.session_name(SESSION) == NAME
    for bad in ("x", SESSION.upper(), f"{SESSION}:0", f"{SESSION} "):
        with pytest.raises(tmux.TmuxError):
            tmux.session_name(bad)


def test_new_session_is_detached_160_by_48_in_its_own_scope(runner: TmuxRunner) -> None:
    client = tmux.Tmux(socket="/run/agent-guest/tmux.sock", run=runner)
    client.new_session(NAME, ["/usr/bin/python3", "-I", tmux.HELPER, "exec", "/run/agent-guest/launch/x.json"])
    first, second = runner.calls
    assert first == [
        "systemd-run",
        "--scope",
        "--quiet",
        "--collect",
        first[4],
        "--",
        "tmux",
        "-S",
        "/run/agent-guest/tmux.sock",
        "new-session",
        "-d",
        "-s",
        NAME,
        "-x",
        "160",
        "-y",
        "48",
        "--",
        "/usr/bin/python3",
        "-I",
        tmux.HELPER,
        "exec",
        "/run/agent-guest/launch/x.json",
    ]
    assert second == [
        "tmux", "-S", "/run/agent-guest/tmux.sock", "set-option", "-t", f"={NAME}:", "remain-on-exit", "off"
    ]  # fmt: skip
    assert re.fullmatch(rf"--unit=agent-tmux-{SESSION}-[0-9a-f]{{8}}", first[4])
    client.new_session(NAME, ["true"])
    assert runner.calls[2][4] != first[4], "a resumed session needs a new scope name"


def test_new_session_without_scope_and_failures(runner: TmuxRunner) -> None:
    client = tmux.Tmux(socket="/s", run=runner, scope=False, binary="/usr/bin/tmux")
    client.new_session(NAME, ["true"])
    assert runner.calls[0][:4] == ["/usr/bin/tmux", "-S", "/s", "new-session"]
    runner.codes["new-session"] = 1
    with pytest.raises(tmux.TmuxError, match="status 1"):
        client.new_session(NAME, ["true"])
    for name, command in (("bad", ["true"]), (NAME, [])):
        with pytest.raises(tmux.TmuxError):
            client.new_session(name, command)
    runner.codes = {"set-option": 1}
    client.new_session(NAME, ["true"])


def test_the_list_of_sessions(runner: TmuxRunner) -> None:
    client = tmux.Tmux(socket="/s", run=runner, scope=False)
    runner.stdout = f"{NAME}\ns-other\n"
    assert client.list_sessions() == frozenset({NAME, "s-other"})
    assert runner.calls[-1][3:] == ["list-sessions", "-F", "#{session_name}"]
    runner.codes = {"list-sessions": 1}  # no server: tmux answers with an error
    assert client.list_sessions() is None


def test_session_queries_and_keys(runner: TmuxRunner) -> None:
    client = tmux.Tmux(socket="/s", run=runner, scope=False)
    assert client.has_session(NAME)
    assert client.kill_session(NAME)
    runner.codes = {"has-session": 1, "kill-session": 1}
    assert not client.has_session(NAME)
    assert not client.kill_session(NAME)
    client.send_keys(NAME, "Escape")
    client.send_keys(NAME, "hello world", literal=True)
    runner.stdout = "pane text\n"
    assert client.capture(NAME) == "pane text\n"
    assert runner.calls[0][-2:] == ["-t", f"={NAME}"]
    assert runner.calls[4][3:] == ["send-keys", "-t", f"={NAME}:", "--", "Escape"]
    assert runner.calls[5][3:] == ["send-keys", "-t", f"={NAME}:", "-l", "--", "hello world"]
    assert runner.calls[6][3:] == ["capture-pane", "-p", "-t", f"={NAME}:"]
    runner.codes = {"send-keys": 1}
    with pytest.raises(tmux.TmuxError):
        client.send_keys(NAME, "Enter")


def test_launch_file_is_private_and_status_round_trips(tmp_path: Path) -> None:
    launch = tmp_path / "launch" / "x.json"
    tmux.write_launch(str(launch), ["systemd-run", "--pty"], "/run/x.status", {"TOKEN": "t"})
    assert json.loads(launch.read_text()) == {
        "argv": ["systemd-run", "--pty"],
        "status": "/run/x.status",
        "env": {"TOKEN": "t"},
    }
    assert stat.S_IMODE(launch.stat().st_mode) == 0o600
    assert stat.S_IMODE(launch.parent.stat().st_mode) == 0o700
    status = tmp_path / "x.status"
    assert tmux.read_status(str(status)) is None
    for text, expected in (("0\n", 0), ("126\n", 126), ("-15\n", -15), ("garbage", None), ("12345", None)):
        status.write_text(text)
        assert tmux.read_status(str(status)) == expected
    status.write_bytes(b"\xff")
    assert tmux.read_status(str(status)) is None


def test_failed_launch_write_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(source: str, target: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(OSError, match="disk full"):
        tmux.write_launch(str(tmp_path / "l" / "x.json"), ["a"], "/s")
    assert os.listdir(tmp_path / "l") == []


def test_exec_runs_the_command_and_records_its_status(tmp_path: Path, restore_sighup: None) -> None:
    launch, status = tmp_path / "x.json", tmp_path / "x.status"
    tmux.write_launch(str(launch), ["claude", "--", "a prompt"], str(status), {"PLATFORM_SESSION_TOKEN": "t"})
    seen: list[list[str]] = []

    def call(command: list[str], env: dict[str, str]) -> int:
        seen.append(command)
        assert env == {**os.environ, "PLATFORM_SESSION_TOKEN": "t"}
        assert signal.getsignal(signal.SIGHUP) is tmux._hangup
        return 126

    assert tmux.main(["exec", str(launch)], call=call) == 126
    assert seen == [["claude", "--", "a prompt"]]
    assert not launch.exists()
    assert status.read_text() == "126\n"
    tmux._hangup(signal.SIGHUP, None)


@pytest.mark.parametrize(
    "content",
    [
        None,
        "not json",
        "[]",
        json.dumps({"argv": []}),
        json.dumps({"argv": [], "status": "/s", "env": {}}),
        json.dumps({"argv": ["a", 1], "status": "/s", "env": {}}),
        json.dumps({"argv": ["a"], "status": "relative", "env": {}}),
        json.dumps({"argv": ["a"], "status": 5, "env": {}}),
        json.dumps({"argv": ["a"], "status": "/s"}),
        json.dumps({"argv": ["a"], "status": "/s", "env": []}),
        json.dumps({"argv": ["a"], "status": "/s", "env": {"A": 1}}),
    ],
)
def test_exec_refuses_unusable_launch_files(tmp_path: Path, content: str | None, restore_sighup: None) -> None:
    launch = tmp_path / "x.json"
    if content is not None:
        launch.write_text(content)

    def call(command: list[str], env: dict[str, str]) -> int:
        raise AssertionError("must not run")

    assert tmux.main(["exec", str(launch)], call=call) == tmux.EXIT_UNREADABLE


def test_exec_usage(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert tmux.main(["run", "x"]) == 2
    monkeypatch.setattr(sys, "argv", ["tmux.py"])
    assert tmux.main() == 2
    assert "usage" in capsys.readouterr().err


def test_exec_as_a_script_with_isolated_python(tmp_path: Path) -> None:
    """The pane runs ``python3 -I tmux.py exec <file>``: no package on the path, only the standard library."""
    launch, status = tmp_path / "x.json", tmp_path / "x.status"
    tmux.write_launch(str(launch), ["/bin/sh", "-c", 'exit "$CODE"'], str(status), {"CODE": "7"})
    result = subprocess.run(
        ["/usr/bin/env", "python3", "-I", tmux.HELPER, "exec", str(launch)], capture_output=True, check=False
    )
    assert result.returncode == 7
    assert status.read_text() == "7\n"


def test_the_default_call_passes_the_environment() -> None:
    assert tmux._call(["/bin/sh", "-c", 'exit "$CODE"'], {"CODE": "3"}) == 3


def test_wait_for_blocks_on_its_channel_without_a_time_limit(runner: TmuxRunner) -> None:
    client = tmux.Tmux(socket="/run/t.sock", run=runner)
    assert client.wait_for("attend-x") is True
    assert runner.calls == [["tmux", "-S", "/run/t.sock", "wait-for", "attend-x"]]
    runner.codes["wait-for"] = 1
    assert client.wait_for("attend-x") is False


@dataclass
class Viewed:
    """A tmux server for ``attend``: how many clients the pane has at each look, and whether a wait ends."""

    looks: list[str]
    waits: bool = True
    calls: list[tuple[str, ...]] = field(default_factory=list)

    def command(self, *args: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        shown = self.looks.pop(0) if args[0] == "display-message" else ""
        return subprocess.CompletedProcess(list(args), 1 if shown == "gone" else 0, f"{shown}\n", "")

    def wait_for(self, channel: str) -> bool:
        self.calls.append(("wait-for", channel))
        return self.waits


def test_attached_sets_its_hook_before_it_looks() -> None:
    seen = Viewed(["1"])
    assert tmux.attached(NAME, seen) is True  # type: ignore[arg-type]
    assert [call[0] for call in seen.calls] == ["set-hook", "display-message"]
    assert seen.calls[0][-1] == f"wait-for -S attend-{NAME}"
    for looks in (["0"], [""], ["gone"]):
        waiting = Viewed(list(looks), waits=False)
        assert tmux.attached(NAME, waiting) is False  # type: ignore[arg-type]
        assert waiting.calls[-1] == ("wait-for", f"attend-{NAME}")


def test_a_kept_signal_of_a_client_that_went_counts_as_nobody() -> None:
    """tmux keeps a signal nobody waited for: the first wait ends at once, and the pane is looked at again."""
    seen = Viewed(["0", "gone", "0", "1"])
    assert tmux.attached(NAME, seen) is True  # type: ignore[arg-type]
    looked = ["display-message", "wait-for"] * 3
    assert [call[0] for call in seen.calls] == ["set-hook", *looked, "display-message"]


def test_attend_runs_the_client_only_for_a_person_and_again_after_a_failure(
    tmp_path: Path, restore_sighup: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """The client starts with the first attach, waits for the launch file of a session that is still starting, starts
    again after an error, and ends the pane with its status when the person left it."""
    launch, status = tmp_path / "x.json", tmp_path / "x.status"
    slept: list[float] = []
    codes = [3, 0]

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        if seconds == tmux.ATTEND_SECONDS and len(slept) == 2:
            tmux.write_launch(str(launch), ["client"], str(status), env={"A": "1"})

    def call(command: list[str], env: dict[str, str]) -> int:
        assert (command, env["A"]) == (["client"], "1")
        return codes.pop(0)

    seen = Viewed(["1", "1"])
    assert tmux.attend(NAME, str(launch), server=seen, call=call, sleep=sleep) == 0  # type: ignore[arg-type]
    assert slept == [tmux.ATTEND_SECONDS, tmux.ATTEND_SECONDS, tmux.RESTART_SECONDS]
    assert (codes, tmux.read_status(str(status)), launch.exists()) == ([], 0, True)
    failed = "The terminal ended with an error and starts again in 2 s. The session goes on.\r\n"
    assert capsys.readouterr().out == f"The session is starting.\r\n{failed}"


def test_a_client_that_fails_again_and_again_starts_after_a_growing_pause(
    tmp_path: Path, restore_sighup: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """The person reads when it starts again; a client that ran for a while begins with the shortest pause."""
    launch, status = tmp_path / "x.json", tmp_path / "x.status"
    tmux.write_launch(str(launch), ["client"], str(status))
    now = [0.0]
    ran = [1.0] * 6 + [tmux.STEADY_SECONDS, 1.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    def call(_command: list[str], _env: dict[str, str]) -> int:
        now[0] += ran.pop(0)
        return 1 if ran else 0

    seen: Any = Viewed(["1"] * 8)
    found = tmux.attend(NAME, str(launch), server=seen, call=call, sleep=sleep, clock=lambda: now[0])
    assert (found, tmux.read_status(str(status))) == (0, 0)
    pauses = [2, 4, 8, 16, 32, 32, 2]
    told = [int(line.split(" in ")[1].split(" s.")[0]) for line in capsys.readouterr().out.splitlines()]
    assert told == pauses
    assert now[0] == sum(pauses) + 7 + tmux.STEADY_SECONDS


@pytest.mark.parametrize("when", ["unattached", "waiting", "running", "failed", "unreadable"])
def test_attend_ends_without_a_status_when_the_pane_went(tmp_path: Path, restore_sighup: None, when: str) -> None:
    launch, status, hangup = tmp_path / "x.json", tmp_path / "x.status", tmux._Hangup()

    def sleep(_seconds: float) -> None:
        hangup(signal.SIGHUP, None)

    def call(_command: list[str], _env: dict[str, str]) -> int:
        if when == "failed":
            return 1  # the pane goes in the pause before the next start
        hangup(signal.SIGHUP, None)
        return 0

    if when in ("running", "failed"):
        tmux.write_launch(str(launch), ["client"], str(status))
    if when == "unreadable":
        launch.write_text("[]", encoding="utf-8")
    seen = Viewed(["0" if when == "unattached" else "1"], waits=False)
    found = tmux.attend(NAME, str(launch), server=seen, call=call, sleep=sleep, hangup=hangup)  # type: ignore[arg-type]
    assert (found, status.exists()) == (tmux.EXIT_UNREADABLE, False)


def test_attend_is_an_entry_point_for_a_session_pane_only(
    tmp_path: Path, restore_sighup: None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launch, status = tmp_path / "x.json", tmp_path / "x.status"
    tmux.write_launch(str(launch), ["client"], str(status))
    monkeypatch.setattr(tmux, "attached", lambda name, _server: name == NAME)
    assert tmux.main(["attend", NAME, str(launch)], call=lambda _command, _env: 0) == 0
    assert tmux.main(["attend", "other", str(launch)]) == 2
    assert capsys.readouterr().err.startswith("usage: tmux.py exec")
