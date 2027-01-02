"""The window of a cloud task (KONZEPT E-51 and E-56, ADR-484 and ADR-544): `window install|new|open|log` against the
hub double, with a `Local` whose programs, terminal, clock and connection (`terminal.attach`) are fakes; at the end the
removal of the old local sessions on a real tmux. The task is created and read through the real code of `task create`
and `task follow`; the connection itself runs for real in `tests/platform/hub/stream/test_terminal_e2e.py`."""

from __future__ import annotations

import argparse
import io
import os
import plistlib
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

from agent_hub.sessions import rows as hub_rows
from agent_platform import diagnose, sessions, tasks, terminal, window
from agent_platform.account import Account
from agent_platform.commands import Context
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import is_uuid7, uuid7

from .conftest import Tool, wait_for
from .fakes.sessions import add_session, device_event, state_of
from .hubfake import HubFake, User
from .seeding import assign_device, new_task, reader

SKILLS_SOURCE = {"repo": "example-org/team-skills", "ref": "main", "manifest": "skills.json"}
TMUX = "/opt/homebrew/bin/tmux"
PROGRAM = "/opt/dfx/agent-platform"


@dataclass
class Mac:
    """The person's computer: the programs it runs (`codes` per tmux command word), what it typed and was told."""

    root: Path
    codes: dict[str, int] = field(default_factory=dict)
    stdout: str = ""
    calls: list[list[str]] = field(default_factory=list)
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


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(window, "FOLLOW_WAIT_S", 0)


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
    # with several organizations the question names this program, not local sessions
    assert tool.run("org", "create", "--session-vm-cpus", "4", "--name", "Acme")[0] == 0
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
    bridge = os.getpid() + 1  # never this process, whatever number the test run got
    mac.stdout = f"{bridge}\n{os.getpid()}\nnot-a-pid\n"  # the bridge, this process (never signalled), noise
    desktop = tmp_path / "home" / "Desktop"
    desktop.mkdir(parents=True)
    (desktop / "DFX Agent.command").write_text("#!/bin/sh\nexec agent-platform local start --attach\n")
    (desktop / "DFX Agent copy.command").write_text("kept")
    account_ = signed_in(tool)
    done = window.window_install(account_, mac.make(), None, None)
    assert done["ended"] == ["icon", "local_sessions", f"bridge:{bridge}"]
    assert sorted(path.name for path in desktop.iterdir()) == ["DFX Agent copy.command", "DFX Cloud Task.command"]
    assert mac.calls == [[TMUX, "-S", old_server, "kill-server"], [LSOF, "-t", "--", lock]]
    assert mac.killed == [(bridge, signal.SIGTERM)]
    said = mac.text()
    assert 'Removed the old icon "DFX Agent" from the desktop: DFX Cloud Task.command replaces it.' in said
    assert 'Ended the local sessions of the old "DFX Agent" on this computer' in said
    assert f"Ended the old bridge of the local sessions (process {bridge})." in said
    # nothing left: no server (tmux says so), the bridge gone already, no lock; a link named like the icon goes, its
    # target and a directory of that name stay
    target = tmp_path / "elsewhere.command"
    target.write_text("kept")
    (desktop / "DFX Agent.command").symlink_to(target)
    mac.codes["kill-server"] = 1
    mac.gone = {bridge}
    mac.said.clear()
    assert window.window_install(account_, mac.make(), None, None)["ended"] == ["icon"]
    assert target.read_text() == "kept"
    (desktop / "DFX Agent.command").mkdir()
    mac.present -= {lock}
    assert window.window_install(account_, mac.make(), None, None)["ended"] == []
    assert (desktop / "DFX Agent.command").is_dir()
    assert mac.killed == [(bridge, signal.SIGTERM)]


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


def test_install_ends_nothing_when_the_old_server_does_not_end(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    mac = Mac(tmp_path, codes={"kill-server": 1})
    mac.private.mkdir(mode=0o700)
    mac.present = {TMUX, str(mac.private / window.OLD_SERVER)}
    assert window.window_install(signed_in(tool), mac.make(), None, None)["ended"] == []
    assert mac.calls == [[TMUX, "-S", str(mac.private / window.OLD_SERVER), "kill-server"]]
    assert "Ended the local sessions" not in mac.text()
    # no old server file, or no tmux at all: nothing to end, nothing run
    for present in ({TMUX}, {str(mac.private / window.OLD_SERVER)}):
        mac.calls.clear()
        mac.present = present
        assert window.window_install(signed_in(tool), mac.make(), None, None)["ended"] == []
        assert mac.calls == []


def test_new_looks_a_lost_task_up_before_it_sends_it_again(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-484: one task ID for every try; after a lost answer the window asks for the task first, so a retry never
    starts a second task (and a second session)."""
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    real = tasks.task_create
    sent: list[str] = []
    plan = ["lost", "away", "lost", "send"]

    def create(account_: Any, wg_: str, text: Any, **options: Any) -> dict[str, Any]:
        sent.append(options["task"])
        step = plan.pop(0)
        if step == "send":
            return real(account_, wg_, text, **options)
        if step == "lost":  # the hub stored it, its answer did not come back
            real(account_, wg_, text, **options)
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(tasks, "task_create", create)
    mac = Mac(tmp_path, tty=False, present=set())
    created = window.window_new(signed_in(tool), mac.make(), wg)
    assert created["task_id"] == sent[0]
    assert sent == [sent[0]]  # found after the first lost answer: never sent again
    assert mac.text().count("agent.dfx.swiss is not reachable (network or hub).") == 1
    # the hub away at the lookup too: sent again under the same ID until it answers
    plan[:] = ["away", "away", "send"]
    sent.clear()
    lookups = iter([PlatformError("hub_unreachable"), None])
    real_answer = tasks.task_answer

    def answer(account_: Any, task: str) -> dict[str, Any]:
        found = next(lookups, None)
        if isinstance(found, BaseException):
            raise found
        return real_answer(account_, task)

    monkeypatch.setattr(tasks, "task_answer", answer)
    again = window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg)
    assert len(set(sent)) == 1
    assert again["task_id"] == sent[0]

    # any other refusal is the person's to see
    def refuse(*_args: Any, **_options: Any) -> dict[str, Any]:
        raise PlatformError("hub_refused")

    monkeypatch.setattr(tasks, "task_create", refuse)
    with pytest.raises(PlatformError) as refused:
        window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg)
    assert refused.value.code == "hub_refused"


def test_new_looks_again_while_the_hub_is_away_and_takes_a_conflict_for_a_lost_send(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-484: a lookup that meets the hub away is asked again (never taken as "not there"), and a send that was still
    in flight when the lookup answered `not_found` makes the next one `id_conflict`, which is looked up, not shown."""
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    real = tasks.task_create
    sent: list[str] = []
    plan: list[str] = []

    def create(account_: Any, wg_: str, text: Any, **options: Any) -> dict[str, Any]:
        sent.append(options["task"])
        step = plan.pop(0)
        if step == "send":
            return real(account_, wg_, text, **options)
        if step == "lost":
            real(account_, wg_, text, **options)
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(tasks, "task_create", create)
    lookups: Any = iter([])
    real_answer = tasks.task_answer

    def answer(account_: Any, task: str) -> dict[str, Any]:
        found = next(lookups, None)
        if isinstance(found, BaseException):
            raise found
        return real_answer(account_, task)

    monkeypatch.setattr(tasks, "task_answer", answer)
    # stored, and the hub away at the first lookup: looked up again, never sent again (no conflict with itself)
    plan[:] = ["lost"]
    sent.clear()
    lookups = iter([PlatformError("hub_unreachable"), None])
    stored = window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg)
    assert sent == [stored["task_id"]]
    # a send still in flight when the lookup answered not_found: the hub answers the next one id_conflict, and the
    # window looks the task up instead of showing a conflict
    plan[:] = ["away", "conflict"]
    lookups = iter([PlatformError("hub_refused", hub_error="not_found"), None])

    def conflicting(account_: Any, wg_: str, text: Any, **options: Any) -> dict[str, Any]:
        sent.append(options["task"])
        step = plan.pop(0)
        if step == "conflict":
            real(account_, wg_, text, **options)  # the first send arrived meanwhile
            raise PlatformError("hub_refused", hub_error="id_conflict")
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(tasks, "task_create", conflicting)
    sent.clear()
    found = window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg)
    assert found["task_id"] == sent[0] == sent[1]
    # a conflict that the lookup does not confirm is the person's to see
    plan[:] = ["away", "conflict"]
    missing = PlatformError("hub_refused", hub_error="not_found")
    lookups = iter([missing, missing])

    def phantom(account_: Any, wg_: str, text: Any, **options: Any) -> dict[str, Any]:
        if plan.pop(0) == "conflict":
            raise PlatformError("hub_refused", hub_error="id_conflict")
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(tasks, "task_create", phantom)
    with pytest.raises(PlatformError) as unconfirmed:
        window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg)
    assert unconfirmed.value.fields.get("hub_error") == "id_conflict"


