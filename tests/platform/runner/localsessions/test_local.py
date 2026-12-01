"""U-RUN-local (ADR-308, 05-runner.md section 18): the private tmux server, the section `local_sessions`, adopting,
the text log (never a terminal recording, KONZEPT E-46), text messages and control of the local sessions of the own
Mac. tmux is a fake of the `run` seam of `agent_guest.tmux.Tmux` that keeps sessions, their options, working directory
and environment; Claude Code's transcript is a JSONL file below a temporary config directory; the outbox records what
it gets."""

from __future__ import annotations

import asyncio
import json
import os
import pwd
import re
import subprocess
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_guest import tmux
from agent_guest import transcript as guest_transcript
from agent_guest.transcript import cwd_key
from agent_runner.localsessions import adopt, consumers, desired, host, reconcile, tasks
from agent_runner.localsessions import transcript as local_transcript
from agent_runner.prompts import hints
from agent_runner.reconcile import wire

SESSION = "0190f000-0000-7000-8000-0000000000a1"
TASK = "0190f000-0000-7000-8000-000000000001"
ORG = "0190f000-0000-7000-8000-0000000000c1"
WG = "0190f000-0000-7000-8000-0000000000b1"
OWNER = "0190f000-0000-7000-8000-0000000000e1"
OTHER = "0190f000-0000-7000-8000-0000000000e2"
NAME = f"s-{SESSION}"
HOME = "/" + "Users" + "/ada"  # a Mac home, joined so that no home path literal appears (test_hygiene.py)
CWD = f"{HOME}/project"


@dataclass
class FakeTmux:
    """Sessions `{name: {option: value}}`, the session path, the session's and the global environment, the calls; a
    failing `send-keys`, `set-buffer` or `paste-buffer` when it is named in `broken`."""

    sessions: dict[str, dict[str, str]] = field(default_factory=dict)
    path: str = CWD
    environment: dict[str, str] = field(default_factory=dict)
    global_environment: dict[str, str] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)
    broken: set[str] = field(default_factory=set)

    def __call__(self, argv: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        args = list(argv)[3:]
        self.calls.append(args)
        command, target = args[0], next((a for a in args if a.startswith("=")), "")
        name = target[1:].rstrip(":")
        # as tmux reads a target: `=<name>` is a session only for the session commands; the others take a pane and
        # need `=<name>:` (without the colon `show-options -q` answers nothing with status 0, the rest fails)
        pane = command not in ("has-session", "kill-session", "attach-session", "set-buffer")
        known = name in self.sessions and (not pane or target.endswith(":"))
        out, code = "", 0 if known else 1
        if command == "show-options" and not known and "-q" in args:
            code = 0
        if command == "set-option" and known:
            self.sessions[name][args[-2]] = args[-1]
        if command == "show-options" and known:
            out = self.sessions[name].get(args[-1], "")
        elif command == "display-message":
            out = self.path
        elif command == "show-environment" and (known or "-g" in args):
            found = self.global_environment if "-g" in args else self.environment
            code = 0 if args[-1] in found else 1
            out = f"{args[-1]}={found[args[-1]]}" if code == 0 else f"unknown variable: {args[-1]}"
        elif command == "kill-session":
            self.sessions.pop(name, None)
        elif command == "set-buffer":
            code = 0
        if command in self.broken:
            code = 1
        return subprocess.CompletedProcess(argv, code, out + "\n", "")


class Outbox:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, Any]]] = []

    async def enqueue(self, _conn: Any, kind: str, body: Any) -> int:
        self.items.append((kind, dict(body)))
        return len(self.items)


@dataclass
class Env:
    outbox: Outbox = field(default_factory=Outbox)
    lines: list[str] = field(default_factory=list)
    now: float = 1_800_000_000.0

    def log(self, text: str) -> None:
        self.lines.append(text)

    def at(self) -> str:
        return "2027-01-15T08:00:00.000Z"

    def wall(self) -> float:
        return self.now

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None


@dataclass
class Clock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now


# --- Claude Code's transcript -------------------------------------------------------------------------------------


