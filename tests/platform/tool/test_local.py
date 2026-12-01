"""Local sessions of the agent tool (ADR-308, 11-agent-access.md section 8.4): `local install|start|list|open` with a
`Local` whose programs, paths, terminal and clock are fakes and an account whose hub answers are scripted (the hub is
mocked; `POST /v1/tasks` is checked for the local body)."""

from __future__ import annotations

import argparse
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_platform import cli, errors, local, ownmac
from agent_platform.errors import PlatformError
from agent_runner.install.layout import Layout
from agent_runner.install.state import write_state
from agent_runner.install.system import System, fetch_url, run_argv
from agent_runner.localsessions import host

DEVICE = "0190f000-0000-7000-8000-0000000000d1"
ORG = "0190f000-0000-7000-8000-0000000000c1"
WG = "0190f000-0000-7000-8000-0000000000b1"
WG2 = "0190f000-0000-7000-8000-0000000000b2"
USER = "0190f000-0000-7000-8000-0000000000e1"
SESSION = "0190f000-0000-7000-8000-0000000000a1"
TASK = "0190f000-0000-7000-8000-000000000001"


@dataclass
class Run:
    codes: dict[str, int] = field(default_factory=dict)
    stdout: str = ""
    calls: list[list[str]] = field(default_factory=list)
    envs: list[Any] = field(default_factory=list)

    def __call__(self, argv: Sequence[str], **options: Any) -> subprocess.CompletedProcess[str]:
        call = list(argv)
        self.calls.append(call)
        self.envs.append(options.get("env"))
        word = next((part for part in call if part in self.codes), None)
        return subprocess.CompletedProcess(call, self.codes.get(word, 0) if word else 0, self.stdout, "")


@dataclass
class State:
    workgroups: dict[str, Any]
    default_wg: str
    devices: dict[str, set[str]]

    def assigned(self, principal: str, wg: str) -> bool:
        return wg in self.devices.get(principal, set())


@dataclass
class Account:
    state: State
    answer: dict[str, Any] = field(default_factory=lambda: {"session": {"session_id": SESSION}})
    user_id: str = USER
    posted: list[Any] = field(default_factory=list)
    orgs: list[str] = field(default_factory=lambda: [ORG])
    roles: dict[str, str] = field(default_factory=dict)

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": org, "role": self.roles.get(org, "admin")} for org in self.orgs]}

    def names(self, org: str) -> Any:
        if org == ORG:
            raise PlatformError("hub_refused")
        return type("Names", (), {"org": "Private"})()

    def org_log(self, _org: str) -> Any:
        return type("Log", (), {"state": self.state})()

    def call(self, method: str, path: str, body: Any) -> dict[str, Any]:
        self.posted.append((method, path, body))
        return self.answer


def account(assigned: set[str] | None = None, default: str = WG) -> Account:
    return Account(State({WG: {}, WG2: {}}, default, {DEVICE: assigned if assigned is not None else {WG}}))


@dataclass
class Mac:
    root: Path
    run: Run = field(default_factory=Run)
    execs: list[list[str]] = field(default_factory=list)
    tty: bool = True
    present: set[str] = field(default_factory=lambda: {"/opt/homebrew/bin/tmux"})
    on_path: dict[str, str] = field(default_factory=lambda: {"claude": "/usr/local/bin/claude"})

    def make(self, enrolled: bool = True) -> local.Local:
        layout = Layout(self.root / "root")
        layout.payload.mkdir(parents=True, exist_ok=True)
        if enrolled:
            write_state(layout.state_file, {"enrolled": True, "device_id": DEVICE})
        system = System(layout=layout, run=run_argv, fetch=fetch_url, env={})
        machine = ownmac.Machine(system)
        return local.Local(
            machine,
            {"HOME": str(self.root / "home"), "PATH": "/usr/bin"},
            run=self.run,
            execv=lambda program, argv: self.execs.append([program, *argv]),
            exists=lambda path: path in self.present,
            which=self.on_path.get,
            uid=os.getuid,
            isatty=lambda: self.tty,
            cwd=lambda: "/work",
            now=lambda: 0.0,
            socket_root=self.root,
            program="/opt/dfx/agent-platform",
        )