@pytest.mark.parametrize("stored", [True, False])
def test_new_treats_an_answer_that_did_not_come_in_time_as_a_lost_one(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, stored: bool
) -> None:
    """`hub_timeout` at the send and at the lookup: the window looks the task up until the hub answers and sends it
    again only when the hub does not have it, so there is one task; it says that the hub, not the network, is late."""
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    real, real_answer = tasks.task_create, tasks.task_answer
    sent: list[str] = []

    def create(account_: Any, wg_: str, text: Any, **options: Any) -> dict[str, Any]:
        sent.append(options["task"])
        if len(sent) > 1:
            return real(account_, wg_, text, **options)
        if stored:
            real(account_, wg_, text, **options)
        raise PlatformError("hub_timeout")

    late = [PlatformError("hub_timeout")]

    def answer(account_: Any, task: str) -> dict[str, Any]:
        if late:
            raise late.pop()
        return real_answer(account_, task)

    monkeypatch.setattr(tasks, "task_create", create)
    monkeypatch.setattr(tasks, "task_answer", answer)
    mac = Mac(tmp_path, tty=False, present=set())
    created = window.window_new(signed_in(tool), mac.make(), wg)
    assert sent == [created["task_id"]] * (1 if stored else 2)
    assert list(hub.tasks) == [created["task_id"]]
    assert mac.text().count("agent.dfx.swiss was reached but did not answer in time") == 1
    assert "refused" not in mac.text()


def test_new_shows_a_lookup_the_hub_refuses_for_another_reason(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg

    def away(*_args: Any, **_options: Any) -> dict[str, Any]:
        raise PlatformError("hub_unreachable")

    def refused(*_args: Any, **_options: Any) -> dict[str, Any]:
        raise PlatformError("hub_refused")

    monkeypatch.setattr(tasks, "task_create", away)
    monkeypatch.setattr(tasks, "task_answer", refused)
    with pytest.raises(PlatformError) as looked:
        window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg)
    assert looked.value.code == "hub_refused"


# --- a new task ---


def test_new_starts_a_task_without_a_question_and_opens_its_window(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """E-56: no text is asked; the task's main session starts without a first prompt (`start`) and the window opens
    (here outside a terminal and without the Terminal app: the command is named)."""
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    mac = Mac(tmp_path, tty=False, present=set())
    created = window.window_new(signed_in(tool), mac.make(), wg)
    task = created["task_id"]
    assert created["opened"] == "none"
    assert created["open"] == f"{PROGRAM} window open {task}"
    assert created["title"].startswith("DFX Cloud Task ")
    assert mac.said == []  # nothing was asked, nothing said
    stored = [item["event"] for item in hub.events[wg] if item["event"]["header"].get("task") == task]
    assert [event["header"]["kind"] for event in stored] == ["task.meta"]
    assert chat(tool, task) == []
    # E-56: without a model the window sends none (the person's default)
    created_bodies = [r.raw for r in hub.requests if (r.method, r.path) == ("POST", "/v1/tasks")]
    assert b'"model_id"' not in created_bodies[-1]
    assert (created["model_id"], hub.tasks[task]["task"]["model_id"]) == (None, None)


def test_new_with_a_model_creates_the_task_on_it(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """ADR-641: `window new --model` sends the chosen model with the task; a model the hub does not offer is refused
    before any window opens, with the next step that names `agent-platform models`."""
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    created = window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg, "claude-opus-5-5")
    assert created["model_id"] == "claude-opus-5-5"
    assert hub.tasks[created["task_id"]]["task"]["model_id"] == "claude-opus-5-5"
    with pytest.raises(PlatformError) as refused:
        window.window_new(signed_in(tool), Mac(tmp_path, tty=False, present=set()).make(), wg, "claude-opus-1")
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "model_unknown")
    assert "agent-platform models" in window.problem(refused.value)


# --- the window ---


SSH = "/usr/bin/ssh"
DEVICE = "0193a000-0000-7000-8000-0000000000d1"
KEYS = (b"k" * 32, b"s" * 32)
ORG = "0193a000-0000-7000-8000-0000000000a1"
"""The organization the task rows of `answer_of` name, as the hub's rows do (the origin of the task's link)."""


def answer_of(task: str, state: str | None, device: str | None = DEVICE, task_state: str = "working") -> dict[str, Any]:
    """`GET /v1/tasks/{task}` as the window reads it: the task and its main session in `state` (none without)."""
    session = "0193a000-0000-7000-8000-0000000000e1"
    row = {
        "task_id": task,
        "org_id": ORG,
        "wg_id": uuid7(),
        "state": task_state,
        "state_reason": None,
        "main_session_id": None,
    }
    sessions: list[dict[str, Any]] = []
    if state is not None:
        row["main_session_id"] = session
        # `running` and `controls` as the hub serves them (contracts/changes/TASK-SESSION-FACTS.md)
        facts = hub_rows.session_facts(state)
        sessions = [{"session": {"session_id": session, "state": state, "device_id": device, "vm_id": None, **facts}}]
    return {"task": row, "sessions": sessions, "attention": None}


