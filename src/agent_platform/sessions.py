"""Tasks and sessions beyond chat (11-agent-access.md section 8.4; twins of `web/src/core/chat/actions.ts`,
`operations/load.ts`, `store/slices/sessions.ts` and `tasks/overview.ts`).

- `task close`: `POST /v1/tasks/{task}/close {}`; the answer's row must be the task, and carries its link `url`
  (`agent_platform.weblinks`), as every row of `task overview` does.
- `task operations`: the task's operations newest first (`GET /v1/tasks/{task}/operations`, a hub must not slip in
  another task's row) with their `operation.params`/`operation.result` events opened and verified; with
  `--operation` one operation with its transitions (`GET /v1/operations/{id}`) and its events (`ref=<operation>`).
  The rows keep the hub's `github_identity` and `triggered_by` (ADR-078 section 6); an operation with an identity also
  gets `github_account`, its name as the user can tell it (`identities.names`: `{kind: login, login}` for an own
  account, `{kind: company, org_id}` for a company account, `{kind: other}` otherwise).
- `session show`: `GET /v1/sessions/{id}` (row, transitions, usage, VM, children and `undelivered_control`, a stop or
  interrupt that has not taken effect in time with its reason; null from an older hub), the runtime the hub serves
  (`runtime_s`: `runtime_ms`, or the clock from `runtime_since` while the session runs) and whether the hub reaches its
  device (`device_reachable`, the hub's `device_online`; null without a device or from an older hub).
- `session stop|interrupt`: `POST /v1/sessions/{id}/control {action}` ("End session" and "Stop" of the web).
- There is no `session terminal` (E-46: text only, the terminal is never recorded): a session's work is read as its
  text protocol with `task show` and `task follow`.
- `task overview`, the task dashboard (ADR-108 section 4): every task of the workgroups the user can read in
  every organization of the user (or of `--org`, or of the workgroup `--wg`; from the verified log, others are never
  asked), captured tasks and agent tasks in one list, merged in the chosen order (latest activity, creation or
  urgency), with verified title, owner (the signed author of the task's first `task.meta` of a person or an agent
  account; the hub's `owner_id` is ignored) and the ticket fields of ADR-107. Status, urgency, person and topic filter
  at the hub, and so does `--mine` ("My tasks" of the web: the tasks the user created or is assigned to, the hub's
  query `mine=1`, which the hub resolves for the caller and counts as well - contracts/changes/MY-TASKS.md);
  `--search`, GitHub organisation and repository here because they are sealed. `counts` are the hub's counters per
  status and urgency
  (`GET /v1/orgs/{org}/tasks/counts` of one organization; over several `GET /v1/me/tasks/counts`, counted by the
  hub, HOME-TOTALS; without an organization none; a saved view's counters over its organizations and workgroups,
  `view_counts`, as the web client asks them). ADR-455: `--label`
  filters here on the opened `task.fields`; every row carries its `number`, and a saved view's dashboard
  (`Dashboard.details`) also the sealed GitHub fields, custom field values and labels of each row. Each workgroup's
  list is read for at most `OVERVIEW_PAGES` pages: `complete` false says that one was cut (the hub named a further
  page), `read` how many rows the hub listed before the filters applied here. A list filtered here (`--search`, a
  sealed field such as `--repo`, a custom field) is read to its end (`filtered_here`, ADR-1517). Each row carries the
  task's model (`model_id`, null: the person's default; ADR-641).
"""

from __future__ import annotations

import math
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode

from agent_platform import customfields, grouping, identities, stalled, tickets, weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_all, pull, rows_of, uuid_argument
from agent_platform.handling import Shown
from agent_platform.hub import segment
from agent_platform.modelaccess import model_of
from agent_platform.orgs import find_org
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import AGENT, USER, WG

ACTIONS = ("stop", "interrupt")
OPERATION_KINDS = "operation.params,operation.result"
OPERATIONS_LIMIT = 50
TASK_PAGE = 50
TASK_STATES = ("scheduling", "starting", "working", "pending", "unknown", "idle", "failed", "closed")
OVERVIEW_PAGES = 20
OPEN = "open"
"""The list state of `task overview` for every task state but `closed`."""


