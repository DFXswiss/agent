"""The time range of a `loki.query` (ADR-440 section 4; `contracts/ops/objects.json#/$defs/params_loki_query`).

The schema checks each field (`operations.checks`); the rules between them are this module's, checked with the formal
checks (`check`, `params_invalid` with a pointer to every field concerned):

- either `since_minutes` (the last minutes up to now; `DEFAULT_SINCE_MINUTES` when neither form is given) or `start`
  and `end` together - never both forms, never one of `start` and `end` alone;
- `end` at most `FUTURE_SECONDS` after now, after `start`, at most `MAX_SPAN_SECONDS` after it; `start` at most
  `MAX_AGE_DAYS` before now; a time the calendar does not know (`2026-02-31`) is invalid.

`of(params, now)` is the `Window` of checked parameters (the executor resolves `since_minutes` when it runs).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.operations.extensions import CheckFailed

DEFAULT_SINCE_MINUTES = 60
FUTURE_SECONDS = 60
MAX_SPAN_SECONDS = 24 * 3600
MAX_AGE_DAYS = 30
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
INVALID = (
    "The time range is either since_minutes or start and end: end at most 60 s in the future and after start, at most"
    " 24 h after start, start at most 30 days ago."
)


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime

    def nanoseconds(self) -> tuple[str, str]:
        """`start` and `end` in nanoseconds since 1970-01-01 UTC (the log store's form)."""
        return _ns(self.start), _ns(self.end)

    def seconds(self) -> int:
        """The length in whole seconds, at least 1 (the audit's `range_seconds`)."""
        return max(1, math.ceil((self.end - self.start).total_seconds()))


def _ns(moment: datetime) -> str:
    return str((moment - EPOCH) // timedelta(microseconds=1) * 1000)


def _parsed(text: str) -> datetime:
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=UTC)


def _time(text: str) -> datetime | None:
    try:
        return _parsed(text)
    except ValueError:
        return None


def of(params: Mapping[str, Any], now: datetime) -> Window:
    """The window of checked parameters."""
    if "start" in params:
        return Window(_parsed(params["start"]), _parsed(params["end"]))
    return Window(now - timedelta(minutes=int(params.get("since_minutes", DEFAULT_SINCE_MINUTES))), now)


def _bad(params: Mapping[str, Any], now: datetime) -> list[str]:
    """The fields that break a rule of the module docstring."""
    given = [name for name in ("since_minutes", "start", "end") if name in params]
    if "since_minutes" in params and len(given) > 1:
        return given
    if ("start" in params) != ("end" in params):
        return ["start", "end"]
    if "start" not in params:
        return []
    start, end = _time(params["start"]), _time(params["end"])
    bad = [name for name, moment in (("start", start), ("end", end)) if moment is None]
    if start is None or end is None:
        return bad
    if end > now + timedelta(seconds=FUTURE_SECONDS) or end <= start:
        bad.append("end")
    if (end - start).total_seconds() > MAX_SPAN_SECONDS:
        bad += ["start", "end"]
    if start < now - timedelta(days=MAX_AGE_DAYS):
        bad.append("start")
    return sorted(set(bad))


def check(params: Mapping[str, Any], now: datetime) -> None:
    """`params_invalid` with the pointers of the fields that break a rule (module docstring)."""
    bad = _bad(params, now)
    if bad:
        raise CheckFailed("params_invalid", pointers=[f"/params/{name}" for name in bad], message=INVALID)