@dataclass
class Person:
    """What the person's terminal does in the window: the answers of the hub one after the other, the device's
    features and keys, and the end of each connection (`terminal.Attached`, or an exception it raises)."""

    answers: list[dict[str, Any]]
    ends: list[Any]
    features: frozenset[str] = frozenset({"terminal"})
    keys: Any = KEYS
    attached: list[tuple[Any, ...]] = field(default_factory=list)
    wgs: list[str | None] = field(default_factory=list)
    """The workgroup each connection put dragged or pasted files into (None: the keys went to `ssh` unchanged)."""

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(tasks, "task_answer", lambda _account, _task: self.answers.pop(0))
        monkeypatch.setattr(terminal, "device_features", lambda _account, _device: self.features)
        monkeypatch.setattr(window, "device_keys", lambda _account, _device: self.keys)

    def attach(
        self, account: Any, session: str, slot: str, target: Any, *, ssh: str, wg: str | None = None
    ) -> terminal.Attached:
        self.attached.append((session, slot, target, ssh))
        self.wgs.append(wg)
        end = self.ends.pop(0)
        if isinstance(end, BaseException):
            raise end
        return terminal.Attached("0193a000-0000-7000-8000-0000000000f1", terminal.Joined("local_closed"), end)


def test_the_window_attaches_as_soon_as_claude_code_runs_and_ends_with_a_detach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = uuid7()
    person = Person(
        [answer_of(task, None), answer_of(task, None), answer_of(task, "requested", None), answer_of(task, "idle")],
        [0],
    )
    person.install(monkeypatch)
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    assert window.window_open(signed_in_stub(), local, task) == {
        "task_id": task,
        "url": link(task),
        "opened": "attached",
        "connections": 1,
    }
    text = mac.text()
    # no session yet: the situation and that the window attaches; then the start; then the attach
    assert text.index(window.AGAIN) < text.index(window.STARTING) < text.index("Ctrl-b d leaves it")
    assert text.count(window.AGAIN) == 1  # said once, not at every look
    ((session, slot, target, ssh),) = person.attached
    assert (session, target, ssh) == ("0193a000-0000-7000-8000-0000000000e1", (DEVICE, KEYS), SSH)
    assert is_uuid7(slot)  # the window's own slot
    assert mac.slept == [window.RETRY_S, window.RETRY_S, window.RETRY_S]
    assert person.wgs == [None]  # a device without `terminal.files`: the keys go to ssh unchanged


def test_files_go_into_the_tasks_workgroup_only_for_a_device_that_places_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-544 "Files into the window": the window filters a dragged file or a pasted image only for a device that
    announced `terminal.files`, and puts them into the workgroup of the task it shows."""
    task = uuid7()
    working = answer_of(task, "working")
    odd = answer_of(task, "working")
    odd["task"]["wg_id"] = None  # an answer without the workgroup: no files, the keys go on unchanged
    person = Person([working, odd], [255, 0], features=frozenset({"terminal", "terminal.files"}))
    person.install(monkeypatch)
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    assert window.window_open(signed_in_stub(), local, task)["connections"] == 2
    assert person.wgs == [working["task"]["wg_id"], None]


def test_the_window_connects_again_after_a_break_and_waits_for_the_next_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = uuid7()
    working = answer_of(task, "working")
    person = Person(
        [working] * 12,
        [255, terminal.GONE, KeyboardInterrupt(), 0],
    )
    person.install(monkeypatch)
    features = iter([frozenset({"terminal"})] * 3 + [frozenset()] + [frozenset({"terminal"})] * 3)
    monkeypatch.setattr(terminal, "device_features", lambda _account, _device: next(features))
    keys = iter([KEYS, KEYS, None, KEYS, KEYS])
    monkeypatch.setattr(window, "device_keys", lambda _account, _device: next(keys))
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    assert window.window_open(signed_in_stub(), local, task)["connections"] == 3
    text = mac.text()
    assert "The connection to the agent broke (local_closed); it keeps running there." in text
    assert window.GONE in text
    assert "The device of this session runs an older runner" in text
    assert "agent.dfx.swiss refused it: no_device (device_not_assigned)." in text  # the device does not serve
    assert window.INTERRUPTED in text
    # the same window, the same slot, and the same session: one whose pane was opened anew (a restart of the guest's
    # control process under the second program) is attached again without the person
    assert len({(session, slot) for session, slot, _target, _ssh in person.attached}) == 1


def test_a_tmux_client_that_failed_in_the_vm_connects_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`agent_guest.attach.FAILED` (4): the tmux client failed while the pane is there - not a detach, the window
    connects again."""
    task = uuid7()
    person = Person([answer_of(task, "working")] * 4, [4, 0])
    person.install(monkeypatch)
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    assert window.window_open(signed_in_stub(), local, task)["connections"] == 2
    assert window.FAILED in mac.text()  # said as what it is, not as a broken connection


@pytest.mark.parametrize(
    ("failure", "said"), [("no_terminal", window.NO_TERMINAL), ("flow_unavailable", window.HUB_BEHIND)]
)
def test_a_refused_attach_reads_the_task_again_and_attaches_to_its_next_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, said: str
) -> None:
    """The device refuses the old session (`no_terminal`, its pane ended) while the hub still lists it, or every one
    while the hub is of an older release (`flow_unavailable`, ADR-4681 section 8): the window says why, reads the task
    again and attaches to the next main session instead of asking for the old one for ever."""
    task = uuid7()
    old = answer_of(task, "working")
    new = answer_of(task, "working")
    new["sessions"][0]["session"]["session_id"] = "0193a000-0000-7000-8000-0000000000e2"
    new["task"]["main_session_id"] = "0193a000-0000-7000-8000-0000000000e2"
    answers: list[Any] = [old, PlatformError("hub_unreachable"), new]

    def answer(_account: Any, _task: str) -> dict[str, Any]:
        found = answers.pop(0)
        if isinstance(found, BaseException):
            raise found
        return dict(found)

    refused = PlatformError("device_request_failed", failure=failure)
    person = Person([], [refused, refused, 0])
    person.install(monkeypatch)
    monkeypatch.setattr(tasks, "task_answer", answer)
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    assert window.window_open(signed_in_stub(), local, task)["opened"] == "attached"
    assert said.format(task=task) in mac.text()  # said in words, not as an error code
    assert "refused it: device_request_failed" not in mac.text()
    assert [session for session, _slot, _target, _ssh in person.attached] == [
        "0193a000-0000-7000-8000-0000000000e1",
        "0193a000-0000-7000-8000-0000000000e1",
        "0193a000-0000-7000-8000-0000000000e2",
    ]


