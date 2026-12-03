"""The bridge of local sessions (ADR-308 second revision, `agent_platform.localbridge`): adopting the person's tmux
sessions, their text log as events of the person's agent, text messages from the browser into the session, heartbeat
and control, the end of a session and of the bridge. tmux is a fake that keeps sessions, options and the calls (a test
against a real tmux follows at the end); the hub is a fake of the account's calls; sealing and verifying are replaced
by plain dicts (the crypto has its own tests)."""

from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_guest import tmux
from agent_guest import transcript as guest_transcript
from agent_guest.transcript import cwd_key
from agent_platform import local, localbridge, localhost, localtranscript, orgskills
from agent_platform.errors import PlatformError

ORG = "0190f000-0000-7000-8000-0000000000c1"
WG = "0190f000-0000-7000-8000-0000000000b1"
USER = "0190f000-0000-7000-8000-0000000000e1"
AGENT = "0190f000-0000-7000-8000-0000000000f1"
OTHER = "0190f000-0000-7000-8000-0000000000e2"
SESSION = "0190f000-0000-7000-8000-0000000000a1"
SESSION2 = "0190f000-0000-7000-8000-0000000000a2"
TASK = "0190f000-0000-7000-8000-000000000001"
NAME = f"s-{SESSION}"
NOW = 1_800_000_000.0


@dataclass
class FakeTmux:
    """Sessions `{name: {option: value}}` with the session path and environment; a failing command when it is named in
    `broken`."""

    sessions: dict[str, dict[str, str]] = field(default_factory=dict)
    path: str = "/work"
    environment: dict[str, str] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)
    broken: set[str] = field(default_factory=set)
    loaded: list[str] = field(default_factory=list)
    """The texts of `load-buffer` (standard input)."""
    unkillable: set[str] = field(default_factory=set)
    """Sessions `kill-session` cannot end."""

    def add(self, session: str = SESSION, task: str = TASK, user: str = USER) -> None:
        self.sessions[f"s-{session}"] = {localhost.TASK_OPTION: task, localhost.USER_OPTION: user}

    def __call__(self, argv: Sequence[str], **options: Any) -> subprocess.CompletedProcess[str]:
        args = list(argv)[3:]
        self.calls.append(args)
        if args[0] == "load-buffer" and args[0] not in self.broken:
            self.loaded.append(options["input"])
        command = args[0]
        target = next((a for a in args if a.startswith("=")), "")
        name = target[1:].rstrip(":")
        pane = command not in ("has-session", "kill-session")
        known = name in self.sessions and (not pane or target.endswith(":"))
        out, code = "", 0 if known else 1
        if command == "list-sessions":
            code = 0
            out = "\n".join(
                f"{key} {opts.get(localhost.TASK_OPTION, '')} {opts.get(localhost.USER_OPTION, '')}"
                for key, opts in self.sessions.items()
            )
        elif command == "set-option" and known:
            self.sessions[name][args[-2]] = args[-1]
        elif command == "display-message":
            out = self.path
        elif command == "show-environment":
            code = 0 if "-g" not in args and args[-1] in self.environment else 1
            out = f"{args[-1]}={self.environment.get(args[-1], '')}"
        elif command == "kill-session" and name in self.unkillable:
            code = 1  # tmux could not end it: the session stays
        elif command == "kill-session":
            self.sessions.pop(name, None)
        elif command == "load-buffer":
            code = 0
        if command in self.broken:
            code = 1
        return subprocess.CompletedProcess(argv, code, out + "\n", "")


class Log:
    def __init__(self, user: str) -> None:
        self.user = user

    @property
    def state(self) -> Any:
        user = self.user
        acting = {AGENT: user, user: user}
        return type("State", (), {"workgroups": {WG: {}}, "acting": lambda _s, who: acting.get(who, who)})()


