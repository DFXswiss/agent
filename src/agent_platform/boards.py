"""Boards and the rank of tasks in the agent tool (ADR-906 section 3; work package WM-05): `board list`, `board show`,
`board save`, `board archive`, `board unarchive`, `board view` and `task rank`.

Every command belongs to work management and asks the hub's switch first (`agent_platform.work`). The hub holds IDs,
codes and numbers; the names of a board and of its columns and its quick filters are the sealed `board.profile` of the
organization, which this tool seals and opens. The computed default board of a topic is named `default-<topic ID>`
and has no profile: its columns are named by their statuses.

- **`board list`** answers the boards of a topic with their names (`names_locked`: the newest profile cannot be opened
  here); **`board show`** one board with its columns, statuses, limits and quick filters.
- **`board save`** creates a board of a topic (`--topic`, `--name`, `--columns`) or changes one (`--board`): `--columns`
  is a JSON list of `{name, statuses, wip_max}` in the board's order - `statuses` a list or a text separated by commas;
  a status is named by its category code (`todo`, `inProgress`, `completed`) for the default status of a category,
  else by its ID; an entry with `column_id` keeps a
  stored column, a stored column the list leaves out is archived. `--mode`, `--swimlane`, `--quick-filters` (a JSON
  list of `{name, query, pinned}`, at most 10, each query at most 2000 characters) complete it (admins).
- **`board archive`**, **`board unarchive`** (admins).
- **`board view`** answers the board the hub computes - its columns with their counts, WIP marks and first cards in
  their order (`position`), the summary and the lanes -, with `--lane` one lane; `--column` the full list of one column
  and `--lanes` the full list of the lanes, page by page.
- **`task rank`** moves a task (`--task`, repeated for several, in their new order) before or after another one
  (`--before`, `--after`); a task and an anchor are named by ID or key. It answers the place and the moved tasks in
  their new order.

The rank itself is the hub's own: no answer of the hub names it, and the tool shows order and positions only.

Every object answered for a task carries its handle `#<number>` and its key (`taskkeys.Keys`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlencode

from agent_platform import taskkeys, work
from agent_platform.account import Account, unverified
from agent_platform.agentnames import handle
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import scope_events
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG

KIND = "board.profile"
NAME_RE = re.compile("[^\r\n]{1,60}")
MODES = ("scrum", "kanban")
SWIMLANES = ("none", "assignee", "epic", "urgency")
UNITS = ("points", "time", "tasks")
"""The units a board counts in (WM-07, `agent_hub.boards.store.UNITS`)."""
FILTERS_MAX = 10
QUERY_MAX = 2000
PAGES_MAX = 50
"""The most pages `--column` and `--lanes` read (at most 200 entries each)."""
DEFAULT = "default-"


def invalid(reason: str, **fields: Any) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason, **fields)


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise unverified("response_invalid")
    return value


def _org_path(org: str, *parts: str) -> str:
    return "/".join((f"/v1/orgs/{segment(uuid_argument(org))}", *parts))


def _board_ref(board: str) -> str:
    """A board's ID, or `default-<topic ID>`."""
    if board.startswith(DEFAULT):
        return DEFAULT + uuid_argument(board[len(DEFAULT) :])
    return uuid_argument(board)


SPRINT_REASONS = {
    "sprint_active": "sprint_active",
    "sprint_tasks": "sprint_tasks",
    "board_not_scrum": "board_not_scrum",
    "state": "sprint_state",
    "closed": "sprint_closed",
    "archived": "sprint_archived",
}
"""`detail.reason` of the hub's `409 conflict` of the sprint routes (ADR-906 section 4, WM-07) -> `reason` of the
tool's refusal (`agent_platform.sprints`)."""
BOARD_REASONS = ("sprint_active", "sprint_tasks")
"""The reasons of `SPRINT_REASONS` a board's own routes answer (a change to Kanban and an archive); their other
conflicts (`archived`: the board is archived) keep their form."""


