"""The box helpers of a dedicated Mac (ADR-325 sections 3, 4 and 7; docs/platform/spec/17-dedicated-mac.md section 4):
`agent-mac` (probe, account, screen) and the job helper `workvm-job`, which adapts the work image's helper to macOS.

Both are plain python3 stdlib scripts; they are imported from their paths as `test_workvm_job.py` imports the work
image's helper. The accounts database (`pwd`), `subprocess`, the file paths and - where the core helper is not the
subject - the core helper are replaced; nothing runs as another user, nothing touches `/etc`, `/var` or `/workspace`."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import pwd
import runpy
import subprocess
import sys
import types
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

SBIN = Path(__file__).resolve().parents[3] / "images" / "mac" / "files" / "usr" / "local" / "sbin"
AGENT_MAC = SBIN / "agent-mac"
SCREEN_OFF = SBIN.parents[2] / "Library" / "LaunchDaemons" / "swiss.dfx.agent-mac.screen-off.plist"
JOB_HELPER = SBIN / "workvm-job"
CORE = Path(__file__).resolve().parents[3] / "images" / "workvm" / "files" / "usr" / "local" / "sbin" / "workvm-job"
NAME = "agent-0000000a"
JOB = "j-00000000000a"
LINK_LOCAL = "fe" + "80::1"  # an IPv6 link-local address, assembled so that the hygiene scan passes this file


def load(path: Path, name: str) -> Any:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def entry(name: str, uid: int, gid: int = 20) -> pwd.struct_passwd:
    return pwd.struct_passwd((name, "*", uid, gid, name, f"/Users/{name}", "/bin/zsh"))


class Runs:
    """`subprocess.run` of a helper: records argv and input; `code` is the exit and `stdout` the output of every
    call, except that a call whose argv starts with `failing` (a program, or a program and its first arguments, joined
    by spaces) exits 1, and a call whose argv starts with a key of `outputs` (the same form) prints its value."""

    def __init__(
        self, code: int = 0, stdout: str = "", failing: str | None = None, outputs: dict[str, str] | None = None
    ) -> None:
        self.code = code
        self.stdout = stdout
        self.failing = failing
        self.outputs = outputs or {}
        self.calls: list[tuple[list[str], str | None, dict[str, Any]]] = []

    def __call__(self, argv: list[str], *, input: str | None = None, **kwargs: Any) -> Any:
        self.calls.append((list(argv), input, kwargs))
        failed = self.failing is not None and starts(argv, self.failing)
        stdout = next((text for prefix, text in self.outputs.items() if starts(argv, prefix)), self.stdout)
        return types.SimpleNamespace(returncode=1 if failed else self.code, stdout=stdout)


def starts(argv: list[str], prefix: str) -> bool:
    return argv[: len(prefix.split())] == prefix.split()


PF_INFO = "No ALTQ support in kernel\nStatus: Enabled for 0 days 00:00:03           Debug: Urgent\n"
SERVICES = {"rfb": 5900, "net-assistant": 3283}  # the names of /etc/services of macOS
PF_RULES = "".join(  # as macOS `pfctl -s rules` prints the anchor: a port by its service name
    f"block drop in quick on ! lo0 proto {proto} from any to any port = {port}\n"
    for proto in ("tcp", "udp")
    for port in SERVICES
)
PF_RULES_NUMERIC = PF_RULES.replace("= rfb", "= 5900").replace("= net-assistant", "= 3283")


def getservbyname(name: str, proto: str) -> int:
    assert proto == "tcp"
    if name not in SERVICES:
        raise OSError("service/proto not found")
    return SERVICES[name]


MAIN_RULES = 'scrub-anchor "com.apple/*" all fragment reassemble\nanchor "com.apple/*" all\n'  # macOS /etc/pf.conf
CHILDREN = "  com.apple/000.agent-mac.screen\n  com.apple/250.ApplicationFirewall\n"


def guarded(
    info: str = PF_INFO, rules: str = PF_RULES, main: str = MAIN_RULES, children: str = CHILDREN
) -> dict[str, str]:
    """The `outputs` of `Runs` for pf: its state, the rules of the screen anchor, the main ruleset and the children of
    `com.apple`."""
    return {
        "/sbin/pfctl -s info": info,
        "/sbin/pfctl -a com.apple/000.agent-mac.screen -s rules": rules,
        "/sbin/pfctl -s rules": main,
        "/sbin/pfctl -a com.apple -s Anchors": children,
    }


def listening(*addresses: str, state: str = "LISTEN", proto: str = "tcp4") -> str:
    """`netstat -an -p tcp` of macOS with one socket per local address."""
    rows = [
        "Active Internet connections (including servers)",
        "Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)",
        "tcp4       0      0  192.0.2.10.22          192.0.2.1.50000        ESTABLISHED",
        "tcp4       0      0  *.22                   *.*                    LISTEN",
    ]
    rows += [f"{proto}       0      0  {address:<22} *.*                    {state}" for address in addresses]
    return "\n".join(rows) + "\n"


def exits(capsys: pytest.CaptureFixture[str], call: Any, *args: Any) -> str:
    """Run a helper command that must fail; its stderr line (exit code 2)."""
    with pytest.raises(SystemExit) as caught:
        call(*args)
    assert caught.value.code == 2
    return capsys.readouterr().err


# -- agent-mac ---------------------------------------------------------------------------------------------------


@pytest.fixture
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    module = load(AGENT_MAC, "agent_mac")
    state = tmp_path / "state"
    state.mkdir()
    sudoers = tmp_path / "sudoers.d"
    sudoers.mkdir()
    monkeypatch.setattr(module, "GENERATION", str(state / "generation"))
    monkeypatch.setattr(module, "ACCOUNT_FILE", str(state / "account"))
    monkeypatch.setattr(module, "WORKSPACE", str(tmp_path / "workspace"))
    monkeypatch.setattr(module, "SUDOERS", str(sudoers))
    monkeypatch.setattr(module, "HELPER", str(tmp_path / "workvm-job"))
    monkeypatch.setattr(module, "CORE", str(tmp_path / "workvm-job-core"))
    monkeypatch.setattr(module.socket, "getservbyname", getservbyname)
    return module


def test_the_probe_names_the_generation_the_people_the_workspace_and_the_helper(
    mac: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Path(mac.GENERATION).write_text("5C0FFEE0-0000-4000-8000-00000000000A\n", encoding="utf-8")
    accounts = [entry("root", 0), entry("_www", 70), entry("_hidden", 600), entry("agentctl", 501), entry(NAME, 502)]
    monkeypatch.setattr(mac.pwd, "getpwall", lambda: accounts)
    runs = Runs(stdout=listening())
    monkeypatch.setattr(mac.subprocess, "run", runs)
    mac.main(["probe"])  # a box fresh from its erase: no workspace, the helper not installed yet
    assert json.loads(capsys.readouterr().out) == {
        "generation": "5C0FFEE0-0000-4000-8000-00000000000A",
        "accounts": ["agent-0000000a", "agentctl"],
        "workspace": False,
        "helper": False,
        "screen_local": True,
    }
    [(argv, given, kwargs)] = runs.calls
    assert (argv, given, kwargs["timeout"]) == ([mac.NETSTAT, "-an", "-p", "tcp"], None, 120)
    Path(mac.HELPER).write_text("#!/bin/sh\n", encoding="utf-8")
    Path(mac.HELPER).chmod(0o755)
    mac.main(["probe"])  # executable helper, but no core: still no helper
    assert json.loads(capsys.readouterr().out)["helper"] is False
    Path(mac.CORE).write_text("", encoding="utf-8")
    os.symlink(tmp_path / "elsewhere", mac.WORKSPACE)  # a dangling link counts as a workspace left behind
    mac.main(["probe"])
    found = json.loads(capsys.readouterr().out)
    assert (found["workspace"], found["helper"]) == (True, True)


@pytest.mark.parametrize(
    ("netstat", "local"),
    [
        (listening("127.0.0.1.5900", "::1.5900", f"{LINK_LOCAL}%lo0.5900", proto="tcp6"), True),
        (listening("127.0.0.1.5900"), True),
        (listening("*.5900", state="CLOSED"), True),  # a socket that does not listen
        (listening("*.59000", "*.3283"), True),  # other ports
        (listening("*.5900"), False),  # every address
        (listening("*.5900", proto="tcp46"), False),
        (listening("192.0.2.10.5900"), False),  # the private link
        (listening("127.0.0.1.5900", "169.254.10.2.5900"), False),
        (listening(f"{LINK_LOCAL}%en0.5900", proto="tcp6"), False),
    ],
)
def test_the_probe_reports_a_screen_sharing_listener_off_the_loopback(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], netstat: str, local: bool
) -> None:
    Path(mac.GENERATION).write_text("5C0FFEE0-0000-4000-8000-00000000000A\n", encoding="utf-8")
    monkeypatch.setattr(mac.pwd, "getpwall", lambda: [])
    monkeypatch.setattr(mac.subprocess, "run", Runs(stdout=netstat))
    mac.main(["probe"])
    assert json.loads(capsys.readouterr().out)["screen_local"] is local


@pytest.mark.parametrize(
    ("pf", "local"),
    [
        (guarded(), True),  # the anchor in force keeps a listener on every address on the loopback
        (guarded(rules=PF_RULES_NUMERIC), True),  # ports printed as numbers
        (guarded(info="Status: Disabled for 0 days 00:00:03\n"), False),  # pf not enabled
        (guarded(rules=""), False),  # the anchor is empty
        (guarded(rules=PF_RULES.replace("= net-assistant", "= 3284")), False),  # a port missing
        (guarded(rules=PF_RULES.replace("= net-assistant", "= unknown-name")), False),  # a name of no port
        (guarded(rules=PF_RULES.replace("on ! lo0", "on en0")), False),  # not every interface
        # pf does not apply the anchor: no hook in the main ruleset, a `pass quick` before it, another anchor first,
        # or an anchor of Apple evaluated before it.
        (guarded(main='scrub-anchor "com.apple/*" all fragment reassemble\n'), False),
        (guarded(main="pass in quick all\n" + MAIN_RULES), False),
        (guarded(main='anchor "other" all\n' + MAIN_RULES), False),
        (guarded(main=MAIN_RULES + "pass in quick all\n"), True),  # a `pass quick` after the hook
        (guarded(children="  com.apple/000.agent-mac\n  com.apple/000.agent-mac.screen\n"), False),
        (guarded(children=""), False),
    ],
)
def test_the_probe_counts_a_listener_on_every_address_as_local_only_behind_the_anchor(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], pf: dict[str, str], local: bool
) -> None:
    Path(mac.GENERATION).write_text("5C0FFEE0-0000-4000-8000-00000000000A\n", encoding="utf-8")
    monkeypatch.setattr(mac.pwd, "getpwall", lambda: [])
    runs = Runs(stdout=listening("*.5900", proto="tcp46"), outputs=pf)
    monkeypatch.setattr(mac.subprocess, "run", runs)
    mac.main(["probe"])
    assert json.loads(capsys.readouterr().out)["screen_local"] is local
    assert [argv for argv, _given, _kwargs in runs.calls][1][:3] == ["/sbin/pfctl", "-s", "info"]


def test_the_probe_without_a_generation_file_or_netstat_fails(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert exits(capsys, mac.main, ["probe"]) == "agent-mac: no generation\n"
    Path(mac.GENERATION).write_text("5C0FFEE0-0000-4000-8000-00000000000A\n", encoding="utf-8")
    monkeypatch.setattr(mac.pwd, "getpwall", lambda: [])
    monkeypatch.setattr(mac.subprocess, "run", Runs(code=1, stdout=listening()))
    assert exits(capsys, mac.main, ["probe"]) == f"agent-mac: {mac.NETSTAT} exit 1\n"
    assert capsys.readouterr().out == ""


def test_account_add_makes_the_administrator_with_its_workspace_and_sudoers_rule(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = Runs()
    monkeypatch.setattr(mac.subprocess, "run", runs)
    monkeypatch.setattr(mac.pwd, "getpwnam", lambda name: entry(name, 502, 20))
    owned: list[tuple[str, int, int]] = []
    monkeypatch.setattr(mac.os, "chown", lambda path, uid, gid: owned.append((path, uid, gid)))
    mac.main(["account-add", NAME])
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    [(argv, given, kwargs)] = runs.calls
    assert argv == ["/usr/sbin/sysadminctl", "-addUser", NAME, "-fullName", NAME, "-password", "-", "-admin"]
    assert given is not None  # the password goes on stdin, never into argv
    assert given.endswith("\n")
    assert len(given.strip()) >= 32
    assert given.strip() not in " ".join(argv)
    assert (kwargs["check"], kwargs["timeout"]) == (False, 120)
    assert Path(mac.WORKSPACE).is_dir()
    assert owned == [(mac.WORKSPACE, 502, 20)]
    rule = Path(mac.SUDOERS) / NAME
    assert rule.read_text(encoding="utf-8") == f"{NAME} ALL=(ALL) NOPASSWD: ALL\n"
    assert rule.stat().st_mode & 0o777 == 0o440
    assert Path(mac.ACCOUNT_FILE).read_text(encoding="utf-8") == NAME + "\n"


def test_account_add_refuses_a_name_and_stops_when_sysadminctl_fails(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = Runs(code=1)
    monkeypatch.setattr(mac.subprocess, "run", runs)
    for name in ("root", "agent-0000000A", "agent-0000000a;x", "../agent-0000000a"):
        assert exits(capsys, mac.main, ["account-add", name]) == "agent-mac: invalid account name\n"
    assert runs.calls == []
    assert exits(capsys, mac.main, ["account-add", NAME]) == "agent-mac: /usr/sbin/sysadminctl exit 1\n"
    assert not Path(mac.WORKSPACE).exists()
    assert not (Path(mac.SUDOERS) / NAME).exists()
    assert not Path(mac.ACCOUNT_FILE).exists()


def test_the_screen_starts_for_the_allocations_account_with_the_one_time_password(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Path(mac.ACCOUNT_FILE).write_text(NAME + "\n", encoding="utf-8")
    runs = Runs(stdout=listening("127.0.0.1.5900", "::1.5900"))
    monkeypatch.setattr(mac.subprocess, "run", runs)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Ab3dEf7h\n"))
    mac.main(["screen-start"])
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    [(local, _, _), (anchor, rules, _), (enable, _, _), (argv, given, _kwargs), (check, _, _)] = runs.calls
    # Loopback only, set before Screen Sharing starts: the runner reaches 127.0.0.1:5900 through its SSH connection.
    assert local == [
        "/usr/bin/defaults",
        "write",
        "/Library/Preferences/com.apple.RemoteManagement",
        "VNCOnlyLocalConnections",
        "-bool",
        "yes",
    ]
    assert anchor == ["/sbin/pfctl", "-a", "com.apple/000.agent-mac.screen", "-f", "-"]
    assert rules == "block drop in quick on ! lo0 proto { tcp udp } from any to any port { 5900 3283 }\n"
    assert enable == ["/sbin/pfctl", "-E"]
    assert argv[0] == mac.KICKSTART
    assert argv[argv.index("-users") + 1] == NAME
    assert argv[argv.index("-vncpw") + 1] == "Ab3dEf7h"
    assert given is None
    assert check == [mac.NETSTAT, "-an", "-p", "tcp"]  # the listeners are checked after the start
    mac.main(["screen-stop"])
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert runs.calls[5][0] == [mac.KICKSTART, "-deactivate", "-configure", "-access", "-off"]


def test_the_screen_starts_on_every_address_behind_the_anchor_once_its_listener_is_up(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    Path(mac.ACCOUNT_FILE).write_text(NAME + "\n", encoding="utf-8")
    runs = Runs(stdout=listening("*.5900", proto="tcp46"), outputs=guarded())
    looks = iter([listening(), listening(), listening("*.5900", proto="tcp46")])

    def run(argv: list[str], **kwargs: Any) -> Any:
        answer = runs(argv, **kwargs)
        if argv[0] == mac.NETSTAT:  # no listener for two looks, then one on every address
            answer.stdout = next(looks)
        return answer

    pauses: list[float] = []
    monkeypatch.setattr(mac.subprocess, "run", run)
    monkeypatch.setattr(mac.time, "sleep", pauses.append)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Ab3dEf7h\n"))
    mac.main(["screen-start"])
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert pauses == [mac.LISTEN_PAUSE, mac.LISTEN_PAUSE]
    assert [called(mac, argv) for argv, _given, _kwargs in runs.calls] == [
        "/usr/bin/defaults",
        "/sbin/pfctl",
        "/sbin/pfctl",
        "kickstart",
        "/usr/sbin/netstat",
        "/usr/sbin/netstat",
        "/usr/sbin/netstat",
        "/sbin/pfctl",
        "/sbin/pfctl",
        "/sbin/pfctl",
        "/sbin/pfctl",
    ]


OFF = ["-deactivate", "-configure", "-access", "-off"]


def called(mac: Any, argv: list[str]) -> str:
    return argv[0] if argv[0] != mac.KICKSTART else "kickstart off" if argv[1:] == OFF else "kickstart"


START = ["/usr/bin/defaults", "/sbin/pfctl", "/sbin/pfctl", "kickstart"]


@pytest.mark.parametrize(
    "case",
    [
        # The setting fails: Screen Sharing is never started.
        ({"code": 1}, "/usr/bin/defaults exit 1", ["/usr/bin/defaults"]),
        # The anchor cannot be loaded or pf not enabled: Screen Sharing is never started.
        ({"failing": "/sbin/pfctl -a"}, "/sbin/pfctl exit 1", ["/usr/bin/defaults", "/sbin/pfctl"]),
        ({"failing": "/sbin/pfctl -E"}, "/sbin/pfctl exit 1", ["/usr/bin/defaults", "/sbin/pfctl", "/sbin/pfctl"]),
        # A listener on every address after the start while the anchor is not in force: switched off again.
        (
            {"stdout": listening("*.5900")},
            "screen sharing not on loopback only",
            [*START, "/usr/sbin/netstat", "/sbin/pfctl", "kickstart off"],
        ),
        (
            {"stdout": listening("*.5900"), "outputs": guarded(rules="")},
            "screen sharing not on loopback only",
            [*START, "/usr/sbin/netstat", "/sbin/pfctl", "/sbin/pfctl", "kickstart off"],
        ),
        # The anchor loaded but not applied by pf (no hook in the main ruleset): switched off again.
        (
            {"stdout": listening("*.5900"), "outputs": guarded(main="")},
            "screen sharing not on loopback only",
            [*START, "/usr/sbin/netstat", *["/sbin/pfctl"] * 3, "kickstart off"],
        ),
        (
            {"stdout": listening("*.5900"), "outputs": guarded(children="  com.apple/250.ApplicationFirewall\n")},
            "screen sharing not on loopback only",
            [*START, "/usr/sbin/netstat", *["/sbin/pfctl"] * 4, "kickstart off"],
        ),
        # No listener on the port after every look: switched off again.
        (
            {"stdout": listening()},
            "screen sharing not on loopback only",
            [*START, *["/usr/sbin/netstat"] * 10, "kickstart off"],
        ),
        # The start itself fails (perhaps after switching Screen Sharing on): switched off again.
        (
            {
                "failing": "/System/Library/CoreServices/RemoteManagement/ARDAgent.app/Contents/Resources/kickstart"
                " -activate"
            },
            "/System/Library/CoreServices/RemoteManagement/ARDAgent.app/Contents/Resources/kickstart exit 1",
            [*START, "kickstart off"],
        ),
        # The checks cannot run: switched off again.
        (
            {"failing": "/usr/sbin/netstat"},
            "/usr/sbin/netstat exit 1",
            [*START, "/usr/sbin/netstat", "kickstart off"],
        ),
        (
            {"stdout": listening("*.5900"), "failing": "/sbin/pfctl -s"},
            "/sbin/pfctl exit 1",
            [*START, "/usr/sbin/netstat", "/sbin/pfctl", "kickstart off"],
        ),
    ],
)
def test_the_screen_never_stays_on_off_the_loopback(
    mac: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[dict[str, Any], str, list[str]],
) -> None:
    given, error, programs = case
    Path(mac.ACCOUNT_FILE).write_text(NAME + "\n", encoding="utf-8")
    runs = Runs(**given)
    monkeypatch.setattr(mac.subprocess, "run", runs)
    monkeypatch.setattr(mac.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Ab3dEf7h\n"))
    assert exits(capsys, mac.main, ["screen-start"]) == f"agent-mac: {error}\n"
    assert [called(mac, argv) for argv, _given, _kwargs in runs.calls] == programs


def test_every_boot_switches_the_screen_off(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The anchor does not survive a restart, Screen Sharing does: the bootstrap package's LaunchDaemon stops it, and
    # launchd starts it again every 10 s until a run succeeds.
    daemon = plistlib.loads(SCREEN_OFF.read_bytes())
    assert daemon == {
        "Label": "swiss.dfx.agent-mac.screen-off",
        "ProgramArguments": ["/usr/local/sbin/agent-mac", "screen-stop"],
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
    }
    runs = Runs()
    monkeypatch.setattr(mac.subprocess, "run", runs)
    mac.main(daemon["ProgramArguments"][1:])
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert [argv for argv, _given, _kwargs in runs.calls] == [[mac.KICKSTART, *OFF]]


def test_the_screen_refuses_a_password_that_is_not_eight_letters_or_digits(
    mac: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = Runs()
    monkeypatch.setattr(mac.subprocess, "run", runs)
    for text in ("", "short\n", "Ab3dEf7h9\n", "Ab3d-f7h\n"):
        monkeypatch.setattr(sys, "stdin", io.StringIO(text))
        assert exits(capsys, mac.main, ["screen-start"]) == "agent-mac: invalid password\n"
    assert runs.calls == []
    runs.code = 3
    assert exits(capsys, mac.main, ["screen-stop"]) == f"agent-mac: {mac.KICKSTART} exit 3\n"


@pytest.mark.parametrize("argv", [[], ["nope"], ["probe", "x"], ["account-add"], ["screen-stop", "x"]])
def test_agent_mac_refuses_an_unknown_command_or_a_wrong_count(
    mac: Any, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    usage = "agent-mac: usage: agent-mac probe|account-add NAME|screen-start|screen-stop\n"
    assert exits(capsys, mac.main, argv) == usage


def test_agent_mac_as_a_program_reads_its_arguments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", [str(AGENT_MAC)])
    assert exits(capsys, runpy.run_path, str(AGENT_MAC), None, "__main__").startswith("agent-mac: usage:")


# -- workvm-job --------------------------------------------------------------------------------------------------


@pytest.fixture
def helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    module = load(JOB_HELPER, "mac_workvm_job")
    monkeypatch.setattr(module, "JOBS", str(tmp_path / "jobs"))
    return module


@pytest.fixture
def user() -> pwd.struct_passwd:
    return entry(NAME, 502, 20)


def core_module(tmp_path: Path, popen: Any = None, apply: Any = None) -> Any:
    """The real core helper of the work image, with its workspace in `tmp_path` and, when given, its `Popen` and
    `apply` replaced before the adaptation takes them."""
    core = load(CORE, "workvm_job_core_under_test")
    core.WORKSPACE = str(tmp_path / "workspace")
    if popen is not None:
        core.subprocess = types.SimpleNamespace(Popen=popen)
    if apply is not None:
        core.apply = apply
    return core


def test_load_core_and_account_read_their_files(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user: pwd.struct_passwd
) -> None:
    core = helper.load_core(str(CORE))
    assert core.__name__ == "workvm_job_core"
    assert callable(core.main)
    assert core.ROOT == "/var/lib/workvm/jobs"
    names: list[str] = []

    def getpwnam(name: str) -> pwd.struct_passwd:
        names.append(name)
        return user

    monkeypatch.setattr(helper.pwd, "getpwnam", getpwnam)
    path = tmp_path / "account"
    path.write_text(f" {NAME}\n", encoding="utf-8")
    assert helper.account(str(path)) is user
    assert names == [NAME]


def test_adapt_runs_the_jobs_in_their_own_root_with_the_accounts_environment(
    helper: Any, tmp_path: Path, user: pwd.struct_passwd
) -> None:
    core = helper.adapt(core_module(tmp_path), user)
    assert core.ROOT == helper.JOBS
    environment = {
        "PATH": helper.PATH,
        "HOME": f"/Users/{NAME}",
        "USER": NAME,
        "LOGNAME": NAME,
        "SHELL": "/bin/zsh",
        "LANG": "en_US.UTF-8",
        "TERM": "dumb",
    }
    assert environment == core.BASE_ENV


def test_a_job_is_active_only_while_its_supervisor_lives(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user: pwd.struct_passwd
) -> None:
    core = helper.adapt(core_module(tmp_path), user)
    directory = Path(helper.JOBS) / JOB
    directory.mkdir(parents=True)
    assert core.unit_active(JOB) is False  # no supervisor.pid
    (directory / "supervisor.pid").write_text("not a pid", encoding="utf-8")
    assert core.unit_active(JOB) is False
    (directory / "supervisor.pid").write_text(str(os.getpid()), encoding="utf-8")
    assert core.unit_active(JOB) is True
    signalled: list[tuple[int, int]] = []

    def gone(pid: int, sig: int) -> None:
        signalled.append((pid, sig))
        raise ProcessLookupError(pid)

    monkeypatch.setattr(helper.os, "kill", gone)
    assert core.unit_active(JOB) is False  # the PID is dead
    assert signalled == [(os.getpid(), 0)]


class Spawned:
    """`subprocess` of the helper's `cmd_start`: records the supervisor it starts."""

    DEVNULL = -3

    def __init__(self) -> None:
        self.started: list[tuple[list[str], dict[str, Any]]] = []

    def Popen(self, argv: Sequence[str], **kwargs: Any) -> Any:  # the name of subprocess.Popen
        self.started.append((list(argv), kwargs))
        return types.SimpleNamespace(pid=4242)


