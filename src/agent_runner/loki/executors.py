"""Executor of `loki.query` (ADR-440 sections 4 and 5; 05-runner.md section 12.3a; `<area>/executors.py:EXECUTORS`).

The device queries the log store itself - no work VM, no slot: the task owner's released login (`access.login_for`,
checked again at execution, with the session's model) opens on the device for this one query and the client sends it
(`client.query`, read only: one path, one `GET`).

- **Answer**: `{result_type, entries, series, rows_total, truncated}`. A log query (`streams`) answers `entries`: the
  lines of every stream merged and ordered by time in the requested direction, each `{ts, labels, line}` with the
  line cut to `MAX_LINE` characters, at most `limit` of them; a metric query (`matrix`, `vector`) answers `series`
  `{labels, values}` (a vector's single value as the one pair of `values`). `rows_total` is the number of entries or
  series the store answered; the last ones are left out (`truncated`) until the answer is at most
  `MAX_ANSWER_BYTES`. Any other shape is `upstream_error`.
- **Refusals of the store** reach the session in plain words (E-05): `400` -> `params_invalid` with the store's
  message (a LogQL parse error); `401` -> `upstream_error` naming the owner's remedy; `403` -> `upstream_error` (the
  login is not admitted to the query path); `429` and `5xx` -> `upstream_error`, retryable; no answer in time ->
  `timeout`, retryable; anything else (a redirect, a body that is no query result) -> `upstream_error`. A message is
  passed on only as printable ASCII, bounded, with the login's user and password replaced by `[hidden]`.
- **Audit** (section 5): every attempt that went to the store writes `loki.read` through the outbox (target the login
  record) with the operation, the owner, the length of the time range, the limit, the number of entries or series the
  store answered (`rows_total`, also when the answer is truncated) and the outcome - never the query, a label value or
  a log line, never the login.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from agent_runner.credentials import owner_access
from agent_runner.loki import access, client, window
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed

MAX_ANSWER_BYTES = 200 * 1024
MAX_LINE = 2000
MAX_SERIES = 10000
MAX_VALUES = 11000
DEFAULT_LIMIT = 100
DEFAULT_DIRECTION = "backward"
TS_DIGITS = 20
LOGIN = (
    "The log store refused the task owner's login; the owner stores it again with agent-platform credentials set-loki."
)
PATH = "The log store does not admit the task owner's login to the query path."
BUSY = "The log store is not available right now; try again later."
SLOW = "The log store did not answer in time; try again later."
BROKEN = "The log store answered with something that is no query result."


def _broken() -> OperationFailed:
    return OperationFailed("upstream_error", message=BROKEN)


def _refused_query(said: str) -> str:
    return f"The log store refused the query: {said.rstrip('.')}." if said else "The log store refused the query."


def failure(refused: client.Refused, login: access.Login) -> tuple[str, OperationFailed]:
    """The audit result and the failure of a refusal (module docstring)."""
    if refused.status == 429 or refused.status >= 500:
        return "upstream_error", OperationFailed("upstream_error", retryable=True, message=BUSY)
    if refused.status == 400:
        said = owner_access.plain(refused.message, (login.password, login.user))
        return "params_invalid", OperationFailed("params_invalid", message=_refused_query(said))
    texts = {401: LOGIN, 403: PATH}
    return "upstream_error", OperationFailed("upstream_error", message=texts.get(refused.status, BROKEN))


def _labels(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(item, str) for item in value.values()):
        raise _broken()
    return dict(value)


def _entries(result: list[Any]) -> list[dict[str, Any]]:
    """The lines of every stream as entries (unordered)."""
    found: list[dict[str, Any]] = []
    for stream in result:
        if not isinstance(stream, dict) or not isinstance(stream.get("values"), list):
            raise _broken()
        labels = _labels(stream.get("stream"))
        for value in stream["values"]:
            if not (
                isinstance(value, list)
                and len(value) == 2
                and isinstance(value[0], str)
                and value[0].isascii()
                and value[0].isdigit()
                and len(value[0]) <= TS_DIGITS
                and isinstance(value[1], str)
            ):
                raise _broken()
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
        raise _broken()
    return value


def _series(result_type: str, result: list[Any]) -> list[dict[str, Any]]:
    if len(result) > MAX_SERIES:
        raise _broken()
    found: list[dict[str, Any]] = []
    for item in result:
        if not isinstance(item, dict):
            raise _broken()
        values = item.get("values") if result_type == "matrix" else [item.get("value")]
        if not isinstance(values, list) or len(values) > MAX_VALUES:
            raise _broken()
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


def answer(found: client.Answer, params: Mapping[str, Any]) -> dict[str, Any]:
    """The result object within `MAX_ANSWER_BYTES` (module docstring)."""
    result: dict[str, Any] = {
        "result_type": found.result_type,
        "entries": [],
        "series": [],
        "rows_total": len(found.result),
        "truncated": False,
    }
    if found.result_type == "streams":
        entries = _entries(found.result)
        newest_first = params.get("direction", DEFAULT_DIRECTION) == "backward"
        entries.sort(key=lambda entry: int(entry["ts"]), reverse=newest_first)
        limit = int(params.get("limit", DEFAULT_LIMIT))
        result["rows_total"] = len(entries)
        result["truncated"] = len(entries) > limit
        _fit(result, "entries", entries[:limit])
    elif found.result_type in ("matrix", "vector"):
        _fit(result, "series", _series(found.result_type, found.result))
    else:
        raise _broken()
    return result


def request(params: Mapping[str, Any], span: window.Window) -> dict[str, str]:
    """The query string of the store's `query_range`."""
    start, end = span.nanoseconds()
    sent = {
        "query": str(params["query"]),
        "start": start,
        "end": end,
        "limit": str(params.get("limit", DEFAULT_LIMIT)),
        "direction": str(params.get("direction", DEFAULT_DIRECTION)),
    }
    if "step" in params:
        sent["step"] = str(params["step"])
    return sent


