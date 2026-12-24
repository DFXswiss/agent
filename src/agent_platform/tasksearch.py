"""The query language in the agent tool (ADR-906 section 6; work package WM-10): `task search` and the saved
filters `task filter save|list|rename|share|delete`.

`task search --org <org> | --wg <wg> --query "<text>"` (or `--filter <saved filter>`):

1. parses the text (`agent_platform.taskquery`), resolves every name to its ID through the sealed profiles of the
   organization and splits the query (`agent_platform.queryplan`);
2. sends the hub part - a tree of IDs, codes, numbers and dates, never the text - as the filter `query` of the
   existing task list of each readable workgroup, with `tz`, the time zone of the machine the tool runs on
   (`agent_platform.querydays.machine_zone`, or `--tz`), for the days of the query;
3. evaluates the client part - predicates over the title, the description, labels, the repository and custom fields,
   and every predicate of a part that mixes both kinds under `OR` or `NOT` - over the rows the hub answered, in the
   bounded scan of the lists (ADR-086: at most `sessions.OVERVIEW_PAGES` pages per workgroup), with the same zone.

Every task of the answer carries its link `url` (`agent_platform.weblinks`).
The answer says which side did what: `plan` holds the hub's tree and whether a client part exists, `tz` the zone.
`count` is the hub's count of the result (`GET /v1/orgs/{org}/tasks/counts` with the same `query` and `tz`,
`source: "hub"`) for a query without a client part - with `--group-by <hub field>` also the hub's `groups`; while the
hub counts the tasks again, `{"source": "hub", "counting": {"reason": "building"|"marked"}}` and no `total`
(`_hub_count`) - and
otherwise the number of rows the client matched among those it scanned (`source: "scan"`, with `scanned`, `locked`
and `complete`): that number says how far the client searched and never stands for a figure of the hub (ADR-906
section 14, D-906-11, case 1). `locked` is the number of scanned rows the search passed over because a field the
query reads is locked for the reader (`queryplan.passed_over`): what can be opened does not say whether such a row
belongs to the result, so with `locked` above 0 the result may lack rows. The hub has no default filter today, so
the same query selects the same rows in every client of it (whether a later default of the hub applies to a query
is the open decision D-906-12 of ADR-906).

A saved filter is a sealed org-scope `filter.profile` event (`body_filter_profile` of `contracts/events/objects.json`)
with the filter ID as `ref` and the body `{name, shared, query, deleted?}`: owned by its author - the first event of a
`ref` names the owner, the newest fitting event of the owner wins -, listed for its owner only or, `shared`, for every
member, and removed from the lists by `deleted: true` in a newer version; every version stays stored (KONZEPT E-66).
The text is stored, not the tree: names are resolved when the filter is run.

No query is parsed on a device: these commands are the user's client of the hub (ADR-906 section 6).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from agent_platform import (
    customfields,
    issuetypes,
    labels,
    querydays,
    queryplan,
    sessions,
    taskquery,
    tickets,
    weblinks,
    work,
    workflows,
)
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid, new_kind_events, posted
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, rows_of, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.queryplan import folded
from agent_platform.reader import scope_events
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import ORG, WG

FILTER_KIND = "filter.profile"
NAME_RE = re.compile("[^\r\n]{1,100}")
QUERY_MAX = taskquery.MAX_TEXT
TREE_MAX = 8192
"""The most characters of the hub's parameter `query` (`agent_hub.tasks.query.MAX_TEXT`)."""
BODY_KEYS = frozenset({"name", "shared", "query", "deleted"})
SHOWN = ("task_id", "number", "wg_id", "state", "status", "urgency", "assignee_id", "topic_id")
TIMES = ("created_at", "last_activity_at", "closed_at")


def query_error(problem: str, **where: object) -> PlatformError:
    """A text that is no query, or one that cannot be resolved or split: `query_invalid` with `problem`, a code of
    `taskquery.CODES` or `queryplan.CODES`, and its place (`position` in the text, or the `field` it concerns)."""
    return PlatformError("invalid_argument", reason="query_invalid", problem=problem, **where)