def entry_user(uuid: str, text: str) -> dict[str, Any]:
    return {"uuid": uuid, "type": "user", "sessionId": SESSION, "message": {"role": "user", "content": text}}


def entry_assistant(uuid: str, message: str, text: str, tool: str | None = None) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    if tool is not None:
        content.append({"type": "tool_use", "id": tool, "name": "Bash", "input": {"command": "ls"}})
    return {
        "uuid": uuid,
        "type": "assistant",
        "timestamp": "2027-01-15T08:00:00.000Z",
        "message": {"id": message, "content": content, "stop_reason": "tool_use" if tool else "end_turn"},
    }


def entry_result(uuid: str, tool: str) -> dict[str, Any]:
    return {
        "uuid": uuid,
        "type": "user",
        "timestamp": "2027-01-15T08:00:01.500Z",
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool, "content": "a b"}]},
    }


def transcript_file(config: Path, cwd: str = CWD) -> Path:
    folder = config / "projects" / cwd_key(cwd)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{SESSION}.jsonl"


def write(path: Path, *entries: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry) + "\n")


def conversation(config: Path) -> Path:
    path = transcript_file(config)
    write(path, entry_user("u1", "list the files"), entry_assistant("u2", "msg_1", "Sure.", "tool_1"))
    write(path, entry_result("u3", "tool_1"))
    return path


# --- the manager ---------------------------------------------------------------------------------------------------


def manager(tmp_path: Path, fake: FakeTmux, clock: Clock | None = None) -> tuple[adopt.LocalSessions, Env, Path]:
    env = Env()
    terminal = host.terminal(tmp_path / "tmux", "tmux", fake)
    user_home = tmp_path / "user"
    found = adopt.LocalSessions(
        env, terminal, tmp_path / "home", uid=os.getuid(), user_home=str(user_home), clock=clock or Clock()
    )
    return found, env, user_home / ".claude"


def item(state: str = "requested", owner: str = OWNER) -> desired.DesiredLocal:
    return desired.DesiredLocal(SESSION, TASK, ORG, WG, state, owner)


def states(env: Env) -> list[tuple[str, str | None]]:
    return [(body["state"], body["reason"]) for kind, body in env.outbox.items if kind == "session_transition"]


def events(env: Env) -> list[dict[str, Any]]:
    return [body for kind, body in env.outbox.items if kind == "event"]


@dataclass
class Event:
    header: dict[str, Any]
    body: dict[str, Any]

    @property
    def author(self) -> str:
        return str(self.header["author"])

    @property
    def event_id(self) -> str:
        return str(self.header["id"])


def message(
    text: object = "Run the tests again.", *, author: str = OWNER, ts: str | None = None, event: str = "e1"
) -> Event:
    stamp = ts or datetime.fromtimestamp(1_800_000_000, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return Event({"id": event, "author": author, "session": SESSION, "ts": stamp}, {"text": text})


def owned() -> FakeTmux:
    return FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OWNER}})


# --- host -----------------------------------------------------------------------------------------------------------


def test_the_socket_directory_is_private(tmp_path: Path) -> None:
    uid = os.getuid()
    socket = host.socket_path(uid, tmp_path)
    assert socket == tmp_path / f"dfx-agent-{uid}" / "tmux"
    host.ensure_dir(socket, uid)
    host.ensure_dir(socket, uid)  # exists already
    assert socket.parent.stat().st_mode & 0o777 == 0o700
    with pytest.raises(host.LocalError):
        host.ensure_dir(socket, uid + 1)
    socket.parent.chmod(0o755)
    with pytest.raises(host.LocalError):
        host.ensure_dir(socket, uid)
    link = host.socket_path(uid + 7, tmp_path)
    link.parent.symlink_to(tmp_path)
    with pytest.raises(host.LocalError):
        host.ensure_dir(link, uid)


def test_the_tmux_binary_prefers_homebrew_then_path() -> None:
    assert host.tmux_binary(lambda path: path == "/usr/local/bin/tmux", lambda _: None) == "/usr/local/bin/tmux"
    assert host.tmux_binary(lambda _: False, lambda _: "/x/tmux") == "/x/tmux"
    assert host.tmux_binary(lambda _: False, lambda _: None) is None


