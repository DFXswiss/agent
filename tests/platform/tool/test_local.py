"""Local sessions of the agent tool (ADR-308 second revision, 11-agent-access.md section 8.4): `local install|start|
bridge|list|open|input` with a `Local` whose programs, paths, terminal and clock are fakes and an account whose hub
answers are scripted. The computer is no device: nothing here enrolls anything or names a placement."""

from __future__ import annotations

import argparse
import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_platform import cli, errors, local, localbridge, localhost
from agent_platform.errors import PlatformError

ORG = "0190f000-0000-7000-8000-0000000000c1"
ORG2 = "0190f000-0000-7000-8000-0000000000c2"
WG = "0190f000-0000-7000-8000-0000000000b1"
WG2 = "0190f000-0000-7000-8000-0000000000b2"
WG9 = "0190f000-0000-7000-8000-0000000000b9"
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


@dataclass
class Account:
    """The person's sign-in; the hub answers `POST /v1/tasks`, the session reads and `.../local`."""

    states: list[str] = field(default_factory=lambda: ["requested", "working"])
    orgs: dict[str, State] = field(default_factory=lambda: {ORG: State({WG: {}, WG2: {}}, WG)})
    user_id: str = USER
    posted: list[Any] = field(default_factory=list)
    refuse: set[str] = field(default_factory=set)

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": org} for org in self.orgs]}

    def org_log(self, org: str) -> Any:
        return type("Log", (), {"state": self.orgs[org]})()

    def names(self, org: str) -> Any:
        if org == ORG:
            raise PlatformError("hub_refused")
        return type("Names", (), {"org": "Private"})()

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.posted.append((method, path, body))
        if path in self.refuse:
            raise PlatformError("hub_refused", hub_error="forbidden")
        if path == "/v1/tasks":
            return {"session": {"session_id": SESSION}}
        if path.endswith("/input"):
            return {"scope_seq": 7}
        if method == "GET":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return {"session": {"session_id": SESSION, "wg_id": WG, "task_id": TASK, "state": state}}
        return {}


@dataclass
class Mac:
    root: Path
    run: Run = field(default_factory=Run)
    execs: list[list[str]] = field(default_factory=list)
    spawned: list[tuple[list[str], Path]] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    tty: bool = True
    bridge: bool = False
    present: set[str] = field(default_factory=lambda: {"/opt/homebrew/bin/tmux"})
    on_path: dict[str, str] = field(default_factory=lambda: {"claude": "/usr/local/bin/claude"})
    answer: str = "1"
    now: list[float] = field(default_factory=lambda: [0.0])
    folder: str = "/work"

    def make(self) -> local.Local:
        def sleep(seconds: float) -> None:
            self.now[0] += seconds

        return local.Local(
            {"HOME": str(self.root / "home"), "PATH": "/usr/bin"},
            run=self.run,
            execv=lambda program, argv: self.execs.append([program, *argv]),
            exists=lambda path: path in self.present,
            which=self.on_path.get,
            uid=os.getuid,
            isatty=lambda: self.tty,
            cwd=lambda: self.folder,
            now=lambda: 0.0,
            sleep=sleep,
            clock=lambda: self.now[0],
            socket_root=self.root,
            program="/opt/dfx/agent-platform",
            ask=lambda _question: self.answer,
            say=self.said.append,
            spawn=lambda argv, log: self.spawned.append((argv, log)),
            bridge_running=lambda _socket: self.bridge,
        )