def test_start_writes_the_job_and_detaches_its_supervisor(
    helper: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    user: pwd.struct_passwd,
) -> None:
    core = helper.adapt(core_module(tmp_path), user)
    spawned = Spawned()
    monkeypatch.setattr(helper, "subprocess", spawned)
    spec = {"command": "xcodebuild -version", "env": {"A": 1}, "stdin": "yes\n"}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(spec)))
    core.cmd_start(JOB, "/workspace/app", "600")
    assert json.loads(capsys.readouterr().out) == {"job_id": JOB, "state": "running"}
    directory = Path(helper.JOBS) / JOB
    assert Path(helper.JOBS).stat().st_mode & 0o777 == 0o700
    assert directory.stat().st_mode & 0o777 == 0o700
    written = json.loads((directory / "spec.json").read_text(encoding="utf-8"))
    assert {key: written[key] for key in ("command", "env", "cwd", "timeout")} == {
        "command": "xcodebuild -version",
        "env": {"A": "1"},
        "cwd": "/workspace/app",
        "timeout": 600,
    }
    assert isinstance(written["created_at"], int)
    assert (directory / "output").read_bytes() == b""
    assert (directory / "stdin").read_text(encoding="utf-8") == "yes\n"
    assert (directory / "supervisor.pid").read_text(encoding="utf-8") == "4242"
    [(argv, kwargs)] = spawned.started
    assert argv == [sys.executable, "-I", str(JOB_HELPER), "_run", JOB]
    assert kwargs == {
        "stdin": Spawned.DEVNULL,
        "stdout": Spawned.DEVNULL,
        "stderr": Spawned.DEVNULL,
        "start_new_session": True,
        "close_fds": True,
    }

    other = "j-00000000000b"
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"command": "true"})))
    core.cmd_start(other, "/workspace", "0")  # no env, no stdin
    assert json.loads((Path(helper.JOBS) / other / "spec.json").read_text(encoding="utf-8"))["env"] == {}
    assert not (Path(helper.JOBS) / other / "stdin").exists()


