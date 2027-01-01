"""The contract of a saved view's body in the agent tool (`body_view_profile` and `view_filters` of
`contracts/events/objects.json`, ADR-455 section 6): one copy of its forms and bounds, as the other bodies of the tool
are checked (`credentials.valid_body`).

- `filters_fit` checks the filters of a view: every key's form and bound; with `strict` (a body this tool writes) no key
  outside the contract, without it (a body another, newer client wrote) a key this tool does not know is left to the
  caller (`ignored_filters`).
- `body_problem` names the first key of a body this tool is about to write that the contract refuses (None: it fits),
  so a view is never posted that a reader would refuse.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from agent_platform import customfields, tickets
from agent_platform.sessions import TASK_STATES
from agent_runner.crypto.ids import is_uuid7

OVERVIEWS = ("working", "pending", "unknown", "waiting", "no_agent", *tickets.SITUATIONS)
"""`view_filters.overview`: the overviews of the open tasks or one of their finer situations (HOT-53)."""
LINE_200 = re.compile("[^\r\n]{1,200}")
LINE_60 = re.compile("[^\r\n]{1,60}")
LINE_100 = re.compile("[^\r\n]{1,100}")
FIELD_KEY = "field:[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
COLUMN_RE = re.compile(
    f"(number|title|status|urgency|assignee|topic|github_org|github_repo|labels|workgroup|created|activity|{FIELD_KEY})"
)
GROUP_RE = re.compile(f"(topic|labels|status|urgency|assignee|{FIELD_KEY})")
GROUP_KEYS = (*tickets.STATUSES, *tickets.URGENCIES, "none")
NUMBER_MAX = 2**53 - 1
ID_LISTS = {"orgs": 100, "workgroups": 100, "labels": 20}
"""The ID lists of `view_filters` and their `maxItems`."""
FIELDS_MAX = 20
"""`view_filters.fields`: at most this many field filters, so the largest view stays below `max_ct_bytes`."""
OPTIONS_MAX = customfields.OPTIONS_MAX
FILTER_TEXT_RE = LINE_200
"""`view_field_filter.text`: 1-200 characters on one line, as the title search."""
COLUMNS_MAX = 100
COLLAPSED_MAX = 200
WIDTH_MIN, WIDTH_MAX = 20, 2000
BODY_KEYS = {
    "name",
    "shared",
    "mode",
    "filters",
    "columns",
    "sort",
    "widths",
    "deleted",
    "titles",
    "group_by",
    "collapsed",
}


def _integer(value: object) -> bool:
    return type(value) is int and abs(value) <= NUMBER_MAX


def _date(value: object) -> bool:
    return isinstance(value, str) and customfields.fits({"type": "date"}, value)


def _ids(value: object, most: int) -> bool:
    return isinstance(value, list) and len(value) <= most and all(is_uuid7(item) for item in value)


def _id_or_none(value: object) -> bool:
    return value == "none" or is_uuid7(value)


def _line(pattern: re.Pattern[str]) -> Callable[[object], bool]:
    return lambda value: isinstance(value, str) and pattern.fullmatch(value) is not None


def field_filter_fits(rule: object) -> bool:
    """`view_field_filter`: at least one of min/max (integers), from/to (dates), options (1-50 IDs, the options a
    field has at most), bool (yes/no/empty), text (1-200 characters on one line, as the title search), and nothing
    else."""
    checks: dict[str, Callable[[object], bool]] = {
        "min": _integer,
        "max": _integer,
        "from": _date,
        "to": _date,
        "options": lambda value: _ids(value, OPTIONS_MAX) and bool(value),
        "bool": lambda value: value in ("yes", "no", "empty"),
        "text": _line(FILTER_TEXT_RE),
    }
    return isinstance(rule, dict) and bool(rule) and all(key in checks and checks[key](rule[key]) for key in rule)


def range_fits(rule: object, names: tuple[str, str], bound: Callable[[object], bool]) -> bool:
    """`view_number_range`/`view_date_range`: one or both bounds, nothing else."""
    return isinstance(rule, dict) and bool(rule) and all(key in names and bound(rule[key]) for key in rule)


def _number(value: object) -> bool:
    return _integer(value) and isinstance(value, int) and value >= 1


FILTER_CHECKS: dict[str, Callable[[object], bool]] = {
    "orgs": lambda value: _ids(value, ID_LISTS["orgs"]),
    "workgroups": lambda value: _ids(value, ID_LISTS["workgroups"]),
    "labels": lambda value: _ids(value, ID_LISTS["labels"]),
    "state": lambda value: value in TASK_STATES,
    "overview": lambda value: value in OVERVIEWS,
    "status": lambda value: value in tickets.STATUSES,
    "urgency": lambda value: value in tickets.URGENCIES,
    "assignee": _id_or_none,
    "topic": _id_or_none,
    "github_org": lambda value: isinstance(value, str) and tickets.GITHUB_ORG_RE.fullmatch(value) is not None,
    "github_repo": lambda value: isinstance(value, str) and tickets.GITHUB_REPO_RE.fullmatch(value) is not None,
    "fields": lambda value: (
        isinstance(value, dict)
        and len(value) <= FIELDS_MAX
        and all(is_uuid7(key) and field_filter_fits(rule) for key, rule in value.items())
    ),
    "mine": lambda value: isinstance(value, bool),
    "search": _line(LINE_200),
    "title": _line(LINE_200),
    "not_unique": lambda value: value is True,
    "number": lambda value: range_fits(value, ("min", "max"), _number),
    "created": lambda value: range_fits(value, ("from", "to"), _date),
    "activity": lambda value: range_fits(value, ("from", "to"), _date),
}


def filter_problem(filters: object, strict: bool) -> str | None:
    """The first key of the filters the contract refuses (`filters` itself when it is no object); None when they fit.
    Without `strict` a key the contract does not know is left to the caller."""
    if not isinstance(filters, dict):
        return "filters"
    for key, value in filters.items():
        check = FILTER_CHECKS.get(key)
        if (check is None and strict) or (check is not None and not check(value)):
            return f"filters.{key}"
    return None


def filters_fit(filters: object, strict: bool = False) -> bool:
    return filter_problem(filters, strict) is None


def _columns(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) <= COLUMNS_MAX
        and len(set(map(str, value))) == len(value)
        and all(_line(COLUMN_RE)(column) for column in value)
    )


def _keyed(value: object, most: int, check: Callable[[object], bool]) -> bool:
    return (
        isinstance(value, dict)
        and len(value) <= most
        and all(_line(COLUMN_RE)(key) and check(item) for key, item in value.items())
    )


BODY_CHECKS: dict[str, Callable[[object], bool]] = {
    "name": _line(LINE_100),
    "shared": lambda value: isinstance(value, bool),
    "mode": lambda value: value in ("list", "table", "board"),
    "columns": _columns,
    "sort": lambda value: (
        isinstance(value, dict)
        and set(value) == {"column", "direction"}
        and _line(COLUMN_RE)(value["column"])
        and value["direction"] in ("asc", "desc")
    ),
    "widths": lambda value: _keyed(value, COLUMNS_MAX, lambda px: type(px) is int and WIDTH_MIN <= px <= WIDTH_MAX),
    "titles": lambda value: _keyed(value, COLUMNS_MAX, _line(LINE_60)),
    "deleted": lambda value: isinstance(value, bool),
    "group_by": _line(GROUP_RE),
    "collapsed": lambda value: (
        isinstance(value, list)
        and len(value) <= COLLAPSED_MAX
        and all(key in GROUP_KEYS or is_uuid7(key) for key in value)
    ),
}


def body_problem(body: Mapping[str, Any]) -> str | None:
    """The first key of a view body this tool writes that `body_view_profile` refuses (None when it fits)."""
    for key in ("name", "shared", "mode", "filters", "columns", "sort"):
        if key not in body:
            return key
    for key, value in body.items():
        if key == "filters":
            problem = filter_problem(value, strict=True)
            if problem is not None:
                return problem
        elif key not in BODY_KEYS or not BODY_CHECKS[key](value):
            return key
    return None
