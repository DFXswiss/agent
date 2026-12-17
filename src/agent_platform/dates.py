"""Start and due dates and the timeline in the agent tool (ADR-906 section 5; work package WM-09): `task dates` and
`timeline show`.

Each is a command of work management (`agent_platform.work.command`): the hub is asked once whether the feature is
on, and a hub that has it off ends the command with `work_management_off` before any request to a route of the
feature.

- `task dates` (`GET /v1/tasks/{task}`, `PUT /v1/tasks/{task}/fields`): the start and the due date of a task and
  whether it is overdue on the reader's day; `--start` and `--due` set a date first (`YYYY-MM-DD`, or `none` to clear
  it). The hub refuses a start after the due date (`dates_order`).
- `timeline show` (`GET /v1/orgs/{org}/topics/{topic}/timeline`): the epics of a topic by rank, or with `--epic` the
  children of one, each with its span, the progress of its children and whether it is overdue; the `blocks` links
  between two rows of the same page and whether each is late (the hub answers a link only with the page that holds
  both its ends, so a link between rows of two pages is in neither, also with `--all`, which joins the links of each
  page); the three figures of the summary; page by page (`--cursor` with the `next_cursor` of the page before,
  `--limit`), or every page with `--all`. `--from` and `--to` name the window, at most `WINDOW_MAX` days.

**The reader's day.** Whether a task is overdue is a state of the hub for the reader's day (ADR-906 section 12,
invariant 15): both commands name a time zone - `--tz`, else this machine's (`agent_platform.querydays.machine_zone`) -
and answer it as `tz`. A name the hub does not list is `tz_invalid` with its next step (`agent_platform.tasksearch`).
The tool computes no day of its own.

The bounds are the hub's (`agent_hub.tasks.days.DAY_MIN`, `DAY_MAX`; `agent_hub.dates.timeline.WINDOW_MAX`,
`PAGE_MAX`; a test compares them).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from agent_platform import querydays, work
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.taskkeys import Keys
from agent_platform.tasksearch import zone_name
from agent_platform.worklogs import _named

WINDOW_MAX = 731
"""The most days of a window (`agent_hub.dates.timeline.WINDOW_MAX`)."""
PAGE_MAX = 100
"""The most rows of a page (`agent_hub.dates.timeline.PAGE_MAX`)."""
ALL_PAGES = 50
"""The most pages `--all` reads: 10,000 rows at most, never an unbounded read."""
NONE = "none"


def day_option(text: str | None, name: str) -> str | None:
    """A date option: `none` (to clear the date), else a calendar day `YYYY-MM-DD` of the days the hub takes
    (`agent_platform.querydays.parse_day`, between `DAY_MIN` and `DAY_MAX`; `invalid_argument` with the option's
    reason otherwise). Absent: None (the caller sends nothing)."""
    if text is None:
        return None
    if text.strip().lower() == NONE:
        return NONE
    found = querydays.parse_day(text.strip())
    if found is None:
        raise invalid(f"{name}_invalid")
    return found.isoformat()


def _refused(error: PlatformError) -> PlatformError:
    """The hub's refusals as they came, with a reason for a zone the hub does not list (`tz_invalid`) and for a start
    after the due date (`dates_order`: the hub refuses both dates of the request at once)."""
    pointers = error.detail.get("pointers")
    if error.fields.get("hub_error") != "request_invalid" or not isinstance(pointers, list):
        return error
    if pointers == ["/tz"]:
        return PlatformError("hub_refused", hub_error="request_invalid", status=400, reason="tz_invalid")
    if pointers and set(pointers) <= {"/start_date", "/due_date"}:
        return PlatformError("hub_refused", hub_error="request_invalid", status=400, reason="dates_order")
    return error


def _overdue(reader: object) -> bool:
    found = reader.get("overdue") if isinstance(reader, dict) else None
    if not isinstance(found, bool):
        raise unverified("response_invalid")
    return found


def _day(row: dict[str, Any], name: str) -> str | None:
    found = row.get(name)
    if found is not None and (not isinstance(found, str) or querydays.parse_day(found) is None):
        raise unverified("response_invalid")
    return found


def task_dates(
    account: Account, task: str, *, start: str | None = None, due: str | None = None, tz: str | None = None
) -> dict[str, Any]:
    """`task dates` (module docstring)."""
    zone = zone_name(tz)
    body: dict[str, Any] = {}
    for name, value in (("start_date", day_option(start, "start")), ("due_date", day_option(due, "due"))):
        if value is not None:
            body[name] = None if value == NONE else value
    path = f"/v1/tasks/{segment(uuid_argument(task))}"
    try:
        if body:
            account.call("PUT", f"{path}/fields", body)
        answer = account.call("GET", f"{path}?{urlencode({'tz': zone})}")
    except PlatformError as error:
        raise _refused(error) from None
    row = answer.get("task")
    if not isinstance(row, dict) or not isinstance(row.get("org_id"), str):
        raise unverified("response_invalid")
    return {
        "task": _named(Keys(account), row),
        "start_date": _day(row, "start_date"),
        "due_date": _day(row, "due_date"),
        "overdue": _overdue(answer.get("reader")),
        "tz": zone,
    }


def _page(account: Account, org: str, topic: str, query: dict[str, str]) -> dict[str, Any]:
    target = f"/v1/orgs/{segment(uuid_argument(org))}/topics/{segment(uuid_argument(topic))}/timeline"
    try:
        answer = account.call("GET", f"{target}?{urlencode(query)}")
    except PlatformError as error:
        raise _refused(error) from None
    rows, readers = answer.get("rows"), answer.get("readers")
    if not isinstance(rows, list) or not isinstance(readers, list) or len(rows) != len(readers):
        raise unverified("response_invalid")
    return answer


def _row(keys: Keys, row: object, reader: object) -> dict[str, Any]:
    """One row as the tool answers it: the task named as every task object of the tool, its span, the progress of
    its children and whether it is overdue (all of them the hub's)."""
    if not isinstance(row, dict) or not isinstance(row.get("task"), dict) or not isinstance(reader, dict):
        raise unverified("response_invalid")
    task = row["task"]
    if reader.get("task_id") != task.get("task_id"):
        raise unverified("response_invalid")
    return {
        "task": _named(keys, task),
        "start_date": _day(task, "start_date"),
        "due_date": _day(task, "due_date"),
        "span": row.get("span"),
        "children": reader.get("children"),
        "overdue": _overdue(reader),
    }


def timeline(
    account: Account,
    org: str,
    topic: str,
    *,
    epic: str | None = None,
    first: str | None = None,
    last: str | None = None,
    tz: str | None = None,
    cursor: str | None = None,
    limit: int | None = None,
    every: bool = False,
) -> dict[str, Any]:
    """`timeline show` (module docstring)."""
    zone = zone_name(tz)
    query: dict[str, str] = {"tz": zone}
    if (first is None) != (last is None):
        raise invalid("window_invalid")
    for name, value in (("from", first), ("to", last)):
        found = None if value is None else querydays.parse_day(value.strip())
        if value is not None and found is None:
            raise invalid(f"{name}_invalid")
        if found is not None:
            query[name] = found.isoformat()
    if epic is not None:
        query["parent"] = uuid_argument(epic)
    if limit is not None:
        if not 1 <= limit <= PAGE_MAX:
            raise invalid("limit_invalid")
        query["limit"] = str(limit)
    if cursor is not None:
        query["cursor"] = cursor
    keys = Keys(account)
    answer = _page(account, org, topic, query)
    rows = [_row(keys, row, reader) for row, reader in zip(answer["rows"], answer["readers"], strict=True)]
    links = list(answer.get("links") or [])
    pages = 1
    while every and answer.get("next_cursor") and pages < ALL_PAGES:
        answer = _page(account, org, topic, {**query, "cursor": str(answer["next_cursor"])})
        rows += [_row(keys, row, reader) for row, reader in zip(answer["rows"], answer["readers"], strict=True)]
        links += list(answer.get("links") or [])
        pages += 1
    return {
        "rows": rows,
        "links": links,
        "summary": answer.get("summary"),
        "window": answer.get("window"),
        "total": answer.get("total"),
        "next_cursor": answer.get("next_cursor"),
        "tz": zone,
    }


# --- commands ---


def _dates_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_dates(account, args.task, start=args.start, due=args.due, tz=args.tz)


def _timeline_command(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return timeline(
        account,
        args.org,
        args.topic,
        epic=args.epic,
        first=args.start,
        last=args.end,
        tz=args.tz,
        cursor=args.cursor,
        limit=args.limit,
        every=args.all,
    )


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "dates",
        work.command(_dates_command),
        "the start and due date of a task and whether it is overdue; --start and --due set a date",
        writes=True,
        example="agent-platform task dates --task <task_id> --start 2026-12-01 --due 2026-12-24",
        words="termin fälligkeit faellig startdatum enddatum überfällig due date start date deadline overdue",
        then="agent-platform timeline show --org <org_id> --topic <topic_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--start", help="the start date YYYY-MM-DD, or none to clear it")
    sub.add_argument("--due", help="the due date YYYY-MM-DD, or none to clear it")
    sub.add_argument("--tz", help="the time zone of the day overdue is judged for (default: this machine's)")
    group = tree.group("timeline", "the timeline of a topic: epics and their children with their dates")
    sub = tree.command(
        group,
        "show",
        work.command(_timeline_command),
        "the epics of a topic (or the children of one) with spans, the late links within a page and the summary",
        example="agent-platform timeline show --org <org_id> --topic <topic_id> [--epic <task_id>]",
        words="zeitleiste roadmap zeitplan gantt epics abhängigkeiten timeline roadmap schedule dependencies late",
        then="agent-platform task dates --task <task_id> --due <YYYY-MM-DD>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True)
    sub.add_argument("--epic", help="the children of this epic instead of the epics")
    sub.add_argument("--from", dest="start", help="the first day of the window YYYY-MM-DD (with --to)")
    sub.add_argument("--to", dest="end", help="the last day of the window YYYY-MM-DD (with --from; at most 731 days)")
    sub.add_argument("--tz", help="the time zone of the reader's day (default: this machine's)")
    sub.add_argument("--cursor", help="the next_cursor of the page before")
    sub.add_argument("--limit", type=int, help="rows of the page (1 to 100, default 50)")
    sub.add_argument(
        "--all",
        action="store_true",
        help="read every page (at most 50 pages); the links are those within each page, none between two pages",
    )