def refused(error: PlatformError, reasons: Sequence[str] = tuple(SPRINT_REASONS)) -> PlatformError:
    """The hub's refusals of sprints with a reason of their own (`reasons` of `SPRINT_REASONS`, and `sprint_full` for a
    full sprint); any other as it came."""
    code, detail = error.fields.get("hub_error"), error.detail
    quota = detail.get("quota")
    if code == "quota_exceeded" and isinstance(quota, dict) and quota.get("scope") == "sprint":
        # the hub names its bound (`agent_hub.workplan.store.CAPACITY`); this tool keeps no copy of it
        limit = quota.get("limit")
        return PlatformError(
            "hub_refused",
            hub_error=code,
            status=413,
            reason="sprint_full",
            limit=limit if isinstance(limit, int) else None,
        )
    reason = detail.get("reason")
    if code == "conflict" and isinstance(reason, str) and reason in reasons:
        return PlatformError("hub_refused", hub_error=code, status=409, reason=SPRINT_REASONS[reason])
    return error


def _call(account: Account, method: str, path: str, body: Any = None) -> dict[str, Any]:
    try:
        return _object(account.call(method, path) if body is None else account.call(method, path, body))
    except PlatformError as error:
        raise refused(error, BOARD_REASONS) from None


# --- the sealed profiles ---


def _is_name(value: object) -> bool:
    return isinstance(value, str) and NAME_RE.fullmatch(value) is not None


def _is_profile(body: object) -> bool:
    if (
        not isinstance(body, dict)
        or not _is_name(body.get("name"))
        or not set(body) <= {"name", "columns", "quick_filters"}
    ):
        return False
    columns, filters = body.get("columns", {}), body.get("quick_filters", [])
    return (
        isinstance(columns, dict)
        and all(_is_name(name) for name in columns.values())
        and isinstance(filters, list)
        and all(isinstance(item, dict) and _is_name(item.get("name")) for item in filters)
    )


def profiles(account: Account, org: str) -> dict[str, dict[str, Any] | None]:
    """Board ID -> the body of its newest `board.profile`; None: that event cannot be opened here (locked), or its body
    does not fit the contract (no profile)."""
    ring = account.keys(org)
    found: dict[str, dict[str, Any] | None] = {}
    for item in scope_events(account, org, {"kinds": KIND}):
        opened = open_item(account, org, (ORG, org), item, ring=ring)
        if opened is None:
            continue
        body = opened.get("body")
        found[str(opened["ref"])] = body if opened.get("locked") is not True and _is_profile(body) else None
    return found


def _named_board(board: Mapping[str, Any], found: Mapping[str, dict[str, Any] | None]) -> dict[str, Any]:
    """A board of the hub with the names of its profile (`names_locked`: the profile cannot be opened here)."""
    ref = str(board.get("board_id"))
    body = found.get(ref)
    names = (body or {}).get("columns", {})
    columns = [
        {**column, "name": names.get(column.get("column_id")) if not board.get("computed") else None}
        for column in board.get("columns") or []
        if isinstance(column, dict)
    ]
    return {
        **board,
        "name": None if body is None else body.get("name"),
        "names_locked": ref in found and body is None,
        "columns": columns,
        "quick_filters": [] if body is None else body.get("quick_filters", []),
    }


# --- boards ---


def board_list(account: Account, org: str, topic: str, archived: bool = False) -> dict[str, Any]:
    """`board list` (module docstring)."""
    path = _org_path(org, "topics", segment(uuid_argument(topic)), "boards") + ("?archived=true" if archived else "")
    answer = _call(account, "GET", path)
    found = profiles(account, org)
    boards = [_named_board(_object(row), found) for row in answer.get("boards") or []]
    return {
        "org_id": org,
        "topic_id": topic,
        "boards": boards,
        "live": answer.get("live"),
        "archived": answer.get("archived"),
    }


def _stored(account: Account, org: str, board: str) -> dict[str, Any]:
    return _object(_call(account, "GET", _org_path(org, "boards", segment(_board_ref(board)))).get("board"))


def board_show(account: Account, org: str, board: str) -> dict[str, Any]:
    """`board show` (module docstring)."""
    return {"org_id": org, "board": _named_board(_stored(account, org, board), profiles(account, org))}


