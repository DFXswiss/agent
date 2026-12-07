"""`agent-runner mac key|add|ready|erase|retire|list` (17-dedicated-mac.md section 9) against a real store; the SSH
control and the erase command are doubles."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from agent_runner.cli import EXIT_USAGE, run_cli
from agent_runner.mac import cli as mac_cli
from agent_runner.mac.box import Probe, fingerprint
from agent_runner.mac.erase import Status
from agent_runner.mac.mdm import Device, MdmEraser
from agent_runner.mac.restore import Handover

KEY = "ssh-ed25519 " + "A" * 68
FINGERPRINT = fingerprint(KEY)
OTHER = fingerprint("ssh-ed25519 " + "B" * 68)
NOW = datetime(2026, 11, 26, 18, 0, tzinfo=UTC)
ADD = [
    "add",
    "--name",
    "mini-01",
    "--host",
    "192.0.2.2",
    "--serial",
    "C02ABCDEF",
    "--model",
    "Mac mini (M6)",
    "--chip",
    "Apple M6",
    "--cpus",
    "10",
    "--memory-gib",
    "32",
    "--disk-gib",
    "1024",
    "--erase",
    "mdm",
]


class FakeControl:
    def __init__(self, *_args: Any) -> None:
        self.accounts = ["agentctl"]

    async def host_key(self, box: Any) -> str:
        return KEY

    async def probe(self, box: Any, host_key: str) -> Probe:
        return Probe("0000aaaa-0000-0000-0000-000000000001", tuple(FakeControl.extra), False, True, True)

    def shell(self, box: Any) -> Any:
        return None

    extra: ClassVar[list[str]] = ["agentctl"]


class FakeEraser:
    fail = False

    async def start(self, box: Any) -> Status:
        return Status("failed", "no MDM") if FakeEraser.fail else Status("running", "")

    async def status(self, box: Any) -> Status:
        return Status("running", "")


class FakeMdm:
    """The MDM connector of `mac devices`: one device of the stock, one the stock does not have."""

    def __init__(self, connector: Any) -> None:
        self.connector = connector

    async def devices(self) -> list[Device]:
        return [
            Device("C02ABCDEF", True, None, NOW, True),
            Device("C02ZZZZZZ", False, None, None, False, "Welcome"),
        ]


@pytest.fixture
def cli(
    make_host: Callable[..., Any], runner_dsn: str, runner_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[int, str, str]]:
    from agent_runner.store.cluster import ClusterTools  # noqa: PLC0415

    monkeypatch.setattr(mac_cli, "SshControl", FakeControl)
    monkeypatch.setattr(mac_cli, "MdmEraser", lambda *_args: FakeEraser())
    monkeypatch.setattr(mac_cli, "CommandMdm", FakeMdm)
    FakeControl.extra = ["agentctl"]

    def call(*argv: str) -> tuple[int, str, str]:
        tools = ClusterTools(
            ensure=lambda path: "postgresql://unused",
            stop=lambda path: None,
            create_database=lambda admin, name: runner_dsn,
            exists=lambda path: True,
        )
        captured = make_host({"AGENT_RUNNER_HOME": str(runner_home)}, cluster=tools)
        code = run_cli(["mac", *argv], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    return call


def test_add_ready_list_erase_retire(cli: Callable[..., tuple[int, str, str]]) -> None:
    code, out, _ = cli(*ADD)
    assert code == 0
    assert out.startswith("runner.mac.added name=mini-01 id=mb-")
    assert out.rstrip().endswith("state=setup")
    code, out, _ = cli("list")
    assert code == 0
    assert "runner.mac.box name=mini-01 state=setup" in out
    assert "last_erase=- erase_seconds=-" in out
    assert out.splitlines()[-1] == "runner.mac.stock total=1 free=0 assigned=0 erasing=1 failed=0"
    code, out, _ = cli("ready", "mini-01", "--host-key", OTHER)
    assert (code, out.splitlines()[-1]) == (
        1,
        'runner.mac.box name=mini-01 state=failed problem="host key does not match the confirmed fingerprint"',
    )
    code, out, _ = cli("ready", "mini-01", "--host-key", FINGERPRINT)
    assert (code, out.splitlines()) == (
        0,
        [
            'runner.mac.log line="runner.mac erased box=mini-01 seconds=-"',
            "runner.mac.box name=mini-01 state=free problem=-",
        ],
    )
    code, out, _ = cli("erase", "mini-01")
    assert (code, out.splitlines()[-1]) == (0, "runner.mac.box name=mini-01 state=erasing problem=-")
    code, out, _ = cli("list")
    assert "task=- " in out
    assert "erase_seconds=-" in out
    assert "last_erase=20" in out
    code, out, err = cli("retire", "mini-01")
    assert (code, err) == (1, "runner.error code=mac_box_busy name=erasing\n")


def test_ready_that_does_not_hold_and_a_finished_erase_in_the_list(cli: Callable[..., tuple[int, str, str]]) -> None:
    cli(*ADD)
    FakeControl.extra = ["agentctl", "leftover"]
    code, out, _ = cli("ready", "mini-01", "--host-key", FINGERPRINT)
    assert code == 1
    assert out.splitlines()[-1] == 'runner.mac.box name=mini-01 state=failed problem="accounts left: leftover"'
    FakeEraser.fail = True
    cli("erase", "mini-01")
    FakeEraser.fail = False
    code, out, _ = cli("list")
    assert "erase_seconds=0" in out
    assert out.splitlines()[-1].endswith("failed=1")
    FakeControl.extra = ["agentctl"]
    assert cli("ready", "mini-01", "--host-key", FINGERPRINT)[0] == 0
    assert cli("retire", "mini-01")[0] == 0
    assert cli("list")[1].splitlines()[-1] == "runner.mac.stock total=0 free=0 assigned=0 erasing=0 failed=0"


def test_restore_hands_the_box_to_the_daemon(cli: Callable[..., tuple[int, str, str]]) -> None:
    cli(*ADD, "--ecid", "0x1a2b3c")
    code, out, _ = cli("restore", "mini-01")
    assert (code, out.splitlines()[-1]) == (0, "runner.mac.box name=mini-01 state=erasing problem=-")
    assert 'runner.mac.log line="runner.mac restore_requested box=mini-01"' in out
    code, _out, err = cli("restore", "nope")
    assert (code, err) == (1, "runner.error code=mac_box_unknown name=nope\n")


def test_a_box_without_ecid_has_no_restore(cli: Callable[..., tuple[int, str, str]]) -> None:
    cli(*ADD)
    assert cli("restore", "mini-01")[2] == "runner.error code=mac_restore_unavailable name=mini-01\n"


def test_devices_lists_the_mdm_with_the_boxes(cli: Callable[..., tuple[int, str, str]]) -> None:
    cli(*ADD)
    code, out, _ = cli("devices")
    lines = out.splitlines()
    assert code == 0
    assert lines[0] == (
        "runner.mac.device serial=C02ABCDEF box=mini-01 enrolled=yes ade=yes last_seen=2026-11-26T18:00:00Z"
        " setup_pane=-"
    )
    assert lines[1].startswith("runner.mac.device serial=C02ZZZZZZ box=- enrolled=no ade=no last_seen=-")
    assert lines[-1] == "runner.mac.devices count=2"


def test_ready_needs_a_fingerprint_of_the_host_key(cli: Callable[..., tuple[int, str, str]]) -> None:
    cli(*ADD)
    for argv in (("ready", "mini-01"), ("ready", "mini-01", "--host-key", KEY)):
        code, out, err = cli(*argv)
        assert (code, out) == (EXIT_USAGE, "")
        assert "--host-key" in err
    assert "state=setup" in cli("list")[1]


def test_the_fingerprint_argument() -> None:
    assert mac_cli._fingerprint(FINGERPRINT) == FINGERPRINT
    for bad in ("", FINGERPRINT[7:], "MD5:" + FINGERPRINT[7:], FINGERPRINT + "A", FINGERPRINT[:-1] + "-"):
        with pytest.raises(argparse.ArgumentTypeError):
            mac_cli._fingerprint(bad)


def test_the_ecid_argument() -> None:
    assert mac_cli._ecid("0x1a2b") == "0x1A2B"
    assert mac_cli._ecid("0X00FF") == "0x00FF"
    for bad in ("1a2b", "0x", "0x" + "1" * 17, "0xG1"):
        with pytest.raises(argparse.ArgumentTypeError):
            mac_cli._ecid(bad)


def test_the_operator_erasers_leave_the_restore_to_the_daemon(runner_home: Path) -> None:
    config = SimpleNamespace(
        mac_mdm_command=None, mac_idle_seconds=1, mac_queue_seconds=1, mac_lost_seconds=1, home=runner_home
    )
    macs = mac_cli.operator_macs(config, None, print)  # type: ignore[arg-type]
    assert isinstance(macs.deps.erasers["mdm"], MdmEraser)
    assert isinstance(macs.deps.erasers["restore"], Handover)
    assert macs.deps.now().tzinfo is UTC


def test_add_twice_is_refused(cli: Callable[..., tuple[int, str, str]]) -> None:
    cli(*ADD)
    assert cli(*ADD)[2] == "runner.error code=mac_box_exists name=mini-01\n"


def test_key_is_created_once_and_printed(
    make_host: Callable[..., Any], runner_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[Sequence[str]] = []

    def generate(argv: Sequence[str]) -> int:
        made.append(argv)
        Path(str(argv[-1]) + ".pub").write_text(KEY + " agent-runner-mac\n")
        Path(str(argv[-1])).write_text("private")
        return 0

    original = mac_cli.cmd_key
    monkeypatch.setattr(mac_cli, "keygen", generate)
    for _ in range(2):
        captured = make_host({"AGENT_RUNNER_HOME": str(runner_home)})
        assert run_cli(["mac", "key"], captured.host) == 0, captured.stderr.getvalue()
        assert KEY in captured.stdout.getvalue()
    assert len(made) == 1
    assert made[0][:4] == ["ssh-keygen", "-q", "-t", "ed25519"]
    monkeypatch.setattr(mac_cli, "keygen", lambda argv: 1)
    (runner_home / "mac" / "id_ed25519").unlink()
    captured = make_host({"AGENT_RUNNER_HOME": str(runner_home)})
    assert run_cli(["mac", "key"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=mac_key_failed\n"
    assert original is mac_cli.cmd_key


def test_keygen_runs_ssh_keygen(tmp_path: Path) -> None:
    assert mac_cli.keygen(["sh", "-c", "exit 3"]) == 3
    assert mac_cli.keygen(["/nonexistent/ssh-keygen"]) == 1