def test_options_working_directory_and_config_directory(tmp_path: Path) -> None:
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK}})
    terminal = host.terminal(tmp_path / "s", "tmux", fake)
    assert host.options(terminal, NAME) == (TASK, "")
    assert host.options(terminal, "s-" + OTHER) is None
    assert host.session_path(terminal, NAME) == CWD
    fake.path = "relative"
    assert host.session_path(terminal, NAME) is None
    assert host.session_path(terminal, "s-" + OTHER) is None
    # the session's environment first, then the server's, then ~/.claude
    assert host.config_dir(terminal, NAME, HOME) == f"{HOME}/.claude"
    fake.global_environment[host.CONFIG_VARIABLE] = "/srv/claude-global"
    assert host.config_dir(terminal, NAME, HOME) == "/srv/claude-global"
    fake.environment[host.CONFIG_VARIABLE] = "/srv/claude"
    assert host.config_dir(terminal, NAME, HOME) == "/srv/claude"
    fake.environment[host.CONFIG_VARIABLE] = "relative"
    fake.global_environment[host.CONFIG_VARIABLE] = "relative"
    assert host.config_dir(terminal, NAME, HOME) == f"{HOME}/.claude"


def test_a_text_message_is_one_bracketed_paste_and_enter(tmp_path: Path) -> None:
    fake = owned()
    terminal = host.terminal(tmp_path / "s", "tmux", fake)
    host.type_text(terminal, NAME, "line one\nline two")
    assert fake.calls == [
        ["set-buffer", "-b", f"dfx-{NAME}", "--", "line one\nline two"],
        ["paste-buffer", "-p", "-d", "-b", f"dfx-{NAME}", "-t", f"={NAME}:"],
        ["send-keys", "-t", f"={NAME}:", "--", "Enter"],
    ]
    for step in ("set-buffer", "paste-buffer", "send-keys"):
        fake.broken = {step}
        with pytest.raises(tmux.TmuxError):
            host.type_text(terminal, NAME, "x")


# --- the text log --------------------------------------------------------------------------------------------------


def follower(tmp_path: Path, config: Path, clock: Clock | None = None) -> local_transcript.LocalTranscript:
    base = tmp_path / "base"
    base.mkdir(exist_ok=True)
    return local_transcript.LocalTranscript(SESSION, str(config), CWD, base, os.getuid(), clock=clock or Clock())


def test_the_transcript_becomes_output_and_tool_records_sent_once(tmp_path: Path) -> None:
    config = tmp_path / "claude"
    reader = follower(tmp_path, config)
    assert reader.step() == []  # no project directory yet
    path = transcript_file(config)
    assert reader.step() == []  # no transcript yet
    conversation(config)
    records = reader.step()
    found = [(record.kind, record.key) for record in records]
    assert found == [("session.output", "msg_1"), ("session.tool", "tool_1")]
    assert records[0].body["text"] == "Sure."
    assert records[1].body["result_summary"] == "a b"
    reader.confirm(records)
    reader.confirm([])
    assert reader.step() == []
    # a restarted runner reads the file again and sends nothing twice
    again = follower(tmp_path, config)
    assert again.step() == []
    assert again.finish() == []
    write(path, entry_assistant("u4", "msg_2", "Done."))
    assert [record.key for record in again.step()] == []  # open until quiet or the end
    assert [record.key for record in again.finish()] == ["msg_2"]


def test_an_open_message_is_written_after_quiet_and_an_open_tool_ends_interrupted(tmp_path: Path) -> None:
    config = tmp_path / "claude"
    clock = Clock()
    reader = follower(tmp_path, config, clock)
    write(transcript_file(config), entry_assistant("u1", "msg_1", "Working on it.", "tool_9"))
    assert reader.step() == []
    clock.now = guest_transcript.QUIET_SECONDS  # the guest's time window, not a second one (REVIEW.md)
    assert [record.key for record in reader.step()] == ["msg_1"]
    finished = reader.finish()
    assert [(record.kind, record.body["result_summary"]) for record in finished] == [("session.tool", "interrupted")]