@pytest.fixture(autouse=True)
def sealed(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    found: list[Any] = []
    monkeypatch.setattr(local, "_seal", lambda _account, place, kind, body: {"kind": kind, "place": place, **body})

    def seal(_account: Any, org: str, _scope: Any, kind: str, body: Any, **extra: str) -> dict[str, Any]:
        event = {"header": {"id": f"e{len(found)}", "kind": kind, "org": org, **extra}, "body": body}
        found.append(event)
        return event

    monkeypatch.setattr(local, "seal", seal)
    monkeypatch.setattr(local, "post_event", lambda _account, _event: 1)
    monkeypatch.setattr(local.orgskills, "used_by", lambda _account, _org, _wg: None)
    return found


def test_a_workgroup_with_a_skill_source_starts_no_local_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-433 section 4: a local session runs the person's own `claude` without the organization's skills, so it is
    not started where a source applies (also an unreadable one); nothing is registered at the hub."""
    asked: list[tuple[str, str]] = []

    def used_by(_account: Any, org: str, wg: str) -> dict[str, Any]:
        asked.append((org, wg))
        return {"origin": "org", "status": "unreadable"}

    monkeypatch.setattr(local.orgskills, "used_by", used_by)
    acc = Account()
    with pytest.raises(PlatformError) as refused:
        local.local_start(acc, Mac(tmp_path).make(), WG, attach=False)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields.get("reason")) == ("local_unavailable", "org_skills")
    assert (asked, acc.posted) == ([(ORG, WG)], [])
    assert ("local_unavailable", "org_skills") in errors.NEXT_FOR_REASON


def test_start_registers_a_local_task_without_device_and_starts_the_bridge(tmp_path: Path) -> None:
    mac = Mac(tmp_path)
    acc = Account()
    result = local.local_start(acc, mac.make(), WG, attach=True)  # type: ignore[arg-type]
    assert (result["session_id"], result["wg_id"], result["org_id"], result["state"]) == (SESSION, WG, ORG, "working")
    method, path, body = acc.posted[0]
    assert (method, path, body["local_session"]) == ("POST", "/v1/tasks", True)
    assert "placement" not in body  # the computer is no device (ADR-308 second revision)
    assert body["events"][0]["kind"] == "task.meta"
    socket = str(localhost.socket_path(os.getuid(), tmp_path))
    created = mac.run.calls[0]
    assert created[:8] == ["/opt/homebrew/bin/tmux", "-S", socket, "new-session", "-d", "-s", f"s-{SESSION}", "-c"]
    assert created[8:13] == ["/work", "--", "/usr/local/bin/claude", "--session-id", SESSION]
    assert created[13:] == [
        ";", "set-option", "-t", f"=s-{SESSION}:", "@dfx_task", body["task_id"],
        ";", "set-option", "-t", f"=s-{SESSION}:", "@dfx_user", USER,
        ";", "set-option", "-t", f"=s-{SESSION}:", "status-right-length", "200",
        ";", "set-option", "-t", f"=s-{SESSION}:", "status-right", "agent.dfx.swiss: connecting ...",
    ]  # fmt: skip
    assert mac.run.envs[0]["HOME"] == str(tmp_path / "home")
    # the bridge is started detached as the person, its log beside the socket
    assert mac.spawned == [(["/opt/dfx/agent-platform", "local", "bridge"], Path(socket).parent / "bridge.log")]
    assert mac.execs == [
        ["/opt/homebrew/bin/tmux", "/opt/homebrew/bin/tmux", "-S", socket, "attach-session", "-t", f"=s-{SESSION}"]
    ]
    assert mac.said == []


def test_a_directory_ending_in_a_semicolon_is_no_command_separator(tmp_path: Path) -> None:
    """tmux reads an argument ending in `;` as the end of a command (review of #399): the directory gets a trailing
    `/`, which names the same directory."""
    mac = Mac(tmp_path, folder="/work/a;")
    local.local_start(Account(), mac.make(), WG, attach=False)  # type: ignore[arg-type]
    assert mac.run.calls[0][7:9] == ["-c", "/work/a;/"]


def test_a_session_the_bridge_does_not_take_says_so_in_the_terminal(tmp_path: Path) -> None:
    mac = Mac(tmp_path, bridge=True)
    acc = Account(states=["requested"])
    result = local.local_start(acc, mac.make(), WG, attach=False)  # type: ignore[arg-type]
    assert result["state"] == "requested"
    assert mac.spawned == []  # a bridge runs already
    assert "NOT connected" in mac.said[0]
    assert mac.now[0] >= local.START_WAIT_S
    acc.refuse = {f"/v1/sessions/{SESSION}"}
    assert local.local_start(acc, mac.make(), WG, attach=False)["state"] == "unknown"  # type: ignore[arg-type]


def test_a_tmux_session_that_does_not_start_fails_the_session_at_once(tmp_path: Path, sealed: list[Any]) -> None:
    mac = Mac(tmp_path)
    mac.run.codes["new-session"] = 1
    acc = Account()
    with pytest.raises(PlatformError) as refused:
        local.local_start(acc, mac.make(), WG, attach=False)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields.get("reason")) == ("local_unavailable", "tmux_failed")
    assert sealed[-1]["body"] == {
        "state": "failed",
        "reason": "agent_start_failed",
        "details": {"local": "not_adopted", "cause": "tmux_failed"},
    }
    assert ("POST", f"/v1/sessions/{SESSION}/local", {"state": "failed", "reason": "agent_start_failed"}) in acc.posted
    acc.refuse = {f"/v1/sessions/{SESSION}/local"}  # the hub ends it after its silence then
    with pytest.raises(PlatformError):
        local.local_start(acc, mac.make(), WG, attach=False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("setup", "code", "reason"),
    [
        ("no_tmux", "tmux_missing", None),
        ("no_claude", "local_unavailable", "claude_missing"),
        ("unsafe", "local_unavailable", "socket_dir_unsafe"),
        ("bad_answer", "hub_refused", "response_invalid"),
    ],
)
def test_start_refusals(tmp_path: Path, setup: str, code: str, reason: str | None) -> None:
    mac = Mac(tmp_path)
    acc = Account()
    if setup == "no_tmux":
        mac.present, mac.on_path = set(), {}
    if setup == "no_claude":
        mac.on_path = {}
    if setup == "unsafe":
        localhost.socket_path(os.getuid(), tmp_path).parent.mkdir(mode=0o755)
        localhost.socket_path(os.getuid(), tmp_path).parent.chmod(0o755)
    if setup == "bad_answer":
        acc.call = lambda method, path, body=None: {"session": None}  # type: ignore[method-assign]
    with pytest.raises(PlatformError) as refused:
        local.local_start(acc, mac.make(), WG, attach=False)  # type: ignore[arg-type]
    assert refused.value.code == code
    assert code in errors.CODES
    assert refused.value.fields.get("reason") == reason


def test_the_workgroup_is_named_or_chosen(tmp_path: Path) -> None:
    """The person is in two organizations (the company and the private one): `--org` and `--wg` name the place,
    otherwise a terminal asks and an agent gets the candidates."""
    mac = Mac(tmp_path)
    acc = Account()
    acc.orgs[ORG2] = State({WG9: {}}, WG9)
    made = mac.make()
    assert local.choose_workgroup(acc, made, None, WG2) == (ORG, WG2)  # type: ignore[arg-type]
    assert local.choose_workgroup(acc, made, ORG, WG2) == (ORG, WG2)  # type: ignore[arg-type]
    assert local.choose_workgroup(acc, made, ORG2, None) == (ORG2, WG9)  # type: ignore[arg-type]
    mac.answer = "2"
    assert local.choose_workgroup(acc, made, None, None) == (ORG2, WG9)  # type: ignore[arg-type]
    assert f"  1. {ORG} ({ORG})\n" in mac.said
    assert f"  2. Private ({ORG2})\n" in mac.said
    for org, wg, reason in (("nope", None, None), (None, "7", None), (ORG2, WG, "wg_not_in_org")):
        with pytest.raises(PlatformError) as refused:
            local.choose_workgroup(acc, made, org, wg)  # type: ignore[arg-type]
        assert refused.value.fields.get("reason") == reason
    mac.answer = "9"
    with pytest.raises(PlatformError) as wrong:
        local.choose_workgroup(acc, made, None, None)  # type: ignore[arg-type]
    assert (wrong.value.fields.get("reason"), wrong.value.fields.get("orgs")) == ("org_ambiguous", [ORG, ORG2])
    mac.tty = False
    with pytest.raises(PlatformError) as ambiguous:
        local.choose_workgroup(acc, mac.make(), None, None)  # type: ignore[arg-type]
    assert ambiguous.value.to_json()["orgs"] == [ORG, ORG2]
    assert "--org <org_id>" in str(ambiguous.value.to_json()["next"])
    with pytest.raises(PlatformError) as none:
        local.choose_workgroup(Account(orgs={}), made, None, None)  # type: ignore[arg-type]
    assert none.value.code == "no_org"


def test_install_puts_only_the_icon_on_the_desktop(tmp_path: Path) -> None:
    mac = Mac(tmp_path, present={"/opt/homebrew/bin/brew"})
    acc = Account()
    first = local.local_install(acc, mac.make())  # type: ignore[arg-type]
    icon = tmp_path / "home" / "Desktop" / localhost.COMMAND_FILE
    assert first == {"icon": str(icon), "org_id": ORG, "wg_id": WG, "done": ["tmux", "icon"]}
    assert mac.run.calls == [["/opt/homebrew/bin/brew", "install", "tmux"]]
    assert icon.read_text().endswith(f"exec /opt/dfx/agent-platform local start --attach --wg {WG}\n")
    assert icon.stat().st_mode & 0o777 == 0o755
    assert acc.posted == []  # nothing is enrolled, nothing is registered at the hub
    mac.present.add("/opt/homebrew/bin/tmux")
    assert local.local_install(acc, mac.make())["done"] == []  # type: ignore[arg-type]
    assert local.local_install(acc, mac.make(), None, WG2)["done"] == ["icon"]  # type: ignore[arg-type]
    # nothing else of the platform is on the computer: removing the icon removes it all
    assert sorted(path.name for path in (tmp_path / "home").rglob("*")) == ["DFX Agent.command", "Desktop"]


@pytest.mark.parametrize(
    ("brew", "code", "reason"), [(None, "tmux_missing", "no_homebrew"), ("fail", "tmux_missing", "brew_failed")]
)
def test_install_without_tmux_and_homebrew(tmp_path: Path, brew: str | None, code: str, reason: str) -> None:
    mac = Mac(tmp_path, present=set(), on_path={} if brew is None else {"brew": "/x/brew"})
    mac.run.codes["install"] = 1
    with pytest.raises(PlatformError) as refused:
        local.local_install(Account(), mac.make())  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.fields.get("reason")) == (code, reason)


def test_list_names_the_local_sessions(tmp_path: Path) -> None:
    mac = Mac(tmp_path)
    mac.run.stdout = "\n".join(
        [f"s-{SESSION} 1 {TASK}", f"s-{SESSION} x {TASK}", "other 0 x", f"s-nope 0 {TASK}", f"s-{SESSION} 0 bad", ""]
    )
    assert local.local_list(mac.make()) == {"sessions": [{"session_id": SESSION, "task_id": TASK, "attached": 1}]}
    mac.run.codes["list-sessions"] = 1
    assert local.local_list(mac.make()) == {"sessions": []}


def test_open_starts_the_bridge_and_attaches_or_opens_terminal(tmp_path: Path) -> None:
    mac = Mac(tmp_path)
    assert local.local_open(mac.make(), SESSION) == {"session_id": SESSION, "opened": "attached"}
    assert mac.execs[-1][-1] == f"=s-{SESSION}"
    assert len(mac.spawned) == 1
    mac.tty, mac.bridge = False, True
    assert local.local_open(mac.make(), SESSION) == {"session_id": SESSION, "opened": "terminal"}
    assert len(mac.spawned) == 1
    script = mac.run.calls[-1]
    assert script[0] == local.OSASCRIPT
    assert f'do script "/opt/dfx/agent-platform local open {SESSION}"' in script[2]
    mac.run.codes["has-session"] = 1
    with pytest.raises(PlatformError) as missing:
        local.local_open(mac.make(), SESSION)
    assert missing.value.code == "not_found"
    with pytest.raises(PlatformError):
        local.local_open(mac.make(), "nope")


def test_input_is_a_text_message_without_keys(sealed: list[Any]) -> None:
    acc = Account()
    result = local.local_input(acc, SESSION, "Run the tests again.")  # type: ignore[arg-type]
    assert (result["scope_seq"], result["task_id"]) == (7, TASK)
    assert sealed[-1]["body"] == {"text": "Run the tests again."}
    for text in ("  ", "stop\x1b", "x" * (local.INPUT_MAX + 1)):
        with pytest.raises(PlatformError) as refused:
            local.local_input(acc, SESSION, text)  # type: ignore[arg-type]
        assert refused.value.fields.get("reason") == "text"
    with pytest.raises(PlatformError):
        local.local_input(acc, "nope", "x")  # type: ignore[arg-type]


def test_the_bridge_command_runs_once_per_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mac = Mac(tmp_path)
    ran: list[Any] = []

    def run(bridge: Any, _sleep: Any) -> int:
        ran.append(bridge)
        return 3

    monkeypatch.setattr(localbridge, "run", run)
    assert local.local_bridge(Account(), mac.make()) == {"bridge": "ended", "ticks": 3}  # type: ignore[arg-type]
    assert ran[0].uid == os.getuid()
    socket = localhost.socket_path(os.getuid(), tmp_path)
    with localbridge.single(socket) as alone:
        assert alone is True
        assert localbridge.running(socket) is True
        assert local.local_bridge(Account(), mac.make()) == {"bridge": "already"}  # type: ignore[arg-type]
    assert localbridge.running(socket) is False


def test_a_session_started_while_the_bridge_ends_is_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of #399: `local start` saw the lock still held by a bridge that had just decided to end, so it started
    none; once the lock is free the bridge finds the person's session and runs again. Another person's session does
    not keep it."""
    mac = Mac(tmp_path)
    ran: list[Any] = []
    listings = [f"s-{SESSION} {TASK} {USER}\n", f"s-{SESSION} {TASK} {ORG}\n"]

    def run(bridge: Any, _sleep: Any) -> int:
        ran.append(bridge)
        # what tmux lists after this round of the bridge: first the person's new session, then another person's
        mac.run.stdout = listings[len(ran) - 1]
        return 2

    monkeypatch.setattr(localbridge, "run", run)
    assert local.local_bridge(Account(), mac.make()) == {"bridge": "ended", "ticks": 4}  # type: ignore[arg-type]
    assert len(ran) == 2
    assert localbridge.running(localhost.socket_path(os.getuid(), tmp_path)) is False


def test_the_commands_are_registered() -> None:
    parser = cli.build_parser()
    for words in (
        ["local", "install", "--org", ORG],
        ["local", "start", "--attach", "--wg", WG],
        ["local", "bridge"],
        ["local", "list"],
        ["local", "open", SESSION],
        ["local", "input", SESSION, "x"],
    ):
        assert parser.parse_args(words).handler is not None


def test_the_handlers_call_the_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mac = Mac(tmp_path)
    monkeypatch.setattr(local, "local_for", lambda _environ: mac.make())
    monkeypatch.setattr(localbridge, "run", lambda bridge, sleep: 1)
    context = type("Context", (), {"environ": {}})()
    acc = Account()
    args = argparse.Namespace(wg=WG, org=None, attach=False, session=SESSION)
    assert local._start(acc, args, context)["session_id"] == SESSION  # type: ignore[arg-type]
    assert local._list(acc, args, context) == {"sessions": []}  # type: ignore[arg-type]
    assert local._open(acc, args, context)["opened"] == "attached"  # type: ignore[arg-type]
    assert local._install(acc, args, context)["wg_id"] == WG  # type: ignore[arg-type]
    assert local._bridge(acc, args, context)["bridge"] == "ended"  # type: ignore[arg-type]


def test_local_for_reads_the_environment(tmp_path: Path) -> None:
    found = local.local_for({"HOME": str(tmp_path)})
    assert found.home == tmp_path