def test_a_task_whose_session_ended_says_its_situation_and_the_hub_away_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = uuid7()
    calls: list[Any] = [
        answer_of(task, "stopped", task_state="idle"),
        PlatformError("hub_unreachable"),
        answer_of(task, "idle"),
    ]

    def answer(_account: Any, _task: str) -> dict[str, Any]:
        found = calls.pop(0)
        if isinstance(found, BaseException):
            raise found
        return dict(found)

    person = Person([], [0])
    person.install(monkeypatch)
    monkeypatch.setattr(tasks, "task_answer", answer)
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    window.Window(signed_in_stub(), local, task, SSH, uuid7()).run(calls.pop(0))
    text = mac.text()
    assert f"The session finished its turn and waits for the next prompt. {window.AGAIN}" in text
    assert "agent.dfx.swiss is not reachable (network or hub). The agent goes on there" in text


def test_open_outside_a_terminal_opens_terminal_or_names_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = uuid7()
    monkeypatch.setattr(tasks, "task_answer", lambda _account, _task: answer_of(task, None))
    mac = Mac(tmp_path, tty=False, present={window.OSASCRIPT})
    assert window.window_open(signed_in_stub(), mac.make(), task) == {
        "task_id": task,
        "url": link(task),
        "opened": "terminal",
    }
    assert mac.calls[0][0] == window.OSASCRIPT
    assert f"{PROGRAM} window open {task}" in mac.calls[0][2]
    bare = Mac(tmp_path, tty=False, present=set())
    assert window.window_open(signed_in_stub(), bare.make(), task)["opened"] == "none"
    with pytest.raises(PlatformError):
        window.window_open(signed_in_stub(), bare.make(), "not-a-task")


def test_without_ssh_the_window_says_how_to_get_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = uuid7()
    monkeypatch.setattr(tasks, "task_answer", lambda _account, _task: answer_of(task, "working"))
    with pytest.raises(PlatformError) as missing:
        window.window_open(signed_in_stub(), Mac(tmp_path, present=set()).make(), task)
    assert missing.value.code == "ssh_missing"
    assert "/usr/bin/ssh" in str(missing.value.to_json()["next"])
    assert Mac(tmp_path, present={SSH}).make().ssh() == SSH


def signed_in_stub() -> Any:
    """An account the window only hands on (the hub's answers come from the test), with the address it signs in with:
    the origin of the task's link (`agent_platform.weblinks`), and no unique name of an organization."""
    return argparse.Namespace(origin=STUB_ORIGIN, unique_name=lambda _org: None)


STUB_ORIGIN = "https://hub.example"


def link(task: str) -> str:
    """The link of a task of `answer_of` for `signed_in_stub` (`agent_platform.weblinks`)."""
    return f"{STUB_ORIGIN}/o/{ORG}/t/{task}"


# --- a session of the task, a subagent's too (E-56, change of 2026-12-04) ---

CHILD = "0193a000-0000-7000-8000-0000000000e9"


def child_rows(
    monkeypatch: pytest.MonkeyPatch, task: str, *states: tuple[str, str | None], facts: bool = True
) -> list[str]:
    """`GET /v1/sessions/CHILD` (`sessions.session_row`) answers the subagent session `CHILD` of `task` in these
    `(state, device)` one after the other, each with the hub's own facts of that state (`running`; none with `facts`
    false: an older hub); the sessions asked for are recorded."""
    rows = iter(states)
    asked: list[str] = []

    def row(_account: Any, session: str) -> dict[str, Any]:
        asked.append(session)
        state, device = next(rows)
        found = {"session_id": CHILD, "task_id": task, "state": state, "device_id": device, "vm_id": None, "depth": 1}
        return {"session": {**found, **(hub_rows.session_facts(state) if facts else {})}}

    monkeypatch.setattr(sessions, "session_row", row)
    return asked


def test_open_with_a_session_attaches_to_that_subagent_and_closes_when_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`window open TASK --session SESSION`: the window attaches to that session - here a subagent's, read on its own
    (`GET /v1/sessions/{id}`: a task's answer lists only its first sessions) -, connects again to it after its pane
    went, and closes once it ended instead of waiting for the next main session; the line of the attach names the
    command that comes back to that session."""
    task = uuid7()
    person = Person([answer_of(task, "working")] * 4, [terminal.GONE, terminal.GONE])
    person.install(monkeypatch)
    asked = child_rows(
        monkeypatch,
        task,
        ("working", DEVICE),
        ("working", DEVICE),
        ("requested", None),
        ("working", DEVICE),
        ("stopped", None),
    )
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    assert window.window_open(signed_in_stub(), local, task, CHILD) == {
        "task_id": task,
        "url": link(task),
        "opened": "ended",
        "connections": 2,
    }
    assert [session for session, _slot, _target, _ssh in person.attached] == [CHILD, CHILD]
    assert asked == [CHILD] * 5
    text = mac.text()
    assert f"`agent-platform window open {task} --session {CHILD}` comes back" in text
    assert window.STARTING in text  # it was starting again in between
    assert window.GONE not in text  # no next main session is waited for
    assert window.ENDED_SESSION.format(task=task) in text


def test_open_with_a_session_of_an_older_hub_waits_and_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An older hub serves the session row without `running`: the window cannot tell an ended session (`stopped`) from
    one that starts (`requested`), so it neither closes nor repeats the task's situation, says once that the hub does
    not tell and waits, and attaches when the session's pane runs."""
    task = uuid7()
    person = Person([answer_of(task, "working")] * 4, [0])
    person.install(monkeypatch)
    rows = (("requested", None), ("requested", None), ("stopped", None), ("working", DEVICE))
    asked = child_rows(monkeypatch, task, *rows, facts=False)  # the first row is the check of `window_open`
    mac = Mac(tmp_path, present={SSH})
    local = mac.make()
    local.attach = person.attach
    assert window.window_open(signed_in_stub(), local, task, CHILD) == {
        "task_id": task,
        "url": link(task),
        "opened": "attached",
        "connections": 1,
    }
    assert asked == [CHILD] * 4
    text = mac.text()
    assert text.count(window.UNKNOWN_SESSION.format(task=task)) == 1  # said once, not at every look
    assert window.ENDED_SESSION.format(task=task) not in text  # an unknown state never closes the window
    assert window.STARTING not in text  # no client state rule
    assert window.AGAIN not in text
    assert mac.slept == [window.RETRY_S, window.RETRY_S]
    assert [session for session, _slot, _target, _ssh in person.attached] == [CHILD]


def test_open_with_a_session_that_is_not_the_tasks_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    task = uuid7()
    monkeypatch.setattr(tasks, "task_answer", lambda _account, _task: answer_of(task, "working"))
    child_rows(monkeypatch, uuid7(), ("working", DEVICE))  # a session of another task
    mac = Mac(tmp_path, present={SSH})
    with pytest.raises(PlatformError) as refused:
        window.window_open(signed_in_stub(), mac.make(), task, CHILD)
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "session_not_in_task")
    assert "task show" in str(refused.value.to_json()["next"])
    with pytest.raises(PlatformError) as malformed:
        window.window_open(signed_in_stub(), mac.make(), task, "not-a-session")
    assert malformed.value.code == "invalid_argument"
    assert mac.calls == []