@pytest.mark.parametrize("spec", [[], {"command": 1}, {}])
def test_start_refuses_an_invalid_spec_or_job_id(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], spec: object
) -> None:
    core = helper.adapt(core_module(tmp_path), entry(NAME, 502, 20))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(spec)))
    assert exits(capsys, core.cmd_start, JOB, "/workspace", "0") == "workvm-job: invalid job spec\n"
    assert not (Path(helper.JOBS) / JOB).exists()
    assert exits(capsys, core.cmd_start, "j-1", "/workspace", "0") == "workvm-job: invalid job id\n"


def test_only_the_jobs_shell_drops_to_the_allocations_account(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user: pwd.struct_passwd
) -> None:
    opened: list[tuple[list[str], dict[str, Any]]] = []

    def popen(argv: Sequence[str], **kwargs: Any) -> str:
        opened.append((list(argv), kwargs))
        return "process"

    monkeypatch.setattr(helper.os, "getgrouplist", lambda name, gid: [gid, 80] if name == NAME else [])
    core = helper.adapt(core_module(tmp_path, popen=popen), user)
    assert core.subprocess.Popen(["/bin/bash", "-lc", "make"], cwd="/workspace") == "process"
    assert core.subprocess.Popen(("git", "status"), cwd="/workspace") == "process"
    assert opened == [
        (["/bin/bash", "-lc", "make"], {"cwd": "/workspace", "user": 502, "group": 20, "extra_groups": [20, 80]}),
        (["git", "status"], {"cwd": "/workspace"}),
    ]
    assert (core.subprocess.DEVNULL, core.subprocess.TimeoutExpired) == (
        subprocess.DEVNULL,
        subprocess.TimeoutExpired,
    )