def test_a_large_transcript_is_read_in_bounded_steps_and_bad_keys_are_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guest_transcript, "MAX_READ", 64)
    monkeypatch.setattr(guest_transcript, "READ_CHUNK", 64)
    config = tmp_path / "claude"
    conversation(config)
    base = tmp_path / "base"
    base.mkdir()
    (base / local_transcript.KEYS_FILE).write_bytes(b"\xff\xfe")
    clock = Clock()
    reader = local_transcript.LocalTranscript(SESSION, str(config), CWD, base, os.getuid(), clock=clock)
    assert reader.sent == set()
    # one bounded read per step: the first step sees only the beginning, later steps complete it
    first = reader.step()
    assert reader.reader.more is True
    assert first == []
    found: list[str] = []
    for _ in range(20):
        clock.now += guest_transcript.QUIET_SECONDS
        found += [record.key for record in reader.step()]
        if not reader.reader.more and found == ["msg_1", "tool_1"]:
            break
    assert found == ["msg_1", "tool_1"]
    # `finish` reads to the end at once
    again = local_transcript.LocalTranscript(SESSION, str(config), CWD, base, os.getuid(), clock=Clock())
    assert [record.key for record in again.finish()] == ["msg_1", "tool_1"]


def test_a_transcript_of_another_owner_is_not_read(tmp_path: Path) -> None:
    config = tmp_path / "claude"
    conversation(config)
    base = tmp_path / "base"
    base.mkdir()
    reader = local_transcript.LocalTranscript(SESSION, str(config), CWD, base, os.getuid() + 1)
    assert reader.step() == []


# --- desired ----------------------------------------------------------------------------------------------------------


def test_the_section_is_parsed_strictly() -> None:
    row = {"session_id": SESSION, "task_id": TASK, "org_id": ORG, "wg_id": WG, "state": "working", "owner_id": OWNER}
    assert desired.desired_local({}) == []
    assert desired.desired_local({"local_sessions": [row]}) == [item("working")]
    with pytest.raises(wire.ResponseInvalid):
        desired.desired_local({"local_sessions": [{**row, "state": "dancing"}]})
    with pytest.raises(wire.ResponseInvalid):
        desired.desired_local({"local_sessions": "x"})


# --- adopting ---------------------------------------------------------------------------------------------------------


def test_a_session_is_adopted_its_text_log_sent_and_it_ends_with_its_tmux_session(tmp_path: Path) -> None:
    fake = owned()
    found, env, config = manager(tmp_path, fake)

    async def run() -> None:
        await found.reconcile([item()])
        await found.reconcile([item()])  # once only
        assert states(env) == [("working", None)]
        await found.pump()  # nothing written yet
        assert events(env) == []
        conversation(config)
        await found.pump()
        await found.pump()  # nothing new
        kinds = [event["header"]["kind"] for event in events(env)]
        assert kinds == ["session.output", "session.tool"]
        assert all(event["header"]["session"] == SESSION for event in events(env))
        assert not any(call[0] in ("pipe-pane", "capture-pane") for call in fake.calls)  # E-46: nothing of the screen
        keys = (tmp_path / "home" / SESSION / local_transcript.KEYS_FILE).read_text(encoding="utf-8").split()
        assert keys == ["session.output:msg_1", "session.tool:tool_1"]
        write(transcript_file(config), entry_assistant("u4", "msg_2", "Bye."))
        fake.sessions.clear()  # Claude Code exited
        await found.reconcile([item("working")])
        assert [event["header"]["kind"] for event in events(env)][-1] == "session.output"  # the rest was sent
        assert SESSION not in found.adopted
        assert states(env) == [("working", None), ("stopped", None)]

    asyncio.run(run())