def task_row(account: Account, task: str) -> dict[str, Any]:
    answer = account.call("GET", f"/v1/tasks/{segment(uuid_argument(task))}")
    row = answer.get("task")
    if not isinstance(row, dict) or row.get("task_id") != task or not isinstance(row.get("wg_id"), str):
        raise unverified("response_invalid")
    return cast(dict[str, Any], row)


def task_close(account: Account, task: str, *, unprompted: bool = False) -> dict[str, Any]:
    """`task close`: the hub's row of the closed task with its link (`url`). The task's row is read and its
    organization resolved before the close is sent, so a refused read or lookup closes nothing; the answer's row must
    name the task and the same workgroup. With `unprompted` the hub closes it only for its owner and only while it holds
    no prompt (`409 conflict` `owner` or `started` otherwise)."""
    found = task_row(account, task)
    wg, org = str(found["wg_id"]), weblinks.org_of(account, found)
    body = {"unprompted": True} if unprompted else {}
    answer = account.call("POST", f"/v1/tasks/{segment(uuid_argument(task))}/close", body)
    row = answer.get("task")
    if not isinstance(row, dict) or row.get("task_id") != task or row.get("wg_id") != wg:
        raise unverified("response_invalid")
    return {"task": {**row, **weblinks.linked(account, org, row)}}


def _operation_events(account: Account, wg: str, operation: str) -> tuple[list[dict[str, Any]], int]:
    """The verified events of one operation (`ref=<operation>`) and the number left out."""
    items, _last = pull(account, wg, {"ref": operation, "kinds": OPERATION_KINDS})
    events, skipped = open_all(account, find_org(account, wg), (WG, wg), items)
    mine = [event for event in events if event["ref"] == operation]
    return mine, skipped + len(events) - len(mine)


def task_operations(account: Account, task: str, before: str | None, operation: str | None) -> dict[str, Any]:
    if operation is not None:
        return _operation(account, task, uuid_argument(operation))
    wg = str(task_row(account, task)["wg_id"])
    query = urlencode({"limit": OPERATIONS_LIMIT, **({"before": before} if before else {})})
    answer = account.call("GET", f"/v1/tasks/{segment(task)}/operations?{query}")
    listed = []
    skipped = 0
    for item in rows_of(answer, "operations"):
        if item.get("task_id") != task or not isinstance(item.get("operation_id"), str):
            continue
        events, left_out = _operation_events(account, wg, item["operation_id"])
        listed.append({**item, "events": events})
        skipped += left_out
    _name_accounts(account, listed)
    following = answer.get("next_before")
    return {
        "task_id": task,
        "url": weblinks.task_url(account, find_org(account, wg), task),
        "operations": listed,
        "next_before": following if isinstance(following, str) else None,
        "unverified": skipped,
    }


def _name_accounts(account: Account, rows: list[dict[str, Any]]) -> None:
    """`github_account` of every row with an identity (module docstring); the identities are read once, if needed."""
    if not any(isinstance(row.get("github_identity"), str) for row in rows):
        return
    found = identities.names(account)
    for row in rows:
        name = identities.name_of(found, row.get("github_identity"))
        if name is not None:
            row["github_account"] = name


def _operation(account: Account, task: str, operation: str) -> dict[str, Any]:
    answer = account.call("GET", f"/v1/operations/{segment(operation)}")
    row = answer.get("operation")
    if not isinstance(row, dict) or row.get("operation_id") != operation or row.get("task_id") != task:
        raise unverified("response_invalid")
    wg = str(task_row(account, task)["wg_id"])
    events, skipped = _operation_events(account, wg, operation)
    found = {**row, "events": events}
    _name_accounts(account, [found])
    return {
        "task_id": task,
        "url": weblinks.task_url(account, find_org(account, wg), task),
        "operation": found,
        "transitions": rows_of(answer, "transitions"),
        "unverified": skipped,
    }


def session_row(account: Account, session: str) -> dict[str, Any]:
    answer = account.call("GET", f"/v1/sessions/{segment(uuid_argument(session))}")
    row = answer.get("session")
    if not isinstance(row, dict) or row.get("session_id") != session or not isinstance(row.get("wg_id"), str):
        raise unverified("response_invalid")
    return answer


