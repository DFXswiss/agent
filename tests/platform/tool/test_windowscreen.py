"""`window screen` (ADR-4749 D8, ADR-5431 section 7): the terminal of a session for a caller without a terminal.

The connection is the one of `window open` (`agent_platform.terminal.attach`, whose tests are `test_terminal.py` and
`test_terminal_e2e.py`); here `ssh` is a program of this test on the command's own pseudo terminal, which draws a
screen, takes keys and ends on the detach chord as the tmux client of the session's VM does.
"""

from __future__ import annotations

import sys
from functools import partial
from typing import Any

import pytest

from agent_platform import relay, sessions, tasks, terminal, window, windowscreen
from agent_platform.errors import PlatformError
from agent_platform.windowscreen import Capture, Screen, keys_of, window_screen
from agent_runner.crypto.ids import uuid7

PANE = r"""
import os, sys, tty
tty.setraw(0)
os.write(1, b"\x1b[?1049h\x1b[2J\x1b[H$ claude\r\n\x1b[3;1H\x1b[1m> \x1b[0m")
typed = b""
while True:
    data = os.read(0, 1024)
    if not data:
        sys.exit(9)
    typed += data
    if typed.endswith(b"\x02d"):
        os.write(1, b"\x1b[?1049l\r\n[detached (from session agent)]\r\n")
        sys.exit(int(sys.argv[1]))
    if sys.argv[2] == "write":
        os.write(1, data.replace(b"\r", b"\r\n[sent]"))
"""
"""The pane of a session as the forced command shows it: a screen, the keys of a writer echoed, and after a detach the
client leaving its alternate screen and the exit status of `agent_guest.attach`."""

BUSY = r"""
import os, select, sys, tty
tty.setraw(0)
os.write(1, b"\x1b[?1049h\x1b[2J")
typed, count = b"", 0
while True:
    count += 1
    os.write(1, b"\x1b[1;1Hframe %d\x1b[2;1Hkeys %s" % (count, typed.hex().encode()))
    if select.select([0], [], [], 0.02)[0]:
        typed += os.read(0, 64)
        if typed.endswith(b"\x02d"):
            os.write(1, b"\x1b[?1049l\r\n[detached (from session agent)]\r\n")
            sys.exit(0)
"""
"""A pane that never stands still: a program that redraws all the time and shows the keys it got."""


class World:
    """The hub and the device as the command asks them, and the connections it opened."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.task, self.session, self.device = uuid7(), uuid7(), uuid7()
        self.row: dict[str, Any] = {
            "session_id": self.session,
            "task_id": self.task,
            "state": "idle",
            "running": True,
            "device_id": self.device,
        }
        self.features = frozenset({terminal.FEATURE})
        self.access, self.status = "write", 0
        self.refusal: PlatformError | None = None
        self.attached: list[tuple[str, str]] = []
        monkeypatch.setattr(tasks, "task_answer", self.answer)
        monkeypatch.setattr(tasks, "main_session", lambda _answer: self.row)
        monkeypatch.setattr(sessions, "session_row", lambda _account, _session: {"session": self.row})
        monkeypatch.setattr(terminal, "device_features", lambda _account, _device: self.features)
        monkeypatch.setattr(windowscreen, "device_keys", lambda _account, _device: "keys")

    def answer(self, _account: object, task: str) -> dict[str, Any]:
        if self.refusal is not None:
            raise self.refusal
        return {"task": {"id": task}}

    def attach(self, _account: object, session: str, _window: str, target: Any, **how: Any) -> terminal.Attached:
        """What `terminal.attach` does once the device and the hub served the request: `ssh` runs until it ends."""
        self.attached.append((session, target[0]))
        process = how["start"]([sys.executable, "-c", PANE, str(self.status), self.access])
        return terminal.Attached("request", terminal.Joined("closed", self.access), process.wait(timeout=30))

    def screen(self, **how: Any) -> dict[str, Any]:
        capture = partial(Capture, settle=0.3)
        return window_screen(object(), self.task, attach=self.attach, capture=capture, seconds=20, **how)  # type: ignore[arg-type]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return World(monkeypatch)


def test_an_agent_reads_the_screen_and_types_into_the_pane_without_a_terminal(world: World) -> None:
    """From the command to the pane and back: the screen the pane drew, the text typed once it stood still, what the
    pane showed after it, and the detach - on a pseudo terminal of the command, with no terminal of the caller."""
    found = world.screen(keys=keys_of("fix the test\n", []), rows=10, cols=40)
    assert found == {
        "task_id": world.task,
        "session_id": world.session,
        "access": "write",
        "rows": 10,
        "cols": 40,
        "opened": "attached",
        "typed": True,
        "screen": ["$ claude", "", "> fix the test", "[sent]", "", "", "", "", "", ""],
    }
    assert world.attached == [(world.session, world.device)]
    # a look alone types nothing
    seen = world.screen(rows=5, cols=20)
    assert (seen["typed"], seen["screen"]) == (False, ["$ claude", "", ">", "", ""])


def test_a_reader_sees_the_screen_and_its_keys_are_not_taken(world: World) -> None:
    """The access is the hub's word in the pairing, as for a person's window: a reader's client takes no keys."""
    world.access = "read"
    found = world.screen(keys=keys_of("rm -rf /", ["enter"]), rows=5, cols=20)
    assert (found["access"], found["typed"], found["screen"]) == ("read", False, ["$ claude", "", ">", "", ""])