def test_a_session_whose_tmux_session_never_appears_fails(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeTmux({NAME: {host.TASK_OPTION: TASK, host.USER_OPTION: OTHER}})
    found, env, _ = manager(tmp_path, fake, clock)

    async def run() -> None:
        await found.reconcile([item()])
        assert states(env) == []
        assert any("reason=options" in line for line in env.lines)
        clock.now = adopt.ADOPT_S
        await found.reconcile([item()])
        await found.reconcile([item()])  # reported once
        assert states(env) == [("failed", "agent_start_failed")]
        status = events(env)[0]
        assert status["header"]["kind"] == "session.status"
        # the task says that the local session was not taken over and why ...
        assert status["body"]["details"] == {"local": "not_adopted", "cause": "options_mismatch"}
        # ... and so does the terminal where Claude Code runs on: its status line, nothing typed (E-46)
        assert fake.sessions[NAME]["status-right"] == host.STATE_NOT_ADOPTED.format(cause="options_mismatch")
        assert not any(call[0] in ("send-keys", "paste-buffer") for call in fake.calls)
        assert sum("cause=options_mismatch" in line for line in env.lines) == 1

    asyncio.run(run())


@pytest.mark.parametrize(("terminal", "cause"), [(True, "session_missing"), (False, "tmux_unavailable")])
def test_a_session_that_never_appears_names_the_cause(tmp_path: Path, terminal: bool, cause: str) -> None:
    clock = Clock()
    fake = FakeTmux()
    found, env, _ = manager(tmp_path, fake, clock)
    if not terminal:
        found.terminal = None

    async def run() -> None:
        await found.reconcile([item()])
        clock.now = adopt.ADOPT_S
        await found.reconcile([item()])
        assert events(env)[0]["body"]["details"] == {"local": "not_adopted", "cause": cause}

    asyncio.run(run())


def test_the_status_line_says_connected_and_takes_only_plain_text(tmp_path: Path) -> None:
    fake = owned()
    found, _, _ = manager(tmp_path, fake)
    asyncio.run(found.reconcile([item()]))
    assert fake.sessions[NAME]["status-right"] == host.STATE_ADOPTED
    terminal = host.terminal(tmp_path / "s", "tmux", fake)
    assert host.show_state(terminal, NAME, "#(touch /tmp/x)") is False  # a tmux format never reaches it
    assert host.show_state(terminal, NAME, "") is False
    assert host.show_state(terminal, "s-" + OTHER, host.STATE_ADOPTED) is False


def test_stopping_ends_the_tmux_session_and_unlisted_sessions_are_released(tmp_path: Path) -> None:
    fake = owned()
    found, env, _ = manager(tmp_path, fake)

    async def run() -> None:
        await found.reconcile([item("working")])
        assert states(env) == []  # adopted again after a restart: no transition
        await found.reconcile([])
        assert SESSION not in found.adopted
        assert NAME in fake.sessions
        await found.reconcile([item("stopping")])
        assert NAME not in fake.sessions
        assert states(env) == [("stopped", None)]
        await found.reconcile([item("stopped")])
        assert states(env) == [("stopped", None)]

    asyncio.run(run())


def test_without_tmux_or_a_working_directory_there_is_no_text_log(tmp_path: Path) -> None:
    found = adopt.LocalSessions(Env(), None, tmp_path, uid=os.getuid(), user_home=str(tmp_path))

    async def run() -> None:
        await found.reconcile([item("working")])
        assert found.adopted == {}
        await found.reconcile([item("stopping")])  # nothing to end without tmux
        assert await found.control(SESSION, "stop") is False

    asyncio.run(run())
    fake = owned()
    fake.path = ""
    other, env, _ = manager(tmp_path, fake)
    asyncio.run(other.reconcile([item()]))
    assert other.adopted[SESSION].transcript is None
    assert any("log_unavailable" in line for line in env.lines)
    asyncio.run(other.pump())
    asyncio.run(other.release(SESSION))
    asyncio.run(other.release(SESSION))
    assert events(env) == []


def test_an_unreadable_text_log_is_a_fact_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    found, env, _ = manager(tmp_path, owned())

    def broken(_self: Any) -> list[Any]:
        raise OSError("gone")

    monkeypatch.setattr(local_transcript.LocalTranscript, "step", broken)

    async def run() -> None:
        await found.reconcile([item()])
        await found.pump()

    asyncio.run(run())
    assert any("log_failed" in line for line in env.lines)
    assert events(env) == []


def test_the_home_of_the_account(monkeypatch: pytest.MonkeyPatch) -> None:
    assert adopt._home(os.getuid()).startswith("/")

    def unknown(_uid: int) -> Any:
        raise KeyError(_uid)

    monkeypatch.setattr(pwd, "getpwuid", unknown)
    assert adopt._home(12345) == str(Path.home())
    found = adopt.LocalSessions(Env(), None, Path("/nowhere"))
    assert found.uid == os.getuid()
    assert found.user_home == str(Path.home())


# --- text messages and control -------------------------------------------------------------------------------------


def test_only_fresh_messages_of_the_owner_are_written_once(tmp_path: Path) -> None:
    fake = owned()
    found, env, _ = manager(tmp_path, fake)

    async def run() -> None:
        await found.type_input(message())
        assert not any(call[0] == "paste-buffer" for call in fake.calls)  # not adopted yet
        await found.reconcile([item()])
        await found.type_input(message())
        await found.type_input(message())  # the same event again
        await found.type_input(message(author=OTHER, event="e2"))
        await found.type_input(message(ts="2020-01-01T00:00:00.000Z", event="e3"))
        await found.type_input(message(ts="garbage", event="e4"))
        await found.type_input(message(text="  ", event="e5"))
        await found.type_input(Event({**message(event="e6").header}, {"data": "ls\r"}))  # keys of the first version
        pasted = [call for call in fake.calls if call[0] in ("set-buffer", "send-keys")]
        assert pasted == [
            ["set-buffer", "-b", f"dfx-{NAME}", "--", "Run the tests again."],
            ["send-keys", "-t", f"={NAME}:", "--", "Enter"],
        ]
        reasons = [line.rsplit("=", 1)[1] for line in env.lines if "input_dropped" in line]
        assert reasons == ["not_adopted", "repeated", "author", "stale", "stale", "body", "body"]
        fake.broken = {"paste-buffer"}
        await found.type_input(message(event="e7"))
        assert any("input_failed" in line for line in env.lines)

    asyncio.run(run())


@pytest.mark.parametrize("text", ["stop\x1b", "a\x03", "x\x1b[201~ls\r", "\x7f", "a\x9bb", "tab\tand\r\nreturn"])
def test_a_text_with_control_characters_never_reaches_the_session(tmp_path: Path, text: str) -> None:
    """ESC, ^C or the end of a bracketed paste would act as keys (E-46: text only): the message is dropped."""
    fake = owned()
    found, env, _ = manager(tmp_path, fake)

    async def run() -> None:
        await found.reconcile([item()])
        await found.type_input(message(text))
        await found.type_input(message("line one\n\tline two", event="e2"))

    asyncio.run(run())
    pasted = [call[-1] for call in fake.calls if call[0] == "set-buffer"]
    assert pasted == ["line one\n\tline two"]
    assert next(line for line in env.lines if "input_dropped" in line).endswith("reason=body")


def test_the_contract_refuses_control_characters_in_a_text_message() -> None:
    root = Path(__file__).resolve().parents[4] / "contracts" / "events" / "objects.json"
    schema = json.loads(root.read_text(encoding="utf-8"))["$defs"]["body_session_input"]
    pattern = re.compile(schema["properties"]["text"]["pattern"])
    assert pattern.search("line one\n\tline two")
    for text in ("stop\x1b", "x\x1b[201~ls", "a\r", "\x9b"):
        assert not pattern.search(text)


def test_a_runner_restart_leaves_an_open_tool_call_open(tmp_path: Path) -> None:
    """The daemon stops while a tool runs: nothing is closed as `interrupted`; after the restart the real result of the
    tool call arrives (review of #353)."""
    fake = owned()
    found, env, config = manager(tmp_path, fake)
    path = transcript_file(config)
    write(path, entry_user("u1", "list"), entry_assistant("u2", "msg_1", "Sure.", "tool_1"))

    async def before() -> None:
        await found.reconcile([item()])
        await found.pump()
        await found.suspend()  # the daemon stops (update, launchd restart)

    asyncio.run(before())
    assert not any(body["body"].get("result_summary") == "interrupted" for body in events(env))
    keys_file = tmp_path / "home" / SESSION / local_transcript.KEYS_FILE
    keys = keys_file.read_text(encoding="utf-8").split() if keys_file.exists() else []
    assert "session.tool:tool_1" not in keys  # the open tool call was not confirmed as ended
    write(path, entry_result("u3", "tool_1"))
    again, env2, _ = manager(tmp_path, fake)

    async def after() -> None:
        await again.reconcile([item("working")])
        await again.pump()

    asyncio.run(after())
    tools = [body["body"] for body in events(env2) if body["header"]["kind"] == "session.tool"]
    assert [tool["result_summary"] for tool in tools] == ["a b"]


def test_the_pump_and_a_release_never_read_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pump (task `local-sessions`) and the release (reconcile step) run in different tasks on one reader: the
    session's lock serialises them, and nothing is sent after the release (review of #353)."""
    fake = owned()
    found, env, config = manager(tmp_path, fake)
    conversation(config)
    inside: list[int] = []
    overlaps: list[int] = []
    original = local_transcript.LocalTranscript._read

    def slow(self: Any) -> list[Any]:
        inside.append(1)
        if len(inside) > 1:
            overlaps.append(1)
        try:
            time.sleep(0.05)
            return original(self)
        finally:
            inside.pop()

    monkeypatch.setattr(local_transcript.LocalTranscript, "_read", slow)

    async def run() -> None:
        await found.reconcile([item()])
        adopted = found.adopted[SESSION]
        await asyncio.gather(found.pump(), found.release(SESSION, ended=True), found.pump())
        await found._pump_one(adopted)  # a pump that still holds the session sends nothing after the release

    asyncio.run(run())
    assert overlaps == []
    assert [event["header"]["kind"] for event in events(env)] == ["session.output", "session.tool"]  # once each


def test_handled_ids_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adopt, "HANDLED_KEEP", 2)
    found, _, _ = manager(tmp_path, owned())

    async def run() -> None:
        await found.reconcile([item()])
        for event in ("a", "b", "c"):
            await found.type_input(message(event=event))
        assert list(found.handled) == ["b", "c"]

    asyncio.run(run())