def parsed(text: str) -> dict[str, Any]:
    """The tree of a query text (`query_invalid` with the parser's code and position otherwise)."""
    try:
        return taskquery.parse(text)
    except taskquery.QueryError as error:
        raise query_error(error.code, position=error.position) from None


class _OnDemand(Mapping[str, Mapping[str, str]]):
    """Tables of names of which some are read only when a query names a value of them (`later`): the names of the
    statuses and resolutions of work management (`agent_platform.workflows`) cost a request per live workflow, and a
    query that names none of them asks nothing of them."""

    def __init__(self, ready: Mapping[str, Mapping[str, str]], later: Mapping[str, Callable[[], Mapping[str, str]]]):
        self._tables = dict(ready)
        self._later = later

    def __getitem__(self, key: str) -> Mapping[str, str]:
        if key not in self._tables:
            self._tables[key] = self._later[key]()
        return self._tables[key]

    def __iter__(self) -> Iterator[str]:
        return iter({**self._later, **self._tables})

    def __len__(self) -> int:
        return len({**self._later, **self._tables})


def names_of(account: Account, org: str, keys: Sequence[str] = ()) -> queryplan.Names:
    """The names of the organization a query is resolved with, from its sealed profiles; `keys` are the keys the
    query writes (`SEC-12`), resolved to their tasks only when a clause asks for them (ADR-906 section 2)."""
    tables = {
        "workgroups": account.names(org).workgroups,
        "topics": tickets.topics(account, org),
        "people": tickets.person_names(account, org),
        "labels": {label: str(found["name"]) for label, found in labels.labels(account, org).items()},
    }
    later = {
        "statuses": lambda: workflows.status_names(account, org),
        "resolutions": lambda: workflows.resolution_names(account, org),
        "types": lambda: issuetypes.type_names(account, org),
        "tasks": lambda: issuetypes.task_keys(account, org, keys),
    }
    return queryplan.Names(_OnDemand(tables, later), customfields.definitions(account, org))


def planned(account: Account, org: str, text: str) -> queryplan.Plan:
    """The split query of a text for the organization (`query_invalid` otherwise)."""
    tree = parsed(text)
    try:
        return queryplan.split(queryplan.resolve(tree, names_of(account, org, written_keys(tree))))
    except queryplan.PlanError as error:
        raise query_error(error.code, field=error.name) from None


def written_keys(node: object) -> list[str]:
    """Every key a parsed tree writes (`{"key": "SEC-12"}`), each once, in their order."""
    found: list[str] = []
    if isinstance(node, Mapping):
        if isinstance(node.get("key"), str) and set(node) == {"key"}:
            found.append(str(node["key"]))
        for value in node.values():
            found += written_keys(value)
    elif isinstance(node, list):
        for value in node:
            found += written_keys(value)
    return list(dict.fromkeys(found))


def tree_text(tree: Mapping[str, Any]) -> str:
    """The parameter `query` of a hub tree (`query_too_large` when it outgrows the hub's bound)."""
    text = json.dumps(tree, separators=(",", ":"), ensure_ascii=False)
    if len(text) > TREE_MAX:
        raise invalid("query_too_large")
    return text


def zone_name(given: str | None) -> str:
    """The time zone a query is asked for: `--tz`, else the machine's (`tz_invalid` for a name out of form or one
    the zone database of this machine does not list; a name it lists and the hub does not: `_unlisted`)."""
    if given is None:
        return querydays.machine_zone()
    if querydays.zone_of(given) is None:
        raise invalid("tz_invalid")
    return given


def _hub_params(plan: queryplan.Plan, zone: str, *, order: bool = True) -> dict[str, str]:
    """`query` and `tz` of a request for the hub part (no `query` when the hub part is empty)."""
    tree = plan.hub if order else {key: value for key, value in plan.hub.items() if key != "order"}
    return {**({"query": tree_text(tree)} if tree else {}), "tz": zone}