def _columns(text: str) -> list[dict[str, Any]]:
    """The entries of `--columns`: a JSON list of `{column_id?, name, statuses, wip_max?}`; `statuses` is a list of
    status keys or one text of keys separated by commas (`"todo,inProgress"`)."""
    try:
        found = json.loads(text)
    except ValueError:
        raise invalid("columns_invalid") from None
    if not isinstance(found, list) or not found:
        raise invalid("columns_invalid")
    for entry in found:
        keys = {"column_id", "name", "statuses", "wip_max"}
        if not isinstance(entry, dict) or not set(entry) <= keys or not _is_name(entry.get("name")):
            raise invalid("columns_invalid")
        statuses = entry.get("statuses", [])
        if isinstance(statuses, str):
            statuses = entry["statuses"] = [status.strip() for status in statuses.split(",") if status.strip()]
        if not isinstance(statuses, list) or not all(isinstance(status, str) for status in statuses):
            raise invalid("columns_invalid")
    return found


def _filters(text: str) -> list[dict[str, Any]]:
    """The entries of `--quick-filters`: a JSON list of `{name, query, pinned?}` (module docstring), each given an
    ID."""
    try:
        found = json.loads(text)
    except ValueError:
        raise invalid("quick_filters_invalid") from None
    if not isinstance(found, list) or len(found) > FILTERS_MAX:
        raise invalid("quick_filters_invalid")
    entries = []
    for entry in found:
        if not isinstance(entry, dict) or not set(entry) <= {"id", "name", "query", "pinned"}:
            raise invalid("quick_filters_invalid")
        query = entry.get("query")
        if not _is_name(entry.get("name")) or not isinstance(query, str) or not 1 <= len(query) <= QUERY_MAX:
            raise invalid("quick_filters_invalid")
        entries.append(
            {
                "id": str(entry.get("id") or uuid7()),
                "name": entry["name"],
                "query": query,
                "pinned": entry.get("pinned") is True,
            }
        )
    return entries


def board_save(
    account: Account,
    org: str,
    *,
    board: str | None,
    topic: str | None,
    name: str | None,
    columns: str | None,
    mode: str | None,
    swimlane: str | None,
    quick_filters: str | None,
    unit: str | None = None,
) -> dict[str, Any]:
    """`board save` (module docstring): the hub's configuration first, then the sealed names. `unit` is the unit the
    board counts in (WM-07); without it the stored unit stays."""
    if board is None and (topic is None or name is None or columns is None):
        raise invalid("board_needs_topic_name_columns")
    text = None if name is None else name.strip()
    if text is not None and NAME_RE.fullmatch(text) is None:
        raise invalid("name_invalid")
    ref = uuid7() if board is None else uuid_argument(board)
    stored = None if board is None else _stored(account, org, ref)
    known = profiles(account, org)
    before = known.get(ref)
    if ref in known and before is None and board is not None and (text is None or columns is None):
        # the names stand in a profile this tool cannot open: it never writes a new one over them
        raise invalid("names_locked")
    entries = None if columns is None else _columns(columns)
    names = dict((before or {}).get("columns", {}))
    if entries is not None or mode is not None or swimlane is not None or unit is not None or stored is None:
        body = _body(stored, topic, entries=entries, mode=mode, swimlane=swimlane, names=names)
        if unit is not None:
            body["estimate_unit"] = unit
        answer = _call(account, "PUT", _org_path(org, "boards", segment(ref)), body)
        stored = _object(answer.get("board"))
    filters = None if quick_filters is None else _filters(quick_filters)
    if text is not None or entries is not None or filters is not None:
        profile = {
            "name": text if text is not None else (before or {}).get("name"),
            "columns": names,
            "quick_filters": filters if filters is not None else (before or {}).get("quick_filters", []),
        }
        if not _is_name(profile["name"]):
            raise invalid("name_invalid")
        post_event(account, seal(account, org, (ORG, org), KIND, profile, ref=ref))
        known = {**known, ref: profile}
    return {"org_id": org, "board": _named_board(_object(stored), known)}


