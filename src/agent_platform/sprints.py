"""Sprints, the backlog and story points in the agent tool (ADR-906 section 4; work package WM-07): `sprint list`,
`sprint show`, `sprint save`, `sprint start`, `sprint complete`, `sprint archive`, `sprint unarchive`, `board backlog`
and `task plan`.

Every command belongs to work management and asks the hub's switch first (`agent_platform.work`). The hub holds IDs,
codes, numbers and days; the name and the goal of a sprint are the sealed `sprint.profile` of the organization, which
this tool seals and opens on its computer.

- **`sprint list`** answers the sprints of a board, newest number first, with their names (`names_locked`: the newest
  profile cannot be opened here), `--state` one state, `--archived` the archived ones as well.
- **`sprint show`** one sprint with its name, goal and health: the estimate in the board's unit and the number of tasks
  per category, and its days on this machine's day (`agent_platform.querydays.machine_zone`).
- **`sprint save`** creates a planned sprint of a Scrum board (`--board`) or changes one (`--sprint`): `--name`,
  `--goal` (sealed), `--start` and `--end` (UTC days, `YYYY-MM-DD`; `none` clears both).
- **`sprint start`** starts a planned sprint with its days, **`sprint complete`** completes the active one - the open
  tasks you may write go to `--to` (a planned sprint of the board) or the backlog, every other open task to the
  backlog; the answer counts the tasks you read -, **`sprint archive`** and **`sprint unarchive`** a planned sprint.
- **`board backlog`** answers the backlog of a board: its sprints with their first tasks, count and estimate, then the
  tasks in no sprint; `--sprint` or `--rest` every task of one part, page by page.
- **`task plan`** puts a task into a sprint (`--sprint`) or back into the backlog (`--backlog`) and sets its story
  points (`--points`, 0 to `POINTS_MAX`, `none` to clear); a task is named by its ID or key. A sub-task follows its
  parent: plan the parent.

Every object answered for a task carries its handle `#<number>` and its key (`taskkeys.Keys`). The hub's refusals of
these routes keep their form (`hub_refused` with `hub_error`), and a refusal with a reason of its own names it in
`reason` (`sprint_active`, `board_not_scrum`, `sprint_state`, `sprint_closed`, `sprint_archived`, `sprint_full`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date
from typing import Any
from urllib.parse import urlencode

from agent_platform import boards, querydays, taskkeys, work
from agent_platform.account import Account, unverified
from agent_platform.commands import Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import scope_events
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG

KIND = "sprint.profile"
POINTS_MAX = 999
"""The largest story points of a task (`agent_hub.workplan.store.POINTS_MAX`; a test compares them)."""
STATES = ("planned", "active", "closed")
NAME_RE = re.compile("[^\r\n]{1,60}")
GOAL_MAX = 1000
NONE = "none"
PAGES_MAX = 50
REASONS = {
    "sprint_active": "sprint_active",
    "board_not_scrum": "board_not_scrum",
    "state": "sprint_state",
    "closed": "sprint_closed",
    "archived": "sprint_archived",
}
"""`detail.reason` of the hub's `409 conflict` -> `reason` of the tool's refusal."""


def invalid(reason: str, **fields: Any) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason, **fields)


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise unverified("response_invalid")
    return value


def _path(org: str, *parts: str) -> str:
    return "/".join((f"/v1/orgs/{segment(uuid_argument(org))}", *parts))


def refused(error: PlatformError) -> PlatformError:
    """The hub's refusals with a reason of their own (module docstring); any other as it came."""
    code, detail = error.fields.get("hub_error"), error.detail
    quota = detail.get("quota")
    if code == "quota_exceeded" and isinstance(quota, dict) and quota.get("scope") == "sprint":
        return PlatformError("hub_refused", hub_error=code, status=413, reason="sprint_full")
    reason = detail.get("reason")
    if code == "conflict" and isinstance(reason, str) and reason in REASONS:
        return PlatformError("hub_refused", hub_error=code, status=409, reason=REASONS[reason])
    return error