def test_nobody_but_who_may_read_the_task_gets_a_screen(world: World) -> None:
    """The hub and the device decide as for every window, and the command opens nothing past their refusal: a revoked
    agent is refused at its signature, another person's agent reads neither the task nor the session's workgroup, and
    the agent of a session has no `window` command at all."""
    for refusal in (
        PlatformError("hub_refused", hub_error="key_revoked", status=401),
        PlatformError("hub_refused", hub_error="not_found", status=404),
    ):
        world.refusal = refusal
        with pytest.raises(PlatformError) as refused:
            world.screen()
        assert refused.value is refusal
    world.refusal = None

    def device_refuses(*_request: Any, **_how: Any) -> terminal.Attached:
        raise PlatformError("device_request_failed", failure="no_terminal")

    with pytest.raises(PlatformError) as refused:
        window_screen(object(), world.task, attach=device_refuses)  # type: ignore[arg-type]
    assert refused.value.fields["failure"] == "no_terminal"
    assert world.attached == []
    assert ("window",) in relay.SESSION_REFUSED


def test_a_paused_session_is_attached_to_as_window_open_does(world: World) -> None:
    """The command attaches in the states `window open` attaches in: the device wakes a suspended or resuming session
    for the connection, so the agent reaches a paused session as its person does."""
    assert windowscreen.PANE_STATES == window.PANE_STATES
    for state in ("suspended", "resuming"):
        world.row["state"] = state
        found = world.screen(rows=5, cols=20)
        assert (found["opened"], found["screen"]) == ("attached", ["$ claude", "", ">", "", ""])
    assert world.attached == [(world.session, world.device)] * 2


def test_a_session_without_a_pane_is_named_and_nothing_is_attached(world: World) -> None:
    world.row["state"] = "starting"
    assert world.screen()["opened"] == "waiting"
    assert world.screen()["state"] == "starting"
    world.row.update(state="idle", running=False)
    assert world.screen(session=world.session)["opened"] == "ended"
    world.row["running"] = True
    world.features = frozenset()
    assert world.screen()["opened"] == "outdated"
    assert world.attached == []
    world.row["task_id"] = uuid7()
    with pytest.raises(PlatformError) as refused:
        world.screen(session=world.session)
    assert refused.value.fields["reason"] == "session_not_in_task"
    for task, session in (("no-task", None), (world.task, "no-session")):
        with pytest.raises(PlatformError):
            window_screen(object(), task, session=session, attach=world.attach)  # type: ignore[arg-type]


@pytest.mark.parametrize(("status", "opened"), [(terminal.GONE, "gone"), (terminal.FAILED, "failed"), (255, "lost")])
def test_a_connection_that_ended_otherwise_gives_no_screen(world: World, status: int, opened: str) -> None:
    world.status = status
    found = world.screen(rows=5, cols=20)
    assert found["opened"] == opened
    assert "screen" not in found
    assert ("why" in found) == (opened == "lost")


def test_the_keys_are_the_text_and_the_named_keys_and_nothing_else() -> None:
    assert keys_of(None, []) == b""
    assert keys_of("a\nb\t", ["escape", "up", "ctrl-c", "enter"]) == b"a\rb\t\x1b\x1b[A\x03\r"
    assert keys_of("über", []) == "über".encode()
    for wrong, reason in (("x" * (windowscreen.TYPE_MAX + 1), "type_too_long"), ("a\x1b[2J", "type_control_character")):
        with pytest.raises(PlatformError) as refused:
            keys_of(wrong, [])
        assert refused.value.fields["reason"] == reason
    assert b"\x02" not in b"".join(windowscreen.KEYS.values())  # no key of the list is tmux's prefix


def drawn(rows: int, cols: int, *chunks: bytes) -> list[str]:
    screen = Screen(rows, cols)
    for chunk in chunks:
        screen.feed(chunk)
    return screen.lines()


