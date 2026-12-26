"""Monitors of tasks (ADR-940 sections 6 to 8, package P3a): the agent tool's side of the working mode `monitor`.

- `monitor list [--state S] [--before CURSOR] [--limit N]`: the monitors of the tasks the user reads, newest change
  first (`GET /v1/monitors`), with `--state` only those in that state: every record the hub answers, the hub's figures
  - `total` (under `--state`) and `by_state` (the count per state, `STATES`, without it) - in a first line
  (`figures_line`), one line per monitor (`monitor_line`) and the hub's `truncated`, with a last line when more follow:
  `NEXT_LINE` with the cursor `next_before`, which the hub gives with `--before` or `--limit`, else `CUT_LINE`. The hub
  counts each figure up to `COUNTED_MAX` + 1, which the line shows as "more than" (`shown`). A `total` or a count that
  is no non-negative integer, a `by_state` without exactly the keys of `STATES`, a `truncated` that is no boolean or a
  `next_before` that is neither a text nor null is `response_invalid`;
- `monitor show --task ID`: one task's monitor (`GET /v1/tasks/{task}/monitor`), the record, its line and one line per
  open hit (`hit_line`); a read, it wakes nothing;
- `task pause --task ID` / `task resume --task ID`: `PUT /v1/tasks/{task}/monitor` with `{"paused": true|false}` (a
  paused monitor orders no run and no wake; resume orders the next run at once, ADR-940 section 6);
- `task create --monitor [INTERVAL]` (`cli.cmd_task_create`): the shorthand of `--mode monitor` (ADR-940 section 1);
  with an INTERVAL (seconds, or a number with `s`, `m` or `h`) the interval is set with
  `PUT /v1/tasks/{task}/monitor {"interval_s"}` once the task exists (`set_interval`). The interval is checked here
  against the hub's bounds before the task is created, so a wrong one creates nothing.

The tool computes nothing of a monitor: state, reason, counters and hits are the hub's (E-58). The hub's refusals
become clear next steps (`refusal`): `not_found` (a task that never had the mode, or an unknown task) is `not_found`
with the reason `monitor_or_task`, `409 conflict` with `detail.reason` `monitor_off` (the mode is off or the task is
closed) is `hub_refused` with the reason `monitor_off`.

Every monitor of the list and every answer about one carries the task's link `url`, from the organization the hub's
record names (`agent_platform.weblinks`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import weblinks
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

MODE = "monitor"
MIN_INTERVAL_S = 60
MAX_INTERVAL_S = 86_400
"""The bounds of the interval (`agent_hub.monitor.rules`, ADR-940 section 3)."""
_INTERVAL = re.compile(r"([0-9]{1,6})([smh]?)")
_UNIT = {"": 1, "s": 1, "m": 60, "h": 3600}
STATES = ("running", "degraded", "stale", "paused", "off")
"""The keys of the hub's `by_state` (`api/monitors-list.response.json`), in the order of the figures' line."""
PAGE_MAX = 100
"""The most monitors of one answer (`agent_hub.monitor.routes.LIST_MAX`)."""
COUNTED_MAX = 1000
"""The hub counts a figure up to one more than this (`agent_hub.monitor.routes.TOTAL_MAX`): 1001 says "more than
1000"."""
CUT_LINE = (
    "the list is cut: these are the most recently changed monitors, more exist; page through them with --limit"
    f" {PAGE_MAX}"
)
"""The last line of `monitor list` without `--limit` and `--before` when the hub says `truncated`."""
NEXT_LINE = "more monitors follow: the next page is --before {cursor} with the same --state and --limit"
"""The last line of a page that is not the last one."""


def interval_seconds(text: str) -> int:
    """The interval of `--monitor INTERVAL` in seconds: `300`, `90s`, `5m` or `1h`, within the hub's bounds
    (`invalid_argument` with the reason `interval_invalid` otherwise)."""
    found = _INTERVAL.fullmatch(text.strip())
    if found is None:
        raise PlatformError("invalid_argument", reason="interval_invalid")
    seconds = int(found.group(1)) * _UNIT[found.group(2)]
    if not MIN_INTERVAL_S <= seconds <= MAX_INTERVAL_S:
        raise PlatformError("invalid_argument", reason="interval_invalid")
    return seconds


def with_monitor(modes: list[str] | None) -> list[str]:
    """The modes of `task create` with `monitor` among them (once, after the ones given)."""
    chosen = list(modes or [])
    return chosen if MODE in chosen else [*chosen, MODE]


def _path(task: str) -> str:
    return f"/v1/tasks/{segment(task)}/monitor"


