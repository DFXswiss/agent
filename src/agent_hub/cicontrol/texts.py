"""What the statuses of a head say. The aggregate `agent/ci` and the words of a finished check are those of the CI
controller of a device (`agent_runner.ci.aggregate`, `agent_runner.ci.controller.describe`), which the merge gate and
the pages read; `tests/platform/hub/cicontrol/test_words_and_definition.py`
compares them."""

from __future__ import annotations

import re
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
QUEUED, IN_PROGRESS, COMPLETED = "queued", "in_progress", "completed"
"""What a check run says: the check waits, it runs, it ended."""
CANCELLED = "cancelled"
NEUTRAL = "neutral"
"""The end of a check the definition of the head no longer names: no check of the head any more."""
TITLES = {
    QUEUED: "queued",
    IN_PROGRESS: "running",
    "success": "passed",
    "failure": "failed",
    CANCELLED: "cancelled",
    NEUTRAL: "removed",
}
"""The word of a check run's title by its conclusion, or its phase while it has none."""
REMOVED = "no check of this head any more: the definition does not name it"
REPLACED = "no result of its own: the newer report of this name counts"
LEFT = "no result: the controller that reported this check stopped"
STAMP = re.compile(r"\[[0-9a-f]{12}\] ")
RUNNING = re.compile(r"running|[1-9][0-9]* of [0-9]+ running")
"""The start of the words of a check that runs, its own and the aggregate's."""
BETWEEN = re.compile(r"0 of [0-9]+ running")
"""The start of the aggregate's words while no check runs and one waits."""


def shorten(text: str, room: int = DESCRIPTION_MAX) -> str:
    return text if len(text) <= room else text[: room - 1] + "…"


def stamped(digest: str, text: str) -> str:
    """The description under the definition `digest`, as the merge gate reads it."""
    stamp = f"[{digest}] "
    return stamp + shorten(text, DESCRIPTION_MAX - len(stamp))


def conclusion(state: str) -> str:
    """The conclusion of a check run that ended with `state`. `error` ends as `cancelled`: it is no result of the
    check."""
    return CANCELLED if state == "error" else state


def phase(context: str, state: str, description: str, before: str | None) -> tuple[str, str | None]:
    """Status and conclusion of the check run that says `state` and `description` (`agent_runner.ci.github.run_phase`
    and `AppGitHub._phase`). The aggregate of a head whose checks began stays `in_progress` (`before`) between two of
    them."""
    text = STAMP.sub("", description, count=1)
    if state != "pending":
        return COMPLETED, conclusion(state)
    between = context == AGGREGATE and before == IN_PROGRESS and BETWEEN.match(text) is not None
    return IN_PROGRESS if between or RUNNING.match(text) else QUEUED, None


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


def _at(time: datetime) -> str:
    return f"{time.astimezone(UTC):%H:%M} UTC"


def waiting(cpus: int, asked_at: datetime, waits: Mapping[str, Any] | None) -> str:
    """Why a check waits for a device. Only a judgement of the devices (`room`) says that none has room. A check run is
    public, so it says nothing about the devices themselves: no ID, no number of them and no reason of a single one
    (CONTRIBUTING.md, "Which machines exist is data of the hub"). `queue` and `busy` share their words: a check may
    change between the two with every round, and each change of the words is a write to GitHub."""
    why = None if waits is None else waits.get("why")
    if waits is not None and why == "room":
        judged = _at(datetime.fromisoformat(waits["since"]))
        said = f"no device had room for a {cpus}-core CI VM at {judged}"
    elif why in ("queue", "busy"):
        said = "not judged now: earlier checks or other work of the hub went first"
    else:
        said = "in the queue for the next round of placements"
    return f"{said}; waits since {_at(asked_at)}"