async def _audit(ctx: OperationContext, login: access.Login, span: window.Window, rows: int, outcome: str) -> None:
    op, env = ctx.operation, ctx.env
    row = {
        "action": "loki.read",
        "result": "ok" if outcome == "ok" else "failed",
        "task_id": op.task_id,
        "session_id": op.session_id,
        "target_kind": "credential",
        "target_id": login.record_id,
        "detail": {
            "operation_id": op.id,
            "owner_id": login.owner_id,
            "range_seconds": span.seconds(),
            "limit": int(ctx.params.get("limit", DEFAULT_LIMIT)),
            "entries": rows,
            "result": outcome,
        },
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


async def query(ctx: OperationContext) -> dict[str, Any]:
    try:
        login = await access.login_for(ctx.context, ctx.operation, ctx.session)
    except CheckFailed as refused:
        retryable = refused.code == "hub_unreachable"
        raise OperationFailed(refused.code, retryable=retryable, message=refused.message) from None
    span = window.of(ctx.params, datetime.now(UTC))
    try:
        result = answer(await client.query(login, request(ctx.params, span)), ctx.params)
    except client.Refused as refused:
        outcome, failed = failure(refused, login)
    except httpx.TimeoutException:
        outcome, failed = "timeout", OperationFailed("timeout", retryable=True, message=SLOW)
    except httpx.TransportError:
        outcome, failed = "upstream_error", OperationFailed("upstream_error", retryable=True, message=BUSY)
    except OperationFailed as broken:
        outcome, failed = "upstream_error", broken
    else:
        await _audit(ctx, login, span, int(result["rows_total"]), "ok")
        return result
    await _audit(ctx, login, span, 0, outcome)
    raise failed


EXECUTORS: dict[str, Callable[..., Any]] = {"loki.query": query}