@pytest.fixture(autouse=True)
def _sealed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local, "_seal", lambda _account, place, kind, body: {"kind": kind, "place": place, **body})


def test_start_registers_a_local_task_and_starts_claude_code_in_tmux(tmp_path: Path) -> None:
    mac = Mac(tmp_path)
    acc = account()
    result = local.local_start(acc, mac.make(), None, attach=True)  # type: ignore[arg-type]
    assert (result["task_id"] != "", result["session_id"], result["wg_id"]) == (True, SESSION, WG)
    assert result["open"] == f"agent-platform local open {SESSION}"
    method, path, body = acc.posted[0]
    assert (method, path, body["local_session"]) == ("POST", "/v1/tasks", True)
    assert body["placement"] == {"device_id": DEVICE}
    assert body["events"][0]["kind"] == "task.meta"
    assert body["events"][0]["title"].startswith("Local session ")
    socket = str(host.socket_path(os.getuid(), tmp_path))
    created = mac.run.calls[0]
    assert created[:8] == ["/opt/homebrew/bin/tmux", "-S", socket, "new-session", "-d", "-s", f"s-{SESSION}", "-c"]
    # the session ID names Claude Code's transcript, the session's text log (E-46)
    assert created[8:13] == ["/work", "--", "/usr/local/bin/claude", "--session-id", SESSION]
    assert created[13:] == [
        ";", "set-option", "-t", f"=s-{SESSION}:", host.TASK_OPTION, body["task_id"],
        ";", "set-option", "-t", f"=s-{SESSION}:", host.USER_OPTION, USER,
        ";", "set-option", "-t", f"=s-{SESSION}:", "status-right-length", "200",
        ";", "set-option", "-t", f"=s-{SESSION}:", "status-right", "agent.dfx.swiss: connecting ...",
    ]  # fmt: skip
    assert mac.run.envs[0]["HOME"] == str(tmp_path / "home")
    assert mac.execs == [
        ["/opt/homebrew/bin/tmux", "/opt/homebrew/bin/tmux", "-S", socket, "attach-session", "-t", f"=s-{SESSION}"]
    ]


def test_start_without_attach_uses_the_host_claude_and_the_chosen_workgroup(tmp_path: Path) -> None:
    mac = Mac(tmp_path, on_path={})
    acc = account({WG, WG2}, default="0190f000-0000-7000-8000-0000000000bf")
    result = local.local_start(acc, mac.make(), WG2, attach=False)  # type: ignore[arg-type]
    assert result["wg_id"] == WG2
    assert mac.execs == []
    assert mac.run.calls[0][10].endswith("/host/bin/claude")
    with pytest.raises(PlatformError) as refused:
        local.local_start(acc, mac.make(), None, attach=False)  # type: ignore[arg-type]
    assert refused.value.fields.get("reason") == "wg_ambiguous"
    only = account({WG2}, default=WG)
    assert local.local_start(only, mac.make(), None, attach=False)["wg_id"] == WG2  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("setup", "code", "reason"),
    [
        ("not_enrolled", "device_missing", "not_enrolled"),
        ("unassigned", "device_missing", "not_assigned"),
        ("other_wg", "invalid_argument", "wg_not_assigned"),
        ("bad_wg", "invalid_argument", None),
        ("no_tmux", "tmux_missing", None),
        ("tmux_fails", "local_unavailable", "tmux_failed"),
        ("bad_answer", "hub_refused", "response_invalid"),
        ("unsafe", "local_unavailable", "socket_dir_unsafe"),
    ],
)
def test_start_refusals(tmp_path: Path, setup: str, code: str, reason: str | None) -> None:
    mac = Mac(tmp_path)
    acc = account(set() if setup == "unassigned" else None)
    wg = {"other_wg": WG2, "bad_wg": "nope"}.get(setup)
    if setup == "no_tmux":
        mac.present = set()
        mac.on_path = {}
    if setup == "tmux_fails":
        mac.run.codes["new-session"] = 1
    if setup == "bad_answer":
        acc.answer = {"session": None}
    if setup == "unsafe":
        host.socket_path(os.getuid(), tmp_path).parent.mkdir(mode=0o755)
        host.socket_path(os.getuid(), tmp_path).parent.chmod(0o755)
    with pytest.raises(PlatformError) as refused:
        local.local_start(acc, mac.make(enrolled=setup != "not_enrolled"), wg, attach=False)  # type: ignore[arg-type]
    assert refused.value.code == code
    assert code in errors.CODES
    assert refused.value.fields.get("reason") == reason