def refusal(error: PlatformError) -> PlatformError:
    """The error to show for a hub refusal of a monitor route (module docstring); any other error unchanged."""
    code = error.fields.get("hub_error")
    if code == "not_found":
        return PlatformError("not_found", hub_error=code, reason="monitor_or_task")
    reason = error.detail.get("reason")
    if (code, reason) == ("conflict", "monitor_off"):
        return PlatformError("hub_refused", **{**error.fields, "reason": reason})
    return error


def _record(answer: Mapping[str, Any], task: str) -> dict[str, Any]:
    """The `monitor` of an answer for `task`, checked (`response_invalid` otherwise)."""
    row = answer.get("monitor")
    if not isinstance(row, dict) or row.get("task_id") != task:
        raise PlatformError("hub_refused", reason="response_invalid")
    return row


def monitor_line(row: Mapping[str, Any]) -> str:
    """`<task>  <state> (<reason>)  every <n>s  check v<n>  last ok <time>  open hits <n>  wakes <n>/<cap> per hour`,
    the hub's values as they are (`none`, `never` where the hub has none)."""
    state = str(row.get("state"))
    reason = row.get("reason")
    shown = f"{state} ({reason})" if isinstance(reason, str) and reason else state
    version = row.get("check_version")
    check = f"v{version}" if isinstance(version, int) else "none"
    hits = row.get("open_hits")
    count = len(hits) if isinstance(hits, list) else 0
    return (
        f"{row.get('task_id')}  {shown}  every {row.get('interval_s')}s  check {check}  last ok "
        f"{row.get('last_ok_at') or 'never'}  open hits {count}  wakes {row.get('wakes_last_hour')}/"
        f"{row.get('wakes_per_hour')} per hour"
    )


def hit_line(hit: Mapping[str, Any]) -> str:
    """`hit <digest>  <severity>  opened <time>[  acknowledged][  muted until <time>]` of one open hit (the hub sees
    only the digest, ADR-940 section 5)."""
    line = f"hit {hit.get('digest')}  {hit.get('severity')}  opened {hit.get('opened_at')}"
    if hit.get("acked") is True:
        line += "  acknowledged"
    if hit.get("muted_until"):
        line += f"  muted until {hit['muted_until']}"
    return line


def _count(value: object) -> bool:
    """A count of the hub: a non-negative integer (a boolean is none)."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def shown(count: int) -> str:
    """A figure of the hub in words: `more than 1000` once it passes the bound it is counted to (`COUNTED_MAX`)."""
    return f"more than {COUNTED_MAX}" if count > COUNTED_MAX else str(count)


def figures_line(total: int, by_state: Mapping[str, int], state: str | None = None) -> str:
    """`total <n>: running <a>, degraded <b>, stale <c>, paused <d>, off <e>`, the hub's figures (`shown`); of a list
    of one `state`, whose `total` counts that state alone, `total <state> <n>; all: running <a>, ...`."""
    states = ", ".join(f"{name} {shown(by_state[name])}" for name in STATES)
    return f"total {shown(total)}: {states}" if state is None else f"total {state} {shown(total)}; all: {states}"


def monitor_list(
    account: Account, *, state: str | None = None, before: str | None = None, limit: int | None = None
) -> dict[str, Any]:
    """The monitors the user reads, in the hub's order, with the hub's `total`, `by_state` and `truncated` (module
    docstring): a first line with the figures, one line per monitor and, when more follow, a last line that says so.
    With `before` or `limit` it is one page, with the cursor `next_before` of the next one."""
    given = (("state", state), ("before", before), ("limit", limit))
    query = urlencode({name: value for name, value in given if value is not None})
    answer = account.call("GET", f"/v1/monitors?{query}" if query else "/v1/monitors")
    rows, total, by_state, truncated = (answer.get(name) for name in ("monitors", "total", "by_state", "truncated"))
    following = answer.get("next_before")
    # the hub's figures and flag, as `githubhooks.hooks` takes a flag: another form is an answer that does not verify
    if (
        not isinstance(rows, list)
        or not _count(total)
        or not isinstance(by_state, dict)
        or set(by_state) != set(STATES)
        or not all(_count(count) for count in by_state.values())
        or not isinstance(truncated, bool)
        or not (following is None or isinstance(following, str))
    ):
        raise PlatformError("hub_refused", reason="response_invalid")
    monitors = [
        {**row, **weblinks.linked(account, row.get("org_id"), row)}
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("task_id"), str)
    ]
    lines = [figures_line(cast(int, total), by_state, state), *(monitor_line(row) for row in monitors)]
    if truncated:
        lines.append(CUT_LINE if following is None else NEXT_LINE.format(cursor=following))
    figures = {"total": total, "by_state": by_state, "truncated": truncated}
    page = {} if before is None and limit is None else {"next_before": following}
    return {"monitors": monitors, **figures, **page, "lines": lines}


def monitor_show(account: Account, task: str) -> dict[str, Any]:
    """One task's monitor: the record, its line and the lines of its open hits."""
    task = uuid_argument(task)
    try:
        answer = account.call("GET", _path(task))
    except PlatformError as error:
        raise refusal(error) from None
    row = _record(answer, task)
    hits = row.get("open_hits")
    listed = [hit for hit in hits if isinstance(hit, dict)] if isinstance(hits, list) else []
    return {
        "task_id": task,
        **weblinks.linked(account, row.get("org_id"), row),
        "monitor": row,
        "lines": [monitor_line(row), *(hit_line(hit) for hit in listed)],
    }


