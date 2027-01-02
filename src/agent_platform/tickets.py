"""Captured tasks in the agent tool (E-41, ADR-107; twin of the web client's ticket fields): `task capture`, `task
edit`, `task start`, `topic list`, `topic create` and the ticket fields and filters of `task list` and `task show`.

- **Capture** is `POST /v1/tasks` with the sealed `task.meta` alone (`{title, description?, github_org?,
  github_repo?}`, sealed for the workgroup as `task create` seals its title) and the plaintext `urgency`,
  `assignee_id`, `topic_id`: no agent starts, the task waits as `todo`. `--todo TEXT` (repeatable) adds the sealed
  texts of its first to-dos as `todos`, only while the hub has `task_todos` on (`agent_platform.ordertodos`).
- **Edit** changes status, urgency, person and topic with `PUT /v1/tasks/{task}/fields` (`completed` closes the task,
  `todo`/`inProgress` reopen a closed one without an agent) and title, description, GitHub organisation and
  repository with a new sealed `task.meta` that carries the full current set (readers take each field from the newest
  `task.meta` that carries it: a device's `task.set_title` writes only the title).
- **Start** is the task's first prompt (`POST /v1/tasks/{task}/prompts`): by default the title, a blank line and the
  description, as the web client sends it; the hub moves `todo` to `inProgress`. `--model` chooses the task's model
  first (`PUT /v1/tasks/{task}/model`, ADR-641), once the prompt is prepared.
- **Topics** are sealed org-scope `topic.profile` events `{name}` with the topic ID as `ref` (the newest per ref
  wins); every member creates one. `--new-topic NAME` creates it while capturing or editing.
- **Person** is a user of the organization (`me` is the user of this tool); **filters** by status, urgency, person
  and topic go to the hub, by GitHub organisation and repository are applied here to the opened `task.meta`.
- **Agreements with people** (ADR-351): a task captured for another person is the request; the person is told by the
  platform and answers on the task's whiteboard (`whiteboard add --org --task`) or completes it. `task replies` is the
  way back to the asking agent: the messages after a known one, `answered` once someone else wrote or the task is
  completed, and with `--wait` it waits for that (polling the task and its board).
- **Custom fields and labels** (ADR-455 sections 2 and 3): `--field "<name>=<value>"`, `--label` and `--unlabel` of
  `task capture` and `task edit` write a new `task.fields` with the full set (`agent_platform.customfields`, checked
  and unique text checked before anything is written); `task show` and the answers of capture and edit print the
  fields of the task's topic and its labels; `--label` of the lists filters here on the opened `task.fields`.
- **The link**: the answers of capture, edit, start and replies carry `url`, the task's page in the web client
  (`agent_platform.weblinks`).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from agent_platform import customfields, labels, ordertodos, refusals, whiteboards
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, post_event, seal, uuid_argument
from agent_platform.handling import change as change_handling
from agent_platform.hub import may_have_taken_effect, segment
from agent_platform.modelaccess import model_choice, set_task_model
from agent_platform.orgs import find_org
from agent_platform.reader import scope_events
from agent_platform.weblinks import task_url
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import AGENT, ORG, USER, WG

STATUSES = ("todo", "inProgress", "completed")
URGENCIES = ("low", "normal", "high", "urgent")
TOPIC_KIND = "topic.profile"
META_FIELDS = ("title", "description", "github_org", "github_repo")
DESCRIPTION_MAX = 4096
TITLE_RE = re.compile("[^\r\n]{1,120}")
TOPIC_RE = re.compile("[^\r\n]{1,100}")
GITHUB_ORG_RE = re.compile("[A-Za-z0-9][A-Za-z0-9-]{0,38}")
GITHUB_REPO_RE = re.compile("([A-Za-z0-9][A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}")
NONE = "none"
ME = "me"
FIGURES = ("tokens", "value", "core_time", "memory_peak", "runtime", "equivalent")
"""The consumption figures a task list orders by (ADR-477 sections 4 and 7): the largest first, each row with
`consumption`."""
ORDERS = ("activity", "created", "urgency", *FIGURES)
"""The orders of `task list` and `task overview` (ADR-108 section 2): latest activity (default), newest
creation, most urgent first, or the largest consumption figure first (ADR-477)."""
SITUATIONS = ("answer", "person", "merge", "decision", "stuck", "paused", "pull", "result", "todo")
"""The finer situations of the open tasks (HOT-53, the web dashboard's tiles; the hub's query `situation`): each lies in
exactly one of the overviews (`agent_hub.attention.derive`); `working`, `pending` and `unknown` are both."""
OVERVIEWS = ("working", "pending", "unknown", "waiting", "no-agent", *SITUATIONS)
"""The overview of the open tasks: the start page's groups (in progress, waiting for something other than a person, on a
device that does not answer, waiting for a question, no agent; the hub's `working`, `pending`, `unknown`, `waiting`,
`no_agent`, read from the tasks' attention records; ADR-4759) or one of the finer `SITUATIONS` - the
closed list of `view_filters.overview` (ADR-455 section 6), so a view keeps what either client filters by."""
STALLED = "stalled"
"""The category of the idle tasks whose agent announced further work of its own (`agent_platform.stalled`): found here
in the opened chat, never sent to the hub and no filter of a saved view."""
LIST_OVERVIEWS = (*OVERVIEWS, STALLED)
"""The choices of `--overview` of `task list` and `task overview`."""


def sort_key(order: str) -> Callable[[Mapping[str, Any]], tuple[Any, ...]]:
    """The key that sorts listed tasks of several workgroups in `order` (descending; each hub list's order)."""
    if order == "created":
        return lambda row: (str(row.get("created_at")), str(row.get("task_id")))
    if order == "urgency":
        return lambda row: (
            URGENCIES.index(str(row.get("urgency"))),
            str(row.get("last_activity_at")),
            str(row.get("task_id")),
        )
    if order in FIGURES:
        return lambda row: (figure(row, order), str(row.get("task_id")))
    return lambda row: (str(row.get("last_activity_at")), str(row.get("task_id")))


def figure(row: Mapping[str, Any], name: str) -> int:
    """A consumption figure of a listed task (-1 when the row carries none, so it sorts last)."""
    figures = row.get("consumption")
    value = figures.get(name) if isinstance(figures, Mapping) else None
    return value if type(value) is int else -1


def _invalid(reason: str) -> PlatformError:
    return PlatformError("invalid_argument", reason=reason)


# --- checks of the arguments (the forms of `contracts/events/objects.json`) ---


def checked_title(text: str) -> str:
    """A title: 1-120 characters on one line, trimmed."""
    title = text.strip()
    if TITLE_RE.fullmatch(title) is None:
        raise _invalid("title_invalid")
    return title


def checked_meta(fields: Mapping[str, str]) -> dict[str, str]:
    """The sealed fields as given (`""` clears description, organisation and repository); the repository's owner is
    the organisation when both are set."""
    found = dict(fields)
    if "title" in found:
        found["title"] = checked_title(found["title"])
    if len(found.get("description", "")) > DESCRIPTION_MAX:
        raise _invalid("description_invalid")
    org, repo = found.get("github_org"), found.get("github_repo")
    if org and GITHUB_ORG_RE.fullmatch(org) is None:
        raise _invalid("github_org_invalid")
    if repo and GITHUB_REPO_RE.fullmatch(repo) is None:
        raise _invalid("github_repo_invalid")
    if repo and org is None:
        found["github_org"] = repo.split("/")[0]
    elif repo and org and repo.split("/")[0].lower() != org.lower():
        raise _invalid("github_repo_invalid")
    return found


def checked_code(value: str, allowed: tuple[str, ...], reason: str) -> str:
    if value not in allowed:
        raise _invalid(reason)
    return value


# --- topics ---


def _body(opened: Mapping[str, Any] | None) -> dict[str, Any]:
    """The body of an opened event; empty for one that did not verify or is locked."""
    body = opened.get("body") if opened is not None else None
    return body if isinstance(body, dict) else {}


def newest_topics(events: Iterable[Mapping[str, Any] | None]) -> dict[str, str]:
    """Topic ID -> name from opened `topic.profile` events in scope order: the last one of a `ref` wins; an event
    that did not verify, is locked or has no name is skipped."""
    names: dict[str, str] = {}
    for opened in events:
        name = _body(opened).get("name")
        if opened is not None and isinstance(name, str):
            names[str(opened["ref"])] = name
    return names


def topics(account: Account, org: str) -> dict[str, str]:
    """The topics of the organization: topic ID -> name of its newest verified `topic.profile`."""
    ring = account.keys(org)
    items = scope_events(account, org, {"kinds": TOPIC_KIND})
    return newest_topics(open_item(account, org, (ORG, org), item, ring=ring) for item in items)


def topic_list(account: Account, org: str) -> dict[str, Any]:
    """`topic list`: the organization's topics by name."""
    found = topics(account, uuid_argument(org))
    listed = sorted(({"topic_id": ref, "name": name} for ref, name in found.items()), key=lambda row: row["name"])
    return {"org_id": org, "topics": listed}


def topic_create(account: Account, org: str, name: str, topic: str | None = None) -> dict[str, Any]:
    """`topic create` (and `--new-topic`): a new topic, or a new name of `topic`. A failure of its write after which
    the topic may exist all the same (`hub.may_have_taken_effect`) names it (`topic_id`): `topic create --topic` with
    it writes it again under that ID instead of a second topic."""
    text = name.strip()
    if TOPIC_RE.fullmatch(text) is None:
        raise _invalid("topic_invalid")
    ref = uuid7() if topic is None else uuid_argument(topic)
    uuid_argument(org)
    event = seal(account, org, (ORG, org), TOPIC_KIND, {"name": text}, ref=ref)
    try:
        post_event(account, event)
    except PlatformError as error:
        if may_have_taken_effect(error):
            error.fields.setdefault("topic_id", ref)
        raise
    return {"org_id": org, "topic_id": ref, "name": text}


# --- the sealed fields of a workgroup's tasks ---


def newest_meta(events: Iterable[Mapping[str, Any] | None]) -> dict[str, dict[str, str]]:
    """Task ID -> the sealed fields from opened `task.meta` events in scope order: each field from the last event
    that carries it (a device's `task.set_title` carries only the title); others are skipped."""
    found: dict[str, dict[str, str]] = {}
    for opened in events:
        fields = {
            name: value for name, value in _body(opened).items() if name in META_FIELDS and isinstance(value, str)
        }
        if opened is not None and fields:
            found.setdefault(str(opened["task"]), {}).update(fields)
    return found


def meta_state(
    account: Account, org: str, wg: str, task: str | None = None
) -> tuple[dict[str, dict[str, str]], set[str]]:
    """Task ID -> the sealed fields of the workgroup's tasks (of `task` alone when given), `newest_meta`, and the tasks
    whose newest opened `task.meta` is locked (this user lacks its key: a new one would drop what it holds). Read for
    one task (`task`), its newest event that does not verify (None) locks it as well, as the web's `readMeta`: what it
    holds is unknown, so an edit never builds on an older one; a list of the workgroup stays lenient and skips it."""
    query = {"kinds": "task.meta", **({"task": task} if task is not None else {})}
    ring = account.keys(org)
    opened = [open_item(account, org, (WG, wg), item, ring=ring) for item in scope_events(account, wg, query)]
    newest: dict[str, bool] = {}
    for event in opened:
        if event is not None:
            newest[str(event["task"])] = event.get("locked") is True
    if task is not None and opened and opened[-1] is None:
        newest[task] = True
    return newest_meta(opened), {found for found, locked in newest.items() if locked}


def ticket_meta(account: Account, org: str, wg: str, task: str | None = None) -> dict[str, dict[str, str]]:
    """Task ID -> the sealed fields of the workgroup's tasks (of `task` alone when given), `newest_meta`."""
    return meta_state(account, org, wg, task)[0]


def editable_meta(account: Account, org: str, wg: str, task: str) -> dict[str, str]:
    """The sealed fields a new `task.meta` of `task` builds on, read from the task's own events (hub filter `task`):
    `meta_locked` when its newest one cannot be opened here, instead of a merge over an older readable one."""
    found, locked = meta_state(account, org, wg, task)
    if task in locked:
        raise _invalid("meta_locked")
    return found.get(task, {})


def merged_meta(current: Mapping[str, str], changed: Mapping[str, str]) -> dict[str, str]:
    """The full set a new `task.meta` carries: the current fields with the changed ones (a title is required)."""
    merged = {**current, **changed}
    if "title" not in merged:
        raise PlatformError("invalid_argument", reason="title_missing")
    return merged


def answered_task(answer: Mapping[str, Any], task: str) -> dict[str, Any]:
    """The task row of a hub answer, which must name the task (`hub_refused`/`response_invalid` otherwise)."""
    row = answer.get("task")
    if not isinstance(row, dict) or row.get("task_id") != task:
        raise PlatformError("hub_refused", reason="response_invalid")
    return row


def _meta_view(meta: Mapping[str, str]) -> dict[str, str | None]:
    return {name: meta.get(name) or None for name in ("description", "github_org", "github_repo")}


def status_of(row: Mapping[str, Any]) -> str:
    """The row's status; derived from the state for a hub before ADR-107."""
    status = row.get("status")
    if isinstance(status, str) and status in STATUSES:
        return status
    return "completed" if row.get("state") == "closed" else "inProgress"


def row_fields(row: Mapping[str, Any], topic_names: Mapping[str, str]) -> dict[str, Any]:
    """The plaintext ticket fields of a task row, with the topic's name."""
    topic = row.get("topic_id")
    return {
        "status": status_of(row),
        "urgency": row.get("urgency") or "normal",
        "assignee_id": row.get("assignee_id"),
        "topic_id": topic,
        "topic": topic_names.get(str(topic)) if topic else None,
    }


# --- people ---


def person_names(account: Account, org: str) -> dict[str, str]:
    """User ID -> the name the member directory shows for that person: its own or an admin-given name, else the name
    its agent account gave itself (an agent with an identity of its own, ADR-082, writes the profile of its user)."""
    state = account.org_log(org).state
    found: dict[str, str] = {}
    agents: dict[str, str] = {}
    for member, name in account.names(org).members.items():
        principal = state.principals.get(member)
        if principal is not None and principal.kind == USER:
            found[member] = name
        elif principal is not None and principal.kind == AGENT:
            agents.setdefault(state.acting(member), name)
    return {**agents, **found}


def assignee_id(account: Account, org: str, value: str | None) -> str | None:
    """`me`, a user ID of the organization or None (`invalid_argument` for anyone else)."""
    if value is None:
        return None
    user = account.user_id if value == ME else uuid_argument(value)
    found = account.org_log(org).state.member(user)
    if found is None or found.kind != USER:
        raise _invalid("assignee_unknown")
    return user


def _topic_choice(account: Account, org: str, topic: str | None, new_topic: str | None) -> str | None:
    if topic is not None and new_topic is not None:
        raise _invalid("topic_twice")
    if new_topic is not None:
        return str(topic_create(account, org, new_topic)["topic_id"])
    return None if topic is None else uuid_argument(topic)


# --- capture, edit, start ---


@dataclass(frozen=True)
class Ticket:
    """What `task capture` and `task edit` were given (None: not given; `""` clears a sealed text field)."""

    title: str | None = None
    description: str | None = None
    github_org: str | None = None
    github_repo: str | None = None
    urgency: str | None = None
    assignee: str | None = None
    topic: str | None = None
    new_topic: str | None = None
    status: str | None = None
    fields: tuple[str, ...] = ()
    """`--field "<name>=<value>"` of the topic's custom fields (ADR-455 section 2; an empty value clears)."""
    labels: tuple[str, ...] = ()
    unlabels: tuple[str, ...] = ()

    def sealed(self) -> dict[str, str]:
        given = {name: getattr(self, name) for name in META_FIELDS}
        return {name: value for name, value in given.items() if value is not None}

    def custom(self) -> bool:
        """It names custom field values or labels."""
        return bool(self.fields or self.labels or self.unlabels)


@dataclass(frozen=True)
class Custom:
    """The new full set of a task's `task.fields`, the definitions of its topic it was checked against, and the user's
    own change: the `--field` values (`assigned`, None clears) and the labels `added` and `removed`."""

    values: dict[str, Any]
    labels: list[str]
    defined: list[dict[str, Any]]
    changed: dict[str, Any]
    assigned: dict[str, Any]
    added: list[str]
    removed: list[str]


def custom_changes(
    account: Account, org: str, topic: str | None, current: customfields.Stored, ticket: Ticket
) -> Custom | None:
    """The values and labels after `ticket`'s `--field`, `--label` and `--unlabel` on the task's current set (None when
    it names none); a task whose current set is locked is refused (`fields_locked`), as is `--field` without a
    topic (`topic_missing`)."""
    if not ticket.custom():
        return None
    if current.locked:
        raise _invalid("fields_locked")
    assigned: dict[str, Any] = {}
    defined: list[dict[str, Any]] = []
    if ticket.fields:
        if topic is None:
            raise _invalid("topic_missing")
        defined = customfields.definitions(account, org, topic).get(topic, [])
        assigned = customfields.assignment(defined, ticket.fields, current.values)
    values = customfields.applied(current.values, assigned)
    if len(values) > customfields.VALUES_MAX:  # refused before the task's other fields are written
        raise _invalid("values_too_many")
    added: list[str] = []
    removed: list[str] = []
    found = list(current.labels)
    if ticket.labels or ticket.unlabels:
        known = labels.labels(account, org)
        added = [labels.resolve(known, name, offered=True) for name in ticket.labels]
        removed = [labels.resolve(known, name) for name in ticket.unlabels]
        found = customfields.with_labels(current.labels, added, removed)
    changed = {key: value for key, value in values.items() if current.values.get(key) != value}
    return Custom(values, found, defined, changed, assigned, added, removed)


def write_fresh(account: Account, place: tuple[str, str, str], custom: Custom) -> None:
    """Writes the user's change of `custom` on the task's values read again right before the write (ADR-455 section 2
    "Concurrent writers"; past the command's read cache, `Account.fresh_reads`): a value or label another writer set
    since the first read stays, only the `--field`, `--label` and `--unlabel` of this edit are applied; values that
    cannot be opened (any more) are refused (`fields_locked`), never overwritten."""
    org, wg, task = place
    with account.fresh_reads():
        fresh = customfields.task_values(account, org, wg, [task])[task]
    if fresh.locked:
        raise _invalid("fields_locked")
    values = customfields.applied(fresh.values, custom.assigned)
    found = customfields.with_labels(fresh.labels, custom.added, custom.removed)
    customfields.write(account, place, values, found)


def _check_unique(account: Account, org: str, topic: str | None, task: str, custom: Custom | None) -> None:
    if custom is not None and topic is not None:
        customfields.check_unique(account, org, topic, custom.defined, (task, custom.changed))


def _check_moved(
    account: Account, org: str, topic: str, task: str, values: customfields.Stored | Mapping[str, Any]
) -> None:
    """A task moved into `topic` keeps its values: every unique text of them is checked against that topic's tasks
    (`unique_taken`). Values this user cannot open cannot be checked (`unique_unchecked`) - only when that topic has a
    unique text field; into a topic without one the task moves."""
    defined = customfields.definitions(account, org, topic).get(topic, [])
    if not any(field.get("unique") for field in defined):
        return
    if isinstance(values, customfields.Stored):
        if values.locked:
            raise _invalid("unique_unchecked")
        values = values.values
    customfields.check_unique(account, org, topic, defined, (task, values))


def custom_view(account: Account, org: str, wg: str, task: str, topic: str | None) -> dict[str, Any]:
    """The task's custom fields (`customfields.view`, a unique text another task of the topic holds marked
    `not_unique`; null when that cannot be checked here) and labels, as `task show` prints them."""
    stored = customfields.task_values(account, org, wg, [task])[task]
    defined = customfields.definitions(account, org) if topic is not None or stored.values else {}
    known = labels.labels(account, org) if stored.labels else {}
    own = defined.get(topic, []) if topic is not None else []
    doubled: set[str] | None = set()
    if customfields.unique_values(own, stored.values):
        # the hint never fails `task show`, `capture` or `edit` after their writes: a workgroup whose tasks cannot be
        # read (`topic_scan`) or a task whose values cannot be opened leaves it null
        tasks, complete = customfields.topic_scan(account, org, str(topic))
        try:
            doubled = customfields.taken(tasks, own, (task, stored.values)) if complete else None
        except PlatformError as error:  # `unique_unchecked`, the only refusal of `taken`
            refusals.not_read("not_unique", error, task_id=task)
            doubled = None
    return {
        "fields": customfields.view(defined, topic, stored, doubled),
        "labels": labels.named(known, stored.labels),
        "fields_locked": stored.locked,
    }


class RowFilter:
    """The filters of the lists applied here to the opened `task.fields` of the rows (ADR-455): a label, custom field
    values (`customfields.matches_rule`; a row whose values are locked passes none) and "not unique".

    "Not unique" never fails on a read (as the web's scan, ADR-455 section 2): a task of a topic with a unique field
    whose values are locked is unknown, never "no value" (`unchecked`, its ID), and a workgroup that cannot be read
    leaves the scan incomplete (`complete` false); the lists answer both (`complete`, `unchecked`)."""

    def __init__(self, label: str | None, rules: Mapping[str, Mapping[str, Any]], not_unique: bool) -> None:
        self.label, self.rules, self.not_unique = label, rules, not_unique
        self.doubled: dict[str, set[str]] = {}
        self.unchecked: set[str] = set()
        self.complete = True

    def doubled_tasks(self, account: Account, org: str, topics: Iterable[str]) -> set[str]:
        """The tasks of these topics whose unique text another task of the topic holds (each topic read once)."""
        for topic in topics:
            if topic not in self.doubled:
                fields = customfields.definitions(account, org, topic).get(topic, [])
                unique = any(field.get("unique") for field in fields)
                tasks, complete = customfields.topic_scan(account, org, topic) if unique else ([], True)
                self.doubled[topic] = customfields.duplicated(tasks, fields)
                self.unchecked |= {str(row.get("task_id")) for _wg, row, stored in tasks if stored.locked}
                self.complete = self.complete and complete
        return {task for topic in topics for task in self.doubled[topic]}

    def checked(self) -> dict[str, Any]:
        """What the lists answer of "not unique": `complete` (every task of the topics read and opened) and the
        count of tasks whose values are unknown (`unchecked`)."""
        return {"complete": self.complete and not self.unchecked, "unchecked": len(self.unchecked)}

    def matches(self, stored: customfields.Stored, doubled: bool) -> bool:
        if self.label is not None and self.label not in stored.labels:
            return False
        if self.rules and stored.locked:
            return False
        if not all(customfields.matches_rule(rule, stored.values.get(f)) for f, rule in self.rules.items()):
            return False
        return doubled or not self.not_unique

    def keep(
        self, account: Account, org: str, rows: list[dict[str, Any]], values: customfields.Values
    ) -> list[dict[str, Any]]:
        """The rows (of one workgroup, `values` its reader) that pass."""
        stored = values.of(str(row.get("task_id")) for row in rows)
        topics = {str(row["topic_id"]) for row in rows if row.get("topic_id")} if self.not_unique else set()
        doubled = self.doubled_tasks(account, org, topics)
        return [row for row in rows if self.matches(stored[str(row.get("task_id"))], row.get("task_id") in doubled)]


class Nothing(RowFilter):
    """A filter on a label or field the organization does not have: no row passes."""

    def __init__(self) -> None:
        super().__init__(None, {}, False)

    def keep(
        self, account: Account, org: str, rows: list[dict[str, Any]], values: customfields.Values
    ) -> list[dict[str, Any]]:
        return []


def row_filter(account: Account, org: str, filters: Filters | None, *, strict: bool) -> RowFilter | None:
    """The `RowFilter` of the list filters (None without one). A label or field the organization does not have is
    `label_unknown`/`field_unknown` when `strict` (one organization), else it matches nothing there."""
    if filters is None or not filters.custom():
        return None
    try:
        label = None if filters.label is None else labels.resolve(labels.labels(account, org), filters.label)
        rules: dict[str, dict[str, Any]] = {}
        if filters.fields:
            defined = customfields.definitions(account, org)
            every = [field for fields in defined.values() for field in fields]
            own = defined.get(str(filters.topic), []) if filters.topic not in (None, NONE) else every
            rules = customfields.list_rules(own, filters.fields)
    except PlatformError as error:
        if strict or error.fields.get("reason") not in ("label_unknown", "field_unknown"):
            raise
        return Nothing()
    return RowFilter(label, rules, filters.not_unique)


def captured_meta(ticket: Ticket) -> dict[str, str]:
    """The sealed fields of a new captured task (a title, no status; empty fields left out)."""
    if ticket.title is None or ticket.status is not None:
        raise PlatformError("invalid_argument")
    return {name: value for name, value in checked_meta(ticket.sealed()).items() if value != ""}


def capture_request(
    account: Account,
    place: tuple[str, str, str],
    meta: Mapping[str, str],
    plain: Mapping[str, Any],
    imported: bool,
    *,
    ordered: Sequence[dict[str, object]] = (),
) -> dict[str, Any]:
    """`POST /v1/tasks` of a captured task `place` = (org, wg, task) with its sealed `task.meta` and the plaintext
    fields; `imported` marks a task of `task import` (ADR-455 section 7: an older hub refuses the field,
    `hub_outdated`); `ordered` the sealed texts of its first to-dos (`ordertodos.sealed`), sent as `todos` (none: the
    request of before). The task row of the answer."""
    org, wg, task = place
    event = seal(account, org, (WG, wg), "task.meta", dict(meta), wg=wg, task=task)
    body = {
        "task_id": task,
        "wg_id": wg,
        "events": [event],
        **plain,
        **({"imported": True} if imported else {}),
        **ordertodos.field(ordered),
    }
    try:
        answer = account.call("POST", "/v1/tasks", body)
    except PlatformError as error:
        pointers = error.detail.get("pointers")
        if imported and isinstance(pointers, list) and "/imported" in pointers:
            raise customfields.outdated() from None
        raise
    return answered_task(answer, task)


def task_capture(
    account: Account,
    wg: str,
    ticket: Ticket,
    task_id: str | None = None,
    handling: str | None = None,
    *,
    todos: Sequence[str] | None = None,
    early_compaction: bool = True,
) -> dict[str, Any]:
    """`task capture`: a task without an agent (module docstring), with its custom field values and labels; `task_id`
    the ID to use (`--id`, checked before anything is written), else a new one; `handling` (`todo`, ADR-1012, checked
    by the caller with `handling.chosen`) is sent and named in the answer, None sends none. `todos` (the texts
    `ordertodos.chosen` checked, with the hub's switch) are sealed once as the task's first to-dos and sent with it, so
    every send of the body names the same events; the answer names each with its text's event. `early_compaction` False
    is sent and named in the answer (`tasks.task_create`): the sessions the task gets once it starts follow it. A
    failure after which the task may exist all the same (`hub.may_have_taken_effect`) names its `task_id`, so the
    command is repeated with `--id`, and so does every failure after the task was captured (it exists); a failure after
    `--new-topic` wrote its topic, or may have, names it (`topic_id`), so the repetition takes `--topic` instead."""
    task = uuid7() if task_id is None else uuid_argument(task_id)
    meta = captured_meta(ticket)
    plain: dict[str, Any] = {}
    if ticket.urgency is not None:
        plain["urgency"] = checked_code(ticket.urgency, URGENCIES, "urgency_invalid")
    org = find_org(account, uuid_argument(wg))
    person = assignee_id(account, org, ticket.assignee)
    if person is not None:
        plain["assignee_id"] = person
    topic = _topic_choice(account, org, ticket.topic, ticket.new_topic)  # a lost write of it names it (`topic_create`)
    if topic is not None:
        plain["topic_id"] = topic
    if handling is not None:
        plain["handling"] = handling
    choice = {} if early_compaction else {"early_compaction": False}
    plain.update(choice)
    captured = False
    try:
        custom = custom_changes(account, org, topic, customfields.EMPTY, ticket)
        _check_unique(account, org, topic, task, custom)
        ordered = ordertodos.sealed(account, (org, wg, task), todos)  # once: every send names the same events
        try:
            row = capture_request(account, (org, wg, task), meta, plain, False, ordered=ordered)
        except PlatformError as error:
            if may_have_taken_effect(error):
                error.fields.setdefault("task_id", task)  # its answer may be lost: `--id` with it creates no second
            raise
        captured = True
        if custom is not None:
            customfields.write(account, (org, wg, task), custom.values, custom.labels)
        return {
            "org_id": org,
            "wg_id": wg,
            "task_id": task,
            "url": task_url(account, org, task),
            "number": row.get("number"),
            **{name: meta.get(name) for name in META_FIELDS},
            **row_fields(row, topics(account, org) if topic is not None else {}),
            **(custom_view(account, org, wg, task, topic) if custom is not None else {}),
            **({"handling": handling} if handling is not None else {}),
            **choice,
            **ordertodos.answer(ordered),
        }
    except PlatformError as error:
        if captured:
            # the task exists (maybe without its values, which `task edit` sets): the refusal names it, and a
            # repetition with `--id` answers it instead of capturing a second one
            error.fields["task_id"] = task
        if ticket.new_topic is not None:
            # the topic of `--new-topic` is written: the failure names it, and a repetition takes `--topic` with it
            error.fields.setdefault("topic_id", topic)
        raise


def _task_row(account: Account, task: str) -> dict[str, Any]:
    return answered_task(account.call("GET", f"/v1/tasks/{segment(uuid_argument(task))}"), task)


def plain_changes(ticket: Ticket) -> dict[str, Any]:
    """The plaintext fields `task edit` names that need no organization: status and urgency, and `none` for person
    or topic (the rest is resolved against the organization)."""
    plain: dict[str, Any] = {}
    if ticket.status is not None:
        plain["status"] = checked_code(ticket.status, STATUSES, "status_invalid")
    if ticket.urgency is not None:
        plain["urgency"] = checked_code(ticket.urgency, URGENCIES, "urgency_invalid")
    if ticket.assignee == NONE:
        plain["assignee_id"] = None
    if ticket.topic == NONE:
        plain["topic_id"] = None
    return plain


def task_edit(account: Account, task: str, ticket: Ticket) -> dict[str, Any]:
    """`task edit`: the given fields of the task (module docstring)."""
    sealed = checked_meta(ticket.sealed())
    plain = plain_changes(ticket)
    row = _task_row(account, task)
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    if ticket.assignee not in (None, NONE):
        plain["assignee_id"] = assignee_id(account, org, ticket.assignee)
    if ticket.topic not in (None, NONE) or ticket.new_topic is not None:
        plain["topic_id"] = _topic_choice(account, org, ticket.topic, ticket.new_topic)
    if not sealed and not plain and not ticket.custom():
        raise PlatformError("invalid_argument")
    custom = None
    topic = plain["topic_id"] if "topic_id" in plain else row.get("topic_id")
    moved = plain.get("topic_id") is not None and plain["topic_id"] != row.get("topic_id")
    if ticket.custom() or moved:
        current = customfields.task_values(account, org, wg, [task])[task]
        custom = custom_changes(account, org, topic, current, ticket)
        if moved:
            _check_moved(account, org, str(topic), task, current if custom is None else custom.values)
        else:
            _check_unique(account, org, topic, task, custom)
    if sealed:
        merged = merged_meta(editable_meta(account, org, wg, task), sealed)
        post_event(account, seal(account, org, (WG, wg), "task.meta", merged, wg=wg, task=task))
    if plain:
        row = answered_task(account.call("PUT", f"/v1/tasks/{segment(task)}/fields", plain), task)
    if custom is not None:
        write_fresh(account, (org, wg, task), custom)
    return ticket_show(account, task, row)


def ticket_show(account: Account, task: str, row: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The task's ticket: its plaintext and sealed fields, custom field values and labels."""
    found = row if row is not None else _task_row(account, task)
    wg = str(found["wg_id"])
    org = find_org(account, wg)
    meta = ticket_meta(account, org, wg, task).get(task, {})
    names = topics(account, org) if found.get("topic_id") else {}
    topic = found.get("topic_id")
    return {
        "task_id": task,
        "url": task_url(account, org, task),
        "org_id": org,
        "wg_id": wg,
        "number": found.get("number"),
        "state": found.get("state"),
        "title": meta.get("title"),
        **_meta_view(meta),
        **row_fields(found, names),
        **custom_view(account, org, wg, task, str(topic) if topic else None),
        "agent_started": found.get("main_session_id") is not None,
    }


def start_text(meta: Mapping[str, str]) -> str:
    """The first prompt of a captured task: its title, a blank line and its description (as the web client)."""
    title = meta.get("title", "")
    description = meta.get("description", "")
    return f"{title}\n\n{description}" if description else title


def start_prompt(meta: Mapping[str, str], text: str | None) -> str:
    """The first prompt: `text` when given, else `start_text`; never blank (`invalid_argument`)."""
    prompt = text if text is not None else start_text(meta)
    if not prompt.strip():
        raise _invalid("prompt_missing")
    return prompt


def task_start(
    account: Account, task: str, text: str | None = None, model: str | None = None, handling: str | None = None
) -> dict[str, Any]:
    """`task start`: the task's agent starts with its first prompt (default `start_text`); with `model` the task's model
    is chosen first (`PUT /v1/tasks/{task}/model`, ADR-641), so the main session starts on it; with `handling`
    (`session` or `orchestrator`, ADR-1012, checked by the caller with `handling.chosen`) the task's handling is
    changed before that (`PUT /v1/tasks/{task}/handling`). Without it nothing is sent: the hub starts a to-do as
    `session` with its role model, and a handling chosen before stays."""
    from agent_platform.tasks import task_prompt  # noqa: PLC0415 - tasks imports this module

    chosen = model_choice(model)
    row = _task_row(account, task)
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    prompt = start_prompt(ticket_meta(account, org, wg, task).get(task, {}), text)
    handled = {} if handling is None else {"handling": change_handling(account, task, handling)["handling"]}
    if chosen is not None:
        set_task_model(account, task, chosen)
    started = task_prompt(account, task, prompt)
    return {**started, "status": status_of(_task_row(account, task)), "model_id": chosen, **handled}


# --- agreements with people: the replies on a task captured for another person (ADR-351) ---

REPLIES_WAIT_MAX = 3600
REPLIES_POLL_S = 5.0


def _replies_once(account: Account, task: str, after: str | None) -> dict[str, Any]:
    """The task's status and its whiteboard entries after `after` (an entry ID; None: all), oldest first."""
    row = _task_row(account, task)
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    board = whiteboards.read_board(account, whiteboards.Location("task", org, wg, task))
    entries = sorted((draft for draft in board.entries.values() if not draft.deleted), key=lambda draft: draft.seq)
    if after is not None:
        known = [draft.id for draft in entries]
        if after not in known:
            raise PlatformError("not_found", reason="entry_unknown")
        entries = entries[known.index(after) + 1 :]
    names = account.names(org).members
    own = {account.user_id, account.agent_id}
    replies = [{**draft.item(names), "mine": draft.author in own} for draft in entries]
    status = status_of(row)
    return {
        "task_id": task,
        "url": task_url(account, org, task),
        "org_id": org,
        "wg_id": wg,
        "status": status,
        "state": row.get("state"),
        "assignee_id": row.get("assignee_id"),
        "replies": replies,
        "answered": status == "completed" or any(not reply["mine"] for reply in replies),
        "next_after": replies[-1]["entry_id"] if replies else after,
    }


def task_replies(
    account: Account,
    task: str,
    after: str | None = None,
    wait: int = 0,
    *,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """`task replies`: the way back of an agreement with a person (ADR-351). The messages on the task's whiteboard
    after `after` and whether the other side answered (a message of someone else, or the task completed); with
    `wait` (0-3600 s) it waits for that answer, polling, and says `timed_out` when none came."""
    if not 0 <= wait <= REPLIES_WAIT_MAX:
        raise _invalid("wait_invalid")
    now, pause = clock or time.monotonic, sleep or time.sleep
    until = now() + wait
    while True:
        found = _replies_once(account, uuid_argument(task), after)
        if found["answered"] or now() >= until:
            return {**found, "timed_out": wait > 0 and not found["answered"]}
        pause(max(0.0, min(REPLIES_POLL_S, until - now())))


# --- the list ---


@dataclass(frozen=True)
class Filters:
    """The ticket filters of `task list` (None: no filter)."""

    status: str | None = None
    urgency: str | None = None
    assignee: str | None = None
    topic: str | None = None
    github_org: str | None = None
    github_repo: str | None = None
    overview: str | None = None
    label: str | None = None
    """A label's name or ID (ADR-455 section 3): applied here to the opened `task.fields`, never sent to the hub."""
    fields: tuple[str, ...] = ()
    """`--field` filters on custom field values (`customfields.list_rules`), applied here as the label."""
    not_unique: bool = False
    """Only tasks whose unique field's text another task of the topic holds too, found here."""

    def custom(self) -> bool:
        """It filters on the opened `task.fields`."""
        return self.label is not None or bool(self.fields) or self.not_unique

    def query(self, account: Account, org: str) -> dict[str, str]:
        """The hub's filters (`status`, `urgency`, `assignee`, `topic`, `overview`)."""
        found: dict[str, str] = {}
        if self.overview is not None and self.overview != STALLED:  # `stalled` is found here (`agent_platform.stalled`)
            found["overview"] = checked_code(self.overview, OVERVIEWS, "overview_invalid").replace("-", "_")
        if self.status is not None:
            found["status"] = checked_code(self.status, STATUSES, "status_invalid")
        if self.urgency is not None:
            found["urgency"] = checked_code(self.urgency, URGENCIES, "urgency_invalid")
        if self.assignee is not None:
            found["assignee"] = NONE if self.assignee == NONE else str(assignee_id(account, org, self.assignee))
        if self.topic is not None:
            found["topic"] = NONE if self.topic == NONE else uuid_argument(self.topic)
        return found

    def sealed(self) -> bool:
        return self.github_org is not None or self.github_repo is not None

    def matches(self, meta: Mapping[str, str]) -> bool:
        """The GitHub filters over the opened fields (case-insensitive, as GitHub names)."""
        org = (meta.get("github_org") or "").lower()
        repo = (meta.get("github_repo") or "").lower()
        if self.github_org is not None and org != self.github_org.lower():
            return False
        return self.github_repo is None or repo == self.github_repo.lower()


def list_query(account: Account, org: str, filters: Filters | None) -> str:
    """The query string of the hub's filters, `&`-prefixed (empty without); a finer situation of the overview is the
    hub's query `situation`, the overviews its query `overview`."""
    found = {} if filters is None else filters.query(account, org)
    hub = {("situation" if key == "overview" and value in SITUATIONS else key): value for key, value in found.items()}
    return f"&{urlencode(hub)}" if hub else ""
