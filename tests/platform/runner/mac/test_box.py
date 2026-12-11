"""The runner's access to a box (17-dedicated-mac.md section 4): the SSH argv, the bounded shell, the untrusted
answers of `agent-mac` and `ssh-keyscan`, the host-key pin, the erase command interface and the screen adapter."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_runner.mac import box as box_module
from agent_runner.mac.box import (
    FINGERPRINT_RE,
    BoxShell,
    MacError,
    Probe,
    SshControl,
    fingerprint,
    parse_host_key,
    parse_probe,
    run_command,
    ssh_argv,
)
from agent_runner.mac.records import Box
from agent_runner.mac.screen import MacScreen
from agent_runner.vnc.screen import ScreenError
from agent_runner.workvm.jobs import ShellResult

KEY = "ssh-ed25519 " + "A" * 68
NOW = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)


def a_box(port: int = 22) -> Box:
    return Box(
        id="mb-0000000a",
        name="mini-01",
        host="192.0.2.2",
        ssh_port=port,
        serial="C02ABCDEF",
        model="Mac mini (M6)",
        chip="Apple M6",
        cpus=10,
        memory_gib=32,
        disk_gib=1024,
        erase_method="mdm",
        state="free",
        state_since=NOW,
        host_key=None,
        generation=None,
        problem=None,
        added_at=NOW,
    )


def test_ssh_argv_is_strict_and_quotes_the_command(tmp_path: Path) -> None:
    argv = ssh_argv(a_box(2222), tmp_path / "key", tmp_path / "known", ["sudo", "-n", "x", "a b"])
    assert argv[:5] == ["ssh", "-i", str(tmp_path / "key"), "-p", "2222"]
    for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "ForwardAgent=no", "IdentitiesOnly=yes"):
        assert option in argv
    assert argv[-3:] == ["agentctl@192.0.2.2", "--", "sudo -n x 'a b'"]


class FakeStream:
    def __init__(self, data: bytes) -> None:
        self.data = data

    async def read(self, size: int) -> bytes:
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk


class FakeStdin:
    def __init__(self, broken: bool = False) -> None:
        self.written = bytearray()
        self.closed = False
        self.broken = broken

    def write(self, data: bytes) -> None:
        if self.broken:
            raise BrokenPipeError
        self.written += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class FakeProcess:
    def __init__(self, output: bytes, code: int = 0, *, hang: bool = False, broken: bool = False) -> None:
        self.stdout = FakeStream(output)
        self.stdin = FakeStdin(broken)
        self.code = code
        self.hang = hang
        self.killed = False

    async def wait(self) -> int:
        if self.hang and not self.killed:
            await asyncio.sleep(10)
        return self.code

    def kill(self) -> None:
        self.killed = True


def shell_with(process: FakeProcess, seen: list[Sequence[str]]) -> BoxShell:
    async def spawn(argv: Sequence[str]) -> Any:
        seen.append(argv)
        return process

    return BoxShell(a_box(), Path("/k"), Path("/h"), spawn)


def test_box_shell_reads_bounded_output_and_feeds_stdin(tmp_path: Path) -> None:
    seen: list[Sequence[str]] = []
    process = FakeProcess(b"hello")
    result = asyncio.run(shell_with(process, seen)(["echo"], stdin=b"in", timeout=5, limit=100))
    assert result == ShellResult(0, b"hello", False)
    assert bytes(process.stdin.written) == b"in"
    assert process.stdin.closed
    assert seen[0][-1] == "echo"
    source = tmp_path / "push.tar"
    source.write_bytes(b"x" * 70000)
    out = tmp_path / "out"
    process = FakeProcess(b"packed")
    result = asyncio.run(shell_with(process, seen)(["pack"], stdin=source, timeout=5, limit=100, out=out))
    assert (result.stdout, out.read_bytes(), len(process.stdin.written)) == (b"", b"packed", 70000)
    with (tmp_path / "own").open("w+b") as handle:  # a file the caller opened is written through and stays open
        process = FakeProcess(b"through")
        assert (
            asyncio.run(shell_with(process, seen)(["cat"], stdin=None, timeout=5, limit=100, out=handle)).stdout == b""
        )
        assert not handle.closed
        handle.seek(0)
        assert handle.read() == b"through"
    process = FakeProcess(b"x" * 200)
    assert asyncio.run(shell_with(process, seen)(["big"], stdin=None, timeout=5, limit=100)).truncated
    assert process.killed
    broken = FakeProcess(b"", broken=True)
    assert asyncio.run(shell_with(broken, seen)(["x"], stdin=b"in", timeout=5, limit=10)).returncode == 0


def test_box_shell_times_out() -> None:
    process = FakeProcess(b"", hang=True)
    result = asyncio.run(shell_with(process, [])(["sleep"], stdin=None, timeout=0.05, limit=10))
    assert (result.returncode, process.killed) == (box_module.EXIT_TIMEOUT, True)


def answer(value: object, code: int = 0, truncated: bool = False) -> ShellResult:
    return ShellResult(code, json.dumps(value).encode(), truncated)


PROBE = {
    "generation": "0000aaaa-0000-0000-0000-000000000001",
    "accounts": ["agentctl"],
    "workspace": False,
    "helper": True,
    "screen_local": True,
}


def test_parse_probe_accepts_only_the_closed_shape() -> None:
    generation = PROBE["generation"]
    assert isinstance(generation, str)
    assert parse_probe(answer(PROBE)) == Probe(generation, ("agentctl",), False, True, True)
    assert parse_probe(answer({**PROBE, "screen_local": False})).screen_local is False
    bad = [
        answer(PROBE, code=1),
        answer(PROBE, truncated=True),
        ShellResult(0, b"\xff", False),
        ShellResult(0, b"not json", False),
        answer([]),
        answer({**PROBE, "extra": 1}),
        answer({**PROBE, "generation": "../x"}),
        answer({**PROBE, "accounts": "agentctl"}),
        answer({**PROBE, "accounts": ["Bad Name"]}),
        answer({**PROBE, "accounts": ["a"] * 65}),
        answer({**PROBE, "workspace": "no"}),
        answer({**PROBE, "helper": 1}),
        answer({**PROBE, "screen_local": "yes"}),
        answer({key: value for key, value in PROBE.items() if key != "screen_local"}),  # a helper without the check
    ]
    for result in bad:
        with pytest.raises(MacError):
            parse_probe(result)


def test_parse_host_key() -> None:
    assert parse_host_key(f"# comment\n192.0.2.2 {KEY}\n\n") == KEY
    for text in ("", f"h {KEY}\nh ssh-ed25519 {'B' * 68}\n", "h ssh-rsa AAAA\n"):
        with pytest.raises(MacError):
            parse_host_key(text)


def test_fingerprint_is_the_one_ssh_keygen_prints() -> None:
    # `ssh-keygen -lf` of a generated key: `256 SHA256:K96QeI2JgYUYK8WsxDwt9FKq99a4q1E/OIAjp+kG6dA x (ED25519)`
    key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAc0RznY5Gmxqc3NTrZsEhWQE89CsUz3KRJ/uqe5p8qV"
    assert parse_host_key(f"192.0.2.2 {key}\n") == key
    assert fingerprint(key) == "SHA256:K96QeI2JgYUYK8WsxDwt9FKq99a4q1E/OIAjp+kG6dA"
    assert FINGERPRINT_RE.fullmatch(fingerprint(KEY)) is not None


def test_ssh_control_pins_probes_and_adds_accounts(tmp_path: Path) -> None:
    runs: list[Sequence[str]] = []
    spawned: list[Sequence[str]] = []
    answers = [json.dumps(PROBE).encode(), b'{"ok": true}', b'{"ok": false}']

    async def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
        runs.append(argv)
        return (0, f"192.0.2.2 {KEY}\n") if len(runs) == 1 else (1, "")

    async def spawn(argv: Sequence[str]) -> Any:
        spawned.append(argv)
        return FakeProcess(answers.pop(0))

    control = SshControl(tmp_path, run, spawn)

    async def body() -> None:
        assert await control.host_key(a_box()) == KEY
        with pytest.raises(MacError):
            await control.host_key(a_box())
        assert (await control.probe(a_box(), KEY)).helper is True
        await control.add_account(a_box(), "agent-0000000a")
        with pytest.raises(MacError):
            await control.add_account(a_box(), "agent-0000000b")
        with pytest.raises(ValueError, match="bad name"):
            await control.add_account(a_box(), "bad name")

    asyncio.run(body())
    assert (tmp_path / "known_hosts" / "mini-01").read_text() == f"192.0.2.2 {KEY}\n"
    control.pin(a_box(2222), KEY)
    assert (tmp_path / "known_hosts" / "mini-01").read_text() == f"[192.0.2.2]:2222 {KEY}\n"
    assert control.key == tmp_path / "id_ed25519"
    assert spawned[1][-1] == "sudo -n /usr/local/sbin/agent-mac account-add agent-0000000a"


def test_run_command_runs_times_out_and_survives_a_missing_program() -> None:
    assert asyncio.run(run_command(["sh", "-c", "echo hi"], 10)) == (0, "hi\n")
    assert asyncio.run(run_command(["sh", "-c", "sleep 5"], 0.1))[0] == box_module.EXIT_TIMEOUT
    assert asyncio.run(run_command(["/nonexistent/program"], 1)) == (1, "")


def test_box_shell_spawns_a_real_process() -> None:
    async def body() -> int:
        process = await box_module.spawn_process(["true"])
        return int(await process.wait())

    assert asyncio.run(body()) == 0


# -- screen ------------------------------------------------------------------------------------------------------


def test_mac_screen_starts_connects_and_stops() -> None:
    commands: list[tuple[Sequence[str], Any]] = []
    answers = [ShellResult(0, b'{"ok": true}', False), ShellResult(0, b"", False), ShellResult(0, b"nope", False)]

    async def shell(argv: Sequence[str], **kwargs: Any) -> ShellResult:
        commands.append((argv, kwargs.get("stdin")))
        return answers.pop(0)

    async def spawn(argv: Sequence[str]) -> Any:
        return FakeProcess(b"RFB 003.008\n")

    screen = MacScreen(shell, lambda argv: ["ssh", "box", "--", *argv], spawn)

    async def body() -> None:
        await screen.start("Abcd1234")
        local = await screen.connect()
        assert await local.reader.read(3) == b"RFB"
        await screen.stop()
        with pytest.raises(ScreenError):
            await screen.start("Abcd1234")
        with pytest.raises(ValueError, match="password form"):
            await screen.start("short")
        with pytest.raises(ValueError, match="password form"):
            await screen.start("abcd-123")

    asyncio.run(body())
    assert commands[0] == (["sudo", "-n", "/usr/local/sbin/agent-mac", "screen-start"], b"Abcd1234\n")
    assert commands[1][0][-1] == "screen-stop"
    for bad in (b"\xff", b"[]"):
        from agent_runner.mac.screen import _answer  # noqa: PLC0415

        assert _answer(bad) in (None, [])