def monitor_change(account: Account, task: str, change: dict[str, object]) -> dict[str, Any]:
    """`PUT /v1/tasks/{task}/monitor` with `change`: the monitor afterwards and its line."""
    task = uuid_argument(task)
    try:
        answer = account.call("PUT", _path(task), change)
    except PlatformError as error:
        raise refusal(error) from None
    row = _record(answer, task)
    named = {"task_id": task, **weblinks.linked(account, row.get("org_id"), row)}
    return {**named, "monitor": row, "line": monitor_line(row)}


def set_paused(account: Account, task: str, paused: bool) -> dict[str, Any]:
    """`task pause` (`paused` true) or `task resume` (false)."""
    return {**monitor_change(account, task, {"paused": paused}), "paused": paused}


def set_interval(account: Account, created: dict[str, Any], seconds: int) -> dict[str, Any]:
    """`task create --monitor INTERVAL` after the task exists: its interval. A refusal names the task, which exists
    (`created` true), so the interval is set again with `PUT /v1/tasks/{task}/monitor`, never a second task."""
    task = str(created["task_id"])
    try:
        changed = monitor_change(account, task, {"interval_s": seconds})
    except PlatformError as error:
        failed = PlatformError(error.code, **{**error.fields, "task_id": task, "created": True})
        failed.detail = error.detail
        raise failed from None
    return {**created, "monitor": changed["monitor"], "monitor_line": changed["line"]}


# --- commands ---


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return monitor_list(account, state=args.state, before=args.before, limit=args.limit)


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return monitor_show(account, args.task)


def _pause(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_paused(account, args.task, True)


def _resume(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return set_paused(account, args.task, False)


def register(tree: Tree) -> None:
    group = tree.group("monitor", "monitors: tasks with the working mode monitor (ADR-940)")
    sub = tree.command(
        group,
        "list",
        _list,
        "the monitors of the tasks you read, one line per monitor: state, interval, check, last success, open hits",
        example="agent-platform monitor list [--state stale] [--limit 100] [--before <next_before>]",
        words="monitore überwachung wächter status liste zustand monitors watcher watch status overview",
        then="agent-platform monitor show --task <task_id>",
    )
    sub.add_argument("--state", choices=STATES, help="only the monitors in this state")
    sub.add_argument("--before", help="the next_before of the page before")
    sub.add_argument("--limit", type=int, help=f"rows of the page (1 to {PAGE_MAX}; with --before default 50)")
    sub = tree.command(
        group,
        "show",
        _show,
        "a task's monitor: state, reason, interval, last run, open hits (a read, it wakes nothing)",
        example="agent-platform monitor show --task <task_id>",
        words="monitor zustand treffer hängt warum status überwachung monitor state hits stuck why status watcher",
        then="agent-platform task pause --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    task_group = tree.group("task", "tasks")
    for name, work, summary, example, words in (
        (
            "pause",
            _pause,
            "pause a task's monitor: no run and no wake until it is resumed; open hits stay open",
            "agent-platform task pause --task <task_id>",
            "monitor pausieren anhalten stumm ruhe stoppen pause monitor mute hold stop silence",
        ),
        (
            "resume",
            _resume,
            "resume a task's paused monitor: the next run is ordered at once",
            "agent-platform task resume --task <task_id>",
            "monitor fortsetzen wieder aufnehmen weiter resume monitor continue unpause restart",
        ),
    ):
        sub = tree.command(
            task_group,
            name,
            work,
            summary,
            writes=True,
            example=example,
            words=words,
            then="agent-platform monitor show --task <task_id>",
        )
        sub.add_argument("--task", required=True)