def _call(account: Account, method: str, path: str, body: Any = None) -> dict[str, Any]:
    try:
        return _object(account.call(method, path) if body is None else account.call(method, path, body))
    except PlatformError as error:
        raise refused(error) from None


# --- the sealed profiles ---


def _is_profile(body: object) -> bool:
    if not isinstance(body, dict) or not set(body) <= {"name", "goal"}:
        return False
    name, goal = body.get("name"), body.get("goal", "x")
    return (
        isinstance(name, str)
        and NAME_RE.fullmatch(name) is not None
        and isinstance(goal, str)
        and 1 <= len(goal) <= GOAL_MAX
    )


def profiles(account: Account, org: str) -> dict[str, dict[str, Any] | None]:
    """Sprint ID -> the body of its newest `sprint.profile`; None: that event cannot be opened here, or its body does
    not fit the contract."""
    ring = account.keys(org)
    found: dict[str, dict[str, Any] | None] = {}
    for item in scope_events(account, org, {"kinds": KIND}):
        opened = open_item(account, org, (ORG, org), item, ring=ring)
        if opened is None:
            continue
        body = opened.get("body")
        found[str(opened["ref"])] = body if opened.get("locked") is not True and _is_profile(body) else None
    return found


def named(sprint: Mapping[str, Any], found: Mapping[str, dict[str, Any] | None]) -> dict[str, Any]:
    ref = str(sprint.get("sprint_id"))
    body = found.get(ref)
    return {
        **sprint,
        "name": None if body is None else body.get("name"),
        "goal": None if body is None else body.get("goal"),
        "names_locked": ref in found and body is None,
    }


# --- sprints ---


def sprint_list(
    account: Account, org: str, board: str, *, state: str | None = None, archived: bool = False
) -> dict[str, Any]:
    """`sprint list` (module docstring): every sprint the filters select, newest number first."""
    params: dict[str, str] = {"limit": "200"}
    if state is not None:
        params["state"] = state
    if archived:
        params["archived"] = "true"
    found: list[Any] = []
    total = None
    for _ in range(PAGES_MAX):
        page = _call(
            account, "GET", _path(org, "boards", segment(uuid_argument(board)), "sprints") + "?" + urlencode(params)
        )
        found += [_object(item) for item in page.get("sprints") or []]
        total = page.get("total")
        before = page.get("next_before")
        if not isinstance(before, int):
            break
        params["before"] = str(before)
    names = profiles(account, org)
    return {"org_id": org, "board_id": board, "sprints": [named(item, names) for item in found], "total": total}


def sprint_show(account: Account, org: str, sprint: str) -> dict[str, Any]:
    """`sprint show` (module docstring)."""
    ref = segment(uuid_argument(sprint))
    found = _object(_call(account, "GET", _path(org, "sprints", ref)).get("sprint"))
    zone = querydays.machine_zone()
    health = _call(account, "GET", _path(org, "sprints", ref, "health") + "?" + urlencode({"tz": zone}))
    return {"org_id": org, "sprint": named(found, profiles(account, org)), "health": health.get("health"), "tz": zone}


def _day(text: str | None, option: str) -> str | None:
    """A day option: `YYYY-MM-DD` in the years 1900 to 2999."""
    if text is None:
        return None
    try:
        day = date.fromisoformat(text)
        if len(text) != 10 or not 1900 <= day.year <= 2999:
            raise ValueError("out of range")
    except ValueError:
        raise invalid("day_invalid", option=option) from None
    return text


def _profile(account: Account, org: str, sprint: str, name: str | None, goal: str | None) -> None:
    """Seal the sprint's name and goal; a goal alone keeps the stored name."""
    if name is None and goal is None:
        return
    if name is None:
        stored = profiles(account, org).get(sprint)
        if stored is None:
            raise invalid("sprint_name_required")
        name = str(stored["name"])
    if NAME_RE.fullmatch(name) is None:
        raise invalid("sprint_name")
    body: dict[str, Any] = {"name": name}
    if goal is not None:
        if not 1 <= len(goal) <= GOAL_MAX:
            raise invalid("sprint_goal")
        body["goal"] = goal
    post_event(account, seal(account, org, (ORG, org), KIND, body, ref=sprint))


