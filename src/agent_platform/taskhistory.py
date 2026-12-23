"""The history of a task in the agent tool (ADR-455 section 1; twin of the web's tab "History"): `task history`.

Not a store of its own: it joins two verified sources here.

1. **The audit rows of the task** (`GET /v1/orgs/{org}/audit?task=<id>`), paged from the newest to the start (at most
   `PAGES` pages of `PAGE` rows; `complete` false and `read_back_to` say how far it read otherwise). Used: `task.create`
   (created, captured or imported, with the initial status, urgency, person and topic when the hub recorded them -
   else they are `not recorded`), `task.fields` (status, urgency, person, topic: the new value, the old one is the
   previous one of the history), `task.close` and `task.link`/`task.unlink`. The other rows (`event.append` among them)
   add nothing the signed events do not carry.
2. **The task's signed events** `task.meta` and `task.fields`, verified and opened like every event; consecutive ones
   are compared field by field (title, description, GitHub organisation, repository, every custom field value, the
   labels), the author and the time from the signed envelope. An event this user cannot open is an entry `locked`, and
   the next value of a field after it has the old value `locked` - never an empty one. An event that fails
   verification is no entry (`unverified` counts it), but the next value after it starts from `locked` as well.

Entries come oldest first: `{at, actor_id, actor_kind, actor, by_agent, field, field_id, old, new, source}` - `actor`
the person's name from the member directory (for an agent account the name of its person), `by_agent` for an agent
account or a main agent or subagent, `field_id` the custom field's ID (None otherwise), `source` `audit` or `event`.
An entry of a change an automation rule made carries `rule_id` and `run_id` besides, with the hub as its actor
(ADR-906 section 8).
A person is shown by name where the directory has one, a topic by its name, a choice by its option's label. The other
task of a link is shown by its ID when this user reads it, `unreadable` after the hub's `404`, and `unchecked` beyond
the `READS_MAX` tasks one history asks about (`links_checked: false`); its `url` is the link of its page when this user
reads it, else null. The answer carries the task's own link `url` (`agent_platform.weblinks`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from agent_platform import customfields, labels, tickets, weblinks
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, rows_of, uuid_argument
from agent_platform.hub import segment
from agent_platform.inbox import audit_row
from agent_platform.orgs import find_org
from agent_platform.reader import scope_events, scope_seq
from agent_platform.sessions import task_row
from agent_platform.tasklinks import SEEN_IN
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.log.state import AGENT, WG

PAGE = 200
PAGES = 20
NOT_RECORDED = "not recorded"
READS_MAX = 50
"""The most other tasks of links one history asks the hub about."""
UNREADABLE = "unreadable"
"""The other task of a link this user cannot read (the hub answered `404`): never its ID."""
UNCHECKED = "unchecked"
"""The other task of a link beyond the `READS_MAX` tasks asked about: not known to be readable, so never its ID; the
history says so with `links_checked: false`."""
LOCKED = customfields.LOCKED
AGENT_ACTORS = ("main_agent", "subagent")
PLAIN = {"status": "status", "urgency": "urgency", "assignee_id": "person", "topic_id": "topic"}
EVENT_KINDS = ("task.meta", customfields.VALUES_KIND)


def audit_rows(account: Account, org: str, task: str) -> tuple[list[dict[str, Any]], bool, str | None]:
    """The task's audit rows oldest first, whether the start was reached (the hub named no further page: complete by
    the cursor, not by the rows, which may all be filtered out) and, when not, the time of the oldest one read (None
    when none was used)."""
    rows: list[dict[str, Any]] = []
    before: str | None = None
    for _page in range(PAGES):
        # only the task's own actions (`task.*`, as the web asks): the read rows do not use up the pages
        query = {"task": task, "action": "task", "limit": str(PAGE), **({"before": before} if before else {})}
        answer = account.call("GET", f"/v1/orgs/{segment(org)}/audit?{urlencode(query)}")
        rows += [row for row in rows_of(answer, "rows") if audit_row(row) and row.get("task_id") == task]
        following = answer.get("next_before")
        if not isinstance(following, str):
            return list(reversed(rows)), True, None
        before = following
    rows.reverse()
    return rows, False, rows[0]["at"] if rows else None


class Join:
    """Builds the entries (module docstring) with the names of one organization."""

    def __init__(self, account: Account, org: str) -> None:
        self.account = account
        self.org = org
        self.reads: dict[str, bool] = {}
        self.links_checked = True
        self.state = account.org_log(org).state
        self.people = tickets.person_names(account, org)
        self.topics = tickets.topics(account, org)
        self.defined = customfields.definitions(account, org)
        self.fields = {field["id"]: field for fields in self.defined.values() for field in fields}
        self.labels = labels.labels(account, org)
        self.entries: list[tuple[int, Any, int, dict[str, Any]]] = []

    def name_of(self, principal: object) -> str | None:
        """The person's name of a user, or of the person an agent account acts for (None when unknown)."""
        if not isinstance(principal, str):
            return None
        person = self.state.acting(principal) if principal in self.state.principals else principal
        return self.people.get(person)

    def person(self, user: object) -> object:
        return self.people.get(user, user) if isinstance(user, str) else user

    def plain(self, key: str, value: object) -> object:
        if key == "assignee_id":
            return self.person(value)
        if key == "topic_id" and isinstance(value, str):
            return self.topics.get(value, value)
        return value

    def add(
        self, at: object, actor: Mapping[str, Any], field: str, change: tuple[object, object], **extra: Any
    ) -> None:
        """One entry; `at` is a checked time (an audit row's, or a verified event's header)."""
        entry = {
            "at": at,
            **actor,
            "field": field,
            "field_id": extra.get("field_id"),
            "old": change[0],
            "new": change[1],
            "source": extra["source"],
        }
        self.entries.append((0 if extra.get("creation") else 1, parse_time(at), len(self.entries), entry))

    def sorted(self) -> list[dict[str, Any]]:
        """The creation first (its sealed first `task.meta` is signed a moment before the hub's audit row), then oldest
        first; entries of the same time in the order they were added (audit rows before events)."""
        return [item[-1] for item in sorted(self.entries, key=lambda item: item[:3])]

    # --- the audit rows ---

    def audit_actor(self, row: Mapping[str, Any]) -> dict[str, Any]:
        kind = row["actor_kind"]
        person = row.get("on_behalf_of") if kind in AGENT_ACTORS else row.get("actor_id")
        found = {
            "actor_id": row.get("actor_id"),
            "actor_kind": kind,
            "actor": self.name_of(person),
            "by_agent": kind in AGENT_ACTORS or isinstance(row.get("agent_id"), str),
        }
        given = row.get("detail")
        detail: Mapping[str, Any] = given if isinstance(given, dict) else {}
        rule = detail.get("rule_id")
        if isinstance(rule, str):
            # a change an automation rule made (ADR-906 section 8, WM-14): the hub is the actor, the rule and its run
            # name it; its name is the sealed `rule.profile` (`agent-platform automation show`)
            found.update({"rule_id": rule, "run_id": detail.get("run_id")})
        return found

    def audit(self, rows: list[dict[str, Any]]) -> None:
        current: dict[str, object] = dict.fromkeys(PLAIN, NOT_RECORDED)
        # a status set to completed and the close it causes are written at one moment: the status first
        ordered = sorted(rows, key=lambda row: (parse_time(row["at"]), row["action"] == "task.close"))
        for row in ordered:
            actor, detail, action = self.audit_actor(row), row["detail"], row["action"]
            at = row["at"]
            if action == "task.create":
                made = "imported" if detail.get("imported") else "captured" if detail.get("captured") else "created"
                self.add(at, actor, "task", (None, made), source="audit", creation=True)
                # a captured or imported task starts as todo, a task created with an agent as inProgress: the status
                # the hub stores in that case (`agent_hub.tasks.service`, the column default of `0044_captured_tasks`)
                current["status"] = "todo" if made != "created" else "inProgress"
                if "urgency" in detail:  # a hub of ADR-455 records the initial values
                    current.update({key: detail.get(key) for key in ("urgency", "assignee_id", "topic_id")})
                for key, name in PLAIN.items():
                    if current[key] not in (None, NOT_RECORDED):
                        initial = (None, self.plain(key, current[key]))
                        self.add(at, actor, name, initial, source="audit", creation=True)
            elif action == "task.fields":
                self.fields_row(at, actor, detail, current)
            elif action == "task.close":
                self.add(at, actor, "state", ("open", "closed"), source="audit")
                current["status"] = "completed"  # closing completes the task
            elif action in ("task.link", "task.unlink"):
                self.link_row(at, actor, detail, action == "task.link")

    def fields_row(
        self, at: object, actor: dict[str, Any], detail: Mapping[str, Any], current: dict[str, object]
    ) -> None:
        """A `task.fields` row: each changed code with its old value; a status that leaves `completed` reopens."""
        for key, name in PLAIN.items():
            if key in detail and detail[key] != current[key]:
                old = current[key]
                self.add(at, actor, name, (self.plain(key, old), self.plain(key, detail[key])), source="audit")
                if key == "status" and old == "completed" and detail[key] != "completed":
                    self.add(at, actor, "state", ("closed", "open"), source="audit")
                current[key] = detail[key]

    def link_row(self, at: object, actor: dict[str, Any], detail: Mapping[str, Any], linked: bool) -> None:
        """A `task.link`/`task.unlink` row, the other task `unreadable` when this user cannot read it and `unchecked`
        when it was not asked about."""
        kind, direction, other = detail.get("kind"), detail.get("direction"), detail.get("other_task_id")
        relation = SEEN_IN.get(str(kind), kind) if direction == "in" else kind
        seen = self.readable(other) if isinstance(other, str) else False
        shown = other if seen else UNCHECKED if seen is None else UNREADABLE
        # the other task's link only when this user reads it (a link joins two tasks of one organization)
        url = weblinks.task_url(self.account, self.org, shown) if seen else None
        link = {"link_id": detail.get("link_id"), "relation": relation, "task_id": shown, "url": url}
        self.add(at, actor, "link", (None, link) if linked else (link, None), source="audit")

    def readable(self, task: str) -> bool | None:
        """Whether this user reads the task (`GET /v1/tasks/{task}`; only a `404` means no), asked once per task and
        for at most `READS_MAX` tasks of one history, as the web; beyond that it is not known (None, and
        `links_checked` false)."""
        if task not in self.reads and len(self.reads) >= READS_MAX:
            self.links_checked = False
            return None
        if task not in self.reads:
            try:
                task_row(self.account, task)
                self.reads[task] = True
            except PlatformError as error:
                if error.fields.get("hub_error") != "not_found":
                    raise
                self.reads[task] = False
        return self.reads[task]

    # --- the signed events ---

    def event_actor(self, author: str) -> dict[str, Any]:
        principal = self.state.principals.get(author)
        kind = principal.kind if principal is not None else None
        return {
            "actor_id": author,
            "actor_kind": kind,
            "actor": self.name_of(author) if principal is not None else None,
            "by_agent": kind == AGENT,
        }

    def value(self, field_id: str, value: object) -> object:
        return customfields.display(self.fields.get(field_id), value)

    def label_names(self, ids: list[str]) -> list[object]:
        return [row["name"] or row["label_id"] for row in labels.named(self.labels, ids)]

    def events(self, events: list[dict[str, Any]]) -> None:
        meta: dict[str, object] = {}
        stored: customfields.Stored | None = None
        locked = dict.fromkeys(EVENT_KINDS, False)
        for event in events:
            if event.get("unverified"):
                # an event that failed verification shows nothing, but what it changed is unknown: the next readable
                # event of its kind starts from locked, as after a locked one (the web's history alike)
                locked[str(event["kind"])] = True
                continue
            actor, at, kind = self.event_actor(str(event["author"])), event["ts"], str(event["kind"])
            if event.get("locked"):
                self.add(at, actor, kind, (None, LOCKED), source="event")
                locked[kind] = True
                continue
            body = event["body"] if isinstance(event.get("body"), dict) else {}
            if kind == "task.meta":
                for name in tickets.META_FIELDS:
                    value = body.get(name)
                    if not isinstance(value, str):
                        continue
                    # an empty text names no change: after a locked or unverified event ("locked -> none" says
                    # nothing, as `values`), and against no earlier text
                    if bool(value) if locked[kind] else value != (meta.get(name) or ""):
                        self.add(at, actor, name, (LOCKED if locked[kind] else meta.get(name), value), source="event")
                    meta[name] = value
                locked[kind] = False
                continue
            found = customfields.stored_values(body)
            if found is None:
                # a body that does not fit the contract is as unknown as a locked one: its change is shown as locked,
                # never credited to the author of the next event (the web's history alike)
                self.add(at, actor, kind, (None, LOCKED), source="event")
                locked[kind] = True
                continue
            before = customfields.EMPTY if stored is None else stored
            self.values(at, actor, (before, found), locked[kind])
            stored, locked[kind] = found, False

    def values(
        self,
        at: object,
        actor: dict[str, Any],
        change: tuple[customfields.Stored, customfields.Stored],
        was_locked: bool,
    ) -> None:
        before, after = change
        for field_id in dict.fromkeys([*before.values, *after.values]):
            old, new = before.values.get(field_id), after.values.get(field_id)
            if old != new or was_locked:
                if was_locked and new is None:
                    continue
                field = self.fields.get(field_id)
                name = field["name"] if field is not None else field_id
                shown_old = LOCKED if was_locked else None if old is None else self.value(field_id, old)
                shown_new = None if new is None else self.value(field_id, new)
                self.add(at, actor, name, (shown_old, shown_new), field_id=field_id, source="event")
        # labels change as a set; after a locked event only when the task has some (the web's rule, ADR-455 section 2)
        if after.labels if was_locked else set(before.labels) != set(after.labels):
            old_labels: object = LOCKED if was_locked else self.label_names(before.labels)
            self.add(at, actor, "labels", (old_labels, self.label_names(after.labels)), source="event")


