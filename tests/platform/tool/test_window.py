"""The window of a cloud task (KONZEPT E-51, ADR-484): `window install|new|open|list|log|input` against the hub double,
with a `Local` whose programs, terminal and clock are fakes; at the end the window on a real tmux, and the task going on
when the window and its processes are gone. The task is created, prompted and read through the real code of
`task create`, `task prompt` and `task follow`."""

from __future__ import annotations

import argparse
import io
import os
import pty
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_platform import tasks, window
from agent_platform.account import Account
from agent_platform.commands import Context
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

from .conftest import Tool, wait_for
from .fakes.sessions import add_session, device_event, state_of
from .hubfake import HubFake, User
from .seeding import assign_device, new_task, reader

TMUX = "/opt/homebrew/bin/tmux"
PROGRAM = "/opt/dfx/agent-platform"


@dataclass
class Mac:
    """The person's computer: the programs it runs (`codes` per tmux command word), what it typed and was told."""

    root: Path
    codes: dict[str, int] = field(default_factory=dict)
    stdout: str = ""
    calls: list[list[str]] = field(default_factory=list)
    execs: list[list[str]] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    answers: list[Any] = field(default_factory=list)
    """Lines typed in the terminal; an exception class is raised instead (EOFError: Ctrl-D, KeyboardInterrupt:
    Ctrl-C), a function is called with this computer, and EOFError is raised when nothing is left."""
    tty: bool = True
    present: set[str] = field(default_factory=lambda: {TMUX})
    slept: list[float] = field(default_factory=list)
    killed: list[tuple[int, int]] = field(default_factory=list)
    gone: set[int] = field(default_factory=set)
    """Processes that ended before the signal (`ProcessLookupError`)."""

    def make(self) -> window.Local:
        def ask(question: str) -> str:
            self.said.append(question)
            answer = self.answers.pop(0) if self.answers else EOFError
            if isinstance(answer, type):
                raise answer
            if callable(answer):
                answer(self)
            return str(answer)

        def run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
            self.calls.append(list(argv))
            word = next((part for part in argv if part in self.codes), None)
            return subprocess.CompletedProcess(argv, self.codes[word] if word else 0, self.stdout, "")

        def kill(pid: int, number: int) -> None:
            if pid in self.gone:
                raise ProcessLookupError(pid)
            self.killed.append((pid, number))

        return window.Local(
            {"HOME": str(self.root / "home"), "PATH": "/usr/bin"},
            run=run,
            execv=lambda program, argv: self.execs.append([program, *argv]),
            exists=lambda path: path in self.present,
            which=lambda _name: None,
            isatty=lambda: self.tty,
            now=lambda: 0.0,
            sleep=self.slept.append,
            socket_root=self.root,
            program=PROGRAM,
            ask=ask,
            say=self.said.append,
            kill=kill,
        )

    @property
    def private(self) -> Path:
        return self.root / f"dfx-agent-{os.getuid()}"

    @property
    def socket(self) -> str:
        return str(self.private / "window")

    def text(self) -> str:
        return "".join(self.said)


def signed_in(tool: Tool) -> Account:
    """The paired account of the tool's computer, as a command opens it."""
    return Context(tool.env, io.StringIO()).account(argparse.Namespace())


def chat(tool: Tool, task: str) -> list[str]:
    return [event["body"]["text"] for event in tool.run("task", "show", "--task", task)[1]["events"]]


@dataclass
class Cut:
    """Calls of the account to paths that contain `part` fail with `hub_unreachable` while `times` is above 0."""

    account: Account
    part: str
    times: int = 1
    method: str = ""

    def __post_init__(self) -> None:
        real = self.account.call

        def call(method: str, path: str, body: Any = None) -> dict[str, Any]:
            if self.times > 0 and self.part in path and method.startswith(self.method):
                self.times -= 1
                raise PlatformError("hub_unreachable")
            return real(method, path, body)

        self.account.call = call  # type: ignore[method-assign]


BURST = window.burst
"""The real check for a paste (`test_a_paste_is_one_text`); the other tests type line by line."""


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(window, "FOLLOW_WAIT_S", 0)
    monkeypatch.setattr(window, "burst", lambda descriptor=0: False)


def closed(mac: Mac) -> None:
    """The terminal goes away: no terminal any more, and the input ends."""
    mac.tty = False
    raise EOFError


# --- the program on the desktop ---


