"""The time range of a `loki.query` (ADR-440 section 4; `contracts/ops/objects.json#/$defs/params_loki_query`).

The schema checks each field (`operations.checks`); the rules between them are checked with the formal checks
(`check`, `params_invalid` with a pointer to every field concerned):

- either `since_minutes` (the last minutes up to now; `DEFAULT_SINCE_MINUTES` when neither form is given) or `start`
  and `end` together - never both forms, never one of `start` and `end` alone (this module);
- `end` after `start` and at most `MAX_SPAN_SECONDS` after it, a time the calendar does not know (`2026-02-31`) is
  invalid: the period rules of the analysis reads, `queries.analysis_api.period` with these bounds;
- `end` at most `FUTURE_SECONDS` after now, `start` at most `MAX_AGE_DAYS` before now (this module).

`of(params, now)` is the `Window` of checked parameters (the executor resolves `since_minutes` when it runs).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.operations.extensions import CheckFailed
from agent_runner.queries.analysis_api import period

DEFAULT_SINCE_MINUTES = 60
FUTURE_SECONDS = 60
MAX_SPAN_SECONDS = 24 * 3600
MAX_SPAN = timedelta(seconds=MAX_SPAN_SECONDS)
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


class _Broken(Exception):
    def __init__(self, names: list[str]) -> None:
        super().__init__()
        self.names = names


def _bad(params: Mapping[str, Any], now: datetime) -> list[str]:
    """The fields that break a rule of the module docstring. The rules a period of the analysis reads has too (valid
    times, `end` after `start`, the longest span) are `queries.analysis_api.period`'s; only the two forms and the
    bounds against now are this module's."""
    given = [name for name in ("since_minutes", "start", "end") if name in params]
    if "since_minutes" in params and len(given) > 1:
        return given
    if ("start" in params) != ("end" in params):
        return ["start", "end"]
    if "start" not in params:
        return []
    bad: list[str] = []
    try:
        period(params, since_name="start", until_name="end", max_span=MAX_SPAN, refused=_Broken)
    except _Broken as broken:
        bad = broken.names
    start, end = _time(params["start"]), _time(params["end"])
    if start is None or end is None:
        return bad
    if end > now + timedelta(seconds=FUTURE_SECONDS):
        bad.append("end")
    if start < now - timedelta(days=MAX_AGE_DAYS):
        bad.append("start")
    return bad


def check(params: Mapping[str, Any], now: datetime) -> None:
    """`params_invalid` with the pointers of the fields that break a rule (module docstring)."""
    bad = sorted(set(_bad(params, now)))
    if bad:
        raise CheckFailed("params_invalid", pointers=[f"/params/{name}" for name in bad], message=INVALID)