def runtime_seconds(row: dict[str, Any], now: float) -> int | None:
    """The runtime the hub serves on a task or session row in whole seconds (contracts/changes/TASK-SESSION-FACTS.md):
    its `runtime_ms`, else the clock from `runtime_since` to `now` while it runs; None when the hub shows none, sends a
    malformed value or is older than these fields."""
    whole = row.get("runtime_ms")
    if type(whole) is int and whole >= 0:
        return whole // 1000
    try:
        since = parse_time(row.get("runtime_since")).timestamp()
    except CryptoError:
        return None
    return max(0, math.floor(now - since))


SHOWN = ("session", "transitions", "usage", "vm", "children", "undelivered_control", "contents_expired_before")
"""The fields of `GET /v1/sessions/{id}` that `session show` passes on (an older hub sends neither of the last two:
null). `contents_expired_before`: the tool, hook and read records from before it are no longer stored (ADR-3022)."""


FAMILY_TEXT = {
    "claude": "Claude subscriptions and API keys",
    "openrouter": "DFX access over OpenRouter",
    "openai": "ChatGPT subscriptions and OpenAI API keys",
    "google": "Google subscriptions and API keys",
}
"""The provider families of ADR-791 and ADR-1027 as `session show` names them."""


def binding_of(row: dict[str, Any]) -> dict[str, Any] | None:
    """The binding of a session row (ADR-791) with its sentence (`text`): the provider family that may serve it and
    the model it runs for its lifetime, by the name the hub sends with it (`model_label`); None while it is not bound,
    from an older hub and for a malformed one."""
    found = row.get("binding")
    if not isinstance(found, dict) or found.get("family") not in FAMILY_TEXT:
        return None
    model = found.get("model_id")
    if model is not None and not isinstance(model, str):
        return None
    family = str(found["family"])
    label = found.get("model_label")
    named = label if isinstance(label, str) and label else model
    shown = "the family's default model" if model is None else named
    return {"family": family, "model_id": model, "text": f"{shown} on {FAMILY_TEXT[family]}, for the whole session"}


def session_show(account: Account, session: str) -> dict[str, Any]:
    """`session show`: the fields of `SHOWN`, the runtime, whether the device is reachable, the session's binding
    (`binding_of`, ADR-791) and `subscriptions`, the subscriptions that served the session, named as the user
    may read them (`subscriptions.session_served`, ADR-103 section 5; null from an older hub) - with `decision`, why
    the session runs on its subscription: the hub's newest decision with its figure and the other candidates
    (`subscriptions.session_decision`, ADR-818 section 8)."""
    from agent_platform import subscriptions  # noqa: PLC0415 - subscriptions imports this module (`metas`)

    answer = session_row(account, session)
    online = answer.get("device_online")
    return {
        **{key: answer.get(key) for key in SHOWN},
        "binding": binding_of(answer["session"]),
        "subscriptions": subscriptions.session_served(answer.get("subscriptions"), subscriptions.OwnNames(account)),
        "runtime_s": runtime_seconds(answer["session"], time.time()),
        "device_reachable": online if isinstance(online, bool) else None,
    }


def session_control(account: Account, session: str, action: str) -> dict[str, Any]:
    account.call("POST", f"/v1/sessions/{segment(uuid_argument(session))}/control", {"action": action})
    return {"session_id": session, "action": action}


# --- task overview ---


def search_text(text: str) -> str:
    """The form a title search compares in (ADR-455 section 2; `customfields.searched` for a custom text, the same)."""
    return unicodedata.normalize("NFKC", text).lower().strip()


@dataclass
class Reading:
    """How far the lists were read: `complete` false when a list was cut after `OVERVIEW_PAGES` pages while the hub
    named a further one, `read` the rows the hub listed (before the filters applied here); `checked` false when the
    "not unique" scan could not read a workgroup of a topic, `unchecked` the tasks whose values it could not open
    (`tickets.RowFilter`)."""

    complete: bool = True
    read: int = 0
    checked: bool = True
    unchecked: set[str] = field(default_factory=set)
    places: dict[str, tuple[str, str, dict[str, Any]]] = field(default_factory=dict)
    """Per listed task its organization, workgroup and the hub's row (with its `attention`), for `stalled`."""