def _wg_rows(
    account: Account, wg: str, params: Mapping[str, str], state: str | None, reading: sessions.Reading
) -> list[dict[str, Any]]:
    """The rows of a workgroup's list for the hub part, page by page (at most `sessions.OVERVIEW_PAGES`; a further
    page makes the reading incomplete). The request names no `order` when the tree has one."""
    rows: list[dict[str, Any]] = []
    before: dict[str, str] = {}
    hub_order = "order" in json.loads(params.get("query", "{}"))
    base = {"limit": str(sessions.TASK_PAGE), **({} if hub_order else {"order": "activity"}), **params}
    if state is not None:
        base["state"] = state
    for _page in range(sessions.OVERVIEW_PAGES):
        answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/tasks?{urlencode({**base, **before})}")
        found = [row for row in rows_of(answer, "tasks") if row.get("wg_id") == wg]
        if any(queryplan.row_problem(row) is not None for row in found):
            # a value of another kind than its field (a hub of another version): never compared or ordered
            raise unverified("response_invalid")
        rows += found
        reading.read += len(found)
        following = answer.get("next_before")
        if not isinstance(following, str):
            return rows
        before = {"before": following}
    reading.complete = False
    return rows


TICKET_KEYS = {"title": "title", "description": "description", "github_repo": "repository", "github_org": "github_org"}
"""The fields of a ticket (`tickets.META_FIELDS`) and the keys the evaluator reads them by."""


def ticket_fields(events: Iterable[Mapping[str, Any] | None]) -> dict[str, dict[str, Any]]:
    """Task ID -> per field of its ticket the text or `queryplan.LOCKED`, from opened `task.meta` events in scope
    order - the reading of a query, which must not take an unknown field for an empty one. A ticket is built field
    by field: each field from the newest event that carries a text for it (`tickets.newest_meta`). An event sealed
    under a key this user does not hold could carry any field, so from it on every field is locked until a newer
    readable event carries a text for it; a field no event of the task could carry is absent (no value). An event
    that does not verify (None) is no event of the task."""
    found: dict[str, dict[str, Any]] = {}
    for opened in events:
        if opened is None:
            continue
        held = found.setdefault(str(opened["task"]), {})
        if opened.get("locked") is True:
            held.update(dict.fromkeys(TICKET_KEYS, queryplan.LOCKED))
            continue
        body = opened.get("body")
        carried = body if isinstance(body, dict) else {}
        held.update({name: carried[name] for name in TICKET_KEYS if isinstance(carried.get(name), str)})
    return found


def _opened_tickets(account: Account, org: str, wg: str) -> list[dict[str, Any] | None]:
    """The opened `task.meta` events of the workgroup in scope order (None: one that does not verify)."""
    ring = account.keys(org)
    items = scope_events(account, wg, {"kinds": "task.meta"})
    return [open_item(account, org, (WG, wg), item, ring=ring) for item in items]