def test_install_puts_the_program_on_the_desktop(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    mac = Mac(tmp_path)
    account_ = signed_in(tool)
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    first = window.window_install(account_, mac.make(), None, None)
    path = tmp_path / "home" / "Desktop" / "DFX Cloud Task.command"
    assert (first["program"], first["wg_id"], first["done"]) == (str(path), wg, ["icon"])
    text = path.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n# DFX Cloud Task:")
    assert text.endswith(f"\nexec {PROGRAM} window new --wg {wg}\n")
    assert stat.S_IMODE(path.stat().st_mode) == 0o755
    # nothing else on the computer: no device, no service, no program run
    assert mac.calls == []
    assert window.window_install(account_, mac.make(), None, wg)["done"] == []
    path.write_text("changed", encoding="utf-8")
    assert window.window_install(account_, mac.make(), None, wg)["done"] == ["icon"]
    # without tmux it comes from Homebrew, and only that
    mac.present = {"/opt/homebrew/bin/brew"}
    assert window.window_install(account_, mac.make(), None, wg)["done"] == ["tmux"]
    assert mac.calls == [["/opt/homebrew/bin/brew", "install", "tmux"]]
    mac.codes["install"] = 1
    with pytest.raises(PlatformError) as failed:
        window.window_install(account_, mac.make(), None, wg)
    assert (failed.value.code, failed.value.fields["reason"]) == ("tmux_missing", "window_brew_failed")
    assert "`agent-platform window install` again" in str(failed.value.to_json()["next"])
    mac.present = set()
    with pytest.raises(PlatformError) as missing:
        window.window_install(account_, mac.make(), None, wg)
    assert (missing.value.code, missing.value.fields["reason"]) == ("tmux_missing", "window_no_homebrew")
    assert "local install" not in str(missing.value.to_json()["next"])
    # with several organizations the question names this program, not local sessions
    assert tool.run("org", "create", "--name", "Acme")[0] == 0
    asked = Mac(tmp_path, answers=["1"])
    chosen = window.window_install(signed_in(tool), asked.make(), None, None)
    assert "Which one are new tasks of the DFX Cloud Task program for?" in asked.text()
    assert "local sessions" not in asked.text()
    assert chosen["org_id"] in hub.orgs


LSOF = "/usr/sbin/lsof"


def test_install_ends_what_the_local_session_left(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """ADR-484 (the local session is removed): `window install` removes the old icon `DFX Agent.command` - only that
    file -, ends the old tmux server of local sessions with the Claude Code in it and the process holding the old
    bridge's lock, says each in words, and touches neither the windows' own server nor another file."""
    mac = Mac(tmp_path)
    mac.private.mkdir(mode=0o700)
    old_server, lock = str(mac.private / "tmux"), str(mac.private / "bridge.lock")
    mac.present |= {old_server, lock, LSOF}
    mac.stdout = f"4242\n{os.getpid()}\nnot-a-pid\n"  # the bridge, this process (never signalled), noise
    desktop = tmp_path / "home" / "Desktop"
    desktop.mkdir(parents=True)
    (desktop / "DFX Agent.command").write_text("#!/bin/sh\nexec agent-platform local start --attach\n")
    (desktop / "DFX Agent copy.command").write_text("kept")
    account_ = signed_in(tool)
    done = window.window_install(account_, mac.make(), None, None)
    assert done["ended"] == ["icon", "local_sessions", "bridge:4242"]
    assert sorted(path.name for path in desktop.iterdir()) == ["DFX Agent copy.command", "DFX Cloud Task.command"]
    assert mac.calls == [[TMUX, "-S", old_server, "kill-server"], [LSOF, "-t", "--", lock]]
    assert mac.killed == [(4242, signal.SIGTERM)]
    said = mac.text()
    assert 'Removed the old icon "DFX Agent" from the desktop: DFX Cloud Task.command replaces it.' in said
    assert 'Ended the local sessions of the old "DFX Agent" on this computer' in said
    assert "Ended the old bridge of the local sessions (process 4242)." in said
    # nothing left: no server (tmux says so), the bridge gone already, no lock; a link named like the icon goes, its
    # target and a directory of that name stay
    target = tmp_path / "elsewhere.command"
    target.write_text("kept")
    (desktop / "DFX Agent.command").symlink_to(target)
    mac.codes["kill-server"] = 1
    mac.gone = {4242}
    mac.said.clear()
    assert window.window_install(account_, mac.make(), None, None)["ended"] == ["icon"]
    assert target.read_text() == "kept"
    (desktop / "DFX Agent.command").mkdir()
    mac.present -= {lock}
    assert window.window_install(account_, mac.make(), None, None)["ended"] == []
    assert (desktop / "DFX Agent.command").is_dir()
    assert mac.killed == [(4242, signal.SIGTERM)]


def test_install_trusts_no_private_directory_another_account_could_have_prepared(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In `/tmp` another account may create the private directory first: open to others, as a link or unreadable, its
    server and its lock (a link to a file many processes hold open) are not trusted - nothing is ended, and the window
    says why. A missing directory holds nothing of an old installation."""
    mac = Mac(tmp_path)
    account_ = signed_in(tool)
    mac.present |= {str(mac.private / "tmux"), str(mac.private / "bridge.lock"), LSOF}
    mac.stdout = "4242\n"
    assert window.window_install(account_, mac.make(), None, None)["ended"] == []  # no directory: nothing to end
    assert "Left" not in mac.text()
    mac.private.mkdir(mode=0o755)
    mac.private.chmod(0o755)
    assert window.window_install(account_, mac.make(), None, None)["ended"] == []
    mac.private.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    mac.private.symlink_to(elsewhere)
    assert window.window_install(account_, mac.make(), None, None)["ended"] == []
    mac.private.unlink()
    mac.private.mkdir(mode=0o700)
    real_lstat = os.lstat

    def unreadable(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if isinstance(path, (str, os.PathLike)) and Path(path) == mac.private:
            raise PermissionError(13, "Permission denied", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", unreadable)
    assert window.window_install(account_, mac.make(), None, None)["ended"] == []
    monkeypatch.undo()
    assert mac.calls == []
    assert mac.killed == []
    assert mac.text().count(f"Left {mac.private} alone: it is not this account's private directory") == 3


@dataclass
class Places:
    """An account's organizations and their workgroups, as `choose_workgroup` reads them (the names of the company
    organization cannot be read)."""

    orgs: dict[str, list[str]]

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": org} for org in self.orgs]}

    def org_log(self, org: str) -> Any:
        return argparse.Namespace(state=argparse.Namespace(default_wg=self.orgs[org][0]))

    def names(self, org: str) -> Any:
        if org == next(iter(self.orgs)):
            raise PlatformError("hub_refused")
        return argparse.Namespace(org="Private")


def test_the_workgroup_is_named_or_chosen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The person is in two organizations (the company and the private one): `--org` and `--wg` name the place,
    otherwise a terminal asks and an agent gets the candidates (moved here from the removed `local install`)."""
    company, private, company_wg, other_wg, private_wg = (uuid7() for _ in range(5))
    places = Places({company: [company_wg, other_wg], private: [private_wg]})
    monkeypatch.setattr(window, "find_org", lambda _account, wg: company if wg in (company_wg, other_wg) else private)
    account_ = places  # stands in for the account: only what `choose_workgroup` reads
    mac = Mac(tmp_path)
    made = mac.make()
    assert window.choose_workgroup(account_, made, None, other_wg) == (company, other_wg)  # type: ignore[arg-type]
    assert window.choose_workgroup(account_, made, company, other_wg) == (company, other_wg)  # type: ignore[arg-type]
    assert window.choose_workgroup(account_, made, private, None) == (private, private_wg)  # type: ignore[arg-type]
    mac.answers = ["2"]
    assert window.choose_workgroup(account_, mac.make(), None, None) == (private, private_wg)  # type: ignore[arg-type]
    assert f"  1. {company} ({company})\n" in mac.said
    assert f"  2. Private ({private})\n" in mac.said
    for org, wg, reason in (("nope", None, None), (None, "7", None), (private, company_wg, "wg_not_in_org")):
        with pytest.raises(PlatformError) as refused:
            window.choose_workgroup(account_, made, org, wg)  # type: ignore[arg-type]
        assert refused.value.fields.get("reason") == reason
    mac.answers = ["9"]
    with pytest.raises(PlatformError) as wrong:
        window.choose_workgroup(account_, mac.make(), None, None)  # type: ignore[arg-type]
    assert (wrong.value.fields.get("reason"), wrong.value.fields.get("orgs")) == ("org_ambiguous", [company, private])
    mac.tty = False
    with pytest.raises(PlatformError) as ambiguous:
        window.choose_workgroup(account_, mac.make(), None, None)  # type: ignore[arg-type]
    assert ambiguous.value.to_json()["orgs"] == [company, private]
    assert "`agent-platform window install` asks" in str(ambiguous.value.to_json()["next"])
    with pytest.raises(PlatformError) as none:
        window.choose_workgroup(Places({}), made, None, None)  # type: ignore[arg-type]
    assert none.value.code == "no_org"


def test_local_for_reads_the_environment(tmp_path: Path) -> None:
    found = window.local_for({"HOME": str(tmp_path)})
    assert (found.home, found.private.name) == (tmp_path, f"dfx-agent-{os.getuid()}")


# --- a new task ---


def test_new_asks_for_the_text_and_creates_a_normal_task(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    mac = Mac(tmp_path, answers=["", "Fix the login bug\\", "with details"], codes={"has-session": 1})
    result = window.window_new(signed_in(tool), mac.make(), None, None)
    task = result["task_id"]
    # the text is the task (its title) and its first prompt, exactly as with `task create`
    assert result["title"] == "Fix the login bug"
    assert chat(tool, task) == ["Fix the login bug\nwith details"]
    row = hub.tasks[task]["task"]
    assert (row["state"], row["placement"]) == ("scheduling", None)
    assert "Task created: Fix the login bug" in mac.text()
    # its window: this terminal becomes the tmux client of one attached `new-session` with the text log above and the
    # prompt line below; `destroy-unattached` in the same chain
    name = f"w-{task}"
    assert mac.calls == [[TMUX, "-S", mac.socket, "has-session", "-t", f"={name}"]]
    (created,) = mac.execs
    assert created[:8] == [TMUX, TMUX, "-S", mac.socket, "new-session", "-s", name, "--"]
    assert created[8:12] == [PROGRAM, "window", "log", task]
    assert [";", "split-window", "-v", "-l", "6", "-t", f"={name}:", "--", PROGRAM, "window", "input", task] == (
        created[12:24]
    )
    assert created[24:] == [
        ";", "set-option", "-t", f"={name}:", "remain-on-exit", "on",
        ";", "set-option", "-t", f"={name}:", "status-right", f"agent.dfx.swiss task {task[:8]}",
        ";", "set-option", "-t", f"={name}:", "destroy-unattached", "on",
    ]  # fmt: skip
    assert (result["window"], result["opened"]) == (name, "attached")
    # a text given on the command line is not asked for; an input that ends without a text creates nothing
    given = Mac(tmp_path)
    assert chat(tool, window.window_new(signed_in(tool), given.make(), None, "Second")["task_id"]) == ["Second"]
    assert given.said[0].startswith("Task created")
    with pytest.raises(PlatformError) as ended:
        window.window_new(signed_in(tool), Mac(tmp_path, answers=[" "]).make(), None, None)
    assert (ended.value.code, ended.value.fields["reason"]) == ("invalid_argument", "text")
    assert len(hub.tasks) == 2


def test_a_lost_answer_is_looked_up_never_sent_twice(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    account_ = signed_in(tool)
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    calls: list[str] = []
    original = account_.call

    def creating(method: str, path: str, body: Any = None) -> dict[str, Any]:
        if (method, path) == ("POST", "/v1/tasks"):
            calls.append(path)
            if len(calls) == 1:
                original(method, path, body)  # created at the hub, but the answer is lost
                raise PlatformError("hub_unreachable")
        return original(method, path, body)

    account_.call = creating  # type: ignore[method-assign]
    # the first lookup gets no answer either, the second finds the task
    Cut(account_, "/v1/tasks/", times=1, method="GET")
    mac = Mac(tmp_path, answers=["", ""])
    created = window._create(account_, mac.make(), wg, "Lost answer")
    assert calls == ["/v1/tasks"]  # sent once
    assert created == {"task_id": created["task_id"], "wg_id": wg, "title": "Lost answer"}
    assert chat(tool, created["task_id"]) == ["Lost answer"]
    assert "Creating the task did not finish: agent.dfx.swiss is not reachable" in mac.text()
    assert "Whether the task was created is not known yet: agent.dfx.swiss is not reachable" in mac.text()
    # not created at all: the lookup does not find it, and it is sent again (the same task ID)
    account_ = signed_in(tool)
    Cut(account_, "/v1/tasks", times=1, method="POST")
    again = window._create(account_, Mac(tmp_path, answers=[""]).make(), wg, "Sent again")
    assert chat(tool, again["task_id"]) == ["Sent again"]
    assert hub.tasks[again["task_id"]]["task"]["state"] == "scheduling"
    # without a terminal, or for a refusal, it ends with the error
    account_ = signed_in(tool)
    Cut(account_, "/v1/tasks", times=1, method="POST")
    with pytest.raises(PlatformError) as unattended:
        window._create(account_, Mac(tmp_path, tty=False).make(), wg, "No terminal")
    assert unattended.value.code == "hub_unreachable"
    hub.no_device.add(wg)
    mac = Mac(tmp_path)
    with pytest.raises(PlatformError) as refused:
        window._create(signed_in(tool), mac.make(), wg, "Refused")
    assert refused.value.code == "no_device"
    assert "refused it: no_device" in mac.text()


# --- the window ---


def test_open_any_readable_task_and_several_side_by_side(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    other, _bob, _org, wg = reader(tool, hub, tmp_path)
    task = new_task(tool, wg, "Created in the browser")  # a task not created by the program
    mac = Mac(tmp_path)
    opened = window.window_open(signed_in(other), mac.make(), task)  # on another person's computer that may read it
    assert opened == {"task_id": task, "window": f"w-{task}", "opened": "attached"}
    assert [call[3] for call in mac.calls] == ["has-session"]  # a window of it runs: attached again, not created
    attach = [TMUX, TMUX, "-S", mac.socket, "attach-session", "-t", f"=w-{task}"]
    assert mac.execs == [[*attach, ";", "set-option", "-t", f"=w-{task}:", "destroy-unattached", "on"]]
    second = new_task(tool, wg, "Another one")
    window.window_open(signed_in(tool), mac.make(), second)
    assert [argv[6] for argv in mac.execs] == [f"={'w-' + task}", f"={'w-' + second}"]
    # without a terminal a Terminal window opens and runs `window open`
    lone = Mac(tmp_path, tty=False, present={TMUX, window.OSASCRIPT})
    assert window.window_open(signed_in(tool), lone.make(), task)["opened"] == "terminal"
    assert lone.calls[0][0] == window.OSASCRIPT
    assert f'do script "{PROGRAM} window open {task}"' in lone.calls[0][2]
    # no terminal and no Terminal app: the command that opens it, nothing run
    linux = Mac(tmp_path, tty=False)
    found = window.window_open(signed_in(tool), linux.make(), task)
    assert (found["opened"], found["open"], linux.calls) == ("none", f"{PROGRAM} window open {task}", [])
    # a task that is not readable; not a task ID
    with pytest.raises(PlatformError) as unknown:
        window.window_open(signed_in(tool), mac.make(), uuid7())
    assert unknown.value.fields["hub_error"] == "not_found"
    with pytest.raises(PlatformError):
        window.window_open(signed_in(tool), mac.make(), "not-a-task")


def test_list_names_the_windows_of_this_computer(tmp_path: Path) -> None:
    task = uuid7()
    mac = Mac(tmp_path, stdout=f"w-{task} 1\ns-{task} 0\nw-x 0\nw-{task} n\n\nother\n")
    assert window.window_list(mac.make()) == {"windows": [{"task_id": task, "attached": 1}]}
    assert mac.calls == [[TMUX, "-S", mac.socket, "list-sessions", "-F", "#{session_name} #{session_attached}"]]
    assert window.window_list(Mac(tmp_path, codes={"list-sessions": 1}, stdout="x").make()) == {"windows": []}


# --- the text log ---


def test_log_shows_the_text_log_from_its_beginning_and_live(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg, "Fix the login bug")
    session = add_session(hub, task, device=device)
    place = {"wg": wg, "task": task, "session": session}
    question, push = uuid7(), uuid7()
    output = {"message_id": "m1", "role": "assistant", "text": "Done.\x1b[2J It works.", "turn": 1}
    for kind, body in (
        ("session.output", output),
        ("session.tool", {"tool_use_id": "t1", "name": "Read", "input_summary": "a.py", "input": "{}",
                          "result_summary": "ok", "is_error": False, "duration_ms": 3}),
        ("session.tool", {"tool_use_id": "t2", "name": "Edit", "input_summary": "b.py", "input": "{}",
                          "result_summary": "no such file\nmore", "is_error": True, "duration_ms": 3}),
        ("session.file", {"path": "b.py", "op": "delete", "sha256": None, "size": None}),
        ("operation.params", {"operation_id": question, "type": "human.question", "params": {"question": "Which DB?"}}),
        ("operation.params", {"operation_id": push, "type": "github.push", "params": {"repo": "a/b"}}),
        ("operation.params", {"operation_id": uuid7(), "type": "task.set_title", "params": "x"}),
        ("operation.result", {"operation_id": push, "status": "failed", "error": {"code": "conflict"}}),
        ("operation.result", {"operation_id": question, "status": "succeeded", "result": {}}),
        ("session.status", {"state": "failed", "reason": "agent_start_failed"}),
        ("session.status", {"state": "idle"}),
        ("session.status", {"state": "waiting", "waiting_for": "github_connection"}),
        ("session.error", {"code": "gateway_route"}),
        ("workvm.run", {"kind": "exec", "state": "running", "command": "pytest"}),
        ("workvm.state", {"state": "created", "workvm_id": "wvm-00000001"}),
        ("session.hook", {"decision": "allow"}),
    ):  # fmt: skip
        # an operation's events name it in their header (`ref`)
        ref = {"ref": str(body["operation_id"])} if kind.startswith("operation.") else {}
        device_event(hub, account, device, kind, body, **place, **ref)
    tool.run("task", "prompt", "--task", task, "--text", "Use PostgreSQL.")
    mac = Mac(tmp_path)
    result = window.window_log(signed_in(tool), mac.make(), task, rounds=2)
    text = mac.text()
    assert result["rounds"] == 2
    assert text.startswith(f"Task {task} on agent.dfx.swiss. The session runs there")
    lines = [
        "] Ada wrote:\nFix the login bug\n",  # the name also for the reader (the owner's rule for the window: no "You")
        "] Claude:\nDone.[2J It works.\n",  # the escape character is gone: nothing acts on the person's terminal
        "]   Read a.py\n",
        "]   Edit b.py - FAILED: no such file\n",
        "]   file delete b.py\n",
        "] ? human.question - the session asks a person:\nWhich DB?\n",
        "]   operation github.push\n",
        "]   operation task.set_title\n",
        "]   operation github.push failed (conflict)\n",
        "]   operation human.question succeeded\n",
        "] ! session failed (agent_start_failed)\n",
        "]   session idle\n",
        "] ! an operation waits for github_connection: see the task in the browser\n",
        "] ! the session reported an error: gateway_route\n",
        "]   work VM exec running pytest\n",
        "]   work VM created wvm-00000001\n",
        "] Ada wrote:\nUse PostgreSQL.\n",
    ]
    positions = [text.find(line) for line in lines]
    assert -1 not in positions, [line for line, at in zip(lines, positions, strict=True) if at < 0]
    assert positions == sorted(positions)  # in the order of the log, from its beginning
    assert "allow" not in text  # hook records are left out
    # the situation is said once, not again while it does not change
    assert text.count("== The task waits for a place to run (task_waiting)") == 1
    # live: what arrives later is shown in the next read
    mac.said.clear()
    tool.run("task", "prompt", "--task", task, "--text", "And a test.")
    window.window_log(signed_in(tool), mac.make(), task, rounds=1)
    assert "And a test." in mac.text()


def test_log_names_other_people_and_what_it_cannot_open(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    other, bob, org, wg = reader(tool, hub, tmp_path)
    task = new_task(tool, wg, "Written by the owner")
    mac = Mac(tmp_path)
    window.window_log(signed_in(other), mac.make(), task, rounds=1)
    assert "wrote:\nWritten by the owner" in mac.text()
    assert "Ada wrote:\nWritten by the owner" in mac.text()
    assert "You wrote" not in mac.text()
    view = window.View(signed_in(other), org)
    assert view.who(bob.id) == "Bob"  # the reader by name too (the owner's rule for the window: no "You")
    unknown = uuid7()
    assert view.who(unknown) == f"author {unknown[:8]}"  # nobody of the org: only then an ID
    assert view.who(account.id) == "Ada"
    # names that cannot be read: the author's short ID
    broken = window.View(signed_in(other), uuid7())
    assert broken.who(account.id) == f"author {account.id[:8]}"
    assert window.render(view, {"kind": "prompt", "ts": "", "locked": True}) == (
        "[] (a prompt this computer cannot open: the workgroup key is missing here)\n"
    )
    files = {"kind": "prompt", "ts": "2026-12-02T10:00:00.000Z", "author": bob.id,
             "body": {"text": "See the file.", "attachments": [{"object": "x"}]}}  # fmt: skip
    shown = window.render(view, files)
    when = window.clock("2026-12-02T10:00:00.000Z")  # the computer's local time, as the window's own lines
    assert shown == f"\n[{when}] Bob wrote (1 file(s) attached, see the browser):\nSee the file.\n\n"


def test_times_are_the_local_time_of_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Europe/Zurich")
    time.tzset()
    try:
        assert window.clock("2026-12-02T10:00:00.000Z") == "11:00:00"
        assert window.clock("2026-07-02T10:00:00.000Z") == "12:00:00"
    finally:
        monkeypatch.undo()
        time.tzset()
    assert window.clock("not a time") == ""
    assert window.clock(None) == ""


def test_log_says_every_situation_in_words(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    task = new_task(tool, wg, "Situations")
    row = hub.tasks[task]["task"]
    expected = [
        ({"state": "scheduling", "state_reason": "capacity_exhausted"}, None,
         "The task waits for a place to run (capacity_exhausted): All devices are busy"),
        ({"state": "starting", "state_reason": None}, None, "The session is starting in its work VM."),
        ({"state": "working"}, None, "The session works."),
        ({"state": "idle"}, {"task_id": task, "category": "needs_decision", "reason": "question"},
         "The session waits for an answer of a person: write it below"),
        ({"state": "idle"}, {"task_id": task, "category": "needs_decision", "reason": "approval"},
         "The session waits for an answer of a person: write it below (/approve or /decline for an approval)."),
        ({"state": "idle"}, {"task_id": task, "category": "needs_decision", "reason": "merge"},
         "The session finished its turn; its pull request waits for the merge."),
        ({"state": "working"}, {"task_id": task, "category": "needs_decision", "reason": "quota_choice"},
         f"The session waits for model quota; a person may let it go on with DFX access (agent-platform task"
         f" model-consent --task {task}), otherwise it goes on by itself when the quota is back."),
        ({"state": "idle"}, {"task_id": task, "category": "needs_decision", "reason": "assigned"},
         "The task waits for the person it is assigned to."),
        ({"state": "working"}, {"task_id": task, "category": "blocked", "reason": "quota_wait"},
         "The session waits for model quota and goes on by itself when the quota is back."),
        ({"state": "working"}, {"task_id": task, "category": "needs_decision", "reason": "github_connection"},
         "The task waits for a decision of a person (github_connection); the browser shows which."),
        ({"state": "idle"}, {"task_id": task, "category": "blocked", "reason": "operation_refused"},
         "The task is stuck (operation_refused): somebody must push it; the browser shows what."),
        # the record of another task, and a record that needs nobody, say nothing of their own
        ({"state": "idle"}, {"task_id": uuid7(), "category": "needs_decision", "reason": "question"},
         "The session finished its turn and waits for the next prompt."),
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "idle"},
         "The session finished its turn and waits for the next prompt."),
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "unstarted"},
         "Nobody has started an agent on this task yet; a prompt written below starts it."),
        ({"state": "idle"}, None, "The session finished its turn and waits for the next prompt."),
        ({"state": "failed", "state_reason": "model_access_unavailable"}, None,
         "The session failed (model_access_unavailable): Connect the model access"),
        ({"state": "failed", "state_reason": None}, None,
         "The session failed (no reason given): Send the prompt again"),
        ({"state": "closed"}, {"task_id": task, "category": "needs_decision"},
         "The task is closed. A prompt written below opens it again."),
        ({"state": "closed"}, None, "The task is closed. A prompt written below opens it again."),
    ]  # fmt: skip
    for fields, attention, said in expected:
        row.update(fields)
        hub.tasks[task]["attention"] = attention
        mac = Mac(tmp_path)
        window.window_log(signed_in(tool), mac.make(), task, rounds=1)
        assert f"== {said}" in mac.text(), (fields, mac.text())
    # a start that has waited on its device for more than ten minutes is named as stuck, with the step of `diagnose`
    row.update(state="starting")
    stuck = {"session_id": uuid7(), "state": "agent_starting", "created_at": "2026-01-01T00:00:00.000Z"}
    hub.tasks[task]["sessions"] = [{"session": stuck, "transitions": []}]
    mac = Mac(tmp_path)
    window.window_log(signed_in(tool), mac.make(), task, rounds=1)
    assert "== The session's start is stuck: The task's session has waited on its device" in mac.text()


def test_log_says_when_the_hub_is_unreachable_and_back(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    task = new_task(tool, wg, "Unreachable")
    account_ = signed_in(tool)
    Cut(account_, "/events", times=2)
    mac = Mac(tmp_path)
    window.window_log(account_, mac.make(), task, rounds=3)
    text = mac.text()
    unreachable = "== agent.dfx.swiss is not reachable (network or hub). The session goes on there; this window tries"
    assert text.count(unreachable) == 1  # said once while it lasts, with the time
    assert mac.slept == [window.RETRY_S, window.RETRY_S]
    assert text.index(unreachable) < text.index("Unreachable") < text.index("== The task waits for a place to run")
    # a refusal says what was refused, from the closed lists only
    hub.hooks[("GET", f"/v1/tasks/{task}")] = lambda _body, _request: (403, {"error": "forbidden"})
    mac = Mac(tmp_path)
    window.window_log(signed_in(tool), mac.make(), task, rounds=1)
    assert "== agent.dfx.swiss refused it: hub_refused (forbidden)." in mac.text()
    with pytest.raises(PlatformError):
        window.window_log(signed_in(tool), mac.make(), "x", rounds=1)
    # Ctrl-C in the log pane is said in words, and the log goes on
    del hub.hooks[("GET", f"/v1/tasks/{task}")]
    account_ = signed_in(tool)
    real = account_.call
    pressed = [True]

    def interrupted(method: str, path: str, body: Any = None) -> dict[str, Any]:
        if pressed and "/events" in path:
            pressed.clear()
            raise KeyboardInterrupt
        return real(method, path, body)

    account_.call = interrupted  # type: ignore[method-assign]
    mac = Mac(tmp_path)
    assert window.window_log(account_, mac.make(), task, rounds=2)["rounds"] == 2
    assert window.INTERRUPTED in mac.text()
    assert "Unreachable" in mac.text()


def test_problem_words() -> None:
    assert window.problem(PlatformError("hub_refused", reason="response_invalid")).startswith(
        "agent.dfx.swiss refused it: hub_refused (response_invalid)."
    )
    assert window.problem(PlatformError("no_device")).startswith("agent.dfx.swiss refused it: no_device. No ")
    # the next step written for a reason of the code, as every command of the tool says it
    reasoned = window.problem(PlatformError("no_device", reason="session_not_running"))
    assert reasoned.startswith("agent.dfx.swiss refused it: no_device (session_not_running). The session runs on")
    assert reasoned.endswith("The session runs on no device now; start it again (`agent-platform task prompt`) and run "
                             "the command again.")  # fmt: skip
    # an error of this computer is no refusal of the hub
    assert window.problem(PlatformError("state_damaged")).startswith("This computer stopped it: state_damaged. ")
    assert window.problem(PlatformError("invalid_argument")).startswith("This computer stopped it: invalid_argument.")
    # the hub's own code makes it the hub's refusal, also for a code the tool raises itself otherwise
    unknown_key = window.problem(PlatformError("not_paired", hub_error="key_unknown"))
    assert unknown_key.startswith("agent.dfx.swiss refused it: not_paired (key_unknown). ")


# --- the prompt line ---


def test_a_prompt_of_the_window_is_the_prompt_of_task_prompt(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    task = new_task(tool, wg, "Prompted")
    too_long = "x" * (tasks.PROMPT_MAX + 1)
    answers = ["Run the tests\\", "again.", "", "/approve", too_long, "", "/decline Not now.", "/help"]
    mac = Mac(tmp_path, answers=answers, tty=False)
    assert window.window_input(signed_in(tool), mac.make(), task) == {"task_id": task, "sent": 3}
    # a text longer than a prompt may be is said at once and not kept (the empty line after it sends nothing)
    assert f"NOT sent: the text has {tasks.PROMPT_MAX + 1} characters, a prompt at most {tasks.PROMPT_MAX}." in (
        mac.text()
    )
    # the same `prompt` events on the same route as `task prompt` and the browser's composer, in order
    assert chat(tool, task) == ["Prompted", "Run the tests\nagain.", "Approved.", "Declined.\n\nNot now."]
    shown = tool.run("task", "show", "--task", task)[1]["events"]
    assert {event["kind"] for event in shown} == {"prompt"}
    assert {event["author"] for event in shown} == {account.id}
    # queued as every prompt: the window does not claim to be first
    assert mac.text().count("Sent. The session takes it after the prompts that wait before it, as every prompt") == 3
    assert "position" not in mac.text()
    assert f"agent-platform task queue --task {task} lists them" in mac.text()
    assert mac.text().count("/approve or /decline [comment] answer an approval") == 2  # at the start and for /help


def test_input_keeps_a_prompt_that_was_not_sent(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    task = new_task(tool, wg, "Kept")
    account_ = signed_in(tool)
    Cut(account_, "/prompts", times=3)
    # /help while a text is kept replaces nothing
    answers = ["First", "/help", "Second", "Second", "", "", "", EOFError, KeyboardInterrupt, closed]
    mac = Mac(tmp_path, answers=answers, tty=True)
    assert window.window_input(account_, mac.make(), task)["sent"] == 1  # ends when the terminal is gone
    text = mac.text()
    assert "Ctrl-C does not close this window" in text  # said in words, and the prompt line went on
    # no answer of the hub: it may have arrived all the same, and the log above would show it
    unsure = "NOT confirmed: agent.dfx.swiss is not reachable (network or hub). It may have arrived all the same"
    assert text.count(unsure) == 3
    assert text.count("Your text is kept: press Enter on an empty line to send it again") == 3
    # a new text that replaces the kept one says so; the same text again does not
    assert text.count("The text that was not sent is replaced by this one.") == 1
    assert "Ctrl-D does not close this window" in text
    assert chat(tool, task) == ["Kept", "Second"]  # sent with Enter on an empty line, once; "First" was replaced
    # Ctrl-C while sending: not confirmed, kept, and the prompt line goes on
    account_ = signed_in(tool)
    real = account_.call
    pressed = [True]

    def interrupted(method: str, path: str, body: Any = None) -> dict[str, Any]:
        if pressed and path.endswith("/prompts"):
            pressed.clear()
            raise KeyboardInterrupt
        return real(method, path, body)

    account_.call = interrupted  # type: ignore[method-assign]
    mac = Mac(tmp_path, answers=["Third", ""], tty=False)
    assert window.window_input(account_, mac.make(), task)["sent"] == 1
    assert "NOT confirmed: Sending was interrupted with Ctrl-C. It may have arrived all the same" in mac.text()
    assert chat(tool, task)[-1] == "Third"
    # a refusal of the hub: not sent, with the hub's code and the next step
    hub.hooks[("POST", f"/v1/tasks/{task}/prompts")] = lambda _body, _request: (403, {"error": "forbidden"})
    mac = Mac(tmp_path, answers=["Refused"], tty=False)
    assert window.window_input(signed_in(tool), mac.make(), task)["sent"] == 0
    assert "NOT sent: agent.dfx.swiss refused it: hub_refused (forbidden)." in mac.text()
    assert "Your text is kept: press Enter on an empty line" in mac.text()


def test_piped_text_is_sent_when_the_input_ends(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """A text piped into the window (no terminal) ends with the input: the real check for a paste reports the end of a
    pipe as readable, and the lines read until then are the text."""
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    reading, writing = os.pipe()
    os.close(writing)
    try:
        assert BURST(reading) is True  # the end of a pipe is readable

        def ended() -> bool:
            return BURST(reading)

        piped = Mac(tmp_path, answers=["Piped task", "with a second line"], tty=False)
        created = window.window_new(signed_in(tool), piped.make(), wg, None, ended)
        assert chat(tool, created["task_id"]) == ["Piped task\nwith a second line"]
        assert created["opened"] == "none"  # no terminal and no Terminal app: the command is named
        prompted = Mac(tmp_path, answers=["Piped prompt"], tty=False)
        assert window.window_input(signed_in(tool), prompted.make(), created["task_id"], ended)["sent"] == 1
        assert chat(tool, created["task_id"])[-1] == "Piped prompt"
    finally:
        os.close(reading)


# --- the command line ---


def test_commands_run_the_window_on_this_computer(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = Mac(tmp_path, codes={"has-session": 1})
    monkeypatch.setattr(window, "local_for", lambda _environ: mac.make())
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    code, made = tool.run("window", "new", "--wg", wg, "--text", "-", stdin="From stdin")
    assert code == 0, made
    task = made["task_id"]
    assert chat(tool, task) == ["From stdin"]
    assert tool.run("window", "open", task)[1]["opened"] == "attached"
    assert tool.run("window", "list")[1] == {"ok": True, "windows": []}
    assert tool.run("window", "install", "--wg", wg)[1]["done"] == ["icon"]
    mac.answers = ["Asked"]
    assert chat(tool, tool.run("window", "new", "--wg", wg)[1]["task_id"]) == ["Asked"]
    mac.tty = False
    mac.answers = ["From the prompt line"]
    assert tool.run("window", "input", task)[1]["sent"] == 1
    seen: list[Any] = []

    def log(_account: Any, _local: Any, task_: str) -> dict[str, Any]:
        seen.append(task_)
        return {"task_id": task_}

    monkeypatch.setattr(window, "window_log", log)
    assert tool.run("window", "log", task)[1]["task_id"] == task
    assert seen == [task]


def test_window_name_and_clean() -> None:
    task = uuid7()
    assert window.window_name(task) == f"w-{task}"
    with pytest.raises(PlatformError):
        window.window_name("s-x")
    assert window.clean("a\x1b[31mb\x07c\x9bd\n\te") == "a[31mbcd\n\te"


def test_a_paste_is_one_text(tmp_path: Path) -> None:
    """The lines of a paste arrive in one burst and stay one text; a line typed after Enter is a text of its own."""
    waiting = [True, True, False]
    mac = Mac(tmp_path, answers=["First line", "second line", "third line", "Next"])
    assert window.read_text(mac.make(), lambda: waiting.pop(0)) == "First line\nsecond line\nthird line"
    assert window.read_text(mac.make(), lambda: False) == "Next"
    # the check itself: input that is waiting on the descriptor, and none
    reading, writing = os.pipe()
    try:
        assert BURST(reading) is False
        os.write(writing, b"more\n")
        assert BURST(reading) is True
    finally:
        os.close(reading)
        os.close(writing)
    # the line editor of the questions is the standard library's, where Python has it
    window.line_editor()


def test_the_window_names_its_own_install_for_tmux_and_the_directory(tmp_path: Path) -> None:
    task = uuid7()
    lacking = Mac(tmp_path, present=set())
    with pytest.raises(PlatformError) as missing:
        window.window_list(lacking.make())
    assert (missing.value.code, missing.value.fields["reason"]) == ("tmux_missing", "window_tmux")
    assert "`agent-platform window install`" in str(missing.value.to_json()["next"])
    unsafe = tmp_path / "unsafe"
    (unsafe / f"dfx-agent-{os.getuid()}").mkdir(parents=True, mode=0o755)
    (unsafe / f"dfx-agent-{os.getuid()}").chmod(0o755)
    shared = Mac(unsafe)
    with pytest.raises(PlatformError) as refused:
        window.window_list(shared.make())
    assert (refused.value.code, refused.value.fields["reason"]) == ("local_unavailable", "window_socket_dir_unsafe")
    assert "The task on agent.dfx.swiss is not affected." in str(refused.value.to_json()["next"])
    assert window.window_name(task) == f"w-{task}"


def test_task_create_takes_a_given_task_id(tool: Tool, hub: HubFake, account: User) -> None:
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    task = uuid7()
    assert tasks.task_create(signed_in(tool), wg, "Given", task=task)["task_id"] == task
    with pytest.raises(PlatformError):
        tasks.task_create(signed_in(tool), wg, "Given", task="x")


# --- a real tmux ---


def _binaries() -> list[str]:
    found = [path for path in os.environ.get("DFX_TEST_TMUX", "").split(":") if path and os.access(path, os.X_OK)]
    on_path = shutil.which("tmux")
    if on_path is not None and on_path not in found:
        found.append(on_path)
    return found


BINARIES = _binaries()


@pytest.fixture
def short_root() -> Iterator[Path]:
    """A short directory below /tmp: a tmux socket path has at most about 100 characters."""
    folder = Path(tempfile.mkdtemp(prefix="dfx-w-", dir="/tmp"))
    try:
        yield folder
    finally:
        for socket in folder.glob("dfx-agent-*/*"):
            for program in BINARIES:
                subprocess.run([program, "-S", str(socket), "kill-server"], capture_output=True, check=False)
        shutil.rmtree(folder, ignore_errors=True)


def _alive(pids: list[int]) -> list[int]:
    found = []
    for pid in pids:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        found.append(pid)
    return found


@pytest.mark.skipif(not BINARIES, reason="no tmux on this machine")
@pytest.mark.parametrize("binary", BINARIES)
def test_with_a_real_tmux_the_task_goes_on_when_the_window_is_gone(
    short_root: Path, binary: str, tool: Tool, hub: HubFake, account: User
) -> None:
    """The window on a real tmux, for a task whose main session works on a device: a client that cannot attach (no
    terminal) creates nothing; a Terminal (a pseudo terminal) creates the window, whose two panes run the agent tool
    against the hub double, and a line typed into the lower pane arrives as a prompt; when the Terminal is gone the
    window and both of its processes end - and the session is untouched: still working, no control, no stop, no close,
    no withdrawal reached the hub, and a prompt from elsewhere still reaches the task."""
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg, "Runs in the cloud")
    session = add_session(hub, task, device=device, state="working")
    seen: list[tuple[str, str]] = []
    real_handle = hub.handle

    def handle(method: str, target: str, headers: dict[str, str], raw: bytes) -> tuple[Any, ...]:
        seen.append((method, target))
        return real_handle(method, target, headers, raw)

    hub.handle = handle  # type: ignore[method-assign]
    program = short_root / "agent-platform"
    program.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m agent_platform "$@"\n', encoding="utf-8")
    program.chmod(stat.S_IRWXU)
    environ = {**tool.env, "HOME": str(short_root), "TERM": "xterm-256color", "PYTHONPATH": os.pathsep.join(sys.path)}
    execs: list[list[str]] = []
    made = window.Local(
        environ,
        execv=lambda _program, argv: execs.append(argv),
        exists=lambda _path: False,
        which={"tmux": binary}.get,
        isatty=lambda: True,
        socket_root=short_root,
        program=str(program),
    )
    assert window.window_open(signed_in(tool), made, task)["opened"] == "attached"
    socket = str(short_root / f"dfx-agent-{os.getuid()}" / "window")
    name = f"w-{task}"

    def tmux(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([binary, "-S", socket, *args], capture_output=True, text=True, check=False)

    client_env = {**environ, "PATH": os.environ.get("PATH", "")}
    # a client without a terminal cannot attach, and then nothing is created that would stay
    failed = subprocess.run(execs[0], stdin=subprocess.DEVNULL, capture_output=True, env=client_env, check=False)
    assert failed.returncode != 0
    assert tmux("has-session", "-t", f"={name}").returncode != 0
    # a Terminal window (a pseudo terminal) becomes the client: the window with its two panes
    parent, child = pty.openpty()
    client = subprocess.Popen(execs[0], stdin=child, stdout=child, stderr=child, env=client_env)
    os.close(child)
    wait_for(lambda: tmux("show-options", "-v", "-t", f"={name}:", "destroy-unattached").stdout.strip() == "on", 15)
    panes = tmux("list-panes", "-t", f"={name}:", "-F", "#{pane_index} #{pane_pid}").stdout.split("\n")
    pids = [int(line.split()[1]) for line in panes if line]
    assert len(pids) == 2
    # a line typed into the prompt line arrives at the hub as the task's prompt (the pane's terminal keeps the keys
    # until the agent tool reads them)
    assert tmux("send-keys", "-t", f"={name}:.1", "-l", "--", "Run the tests again.").returncode == 0
    assert tmux("send-keys", "-t", f"={name}:.1", "Enter").returncode == 0
    wait_for(lambda: chat(tool, task) == ["Runs in the cloud", "Run the tests again."], seconds=30)
    # the Terminal goes away (closed, slept or switched off): the window and its processes end
    client.send_signal(signal.SIGHUP)
    client.wait(10)
    os.close(parent)
    wait_for(lambda: tmux("has-session", "-t", f"={name}").returncode != 0, 15)
    wait_for(lambda: not _alive(pids), 15)
    # the session goes on: still working, and nothing but reads and the prompt reached the hub from the window
    assert state_of(hub).rows[session]["state"] == "working"
    assert hub.tasks[task]["task"]["state"] == "scheduling"
    writes = [target for method, target in seen if method != "GET"]
    assert not [target for target in writes if "/sessions/" in target or target.endswith(("/close", "/withdraw"))]
    assert f"/v1/tasks/{task}/prompts" in writes
    assert tool.run("task", "prompt", "--task", task, "--text", "Still there?")[0] == 0
    assert chat(tool, task)[-1] == "Still there?"


REAL_LSOF = shutil.which("lsof")
HOLD_LOCK = (
    "import fcntl, os, sys, time\n"
    "descriptor = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
    "fcntl.flock(descriptor, fcntl.LOCK_EX)\n"
    "print('locked', flush=True)\n"
    "time.sleep(600)\n"
)
"""The old bridge of the local sessions as it held its lock (`fcntl.flock` on `bridge.lock`) while it ran."""


@pytest.mark.skipif(not BINARIES or REAL_LSOF is None, reason="no tmux or lsof on this machine")
@pytest.mark.parametrize("binary", BINARIES)
def test_with_a_real_tmux_install_ends_the_old_local_sessions(
    short_root: Path, binary: str, tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-484 on a real tmux and lsof: the old private server of local sessions with a Claude Code stand-in in it and
    the process holding the old bridge's lock end; a window on the windows' own server in the same directory goes
    on."""
    private = short_root / f"dfx-agent-{os.getuid()}"
    private.mkdir(mode=0o700)
    old, own = str(private / "tmux"), str(private / "window")
    session = f"s-{uuid7()}"
    for socket, name in ((old, session), (own, f"w-{uuid7()}")):
        started = subprocess.run([binary, "-S", socket, "new-session", "-d", "-s", name, "sleep", "600"], check=False)
        assert started.returncode == 0
    claude = int(subprocess.run(
        [binary, "-S", old, "list-panes", "-t", f"={session}:", "-F", "#{pane_pid}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip())  # fmt: skip
    bridge = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(private / "bridge.lock")], stdout=subprocess.PIPE, text=True
    )
    try:
        assert bridge.stdout is not None
        assert bridge.stdout.readline() == "locked\n"
        mac = window.Local(
            {"HOME": str(short_root), "PATH": os.environ.get("PATH", "")},
            exists=lambda path: path not in window.TMUX_CANDIDATES and os.path.exists(path),
            which={"tmux": binary, "lsof": REAL_LSOF}.get,
            isatty=lambda: False,
            socket_root=short_root,
            program="/opt/dfx/agent-platform",
            say=lambda _text: None,
        )
        done = window.window_install(signed_in(tool), mac, None, None)
        assert done["ended"] == ["local_sessions", f"bridge:{bridge.pid}"]
        assert bridge.wait(10) == -signal.SIGTERM
    finally:
        bridge.kill()
        bridge.wait()
    assert subprocess.run([binary, "-S", old, "has-session"], capture_output=True, check=False).returncode != 0
    wait_for(lambda: not _alive([claude]), 15)
    assert subprocess.run([binary, "-S", own, "has-session"], capture_output=True, check=False).returncode == 0


@dataclass
class Org:
    """What `View.who` reads of an organization: the verified members' names and the principals of its log."""

    members: dict[str, str]
    principals: list[tuple[str, str, str | None]]
    sources: dict[str, dict[str, str | None]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def names(self, org: str) -> Any:
        self.calls.append(org)
        sources = {member: self.sources.get(member, {"source": "own", "by": None}) for member in self.members}
        return argparse.Namespace(members=self.members, sources=sources)

    def org_log(self, org: str) -> Any:
        found = [argparse.Namespace(id=id_, kind=kind, parent=parent) for id_, kind, parent in self.principals]
        return argparse.Namespace(state=argparse.Namespace(principals={item.id: item for item in found}))


def test_authors_are_named_like_the_web_app_an_agent_by_its_person_the_platform_by_its_name() -> None:
    """The first prompt of a window's task is written by the agent the person paired on the Mac: the window names the
    person, as the web app does, never the agent's ID; a device writes for the platform. An ID only without a name."""
    person, agent, device, unnamed, orphan, nameless_agent = (uuid7() for _ in range(6))
    given = uuid7()
    org = Org(
        {person: "TaprootFreak", given: "Grace"},  # an admin gave `given` its name
        [
            (person, "user", None),
            (agent, "agent", person),
            (device, "device", None),
            (unnamed, "user", None),
            (nameless_agent, "agent", unnamed),
            (orphan, "agent", None),
            (given, "user", None),
        ],
        {given: {"source": "admin", "by": person}},
    )
    view = window.View(org, "org")  # type: ignore[arg-type]
    assert view.who(agent) == "TaprootFreak"
    assert view.who(person) == "TaprootFreak"
    assert view.who(device) == "agent.dfx.swiss"
    assert view.who(unnamed) == f"member {unnamed[:8]}"
    assert view.who(nameless_agent) == f"agent of member {unnamed[:8]}"
    assert view.who(orphan) == f"agent {orphan[:8]}"
    assert view.who(given) == "Grace (provisional)"  # as the web app marks a name an admin gave (ADR-073)
    stranger = uuid7()
    assert view.who(stranger) == f"author {stranger[:8]}"
    assert org.calls == ["org"]  # the names are read once per window
    prompt = {"kind": "prompt", "ts": "2026-12-03T07:50:00.000Z", "author": agent, "body": {"text": "Fix the login."}}
    shown = window.render(view, prompt)
    assert "TaprootFreak wrote:\nFix the login." in shown
    assert agent[:8] not in shown