def wg_tasks(
    account: Account,
    wg: str,
    state: str | None,
    extra: dict[str, str] | None = None,
    *,
    pages: int | None = OVERVIEW_PAGES,
    reading: Reading | None = None,
) -> list[dict[str, Any]]:
    """The rows of a workgroup's list, page by page (at most `pages`, None: to the end); `extra` the order and the
    hub's ticket filters (default newest activity first); `reading` counts the rows and notes a cut list."""
    rows: list[dict[str, Any]] = []
    before: str | None = None
    read = 0
    while True:
        if pages is not None and read >= pages:
            # the hub named a further page: the list is cut (complete by the cursor, not by the rows)
            if reading is not None:
                reading.complete = False
            break
        query = {"limit": TASK_PAGE, "order": "activity", **({"state": state} if state else {}), **(extra or {})}
        answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/tasks?{urlencode({**query, **_cursor(before)})}")
        found = [row for row in rows_of(answer, "tasks") if row.get("wg_id") == wg]
        rows += found
        if reading is not None:
            reading.read += len(found)
        read += 1
        following = answer.get("next_before")
        if not isinstance(following, str):
            break
        before = following
    return rows


def _cursor(before: str | None) -> dict[str, str]:
    return {} if before is None else {"before": before}


def metas(account: Account, org: str, wg: str) -> dict[str, tuple[str | None, str | None]]:
    """Per task: the newest verified title and the author of the first `task.meta` written by a person or an agent
    account (a device's is skipped), as the web reads the owner (`selectOwner`)."""
    log = account.org_log(org)
    items, _last = pull(account, wg, {"kinds": "task.meta"})
    events, _skipped = open_all(account, org, (WG, wg), items)
    found: dict[str, tuple[str | None, str | None]] = {}
    for event in sorted(events, key=lambda item: int(item["seq"])):
        title, owner = found.get(event["task"], (None, None))
        body = event.get("body")
        if isinstance(body, dict) and isinstance(body.get("title"), str):
            title = body["title"]
        author = log.state.principals.get(event["author"])
        if owner is None and author is not None and author.kind in (USER, AGENT):
            owner = author.id
        found[event["task"]] = (title, owner)
    return found


@dataclass(frozen=True)
class Dashboard:
    """What `task overview` asks for (ADR-108 section 4): the place (every organization of the user, one org or
    one workgroup), the task state, "My tasks" (`mine`: the tasks the user created or is assigned to, filtered and
    counted by the hub), the title search, the ticket filters of ADR-107 and the order."""

    org: str | None = None
    wg: str | None = None
    state: str | None = None
    mine: bool = False
    search: str = ""
    filters: tickets.Filters | None = None
    order: str = "activity"
    details: bool = False
    """Every row also carries its sealed fields, custom field values and labels (`task view apply`, ADR-455)."""


def _places(account: Account, query: Dashboard) -> list[tuple[str, list[str]]]:
    """Per organization the workgroups the user reads (from the verified log; the others are never asked). `--org`
    and `--wg` exclude each other in the parser; `task list --org` and `task view apply` name no workgroup."""
    if query.wg is not None:
        return [(find_org(account, uuid_argument(query.wg)), [query.wg])]
    orgs = [uuid_argument(query.org)] if query.org is not None else [str(o["org_id"]) for o in account.me()["orgs"]]
    found = []
    for org in orgs:
        state = account.org_log(org).state
        found.append((org, [wg for wg in sorted(state.workgroups) if state.can_read(account.user_id, WG, wg)]))
    return found


def filtered_here(query: Dashboard, sealed: bool, custom: bool) -> bool:
    """Whether the dashboard filters the rows here, after the hub listed them: a title search, a sealed field
    (`sealed`: GitHub organisation, repository, label) or a custom field (`custom`). Only every page of such a list
    finds every task it names (ADR-1517 section 4: `task list --org --repo` read at most `OVERVIEW_PAGES` pages per
    workgroup and missed every older task of a long list)."""
    return bool(search_text(query.search)) or sealed or custom


