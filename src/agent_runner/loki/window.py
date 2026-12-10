"""The time range of a `loki.query` (ADR-775 section 4; `contracts/ops/objects.json#/$defs/params_loki_query`).

The schema checks each field (`operations.checks`); the rules between them are checked with the formal checks
(`check`, `params_invalid` with a pointer to every field concerned):

- either `since_minutes` (the last minutes up to now; `DEFAULT_SINCE_MINUTES` when neither form is given) or `start`
  and `end` together - never both forms, never one of `start` and `end` alone (this module);
- `end` after `start` and at most `MAX_SPAN_SECONDS` after it, a time the calendar does not know (`2026-02-31`) is
  invalid: the period rules of the analysis reads, `queries.analysis_api.period` with these bounds;
- `end` at most `FUTURE_SECONDS` after now, `start` at most `MAX_AGE_DAYS` before now (this module).

The hub checks the same rules again and resolves the range when it runs the query (`agent_hub.loki.params`); without
either form it takes the last 60 minutes.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from agent_runner.operations.extensions import CheckFailed
from agent_runner.queries.analysis_api import period

FUTURE_SECONDS = 60
MAX_SPAN_SECONDS = 24 * 3600
MAX_SPAN = timedelta(seconds=MAX_SPAN_SECONDS)
MAX_AGE_DAYS = 30
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
INVALID = (
    "The time range is either since_minutes or start and end: end at most 60 s in the future and after start, at most"
    " 24 h after start, start at most 30 days ago."
)


def _time(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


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
