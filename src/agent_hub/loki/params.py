"""The parameters of a `loki.query` as the hub checks them before it queries (ADR-723 section 4).

The runner checks the same rules first (`agent_runner.loki.window`, `agent_runner.operations.checks`); the hub cannot
import the runner (`tests/platform/test_import_boundaries.py`) and does not trust a device, so it checks them again
here, the bounds of `contracts/ops/objects.json#/$defs/params_loki_query` included:

- `query`: LogQL, printable ASCII, 1 to `MAX_QUERY` characters (required);
- the time range: either `since_minutes` (1 to `MAX_SINCE_MINUTES`, default `DEFAULT_SINCE_MINUTES`: the last minutes
  up to now) or `start` and `end` together (UTC times of the API form): `end` after `start`, at most `MAX_SPAN` after
  it, at most `FUTURE` after now, `start` at most `MAX_AGE` before now;
- `limit` 1 to `MAX_LIMIT` (default `DEFAULT_LIMIT`), `direction` `backward` (default) or `forward`, `step` 1 to
  `MAX_STEP` seconds (optional);
- no other field.

`parse(params, now)` answers the `Query` or raises `Invalid` with the JSON pointers of every field concerned.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

MAX_QUERY = 2048
DEFAULT_SINCE_MINUTES = 60
MAX_SINCE_MINUTES = 1440
MAX_SPAN = timedelta(hours=24)
MAX_AGE = timedelta(days=30)
FUTURE = timedelta(seconds=60)
DEFAULT_LIMIT = 100
MAX_LIMIT = 1000
MAX_STEP = 3600
DIRECTIONS = ("backward", "forward")
FIELDS = frozenset({"query", "since_minutes", "start", "end", "limit", "direction", "step"})
QUERY_RE = re.compile(r"[ -~]{1,2048}")
TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class Invalid(Exception):
    """The parameters break a rule of the module docstring; `pointers` names the fields."""

    def __init__(self, pointers: list[str]) -> None:
        super().__init__(pointers)
        self.pointers = pointers


@dataclass(frozen=True)
class Query:
    """A checked query: the LogQL text, the time range, the limit, the direction and the optional step."""

    logql: str
    start: datetime
    end: datetime
    limit: int
    direction: str
    step: int | None

    def seconds(self) -> int:
        """The length of the time range in whole seconds, at least 1."""
        return max(1, math.ceil((self.end - self.start).total_seconds()))

    def digest(self) -> str:
        """The SHA-256 of the query text (hex), the audit row's binding to the stored text."""
        return hashlib.sha256(self.logql.encode()).hexdigest()

    def request(self) -> dict[str, str]:
        """The query string of the log store's `query_range` (`start` and `end` in nanoseconds)."""
        sent = {
            "query": self.logql,
            "start": _nanoseconds(self.start),
            "end": _nanoseconds(self.end),
            "limit": str(self.limit),
            "direction": self.direction,
        }
        if self.step is not None:
            sent["step"] = str(self.step)
        return sent


def _nanoseconds(moment: datetime) -> str:
    return str((moment - EPOCH) // timedelta(microseconds=1) * 1000)


def _count(value: Any, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or TIME_RE.fullmatch(value) is None:
        return None
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def _fields(params: Mapping[str, Any]) -> list[str]:
    """The names of the fields that break a rule of their own."""
    bad = sorted(set(params) - FIELDS)
    query = params.get("query")
    if not isinstance(query, str) or QUERY_RE.fullmatch(query) is None:
        bad.append("query")
    rules: dict[str, Callable[[Any], bool]] = {
        "since_minutes": lambda value: _count(value, 1, MAX_SINCE_MINUTES),
        "limit": lambda value: _count(value, 1, MAX_LIMIT),
        "step": lambda value: _count(value, 1, MAX_STEP),
        "direction": lambda value: value in DIRECTIONS,
        "start": lambda value: _time(value) is not None,
        "end": lambda value: _time(value) is not None,
    }
    bad.extend(name for name, rule in rules.items() if name in params and not rule(params[name]))
    return bad


def _range(params: Mapping[str, Any], now: datetime) -> tuple[datetime, datetime]:
    """The time range of fields that are valid each (module docstring); `Invalid` when they break a rule together."""
    if "since_minutes" in params:
        if "start" in params or "end" in params:
            raise Invalid([name for name in ("since_minutes", "start", "end") if name in params])
        return now - timedelta(minutes=params["since_minutes"]), now
    if "start" not in params and "end" not in params:
        return now - timedelta(minutes=DEFAULT_SINCE_MINUTES), now
    start, end = _time(params.get("start")), _time(params.get("end"))
    if start is None or end is None:
        raise Invalid(["start", "end"])
    bad = []
    if end <= start or end - start > MAX_SPAN or end > now + FUTURE:
        bad.append("end")
    if end - start > MAX_SPAN or start < now - MAX_AGE:
        bad.append("start")
    if bad:
        raise Invalid(sorted(bad))
    return start, end


def parse(params: Any, now: datetime) -> Query:
    """The checked query of `params` (module docstring); `Invalid` with the pointers otherwise."""
    if not isinstance(params, Mapping):
        raise Invalid([""])
    bad = _fields(params)
    if bad:
        raise Invalid(sorted(set(bad)))
    start, end = _range(params, now)
    return Query(
        logql=params["query"],
        start=start,
        end=end,
        limit=params.get("limit", DEFAULT_LIMIT),
        direction=params.get("direction", DIRECTIONS[0]),
        step=params.get("step"),
    )


def pointers(names: list[str]) -> list[str]:
    """The JSON pointers of the fields `names` below `params` of the request."""
    return [f"/params/{name}" if name else "/params" for name in names]