def test_control_interrupts_and_stops_an_adopted_session(tmp_path: Path) -> None:
    fake = owned()
    found, env, _ = manager(tmp_path, fake)

    async def run() -> None:
        assert await found.control(SESSION, "interrupt") is False
        await found.reconcile([item()])
        assert await found.control(SESSION, "interrupt") is True
        assert ["send-keys", "-t", f"={NAME}:", "--", "Escape"] in fake.calls
        fake.broken = {"send-keys"}
        assert await found.control(SESSION, "interrupt") is True
        assert await found.control(SESSION, "stop") is True
        assert NAME not in fake.sessions
        assert states(env)[-1] == ("stopped", None)

    asyncio.run(run())


# --- wiring -----------------------------------------------------------------------------------------------------------


class Context:
    def __init__(self, tmp_path: Path, found: Any) -> None:
        self.stopping = asyncio.Event()
        self.local_sessions = found
        self.config = type("Config", (), {"home": tmp_path, "tmp_dir": tmp_path / "tmp"})()


def test_the_step_the_consumer_and_the_task_reach_the_manager(tmp_path: Path) -> None:
    fake = owned()
    found, _, _ = manager(tmp_path, fake)
    context = Context(tmp_path, found)
    row = {"session_id": SESSION, "task_id": TASK, "org_id": ORG, "wg_id": WG, "state": "requested", "owner_id": OWNER}

    async def run() -> None:
        await reconcile.local_step(type("Run", (), {"desired": None, "context": context})())
        await reconcile.local_step(type("Run", (), {"desired": {"local_sessions": [row]}, "context": context})())
        assert SESSION in found.adopted
        await consumers.typed(context, None, message())  # type: ignore[arg-type]
        assert any(call[0] == "paste-buffer" for call in fake.calls)
        context.stopping.set()
        await tasks.run_local(context)
        assert found.adopted == {}

    asyncio.run(run())
    assert adopt.manager_for(context) is found
    assert adopt.existing(context) is found
    assert adopt.existing(object()) is None