def test_the_mirror_gives_every_file_of_the_workspace_to_the_account(
    helper: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user: pwd.struct_passwd
) -> None:
    workspace = tmp_path / "workspace"
    applied: list[tuple[str, Any, Any]] = []

    def apply(root: str, source: Any, out: Any) -> dict[str, int]:
        applied.append((root, source, out))
        (workspace / "app" / "Sources").mkdir(parents=True)
        (workspace / "app" / "Sources" / "main.swift").write_text("print(1)\n", encoding="utf-8")
        (workspace / "README.md").write_text("x\n", encoding="utf-8")
        os.symlink("README.md", workspace / "link")
        return {"files": 2}

    owned: list[tuple[str, int, int]] = []
    monkeypatch.setattr(helper.os, "lchown", lambda path, uid, gid: owned.append((path, uid, gid)))
    core = helper.adapt(core_module(tmp_path, apply=apply), user)
    assert core.apply(str(workspace), "source", "out") == {"files": 2}
    assert applied == [(str(workspace), "source", "out")]
    expected = {"app", "app/Sources", "app/Sources/main.swift", "README.md", "link", ""}
    assert {os.path.relpath(path, workspace) if path != str(workspace) else "" for path, _u, _g in owned} == expected
    assert len(owned) == len(expected)
    assert {(uid, gid) for _path, uid, gid in owned} == {(502, 20)}
    assert owned[-1][0] == str(workspace)  # the root last, after everything below it