def _body(
    stored: Mapping[str, Any] | None,
    topic: str | None,
    *,
    entries: Sequence[Mapping[str, Any]] | None,
    mode: str | None,
    swimlane: str | None,
    names: dict[str, str],
) -> dict[str, Any]:
    """The body of the hub's `PUT` and the column names of the profile (`names`, filled in place): the stored columns
    the entries leave out are archived; a new column gets a new ID."""
    held = [column for column in (stored or {}).get("columns") or [] if isinstance(column, dict)]
    if entries is None:
        columns = [
            {"column_id": column["column_id"], "statuses": column.get("statuses", []), "wip_max": column.get("wip_max")}
            | ({"archived": True} if column.get("archived_at") else {})
            for column in held
        ]
    else:
        named = {str(entry["column_id"]) for entry in entries if entry.get("column_id")}
        columns = []
        for entry in entries:
            column_id = str(entry.get("column_id") or uuid7())
            names[column_id] = str(entry["name"])
            columns.append(
                {"column_id": column_id, "statuses": list(entry.get("statuses", [])), "wip_max": entry.get("wip_max")}
            )
        columns += [
            {"column_id": column["column_id"], "statuses": [], "archived": True}
            for column in held
            if column["column_id"] not in named
        ]
    body: dict[str, Any] = {
        "expected_version": 0 if stored is None else stored.get("version"),
        "mode": mode or (stored or {}).get("mode") or "kanban",
        "swimlane": swimlane or (stored or {}).get("swimlane") or "none",
        "columns": columns,
    }
    if stored is None:
        body["topic_id"] = uuid_argument(str(topic))
    return body


def board_archive(account: Account, org: str, board: str, archived: bool = True) -> dict[str, Any]:
    verb = "archive" if archived else "unarchive"
    answer = _call(account, "POST", _org_path(org, "boards", segment(uuid_argument(board)), verb), {})
    return {"org_id": org, "board": _named_board(_object(answer.get("board")), profiles(account, org))}


# --- the board the hub computes ---


def _card(keys: taskkeys.Keys, org: str, row: Mapping[str, Any], position: int) -> dict[str, Any]:
    """A card as the tool answers it: the task with its handle and key, its status and assignee, and its `position` in
    the list it stands in (1 first) - the order, never a rank: the rank is the hub's own and no answer names it."""
    number = row.get("number")
    return {
        "task_id": row.get("task_id"),
        "position": position,
        "number": number if handle(number) is not None else None,
        "handle": handle(number),
        **keys.of(org, row),
        **{name: row.get(name) for name in ("status", "status_id", "issue_type", "assignee_id", "urgency")},
    }


def _cards(keys: taskkeys.Keys, org: str, rows: Sequence[Any]) -> list[dict[str, Any]]:
    """The cards of `rows` in their order, positions from 1."""
    return [_card(keys, org, row, position) for position, row in enumerate(rows, 1)]


def _pages(account: Account, path: str, field: str, params: Mapping[str, str]) -> tuple[list[Any], int | None]:
    """Every entry of a paged list of the boards area (`cursor`, `next_cursor`), at most `PAGES_MAX` pages."""
    found: list[Any] = []
    cursor: str | None = None
    total = None
    for _ in range(PAGES_MAX):
        query = {**params, "limit": "200", **({"cursor": cursor} if cursor else {})}
        page = _call(account, "GET", f"{path}?{urlencode(query)}")
        found += list(page.get(field) or [])
        total = page.get("total")
        cursor = page.get("next_cursor")
        if not isinstance(cursor, str):
            break
    return found, total if isinstance(total, int) else None