def test_the_screen_is_what_a_terminal_shows_after_the_same_bytes() -> None:
    assert drawn(3, 10, b"ab\r\ncd") == ["ab", "cd", ""]
    # positions, colours and the title are control sequences, not text; a sequence may come in two reads
    assert drawn(3, 10, b"\x1b]0;title\x07\x1b[2;3H\x1b[1;31mred\x1b[0m\x1b[1;1Hx") == ["x", "  red", ""]
    assert drawn(2, 10, b"abc\x1b[", b"1;2Hz") == ["azc", ""]
    assert drawn(2, 10, "ä€".encode()[:3], "ä€".encode()[3:]) == ["ä€", ""]
    # erasing: the rest of a line, a whole line, the screen below and the whole screen
    assert drawn(2, 10, b"abcdef\x1b[1;4H\x1b[K") == ["abc", ""]
    assert drawn(2, 10, b"abcdef\x1b[1;4H\x1b[1K") == [" " * 4 + "ef", ""]
    assert drawn(3, 10, b"a\r\nb\r\nc\x1b[2;1H\x1b[J") == ["a", "", ""]
    assert drawn(2, 10, b"a\r\nb\x1b[2J") == ["", ""]
    # a full screen scrolls; a scrolling region keeps the rows outside it
    assert drawn(2, 10, b"a\r\nb\r\nc") == ["b", "c"]
    assert drawn(4, 10, b"top\r\n1\r\n2\r\nbar\x1b[2;3r\x1b[3;1H\n3") == ["top", "2", "3", "bar"]
    assert drawn(3, 10, b"a\r\nb\r\nc\x1b[1;1H\x1bM") == ["", "a", "b"]
    assert drawn(3, 10, b"a\r\nb\r\nc\x1b[2;1H\x1b[L") == ["a", "", "b"]
    assert drawn(3, 10, b"a\r\nb\r\nc\x1b[1;1H\x1b[M") == ["b", "c", ""]
    # characters inserted, deleted and erased in a line; a wide character takes two columns; the line wraps
    assert drawn(1, 10, b"abcd\x1b[1;2H\x1b[P") == ["acd"]
    assert drawn(1, 10, b"abcd\x1b[1;2H\x1b[2@") == ["a  bcd"]
    assert drawn(1, 10, b"abcd\x1b[1;2H\x1b[2X") == ["a  d"]
    assert drawn(1, 10, "日本x".encode()) == ["日本x"]
    assert drawn(2, 4, b"abcdef") == ["abcd", "ef"]
    # the cursor is saved and restored, moved by counts and kept on the screen
    assert drawn(2, 10, b"ab\x1b7\x1b[2;5Hx\x1b8c") == ["abc", " " * 4 + "x"]
    assert drawn(2, 10, b"\x1b[5;50Hx\x1b[9A\x1b[99Dy") == ["y", " " * 9 + "x"]
    assert drawn(2, 10, b"a\tb\bc") == ["a" + " " * 7 + "c", ""]
    # the alternate screen starts empty, and a reset empties everything
    assert drawn(2, 10, b"shell\x1b[?1049hpane") == [" " * 5 + "pane", ""]
    assert drawn(2, 10, b"abc\x1bcx") == ["x", ""]


def test_a_connection_that_never_draws_or_never_ends_is_ended() -> None:
    """The command has its own bound: a pane that draws nothing is left after `seconds`, and an `ssh` that outlives
    the detach is ended."""
    silent = [sys.executable, "-c", "import os, sys, tty\ntty.setraw(0)\nos.read(0, 16)\nsys.exit(0)"]
    capture = Capture(silent, screen=Screen(2, 10), keys=b"never typed", seconds=2, settle=0.2)
    assert capture.wait(timeout=30) == 0
    assert (capture.typed, capture.screen.lines()) == (False, ["", ""])
    deaf = [sys.executable, "-c", "import time\nprint('up', flush=True)\ntime.sleep(600)"]
    capture = Capture(deaf, screen=Screen(2, 10), seconds=5, settle=0.2)
    assert capture.wait(timeout=30) != 0
    assert capture.screen.lines()[0] == "up"
    # the same bounds hold for an `ssh` that never stops writing and never reads
    writes = "import time\nwhile True:\n    print('up', end='\\r', flush=True)\n    time.sleep(0.01)"
    loud = [sys.executable, "-c", writes]
    capture = Capture(loud, screen=Screen(2, 10), seconds=2, settle=0.2)
    assert capture.wait(timeout=30) != 0
    assert capture.screen.lines()[0] == "up"


def test_the_keys_reach_a_pane_that_keeps_drawing_and_the_bound_ends_the_call() -> None:
    """A pane that never stands still gets the keys all the same, `escape` and `ctrl-c` among them, and is left after
    `seconds`: the client detaches by the clock, whatever the pane draws. The screen is the pane's as the client left
    it, not what the client writes while it leaves its alternate screen."""
    keys = keys_of(None, ["escape", "ctrl-c"])
    capture = Capture([sys.executable, "-c", BUSY], screen=Screen(3, 30), keys=keys, seconds=3, settle=0.2)
    assert capture.wait(timeout=30) == 0  # the pane took the detach: nothing had to be ended
    frame, typed, rest = capture.screen.lines()
    assert capture.typed
    assert frame.startswith("frame ")
    assert (typed, rest) == ("keys 1b03", "")