def test_a_device_of_another_org_is_found(tmp_path: Path) -> None:
    acc = account()
    acc.orgs = ["0190f000-0000-7000-8000-0000000000c9", ORG]
    first = State({}, WG, {})
    states = iter([first, acc.state])
    acc.org_log = lambda _org: type("Log", (), {"state": next(states)})()  # type: ignore[method-assign]
    assert local.local_start(acc, Mac(tmp_path).make(), None, attach=False)["org_id"] == ORG  # type: ignore[arg-type]


def test_list_names_the_local_sessions(tmp_path: Path) -> None:
    mac = Mac(tmp_path)
    mac.run.stdout = "\n".join(
        [f"s-{SESSION} 1 {TASK}", f"s-{SESSION} x {TASK}", "other 0 x", f"s-nope 0 {TASK}", f"s-{SESSION} 0 bad", ""]
    )
    assert local.local_list(mac.make()) == {"sessions": [{"session_id": SESSION, "task_id": TASK, "attached": 1}]}
    mac.run.codes["list-sessions"] = 1
    assert local.local_list(mac.make()) == {"sessions": []}


def test_open_attaches_or_opens_terminal(tmp_path: Path) -> None:
    mac = Mac(tmp_path)
    assert local.local_open(mac.make(), SESSION) == {"session_id": SESSION, "opened": "attached"}
    assert mac.execs[-1][-1] == f"=s-{SESSION}"
    mac.tty = False
    assert local.local_open(mac.make(), SESSION) == {"session_id": SESSION, "opened": "terminal"}
    script = mac.run.calls[-1]
    assert script[0] == local.OSASCRIPT
    assert f'do script "/opt/dfx/agent-platform local open {SESSION}"' in script[2]
    mac.run.codes["has-session"] = 1
    with pytest.raises(PlatformError) as missing:
        local.local_open(mac.make(), SESSION)
    assert missing.value.code == "not_found"
    with pytest.raises(PlatformError):
        local.local_open(mac.make(), "nope")


def test_install_puts_the_icon_on_the_desktop_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mac = Mac(tmp_path, present={"/opt/homebrew/bin/brew"})
    added: list[Any] = []
    monkeypatch.setattr(ownmac, "device_add", lambda *args, **kw: added.append(args))
    acc = account()
    first = local.local_install(acc, mac.make(enrolled=False))  # type: ignore[arg-type]
    icon = tmp_path / "home" / "Desktop" / host.COMMAND_FILE
    assert first == {"icon": str(icon), "done": ["tmux", "device", "icon"]}
    assert mac.run.calls[0] == ["/opt/homebrew/bin/brew", "install", "tmux"]
    assert icon.read_text().endswith("exec /opt/dfx/agent-platform local start --attach\n")
    assert icon.stat().st_mode & 0o777 == 0o755
    mac.present.add("/opt/homebrew/bin/tmux")
    again = local.local_install(acc, mac.make())  # type: ignore[arg-type]
    assert again["done"] == []
    assert len(added) == 1


ORG2 = "0190f000-0000-7000-8000-0000000000c2"


def _installing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Mac, list[Any]]:
    mac = Mac(tmp_path)
    added: list[Any] = []
    monkeypatch.setattr(ownmac, "device_add", lambda _account, _machine, org, wgs: added.append((org, wgs)))
    return mac, added