def task_events(account: Account, org: str, wg: str, task: str) -> tuple[list[dict[str, Any]], int]:
    """The task's verified `task.meta` and `task.fields` events in scope order, and how many did not verify.

    An event that does not open is a marker `{"kind", "unverified": True}` in its place, its kind the one asked for:
    `Join.events` starts the next readable event of that kind from locked."""
    ring = account.keys(org)
    asked = [("task.meta", item) for item in scope_events(account, wg, {"kinds": "task.meta", "task": task})]
    values = customfields.new_kind_events(account, wg, {"kinds": customfields.VALUES_KIND, "task": task})
    asked += [(customfields.VALUES_KIND, item) for item in values]
    asked.sort(key=lambda pair: scope_seq(pair[1]))
    found: list[dict[str, Any]] = []
    verified = 0
    for kind, item in asked:
        event = open_item(account, org, (WG, wg), item, ring=ring)
        if event is None:
            found.append({"kind": kind, "unverified": True})
        # only the two kinds asked for (a hub that answers another kind changes no history)
        elif event["task"] == task and event["kind"] in EVENT_KINDS:
            found.append(event)
            verified += 1
    return found, len(asked) - verified


def task_history(account: Account, task: str) -> dict[str, Any]:
    """`task history` (module docstring)."""
    row = task_row(account, uuid_argument(task))
    wg = str(row["wg_id"])
    org = find_org(account, wg)
    rows, complete, read_back_to = audit_rows(account, org, task)
    events, unverified = task_events(account, org, wg, task)
    join = Join(account, org)
    join.audit(rows)
    join.events(events)
    return {
        "task_id": task,
        "url": weblinks.task_url(account, org, task),
        "org_id": org,
        "wg_id": wg,
        "entries": join.sorted(),
        "complete": complete,
        "links_checked": join.links_checked,
        "read_back_to": read_back_to,
        "unverified": unverified,
    }


# --- commands ---


def _history(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_history(account, args.task)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "history",
        Account.reading(_history),
        "the history of a task: who changed which field when, old and new value (audit rows and signed events)",
        example="agent-platform task history --task <task_id>",
        words="verlauf historie änderungen wer wann geändert protokoll versionierung history changes who when log",
        then="agent-platform task show --task <task_id>",
        trim="last",
    )
    sub.add_argument("--task", required=True)