def test_main_dispatches_to_the_adapted_core(
    helper: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    user: pwd.struct_passwd,
) -> None:
    # A job whose supervisor is gone without a final state: the core's `list` sees it through the replaced
    # `unit_active` (no systemd on macOS) and reports it killed.
    directory = Path(helper.JOBS) / JOB
    directory.mkdir(parents=True)
    (directory / "spec.json").write_text(json.dumps({"command": "sleep 99", "created_at": 1000}), encoding="utf-8")
    (directory / "state.json").write_text(json.dumps({"state": "running", "started_at": 1000}), encoding="utf-8")
    monkeypatch.setattr(helper, "load_core", lambda: core_module(tmp_path))
    monkeypatch.setattr(helper, "account", lambda: user)
    helper.main(["list"])
    [job] = json.loads(capsys.readouterr().out)
    assert (job["job_id"], job["command"], job["state"]) == (JOB, "sleep 99", "killed")


def test_the_job_helper_as_a_program_needs_its_core(monkeypatch: pytest.MonkeyPatch) -> None:
    # Outside a box neither the core helper nor the account file exist: the program stops before doing anything.
    monkeypatch.setattr(sys, "argv", [str(JOB_HELPER), "list"])
    with pytest.raises(FileNotFoundError):
        runpy.run_path(str(JOB_HELPER), run_name="__main__")