def board_view(
    account: Account,
    org: str,
    board: str,
    *,
    lane: str | None = None,
    column: str | None = None,
    lanes: bool = False,
    sprint: str | None = None,
) -> dict[str, Any]:
    """`board view` (module docstring); `sprint` another sprint of a Scrum board than its active one (WM-07)."""
    ref = segment(_board_ref(board))
    keys = taskkeys.Keys(account)
    params = {} if lane is None else {"lane": lane}
    if sprint is not None:
        params["sprint"] = uuid_argument(sprint)
    if column is not None:
        path = _org_path(org, "boards", ref, "columns", segment(column), "cards")
        tasks, total = _pages(account, path, "tasks", params)
        return {
            "org_id": org,
            "board_id": board,
            "column_id": column,
            "cards": _cards(keys, org, tasks),
            "total": total,
        }
    if lanes:
        found, total = _pages(account, _org_path(org, "boards", ref, "lanes"), "lanes", params)
        return {"org_id": org, "board_id": board, "lanes": found, "total": total}
    path = _org_path(org, "boards", ref, "view") + (f"?{urlencode(params)}" if params else "")
    answer = _call(account, "GET", path)
    shown = _named_board(_object(answer.get("board")), profiles(account, org))
    names = {entry["column_id"]: entry.get("name") for entry in shown["columns"]}
    columns = [
        {
            **{
                name: entry.get(name)
                for name in ("column_id", "statuses", "wip_max", "count", "wip_count", "over_limit")
            },
            **({"estimate": entry["estimate"]} if "estimate" in entry else {}),
            "name": names.get(entry.get("column_id")),
            "cards": _cards(keys, org, entry.get("cards") or []),
        }
        for entry in answer.get("columns") or []
    ]
    body: dict[str, Any] = {"org_id": org, "board": shown, "columns": columns, "summary": answer.get("summary")}
    if answer.get("sprint") is not None:
        # the sprint a Scrum board shows, with its sealed name (WM-07)
        from agent_platform import sprints  # noqa: PLC0415 - the sprints module imports this one

        body["sprint"] = sprints.named(_object(answer["sprint"]), sprints.profiles(account, org))
    if "lanes" in answer:
        body["lanes"], body["lanes_total"] = answer["lanes"], answer.get("lanes_total")
    return body


# --- the rank ---


def task_rank(account: Account, tasks: Sequence[str], *, before: str | None, after: str | None) -> dict[str, Any]:
    """`task rank` (module docstring): one task through the fields route, several through `POST /v1/tasks/rank`. The
    answer names the place - `before` or `after` and the anchor - and the moved tasks in their new order (`position`
    1 the first of them), never a rank."""
    if (before is None) == (after is None):
        raise invalid("rank_needs_before_or_after")
    anchor = uuid_argument(before if before is not None else str(after))
    place = {"before_task_id": anchor} if before is not None else {"after_task_id": anchor}
    keys = taskkeys.Keys(account)
    moved = [uuid_argument(task) for task in tasks]
    if len(moved) == 1:
        rows = [_object(_call(account, "PUT", f"/v1/tasks/{segment(moved[0])}/fields", {"rank": place}).get("task"))]
    else:
        answer = _call(account, "POST", "/v1/tasks/rank", {"task_ids": moved, **place})
        rows = [_object(row) for row in answer.get("tasks") or []]
    # the hub answers every moved task (one at least, `contracts/api/tasks-rank.response.json`)
    found = _cards(keys, str(rows[0].get("org_id")), rows)
    return {"place": "before" if before is not None else "after", "anchor": anchor, "tasks": found}


# --- the commands ---


def _command(tree: Tree, group: Any, name: str, run: Any, text: str, **options: Any) -> Any:
    return tree.command(group, name, Account.reading(work.command(run)), text, **options)