def _org_rows(
    account: Account, org: str, wgs: list[str], query: Dashboard, reading: Reading | None = None
) -> list[dict[str, Any]]:
    """The rows of one organization's workgroups for the query (before the filters applied here)."""
    hub = dict(parse_qsl(tickets.list_query(account, org, query.filters).lstrip("&"))) | MINE_QUERY[query.mine]
    sealed = query.filters is not None and query.filters.sealed()
    names = account.names(org).workgroups
    # over several organizations a label or field another one lacks matches nothing here; for the one organization
    # asked for (`--org`) it is refused (`label_unknown`, `field_unknown`), as `task list --wg`
    custom = tickets.row_filter(account, org, query.filters, strict=query.org is not None)
    shown = Shown(account)  # the task's handling while the hub has the switch on (ADR-1012)
    # a filter applied here (the title search, a sealed field such as `--repo`, a custom field) finds a task only among
    # the rows read: such a list reads every page (ADR-1517 section 4), any other stops after `OVERVIEW_PAGES`
    pages = None if filtered_here(query, sealed, custom is not None) else OVERVIEW_PAGES
    rows: list[dict[str, Any]] = []
    for wg in wgs:
        metas_of = metas(account, org, wg)
        ticket_meta = tickets.ticket_meta(account, org, wg) if sealed or query.details else {}
        values = customfields.Values(account, org, wg, bulk=True)
        state = None if query.state == OPEN else query.state
        if _stalled_only(query) and state is None:
            state = "idle"  # a stalled task is idle (`agent_platform.stalled`): the hub lists only those
        listed = [
            row
            for row in wg_tasks(account, wg, state, {**hub, "order": query.order}, pages=pages, reading=reading)
            if query.state != OPEN or row.get("state") != "closed"
        ]
        if custom is not None:
            listed = custom.keep(account, org, listed, values)
        stored = values.of(str(row.get("task_id")) for row in listed) if query.details else {}
        topics = tickets.topics(account, org) if any(row.get("topic_id") for row in listed) else {}
        for row in listed:
            task = str(row.get("task_id"))
            if sealed and not cast(tickets.Filters, query.filters).matches(ticket_meta.get(task, {})):
                continue
            title, owner = metas_of.get(task, (None, None))
            if reading is not None:
                reading.places[task] = (org, wg, row)
            found = {
                "task_id": row.get("task_id"),
                **weblinks.linked(account, org, row),
                "number": row.get("number"),
                "org_id": org,
                "wg_id": wg,
                "workgroup": names.get(wg),
                "state": row.get("state"),
                "title": title,
                "owner_id": owner,
                "model_id": model_of(row.get("model_id")),
                **shown.of(row),
                **tickets.row_fields(row, topics),
                "created_at": row.get("created_at"),
                "last_activity_at": row.get("last_activity_at"),
                # the consumption figures of a list ordered by one of them (ADR-477 section 4)
                **({"consumption": row["consumption"]} if isinstance(row.get("consumption"), dict) else {}),
            }
            if query.details:
                meta = ticket_meta.get(task, {})
                found.update({name: meta.get(name) or None for name in ("github_org", "github_repo")})
                held = stored[task]
                found.update({"values": held.values, "labels": held.labels, "fields_locked": held.locked})
            rows.append(found)
    if custom is not None and reading is not None:
        reading.checked = reading.checked and custom.complete
        reading.unchecked |= custom.unchecked
    return rows


MINE_QUERY: dict[bool, dict[str, str]] = {False: {}, True: {"mine": "1"}}
"""The hub's query of "My tasks" (`Dashboard.mine`): `mine=1` for the task lists and their counters, nothing without.
The hub decides which tasks are the caller's; the tool never works that out from a row (KONZEPT E-58)."""
EXCLUDED_MAX = 100
"""The organizations one `GET /v1/me/tasks/counts` leaves out at most (`exclude_org`, the hub's bound)."""
WG_MAX = 100
"""The workgroups one `GET /v1/me/tasks/counts` counts at most (`wg`, the hub's bound)."""
COUNTING_REASONS = ("building", "marked")
"""Why the hub answers `counting` instead of figures (`task_counts_counting`, KEPT-COUNTS): its kept counts of the
workgroups are still being built, or more tasks changed than one request may fold, and the present read does not fit
into the request's maximum; the tool passes `{"counting": {"reason": ...}}` on as the web client shows it."""