def sprint_save(
    account: Account,
    org: str,
    *,
    sprint: str | None = None,
    board: str | None = None,
    name: str | None = None,
    goal: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, Any]:
    """`sprint save` (module docstring): a new sprint needs `--board` and a name; `--start none` clears the days."""
    if sprint is None and (board is None or name is None):
        raise invalid("sprint_needs_board_and_name")
    ref = uuid_argument(sprint) if sprint is not None else uuid7()
    body: dict[str, Any] = {}
    if board is not None:
        body["board_id"] = uuid_argument(board)
    if start == NONE:
        body["start_date"] = body["end_date"] = None
    elif start is not None or end is not None:
        body["start_date"], body["end_date"] = _day(start, "--start"), _day(end, "--end")
    elif sprint is not None:
        # the hub's sprint is written whole: a change that names no days keeps the stored ones
        stored = _object(_call(account, "GET", _path(org, "sprints", segment(ref))).get("sprint"))
        body["start_date"], body["end_date"] = stored.get("start_date"), stored.get("end_date")
    found = _object(_call(account, "PUT", _path(org, "sprints", segment(ref)), body).get("sprint"))
    _profile(account, org, ref, name, goal)
    return {"org_id": org, "sprint": named(found, profiles(account, org))}


def sprint_start(account: Account, org: str, sprint: str, *, start: str, end: str) -> dict[str, Any]:
    body = {"start_date": _day(start, "--start"), "end_date": _day(end, "--end")}
    found = _call(account, "POST", _path(org, "sprints", segment(uuid_argument(sprint)), "start"), body)
    return {"org_id": org, "sprint": named(_object(found.get("sprint")), profiles(account, org))}


def sprint_complete(account: Account, org: str, sprint: str, *, to: str | None = None) -> dict[str, Any]:
    body = {} if to is None else {"to_sprint_id": uuid_argument(to)}
    found = _call(account, "POST", _path(org, "sprints", segment(uuid_argument(sprint)), "complete"), body)
    return {
        "org_id": org,
        "sprint": named(_object(found.get("sprint")), profiles(account, org)),
        "moved": found.get("moved"),
        "to_backlog": found.get("to_backlog"),
    }


def sprint_archive(account: Account, org: str, sprint: str, archived: bool = True) -> dict[str, Any]:
    verb = "archive" if archived else "unarchive"
    found = _call(account, "POST", _path(org, "sprints", segment(uuid_argument(sprint)), verb), {})
    return {
        "org_id": org,
        "sprint": named(_object(found.get("sprint")), profiles(account, org)),
        "to_backlog": found.get("to_backlog"),
    }


# --- the backlog ---


def board_backlog(
    account: Account, org: str, board: str, *, sprint: str | None = None, rest: bool = False
) -> dict[str, Any]:
    """`board backlog` (module docstring)."""
    ref = segment(boards.board_ref(board))
    keys = taskkeys.Keys(account)
    if sprint is not None or rest:
        params = {} if sprint is None else {"sprint": uuid_argument(sprint)}
        found: list[Any] = []
        cursor: str | None = None
        page: dict[str, Any] = {}
        for _ in range(PAGES_MAX):
            query = {**params, "limit": "200", **({"cursor": cursor} if cursor else {})}
            page = _call(account, "GET", _path(org, "boards", ref, "backlog", "tasks") + "?" + urlencode(query))
            found += list(page.get("tasks") or [])
            cursor = page.get("next_cursor")
            if not isinstance(cursor, str):
                break
        return {
            "org_id": org,
            "board_id": board,
            "sprint_id": sprint,
            "tasks": boards.cards(keys, org, found),
            "total": page.get("total"),
            "estimate": page.get("estimate"),
        }
    answer = _call(account, "GET", _path(org, "boards", ref, "backlog"))
    names = profiles(account, org)
    sections = [
        {
            "sprint": named(_object(section.get("sprint")), names),
            "count": section.get("count"),
            "estimate": section.get("estimate"),
            "tasks": boards.cards(keys, org, section.get("tasks") or []),
        }
        for section in answer.get("sprints") or []
        if isinstance(section, dict)
    ]
    rest_part = _object(answer.get("backlog"))
    board_found = _object(answer.get("board"))
    return {
        "org_id": org,
        "board_id": board,
        "estimate_unit": board_found.get("estimate_unit"),
        "sprints": sections,
        "backlog": {
            "count": rest_part.get("count"),
            "estimate": rest_part.get("estimate"),
            "tasks": boards.cards(keys, org, rest_part.get("tasks") or []),
        },
        "sprints_planned": answer.get("sprints_planned"),
    }