def _archive(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return board_archive(account, args.org, args.board, True)


def _unarchive(account: Account, args: Any, _context: Context) -> dict[str, Any]:
    return board_archive(account, args.org, args.board, False)


def register(tree: Tree) -> None:
    boards = tree.group("board", "the boards of a topic (work management)")
    sub = _command(
        tree,
        boards,
        "list",
        lambda account, args, _context: board_list(account, args.org, args.topic, args.archived),
        "the boards of a topic, or its computed default board",
        example="agent-platform board list --org <org_id> --topic <topic_id>",
        words="board boards tafel kanban scrum liste list",
        then="agent-platform board view --org <org_id> --board <board_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--topic", required=True)
    sub.add_argument("--archived", action="store_true", help="the archived boards as well")
    sub = _command(
        tree,
        boards,
        "show",
        lambda account, args, _context: board_show(account, args.org, args.board),
        "one board with its columns, statuses, limits and quick filters",
        example="agent-platform board show --org <org_id> --board <board_id>",
        words="board zeigen spalten show columns",
        then="agent-platform board save --org <org_id> --board <board_id> --swimlane assignee",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--board", required=True, help="a board's ID, or default-<topic_id>")
    sub = _command(
        tree,
        boards,
        "save",
        lambda account, args, _context: board_save(
            account,
            args.org,
            board=args.board,
            topic=args.topic,
            name=args.name,
            columns=args.columns,
            mode=args.mode,
            swimlane=args.swimlane,
            quick_filters=args.quick_filters,
            unit=args.unit,
        ),
        "create a board of a topic, or change its columns, mode, swimlane, name and quick filters (admins)",
        writes=True,
        example=(
            "agent-platform board save --org <org_id> --topic <topic_id> --name Team"
            ' --columns \'[{"name":"To do","statuses":"todo,inProgress"},{"name":"Done","statuses":"completed"}]\''
        ),
        words="board anlegen ändern spalten wip limit create change columns swimlane",
        then="agent-platform board view --org <org_id> --board <board_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--board", help="the board to change; without it a new one is created")
    sub.add_argument("--topic", help="the topic of a new board")
    sub.add_argument("--name", help="1-60 characters")
    sub.add_argument(
        "--columns",
        help='a JSON list of {"name", "statuses", "wip_max"} (with "column_id" to keep one); statuses: a list, or one'
        " text separated by commas",
    )
    sub.add_argument("--mode", choices=MODES)
    sub.add_argument("--swimlane", choices=SWIMLANES)
    sub.add_argument("--quick-filters", dest="quick_filters", help='a JSON list of {"name", "query", "pinned"}')
    sub.add_argument("--unit", choices=UNITS, help="what the board's figures count: story points, time or tasks")
    for name, run, text in (
        ("archive", _archive, "archive a board; its topic keeps its other boards (admins)"),
        ("unarchive", _unarchive, "take the archive of a board back (admins)"),
    ):
        sub = _command(
            tree,
            boards,
            name,
            run,
            text,
            writes=True,
            example=f"agent-platform board {name} --org <org_id> --board <board_id>",
            words=f"board {name} archivieren",
            then="agent-platform board list --org <org_id> --topic <topic_id> --archived",
        )
        sub.add_argument("--org", required=True)
        sub.add_argument("--board", required=True)
    sub = _command(
        tree,
        boards,
        "view",
        lambda account, args, _context: board_view(
            account, args.org, args.board, lane=args.lane, column=args.column, lanes=args.lanes, sprint=args.sprint
        ),
        "the board the hub computes: columns with counts, WIP marks and cards by rank, and its swimlanes",
        example="agent-platform board view --org <org_id> --board default-<topic_id>",
        words="board ansicht karten spalten swimlanes wip view cards lanes",
        then="agent-platform task rank --task <task_id> --before <task_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--board", required=True, help="a board's ID, or default-<topic_id>")
    sub.add_argument("--lane", help="one lane: a user, an epic, an urgency, or none")
    sub.add_argument("--column", help="every card of one column, by rank")
    sub.add_argument("--lanes", action="store_true", help="every lane of the board")
    sub.add_argument("--sprint", help="a Scrum board: another of its sprints than the active one")
    tasks = tree.group("task", "tasks")
    sub = _command(
        tree,
        tasks,
        "rank",
        lambda account, args, _context: task_rank(account, args.task, before=args.before, after=args.after),
        "move tasks before or after another task in the one order of their organization",
        writes=True,
        example="agent-platform task rank --task SEC-12 --before SEC-3",
        words="rang reihenfolge verschieben rank order move backlog",
        then="agent-platform board view --org <org_id> --board default-<topic_id>",
    )
    sub.add_argument("--task", required=True, action="append", help="the task's ID or key; repeated: in the new order")
    sub.add_argument("--before", help="the task to move before (ID or key)")
    sub.add_argument("--after", help="the task to move after (ID or key)")