def _items(account: Account, org: str, wg: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows of a workgroup as the evaluator reads them: each with its opened sealed values, and with what
    could not be opened named as locked, never left empty: `meta_locked` lists the fields of the ticket that are
    locked (`ticket_fields`: a `task.meta` under a key this user does not hold is newer than the newest readable
    text of the field) and `locked` says it of the labels and custom field values together (`customfields.Values`:
    the newest `task.fields`, which replaces the earlier ones whole, is under such a key or does not fit the
    contract). An event that does not verify is no event of the task, in both."""
    tickets_of = ticket_fields(_opened_tickets(account, org, wg))
    stored = customfields.Values(account, org, wg, bulk=True).of(str(row.get("task_id")) for row in rows)
    found = []
    for row in rows:
        task = str(row.get("task_id"))
        ticket, held = tickets_of.get(task, {}), stored[task]
        sealed = {
            **{
                key: (ticket.get(name) if isinstance(ticket.get(name), str) else None) or None
                for name, key in TICKET_KEYS.items()
            },
            "labels": held.labels,
            "values": held.values,
            "locked": held.locked,
            "meta_locked": sorted(key for name, key in TICKET_KEYS.items() if ticket.get(name) is queryplan.LOCKED),
        }
        found.append({"row": row, "sealed": sealed})
    return found


def _shown(account: Account, org: str, item: Mapping[str, Any]) -> dict[str, Any]:
    """A task of the answer, with its link `url` (`weblinks`). `meta_locked` true says that a field of the ticket -
    title, description, repository or GitHub organization - is locked: a null `title` is then unknown or missing, and
    a search over those fields may have passed the task over; `fields_locked` says that the labels and custom field
    values are locked (the key of the other task lists), `labels` is then empty because they are unknown."""
    row, sealed = item["row"], item["sealed"]
    return {
        **{key: row.get(key) for key in SHOWN},
        **weblinks.linked(account, org, row),
        "title": sealed["title"],
        "meta_locked": bool(sealed["meta_locked"]),
        "labels": sealed["labels"],
        "fields_locked": sealed["locked"],
        **{key: row.get(key) for key in TIMES},
    }


def _hub_count(
    account: Account,
    org: str,
    wg: str | None,
    plan: queryplan.Plan,
    *,
    zone: str,
    state: str | None,
    group: str | None,
) -> dict[str, Any]:
    """The hub's count of a query without a client part: `total`, and `groups` with `--group-by`; while the hub counts
    the tasks again and answers no figure (`counting`, contracts/changes/KEPT-COUNTS.md: an empty or order-only query,
    or one of `--state` alone, is what the kept counts serve), `{"source": "hub", "counting": {"reason": ...}}` without
    a `total` - the rows read stay the answer's `tasks`, and no figure is made up (Review 2 of #2239 at 3168418,
    finding 3)."""
    params = {
        **_hub_params(plan, zone, order=False),
        **({"wg": wg} if wg is not None else {}),
        **({"state": state} if state is not None else {}),
        **({"group": group} if group is not None else {}),
    }
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/tasks/counts?{urlencode(params)}")
    counting = answer.get("counting")
    if group is None and isinstance(counting, dict) and counting.get("reason") in sessions.COUNTING_REASONS:
        return {"source": "hub", "counting": {"reason": str(counting["reason"])}}
    total = answer.get("total")
    if type(total) is not int or (group is not None and not isinstance(answer.get("groups"), dict)):
        raise unverified("response_invalid")
    return {"source": "hub", "total": total, **({"groups": answer["groups"]} if group is not None else {})}


def _costly(error: PlatformError) -> PlatformError:
    """A refusal of the hub as it came, except the one for a query whose statement the hub stopped
    (`413 quota_exceeded`, `detail.quota.scope` `query`): that is `query_too_expensive`, with its next step."""
    quota = error.detail.get("quota")
    if (
        error.fields.get("hub_error") != "quota_exceeded"
        or not isinstance(quota, dict)
        or quota.get("scope") != "query"
    ):
        return error
    return PlatformError(
        "hub_refused", hub_error="quota_exceeded", status=error.fields.get("status"), reason="query_too_expensive"
    )


def _unlisted(error: PlatformError) -> PlatformError:
    """A refusal of the hub as it came, except the one for a zone name this machine lists and the hub does not
    (`400 request_invalid` at `/tz`: two releases of the zone database, or an old name such as `Asia/Calcutta`,
    which the list of the hub's image does not hold): that is `tz_invalid` of the hub, with its next step."""
    if error.fields.get("hub_error") != "request_invalid" or error.detail.get("pointers") != ["/tz"]:
        return error
    return PlatformError(
        "hub_refused", hub_error="request_invalid", status=error.fields.get("status"), reason="tz_invalid"
    )


def _group(name: str | None) -> str | None:
    """`--group-by`: a hub field a count is grouped by, under its name or an alias (`group_invalid` otherwise)."""
    if name is None:
        return None
    # the one table of names: a field is grouped by under every name the query text reads it by (`urgency`)
    field = queryplan.field_name(name)
    if field is None or not queryplan.FIELDS[field].group:
        raise invalid("group_invalid")
    return field


def task_search(account: Account, place: tuple[str | None, str | None], text: str, **options: Any) -> dict[str, Any]:
    """`task search` (module docstring): `place` is `(org, wg)`, one of them given; `options` are `tz`, `state` and
    `group`."""
    org_given, wg = place
    org = find_org(account, uuid_argument(wg)) if wg is not None else uuid_argument(str(org_given))
    zone = zone_name(options.get("tz"))
    state, group = options.get("state"), _group(options.get("group"))
    plan = planned(account, org, text)
    if group is not None and plan.client is not None:
        raise invalid("group_needs_hub")
    log = account.org_log(org).state
    wgs = (
        [wg]
        if wg is not None
        else [found for found in sorted(log.workgroups) if log.can_read(account.user_id, WG, found)]
    )
    params = _hub_params(plan, zone)
    reading = sessions.Reading()
    # one instant for the whole search: the client part of every row is evaluated at it. Each request of the
    # search - a page of a list, the counters - is answered at the hub's own instant of that request (the API has
    # no parameter for the instant), so a query with `now()` in its hub part may count a task that a page read a
    # moment earlier did not hold.
    reader = queryplan.Reader(account.user_id, datetime.now(UTC), querydays.zone_of(zone) or UTC)
    count: dict[str, Any]
    try:
        rows = {found: _wg_rows(account, found, params, state, reading) for found in wgs}
        items = [item for found in wgs for item in _items(account, org, found, rows[found])]
        matched = [item for item in items if queryplan.matches(plan.client, item, reader)]
        if plan.client is None:
            count = _hub_count(account, org, wg, plan, zone=zone, state=state, group=group)
        else:
            locked = sum(queryplan.passed_over(plan.client, item, reader) for item in items)
            count = {
                "source": "scan",
                "matched": len(matched),
                "scanned": reading.read,
                "locked": locked,
                "complete": reading.complete,
            }
    except PlatformError as error:
        raise _unlisted(_costly(error)) from None
    order = plan.client_order or plan.hub.get("order") or [{"field": "updated", "dir": "desc"}]
    return {
        "org_id": org,
        "query": text,
        "tz": zone,
        "plan": {"hub": plan.hub, "client": plan.client is not None, "client_order": bool(plan.client_order)},
        "count": count,
        "tasks": [_shown(account, org, item) for item in queryplan.sort_rows(matched, order)],
        "complete": reading.complete,
        "read": reading.read,
    }


# --- saved filters ---


def stored_filter(body: Mapping[str, Any]) -> dict[str, Any] | None:
    """The filter of an opened `filter.profile` body, None when it does not fit the contract."""
    name, shared, query = body.get("name"), body.get("shared"), body.get("query")
    if not set(body) <= BODY_KEYS or not isinstance(name, str) or NAME_RE.fullmatch(name) is None:
        return None
    if not isinstance(shared, bool) or not isinstance(query, str) or len(query) > QUERY_MAX:
        return None
    if any("\ud800" <= char <= "\udfff" for char in name + query):
        return None  # half of a surrogate pair (a JSON escape can hold one): no text this client could seal again
    if not isinstance(body.get("deleted", False), bool):
        return None
    return {"name": name, "shared": shared, "query": query, "deleted": body.get("deleted") is True}


def newest_filters(events: Iterable[Mapping[str, Any] | None], same: Any) -> dict[str, dict[str, Any]]:
    """Filter ID -> `{owner_id, name, shared, query, deleted, locked}` from opened events in scope order: the first
    event of a `ref` names the owner, the newest fitting one by the owner wins (`same(a, b)`: two authors are the
    same person); `locked` when the owner's newest event cannot be opened or does not fit - shown as it was, never
    changed from here."""
    owners: dict[str, str] = {}
    found: dict[str, dict[str, Any]] = {}
    usable: dict[str, bool] = {}
    for opened in events:
        if opened is None:
            continue
        ref, author = str(opened["ref"]), str(opened["author"])
        owner = owners.setdefault(ref, author)
        if not same(author, owner):
            continue
        body = opened.get("body")
        fitting = stored_filter(body) if isinstance(body, dict) else None
        usable[ref] = fitting is not None
        if fitting is not None:
            found[ref] = {"owner_id": owner, **fitting}
    return {ref: {**fitting, "locked": not usable[ref]} for ref, fitting in found.items()}


def filters(account: Account, org: str) -> dict[str, dict[str, Any]]:
    """Every saved filter of the organization by ID, with `mine` (the user's own), deleted ones included."""
    state = account.org_log(org).state
    ring = account.keys(org)

    def person(principal: str) -> str | None:
        return state.acting(principal) if principal in state.principals else None

    def same(author: str, owner: str) -> bool:
        return author == owner or (person(author) is not None and person(author) == person(owner))

    items = new_kind_events(account, org, {"kinds": FILTER_KIND})
    opened = (open_item(account, org, (ORG, org), item, ring=ring) for item in items)
    found = newest_filters((event for event in opened if event is None or event["kind"] == FILTER_KIND), same)
    return {ref: {**entry, "mine": person(entry["owner_id"]) == account.user_id} for ref, entry in found.items()}


def listed(found: Mapping[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The filters listed for the user: not deleted, and shared or the user's own."""
    return {ref: entry for ref, entry in found.items() if not entry["deleted"] and (entry["shared"] or entry["mine"])}


def find_filter(found: Mapping[str, dict[str, Any]], ref: str) -> str:
    """The ID of the listed filter named `ref`: its ID, or its name - compared like the names inside a query
    (`queryplan.folded`: trimmed, lower case, in the normal form NFC), so a name typed composed finds the filter
    stored decomposed; the names of a user's own filters are kept apart by the same rule (`_name_free`). The user's
    own filter of that name wins over a shared one of another member (a member cannot keep another from naming a
    filter); several shared ones of the name and none of the user's own are `filter_ambiguous`, which names their
    IDs. A text of the form of an ID (a UUID, in either case) is looked up as an ID only and never as a name: an ID
    that is no listed filter is `filter_unknown`, also when a filter carries that text as its name - so no member
    can make an ID run another filter by naming one after it."""
    if ref in found:
        return ref
    as_id = folded(ref)
    if queryplan.UUID_RE.fullmatch(as_id):
        if as_id in found:
            return as_id
        raise invalid("filter_unknown")
    named = sorted(filter_id for filter_id, entry in found.items() if folded(entry["name"]) == folded(ref))
    own = [filter_id for filter_id in named if found[filter_id].get("mine")]
    if len(own) == 1:
        return own[0]
    if len(named) == 1:
        return named[0]
    if not named:
        raise invalid("filter_unknown")
    raise PlatformError("invalid_argument", reason="filter_ambiguous", filters=named)


def _row(filter_id: str, entry: Mapping[str, Any]) -> dict[str, Any]:
    return {"filter_id": filter_id, **{key: entry[key] for key in ("name", "shared", "query", "owner_id", "mine")}}


def filter_list(account: Account, org: str) -> dict[str, Any]:
    """`task filter list`: the saved filters listed for the user, by name. The client orders and counts them: they
    exist only as sealed objects (ADR-906 section 14, D-906-11, case 5)."""
    shown = listed(filters(account, uuid_argument(org)))
    rows = sorted(
        (_row(ref, entry) for ref, entry in shown.items()), key=lambda row: (folded(row["name"]), row["filter_id"])
    )
    return {"org_id": org, "filters": rows}


def _own(account: Account, org: str, ref: str) -> tuple[str, dict[str, Any]]:
    """The ID and the stored form of one of the user's own listed filters, read past the command's read cache right
    before a new version is written: `filter_not_owned` for another member's, `filter_locked` when its newest event
    cannot be opened or does not fit."""
    with account.fresh_reads():
        found = filters(account, uuid_argument(org))
    filter_id = find_filter(listed(found), ref)
    current = found[filter_id]
    if not current["mine"]:
        raise invalid("filter_not_owned")
    if current["locked"]:
        raise invalid("filter_locked")
    return filter_id, current


def _name_free(account: Account, org: str, name: str, filter_id: str) -> None:
    """Refuses (`filter_name_taken`) a name another of the user's own listed filters has - in any case and in
    either Unicode writing (`queryplan.folded`), the rule a filter is looked up by (`find_filter`)."""
    with account.fresh_reads():
        found = listed(filters(account, org))
    if any(
        other != filter_id and entry["mine"] and folded(entry["name"]) == folded(name) for other, entry in found.items()
    ):
        raise invalid("filter_name_taken")


def _write(account: Account, org: str, filter_id: str, entry: Mapping[str, Any], **changed: Any) -> dict[str, Any]:
    body = {**{key: entry[key] for key in ("name", "shared", "query")}, **changed}
    posted(account, seal(account, org, (ORG, org), FILTER_KIND, body, ref=filter_id))
    return {"org_id": org, "filter_id": filter_id, **body}


def _checked_name(name: str) -> str:
    text = name.strip()
    if NAME_RE.fullmatch(text) is None or any("\ud800" <= char <= "\udfff" for char in text):
        # one line of at most 100 characters; half of a surrogate pair is no character a filter could be sealed with
        raise invalid("filter_name_invalid")
    return text


def filter_save(
    account: Account, org: str, name: str, query: str | None, *, shared: bool = False, ref: str | None = None
) -> dict[str, Any]:
    """`task filter save`: a new filter, or (with `ref`) a new version of one of the user's own under the name
    given: it keeps the query when none is given and stays shared once it is (`task filter share --private` ends
    that). The text must be a query the organization's names resolve now (`query_invalid` otherwise)."""
    text = _checked_name(name)
    uuid_argument(org)
    filter_id, base = (uuid7(), None) if ref is None else _own(account, org, ref)
    if base is None and query is None:
        raise invalid("query_missing")
    kept = str(base["query"]) if query is None and base is not None else str(query)
    body = {"name": text, "shared": shared or bool(base and base["shared"]), "query": kept}
    planned(account, org, kept)
    if base is None or folded(base["name"]) != folded(text):
        _name_free(account, org, text, filter_id)
    return _write(account, org, filter_id, body)


def filter_rename(account: Account, org: str, ref: str, name: str) -> dict[str, Any]:
    """`task filter rename`: a new name of one of the user's own filters, everything else kept."""
    text = _checked_name(name)
    filter_id, current = _own(account, org, ref)
    if folded(current["name"]) != folded(text):
        _name_free(account, org, text, filter_id)
    return _write(account, org, filter_id, current, name=text)


def filter_share(account: Account, org: str, ref: str, shared: bool) -> dict[str, Any]:
    """`task filter share`: one of the user's own filters listed for every member (or, `--private`, for the user)."""
    filter_id, current = _own(account, org, ref)
    return _write(account, org, filter_id, current, shared=shared)


def filter_delete(account: Account, org: str, ref: str) -> dict[str, Any]:
    """`task filter delete`: the user's own filter, removed from every list by a mark in a new version of it; every
    version stays stored."""
    filter_id, current = _own(account, org, ref)
    _write(account, org, filter_id, current, deleted=True)
    return {"org_id": org, "filter_id": filter_id, "deleted": True}


def filter_query(account: Account, org: str, ref: str) -> str:
    """The query text of the listed filter named `ref`."""
    found = listed(filters(account, uuid_argument(org)))
    return str(found[find_filter(found, ref)]["query"])


# --- commands ---


def _search(account: Account, args: Any, context: Context) -> dict[str, Any]:
    with account.cached_reads():
        text = args.query
        if args.filter is not None:
            org = args.org if args.wg is None else find_org(account, uuid_argument(args.wg))
            text = filter_query(account, org, args.filter)
        return task_search(account, (args.org, args.wg), text, tz=args.tz, state=args.state, group=args.group_by)


def _save(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return filter_save(account, args.org, args.name, args.query, shared=args.shared, ref=args.filter)


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return filter_list(account, args.org)


def _rename(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return filter_rename(account, args.org, args.filter, args.name)


def _share(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return filter_share(account, args.org, args.filter, not args.private)


def _delete(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return filter_delete(account, args.org, args.filter)


def register(tree: Tree) -> None:
    tasks = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        tasks,
        "search",
        work.command(_search),
        "find tasks with a query of the query language (fields, AND/OR/NOT, IN, IS EMPTY, ~, functions, ORDER BY)",
        example='agent-platform task search --org <org_id> --query "assignee = currentUser() AND status != completed'
        ' ORDER BY priority DESC"',
        words="suche abfrage query filter finden sprache search find tasks language order by",
        then="agent-platform task show --task <task_id>",
        trim="first",
    )
    place = sub.add_mutually_exclusive_group(required=True)
    place.add_argument("--org", help="every workgroup of the organization the user reads")
    place.add_argument("--wg", help="one workgroup")
    what = sub.add_mutually_exclusive_group(required=True)
    what.add_argument("--query", help="the query text, at most 4000 characters")
    what.add_argument("--filter", help="a saved filter of the organization (its ID or name)")
    sub.add_argument(
        "--tz", help="the time zone for the days of the query: UTC or a region's zone (default: this machine's)"
    )
    sub.add_argument("--state", choices=sessions.TASK_STATES, help="only tasks in this state of their agent")
    sub.add_argument(
        "--group-by",
        metavar="FIELD",
        help="also the hub's count per value of a hub field: workgroup, topic, status, priority, assignee, reporter "
        "or state (a query without a client part)",
    )
    group = tree.group("filter", "saved filters: a query under a name (ADR-906)", tasks)
    sub = tree.command(
        group,
        "save",
        work.command(Account.reading(_save)),
        "save a query as a filter (private, or shared with the organization)",
        writes=True,
        example='agent-platform task filter save --org <org_id> --name "My open tasks" --query "assignee ='
        ' currentUser() AND status != completed"',
        words="filter speichern abfrage teilen save filter query share",
        then='agent-platform task search --org <org_id> --filter "My open tasks"',
    )
    sub.add_argument("--org", required=True, help="the organization that keeps the filter")
    sub.add_argument("--name", required=True, help="one line, at most 100 characters")
    sub.add_argument("--query", help="the query text (required for a new filter)")
    sub.add_argument(
        "--filter",
        help="a new version of this filter of the user's own (its ID or name), under --name; without --query its "
        "query is kept",
    )
    sub.add_argument("--shared", action="store_true", help="list it for every member (default only for the user)")
    sub = tree.command(
        group,
        "list",
        work.command(Account.reading(_list)),
        "the saved filters listed for the user: its own and the shared ones",
        example="agent-platform task filter list --org <org_id>",
        words="filter gespeichert liste geteilt filters saved list shared",
        then="agent-platform task search --org <org_id> --filter <filter_id>",
    )
    sub.add_argument("--org", required=True)
    sub = tree.command(
        group,
        "rename",
        work.command(Account.reading(_rename)),
        "give one of the user's own saved filters a new name (everything else stays)",
        writes=True,
        example='agent-platform task filter rename --org <org_id> --filter "My open tasks" --name "Mine"',
        words="filter umbenennen name ändern rename filter",
        then="agent-platform task filter list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--filter", required=True, help="the filter's ID or name")
    sub.add_argument("--name", required=True, help="one line, at most 100 characters")
    sub = tree.command(
        group,
        "share",
        work.command(Account.reading(_share)),
        "list one of the user's own saved filters for every member, or (--private) for the user only",
        writes=True,
        example="agent-platform task filter share --org <org_id> --filter Mine",
        words="filter teilen freigeben privat share filter private",
        then="agent-platform task filter list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--filter", required=True, help="the filter's ID or name")
    sub.add_argument("--private", action="store_true", help="list it for the user only again")
    sub = tree.command(
        group,
        "delete",
        work.command(Account.reading(_delete)),
        "remove one of the user's own saved filters from the lists (its versions stay stored)",
        writes=True,
        example="agent-platform task filter delete --org <org_id> --filter Mine",
        words="filter löschen entfernen delete remove filter",
        then="agent-platform task filter list --org <org_id>",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--filter", required=True, help="the filter's ID or name")