# --- planning a task ---


def _points(text: str | None) -> int | str | None:
    """`--points`: a whole number from 0 to `POINTS_MAX`, `none` to clear; absent: not named."""
    if text is None:
        return "absent"
    if text.strip().lower() == NONE:
        return None
    if not (text.isascii() and text.isdigit()) or not 0 <= int(text) <= POINTS_MAX:
        raise invalid("points_out_of_range", maximum=POINTS_MAX)
    return int(text)


def task_plan(
    account: Account, task: str, *, sprint: str | None = None, backlog: bool = False, points: str | None = None
) -> dict[str, Any]:
    """`task plan` (module docstring)."""
    if sprint is not None and backlog:
        raise invalid("plan_sprint_or_backlog")
    body: dict[str, Any] = {}
    if sprint is not None:
        body["sprint_id"] = uuid_argument(sprint)
    if backlog:
        body["sprint_id"] = None
    value = _points(points)
    if value != "absent":
        body["points"] = value
    if not body:
        raise invalid("plan_nothing")
    ref = segment(uuid_argument(task))  # a key was turned into its ID before the command ran (`taskkeys.accept`)
    row = _object(_call(account, "PUT", f"/v1/tasks/{ref}/fields", body).get("task"))
    keys = taskkeys.Keys(account)
    (card,) = boards.cards(keys, str(row.get("org_id")), [row])
    return {**card, "sprint_id": row.get("sprint_id"), "points": row.get("points")}


# --- the commands ---


def _command(tree: Tree, group: Any, name: str, run: Any, text: str, **options: Any) -> Any:
    return tree.command(group, name, Account.reading(work.command(run)), text, **options)