@dataclass
class Hub:
    """The account of the bridge: the hub's sessions, the events and `.../local` calls it got, the inputs it holds."""

    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    reports: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    inputs: list[dict[str, Any]] = field(default_factory=list)
    control: str | None = None
    refuse_local: bool = False
    unreachable: bool = False
    refuse_events: int = 0
    user_id: str = USER
    forgotten: list[str] = field(default_factory=list)

    def add(
        self, session: str = SESSION, state: str = "requested", task: str = TASK, *, local_session: bool = True
    ) -> None:
        self.sessions[session] = {
            "session_id": session,
            "task_id": task,
            "wg_id": WG,
            "state": state,
            "local_session": local_session,
        }

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": ORG}]}

    def org_log(self, _org: str) -> Log:
        return Log(self.user_id)

    def forget(self, org: str) -> None:
        self.forgotten.append(org)

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        if self.unreachable:
            raise PlatformError("hub_unreachable")
        session = path.split("/")[3]
        if method == "GET":
            if session not in self.sessions:
                raise PlatformError("hub_refused", hub_error="not_found")
            return {"session": self.sessions[session]}
        if self.refuse_local:
            raise PlatformError("hub_refused", hub_error="request_invalid")
        current = self.sessions.get(session, {}).get("state")
        if current in ("stopped", "failed") and body["state"] != current:
            # an ended session refuses another state, unless the hub keeps a stop for it (its task was closed)
            if self.control != "stop":
                raise PlatformError("hub_refused", hub_error="request_invalid")
            self.reports.append((session, body))
            if body["state"] in ("stopped", "failed"):  # the agent's end after the stop: cleared, the state stays
                self.control = None
                return {"state": current, "control": None}
            return {"state": current, "control": "stop"}
        self.reports.append((session, body))
        self.sessions.setdefault(session, {})["state"] = body["state"]
        control, self.control = self.control, None
        return {"state": body["state"], "control": control}


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Hub:
    found = Hub()

    def seal(_account: Any, org: str, scope: Any, kind: str, body: Any, **extra: str) -> dict[str, Any]:
        return {"header": {"id": f"e{len(found.events)}", "kind": kind, "org": org, **extra}, "body": body}

    def post_event(_account: Any, event: dict[str, Any]) -> int:
        if found.refuse_events:
            found.refuse_events -= 1
            raise PlatformError("hub_refused", hub_error="epoch_stale" if found.refuse_events else "too_large")
        found.events.append((event["header"]["kind"], event["body"]))
        return len(found.events)

    def pull(_account: Any, wg: str, query: dict[str, str], after: int) -> tuple[list[Any], int]:
        if found.unreachable:
            raise PlatformError("hub_unreachable")
        items = [item for item in found.inputs if item["seq"] > after and item["session"] == query["session"]]
        return items, max([after, *(item["seq"] for item in items)])

    def open_item(_account: Any, _org: str, _scope: Any, item: dict[str, Any]) -> dict[str, Any] | None:
        return None if item.get("broken") else item

    monkeypatch.setattr(localbridge, "seal", seal)
    monkeypatch.setattr(localbridge, "post_event", post_event)
    monkeypatch.setattr(localbridge, "pull", pull)
    monkeypatch.setattr(localbridge, "open_item", open_item)
    return found


@dataclass
class Clock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now


def bridge(tmp_path: Path, hub: Hub, fake: FakeTmux, clock: Clock | None = None) -> localbridge.Bridge:
    socket = localhost.socket_path(os.getuid(), tmp_path)
    localhost.ensure_dir(socket, os.getuid())
    return localbridge.Bridge(
        account=hub,  # type: ignore[arg-type]
        terminal=localhost.terminal(socket, "tmux", fake),
        socket=socket,
        uid=os.getuid(),
        home=str(tmp_path / "user"),
        log=io.StringIO(),
        clock=clock or Clock(),
        wall=lambda: NOW,
    )


def transcript(tmp_path: Path, *entries: dict[str, Any]) -> Path:
    folder = tmp_path / "user" / ".claude" / "projects" / cwd_key("/work")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{SESSION}.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        for entry in entries:
            handle.write(json.dumps(entry) + "\n")
    return path


def assistant(uuid: str, message: str, text: str, tool: str | None = None) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    if tool is not None:
        content.append({"type": "tool_use", "id": tool, "name": "Bash", "input": {"command": "ls"}})
    return {
        "uuid": uuid,
        "type": "assistant",
        "timestamp": "2027-01-15T08:00:00.000Z",
        "message": {"id": message, "content": content, "stop_reason": "tool_use" if tool else "end_turn"},
    }


def result(uuid: str, tool: str) -> dict[str, Any]:
    return {
        "uuid": uuid,
        "type": "user",
        "timestamp": "2027-01-15T08:00:01.500Z",
        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool, "content": "a b"}]},
    }


def stamp(at: float = NOW) -> str:
    return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def message(seq: int, text: str = "Run the tests again.", author: str = USER, ts: str | None = None) -> dict[str, Any]:
    return {"seq": seq, "session": SESSION, "author": author, "ts": ts or stamp(), "body": {"text": text}}


def lines(found: localbridge.Bridge) -> list[str]:
    log = found.log
    assert isinstance(log, io.StringIO)
    return [line.split(" local-bridge ", 1)[1] for line in log.getvalue().splitlines()]


# --- adopting --------------------------------------------------------------------------------------------------------


