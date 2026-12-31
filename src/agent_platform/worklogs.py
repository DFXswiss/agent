"""Time logging and estimates in the agent tool (ADR-906 section 9; work package WM-16b): `task log-work`,
`task worklogs` and `task estimate`.

Each is a command of work management (`agent_platform.work.command`): the hub is asked once whether the feature is
on, and a hub that has it off ends the command with `work_management_off` before any request to a route of the
feature.

- `task log-work` (`POST /v1/tasks/{task}/worklogs`): logs work on a task - `--time` how long, `--started` from when
  (default now), `--user` whose work (another person's needs an admin of the organization), how the remaining estimate
  follows (default: lowered by the time; `--remaining` sets it, `--leave` leaves it), `--replaces` the log this one
  corrects (the hub voids that one in the same step). `--note` is sealed on this computer for the task's workgroup as
  the event `task.worklog` (`ref` the log's ID); the hub never sees it.
- `task worklogs` (`GET /v1/tasks/{task}/worklogs`): the logs of a task, live and voided, newest first, page by page
  (`--limit`, `--before` with the `next_before` of the page before), each with its note opened on this computer (null
  without one, `note_locked` when this computer cannot open it), and the task's time; `--void WORKLOG` instead voids a
  log (`POST …/void`), with `--remaining` setting the remaining estimate in the same step.
- `task estimate` (`GET /v1/tasks/{task}`, `PUT /v1/tasks/{task}/fields`): the task's time and the hub's sums over its
  children (`time_children`, `time_total`); `--original` and `--remaining` set an estimate first (`none` clears it).

**Units are presentation** (ADR-906 section 9): the hub holds seconds, and the tool reads and writes `2w 3d 4h 30m`
with a day of 8 hours and a week of 5 days (`DAY`, `WEEK`); a bare number is minutes. Every time the tool answers is
the hub's number of seconds beside its text (`{seconds, text}`); the tool computes no figure of its own.

The bounds are the hub's (`agent_hub.worklogs.store`; a test compares them): a log is `LOG_MIN` to `LOG_MAX` seconds,
an estimate 0 to `ESTIMATE_MAX`, a note 1 to `NOTE_MAX` characters. The refusals of the hub keep their code; three get
a reason whose next step says what to do: the bound of a task's live logs (`worklog_limit`), a log voided or replaced
already (`worklog_voided`) and another person's work without the admin's right (`worklog_not_yours`).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform import refusals, weblinks, work
from agent_platform.account import Account, unverified
from agent_platform.agentnames import handle
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid, posted
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_all, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import scope_events
from agent_platform.taskkeys import Keys
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

ESTIMATE_MAX = 999_999_999
"""The largest estimate in seconds (`agent_hub.worklogs.store.ESTIMATE_MAX`)."""
LOG_MIN, LOG_MAX = 60, 604_800
"""The shortest and the longest log in seconds (`agent_hub.worklogs.store.LOG_MIN`, `LOG_MAX`)."""
NOTE_MAX = 500
"""The longest note (`body_task_worklog` of `contracts/events/objects.json`)."""
NOTE_KIND = "task.worklog"
MINUTE, HOUR = 60, 3600
DAY, WEEK = 8 * HOUR, 5 * 8 * HOUR
"""A day of work is 8 hours and a week 5 days (the defaults of Jira, ADR-906 section 9)."""
UNITS = {"w": WEEK, "d": DAY, "h": HOUR, "m": MINUTE}
DURATION_RE = re.compile(r"\s*(?:([0-9]{1,9})\s*([wdhm])\s*)+")
"""A duration of work in units, ASCII digits only (`\\d` would take the digits of every script); at most nine digits
per part, so no part is larger than the bounds can hold."""
PART_RE = re.compile(r"([0-9]{1,9})\s*([wdhm])")
MINUTES_RE = re.compile(r"[0-9]{1,9}")
NONE = "none"
TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
LOG_FIELDS = (
    "worklog_id",
    "user_id",
    "started_at",
    "seconds",
    "created_at",
    "created_by",
    "voided_at",
    "voided_by",
    "replaces_id",
)


def seconds_of(text: str, *, low: int, high: int) -> int:
    """The seconds of a duration text (module docstring): `invalid_argument` with `duration_invalid` for a text out of
    form and `duration_out_of_range` for one below `low` or above `high`."""
    written = text.strip().lower()
    if MINUTES_RE.fullmatch(written):
        found = int(written) * MINUTE
    elif DURATION_RE.fullmatch(written):
        found = sum(int(amount) * UNITS[unit] for amount, unit in PART_RE.findall(written))
    else:
        raise invalid("duration_invalid")
    if not low <= found <= high:
        raise invalid("duration_out_of_range")
    return found


def text_of(seconds: int) -> str:
    """`2w 3d 4h 30m` of a number of seconds (a rest below a minute is left out; `0m` for nothing)."""
    parts = []
    rest = seconds
    for unit, size in UNITS.items():
        amount, rest = divmod(rest, size)
        if amount:
            parts.append(f"{amount}{unit}")
    return " ".join(parts) or "0m"


def shown(seconds: object) -> dict[str, Any] | None:
    """A number of seconds of the hub as the tool answers it: `{seconds, text}`, null for none."""
    if seconds is None:
        return None
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds < 0:
        raise unverified("response_invalid")
    return {"seconds": seconds, "text": text_of(seconds)}


def _time(found: object) -> dict[str, Any]:
    """`time {original, remaining, spent}` of the hub as the tool answers it."""
    if not isinstance(found, dict) or set(found) != {"original", "remaining", "spent"} or found["spent"] is None:
        raise unverified("response_invalid")
    return {name: shown(found[name]) for name in ("original", "remaining", "spent")}


def _estimate(text: str | None) -> int | None:
    """An estimate option: `none` clears it, else a duration from 0 to `ESTIMATE_MAX`."""
    if text is None or text.strip().lower() == NONE:
        return None
    return seconds_of(text, low=0, high=ESTIMATE_MAX)


def _refused(error: PlatformError) -> PlatformError:
    """The hub's refusals with a reason of their own (module docstring); any other as it came."""
    code, detail = error.fields.get("hub_error"), error.detail
    quota = detail.get("quota")
    if code == "quota_exceeded" and isinstance(quota, dict) and quota.get("scope") == "task":
        return PlatformError("hub_refused", hub_error=code, status=413, reason="worklog_limit")
    if code == "conflict" and detail.get("reason") == "voided":
        return PlatformError("hub_refused", hub_error=code, status=409, reason="worklog_voided")
    if code == "forbidden":
        return PlatformError("hub_refused", hub_error=code, status=403, reason="worklog_not_yours")
    return error


