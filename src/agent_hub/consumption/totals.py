"""The task totals of the chat's usage strip (ADR-477; 03-api.md section 4.11, 06-web.md section 5.2).

`usage_totals(task)` is the one computation of them: the input and output tokens, `cache_tokens` (cache read + cache
write), the comparison value of the usage counters with its bases and `context_share`, the share of its context window
the current main session's last request filled (the newest session of depth 0, as the task row's `main_session_id`),
null without its counter or a known window. It serves the summary of `GET /v1/tasks/{task}/consumption`
(`agent_hub.consumption.read`), `usage` of `GET /v1/tasks/{task}` and `task_usage` of the `session` frame after each
`usage` item (`agent_hub.usage.outbox`) and of the frame of a newly created main session
(`agent_hub.sessions.lifecycle`), so every client shows the same numbers.

A module of its own that reads only `hub.session` and `hub.usage_counter`: the usage outbox imports it, and the reader
of the whole consumption imports the subscriptions, whose outbox reaches the usage outbox.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time

Connection = psycopg.Connection[Any]
STRIP_TOKENS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
STRIP = ("input_tokens", "output_tokens", "cache_tokens", "value_micro_usd", "value_bases", "context_share")
"""The figures of `usage_totals` the summary of `task_consumption` carries (all but `updated_at`)."""
_USAGE = (
    f"SELECT s.depth, {', '.join(f'u.{name}' for name in STRIP_TOKENS)}, u.cost_micro_usd, u.cost_basis,"
    " u.context_used_tokens, u.context_window_tokens, u.updated_at"
    " FROM hub.session s LEFT JOIN hub.usage_counter u ON u.session_id = s.id WHERE s.task_id = %s"
    " ORDER BY s.created_at DESC, s.id DESC"
)
"""Every session of a task with its counter (none before its first `usage` item), the newest first."""


def context_share(used: int | None, window: int | None) -> float | None:
    """The share of its context window the last request of a session filled (its input and cache tokens over the
    window), null without a usage counter or without a known window."""
    if used is None or not window:
        return None
    return int(used) / int(window)


def usage_totals(connection: Connection, task: UUID | str) -> dict[str, Any]:
    """The figures of the chat's usage strip (module docstring), the one computation of them.
    `updated_at` is the newest counter of the task (null before its first one), so a client keeps the newer figures
    when an answer and a frame cross."""
    tokens = dict.fromkeys(STRIP_TOKENS, 0)
    value = 0
    bases: set[str] = set()
    context: float | None = None
    main_seen = False
    newest: datetime | None = None
    for depth, *counts, cost, basis, used, window, updated in connection.execute(_USAGE, (task,)).fetchall():
        if depth == 0 and not main_seen:
            # the newest session of depth 0 is the current main session (`main_session_id` of the task row)
            main_seen = True
            context = context_share(used, window)
        if updated is None:
            continue
        for name, count in zip(STRIP_TOKENS, counts, strict=True):
            tokens[name] += int(count)
        value += int(cost)
        bases.add(basis)
        newest = updated if newest is None else max(newest, updated)
    return {
        "input_tokens": tokens["input_tokens"],
        "output_tokens": tokens["output_tokens"],
        "cache_tokens": tokens["cache_read_tokens"] + tokens["cache_write_tokens"],
        "value_micro_usd": value,
        "value_bases": sorted(bases),
        "context_share": context,
        "updated_at": None if newest is None else format_time(newest),
    }