def test_open_with_a_session_outside_a_terminal_names_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = uuid7()
    monkeypatch.setattr(tasks, "task_answer", lambda _account, _task: answer_of(task, "working"))
    child_rows(monkeypatch, task, ("idle", DEVICE))
    mac = Mac(tmp_path, tty=False, present={window.OSASCRIPT})
    assert window.window_open(signed_in_stub(), mac.make(), task, CHILD) == {
        "task_id": task,
        "url": link(task),
        "opened": "terminal",
    }
    assert f"{PROGRAM} window open {task} --session {CHILD}" in mac.calls[0][2]


def test_a_terminal_macos_does_not_let_open_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`osascript` fails (the person refused macOS's question whether the program may control Terminal): no
    `opened: terminal`, but `terminal_refused` naming the setting and the command to run by hand."""
    mac = Mac(tmp_path, tty=False, present={window.OSASCRIPT}, codes={window.OSASCRIPT: 1})
    with pytest.raises(PlatformError) as refused:
        window.window_url(mac.make(), f"dfx-agent://open?task={uuid7()}&session={CHILD}")
    assert refused.value.code == "terminal_refused"
    assert "Privacy & Security > Automation" in str(refused.value.to_json()["next"])
    assert str(refused.value.fields["open"]).endswith(f"--session {CHILD}")


# --- the link of the button and its handler ---

LINK_TASK = "0193a000-0000-7000-8000-0000000000a1"
LINK = f"dfx-agent://open?task={LINK_TASK}&session={CHILD}"


def test_the_handler_takes_only_the_exact_link_and_opens_that_session_in_terminal(tmp_path: Path) -> None:
    mac = Mac(tmp_path, tty=False, present={window.OSASCRIPT})
    assert window.window_url(mac.make(), LINK) == {"task_id": LINK_TASK, "session_id": CHILD, "opened": "terminal"}
    ((osascript, _e, script, _e2, activate),) = mac.calls
    assert osascript == window.OSASCRIPT
    assert script == f'tell application "Terminal" to do script "{PROGRAM} window open {LINK_TASK} --session {CHILD}"'
    assert activate == 'tell application "Terminal" to activate'
    # without the Terminal app (no Mac): the command to run by hand
    bare = Mac(tmp_path, tty=False, present=set())
    assert window.window_url(bare.make(), LINK)["open"] == f"{PROGRAM} window open {LINK_TASK} --session {CHILD}"
    assert bare.calls == []


@pytest.mark.parametrize(
    "link",
    [
        "",
        f"https://open?task={LINK_TASK}&session={CHILD}",  # another scheme
        f"DFX-AGENT://open?task={LINK_TASK}&session={CHILD}",  # upper case
        f"dfx-agent://run?task={LINK_TASK}&session={CHILD}",  # another action
        f"dfx-agent://open/?task={LINK_TASK}&session={CHILD}",
        f"dfx-agent://open?session={CHILD}&task={LINK_TASK}",  # another order
        f"dfx-agent://open?task={LINK_TASK}",  # no session
        f"dfx-agent://open?task={LINK_TASK}&session={CHILD}&cmd=x",  # an extra parameter
        f"dfx-agent://open?task={LINK_TASK}&session={CHILD}#x",
        f"dfx-agent://open?task={LINK_TASK}&session={CHILD}\n",  # a line break
        f"dfx-agent://open?task={LINK_TASK}&session={CHILD};touch /tmp/x",
        f"dfx-agent://open?task={LINK_TASK}&session={CHILD.upper()}",
        f"dfx-agent://open?task={LINK_TASK}&session=$(id)-0000-7000-8000-0000000000e9",
        f"dfx-agent://open?task={LINK_TASK}&session=0193a000-0000-4000-8000-0000000000e9",  # no UUIDv7
        f"dfx-agent://open?task=%30193a000-0000-7000-8000-0000000000a1&session={CHILD}",  # encoded
        f"dfx-agent://open?task={LINK_TASK}&session={CHILD}" + "x" * 200,
    ],
)
def test_the_handler_refuses_every_other_link_and_runs_nothing(tmp_path: Path, link: str) -> None:
    mac = Mac(tmp_path, tty=False, present={window.OSASCRIPT})
    with pytest.raises(PlatformError) as refused:
        window.window_url(mac.make(), link)
    assert (refused.value.code, refused.value.fields["reason"]) == ("invalid_argument", "link_invalid")
    assert "dfx-agent://open?task=<task_id>&session=<session_id>" in str(refused.value.to_json()["next"])
    assert mac.calls == []


def test_window_url_on_the_command_line_needs_no_pairing(tool: Tool) -> None:
    """The handler runs `agent-platform window url LINK`: it asks the hub nothing (the window it opens does), so it
    works before anything else; here without Terminal (Linux) it names the command."""
    code, shown = tool.run("window", "url", LINK)
    assert code == 0
    assert (shown["task_id"], shown["session_id"], shown["opened"]) == (LINK_TASK, CHILD, "none")
    assert shown["open"].endswith(f" window open {LINK_TASK} --session {CHILD}")
    code, shown = tool.run("window", "url", LINK.replace("open?", "run?"))
    assert code != 0
    assert (shown["error"], shown["reason"]) == ("invalid_argument", "link_invalid")


def test_window_open_with_a_session_on_the_command_line(tool: Tool, hub: HubFake, account: User) -> None:
    """Through the real `GET /v1/sessions/{id}` of the hub double: a subagent of the task opens (here without a
    terminal and without Terminal: the command is named), one of another task is refused, an unknown one too."""
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    task = new_task(tool, wg, "With a subagent")
    other = new_task(tool, wg, "Another task")
    child = add_session(hub, task)
    state_of(hub).rows[child].update(depth=1, parent_session_id=add_session(hub, task))
    code, shown = tool.run("window", "open", task, "--session", child)
    assert code == 0
    assert (shown["opened"], shown["open"].split(" window ")[1]) == ("none", f"open {task} --session {child}")
    code, shown = tool.run("window", "open", other, "--session", child)
    assert (code != 0, shown.get("reason")) == (True, "session_not_in_task")
    code, shown = tool.run("window", "open", task, "--session", uuid7())
    assert code != 0


OSACOMPILE_PLIST = {"CFBundleIdentifier": "com.apple.ScriptEditor.id.link", "CFBundleExecutable": "applet"}


def handler_mac(tmp_path: Path, **codes: int) -> tuple[Mac, window.Local]:
    """A Mac with `osacompile`: the double builds the applet bundle like the real one (an `Info.plist` with Script
    Editor's identifier, the compiled script) unless `codes` makes it fail; `codesign` and `lsregister` only answer."""
    mac = Mac(tmp_path, present={window.OSACOMPILE, window.OSASCRIPT}, codes=dict(codes))
    local = mac.make()
    plain = local.run

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        done = plain(argv, **options)
        if argv[0] == window.OSACOMPILE and done.returncode == 0:
            bundle = Path(argv[2]) / "Contents"
            (bundle / "Resources" / "Scripts").mkdir(parents=True)
            (bundle / "Resources" / "Scripts" / "main.scpt").write_bytes(Path(argv[3]).read_bytes())
            (bundle / "Info.plist").write_bytes(plistlib.dumps(OSACOMPILE_PLIST))
        return done

    local.run = run
    return mac, local


def test_install_registers_the_handler_and_a_reinstall_changes_nothing(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    mac, local = handler_mac(tmp_path)
    account_ = signed_in(tool)
    first = window.window_install(account_, local, None, None)
    app = tmp_path / "home" / "Applications" / window.HANDLER_APP
    assert (first["handler"], first["done"]) == (str(app), ["icon", "handler"])
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == window.HANDLER_ID
    assert info["CFBundleURLTypes"] == [{"CFBundleURLName": "DFX Agent session", "CFBundleURLSchemes": ["dfx-agent"]}]
    assert info["LSUIElement"] is True
    assert info["CFBundleExecutable"] == "applet"  # what osacompile made stays
    source = (app / "Contents" / "Resources" / window.HANDLER_SOURCE).read_text(encoding="utf-8")
    assert source == (app / "Contents" / "Resources" / "Scripts" / "main.scpt").read_text(encoding="utf-8")
    # the applet hands the link on as one quoted argument to `window url`, and runs nothing else
    assert "on open location theLink" in source
    assert f'do shell script quoted form of "{PROGRAM}" & " window url " & quoted form of theLink' in source
    assert source.count("do shell script") == 1
    # a failure is said in an alert that names the Automation setting, never swallowed
    assert "on error\n\t\tdisplay alert" in source
    assert "Privacy & Security > Automation" in source
    # both buttons use the applet (ADR-106 section 3a); plain ASCII, so osacompile reads it in every encoding
    assert "For a screen, press the button in the browser again" in source
    assert source.isascii()
    assert [call[0] for call in mac.calls] == [window.OSACOMPILE, window.CODESIGN, window.LSREGISTER]
    assert mac.calls[1] == [window.CODESIGN, "--force", "--sign", "-", mac.calls[1][-1]]
    assert mac.calls[2] == [window.LSREGISTER, "-f", str(app)]
    # once more: nothing built, the handler only registered again
    mac.calls.clear()
    before = (app / "Contents" / "Info.plist").stat().st_mtime_ns
    again = window.window_install(account_, local, None, None)
    assert (again["handler"], again["done"]) == (str(app), [])
    assert mac.calls == [[window.LSREGISTER, "-f", str(app)]]
    assert (app / "Contents" / "Info.plist").stat().st_mtime_ns == before
    # the program moved: the handler is built again for its new place
    moved = window.Local({**local.environ}, run=local.run, exists=local.exists, program="/opt/new place/agent-platform")
    moved.say = mac.said.append
    assert window.install_handler(moved)["built"] is True
    text = (app / "Contents" / "Resources" / window.HANDLER_SOURCE).read_text(encoding="utf-8")
    assert '"/opt/new place/agent-platform"' in text


def test_the_handler_is_not_built_over_a_foreign_app_or_after_a_failed_build(tmp_path: Path) -> None:
    mac, local = handler_mac(tmp_path)
    app = tmp_path / "home" / "Applications" / window.HANDLER_APP
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.other"}))
    with pytest.raises(PlatformError) as foreign:
        window.install_handler(local)
    assert (foreign.value.code, foreign.value.fields["reason"]) == ("install_failed", "handler_foreign_app")
    assert "Move it away" in str(foreign.value.to_json()["next"])
    assert plistlib.loads((app / "Contents" / "Info.plist").read_bytes())["CFBundleIdentifier"] == "com.example.other"
    (app / "Contents" / "Info.plist").write_text("not a plist")  # unreadable: not ours either
    with pytest.raises(PlatformError):
        window.install_handler(local)
    shutil.rmtree(app)
    target = tmp_path / "elsewhere.app"
    target.mkdir()
    app.symlink_to(target)  # a link is never replaced
    with pytest.raises(PlatformError):
        window.install_handler(local)
    app.unlink()
    assert mac.calls == []
    for failing, reason, tool_name in (
        (window.OSACOMPILE, "handler_osacompile", "`osacompile`"),
        ("--sign", "handler_codesign", "`codesign`"),
    ):
        mac, local = handler_mac(tmp_path, **{failing: 1})
        with pytest.raises(PlatformError) as failed:
            window.install_handler(local)
        assert (failed.value.code, failed.value.fields["reason"]) == ("install_failed", reason)
        step = str(failed.value.to_json()["next"])
        assert tool_name in step
        assert "window install" in step
        assert "--session" in step
        assert not app.exists()
    # a former handler of ours with another script is replaced
    mac, local = handler_mac(tmp_path)
    window.install_handler(local)
    (app / "Contents" / "Resources" / window.HANDLER_SOURCE).write_text("old", encoding="utf-8")
    assert window.install_handler(local)["built"] is True
    plist = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    plist["CFBundleURLTypes"] = "broken"
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(plist))
    with pytest.raises(PlatformError):  # no longer ours by its plist: left alone
        window.install_handler(local)


def test_only_a_plist_of_the_handlers_own_form_is_the_handlers(tmp_path: Path) -> None:
    app = tmp_path / "x.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(["a list, not a dictionary"]))
    assert window._plist(app) is None
    assert window._plist(tmp_path / "missing.app") is None
    ours = {"CFBundleIdentifier": window.HANDLER_ID, "CFBundleURLTypes": [{"CFBundleURLSchemes": ["dfx-agent"]}]}
    assert window._ours(ours)
    assert not window._ours({**ours, "CFBundleURLTypes": ["not a dictionary"]})
    assert not window._ours({**ours, "CFBundleURLTypes": [{"CFBundleURLSchemes": ["dfx-agent", "https"]}]})
    assert not window._ours({**ours, "CFBundleIdentifier": "com.example.other"})
    assert not window._ours(None)


def test_an_osacompile_that_made_no_bundle_is_a_failed_build(tmp_path: Path) -> None:
    """`osacompile` answers 0 but left no readable bundle: nothing is signed, registered or put in place."""
    mac = Mac(tmp_path, present={window.OSACOMPILE})
    with pytest.raises(PlatformError) as failed:
        window.install_handler(mac.make())
    assert (failed.value.code, failed.value.fields["reason"]) == ("install_failed", "handler_osacompile")
    assert [call[0] for call in mac.calls] == [window.OSACOMPILE]
    assert not (tmp_path / "home" / "Applications" / window.HANDLER_APP).exists()


def test_install_rewrites_a_desktop_program_that_is_a_dangling_link(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path
) -> None:
    """A missing program file is told from an unreadable one by the read itself (CONTRIBUTING.md "Python versions"):
    a link to nothing is written through, as before."""
    desktop = tmp_path / "home" / "Desktop"
    desktop.mkdir(parents=True)
    target = tmp_path / "gone.command"
    (desktop / window.COMMAND_FILE).symlink_to(target)
    assert window.window_install(signed_in(tool), Mac(tmp_path, present=set()).make(), None, None)["done"] == ["icon"]
    assert target.read_text(encoding="utf-8").startswith("#!/bin/sh\n# DFX Cloud Task:")


def test_without_osacompile_no_handler_is_installed_and_the_person_is_told(tmp_path: Path) -> None:
    mac = Mac(tmp_path, present=set())
    assert window.install_handler(mac.make()) == {"handler": None, "built": False}
    assert window.NO_HANDLER in mac.text()
    assert mac.calls == []


def test_a_program_path_with_umlauts_reaches_terminal_as_it_is(tmp_path: Path) -> None:
    """AppleScript string literals know no `\\uXXXX`: the Terminal command keeps non-ASCII characters as they are."""
    mac = Mac(tmp_path, tty=False, present={window.OSASCRIPT})
    local = mac.make()
    local.program = "/opt/zoë/Programme/agent-platform"
    window.window_url(local, LINK)
    script = mac.calls[0][2]
    assert script == (
        'tell application "Terminal" to do script "\'/opt/zoë/Programme/agent-platform\' window open'
        f' {LINK_TASK} --session {CHILD}"'
    )
    assert "\\u" not in script


@pytest.mark.parametrize(
    "plist",
    [
        b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>CFBundleIdentifier</key>',
        b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>When</key><date>no date</date>'
        b"</dict></plist>",
        b"bplist00garbage",
    ],
)
def test_a_cut_off_or_malformed_plist_is_no_handler_of_ours(tmp_path: Path, plist: bytes) -> None:
    """A bundle whose `Info.plist` is cut off or holds a bad value is not ours: it is left alone with the step that
    names it, never an unhandled error."""
    _mac, local = handler_mac(tmp_path)
    app = tmp_path / "home" / "Applications" / window.HANDLER_APP
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plist)
    assert window._plist(app) is None
    with pytest.raises(PlatformError) as foreign:
        window.install_handler(local)
    assert (foreign.value.code, foreign.value.fields["reason"]) == ("install_failed", "handler_foreign_app")


def test_a_program_path_with_a_line_break_is_no_applescript() -> None:
    assert window._applescript('/opt/a "b"\\c') == '"/opt/a \\"b\\"\\\\c"'
    with pytest.raises(PlatformError):
        window._applescript("/opt/a\nb")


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
        # the marks of a remote child's turn (ADR-631 section 7) are no line, as they are no row of the web's chat
        ("session.status", {"state": "working", "reason": "instruction_accepted", "details": {"instruction_id": push}}),
        ("session.status", {"state": "idle", "reason": "instruction_ended", "details": {"instruction_id": push}}),
        ("session.status", {"state": "waiting", "waiting_for": "github_connection"}),
        ("session.status", {"state": "skills", "outcome": "loaded", "origin": "org", **SKILLS_SOURCE,
                            "sha": "c" * 40, "skills": ["review-rules"], "error": None}),
        ("session.status", {"state": "skills", "outcome": "failed", "origin": "wg", **SKILLS_SOURCE,
                            "sha": None, "skills": [], "error": "source_not_found"}),
        ("session.status", {"state": "skills", "outcome": "failed", "origin": "org", "repo": None, "ref": None,
                            "manifest": None, "sha": None, "skills": [], "error": "settings_unreadable"}),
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
    # the task's page as the last read named it (`agent_platform.weblinks`)
    assert result["url"] == tool.run("task", "show", "--task", task)[1]["task"]["url"]
    assert result["url"].endswith(f"/t/{task}")
    assert text.startswith(f"Task {task} on agent.dfx.swiss. The session runs there")
    lines = [
        "] Ada wrote:\nFix the login bug\n",  # the name also for the reader (the owner's rule for the window: no "You")
        "] Agent:\nDone.[2J It works.\n",  # the escape character is gone: nothing acts on the person's terminal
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
        # ADR-433: the skill set of a start, loaded or not (review 2 of #433)
        "]   organization skills: 1 of example-org/team-skills @ main at cccccccccccc\n",
        "] ! the organization's skills could not be used (source_not_found): example-org/team-skills @ main\n",
        "] ! the organization's skills could not be used (settings_unreadable): the organization's setting\n",
        "] ! the session reported an error: gateway_route\n",
        "]   work VM exec running pytest\n",
        "]   work VM created wvm-00000001\n",
        "] Ada wrote:\nUse PostgreSQL.\n",
    ]
    positions = [text.find(line) for line in lines]
    assert -1 not in positions, [line for line, at in zip(lines, positions, strict=True) if at < 0]
    assert positions == sorted(positions)  # in the order of the log, from its beginning
    assert "allow" not in text  # hook records are left out
    assert "instruction_accepted" not in text  # and the turn marks of a remote child
    assert "instruction_ended" not in text
    # the situation is said once, not again while it does not change
    assert text.count("== The task waits for a place to run (task_waiting)") == 1
    # live: what arrives later is shown in the next read
    mac.said.clear()
    tool.run("task", "prompt", "--task", task, "--text", "And a test.")
    window.window_log(signed_in(tool), mac.make(), task, rounds=1)
    assert "And a test." in mac.text()


def test_log_says_up_to_when_the_tool_records_are_gone(tool: Tool, hub: HubFake, account: User, tmp_path: Path) -> None:
    """ADR-3022: once above the log, with the hub's time; nothing for a task that began later."""
    _other, _bob, _org, wg = reader(tool, hub, tmp_path)
    task = new_task(tool, wg, "Old work")
    line = "== Records of tools and reads from before 2026-11-07T12:00:00.000Z are no longer stored."
    mac = Mac(tmp_path)
    window.window_log(signed_in(tool), mac.make(), task, rounds=1)
    assert "no longer stored" not in mac.text()
    hub.tasks[task]["contents_expired_before"] = "2026-11-07T12:00:00.000Z"
    mac = Mac(tmp_path)
    window.window_log(signed_in(tool), mac.make(), task, rounds=2)
    assert mac.text().count(line) == 1
    assert mac.text().index(line) < mac.text().index("Old work")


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
         "The session waits for an answer of a person (in its window, the browser or `agent-platform task answer`)."),
        ({"state": "idle"}, {"task_id": task, "category": "needs_decision", "reason": "approval"},
         "The session waits for an answer of a person (in its window, the browser or `agent-platform task answer`)."),
        ({"state": "idle"}, {"task_id": task, "category": "needs_decision", "reason": "merge"},
         "The session finished its turn; its pull request waits for a person's merge."),
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "pull_review_missing"},
         "The session finished its turn; a review of the current head of its pull request is missing."),
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "pull_hub_merge"},
         "The session finished its turn; its pull request is ready, and the hub merges it by itself."),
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
        ({"state": "idle"}, {"task_id": task, "category": "blocked", "reason": "model_retry", "hub_next": "continues"},
         "The model provider refused the session's last request; the session waits, and the platform continues its turn"
         " by itself."),
        ({"state": "idle"}, {"task_id": task, "category": "blocked", "reason": "model_retry", "hub_next": "unknown"},
         diagnose.REASONS["task_unknown"]),
        ({"state": "pending", "state_reason": "github_wait", "state_at": "2026-12-02T10:00:00.000Z"},
         {"task_id": task, "category": "pending", "reason": "github_wait", "hub_next": "continues"},
         "Nothing of the task works now: it waits (github_wait) since 2026-12-02T10:00:00.000Z and goes on by itself."),
        ({"state": "pending"},
         {"task_id": task, "category": "pending", "reason": "github_wait", "hub_next": "unknown"},
         "Nothing of the task works now: it waits (github_wait) since 2026-12-02T10:00:00.000Z. Whether it goes on is"
         " unknown: the computer it depends on does not answer, or the hub has not derived the next step yet."),
        # a resting task may go on by itself, and what nobody knows is said as such (ADR-4783)
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "idle", "hub_next": "continues"},
         diagnose.REASONS["task_continues"]),
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "idle", "hub_next": "unknown"},
         diagnose.REASONS["task_unknown"]),
        ({"state": "working"}, {"task_id": task, "category": "working", "reason": "operation", "hub_next": "works"},
         "The session works."),
        ({"state": "idle"}, {"task_id": task, "category": "blocked", "reason": "wake_pending"},
         "A step the session waited for has ended; the platform is waking the session, which goes on by itself."),
        ({"state": "idle"}, {"task_id": task, "category": "blocked", "reason": "wake_unknown"},
         "A step the session waited for has ended, but the session's device is not reachable: whether the session"
         " works is unknown."),
        ({"state": "idle"}, {"task_id": task, "category": "blocked", "reason": "wake_undelivered"},
         "The task is stuck: a step the session waited for has ended, but the platform could not wake the session"),
        # the record of another task, and a record that needs nobody, say nothing of their own
        ({"state": "idle"}, {"task_id": uuid7(), "category": "needs_decision", "reason": "question"},
         "The session finished its turn and waits for the next prompt."),
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "idle"},
         "The session finished its turn and waits for the next prompt."),
        ({"state": "idle"}, {"task_id": task, "category": "done", "reason": "unstarted"},
         "Nobody has started an agent on this task yet; a prompt starts it."),
        ({"state": "idle"}, None, "The session finished its turn and waits for the next prompt."),
        ({"state": "failed", "state_reason": "model_access_unavailable"}, None,
         "The session failed (model_access_unavailable): Connect the model access"),
        ({"state": "failed", "state_reason": None}, None,
         "The session failed (no reason given): Send the prompt again"),
        ({"state": "closed"}, {"task_id": task, "category": "needs_decision"},
         "The task is closed. A prompt opens it again."),
        ({"state": "closed"}, None, "The task is closed. A prompt opens it again."),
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
    assert "== The session's start is stuck: A session of the task has been starting on its device" in mac.text()
    # so is a resume that does not end
    row.update(state="working")
    since = [{"state": "resuming", "at": "2026-01-01T00:00:00.000Z"}]
    hub.tasks[task]["sessions"] = [{"session": {**stuck, "state": "resuming"}, "transitions": since}]
    mac = Mac(tmp_path)
    window.window_log(signed_in(tool), mac.make(), task, rounds=1)
    assert "== The session's resume is stuck: A paused session of the task has been resuming" in mac.text()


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
    refused = window.window_log(signed_in(tool), mac.make(), task, rounds=1)
    assert "== agent.dfx.swiss refused it: hub_refused (forbidden)." in mac.text()
    assert refused["url"] is None  # no read named the task: no link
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