def _task(account: Account, task: str) -> dict[str, Any]:
    """The task row and reader of `GET /v1/tasks/{task}`."""
    answer = account.call("GET", f"/v1/tasks/{segment(uuid_argument(task))}")
    row = answer.get("task")
    if not isinstance(row, dict) or not isinstance(row.get("wg_id"), str) or not isinstance(row.get("org_id"), str):
        raise unverified("response_invalid")
    return answer


def _named(keys: Keys, row: dict[str, Any]) -> dict[str, Any]:
    """How every task object of these commands names its task: its ID with its link (`agent_platform.weblinks`), its
    number with the handle `#<number>` and its key beside it (`agent_platform.taskkeys.Keys`)."""
    number = row.get("number")
    return {
        "task_id": row.get("task_id"),
        **weblinks.linked(keys.account, row.get("org_id"), row),
        "number": number if handle(number) is not None else None,
        "handle": handle(number),
        **keys.of(row.get("org_id"), row),
    }


def _log(found: object) -> dict[str, Any]:
    """A work log of the hub in its form, with its length as `{seconds, text}`."""
    if not isinstance(found, dict) or set(found) != set(LOG_FIELDS):
        raise unverified("response_invalid")
    seconds = found["seconds"]
    if not isinstance(seconds, int) or isinstance(seconds, bool) or not LOG_MIN <= seconds <= LOG_MAX:
        raise unverified("response_invalid")
    return {**found, "time": shown(seconds)}


