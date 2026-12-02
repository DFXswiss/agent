"""Saved views of the task dashboard in the agent tool (ADR-455 sections 5 and 6; twin of the web's "Views" beside the
switch "List | Table"): `task view save|list|apply|delete`.

A view is a sealed org-scope `view.profile` event with the view ID as `ref` and the body `{name, shared, mode, filters,
columns, sort, widths?, deleted?}`: `mode` `list` or `table`; `filters` the dashboard's filters (`wg`, `state`,
`overview`, `status`, `urgency`, `assignee`, `topic`, `github_org`, `repo`, `labels`, `mine`, `search`; a filter the
tool does not know - a custom field filter of the web, for example - is kept and named in `ignored_filters` when
applied);
`columns` the ordered column keys (`COLUMNS` and `field:<field id>`); `sort` `{column, direction}`; `widths` column key
-> pixels.

- **Owned by its author:** the first event of a `ref` names its owner; the newest event of that `ref` by the owner (or
  an agent account of the owner's person) wins, any other is ignored. `deleted: true` removes it from the lists.
- **Private or shared:** `shared: false` lists it only for its owner, `shared: true` for every member. Private means
  "not listed for others": it is sealed under the organization key, so hidden from the hub, not from a member.
- **Apply** runs the dashboard (`task overview`) of the view's organization with its filters (status, urgency, person
  and topic at the hub; repository, labels, search and "only mine" here) and answers its rows projected to the view's
  columns, sorted by its sort column (a hub order where there is one, else here; empty values last).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from agent_platform import customfields, labels, tickets
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.customfields import folded, invalid, new_kind_events, posted
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, seal, uuid_argument
from agent_platform.sessions import OPEN, TASK_STATES, Dashboard, task_overview
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import ORG

VIEW_KIND = "view.profile"
MODES = ("list", "table")
DIRECTIONS = ("asc", "desc")
COLUMNS = (
    "number",
    "title",
    "status",
    "urgency",
    "person",
    "topic",
    "github_org",
    "repository",
    "labels",
    "workgroup",
    "created",
    "last_activity",
)
FIELD_PREFIX = "field:"
DEFAULT_COLUMNS = ("number", "title", "status", "urgency", "person", "topic")
DEFAULT_SORT = {"column": "last_activity", "direction": "desc"}
HUB_ORDERS = {"last_activity": "activity", "created": "created", "urgency": "urgency"}
NAME_RE = re.compile("[^\r\n]{1,100}")
WIDTH_MIN, WIDTH_MAX = 40, 2000
FILTER_KEYS = (
    "wg",
    "state",
    "overview",
    "status",
    "urgency",
    "assignee",
    "topic",
    "github_org",
    "repo",
    "labels",
    "mine",
    "search",
)
ROW_KEYS = {
    "number": "number",
    "title": "title",
    "status": "status",
    "urgency": "urgency",
    "topic": "topic",
    "github_org": "github_org",
    "repository": "github_repo",
    "workgroup": "workgroup",
    "created": "created_at",
    "last_activity": "last_activity_at",
}


def checked_column(key: object) -> str:
    """A column key: one of `COLUMNS` or `field:<field id>` (`column_invalid` otherwise)."""
    if isinstance(key, str) and (key in COLUMNS or (key.startswith(FIELD_PREFIX) and is_uuid7(key[6:]))):
        return key
    raise invalid("column_invalid")


def stored_view(body: Mapping[str, Any]) -> dict[str, Any] | None:
    """The view of an opened `view.profile` body (module docstring), None when it does not fit."""
    name, mode, filters, columns, sort = (body.get(key) for key in ("name", "mode", "filters", "columns", "sort"))
    if not isinstance(name, str) or NAME_RE.fullmatch(name) is None or mode not in MODES:
        return None
    if not isinstance(filters, dict) or not isinstance(columns, list) or not isinstance(sort, dict):
        return None
    try:
        found_columns = [checked_column(column) for column in columns]
        checked_column(sort.get("column"))
    except PlatformError:
        return None
    if sort.get("direction") not in DIRECTIONS:
        return None
    widths = body.get("widths", {})
    return {
        "name": name,
        "shared": body.get("shared") is True,
        "mode": mode,
        "filters": dict(filters),
        "columns": found_columns,
        "sort": {"column": sort["column"], "direction": sort["direction"]},
        "widths": dict(widths) if isinstance(widths, dict) else {},
        "deleted": body.get("deleted") is True,
    }


def newest_views(events: Iterable[Mapping[str, Any] | None], same: Any) -> dict[str, dict[str, Any]]:
    """View ID -> `{owner_id, ...view}` from opened events in scope order: the first event of a `ref` names the owner,
    the newest fitting one by the owner wins (`same(a, b)`: two authors are the same person)."""
    owners: dict[str, str] = {}
    found: dict[str, dict[str, Any]] = {}
    for opened in events:
        if opened is None:
            continue
        ref, author = str(opened["ref"]), str(opened["author"])
        owner = owners.setdefault(ref, author)
        body = opened.get("body")
        view = stored_view(body) if isinstance(body, dict) else None
        if view is not None and same(author, owner):
            found[ref] = {"owner_id": owner, **view}
    return found


def views(account: Account, org: str) -> dict[str, dict[str, Any]]:
    """Every view of the organization by ID, with `mine` (the user's own), deleted ones included."""
    state = account.org_log(org).state
    ring = account.keys(org)

    def person(principal: str) -> str | None:
        return state.acting(principal) if principal in state.principals else None

    def same(author: str, owner: str) -> bool:
        return author == owner or (person(author) is not None and person(author) == person(owner))

    items = new_kind_events(account, org, {"kinds": VIEW_KIND})
    found = newest_views((open_item(account, org, (ORG, org), item, ring=ring) for item in items), same)
    return {ref: {**view, "mine": person(view["owner_id"]) == account.user_id} for ref, view in found.items()}


def listed(found: Mapping[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The views listed for the user: not deleted, and shared or the user's own."""
    return {ref: view for ref, view in found.items() if not view["deleted"] and (view["shared"] or view["mine"])}


def find_view(found: Mapping[str, dict[str, Any]], ref: str) -> str:
    """The ID of the listed view named `ref` (its ID, or its name case-insensitive: one of them)."""
    if ref in found:
        return ref
    named = [view_id for view_id, view in found.items() if folded(view["name"]) == folded(ref)]
    if len(named) > 1:
        raise invalid("view_ambiguous")
    if not named:
        raise invalid("view_unknown")
    return named[0]


def _row(view_id: str, view: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("name", "shared", "mode", "owner_id", "mine", "filters", "columns", "sort", "widths")
    return {"view_id": view_id, **{key: view[key] for key in keys}}


def view_list(account: Account, org: str) -> dict[str, Any]:
    """`task view list`: the views listed for the user, by name."""
    shown = listed(views(account, uuid_argument(org)))
    rows = sorted(
        (_row(ref, view) for ref, view in shown.items()), key=lambda row: (folded(row["name"]), row["view_id"])
    )
    return {"org_id": org, "views": rows}


def parse_sort(text: str | None) -> dict[str, str]:
    """`--sort column:asc|desc` (default the latest activity first)."""
    if text is None:
        return dict(DEFAULT_SORT)
    column, _sep, direction = text.rpartition(":")
    if direction not in DIRECTIONS:
        raise invalid("sort_invalid")
    return {"column": checked_column(column), "direction": direction}


def parse_columns(text: str | None) -> list[str]:
    """`--columns a,b,c` (default `DEFAULT_COLUMNS`), each once."""
    if text is None:
        return list(DEFAULT_COLUMNS)
    found = [checked_column(part.strip()) for part in text.split(",") if part.strip()]
    if not found or len(set(found)) != len(found):
        raise invalid("column_invalid")
    return found


def parse_widths(given: Iterable[str]) -> dict[str, int]:
    """`--width column=pixels` (repeatable)."""
    found: dict[str, int] = {}
    for item in given:
        column, _sep, pixels = item.partition("=")
        if not pixels.isdigit() or not WIDTH_MIN <= int(pixels) <= WIDTH_MAX:
            raise invalid("width_invalid")
        found[checked_column(column)] = int(pixels)
    return found


def checked_filters(account: Account, org: str, given: Mapping[str, Any]) -> dict[str, Any]:
    """The filters of `task view save` as the view stores them (None and empty ones left out; labels as IDs)."""
    found: dict[str, Any] = {}
    if given.get("wg") is not None:
        wg = uuid_argument(str(given["wg"]))
        if wg not in account.org_log(org).state.workgroups:
            raise invalid("wg_not_in_org")
        found["wg"] = wg
    if given.get("state") is not None:
        if given["state"] not in (OPEN, *TASK_STATES):
            raise invalid("state_invalid")
        found["state"] = given["state"]
    hub = tickets.Filters(
        status=given.get("status"),
        urgency=given.get("urgency"),
        assignee=given.get("assignee"),
        topic=given.get("topic"),
        overview=given.get("overview"),
    ).query(account, org)
    found.update({key: value.replace("_", "-") if key == "overview" else value for key, value in hub.items()})
    for key in ("github_org", "repo", "search"):
        if given.get(key):
            found[key] = str(given[key])
    if given.get("labels"):
        known = labels.labels(account, org)
        found["labels"] = list(dict.fromkeys(labels.resolve(known, name) for name in given["labels"]))
    if given.get("mine"):
        found["mine"] = True
    return found


def view_save(
    account: Account,
    org: str,
    name: str,
    *,
    view: str | None = None,
    shared: bool = False,
    mode: str | None = None,
    filters: Mapping[str, Any] | None = None,
    columns: str | None = None,
    sort: str | None = None,
    widths: Iterable[str] = (),
) -> dict[str, Any]:
    """`task view save`: a new view, or (with `view`) a new version of one of the user's own views."""
    text = name.strip()
    if NAME_RE.fullmatch(text) is None:
        raise invalid("view_name_invalid")
    uuid_argument(org)
    ref = uuid7()
    if view is not None:
        found = views(account, org)
        ref = find_view(listed(found), view)
        if not found[ref]["mine"]:
            raise invalid("view_not_owned")
    chosen = parse_columns(columns)
    body: dict[str, Any] = {
        "name": text,
        "shared": shared,
        "mode": mode or ("table" if columns is not None else "list"),
        "filters": checked_filters(account, org, filters or {}),
        "columns": chosen,
        "sort": parse_sort(sort),
    }
    if body["mode"] not in MODES:
        raise invalid("mode_invalid")
    width = parse_widths(widths)
    if width:
        body["widths"] = width
    posted(account, seal(account, org, (ORG, org), VIEW_KIND, body, ref=ref))
    return {"org_id": org, "view_id": ref, **body}


def view_delete(account: Account, org: str, view: str) -> dict[str, Any]:
    """`task view delete`: the user's own view, removed from every list."""
    found = views(account, uuid_argument(org))
    ref = find_view(listed(found), view)
    current = found[ref]
    if not current["mine"]:
        raise invalid("view_not_owned")
    keys = ("name", "shared", "mode", "filters", "columns", "sort")
    body = {**{key: current[key] for key in keys}, "deleted": True}
    posted(account, seal(account, org, (ORG, org), VIEW_KIND, body, ref=ref))
    return {"org_id": org, "view_id": ref, "deleted": True}


def dashboard(org: str, view: Mapping[str, Any]) -> tuple[Dashboard, list[str], list[str]]:
    """The dashboard query of a view, the label IDs it filters by (applied to the rows) and the filters it ignores."""
    filters = view["filters"]
    ignored = sorted(key for key in filters if key not in FILTER_KEYS)
    found = tickets.Filters(
        status=filters.get("status"),
        urgency=filters.get("urgency"),
        assignee=filters.get("assignee"),
        topic=filters.get("topic"),
        github_org=filters.get("github_org"),
        github_repo=filters.get("repo"),
        overview=filters.get("overview"),
    )
    query = Dashboard(
        org=None if filters.get("wg") else org,
        wg=filters.get("wg"),
        state=filters.get("state"),
        mine=filters.get("mine") is True,
        search=str(filters.get("search") or ""),
        filters=None if found == tickets.Filters() else found,
        order=HUB_ORDERS.get(view["sort"]["column"], "activity"),
        details=True,
    )
    wanted = [str(label) for label in filters.get("labels") or [] if isinstance(label, str)]
    return query, wanted, ignored


def cell(row: Mapping[str, Any], column: str, names: Mapping[str, Any]) -> object:
    """The value of `column` for a dashboard row (`names`: people, labels and field definitions)."""
    if column in ROW_KEYS:
        return row.get(ROW_KEYS[column])
    if column == "person":
        person = row.get("assignee_id")
        return names["people"].get(person, person) if isinstance(person, str) else None
    if column == "labels":
        return [item["name"] or item["label_id"] for item in labels.named(names["labels"], row.get("labels", []))]
    if row.get("fields_locked"):
        return customfields.LOCKED
    field_id = column[len(FIELD_PREFIX) :]
    value = row.get("values", {}).get(field_id)
    return None if value is None else customfields.display(names["fields"].get(field_id), value)


def sort_key(value: object) -> tuple[int, Any]:
    """A key that orders the values of one column: numbers, then texts (any case), lists by their joined text."""
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, int | float):
        return (0, value)
    if isinstance(value, list):
        return (1, ", ".join(str(item) for item in value).casefold())
    return (1, str(value).casefold())


def projected(rows: list[dict[str, Any]], view: Mapping[str, Any], names: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The rows as the view's columns, in its sort (empty values last)."""
    shown = [
        {"task_id": row["task_id"], **{column: cell(row, column, names) for column in view["columns"]}} for row in rows
    ]
    sort = view["sort"]
    keyed = [(cell(row, sort["column"], names), item) for row, item in zip(rows, shown, strict=True)]
    present = [pair for pair in keyed if pair[0] is not None and pair[0] != []]
    empty = [item for value, item in keyed if value is None or value == []]
    present.sort(key=lambda pair: sort_key(pair[0]), reverse=sort["direction"] == "desc")
    return [item for _value, item in present] + empty


def view_apply(account: Account, org: str, view: str) -> dict[str, Any]:
    """`task view apply` (module docstring)."""
    found = listed(views(account, uuid_argument(org)))
    ref = find_view(found, view)
    chosen = found[ref]
    query, wanted, ignored = dashboard(org, chosen)
    result = task_overview(account, query)
    rows = [row for row in result["tasks"] if not wanted or set(wanted) & set(row.get("labels", []))]
    defined = customfields.definitions(account, org)
    names = {
        "people": account.names(org).members,
        "labels": labels.labels(account, org),
        "fields": {field["id"]: field for fields in defined.values() for field in fields},
    }
    return {
        "org_id": org,
        "view": _row(ref, chosen),
        "columns": chosen["columns"],
        "counts": result["counts"],
        "rows": projected(rows, chosen, names),
        "ignored_filters": ignored,
    }


# --- commands ---


def _filters(args: Any) -> dict[str, Any]:
    return {
        "wg": args.wg,
        "state": args.state,
        "overview": args.overview,
        "status": args.status,
        "urgency": args.urgency,
        "assignee": args.assignee,
        "topic": args.topic,
        "github_org": args.github_org,
        "repo": args.repo,
        "labels": args.label or [],
        "mine": args.mine,
        "search": args.search,
    }


def _save(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_save(
        account,
        args.org,
        args.name,
        view=args.view,
        shared=args.shared,
        mode=args.mode,
        filters=_filters(args),
        columns=args.columns,
        sort=args.sort,
        widths=args.width or (),
    )


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_list(account, args.org)


def _apply(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_apply(account, args.org, args.view)


def _delete(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_delete(account, args.org, args.view)


def register(tree: Tree) -> None:
    tasks = tree.group("task", "tasks (sealed and opened on this computer)")
    group = tree.group("view", "saved views of the task dashboard (ADR-455)", tasks)
    sub = tree.command(
        group,
        "save",
        _save,
        "save the dashboard's filters, columns and sort as a view (private, or shared with the organization)",
        writes=True,
        example='agent-platform task view save --org <org_id> --name "Security" --shared --topic <topic_id>'
        " --columns number,title,status,person --sort number:asc",
        words="ansicht speichern tabelle spalten filter sortierung teilen view save table columns filter sort share",
        then="agent-platform task view apply --org <org_id> --view Security",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--name", required=True, help="one line, at most 100 characters")
    sub.add_argument("--view", help="replace this view of the user's own (its ID or name) instead of a new one")
    sub.add_argument("--shared", action="store_true", help="list it for every member (default only for the user)")
    sub.add_argument("--mode", choices=MODES, help="list or table (default table when --columns is given)")
    sub.add_argument("--columns", help=f"column keys, comma-separated: {', '.join(COLUMNS)}, field:<field_id>")
    sub.add_argument("--sort", help="column:asc or column:desc (default last_activity:desc)")
    sub.add_argument("--width", action="append", metavar="COLUMN=PIXELS", help="a column's width, repeatable")
    sub.add_argument("--wg", help="only this workgroup")
    sub.add_argument("--state", choices=[*TASK_STATES, OPEN])
    sub.add_argument("--overview", choices=tickets.OVERVIEWS)
    sub.add_argument("--status", choices=tickets.STATUSES)
    sub.add_argument("--urgency", choices=tickets.URGENCIES)
    sub.add_argument("--assignee", help="a user ID, me, or none")
    sub.add_argument("--topic", help="a topic ID, or none")
    sub.add_argument("--github-org")
    sub.add_argument("--repo", help="owner/name")
    sub.add_argument("--label", action="append", help="a label's name or ID, repeatable (tasks with any of them)")
    sub.add_argument("--mine", action="store_true", help="only tasks the user created")
    sub.add_argument("--search", help="part of the title")
    sub = tree.command(
        group,
        "list",
        _list,
        "the saved views listed for the user: its own and the shared ones",
        example="agent-platform task view list --org <org_id>",
        words="ansichten gespeichert liste geteilt views saved list shared",
        then="agent-platform task view apply --org <org_id> --view <view_id>",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        group,
        "apply",
        _apply,
        "the dashboard of a saved view: its tasks as rows of its columns, in its sort",
        example="agent-platform task view apply --org <org_id> --view Security",
        words="ansicht anwenden öffnen tabelle zeilen apply open view table rows",
        then="agent-platform task show --task <task_id>",
        trim="first",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--view", required=True, help="the view's ID or name")
    sub = tree.command(
        group,
        "delete",
        _delete,
        "delete one of the user's own saved views",
        writes=True,
        example="agent-platform task view delete --org <org_id> --view Security",
        words="ansicht löschen entfernen delete remove view",
        then="agent-platform task view list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--view", required=True, help="the view's ID or name")