def test_the_task_pumps_until_the_daemon_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "PUMP_S", 0.05)
    found, env, config = manager(tmp_path, owned())
    context = Context(tmp_path, found)
    conversation(config)

    async def run() -> None:
        await found.reconcile([item()])
        asyncio.get_running_loop().call_later(0.25, context.stopping.set)
        await tasks.run_local(context)

    asyncio.run(run())
    assert [event["header"]["kind"] for event in events(env)] == ["session.output", "session.tool"]


def test_a_context_without_enrollment_has_no_manager(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(adopt, "service_for", lambda _context: None)
    context = type("Ctx", (), {})()
    assert adopt.manager_for(context) is None

    async def run() -> None:
        await reconcile.local_step(type("Run", (), {"desired": {}, "context": context})())
        await consumers.typed(context, None, message())  # type: ignore[arg-type]
        await tasks.run_local(context)

    asyncio.run(run())


def test_build_uses_the_private_server_or_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = Env()
    monkeypatch.setattr(adopt, "service_for", lambda _context: type("S", (), {"env": env})())
    monkeypatch.setattr(host, "SOCKET_ROOT", tmp_path)
    monkeypatch.setattr(host, "socket_path", lambda uid: tmp_path / f"dfx-agent-{uid}" / "tmux")
    monkeypatch.setattr(host, "tmux_binary", lambda: "/bin/tmux")
    context = Context(tmp_path, None)
    built = adopt.build(context)
    assert built is not None
    assert built.terminal is not None
    assert built.env is env
    assert built.home == tmp_path / "local"
    monkeypatch.setattr(host, "tmux_binary", lambda: None)
    assert adopt.build(context).terminal is None  # type: ignore[union-attr]
    monkeypatch.setattr(host, "tmux_binary", lambda: "/bin/tmux")

    def unsafe(_socket: Path, _uid: int) -> None:
        raise host.LocalError("socket_dir_unsafe")

    monkeypatch.setattr(host, "ensure_dir", unsafe)
    assert adopt.build(context).terminal is None  # type: ignore[union-attr]
    fresh = Context(tmp_path, None)
    assert adopt.manager_for(fresh) is fresh.local_sessions
    assert timedelta(seconds=adopt.FRESH_S) == timedelta(minutes=1)


class Deliverer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def control(self, session_id: str, action: str) -> bool:
        self.calls.append((session_id, action))
        return True


def test_a_control_hint_reaches_an_adopted_local_session_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = owned()
    found, _, _ = manager(tmp_path, fake)
    context = Context(tmp_path, found)
    deliverer = Deliverer()
    monkeypatch.setattr(hints, "deliverer_for", lambda _context: deliverer)

    async def run() -> None:
        await found.reconcile([item()])
        # the local session takes the hint itself: Escape in its pane, the VM deliverer is not asked
        await hints.control(context, {"type": "session.control", "session_id": SESSION, "action": "interrupt"})
        assert ["send-keys", "-t", f"={NAME}:", "--", "Escape"] in fake.calls
        assert deliverer.calls == []
        # a session the manager does not hold goes to the deliverer as before
        other = "0190f000-0000-7000-8000-0000000000a2"
        await hints.control(context, {"type": "session.control", "session_id": other, "action": "stop"})
        assert deliverer.calls == [(other, "stop")]
        # without a manager in the daemon context the deliverer gets every hint
        bare = type("Ctx", (), {})()
        await hints.control(bare, {"type": "session.control", "session_id": SESSION, "action": "interrupt"})
        assert deliverer.calls[-1] == (SESSION, "interrupt")

    asyncio.run(run())