def _counts(
    account: Account, places: list[tuple[str, list[str]]], query: Dashboard, chosen: list[str] | None = None
) -> dict[str, Any] | None:
    """The hub's counters for the hub filters of the listed `places` (each organization with its workgroups), or of
    the workgroups a saved view chose (`chosen`), asked as the web client asks (HOME-TOTALS, rule E-58: the tool adds
    nothing up): one organization with at most one workgroup by its `GET /v1/orgs/{org}/tasks/counts`, more by
    `GET /v1/me/tasks/counts` naming the chosen workgroups (`wg`) or leaving out the organizations of the user that are
    not listed (`exclude_org`; more than `EXCLUDED_MAX` of them: the listed workgroups as `wg` instead). None (pending,
    no request) while no request can name them (more than `WG_MAX` workgroups, or none to name instead of too many
    organizations), as the web client's counters wait; no listed workgroup counts none; `{"counting": {"reason": ...}}`
    while the hub counts the tasks again (`COUNTING_REASONS`)."""
    orgs = [org for org, _wgs in places]
    listed = [wg for _org, found in places for wg in found]
    wgs = list(chosen or ([query.wg] if query.wg else []))
    left: list[str] = []
    if len(orgs) > 1 and not wgs:
        left = [str(item["org_id"]) for item in account.me()["orgs"] if str(item["org_id"]) not in orgs]
        if len(left) > EXCLUDED_MAX:
            if not listed:
                return None
            wgs, left = listed, []
    if len(wgs) > WG_MAX:
        return None
    if not listed:
        return {
            "by_status": dict.fromkeys(tickets.STATUSES, 0),
            "by_urgency": dict.fromkeys(tickets.URGENCIES, 0),
            "by_overview": dict.fromkeys(OVERVIEW_KEYS, 0),
            "total": 0,
        }
    params = parse_qsl(tickets.list_query(account, orgs[0], query.filters).lstrip("&"))
    state = None if query.state == OPEN else query.state  # the counters cover every task state but closed alike
    params += [("state", state)] if state else []
    params += list(MINE_QUERY[query.mine].items())
    params += [("exclude_org", org) for org in left] + [("wg", wg) for wg in wgs]
    path = f"/v1/orgs/{segment(orgs[0])}/tasks/counts" if len(orgs) == 1 and len(wgs) <= 1 else "/v1/me/tasks/counts"
    # no bare "?" without parameters: the signed target must be the path alone then
    answer = account.call("GET", path + (f"?{urlencode(params)}" if params else ""))
    counting = answer.get("counting")
    if isinstance(counting, dict) and counting.get("reason") in COUNTING_REASONS:
        # the hub counts these tasks again and answers no figure (KEPT-COUNTS): the tool shows that, never a figure
        return {"counting": {"reason": str(counting["reason"])}}
    if not all(isinstance(answer.get(name), dict) for name in ("by_status", "by_urgency")):
        raise unverified("response_invalid")
    # the open tasks per overview of the start page (an older hub answers none: zero)
    overview = answer.get("by_overview") or {}
    return {
        "by_status": {name: int(answer["by_status"].get(name, 0)) for name in tickets.STATUSES},
        "by_urgency": {name: int(answer["by_urgency"].get(name, 0)) for name in tickets.URGENCIES},
        "by_overview": {name: int(overview.get(name, 0)) for name in OVERVIEW_KEYS},
        "total": int(answer.get("total", 0)),
    }


OVERVIEW_KEYS = ("working", "pending", "unknown", "waiting", "no_agent")
OVERVIEW_HELP = (
    "only open tasks: in progress (working), waiting for something other than a person (pending), on a device that does"
    " not answer (unknown), waiting for a question (waiting), without an agent (no-agent), or one situation of the"
    " start page (answer, person, merge, decision, stuck, paused, pull, result, todo)"
)
LIST_OVERVIEW_HELP = (
    OVERVIEW_HELP + ", or stalled: idle tasks whose agent announced further work of its own (read in the task's chat)"
)
FIELD_FILTER_HELP = (
    "only tasks whose custom field has this value: NAME=VALUE (empty: no value), NAME>=VALUE or NAME<=VALUE for an"
    " integer or date field; repeatable"
)
NOT_UNIQUE_HELP = "only tasks whose unique field holds a value another task of its topic holds too"
GROUP_HELP = (
    "groups of the tasks: topic, label, status, urgency, assignee, or field:<name> (a single choice field of the"
    " --topic); the answer's groups carry key, name, count and rows"
)


