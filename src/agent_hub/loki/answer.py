"""The result of a `loki.query` the hub relays to the session (ADR-775 section 4; `contracts/ops/objects.json#/$defs/
result_loki_query`).

`{result_type, entries, series, rows_total, truncated}`. A log query (`streams`) answers `entries`: the lines of every
stream merged and ordered by time in the requested direction, each `{ts, labels, line}` with the line cut to
`MAX_LINE` characters, at most `limit` of them; a metric query (`matrix`, `vector`) answers `series` `{labels,
values}` (a vector's single value as the one pair of `values`). `rows_total` is the number of entries or series the
store answered; the last ones are left out (`truncated`) until the answer is at most `MAX_ANSWER_BYTES`. More than
`MAX_SERIES` series or `MAX_VALUES` points of one series is `client.TooLarge`, as a body beyond the bytes the hub
reads; any other shape is `Broken`.

The result exists only in the memory of the process, until the device took it (`agent_hub.loki.pending`): nothing here
stores, caches or logs it.
"""

from __future__ import annotations

import json
from typing import Any

from agent_hub.loki.client import Answer, TooLarge
from agent_hub.loki.params import Query

MAX_ANSWER_BYTES = 200 * 1024
MAX_LINE = 2000
MAX_SERIES = 10000
MAX_VALUES = 11000
TS_DIGITS = 20


class Broken(Exception):
    """The store answered something that is no query result of the known shapes."""


def _labels(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        raise Broken
    return dict(value)


def _timestamp(value: Any) -> bool:
    return isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= TS_DIGITS


def _entries(result: list[Any]) -> list[dict[str, Any]]:
    """The lines of every stream as entries (unordered)."""
    found: list[dict[str, Any]] = []
    for stream in result:
        if not isinstance(stream, dict) or not isinstance(stream.get("values"), list):
            raise Broken
        labels = _labels(stream.get("stream"))
        for value in stream["values"]:
            if not (isinstance(value, list) and len(value) == 2 and _timestamp(value[0]) and isinstance(value[1], str)):
                raise Broken
            found.append({"ts": value[0], "labels": labels, "line": value[1][:MAX_LINE]})
    return found


def _pair(value: Any) -> list[Any]:
    """A `[time, value]` point of a metric: a number and a text."""
    if not (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], int | float)
        and not isinstance(value[0], bool)
        and isinstance(value[1], str)
    ):
        raise Broken
    return value


def _series(result_type: str, result: list[Any]) -> list[dict[str, Any]]:
    if len(result) > MAX_SERIES:
        raise TooLarge
    found: list[dict[str, Any]] = []
    for item in result:
        if not isinstance(item, dict):
            raise Broken
        values = item.get("values") if result_type == "matrix" else [item.get("value")]
        if not isinstance(values, list):
            raise Broken
        if len(values) > MAX_VALUES:
            raise TooLarge
        found.append({"labels": _labels(item.get("metric")), "values": [_pair(value) for value in values]})
    return found


def _fit(result: dict[str, Any], name: str, items: list[Any]) -> None:
    """Put the first `items` into `result[name]` while the answer stays within `MAX_ANSWER_BYTES`."""
    room = MAX_ANSWER_BYTES - len(json.dumps(result).encode()) - 64
    kept = 0
    for item in items:
        room -= len(json.dumps(item).encode()) + 1
        if room < 0:
            break
        kept += 1
    result[name] = items[:kept]
    result["truncated"] = result["truncated"] or kept < len(items)


def shape(found: Answer, query: Query) -> dict[str, Any]:
    """The result object within `MAX_ANSWER_BYTES` (module docstring); `Broken` for an unknown shape."""
    result: dict[str, Any] = {
        "result_type": found.result_type,
        "entries": [],
        "series": [],
        "rows_total": len(found.result),
        "truncated": False,
    }
    if found.result_type == "streams":
        entries = _entries(found.result)
        entries.sort(key=lambda entry: int(entry["ts"]), reverse=query.direction == "backward")
        result["rows_total"] = len(entries)
        result["truncated"] = len(entries) > query.limit
        _fit(result, "entries", entries[: query.limit])
    elif found.result_type in ("matrix", "vector"):
        _fit(result, "series", _series(found.result_type, found.result))
    else:
        raise Broken
    return result