def test_the_persons_session_is_adopted_and_its_text_log_sent(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    fake.add(SESSION2, user=OTHER)  # somebody else's session on the same server: never touched
    hub.add()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    assert found.tick() is True
    assert hub.reports == [(SESSION, {"state": "working"})]
    assert fake.sessions[NAME][localhost.STATE_OPTION] == localhost.STATE_ADOPTED
    assert localhost.STATE_OPTION not in fake.sessions[f"s-{SESSION2}"]
    assert lines(found) == [f"adopted session_id={SESSION}"]
    path = transcript(tmp_path, assistant("u1", "msg_1", "Sure.", "tool_1"))
    clock.now = guest_transcript.QUIET_SECONDS
    found.tick()
    transcript(tmp_path, result("u2", "tool_1"))
    found.tick()
    assert [kind for kind, _ in hub.events] == ["session.output", "session.tool"]
    assert hub.events[1][1]["result_summary"] == "a b"
    keys = (found.socket.parent / SESSION / localtranscript.KEYS_FILE).read_text(encoding="utf-8").split()
    assert keys == ["session.output:msg_1", "session.tool:tool_1"]
    assert stat.S_IMODE(os.stat(found.socket.parent / SESSION).st_mode) == 0o700
    # a restarted bridge sends nothing twice
    again = bridge(tmp_path, hub, fake, clock)
    again.tick()
    assert len(hub.events) == 2
    assert path.exists()


def test_a_session_that_does_not_take_says_so_in_the_task_and_the_status_line(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add(task=OTHER)  # the hub's session names another task
    found = bridge(tmp_path, hub, fake)
    found.tick()
    found.tick()  # not asked again while its tmux session lives
    details = {"local": "not_adopted", "cause": "options_mismatch"}
    assert hub.events == [("session.status", {"state": "failed", "reason": "agent_start_failed", "details": details})]
    assert hub.reports == [(SESSION, {"state": "failed", "reason": "agent_start_failed"})]
    assert fake.sessions[NAME][localhost.STATE_OPTION] == localhost.STATE_NOT_ADOPTED.format(cause="options_mismatch")
    assert lines(found) == [f"not_adopted session_id={SESSION} cause=options_mismatch"]
    fake.sessions.clear()
    found.tick()
    assert found.refused == set()


@pytest.mark.parametrize(
    ("setup", "cause"),
    [("unknown", "session_unknown"), ("ended", "session_ended"), ("not_local", "options_mismatch")],
)
def test_other_sessions_that_do_not_take(tmp_path: Path, hub: Hub, setup: str, cause: str) -> None:
    fake = FakeTmux()
    fake.add()
    if setup == "ended":
        hub.add(state="stopped")
    if setup == "not_local":
        hub.add(local_session=False)
    found = bridge(tmp_path, hub, fake)
    found.tick()
    assert hub.reports == []  # nothing is reported for a session that is not the person's local one
    assert fake.sessions[NAME][localhost.STATE_OPTION] == localhost.STATE_NOT_ADOPTED.format(cause=cause)


def test_a_session_closed_before_the_bridge_took_it_ends_on_the_computer(tmp_path: Path, hub: Hub) -> None:
    """Review of #399: the task was closed before the bridge adopted its session; the hub keeps a `stop` for it, so the
    bridge ends the tmux session (Claude Code does not run on unlogged) and reports the end."""
    fake = FakeTmux()
    fake.add()
    hub.add(state="stopped")
    hub.control = "stop"
    found = bridge(tmp_path, hub, fake)
    found.tick()
    assert NAME not in fake.sessions
    assert hub.reports == [(SESSION, {"state": "working"}), (SESSION, {"state": "stopped"})]
    assert found.followed == {}
    assert lines(found) == [f"stopped_before_adoption session_id={SESSION}"]


def test_the_end_is_reported_only_once_the_tmux_session_is_gone(tmp_path: Path, hub: Hub) -> None:
    """Follow-up to #399: a kill that fails reports nothing, so the hub keeps its stop; the bridge tries again with the
    heartbeat's pace, not every tick, and says so once."""
    fake = FakeTmux()
    fake.add()
    fake.unkillable.add(NAME)
    hub.add(state="stopped")
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    hub.control = "stop"
    found.tick()
    assert NAME in fake.sessions
    assert hub.reports == [(SESSION, {"state": "working"})]  # no end reported
    assert found.refused == set()
    assert found.followed == {}
    clock.now = localbridge.HEARTBEAT_S - 1
    found.tick()
    assert len(hub.reports) == 1  # not asked again within the heartbeat's pace
    clock.now = localbridge.HEARTBEAT_S
    found.tick()
    assert hub.reports == [(SESSION, {"state": "working"})] * 2
    assert lines(found) == [f"stop_failed session_id={SESSION}"]  # said once
    fake.unkillable.clear()
    clock.now = 2 * localbridge.HEARTBEAT_S
    found.tick()
    assert NAME not in fake.sessions
    assert hub.reports[-1] == (SESSION, {"state": "stopped"})
    assert lines(found)[-1] == f"stopped_before_adoption session_id={SESSION}"
    assert found.stop_failed == {}


def test_a_failed_session_with_a_kept_stop_reports_failed(tmp_path: Path, hub: Hub) -> None:
    """Follow-up to #399: a stop kept before the hub failed the session (`local_unreachable`) ends Claude Code too,
    and the report names the state the hub answered."""
    fake = FakeTmux()
    fake.add()
    hub.add(state="failed")
    hub.control = "stop"
    found = bridge(tmp_path, hub, fake)
    found.tick()
    assert NAME not in fake.sessions
    assert hub.reports == [(SESSION, {"state": "working"}), (SESSION, {"state": "failed"})]


def test_a_kept_stop_whose_answer_names_no_final_state_reports_stopped(
    tmp_path: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #480: an answer with the stop but without a final state (`_stop_kept`): the bridge reports `stopped`,
    the end it caused."""
    fake = FakeTmux()
    fake.add()
    hub.add(state="stopped")
    found = bridge(tmp_path, hub, fake)
    real_call = hub.call

    def bare(method: str, path: str, body: Any = None) -> dict[str, Any]:
        if body == {"state": "working"}:
            return {"control": "stop"}
        return real_call(method, path, body)

    monkeypatch.setattr(hub, "call", bare)
    found.tick()
    assert NAME not in fake.sessions
    assert hub.reports == [(SESSION, {"state": "stopped"})]
    assert lines(found) == [f"stopped_before_adoption session_id={SESSION}"]


def test_an_ended_session_whose_answer_carries_no_stop_is_not_adopted(
    tmp_path: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #480: the hub takes the report of an ended session but keeps no stop for it (`_stop_kept`): the
    session is not adopted, its tmux session stays and no end is reported."""
    fake = FakeTmux()
    fake.add()
    hub.add(state="stopped")
    found = bridge(tmp_path, hub, fake)
    real_call = hub.call

    def no_stop(method: str, path: str, body: Any = None) -> dict[str, Any]:
        if body == {"state": "working"}:
            return {"state": "stopped", "control": None}
        return real_call(method, path, body)

    monkeypatch.setattr(hub, "call", no_stop)
    found.tick()
    assert NAME in fake.sessions
    assert hub.reports == []
    assert found.refused == {SESSION}
    assert fake.sessions[NAME][localhost.STATE_OPTION] == localhost.STATE_NOT_ADOPTED.format(cause="session_ended")


def test_a_followed_session_failed_with_a_kept_stop_ends_and_clears_it(tmp_path: Path, hub: Hub) -> None:
    """Review of #480: the bridge kept following the session while the computer slept; the hub failed it with
    `local_unreachable` and kept the stop. The heartbeat gets the stop, the tmux session ends, and the bridge's
    `stopped` is the end the hub takes: the stop is cleared."""
    fake = FakeTmux()
    fake.add()
    hub.add()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    found.tick()
    assert SESSION in found.followed
    hub.sessions[SESSION]["state"] = "failed"
    hub.control = "stop"
    clock.now = localbridge.HEARTBEAT_S
    found.tick()
    assert NAME not in fake.sessions
    found.tick()  # gone: the end of its log, then stopped
    assert hub.reports[-2:] == [(SESSION, {"state": "working"}), (SESSION, {"state": "stopped"})]
    assert vars(hub)["control"] is None  # the stop is cleared (read past the narrowing of the assignment above)
    assert hub.sessions[SESSION]["state"] == "failed"
    assert found.followed == {}


def test_an_ended_session_is_asked_again_while_the_hub_is_away(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add(state="stopped")
    found = bridge(tmp_path, hub, fake)
    real_call = hub.call

    def away(method: str, path: str, body: Any = None) -> dict[str, Any]:
        if method == "POST":
            raise PlatformError("hub_unreachable")
        return real_call(method, path, body)

    hub.call = away  # type: ignore[method-assign]
    found.tick()
    assert found.refused == set()  # not given up: asked again at the next tick
    hub.call = real_call  # type: ignore[method-assign]
    found.tick()
    assert fake.sessions[NAME][localhost.STATE_OPTION] == localhost.STATE_NOT_ADOPTED.format(cause="session_ended")


def test_an_unreachable_hub_is_asked_again_and_a_session_without_path_has_no_log(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux(path="relative")
    fake.add()
    hub.add()
    hub.unreachable = True
    found = bridge(tmp_path, hub, fake)
    found.tick()
    assert found.followed == {}
    hub.unreachable = False
    found.tick()
    assert found.followed[SESSION].transcript is None
    assert f"log_unavailable session_id={SESSION}" in lines(found)
    hub.unreachable = True
    found.clock = Clock(localbridge.HEARTBEAT_S)
    found.tick()  # a heartbeat the hub did not get: kept
    assert SESSION in found.followed
    assert any(line.startswith("report_failed") for line in lines(found))


def test_an_unreachable_first_report_is_made_with_the_next_heartbeat(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    found = bridge(tmp_path, hub, fake)
    original = hub.call
    calls = {"local": 0}

    def flaky(method: str, path: str, body: Any = None) -> dict[str, Any]:
        if method == "POST" and calls["local"] == 0:
            calls["local"] += 1
            raise PlatformError("hub_unreachable")
        return original(method, path, body)

    hub.call = flaky  # type: ignore[method-assign]
    found.tick()
    assert SESSION in found.followed
    found.clock = Clock(localbridge.HEARTBEAT_S)
    found.tick()
    assert hub.reports == [(SESSION, {"state": "working"})]


def test_a_refused_first_report_is_not_followed(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    hub.refuse_local = True
    found = bridge(tmp_path, hub, fake)
    found.tick()
    assert found.followed == {}
    assert any(line.startswith("report_refused") for line in lines(found))
    # not asked again while its tmux session lives (review of #399), and the status line says so
    assert found.refused == {SESSION}
    asked = len(fake.calls)
    found.tick()
    assert [call for call in fake.calls[asked:] if call[0] != "list-sessions"] == []
    assert fake.sessions[NAME][localhost.STATE_OPTION] == localhost.STATE_NOT_ADOPTED.format(cause="hub_refused")


def test_a_stop_sent_before_the_session_was_taken_over_ends_it(tmp_path: Path, hub: Hub) -> None:
    """The hub keeps a stop sent while the session was still `requested` and answers it with the first report
    (review of #399): the bridge acts on that answer as on a heartbeat's."""
    fake = FakeTmux()
    fake.add()
    hub.add()
    hub.control = "stop"
    found = bridge(tmp_path, hub, fake)
    found.tick()
    assert NAME not in fake.sessions
    found.tick()
    assert hub.reports == [(SESSION, {"state": "working"}), (SESSION, {"state": "stopped"})]


# --- heartbeat, control and the end ------------------------------------------------------------------------------


def test_the_heartbeat_carries_the_control(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    found.tick()
    hub.control = "interrupt"
    clock.now = localbridge.HEARTBEAT_S
    found.tick()
    assert ["send-keys", "-t", f"={NAME}:", "--", "Escape"] in fake.calls
    fake.broken = {"send-keys"}
    hub.control = "interrupt"
    clock.now = 2 * localbridge.HEARTBEAT_S
    found.tick()  # a failed Escape is no failure of the bridge
    hub.control = "stop"
    clock.now = 3 * localbridge.HEARTBEAT_S
    found.tick()
    assert NAME not in fake.sessions
    found.tick()  # gone: the end of its log, then stopped
    assert hub.reports[-1] == (SESSION, {"state": "stopped"})
    assert f"stopped session_id={SESSION}" in lines(found)


def test_an_ended_session_sends_the_rest_and_closes_an_open_tool_call(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    found = bridge(tmp_path, hub, fake)
    transcript(tmp_path, assistant("u1", "msg_1", "Working.", "tool_9"))
    found.tick()
    assert hub.events == []  # open until quiet or the end
    fake.sessions.clear()  # Claude Code exited
    found.tick()
    assert [(kind, body.get("result_summary")) for kind, body in hub.events] == [
        ("session.output", None),
        ("session.tool", "interrupted"),
    ]


def test_a_bridge_restart_leaves_an_open_tool_call_open(tmp_path: Path, hub: Hub) -> None:
    """The bridge ends while a tool runs (review of #353): nothing is closed as `interrupted`; the restarted bridge
    sends the real result."""
    fake = FakeTmux()
    fake.add()
    hub.add()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    transcript(tmp_path, assistant("u1", "msg_1", "Working.", "tool_9"))
    found.tick()
    clock.now = guest_transcript.QUIET_SECONDS
    found.tick()
    assert [kind for kind, _ in hub.events] == ["session.output"]
    transcript(tmp_path, result("u2", "tool_9"))
    again = bridge(tmp_path, hub, fake, clock)
    again.tick()
    assert [(kind, body.get("result_summary")) for kind, body in hub.events][-1] == ("session.tool", "a b")
    assert not any(body.get("result_summary") == "interrupted" for _, body in hub.events)


def test_a_session_the_hub_ended_is_no_longer_followed(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    found.tick()
    hub.refuse_local = True  # the person ended it in the browser, or the hub after its silence
    clock.now = localbridge.HEARTBEAT_S
    found.tick()
    assert found.followed == {}
    # Claude Code still runs, unlogged: the status line says that the platform ended it and how to go on (review of
    # #399); it is plain ASCII without `#`, short enough for the status line
    assert fake.sessions[NAME][localhost.STATE_OPTION] == localhost.STATE_ENDED
    assert "local start" in localhost.STATE_ENDED
    assert localhost._STATE_TEXT.fullmatch(localhost.STATE_ENDED)


def test_the_bridge_ends_after_the_last_session(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    assert found.tick() is True
    clock.now = localbridge.IDLE_EXIT_S - 1
    assert found.tick() is True
    fake.add(user=OTHER)  # another person's session keeps no bridge of this person alive
    clock.now = localbridge.IDLE_EXIT_S
    assert found.tick() is False
    later = Clock()

    def sleep(_seconds: float) -> None:
        later.now += localbridge.IDLE_EXIT_S

    assert localbridge.run(bridge(tmp_path, hub, fake, later), sleep) == 2
    fake.add()
    hub.add()
    busy = bridge(tmp_path, hub, fake, clock)
    assert busy.tick() is True
    assert busy.idle_since is None


# --- the text log --------------------------------------------------------------------------------------------------


def test_sending_problems_are_lines_and_a_stale_key_is_tried_again(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    transcript(tmp_path, assistant("u1", "msg_1", "One."))
    found.tick()
    hub.refuse_events = 2  # the workgroup's key moved on: forgotten and sealed again
    clock.now = guest_transcript.QUIET_SECONDS
    found.tick()
    assert hub.forgotten == [ORG]
    assert [kind for kind, _ in hub.events] == []  # the second refusal is another code: a line, kept for later
    assert any(line.startswith("send_failed") for line in lines(found))
    assert [record.key for record in found.followed[SESSION].pending] == ["msg_1"]
    hub.refuse_events = 0
    transcript(tmp_path, assistant("u2", "msg_2", "Two."))
    clock.now = 2 * guest_transcript.QUIET_SECONDS
    found.tick()  # the kept record first, nothing is lost
    clock.now = 3 * guest_transcript.QUIET_SECONDS
    found.tick()
    assert [body["text"] for _, body in hub.events] == ["One.", "Two."]
    assert found.followed[SESSION].pending == []


def test_a_record_the_hub_refuses_for_good_does_not_hold_back_the_next(
    tmp_path: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal for good (400, 403, 404, 410, 413, 422) is dropped with a line (review of #399); a sign-in refusal
    (401, e.g. the clock after sleep) stays pending and is sent once the hub takes it."""
    fake = FakeTmux()
    fake.add()
    hub.add()
    clock = Clock()
    found = bridge(tmp_path, hub, fake, clock)
    transcript(tmp_path, assistant("u1", "msg_1", "One."), assistant("u2", "msg_2", "Two."))
    original: Callable[[Any, dict[str, Any]], int] = vars(localbridge)["post_event"]  # the hub fixture's fake
    answers = [("too_large", 413), ("time_skew", 401)]

    def refusing(account: Any, event: dict[str, Any]) -> int:
        if answers:
            code, status = answers.pop(0)
            raise PlatformError("hub_refused", hub_error=code, status=status)
        return original(account, event)

    monkeypatch.setattr(localbridge, "post_event", refusing)
    found.tick()  # adopted; the first message is complete once the second begins
    clock.now = guest_transcript.QUIET_SECONDS
    found.tick()  # the second after its quiet time
    assert [record.key for record in found.followed[SESSION].pending] == ["msg_2"]
    assert f"send_refused session_id={SESSION} kind=session.output hub_error=too_large" in lines(found)
    clock.now = 2 * guest_transcript.QUIET_SECONDS
    found.tick()
    assert [body["text"] for _, body in hub.events] == ["Two."]
    assert found.followed[SESSION].pending == []


def test_an_unreadable_text_log_is_a_line(tmp_path: Path, hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    found = bridge(tmp_path, hub, fake)

    def broken(_self: Any) -> list[Any]:
        raise OSError("gone")

    monkeypatch.setattr(localtranscript.LocalTranscript, "step", broken)
    found.tick()
    assert f"log_failed session_id={SESSION}" in lines(found)


def test_the_transcript_is_read_in_bounded_steps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One read of at most `MAX_READ` per step (review of #353); `finish` reads to the end at once."""
    monkeypatch.setattr(guest_transcript, "MAX_READ", 64)
    monkeypatch.setattr(guest_transcript, "READ_CHUNK", 64)
    transcript(tmp_path, assistant("u1", "msg_1", "Sure.", "tool_1"), result("u2", "tool_1"))
    base = tmp_path / "base"
    base.mkdir()
    (base / localtranscript.KEYS_FILE).write_bytes(b"\xff\xfe")
    clock = Clock()
    config = str(tmp_path / "user" / ".claude")
    reader = localtranscript.LocalTranscript(SESSION, config, "/work", base, os.getuid(), clock=clock)
    assert reader.sent == set()
    assert reader.step() == []
    assert reader.reader.more is True
    found: list[str] = []
    for _ in range(20):
        clock.now += guest_transcript.QUIET_SECONDS
        found += [record.key for record in reader.step()]
    assert found == ["msg_1", "tool_1"]
    again = localtranscript.LocalTranscript(SESSION, config, "/work", base, os.getuid())
    assert [record.key for record in again.finish()] == ["msg_1", "tool_1"]
    other = localtranscript.LocalTranscript(SESSION, config, "/work", base, os.getuid() + 1)
    assert other.step() == []  # a transcript of another owner is not read
    missing = localtranscript.LocalTranscript(SESSION, str(tmp_path / "none"), "/work", base, os.getuid())
    assert missing.step() == []
    nofile = localtranscript.LocalTranscript(SESSION2, config, "/work", base, os.getuid())
    assert nofile.step() == []


# --- text messages ---------------------------------------------------------------------------------------------------


def test_only_fresh_text_messages_of_the_person_reach_the_session(tmp_path: Path, hub: Hub) -> None:
    fake = FakeTmux()
    fake.add()
    hub.add()
    found = bridge(tmp_path, hub, fake)
    found.tick()
    hub.inputs = [
        message(1),
        message(2, author=AGENT, text="line one\n\tline two"),  # the person's agent writes as the person
        message(3, author=OTHER),
        message(4, ts=stamp(NOW - 2 * localbridge.FRESH_S)),
        message(5, ts="garbage"),
        message(6, text="stop\x1b[201~ls\r"),  # keys, not text (E-46)
        {**message(7), "broken": True},
        {**message(8), "session": SESSION2},
    ]
    found.followed[SESSION].input_at = -localbridge.INPUT_S
    found.tick()
    pasted = list(fake.loaded)
    assert pasted == ["Run the tests again.", "line one\n\tline two"]
    assert all(call[-1] == "-" for call in fake.calls if call[0] == "load-buffer")  # never a tmux argument
    reasons = [line.rsplit("=", 1)[1] for line in lines(found) if line.startswith("input_dropped")]
    assert reasons == ["author", "stale", "stale", "body", "unverifiable"]
    kept = (found.socket.parent / SESSION / localbridge.INPUT_FILE).read_text(encoding="ascii")
    assert kept == "7\n"
    # the position is kept: a restarted bridge does not type a message twice
    again = bridge(tmp_path, hub, fake)
    again.tick()
    again.followed[SESSION].input_at = -localbridge.INPUT_S
    again.tick()
    assert fake.loaded == pasted
    fake.broken = {"paste-buffer"}
    hub.inputs.append(message(9))
    again.followed[SESSION].input_at = -localbridge.INPUT_S
    again.tick()
    assert f"input_failed session_id={SESSION}" in lines(again)
    hub.unreachable = True
    again.followed[SESSION].input_at = -localbridge.INPUT_S
    again.tick()
    assert any(line.startswith("input_unreadable") for line in lines(again))
    (again.socket.parent / SESSION / localbridge.INPUT_FILE).write_text("x", encoding="ascii")
    assert again._input_after(SESSION) == 0


# --- localhost -------------------------------------------------------------------------------------------------------


def test_the_socket_directory_is_private(tmp_path: Path) -> None:
    uid = os.getuid()
    socket = localhost.socket_path(uid, tmp_path)
    assert socket == tmp_path / f"dfx-agent-{uid}" / "tmux"
    localhost.ensure_dir(socket, uid)
    localhost.ensure_dir(socket, uid)
    assert socket.parent.stat().st_mode & 0o777 == 0o700
    with pytest.raises(localhost.LocalError):
        localhost.ensure_dir(socket, uid + 1)
    socket.parent.chmod(0o755)
    with pytest.raises(localhost.LocalError):
        localhost.ensure_dir(socket, uid)
    link = localhost.socket_path(uid + 7, tmp_path)
    link.parent.symlink_to(tmp_path)
    with pytest.raises(localhost.LocalError):
        localhost.ensure_dir(link, uid)


def test_the_tmux_binary_and_the_config_directory(tmp_path: Path) -> None:
    assert localhost.tmux_binary(lambda path: path == "/usr/local/bin/tmux", lambda _: None) == "/usr/local/bin/tmux"
    assert localhost.tmux_binary(lambda _: False, lambda _: "/x/tmux") == "/x/tmux"
    fake = FakeTmux()
    fake.add()
    terminal = localhost.terminal(tmp_path / "s", "tmux", fake)
    assert localhost.config_dir(terminal, NAME, "/home/x") == "/home/x/.claude"
    fake.environment[localhost.CONFIG_VARIABLE] = "/srv/claude"
    assert localhost.config_dir(terminal, NAME, "/home/x") == "/srv/claude"
    fake.path = "/work/a;/"  # `local start` adds the `/`; Claude Code's key of the directory has none
    assert localhost.session_path(terminal, NAME) == "/work/a;"
    assert localhost.show_state(terminal, NAME, "#(touch /tmp/x)") is False  # a tmux format never reaches it
    assert localhost.show_state(terminal, f"s-{OTHER}", localhost.STATE_ADOPTED) is False
    fake.sessions["s-nope"] = {}
    fake.sessions[f"s-{SESSION2}"] = {localhost.TASK_OPTION: TASK}
    assert localhost.sessions(terminal) == [(SESSION, TASK, USER), (SESSION2, TASK, "")]
    fake.broken = {"list-sessions"}
    assert localhost.sessions(terminal) == []
    for step in ("load-buffer", "paste-buffer"):
        fake.broken = {step}
        with pytest.raises(tmux.TmuxError):
            localhost.type_text(terminal, NAME, "x")


# --- a real tmux -----------------------------------------------------------------------------------------------------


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
    folder = Path(tempfile.mkdtemp(prefix="dfx-t-", dir="/tmp"))
    try:
        yield folder
    finally:
        for socket in [*folder.glob("dfx-agent-*/tmux"), *folder.glob("*.sock")]:
            for program in BINARIES:
                subprocess.run([program, "-S", str(socket), "kill-server"], capture_output=True, check=False)
        shutil.rmtree(folder, ignore_errors=True)


def _wait_for(path: Path, text: str, seconds: float = 5.0) -> str:
    deadline = time.monotonic() + seconds
    found = ""
    while time.monotonic() < deadline:
        found = path.read_text(encoding="utf-8") if path.exists() else ""
        if text in found:
            return found
        time.sleep(0.05)
    return found


@pytest.mark.skipif(not BINARIES, reason="no tmux on this machine")
@pytest.mark.parametrize("binary", BINARIES)
def test_with_a_real_tmux_start_adopt_type_and_stop(
    short_root: Path, binary: str, hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`local start` on a real tmux, then the bridge: the options it set are read back exactly (the bug: '' with
    `-t =<name>`, tmux 3.4 and 3.7b), the session is adopted, a text message reaches the program, `stop` ends it."""
    claude = short_root / "claude"
    claude.write_text(f'#!/bin/sh\nexec cat > "{short_root}/typed"\n', encoding="utf-8")
    claude.chmod(stat.S_IRWXU)
    (short_root / "work").mkdir()
    monkeypatch.setattr(local, "_seal", lambda _account, place, kind, body: {"kind": kind})
    monkeypatch.setattr(local, "_await_working", lambda _account, _local, _session: "working")
    monkeypatch.setattr(orgskills, "used_by", lambda _account, _org, _wg: None)  # no skill source
    account = type(
        "Account",
        (),
        {
            "user_id": USER,
            "me": lambda _s: {"orgs": [{"org_id": ORG}]},
            "org_log": lambda _s, _o: Log(USER),
            "call": lambda _s, method, path, body=None: {"session": {"session_id": SESSION}},
        },
    )()
    made = local.Local(
        {"HOME": str(short_root), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        exists=lambda _path: False,
        which={"tmux": binary, "claude": str(claude)}.get,
        cwd=lambda: str(short_root / "work"),
        socket_root=short_root,
        spawn=lambda _argv, _log: None,
    )
    assert local.local_start(account, made, WG, attach=False)["session_id"] == SESSION
    socket = localhost.socket_path(os.getuid(), short_root)
    terminal = localhost.terminal(socket, binary)
    assert localhost.sessions(terminal) == [(SESSION, local_task(terminal), USER)]
    assert localhost.session_path(terminal, NAME) == str(short_root / "work")
    shown = terminal.command("show-options", "-v", "-t", localhost.target(NAME), localhost.STATE_OPTION)
    assert shown.stdout.strip() == localhost.STATE_STARTING
    hub.add(task=local_task(terminal))
    found = localbridge.Bridge(
        account=hub,  # type: ignore[arg-type]
        terminal=terminal,
        socket=socket,
        uid=os.getuid(),
        home=str(short_root),
        log=io.StringIO(),
        wall=time.time,
    )
    found.tick()
    assert hub.reports == [(SESSION, {"state": "working"})]
    shown = terminal.command("show-options", "-v", "-t", localhost.target(NAME), localhost.STATE_OPTION)
    assert shown.stdout.strip() == localhost.STATE_ADOPTED
    # a text that ends with `;` arrives as it is (as a tmux argument the `;` would separate commands, review of #399)
    hub.inputs = [
        {**message(1), "ts": stamp(time.time())},
        {**message(2, text="make check;"), "ts": stamp(time.time())},
    ]
    found.followed[SESSION].input_at = -localbridge.INPUT_S
    found.tick()
    typed = "Run the tests again.\nmake check;\n"
    assert _wait_for(short_root / "typed", typed) == typed
    hub.control = "stop"
    found.followed[SESSION].beat_at = -localbridge.HEARTBEAT_S
    found.tick()
    assert not terminal.has_session(NAME)
    found.tick()
    assert hub.reports[-1] == (SESSION, {"state": "stopped"})


def local_task(terminal: tmux.Tmux) -> str:
    return terminal.command("show-options", "-v", "-t", localhost.target(NAME), localhost.TASK_OPTION).stdout.strip()


@pytest.mark.skipif(not BINARIES, reason="no tmux on this machine")
@pytest.mark.parametrize("binary", BINARIES)
def test_with_a_real_tmux_the_guest_sets_its_option_on_the_exact_session(short_root: Path, binary: str) -> None:
    server = tmux.Tmux(str(short_root / "guest.sock"), scope=False, binary=binary)
    name = tmux.session_name(SESSION)
    try:
        server.new_session(name, ["sh", "-c", "sleep 30"])
        assert server.has_session(name)
        # `=<name>` alone finds no pane; `=<name>:` is the exact session (`new_session`'s `set-option`)
        assert server.command("set-option", "-t", f"={name}", "@probe", "x").returncode != 0
        assert server.command("set-option", "-t", f"={name}:", "@probe", "x").returncode == 0
        shown = server.command("show-options", "-v", "-t", f"={name}:", "remain-on-exit")
        assert shown.stdout.strip() == "off"
        assert server.kill_session(name)
    finally:
        server.command("kill-server")