def view_counts(account: Account, query: Dashboard, orgs: Sequence[str], wgs: Sequence[str]) -> dict[str, Any] | None:
    """The counters of a saved view's dashboard (`task view apply`, ADR-455 section 6) as the web client counts them:
    of the view's organizations `orgs` among the listed ones (every listed one when none of them is listed), and of
    them only the view's workgroups `wgs` they hold, when there are some (`_counts`)."""
    places = _places(account, query)
    shown = [place for place in places if place[0] in orgs] or places
    picked = [(org, chosen) for org, found in shown if (chosen := [wg for wg in found if wg in wgs])]
    if picked:
        return _counts(account, picked, query, [wg for _org, found in picked for wg in found])
    return _counts(account, shown, query)


def task_overview(account: Account, query: Dashboard) -> dict[str, Any]:
    """`task overview` (module docstring)."""
    if query.order not in tickets.ORDERS or query.state not in (None, OPEN, *TASK_STATES):
        raise PlatformError("invalid_argument")
    places = _places(account, query)
    reading = Reading()
    merged = [row for org, wgs in places for row in _org_rows(account, org, wgs, query, reading)]
    merged.sort(key=tickets.sort_key(query.order), reverse=True)
    wanted = search_text(query.search)
    # "My tasks" is the hub's filter of every list read above (`MINE_QUERY`): nothing of it is decided here
    rows = [row for row in merged if not wanted or (row["title"] is not None and wanted in search_text(row["title"]))]
    # the category `stalled` alone (`--overview stalled`): found here in the opened chat, in the list's order
    # (`agent_platform.stalled`); a plain overview reads nothing more for it
    counted: dict[str, Any] = {}
    if _stalled_only(query):
        checker = stalled.Checker(account)
        for row in rows:
            org, wg, listed = reading.places[str(row["task_id"])]
            found = checker.of(org, wg, listed)
            if found is not None:
                row[stalled.STALLED] = found
        rows = [row for row in rows if stalled.STALLED in row]
        counted = checker.counts()
    return {
        "org_id": query.org,
        "organizations": [org for org, _wgs in places],
        "workgroups": [wg for _org, wgs in places for wg in wgs],
        "counts": _counts(account, places, query),
        "tasks": rows,
        # with "not unique" also false when a task of a topic could not be checked (`unchecked` counts those tasks)
        "complete": reading.complete and reading.checked and not reading.unchecked,
        "read": reading.read,
        **({"unchecked": len(reading.unchecked)} if query.filters is not None and query.filters.not_unique else {}),
        **counted,
    }


def _stalled_only(query: Dashboard) -> bool:
    """The query asks for the category `stalled` alone (`--overview stalled`)."""
    return query.filters is not None and query.filters.overview == tickets.STALLED


# --- commands ---