def register(tree: Tree) -> None:
    sprints = tree.group("sprint", "the sprints of a Scrum board (work management)")
    sub = _command(
        tree,
        sprints,
        "list",
        lambda account, args, _context: sprint_list(
            account, args.org, args.board, state=args.state, archived=args.archived
        ),
        "the sprints of a board, newest first, with their names",
        example="agent-platform sprint list --org <org_id> --board <board_id>",
        words="sprint list sprints liste iteration",
        then="agent-platform sprint show --org <org_id> --sprint <sprint_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--board", required=True)
    sub.add_argument("--state", choices=STATES)
    sub.add_argument("--archived", action="store_true", help="the archived sprints as well")
    sub = _command(
        tree,
        sprints,
        "show",
        lambda account, args, _context: sprint_show(account, args.org, args.sprint),
        "one sprint with its name, goal and health",
        example="agent-platform sprint show --org <org_id> --sprint <sprint_id>",
        words="sprint show zeigen gesundheit health burndown",
        then="agent-platform board backlog --org <org_id> --board <board_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--sprint", required=True)
    sub = _command(
        tree,
        sprints,
        "save",
        lambda account, args, _context: sprint_save(
            account,
            args.org,
            sprint=args.sprint,
            board=args.board,
            name=args.name,
            goal=args.goal,
            start=args.start,
            end=args.end,
        ),
        "create a planned sprint of a Scrum board, or change its name, goal or days",
        writes=True,
        example='agent-platform sprint save --org <org_id> --board <board_id> --name "Sprint 1"',
        words="sprint save anlegen ändern ziel create change goal",
        then="agent-platform task plan --task <task_id> --sprint <sprint_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--sprint", help="the sprint to change; without it a new one is created")
    sub.add_argument("--board", help="the Scrum board of a new sprint")
    sub.add_argument("--name", help="1-60 characters, sealed")
    sub.add_argument("--goal", help="the sprint goal, 1-1000 characters, sealed")
    sub.add_argument("--start", help="the first day, YYYY-MM-DD (UTC); none clears the days")
    sub.add_argument("--end", help="the last day, YYYY-MM-DD (UTC)")
    sub = _command(
        tree,
        sprints,
        "start",
        lambda account, args, _context: sprint_start(account, args.org, args.sprint, start=args.start, end=args.end),
        "start a planned sprint with its days; a board has one active sprint",
        writes=True,
        example="agent-platform sprint start --org <org_id> --sprint <sprint_id> --start 2026-12-14 --end 2026-12-27",
        words="sprint start starten beginnen begin",
        then="agent-platform board view --org <org_id> --board <board_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--sprint", required=True)
    sub.add_argument("--start", required=True, help="the first day, YYYY-MM-DD (UTC)")
    sub.add_argument("--end", required=True, help="the last day, YYYY-MM-DD (UTC)")
    sub = _command(
        tree,
        sprints,
        "complete",
        lambda account, args, _context: sprint_complete(account, args.org, args.sprint, to=args.to),
        "complete the active sprint: its open tasks go to the next sprint or the backlog",
        writes=True,
        example="agent-platform sprint complete --org <org_id> --sprint <sprint_id> --to <sprint_id>",
        words="sprint complete abschliessen beenden finish close",
        then="agent-platform board backlog --org <org_id> --board <board_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--sprint", required=True)
    sub.add_argument("--to", help="a planned sprint of the board for the open tasks you may write (default: backlog)")
    for name, archived, text in (
        ("archive", True, "archive a planned sprint; its tasks go to the backlog"),
        ("unarchive", False, "take the archive of a planned sprint back"),
    ):
        sub = _command(
            tree,
            sprints,
            name,
            lambda account, args, _context, archived=archived: sprint_archive(account, args.org, args.sprint, archived),
            text,
            writes=True,
            example=f"agent-platform sprint {name} --org <org_id> --sprint <sprint_id>",
            words=f"sprint {name} archivieren",
            then="agent-platform sprint list --org <org_id> --board <board_id> --archived",
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--sprint", required=True)
    board_group = tree.group("board", "the boards of a topic (work management)")
    sub = _command(
        tree,
        board_group,
        "backlog",
        lambda account, args, _context: board_backlog(
            account, args.org, args.board, sprint=args.sprint, rest=args.rest
        ),
        "the backlog of a board: its open sprints with their first tasks, then the tasks in no sprint",
        example="agent-platform board backlog --org <org_id> --board <board_id>",
        words="board backlog planung sprints planning",
        then="agent-platform task plan --task <task_id> --sprint <sprint_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--board", required=True, help="a board's ID, or default-<topic_id>")
    sub.add_argument("--sprint", help="every task of one sprint of the board")
    sub.add_argument("--rest", action="store_true", help="every task in no sprint")
    tasks = tree.group("task", "tasks")
    sub = _command(
        tree,
        tasks,
        "plan",
        lambda account, args, _context: task_plan(
            account, args.task, sprint=args.sprint, backlog=args.backlog, points=args.points
        ),
        "put a task into a sprint or back into the backlog, and set its story points",
        writes=True,
        example="agent-platform task plan --task SEC-12 --sprint <sprint_id> --points 5",
        words="task plan planen sprint backlog story points schätzung estimate",
        then="agent-platform board backlog --org <org_id> --board <board_id>",
    )
    sub.add_argument("--task", required=True, help="the task's ID or key")
    sub.add_argument("--sprint", help="the sprint to put the task into")
    sub.add_argument("--backlog", action="store_true", help="take the task out of its sprint")
    sub.add_argument("--points", help=f"story points, 0 to {POINTS_MAX}; none clears them")