def test_install_adds_the_mac_to_the_named_org_and_workgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The person is in two organizations (the company and the private one): `--org` and `--wg` name the place."""
    mac, added = _installing(tmp_path, monkeypatch)
    acc = account()
    acc.orgs = [ORG, ORG2]
    local.local_install(acc, mac.make(enrolled=False), ORG2, None)  # type: ignore[arg-type]
    local.local_install(acc, mac.make(enrolled=False), None, WG2)  # type: ignore[arg-type]
    local.local_install(acc, mac.make(enrolled=False), ORG, WG)  # type: ignore[arg-type]
    assert added == [(ORG2, []), (None, [WG2]), (ORG, [WG])]
    with pytest.raises(PlatformError) as refused:
        local.local_install(acc, mac.make(enrolled=False), "nope", None)  # type: ignore[arg-type]
    assert refused.value.code == "invalid_argument"


def test_install_chooses_the_only_fitting_org_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mac, added = _installing(tmp_path, monkeypatch)
    acc = account()
    acc.orgs, acc.roles = [ORG, ORG2], {ORG: "member"}  # only an admin adds a device
    mac.tty = False
    local.local_install(acc, mac.make(enrolled=False))  # type: ignore[arg-type]
    assert added == [(ORG2, [])]


def test_install_asks_for_the_org_in_a_terminal_and_names_them_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac, added = _installing(tmp_path, monkeypatch)
    acc = account()
    acc.orgs = [ORG, ORG2]
    said: list[str] = []
    made = mac.make(enrolled=False)
    made.say, made.ask = said.append, lambda _question: "2"
    local.local_install(acc, made)  # type: ignore[arg-type]
    assert added == [(ORG2, [])]
    assert f"  1. {ORG} ({ORG})\n" in said
    assert f"  2. Private ({ORG2})\n" in said
    made.ask = lambda _question: "7"
    with pytest.raises(PlatformError) as wrong:
        local.local_install(acc, made)  # type: ignore[arg-type]
    assert (wrong.value.fields.get("reason"), wrong.value.fields.get("orgs")) == ("org_ambiguous", [ORG, ORG2])
    # without a terminal (an agent runs the command) the device step names the candidates
    monkeypatch.setattr(ownmac, "device_add", lambda acc_, _machine, org, wgs: ownmac._workgroups(acc_, org, wgs))
    mac.tty = False
    with pytest.raises(PlatformError) as ambiguous:
        local.local_install(acc, mac.make(enrolled=False))  # type: ignore[arg-type]
    assert ambiguous.value.to_json()["orgs"] == [ORG, ORG2]
    assert "--org <org_id>" in str(ambiguous.value.to_json()["next"])


@pytest.mark.parametrize(
    ("brew", "code", "reason"), [(None, "tmux_missing", "no_homebrew"), ("fail", "tmux_missing", "brew_failed")]
)
def test_install_without_tmux_and_homebrew(tmp_path: Path, brew: str | None, code: str, reason: str) -> None:
    mac = Mac(tmp_path, present=set(), on_path={} if brew is None else {"brew": "/x/brew"})
    mac.run.codes["install"] = 1
    with pytest.raises(PlatformError) as refused:
        local.local_install(account(), mac.make())  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields.get("reason")) == (code, reason)


def test_the_commands_are_registered() -> None:
    parser = cli.build_parser()
    for words in (["local", "install"], ["local", "start", "--attach"], ["local", "list"], ["local", "open", SESSION]):
        assert parser.parse_args(words).handler is not None


def test_the_handlers_call_the_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mac = Mac(tmp_path)
    mac.present.add("/opt/homebrew/bin/brew")
    monkeypatch.setattr(local, "local_for", lambda _environ: mac.make())
    context = type("Context", (), {"environ": {}})()
    acc = account()
    args = argparse.Namespace(wg=None, org=None, attach=False, session=SESSION)
    assert local._start(acc, args, context)["session_id"] == SESSION  # type: ignore[arg-type]
    assert local._list(acc, args, context) == {"sessions": []}  # type: ignore[arg-type]
    assert local._open(acc, args, context)["opened"] == "attached"  # type: ignore[arg-type]
    assert local._install(acc, args, context)["icon"].endswith(host.COMMAND_FILE)  # type: ignore[arg-type]


def test_local_for_reads_the_environment(tmp_path: Path) -> None:
    found = local.local_for({"HOME": str(tmp_path)})
    assert found.home == tmp_path
