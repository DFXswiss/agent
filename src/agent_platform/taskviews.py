"""Saved views of the task dashboard in the agent tool (ADR-455 sections 5 and 6; twin of the web's "Views" beside the
switch "List | Table | Board"): `task view save|list|apply|rename|share|delete`.

A view is a sealed org-scope `view.profile` event (`body_view_profile` of `contracts/events/objects.json`) with the
view ID as `ref` and the body `{name, shared, mode, filters, columns, sort, widths?, group_by?, collapsed?, titles?,
deleted?}`: `mode` `list`, `table` or `board`; `filters` the dashboard's filters (`view_filters`: `orgs`, `workgroups`,
`state`, `overview`, `status`, `urgency`, `assignee`, `topic`, `github_org`, `github_repo`, `labels` - every one of
them -,
`fields` - field ID -> `{min, max, from, to, options, bool, text}` -, `mine`, `search` - the view's one title filter -,
`title` - an older view's title filter, read as the search when the view has none, never written -, `not_unique`,
and the ranges `number` `{min, max}` - task numbers -, `created` and `activity` `{from, to}` - days in the local time
zone -, both bounds included; a filter this tool does not know is named in `ignored_filters`
when applied); `columns` the
ordered column keys (`COLUMNS` and `field:<field id>`, default the web's `DEFAULT_COLUMNS`); `sort` `{column,
direction}`; `widths` column key -> 20-2000 pixels; `titles` column key -> display name.

- **Owned by its author:** the first event of a `ref` names its owner; the newest event of that `ref` by the owner (or
  an agent account of the owner's person) wins, any other is ignored. `deleted: true` removes it from the lists. A
  new version (`save --view`, `rename`, `share`, `delete`) starts from the stored body; when the owner's newest event
  cannot be opened or does not fit, the view is `locked` and refused (`view_locked`) instead of overwritten from an
  older one.
- **Private or shared:** `shared: false` lists it only for its owner, `shared: true` for every member. Private means
  "not listed for others": it is sealed under the organization key, so hidden from the hub, not from a member.
- **Apply** runs the dashboard (`task overview`) with the view's filters (status, urgency, person, topic and `mine` -
  "My tasks", the tasks the user created or is assigned to - at the hub;
  organizations, workgroups, repository, labels, custom fields, ranges and search here) and answers its
  rows projected to the view's columns (people, labels and fields named by the organization of each row), sorted by
  its sort column (a hub order where there is one, else here; empty values last). `complete` and `read` say whether
  every workgroup's list was read to its end and how many rows the hub listed; a cut list with filters or a sort
  applied here adds `cut` (what was applied here and that it saw only the rows read).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_platform import customfields, grouping, labels, tickets, viewcheck
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.customfields import folded, invalid, new_kind_events, posted
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, seal, uuid_argument
from agent_platform.sessions import OVERVIEW_HELP, TASK_STATES, Dashboard, task_overview, view_counts
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import ORG

VIEW_KIND = "view.profile"
MODES = ("list", "table", "board")
DIRECTIONS = ("asc", "desc")
COLUMNS = (
    "number",
    "title",
    "status",
    "urgency",
    "assignee",
    "topic",
    "github_org",
    "github_repo",
    "labels",
    "workgroup",
    "created",
    "activity",
)
FIELD_PREFIX = "field:"
DEFAULT_COLUMNS = ("number", "title", "status", "urgency", "assignee", "activity")
"""The web's default table (`web/src/core/tasks/table.ts` `DEFAULT_COLUMNS`)."""
TITLE_RE = re.compile("[^\r\n]{1,60}")
"""A column's display name (`body_view_profile.titles`)."""
DEFAULT_SORT = {"column": "activity", "direction": "desc"}
HUB_ORDERS = {"activity": "activity", "created": "created", "urgency": "urgency"}
NAME_RE = re.compile("[^\r\n]{1,100}")
UUID_PATTERN = "[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
GROUP_RE = re.compile("(topic|labels|status|urgency|assignee|field:" + UUID_PATTERN + ")")
"""`view_group_by` of the contract."""
SEARCH_RE = re.compile("[^\r\n]{1,200}")
WIDTH_MIN, WIDTH_MAX = 20, 2000
FILTER_KEYS = (
    "orgs",
    "workgroups",
    "state",
    "overview",
    "status",
    "urgency",
    "assignee",
    "topic",
    "github_org",
    "github_repo",
    "labels",
    "fields",
    "mine",
    "search",
    "title",
    "not_unique",
    "number",
    "created",
    "activity",
)
LOCAL_FILTERS = (
    "orgs",
    "workgroups",
    "github_org",
    "github_repo",
    "labels",
    "fields",
    "search",
    "title",
    "not_unique",
    "number",
    "created",
    "activity",
)
"""The filters applied here to the rows the hub listed (the others narrow the hub's list itself - `mine`, "My tasks",
among them: the hub lists the tasks the user created or is assigned to)."""
RANGES = {"number": ("min", "max"), "created": ("from", "to"), "activity": ("from", "to")}
"""The range filters of a view and their bounds (`view_number_range`, `view_date_range`)."""
RANGE_COLUMNS = {"created": "created_at", "activity": "last_activity_at"}
NUMBER_MAX = 2**53 - 1
CUT_NOTE = (
    "The task list was cut after `read` rows (`complete` false), so the filters and the sort applied here saw only "
    "these rows and a matching task may be missing: narrow the view (a workgroup, a status, a topic) and apply it "
    "again."
)
EMPTY_NAMES: dict[str, dict[str, Any]] = {"people": {}, "labels": {}, "fields": {}}
RANKS: dict[str, tuple[str, ...]] = {"urgency": tickets.URGENCIES, "status": tickets.STATUSES}
"""Columns of codes sorted in their order (low before urgent, todo before completed), not by their text."""
RANGE = ".."
INTEGER_BOUND = re.compile(r"[+-]?[0-9]+")
ROW_KEYS = {
    "number": "number",
    "title": "title",
    "status": "status",
    "urgency": "urgency",
    "topic": "topic",
    "github_org": "github_org",
    "github_repo": "github_repo",
    "workgroup": "workgroup",
    "created": "created_at",
    "activity": "last_activity_at",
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
    if not viewcheck.filters_fit(filters):  # a filter of a newer client's own key is kept (`ignored_filters`)
        return None
    try:
        found_columns = [checked_column(column) for column in columns]
        checked_column(sort.get("column"))
    except PlatformError:
        return None
    if sort.get("direction") not in DIRECTIONS:
        return None
    widths, group_by, collapsed = body.get("widths", {}), body.get("group_by"), body.get("collapsed", [])
    titles = body.get("titles", {})
    return {
        "name": name,
        "shared": body.get("shared") is True,
        "mode": mode,
        "filters": dict(filters),
        "columns": found_columns,
        "sort": {"column": sort["column"], "direction": sort["direction"]},
        "widths": dict(widths) if isinstance(widths, dict) else {},
        "group_by": group_by if isinstance(group_by, str) and GROUP_RE.fullmatch(group_by) else None,
        "collapsed": [key for key in collapsed if isinstance(key, str)] if isinstance(collapsed, list) else [],
        "titles": {k: v for k, v in titles.items() if isinstance(v, str)} if isinstance(titles, dict) else {},
        "deleted": body.get("deleted") is True,
    }


def newest_views(events: Iterable[Mapping[str, Any] | None], same: Any) -> dict[str, dict[str, Any]]:
    """View ID -> `{owner_id, ...view}` from opened events in scope order: the first event of a `ref` names the owner,
    the newest fitting one by the owner wins (`same(a, b)`: two authors are the same person)."""
    owners: dict[str, str] = {}
    found: dict[str, dict[str, Any]] = {}
    newest_usable: dict[str, bool] = {}
    for opened in events:
        if opened is None:
            continue
        ref, author = str(opened["ref"]), str(opened["author"])
        owner = owners.setdefault(ref, author)
        if not same(author, owner):
            continue
        body = opened.get("body")
        view = stored_view(body) if isinstance(body, dict) else None
        # a version is changed from here only when its body fits the contract whole (`viewcheck.body_problem`): a key
        # outside it, a flag of another type or an unknown grouping would be dropped silently by the next version
        newest_usable[ref] = isinstance(body, dict) and view is not None and viewcheck.body_problem(body) is None
        if view is not None:
            found[ref] = {"owner_id": owner, **view}
    # the owner's newest event cannot be opened or does not fit: shown as it was, never changed from here
    return {ref: {**view, "locked": not newest_usable[ref]} for ref, view in found.items()}


def views(account: Account, org: str) -> dict[str, dict[str, Any]]:
    """Every view of the organization by ID, with `mine` (the user's own), deleted ones included."""
    state = account.org_log(org).state
    ring = account.keys(org)

    def person(principal: str) -> str | None:
        return state.acting(principal) if principal in state.principals else None

    def same(author: str, owner: str) -> bool:
        return author == owner or (person(author) is not None and person(author) == person(owner))

    items = new_kind_events(account, org, {"kinds": VIEW_KIND})
    opened = (open_item(account, org, (ORG, org), item, ring=ring) for item in items)
    # only `view.profile` events: a hub that answers another kind names no view and no owner
    found = newest_views((event for event in opened if event is None or event["kind"] == VIEW_KIND), same)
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
    keys = (
        "name",
        "shared",
        "mode",
        "owner_id",
        "mine",
        "filters",
        "columns",
        "sort",
        "widths",
        "group_by",
        "collapsed",
        "titles",
        "locked",
    )
    return {"view_id": view_id, **{key: view[key] for key in keys}}


def view_list(account: Account, org: str) -> dict[str, Any]:
    """`task view list`: the views listed for the user, by name."""
    shown = listed(views(account, uuid_argument(org)))
    rows = sorted(
        (_row(ref, view) for ref, view in shown.items()), key=lambda row: (folded(row["name"]), row["view_id"])
    )
    return {"org_id": org, "views": rows}


# --- the arguments of `task view save` ---


def parse_sort(text: str | None) -> dict[str, str]:
    """`--sort column:asc|desc` (default the latest activity first)."""
    if text is None:
        return dict(DEFAULT_SORT)
    column, _sep, direction = text.rpartition(":")
    if direction not in DIRECTIONS:
        raise invalid("sort_invalid")
    return {"column": checked_column(column), "direction": direction}


def parse_titles(given: Iterable[str]) -> dict[str, str]:
    """`--column-title KEY=TEXT` (repeatable): a column's display name, one line of at most 60 characters."""
    found: dict[str, str] = {}
    for item in given:
        column, sep, text = item.partition("=")
        if not sep or TITLE_RE.fullmatch(text.strip()) is None:
            raise invalid("column_title_invalid")
        found[checked_column(column.strip())] = text.strip()
    return found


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
        if not (pixels.isascii() and pixels.isdigit()) or not WIDTH_MIN <= int(pixels) <= WIDTH_MAX:
            raise invalid("width_invalid")
        found[checked_column(column)] = int(pixels)
    return found


def _bounds(spec: str, parse: Any) -> dict[str, Any]:
    """`a..b` (either side may be empty) or one value `a` (both bounds) as parsed bounds."""
    low, sep, high = spec.partition(RANGE)
    if not sep:
        high = low
    found = {"low": parse(low.strip()) if low.strip() else None, "high": parse(high.strip()) if high.strip() else None}
    if found["low"] is None and found["high"] is None:
        raise invalid("field_filter_invalid")
    return found


def _integer(text: str) -> int:
    """An integer bound of a field filter: ASCII digits with an optional sign (the web's `checkRange`; never `1_000`
    or other digits `int` takes), within the bounds of a stored integer."""
    if INTEGER_BOUND.fullmatch(text) is None:
        raise invalid("field_filter_invalid")
    value = int(text)
    if not customfields.fits({"type": "integer"}, value):
        raise invalid("field_filter_invalid")
    return value


def _date(text: str) -> str:
    if not customfields.fits({"type": "date"}, text):
        raise invalid("field_filter_invalid")
    return text


def _range_bound(kind: str, text: str) -> int | str:
    """One bound of a range filter: a task number (1 to 2^53 - 1) or a day `YYYY-MM-DD` (`range_invalid` otherwise)."""
    if kind != "number":
        if not customfields.fits({"type": "date"}, text):
            raise invalid("range_invalid")
        return text
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= NUMBER_MAX:
        raise invalid("range_invalid")
    return int(text)


def parse_range(kind: str, text: str) -> dict[str, Any]:
    """`--number-range MIN:MAX`, `--created FROM:TO` or `--activity FROM:TO` (`kind` of `RANGES`): either side may be
    empty, not both; both bounds included, the lower one not above the upper one (`range_invalid` otherwise)."""
    low, sep, high = text.strip().partition(":")
    if not sep or not (low.strip() or high.strip()):
        raise invalid("range_invalid")
    lower: Any = _range_bound(kind, low.strip()) if low.strip() else None
    upper: Any = _range_bound(kind, high.strip()) if high.strip() else None
    if lower is not None and upper is not None and lower > upper:
        raise invalid("range_invalid")
    return {name: bound for name, bound in zip(RANGES[kind], (lower, upper), strict=True) if bound is not None}


def field_filter(field: Mapping[str, Any], spec: str) -> dict[str, Any]:
    """The `view_field_filter` of `--field-filter <name>=<spec>`: `min..max` for an integer field, `from..to` for a
    date field (either side may be empty; one value is both), option labels separated by `;` for a choice field (any
    of them), yes/no/empty for a yes/no field, a text that the value contains for a text field."""
    kind = field["type"]
    if kind in ("integer", "date"):
        bounds = _bounds(spec, _integer if kind == "integer" else _date)
        # the lower bound above the upper one is refused, as `parse_range` and the web (`checkRange`) do
        if bounds["low"] is not None and bounds["high"] is not None and bounds["low"] > bounds["high"]:
            raise invalid("range_invalid")
        names = ("min", "max") if kind == "integer" else ("from", "to")
        pairs = zip(names, (bounds["low"], bounds["high"]), strict=True)
        return {name: value for name, value in pairs if value is not None}
    if kind in customfields.CHOICES:
        options = [customfields.find_option(field, part)["id"] for part in spec.split(";") if part.strip()]
        if not options:
            raise invalid("field_filter_invalid")
        return {"options": list(dict.fromkeys(options))}
    if kind == "bool":
        if folded(spec) == "empty":
            return {"bool": "empty"}
        flag = customfields.yes_no(spec)
        if flag is None:
            raise invalid("field_filter_invalid")
        return {"bool": "yes" if flag else "no"}
    text = spec.strip()
    if not customfields.fits({"type": "text"}, text):
        raise invalid("field_filter_invalid")
    return {"text": text}


def field_filters(account: Account, org: str, topic: str | None, given: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Field ID -> filter of `--field-filter <name>=<spec>` (the fields of the view's topic when it names one, else of
    every topic of the organization; a name two topics share is `field_ambiguous`)."""
    if not given:
        return {}
    defined = customfields.definitions(account, org)
    fields = defined.get(topic, []) if topic not in (None, tickets.NONE) else [f for fs in defined.values() for f in fs]
    found: dict[str, dict[str, Any]] = {}
    for name, spec in customfields.assignments(given):
        field = customfields.field_named(fields, name)
        found[field["id"]] = field_filter(field, spec)
    return found


def _ids(values: Sequence[str], known: Iterable[str], reason: str) -> list[str]:
    found = list(dict.fromkeys(uuid_argument(value) for value in values))
    if not set(found) <= set(known):
        raise invalid(reason)
    return found


def checked_filters(
    account: Account, org: str, given: Mapping[str, Any], *, topic: str | None = None
) -> dict[str, Any]:
    """The filters of `task view save` as the view stores them (`view_filters`; empty ones left out, labels and
    custom fields as IDs; `topic` the stored topic filter a field filter is named in when none is given)."""
    found: dict[str, Any] = {}
    if given.get("orgs"):
        found["orgs"] = _ids(given["orgs"], [str(o["org_id"]) for o in account.me()["orgs"]], "org_unknown")
    if given.get("workgroups"):
        places = found.get("orgs") or [org]
        known = [wg for place in places for wg in account.org_log(place).state.workgroups]
        found["workgroups"] = _ids(given["workgroups"], known, "wg_not_in_org")
    if given.get("state") is not None:
        if given["state"] not in TASK_STATES:
            raise invalid("state_invalid")
        found["state"] = given["state"]
    found.update(
        tickets.Filters(
            status=given.get("status"),
            urgency=given.get("urgency"),
            assignee=given.get("assignee"),
            topic=given.get("topic"),
            overview=given.get("overview"),
        ).query(account, org)
    )
    github = {key: str(given[key]) for key in ("github_org", "github_repo") if given.get(key)}
    tickets.checked_meta(github)  # the forms of `task.meta`
    found.update(github)
    if given.get("labels"):
        known_labels = labels.labels(account, org)
        found["labels"] = list(dict.fromkeys(labels.resolve(known_labels, name) for name in given["labels"]))
    fields = field_filters(account, org, found.get("topic", topic), given.get("fields") or [])
    if fields:
        found["fields"] = fields
    if given.get("mine"):
        found["mine"] = True
    # the one search; `title` (the title column's filter of an earlier version) is only read, never written (the web)
    if given.get("search"):
        text = str(given["search"]).strip()
        if SEARCH_RE.fullmatch(text) is None:
            raise invalid("search_invalid")
        found["search"] = text
    if given.get("not_unique"):
        found["not_unique"] = True
    found.update({kind: parse_range(kind, str(given[kind])) for kind in RANGES if given.get(kind)})
    return found


OPTIONAL = ("widths", "group_by", "collapsed", "titles")
"""The keys of a view's body that are left out while empty."""
CLEAR_FLAGS = {
    "filters": "clear_filters",
    "widths": "clear_widths",
    "group_by": "no_group_by",
    "collapsed": "clear_collapsed",
    "titles": "clear_titles",
}
"""The key of `OPTIONAL` (and the filters) each `task view save` flag drops from the stored view."""


def stored_body(view: Mapping[str, Any]) -> dict[str, Any]:
    """The body of a stored view as written again (a new version keeps everything it does not change; an old `title`
    filter as the search, `merged_filters`)."""
    body = {key: view[key] for key in ("name", "shared", "mode", "columns", "sort")}
    body["filters"] = merged_filters(view["filters"], {})
    return {**body, **{key: view[key] for key in OPTIONAL if view.get(key)}}


def own_view(account: Account, org: str, view: str) -> tuple[str, dict[str, Any]]:
    """The ID and the stored view of one of the user's own listed views: `view_not_owned` for another member's,
    `view_locked` when its newest event cannot be opened or does not fit (a new version would drop what it holds)."""
    found = views(account, uuid_argument(org))
    ref = find_view(listed(found), view)
    current = found[ref]
    if not current["mine"]:
        raise invalid("view_not_owned")
    if current["locked"]:
        raise invalid("view_locked")
    return ref, current


def fresh_own_view(account: Account, org: str, view: str) -> tuple[str, dict[str, Any]]:
    """`own_view` read past the command's read cache (`Account.fresh_reads`) right before a new version is built and
    written (ADR-455 section 2, concurrent writers): a version another writer saved meanwhile is the one the change
    starts from, never one read earlier in the command."""
    with account.fresh_reads():
        return own_view(account, org, view)


def check_name_free(account: Account, org: str, name: str, ref: str) -> None:
    """Refuses (`view_name_taken`) a name another of the user's own listed views already has (case-insensitive), read
    past the command's read cache right before the write: by name a view would no longer be found (`view_ambiguous`)."""
    with account.fresh_reads():
        found = listed(views(account, org))
    for other, view in found.items():
        if other != ref and view["mine"] and isinstance(view.get("name"), str) and folded(view["name"]) == folded(name):
            raise invalid("view_name_taken")


def _write(account: Account, org: str, ref: str, body: dict[str, Any]) -> dict[str, Any]:
    """Posts a version of the view; a body the contract refuses (a bound such as more than 20 labels or 20 field
    filters) is `view_invalid` with the key it names, and nothing is posted."""
    problem = viewcheck.body_problem(body)
    if problem is not None:
        raise PlatformError("invalid_argument", reason="view_invalid", key=problem)
    posted(account, seal(account, org, (ORG, org), VIEW_KIND, body, ref=ref))
    return {"org_id": org, "view_id": ref, **body}


def merged_filters(kept: Mapping[str, Any], given: Mapping[str, Any]) -> dict[str, Any]:
    """The filters of a new version (ADR-455 section 6: what is not given is kept): the stored ones with each given
    filter replacing that filter; a custom field filter replaces only that field's filter. A stored `title` (the title
    column's filter of an earlier version) is never written again: it becomes the search when none is set, as the web
    applies and saves such a view."""
    fields = {**(kept.get("fields") or {}), **(given.get("fields") or {})}
    old = {key: value for key, value in kept.items() if key != "title"}
    if kept.get("title") and not kept.get("search"):
        old["search"] = kept["title"]
    merged = {**old, **given}
    return {**merged, "fields": fields} if fields else merged


@dataclass(frozen=True)
class ViewChange:
    """What `task view save` was given (None or empty: not given, so a new version keeps the stored value)."""

    shared: bool = False
    mode: str | None = None
    filters: Mapping[str, Any] | None = None
    columns: str | None = None
    sort: str | None = None
    widths: tuple[str, ...] = ()
    group_by: str | None = None
    collapsed: tuple[str, ...] = ()
    titles: tuple[str, ...] = ()
    cleared: frozenset[str] = frozenset()
    """Of `OPTIONAL` and `filters`: the stored values a new version drops (`--clear-filters`, `--clear-widths`,
    `--no-group-by`, `--clear-collapsed`, `--clear-titles`)."""


def view_save(account: Account, org: str, name: str, change: ViewChange, view: str | None = None) -> dict[str, Any]:
    """`task view save`: a new view, or (with `view`) a new version of one of the user's own views that starts from
    the stored body and changes only what is given - each filter given replaces that filter, the others are kept
    (`merged_filters`); `group_by` as `--group-by` of the lists (a field of the view's topic filter), `collapsed` the
    keys of the groups shown closed, `titles` the columns' display names."""
    text = name.strip()
    if NAME_RE.fullmatch(text) is None:
        raise invalid("view_name_invalid")
    uuid_argument(org)
    # an existing view is read again right before its new version is built (`fresh_own_view`)
    ref, base = (uuid7(), {}) if view is None else fresh_own_view(account, org, view)
    stored = {key: value for key, value in stored_body(base).items() if key not in change.cleared} if base else {}
    kept: dict[str, Any] = stored.get("filters") or {}
    # a field filter is named among the fields of the topic the new version filters by (given, or kept)
    given = checked_filters(account, org, change.filters or {}, topic=kept.get("topic"))
    body: dict[str, Any] = {
        "name": text,
        "shared": change.shared or bool(stored.get("shared")),
        "mode": change.mode or stored.get("mode") or ("table" if change.columns is not None else "list"),
        "filters": merged_filters(kept, given),
        "columns": stored["columns"] if change.columns is None and base else parse_columns(change.columns),
        "sort": stored["sort"] if change.sort is None and base else parse_sort(change.sort),
    }
    if body["mode"] not in MODES:
        raise invalid("mode_invalid")
    how = grouping.grouping(account, [org], change.group_by, body["filters"].get("topic"))
    extra = {
        "widths": parse_widths(change.widths) or stored.get("widths"),
        "group_by": how.stored() if how is not None else stored.get("group_by"),
        "collapsed": grouping.checked_collapsed(change.collapsed) if change.collapsed else stored.get("collapsed"),
        "titles": parse_titles(change.titles) or stored.get("titles"),
    }
    if not base or folded(base["name"]) != folded(text):  # only a new name is checked, as in the web
        check_name_free(account, org, text, ref)
    return _write(account, org, ref, {**body, **{key: value for key, value in extra.items() if value}})


def view_rename(account: Account, org: str, view: str, name: str) -> dict[str, Any]:
    """`task view rename`: a new name of one of the user's own views, everything else kept."""
    text = name.strip()
    if NAME_RE.fullmatch(text) is None:
        raise invalid("view_name_invalid")
    ref, current = fresh_own_view(account, org, view)
    if folded(current["name"]) != folded(text):  # a change of case only keeps the name: not checked, as in the web
        check_name_free(account, org, text, ref)
    return _write(account, org, ref, {**stored_body(current), "name": text})


def view_share(account: Account, org: str, view: str, shared: bool) -> dict[str, Any]:
    """`task view share`: one of the user's own views listed for every member (or, `--private`, for the user only)."""
    ref, current = fresh_own_view(account, org, view)
    return _write(account, org, ref, {**stored_body(current), "shared": shared})


def view_delete(account: Account, org: str, view: str) -> dict[str, Any]:
    """`task view delete`: the user's own view, removed from every list."""
    ref, current = fresh_own_view(account, org, view)
    _write(account, org, ref, {**stored_body(current), "deleted": True})
    return {"org_id": org, "view_id": ref, "deleted": True}


# --- applying a view ---


def dashboard(org: str, view: Mapping[str, Any]) -> tuple[Dashboard, list[str]]:
    """The dashboard query of a view (its organization, or every organization when it names `orgs`, which are then
    applied to the rows) and the filters it ignores."""
    filters = view["filters"]
    ignored = sorted(key for key in filters if key not in FILTER_KEYS)
    overview = filters.get("overview")
    found = tickets.Filters(
        status=filters.get("status"),
        urgency=filters.get("urgency"),
        assignee=filters.get("assignee"),
        topic=filters.get("topic"),
        github_org=filters.get("github_org"),
        github_repo=filters.get("github_repo"),
        overview=overview.replace("_", "-") if isinstance(overview, str) else None,
    )
    query = Dashboard(
        org=None if filters.get("orgs") else org,
        state=filters.get("state"),
        mine=filters.get("mine") is True,
        # the one search (the web's field above the list or its title column's header); a view of an earlier version
        # may keep it as `title` (the title column's filter then), read as the search when no `search` is set
        search=str(filters.get("search") or filters.get("title") or ""),
        filters=None if found == tickets.Filters() else found,
        order=HUB_ORDERS.get(view["sort"]["column"], "activity"),
        details=True,
    )
    return query, ignored


value_matches = customfields.matches_rule
"""Whether a custom field value passes a `view_field_filter` (every key of it)."""


def local_day(value: object) -> str | None:
    """The day `YYYY-MM-DD` of a hub time in the local time zone (None for a missing or malformed time)."""
    if not isinstance(value, str):
        return None
    try:
        return parse_time(value).astimezone().date().isoformat()
    except CryptoError:
        return None


def within(value: Any, rule: object, names: tuple[str, str]) -> bool:
    """Whether `value` lies in a range filter `rule` (`names` its lower and upper bound; both included); a value
    without a value, or of another type than a bound, lies in none."""
    if not isinstance(rule, dict):
        return True
    low, high = rule.get(names[0]), rule.get(names[1])
    if value is None or isinstance(value, bool):
        return False
    try:
        return (low is None or low <= value) and (high is None or value <= high)
    except TypeError:
        return False


def in_ranges(row: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
    """Whether the row lies in the view's ranges: its number, the day it was created and the day of its last
    activity."""
    if not within(row.get("number"), filters.get("number"), RANGES["number"]):
        return False
    return all(
        within(local_day(row.get(column)), filters.get(kind), RANGES[kind]) for kind, column in RANGE_COLUMNS.items()
    )


def row_matches(row: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
    """The filters a view applies to the dashboard's rows here: organizations, workgroups, the ranges (number, created,
    activity), labels (every one) and custom fields (a row whose values are locked passes no field filter); "not
    unique" is applied by `view_apply`, an old `title` filter is the search of the dashboard (`dashboard`)."""
    if (filters.get("orgs") and row.get("org_id") not in filters["orgs"]) or not in_ranges(row, filters):
        return False
    if filters.get("workgroups") and row.get("wg_id") not in filters["workgroups"]:
        return False
    if not set(filters.get("labels") or []) <= set(row.get("labels", [])):
        return False
    rules = filters.get("fields") or {}
    if rules and row.get("fields_locked"):
        return False
    values = row.get("values", {})
    return all(value_matches(rule, values.get(field)) for field, rule in rules.items() if isinstance(rule, dict))


def org_names(account: Account, orgs: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Organization ID -> its people, labels and field definitions (each organization read once): a row is named by
    the organization it belongs to."""
    found: dict[str, dict[str, Any]] = {}
    for org in dict.fromkeys(orgs):
        defined = customfields.definitions(account, org)
        found[org] = {
            "people": tickets.person_names(account, org),
            "labels": labels.labels(account, org),
            "fields": {field["id"]: field for fields in defined.values() for field in fields},
        }
    return found


def cell(row: Mapping[str, Any], column: str, by_org: Mapping[str, Mapping[str, Any]]) -> object:
    """The value of `column` for a dashboard row (`by_org`: per organization its people, labels and field
    definitions; the row's own organization names it)."""
    if column in ROW_KEYS:
        return row.get(ROW_KEYS[column])
    names = by_org.get(str(row.get("org_id")), EMPTY_NAMES)
    if column == "assignee":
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
    """A key that orders the values of one column: numbers, then texts (any case: `customfields.folded`, the one rule of
    case of both clients; then by code point, as the web sorts), lists by their joined text."""
    if isinstance(value, bool):
        return (0, int(value))
    if isinstance(value, int | float):
        return (0, value)
    if isinstance(value, list):
        return (1, folded(", ".join(str(item) for item in value)))
    return (1, folded(str(value)))


def projected(
    rows: list[dict[str, Any]], view: Mapping[str, Any], names: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The rows as the view's columns, in its sort (empty values last), each with the task's link `url` the dashboard
    row carries (`sessions.task_overview`, `agent_platform.weblinks`); `names` per organization (`org_names`)."""
    shown = [
        {
            "task_id": row["task_id"],
            "url": row.get("url"),
            **{column: cell(row, column, names) for column in view["columns"]},
        }
        for row in rows
    ]
    sort = view["sort"]
    ranks = RANKS.get(sort["column"], ())
    keyed = [
        (ranks.index(value) if value in ranks else value, item)
        for value, item in ((cell(row, sort["column"], names), item) for row, item in zip(rows, shown, strict=True))
    ]
    present = [pair for pair in keyed if pair[0] is not None and pair[0] != []]
    empty = [item for value, item in keyed if value is None or value == []]
    present.sort(key=lambda pair: sort_key(pair[0]), reverse=sort["direction"] == "desc")
    return [item for _value, item in present] + empty


def not_unique(account: Account, rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The rows whose unique text another task of their topic holds too (per organization, each topic read once), and
    how far that could be checked: `complete` and `unchecked` (`tickets.RowFilter.checked`), never a failure."""
    doubled: set[str] = set()
    unchecked: set[str] = set()
    complete = True
    for org in dict.fromkeys(str(row.get("org_id")) for row in rows):
        topics = {str(row["topic_id"]) for row in rows if row.get("topic_id") and str(row.get("org_id")) == org}
        scan = tickets.RowFilter(None, {}, True)
        doubled |= scan.doubled_tasks(account, org, topics)
        unchecked |= scan.unchecked
        complete = complete and scan.complete
    kept = [row for row in rows if row.get("task_id") in doubled]
    return kept, {"complete": complete and not unchecked, "unchecked": len(unchecked)}


def applied_here(view: Mapping[str, Any]) -> list[str]:
    """What applying the view does here on the rows the hub listed: `filter` (a filter of `LOCAL_FILTERS`) and `sort`
    (a sort column without a hub order, or an ascending one: the hub lists the newest, latest or most urgent first)."""
    found = []
    if any(view["filters"].get(key) for key in LOCAL_FILTERS):
        found.append("filter")
    sort = view["sort"]
    if sort["column"] not in HUB_ORDERS or sort["direction"] != "desc":
        found.append("sort")
    return found


def view_apply(account: Account, org: str, view: str) -> dict[str, Any]:
    """`task view apply` (module docstring): it only reads, so every source (the logs, names, definitions, labels,
    the task pages and their `task.fields`) is asked once (`Account.cached_reads`)."""
    with account.cached_reads():
        return _applied(account, org, view)


def _applied(account: Account, org: str, view: str) -> dict[str, Any]:
    found = listed(views(account, uuid_argument(org)))
    ref = find_view(found, view)
    chosen = found[ref]
    query, ignored = dashboard(org, chosen)
    filters = chosen["filters"]
    result = task_overview(account, query)
    rows = [row for row in result["tasks"] if row_matches(row, chosen["filters"])]
    checked: dict[str, Any] = {}
    if chosen["filters"].get("not_unique") is True:
        rows, checked = not_unique(account, rows)
    names = org_names(account, [org, *(str(row.get("org_id")) for row in rows)])
    shown = projected(rows, chosen, names)
    answer: dict[str, Any] = {
        "org_id": org,
        "view": _row(ref, chosen),
        "columns": chosen["columns"],
        # the counters of exactly the view's organizations and workgroups, as the web client counts them (rule E-58)
        "counts": view_counts(account, query, filters.get("orgs") or [], filters.get("workgroups") or []),
        "rows": shown,
        # "not unique" that could not check every task of a topic makes the answer incomplete too (`unchecked`)
        "complete": result["complete"] and checked.get("complete", True),
        **({"unchecked": checked["unchecked"]} if checked else {}),
        "read": result["read"],
        "ignored_filters": ignored,
        "collapsed": chosen["collapsed"],
        "titles": {column: chosen["titles"].get(column, column) for column in chosen["columns"]},
    }
    here = applied_here(chosen)
    if not result["complete"] and here:
        answer["cut"] = {"applied_here": here, "note": CUT_NOTE}
    how = grouping.fitting(account, result["organizations"], chosen["group_by"], chosen["filters"].get("topic"))
    if how is None:
        return answer
    # the groups of the view's rows in its sort, each row as the view's columns
    by_id = {row["task_id"]: row for row in rows}
    items = {item["task_id"]: item for item in shown}
    ordered = grouping.groups(account, [by_id[item["task_id"]] for item in shown], how)
    groups = [{**group, "rows": [items[row["task_id"]] for row in group["rows"]]} for group in ordered]
    return {**answer, "group_by": how.stored(), "groups": groups}


# --- commands ---


def _filters(args: Any) -> dict[str, Any]:
    return {
        "orgs": args.filter_org or [],
        "workgroups": args.wg or [],
        "state": args.state,
        "overview": args.overview,
        "status": args.status,
        "urgency": args.urgency,
        "assignee": args.assignee,
        "topic": args.topic,
        "github_org": args.github_org,
        "github_repo": args.repo,
        "labels": args.label or [],
        "fields": args.field_filter or [],
        "mine": args.mine,
        "search": args.search,
        "not_unique": args.not_unique,
        "number": args.number_range,
        "created": args.created,
        "activity": args.activity,
    }


def _save(account: Account, args: Any, context: Context) -> dict[str, Any]:
    change = ViewChange(
        shared=args.shared,
        mode=args.mode,
        filters=_filters(args),
        columns=args.columns,
        sort=args.sort,
        widths=tuple(args.width or ()),
        group_by=args.group_by,
        collapsed=tuple(args.collapsed or ()),
        titles=tuple(args.column_title or ()),
        cleared=frozenset(key for key, flag in CLEAR_FLAGS.items() if getattr(args, flag)),
    )
    return view_save(account, args.org, args.name, change, args.view)


def _rename(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_rename(account, args.org, args.view, args.name)


def _share(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_share(account, args.org, args.view, not args.private)


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_list(account, args.org)


def _apply(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_apply(account, args.org, args.view)


def _delete(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return view_delete(account, args.org, args.view)


def _layout_arguments(sub: Any) -> None:
    """The options of `task view save` for display names, grouping and closed groups, each with its clearing flag."""
    titles = sub.add_mutually_exclusive_group()
    titles.add_argument(
        "--column-title",
        action="append",
        metavar="KEY=TEXT",
        help="a column's display name (at most 60 characters), repeatable",
    )
    titles.add_argument("--clear-titles", action="store_true", help="drop the stored display names (with --view)")
    group_by = sub.add_mutually_exclusive_group()
    group_by.add_argument(
        "--group-by",
        metavar="GROUP",
        help="topic, label, status, urgency, assignee or field:<name> (a single choice field of --topic)",
    )
    group_by.add_argument("--no-group-by", action="store_true", help="drop the stored grouping (with --view)")
    collapsed = sub.add_mutually_exclusive_group()
    collapsed.add_argument(
        "--collapsed",
        action="append",
        metavar="KEY",
        help="a group shown closed: a status or urgency code, a topic, label, person or option ID, or none; repeatable",
    )
    collapsed.add_argument("--clear-collapsed", action="store_true", help="drop the stored closed groups (with --view)")


def register(tree: Tree) -> None:
    tasks = tree.group("task", "tasks (sealed and opened on this computer)")
    group = tree.group("view", "saved views of the task dashboard (ADR-455)", tasks)
    sub = tree.command(
        group,
        "save",
        Account.reading(_save),
        "save the dashboard's filters, columns and sort as a view (private, or shared with the organization)",
        writes=True,
        example='agent-platform task view save --org <org_id> --name "Security" --shared --topic <topic_id>'
        " --sort number:asc",
        words="ansicht speichern tabelle spalten filter sortierung teilen view save table columns filter sort share",
        then="agent-platform task view apply --org <org_id> --view Security",
    )
    sub.add_argument("--org", required=True, help="the organization that keeps the view")
    sub.add_argument("--name", required=True, help="one line, at most 100 characters")
    sub.add_argument(
        "--view",
        help="a new version of this view of the user's own (its ID or name): what is not given is kept - each filter "
        "given replaces only that filter",
    )
    sub.add_argument(
        "--clear-filters", action="store_true", help="drop the stored filters (with --view); filters given are kept"
    )
    sub.add_argument("--shared", action="store_true", help="list it for every member (default only for the user)")
    sub.add_argument("--mode", choices=MODES, help="list, table or board (default table when --columns is given)")
    sub.add_argument("--columns", help=f"column keys, comma-separated: {', '.join(COLUMNS)}, field:<field_id>")
    sub.add_argument("--sort", help="column:asc or column:desc (default activity:desc)")
    widths = sub.add_mutually_exclusive_group()
    widths.add_argument(
        "--width", action="append", metavar="COLUMN=PIXELS", help="a column's width (20-2000), repeatable"
    )
    widths.add_argument("--clear-widths", action="store_true", help="drop the stored widths (with --view)")
    sub.add_argument("--filter-org", action="append", metavar="ORG_ID", help="only these organizations, repeatable")
    sub.add_argument("--wg", action="append", metavar="WG_ID", help="only these workgroups, repeatable")
    sub.add_argument("--state", choices=TASK_STATES)
    sub.add_argument("--overview", choices=tickets.OVERVIEWS, help=OVERVIEW_HELP)
    sub.add_argument("--status", choices=tickets.STATUSES)
    sub.add_argument("--urgency", choices=tickets.URGENCIES)
    sub.add_argument("--assignee", help="a user ID, me, or none")
    sub.add_argument("--topic", help="a topic ID, or none")
    sub.add_argument("--github-org")
    sub.add_argument("--repo", help="owner/name")
    sub.add_argument("--label", action="append", help="a label's name or ID, repeatable (tasks with every one of them)")
    sub.add_argument(
        "--field-filter",
        action="append",
        metavar="NAME=SPEC",
        help="a custom field: min..max, from..to, option;option, yes|no|empty or a text; repeatable",
    )
    sub.add_argument("--mine", action="store_true", help="only tasks the user created or is assigned to")
    sub.add_argument("--search", help="part of the title: the view's one title filter")
    sub.add_argument(
        "--not-unique", action="store_true", help="only tasks whose unique field's value another task holds too"
    )
    sub.add_argument(
        "--number-range", metavar="MIN:MAX", help="only task numbers in this range (either side may be empty)"
    )
    sub.add_argument("--created", metavar="FROM:TO", help="only tasks created on these days, YYYY-MM-DD (either side)")
    sub.add_argument(
        "--activity", metavar="FROM:TO", help="only tasks last active on these days, YYYY-MM-DD (either side)"
    )
    _layout_arguments(sub)
    sub = tree.command(
        group,
        "list",
        Account.reading(_list),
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
        Account.reading(_delete),
        "delete one of the user's own saved views",
        writes=True,
        example="agent-platform task view delete --org <org_id> --view Security",
        words="ansicht löschen entfernen delete remove view",
        then="agent-platform task view list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--view", required=True, help="the view's ID or name")
    sub = tree.command(
        group,
        "rename",
        Account.reading(_rename),
        "give one of the user's own saved views a new name (everything else stays)",
        writes=True,
        example='agent-platform task view rename --org <org_id> --view Security --name "Security list"',
        words="ansicht umbenennen name ändern rename view",
        then="agent-platform task view list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--view", required=True, help="the view's ID or name")
    sub.add_argument("--name", required=True, help="one line, at most 100 characters")
    sub = tree.command(
        group,
        "share",
        Account.reading(_share),
        "list one of the user's own saved views for every member, or (--private) for the user only",
        writes=True,
        example="agent-platform task view share --org <org_id> --view Security",
        words="ansicht teilen freigeben privat share view private",
        then="agent-platform task view list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--view", required=True, help="the view's ID or name")
    sub.add_argument("--private", action="store_true", help="list it for the user only again")