def _close(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_close(account, args.task)


def _operations(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_operations(account, args.task, args.before, args.operation)


def dashboard_filters(args: Any) -> tickets.Filters | None:
    """The ticket filters of the arguments (None without one)."""
    found = tickets.Filters(
        status=args.status,
        urgency=args.urgency,
        assignee=args.assignee,
        topic=args.topic,
        github_org=args.github_org,
        github_repo=args.repo,
        overview=args.overview,
        label=args.label,
        fields=tuple(args.field or ()),
        not_unique=args.not_unique,
    )
    return None if found == tickets.Filters() else found


def _overview(account: Account, args: Any, context: Context) -> dict[str, Any]:
    query = Dashboard(
        org=args.org,
        wg=args.wg,
        state=args.state,
        mine=args.mine,
        search=args.search,
        filters=dashboard_filters(args),
        order=args.order or "activity",
    )
    result = task_overview(account, query)
    how = grouping.grouping(account, result["organizations"], args.group_by, args.topic)
    return grouping.grouped(account, result, how)


def _show(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return session_show(account, args.session)


def _control(action: str) -> Any:
    def work(account: Account, args: Any, context: Context) -> dict[str, Any]:
        return session_control(account, args.session, action)

    return work


# `session stop` and `session interrupt`: example and search words.
CONTROL_DOCS = {
    "stop": (
        "agent-platform session stop --session <session_id>",
        "anhalten stoppen beenden sitzung laufende kill end terminate stop running",
    ),
    "interrupt": (
        "agent-platform session interrupt --session <session_id>",
        "unterbrechen abbrechen sitzung turn cancel pause",
    ),
}


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "close",
        _close,
        "close a task (its live sessions stop)",
        example="agent-platform task close --task <task_id>",
        words="schliessen abschliessen abbrechen erledigt aufgabe beenden finish done end cancel stop task",
    )
    sub.add_argument("--task", required=True)
    sub = tree.command(
        group,
        "operations",
        _operations,
        "the task's operations with their verified events",
        example="agent-platform task operations --task <task_id> [--operation <operation_id>]",
        words="vorgänge ergebnisse pullrequests aufgabe pushes pr push results",
        trim="first",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--operation", help="one operation with its transitions")
    sub.add_argument("--before", help="next_before of the previous page")
    sub = tree.command(
        group,
        "overview",
        Account.reading(_overview),
        "the task dashboard: every task the user reads in all organizations (or one), filtered, sorted, counted",
        example='agent-platform task overview [--org <org_id>] [--state working] [--mine] [--search "deploy"]',
        words=(
            "gesamtübersicht dashboard alle aufgaben organisationen suchen zuständig prio priorität dringlichkeit"
            " status zähler sortieren all tasks organizations responsible priority urgency counts sort search"
        ),
        then="agent-platform task show --task <task_id>",
        trim="first",
    )
    place = sub.add_mutually_exclusive_group()
    place.add_argument("--org", help="only this organization (default every organization of the user)")
    place.add_argument("--wg", help="only this workgroup")
    sub.add_argument("--state", choices=[*TASK_STATES, OPEN], help="a task state, or open (every state but closed)")
    sub.add_argument("--mine", action="store_true", help="only tasks the user created or is assigned to")
    sub.add_argument("--search", default="", help="part of the title")
    sub.add_argument("--status", choices=tickets.STATUSES, help="only tasks with this status")
    sub.add_argument("--urgency", choices=tickets.URGENCIES, help="only tasks with this urgency (prio)")
    sub.add_argument("--assignee", help="only tasks of this person (a user ID, me, or none)")
    sub.add_argument("--topic", help="only tasks of this topic (from `topic list`, or none)")
    sub.add_argument("--github-org", help="only tasks of this GitHub organisation")
    sub.add_argument("--repo", help="only tasks of this repository (owner/name)")
    sub.add_argument("--label", help="only tasks with this label (its name or ID, `label list`)")
    sub.add_argument("--field", action="append", metavar="NAME=VALUE", help=FIELD_FILTER_HELP)
    sub.add_argument("--not-unique", action="store_true", help=NOT_UNIQUE_HELP)
    sub.add_argument("--group-by", metavar="GROUP", help=GROUP_HELP)
    sub.add_argument("--overview", choices=tickets.LIST_OVERVIEWS, help=LIST_OVERVIEW_HELP)
    sub.add_argument(
        "--order",
        choices=tickets.ORDERS,
        help="activity (default), created, urgency, or the largest consumption first: tokens, value (comparison"
        " value), core_time (CPU), memory_peak, runtime, equivalent (USD at market prices); the rows then carry"
        " consumption",
    )
    group = tree.group("session", "sessions of tasks")
    sub = tree.command(
        group,
        "show",
        _show,
        "a session with transitions, usage, VM and children",
        example="agent-platform session show --session <session_id>",
        words="sitzung details übergänge nutzung detail usage transitions",
        then="agent-platform task show --task <task_id>",
    )
    sub.add_argument("--session", required=True)
    for action, text in (("stop", "end a session"), ("interrupt", "interrupt the session's current turn")):
        sub = tree.command(
            group, action, _control(action), text, example=CONTROL_DOCS[action][0], words=CONTROL_DOCS[action][1]
        )
        sub.add_argument("--session", required=True)