def log_work(
    account: Account,
    task: str,
    duration: str,
    *,
    started: str | None = None,
    user: str | None = None,
    remaining: str | None = None,
    leave: bool = False,
    replaces: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """`task log-work` (module docstring)."""
    seconds = seconds_of(duration, low=LOG_MIN, high=LOG_MAX)
    if remaining is not None and leave:
        raise invalid("adjust_twice")
    if note is not None and not 0 < len(note) <= NOTE_MAX:
        raise invalid("note_length")
    if started is not None and not TIME_RE.fullmatch(started):
        raise invalid("started_invalid")
    worklog = uuid7()
    body: dict[str, Any] = {
        "worklog_id": worklog,
        "started_at": started or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "seconds": seconds,
    }
    if user is not None:
        body["user_id"] = uuid_argument(user)
    if remaining is not None:
        body.update({"adjust": "set", "remaining_seconds": seconds_of(remaining, low=0, high=ESTIMATE_MAX)})
    elif leave:
        body["adjust"] = "leave"
    if replaces is not None:
        body["replaces_id"] = uuid_argument(replaces)
    row = _task(account, task)["task"]
    try:
        answer = account.call("POST", f"/v1/tasks/{segment(task)}/worklogs", body)
    except PlatformError as error:
        raise _refused(error) from None
    stored = _log(answer.get("worklog"))
    if stored["worklog_id"] != worklog:
        raise unverified("response_invalid")
    if note is not None:
        wg, org = row["wg_id"], row["org_id"]
        try:
            posted(account, seal(account, org, (WG, wg), NOTE_KIND, {"note": note}, wg=wg, task=task, ref=worklog))
        except PlatformError as error:  # the time is logged and stands: only its note is missing
            refusals.refuse("note", error, task_id=task, worklog_id=worklog)
            note = None
    return {
        "task": _named(Keys(account), row),
        "worklog": {**stored, "note": note},
        "time": _time(answer.get("time")),
    }


def _notes(account: Account, org: str, wg: str, task: str) -> dict[str, dict[str, Any]]:
    """The newest readable or locked note per log of the task (`task.worklog`, `ref` the log's ID)."""
    events, _left_out = open_all(account, org, (WG, wg), scope_events(account, wg, {"kinds": NOTE_KIND, "task": task}))
    found: dict[str, dict[str, Any]] = {}
    for event in sorted(events, key=lambda item: item["seq"]):
        body = event.get("body")
        if event.get("locked"):
            found[event["ref"]] = {"note": None, "note_locked": True}
        elif isinstance(body, dict) and isinstance(body.get("note"), str):
            found[event["ref"]] = {"note": body["note"], "note_locked": False}
    return found


def worklogs(account: Account, task: str, *, limit: int | None = None, before: str | None = None) -> dict[str, Any]:
    """`task worklogs`: one page of the task's logs with their notes and the task's time."""
    row = _task(account, task)["task"]
    query = urlencode({name: value for name, value in (("limit", limit), ("before", before)) if value is not None})
    path = f"/v1/tasks/{segment(task)}/worklogs"
    answer = account.call("GET", f"{path}?{query}" if query else path)
    listed, following = answer.get("worklogs"), answer.get("next_before")
    if not isinstance(listed, list) or not (following is None or isinstance(following, str)):
        raise unverified("response_invalid")
    notes = _notes(account, row["org_id"], row["wg_id"], task) if listed else {}
    rows = [_log(item) for item in listed]
    return {
        "task": _named(Keys(account), row),
        "worklogs": [{**item, **notes.get(item["worklog_id"], {"note": None, "note_locked": False})} for item in rows],
        "next_before": following,
        "time": _time(answer.get("time")),
    }


def void(account: Account, task: str, worklog: str, *, remaining: str | None = None) -> dict[str, Any]:
    """`task worklogs --void`: the log is voided, its row stays."""
    body = {} if remaining is None else {"remaining_seconds": seconds_of(remaining, low=0, high=ESTIMATE_MAX)}
    row = _task(account, task)["task"]
    path = f"/v1/tasks/{segment(task)}/worklogs/{segment(uuid_argument(worklog))}/void"
    try:
        answer = account.call("POST", path, body)
    except PlatformError as error:
        raise _refused(error) from None
    stored = _log(answer.get("worklog"))
    if stored["worklog_id"] != worklog or stored["voided_at"] is None:
        raise unverified("response_invalid")
    return {"task": _named(Keys(account), row), "worklog": stored, "time": _time(answer.get("time"))}


def _sums(reader: object, name: str) -> dict[str, Any]:
    found = reader.get(name) if isinstance(reader, dict) else None
    if not isinstance(found, dict) or set(found) != {"original", "remaining", "spent"} or found["spent"] is None:
        raise unverified("response_invalid")
    return {key: shown(found[key]) for key in ("original", "remaining", "spent")}


def estimate(
    account: Account, task: str, *, original: str | None = None, remaining: str | None = None
) -> dict[str, Any]:
    """`task estimate` (module docstring)."""
    body: dict[str, Any] = {}
    if original is not None:
        body["estimate_seconds"] = _estimate(original)
    if remaining is not None:
        body["remaining_seconds"] = _estimate(remaining)
    if body:
        account.call("PUT", f"/v1/tasks/{segment(uuid_argument(task))}/fields", body)
    answer = _task(account, task)
    row = answer["task"]
    return {
        "task": _named(Keys(account), row),
        "time": _time(row.get("time")),
        "time_children": _sums(answer.get("reader"), "time_children"),
        "time_total": _sums(answer.get("reader"), "time_total"),
    }


# --- commands ---


def _log_work(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return log_work(
        account,
        args.task,
        args.time,
        started=args.started,
        user=args.user,
        remaining=args.remaining,
        leave=args.leave,
        replaces=args.replaces,
        note=args.note,
    )


def _worklogs(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.void is not None:
        return void(account, args.task, args.void, remaining=args.remaining)
    if args.remaining is not None:
        raise invalid("remaining_without_void")
    return worklogs(account, args.task, limit=args.limit, before=args.before)


def _estimate_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return estimate(account, args.task, original=args.original, remaining=args.remaining)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "log-work",
        work.command(_log_work),
        "log work on a task: how long, from when; the remaining estimate follows",
        writes=True,
        example='agent-platform task log-work --task <task_id> --time "1h 30m" --note "reproduced the failure"',
        words="zeit erfassen arbeit buchen stunden aufwand log work time tracking worklog hours spent",
        then="agent-platform task worklogs --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument(
        "--time", required=True, help="how long: 2w 3d 4h 30m (a day is 8h, a week 5d); a number is minutes"
    )
    sub.add_argument("--started", help="from when, YYYY-MM-DDTHH:MM:SS.mmmZ (default now)")
    sub.add_argument("--user", help="whose work (default yours; another person's needs an admin)")
    sub.add_argument("--remaining", help="set the remaining estimate to this (default: lowered by --time)")
    sub.add_argument("--leave", action="store_true", help="leave the remaining estimate as it is")
    sub.add_argument(
        "--replaces",
        metavar="WORKLOG",
        help="this log corrects that one, which is voided; it stays that log's person's work unless --user names one",
    )
    sub.add_argument("--note", help="a note, sealed on this computer (at most 500 characters)")
    sub = tree.command(
        group,
        "worklogs",
        work.command(_worklogs),
        "the work logs of a task with their notes, or with --void the void of one",
        writes=True,
        example="agent-platform task worklogs --task <task_id> [--void <worklog_id>]",
        words="zeitbuchungen arbeitsprotokoll erfasste zeit stornieren worklogs time logged void remove",
        then="agent-platform task estimate --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--limit", type=int, help="rows of the page (1 to 200, default 50)")
    sub.add_argument("--before", help="the next_before of the page before")
    sub.add_argument("--void", metavar="WORKLOG", help="void this log; its row stays (writes)")
    sub.add_argument("--remaining", help="with --void: set the remaining estimate to this")
    sub = tree.command(
        group,
        "estimate",
        work.command(_estimate_command),
        "the time of a task and of its children; --original and --remaining set an estimate",
        writes=True,
        example='agent-platform task estimate --task <task_id> --original 2d --remaining "1d 4h"',
        words="schätzung aufwand restaufwand verbleibend estimate original remaining time spent sum children",
        then="agent-platform task log-work --task <task_id> --time 1h",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--original", help="the original estimate: 2w 3d 4h 30m, or none")
    sub.add_argument("--remaining", help="the remaining estimate: 2w 3d 4h 30m, or none")
