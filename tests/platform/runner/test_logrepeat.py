"""U-RUN-logrepeat (2026-12-11): a log line of a condition that repeats is written once per change, then counted, and
once more every `REMIND_S` while the condition lasts."""

from __future__ import annotations

import pytest

from agent_runner import logrepeat
from agent_runner.logrepeat import Repeats


def make() -> tuple[Repeats, list[str], list[float]]:
    lines: list[str] = []
    now = [0.0]
    return Repeats(lines.append, lambda: now[0]), lines, now


def test_a_repeated_condition_is_written_once_then_counted_and_reminded() -> None:
    repeats, lines, now = make()
    for _ in range(2521):  # as many lines as in 13 minutes on 2026-12-11, four a second
        repeats.say("scope", "key_waiting scope=s seq=1 epoch=1")
        now[0] += 0.25
    assert lines == ["key_waiting scope=s seq=1 epoch=1", "key_waiting scope=s seq=1 epoch=1 repeated=2400"]
    repeats.end("scope", "key_waiting_ended scope=s")
    assert lines[-1] == "key_waiting_ended scope=s repeated=120"
    repeats.end("scope", "key_waiting_ended scope=s")  # no open condition: nothing
    assert len(lines) == 3


def test_a_changed_condition_is_written_at_once_and_keys_are_apart() -> None:
    repeats, lines, _ = make()
    repeats.say("a", "status_refused owner=a code=device_not_assigned")
    repeats.say("b", "status_refused owner=b code=device_not_assigned")
    repeats.say("a", "status_refused owner=a code=device_not_assigned")
    repeats.say("a", "status_refused owner=a code=version_conflict")
    assert lines == [
        "status_refused owner=a code=device_not_assigned",
        "status_refused owner=b code=device_not_assigned",
        "status_refused owner=a code=version_conflict",
    ]
    repeats.end("never", "status_accepted owner=never")
    assert len(lines) == 3
    assert repeats.remind_s == logrepeat.REMIND_S


def test_the_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(logrepeat, "MAX_KEYS", 2)
    repeats, lines, _ = make()
    for key in ("a", "b", "c"):
        repeats.say(key, f"line {key}")
    assert list(repeats.open) == ["b", "c"]  # the oldest condition is forgotten first
    repeats.say("a", "line a")  # forgotten: written again
    assert lines[-1] == "line a"
