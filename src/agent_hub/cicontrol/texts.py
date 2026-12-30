"""What the statuses of a head say. The aggregate `agent/ci` and the words of a finished check are those of the CI
controller of a device (`agent_runner.ci.aggregate`, `agent_runner.ci.controller.describe`), which the merge gate and
the pages read; `tests/platform/hub/cicontrol/test_words_and_definition.py`
compares them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

AGGREGATE = "agent/ci"
DESCRIPTION_MAX = 140
"""GitHub keeps at most 140 characters of a status description."""
HELD = "waiting for the defect-free Review 1 comment of this head"
HELD_RECORD = "waiting for a clean Review 1 record of this head"
SUPERSEDED = "superseded by a newer head"
OPEN = frozenset({"queued", "running"})
FAILURE = frozenset({"failed", "timed_out"})
WORDS = {"failed": "failed", "timed_out": "timed out", "cancelled": "cancelled", "error": "error"}
STATES = {"passed": "success", "failed": "failure", "timed_out": "failure", "cancelled": "error", "error": "error"}
"""The state of the commit status of a finished check."""


def shorten(text: str, room: int = DESCRIPTION_MAX) -> str:
    return text if len(text) <= room else text[: room - 1] + "…"


def stamped(digest: str, text: str) -> str:
    """The description under the definition `digest`, as the merge gate reads it."""
    stamp = f"[{digest}] "
    return stamp + shorten(text, DESCRIPTION_MAX - len(stamp))


def aggregate(checks: Sequence[tuple[str, str]], *, held: bool, records: bool) -> tuple[str, str]:
    """State and description of `agent/ci` over the checks `(name, state)`: a success only when every check passed."""
    total = len(checks)
    negative = [(name, state) for name, state in checks if state != "passed" and state not in OPEN]
    if negative:
        state = "failure" if any(found in FAILURE for _name, found in negative) else "error"
        named = ", ".join(f"{name} ({WORDS.get(found, 'unknown')})" for name, found in negative)
        return state, shorten(f"{len(negative)} of {total} not passed: {named}")
    if total == 0:
        return "error", "no check ran"
    running = sum(state == "running" for _name, state in checks)
    queued = sum(state == "queued" for _name, state in checks)
    passed = total - running - queued
    if running == 0 and queued == 0:
        return "success", f"{total} of {total} passed"
    if queued and not running and held:
        return "pending", HELD_RECORD if records else HELD
    parts = [f"{running} of {total} running"]
    if queued:
        parts.append(f"{queued} queued")
    if passed:
        parts.append(f"{passed} passed")
    return "pending", ", ".join(parts)


def ended(state: str, reason: str | None, duration_ms: int, counts: Mapping[str, Any] | None) -> str:
    """The description of a finished check; nothing of its output."""
    seconds = max(0, duration_ms // 1000)
    took = f"{seconds // 60}m{seconds % 60:02d}s"
    text = {
        "passed": f"passed in {took}",
        "failed": f"failed in {took}",
        "timed_out": f"timed out after {took}",
        "cancelled": f"cancelled ({reason or 'stopped'})",
        "error": f"error ({reason or 'unknown'})",
    }[state]
    shown = [
        f"{value} {word}"
        for word in ("passed", "failed", "skipped", "errors")
        if isinstance(value := (counts or {}).get(word), int) and not isinstance(value, bool)
    ]
    return f"{text}: {', '.join(shown)}" if shown else text


def no_room(cpus: int, since: datetime) -> str:
    return f"no room for a {cpus}-core CI VM on any device since {since.astimezone(UTC):%H:%M} UTC"