# --- the command line ---


def test_commands_run_the_window_on_this_computer(
    tool: Tool, hub: HubFake, account: User, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = Mac(tmp_path, tty=False, present=set())
    monkeypatch.setattr(window, "local_for", lambda _environ: mac.make())
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    code, made = tool.run("window", "new", "--wg", wg)
    assert code == 0, made
    task = made["task_id"]
    assert made["opened"] == "none"
    # ADR-641: the window's task on a chosen model
    code, chosen = tool.run("window", "new", "--wg", wg, "--model", "claude-sonnet-5-5")
    assert code == 0, chosen
    assert hub.tasks[chosen["task_id"]]["task"]["model_id"] == "claude-sonnet-5-5"
    assert tool.run("window", "new", "--wg", wg, "--model", "bad model")[1]["reason"] == "model_invalid"
    assert tool.run("window", "open", task)[1]["opened"] == "none"
    assert tool.run("window", "install", "--wg", wg)[1]["done"] == ["icon"]
    assert tool.run("window", "list")[0] != 0  # gone with the two-pane window
    assert tool.run("window", "input", task)[0] != 0
    seen: list[Any] = []

    def log(_account: Any, _local: Any, task_: str) -> dict[str, Any]:
        seen.append(task_)
        return {"task_id": task_}

    monkeypatch.setattr(window, "window_log", log)
    assert tool.run("window", "log", task)[1]["task_id"] == task
    assert seen == [task]
    assert window.clean("a\x1b[31mb\x07c\x9bd\n\te") == "a[31mbcd\n\te"


def test_task_create_takes_a_given_task_id(tool: Tool, hub: HubFake, account: User) -> None:
    wg = hub.orgs[next(iter(hub.orgs))].log.state.default_wg
    task = uuid7()
    assert tasks.task_create(signed_in(tool), wg, "Given", task=task)["task_id"] == task
    with pytest.raises(PlatformError):
        tasks.task_create(signed_in(tool), wg, "Given", task="x")
    # without a text (the window's start, E-56) only with a title and never an analysis
    for options in ({}, {"title": "T", "analysis": {"scope": "wg"}}):
        with pytest.raises(PlatformError) as refused:
            tasks.task_create(signed_in(tool), wg, None, **options)  # type: ignore[arg-type]
        assert refused.value.code == "invalid_argument"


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
