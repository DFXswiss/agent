"""Who took part in a pull request (ADR-650; twin of `web/src/core/pulls/involvement.ts`, which still reads one
workgroup and epoch at a time, ADR-930 consequences): the part of `pr show` that
leads from a pull request to every task and session involved in it, and the `asked` row of `pr fix-conflicts`.

The hub keeps a row per succeeded operation that touched the pull request with the pull request's tag and a sealed
body bound to the row's task and origin. The tool computes the tag under every workgroup epoch the user holds a key of
and asks them all in one read (`GET /v1/me/pr-involvement?at=<wg>.<epoch>.<tag>`, ADR-930, at most `PLACES_MAX` per
request): the hub answers, for each tag a link or row names in a workgroup the user reads, what `GET
/v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` answers, and for each named task its number, state, owner, the person
behind the owner and its newest sealed `task.meta` event. A hub without that route (`404`) is read the older way, one
read per workgroup and epoch; a hub without the workgroup route as well (`404`) gives the link alone (`GET
.../pr-links/{epoch}/{tag}`). Every row is opened with the user's key (`crypto.context.open_pr_link`, which also
recomputes the tag); a row that does not open, names another origin than its session or person, or does not fit the
row shape is left out and counted (`unverified`).

`read` gives:

- `entries`: every verified row, oldest first - `{task_id, session_id, user_id, role, at, id, org_id, wg_id}` plus
  `commits` (the SHAs a `pushed` or `rebased` operation brought, from its verified `operation.result` event; null when
  the event cannot be read), `after_review` for a push after a review of the pull request (a push after a review is
  where fixes of findings come from; the entry says only the order) and `review`: the number of the reviewing session
  within its task (Review 1, Review 2: a session's verdict and its A38 comment are one review). The link counts as an
  entry too: a person's link as `linked` with `user_id`, a device's link as `created` (`adopted` when its session found
  the pull request open already, CI-02) when no row of that operation says so yet.
- `tasks`: every task those name, newest first (by the time of its last part), with its verified title, state, roles,
  first and last time, every session (main sessions and the subagents under them, each with `kind` `main` or
  `subagent`, its own roles, its `model_id` and `model_label`, the name the hub's catalog has for that model of any
  provider, null without one and from an older hub) and the people who asked it (`asked`); from the one read also its
  `number` and `person`: the person behind the task's owner `{user_id, name, you, verified, owner_id, owner_kind}` -
  the name from the organization's verified profile events, `verified` when the verified log knows the owner the hub
  names as the person itself, or as an agent whose user is the person (who owns a task stays the hub's record) - else
  null (an older hub). The title then comes from the newest `task.meta` event the hub sent (null when it does not
  verify), else from the workgroup's titles.
- `platform`: whether any platform task took part; without one, `note` says so and how a person links it.
- `truncated`: the hub cut a list (rows, tasks or the sessions of a task), so the answer is incomplete.
- `unread`: the workgroups the hub says the user does not read (their tags were not looked at).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from agent_platform import refusals, reponames, tasks
from agent_platform.account import Account, KeyRing
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_all, open_item, pull, rows_of
from agent_platform.hub import segment
from agent_platform.orgs import find_org, seal_epoch
from agent_runner.crypto import context as crypto
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.log.state import AGENT, DEVICE, USER, WG

WHO = "/v1/me/pr-involvement"
PLACES_MAX = 200
"""The tags one read of `WHO` names at most (`agent_hub.contexts.who.PLACES_MAX`); more are read in several."""
Slot = tuple[str, str, int, str]
"""`(org, wg, epoch, tag)`: the pull request's tag under one workgroup epoch."""

ROLES = frozenset(
    {
        "created",
        "adopted",
        "pushed",
        "rebased",
        "resolved_conflicts",
        "commented",
        "reviewed",
        "updated",
        "merged",
        "read",
        "asked",
    }
)
COMMIT_ROLES = {"pushed": "commits", "rebased": "written"}
"""Roles whose operation result names the commits it brought, and the result field that does."""
NOTE = (
    "No platform task or session worked on this pull request (it was made outside the platform). A person links it to"
    " a task with: agent-platform pr link {ref} --task <task_id>"
)


def _origin(row: dict[str, Any]) -> str | None:
    session, person = row.get("session_id"), row.get("user_id")
    if is_uuid7(session) and person is None:
        return f"device:{session}"
    if is_uuid7(person) and session is None and row.get("role") == "asked":
        return f"user:{person}"
    return None


def open_entry(
    place: tuple[str, str], epoch: int, tag: str, row: dict[str, Any], *, ring: KeyRing
) -> dict[str, Any] | None:
    """The verified entry of a hub row of workgroup `place = (org, wg)`, None when it does not verify."""
    org, wg = place
    origin, task, sealed = _origin(row), row.get("task_id"), row.get("sealed")
    if (
        origin is None
        or not is_uuid7(task)
        or not is_uuid7(row.get("id"))
        or row.get("role") not in ROLES
        or not isinstance(row.get("at"), str)
        or not isinstance(sealed, str)
    ):
        return None
    key = ring[(WG, wg, epoch)]
    try:
        crypto.open_pr_link(
            crypto.pr_link_body_key(key),
            crypto.pr_link_key(key),
            wg_id=wg,
            epoch=epoch,
            tag=tag,
            task_id=str(task),
            origin=origin,
            sealed=sealed,
        )
    except CryptoError:
        return None
    return {
        "id": row["id"],
        "task_id": task,
        "session_id": row.get("session_id"),
        "user_id": row.get("user_id"),
        "role": row["role"],
        "at": row["at"],
        "org_id": org,
        "wg_id": wg,
    }


def _link_entry(link: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The entry of a verified link (module docstring), None when a row of its operation names it already."""
    if link["origin"] == "person":
        role, session, person = "linked", None, link["linked_by"]
    else:
        role = "adopted" if link.get("adopted") is True else "created"
        session, person = link["session_id"], None
        if any(entry["role"] == role and entry["session_id"] == session for entry in entries):
            return None
    return {
        "id": None,
        "task_id": link["task_id"],
        "session_id": session,
        "user_id": person,
        "role": role,
        "at": link["created_at"],
        "org_id": link["org_id"],
        "wg_id": link["wg_id"],
    }


def _commits(account: Account, place: tuple[str, str], entry: dict[str, Any]) -> list[str] | None:
    """The SHAs the operation of a `pushed`/`rebased` entry brought, from its verified `operation.result` event."""
    org, wg = place
    items, _last = pull(account, wg, {"ref": str(entry["id"]), "kinds": "operation.result"})
    events, _skipped = open_all(account, org, (WG, wg), items)
    for event in events:
        body = event.get("body")
        result = body.get("result") if isinstance(body, dict) and event.get("ref") == entry["id"] else None
        found = result.get(COMMIT_ROLES[entry["role"]]) if isinstance(result, dict) else None
        if isinstance(found, list):
            return [item["sha"] for item in found if isinstance(item, dict) and isinstance(item.get("sha"), str)]
    return None


def _sessions(task: dict[str, Any], entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for session in task.get("sessions", []):
        if not isinstance(session, dict) or not is_uuid7(session.get("session_id")):
            continue
        sid = session["session_id"]
        mine = [entry for entry in entries if entry["session_id"] == sid]
        found.append(
            {
                "session_id": sid,
                "parent_session_id": session.get("parent_session_id"),
                "depth": session.get("depth"),
                "kind": "main" if session.get("parent_session_id") is None else "subagent",
                "model_id": session.get("model_id"),
                "model_label": session.get("model_label"),
                "state": session.get("state"),
                "created_at": session.get("created_at"),
                "ended_at": session.get("ended_at"),
                "roles": [{"role": e["role"], "at": e["at"], "operation_id": e["id"]} for e in mine],
            }
        )
    return found


def _mark(entries: list[dict[str, Any]]) -> None:
    """`review`, the number of the reviewing session within its task, and `after_review` for a push after any review
    (module docstring)."""
    reviewed = False
    reviewers: dict[str, list[object]] = {}
    for entry in entries:
        if entry["role"] == "reviewed":
            reviewed = True
            mine = reviewers.setdefault(entry["task_id"], [])
            if entry["session_id"] not in mine:
                mine.append(entry["session_id"])
            entry["review"] = mine.index(entry["session_id"]) + 1
        if entry["role"] == "pushed":
            entry["after_review"] = reviewed


def _answer(account: Account, wg: str, epoch: int, tag: str) -> dict[str, Any] | None:
    """The hub's answer for one tag, None when it names nothing; from an older hub without the route, the link."""
    for route, wrap in (("pr-involvement", False), ("pr-links", True)):
        try:
            answer = account.call("GET", f"/v1/workgroups/{segment(wg)}/{route}/{epoch}/{tag}")
        except PlatformError as error:
            if error.fields.get("hub_error") != "not_found":
                raise
            continue
        return {"link": answer, "involved": [], "tasks": []} if wrap else answer
    return None


OpenLink = Callable[..., "dict[str, Any] | None"]
"""`pulls.open_row`: the verified link item of a hub row."""


class _Found:
    """What the hub answered for the pull request, verified (`read`)."""

    def __init__(self, open_link: OpenLink, pull: tuple[str, int]) -> None:
        self.open_link, self.pull = open_link, pull
        self.links: list[dict[str, Any]] = []
        self.entries: list[dict[str, Any]] = []
        self.rows: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []
        self.skipped = 0
        self.truncated = False

    def named(self, repo: object, span: reponames.Span) -> str:
        """The name a link is shown with: the one in its body, which is the former one after a rename."""
        return self.pull[0] if not isinstance(repo, str) or repo.lower() == span.repo.lower() else repo

    def add(
        self,
        account: Account,
        place: tuple[str, str],
        at: tuple[int, str],
        answer: dict[str, Any],
        *,
        commits: bool = True,
        span: reponames.Span | None = None,
    ) -> None:
        """The verified link, rows and tasks of one answer of `place = (org, wg)` for the tag `at = (epoch, tag)`;
        `commits`: read the commits of each push (one more read per push); `span`: a row outside its time is of
        another repository that had the name then."""
        org, wg = place
        epoch, tag = at
        ring = account.keys(org)
        span = span or reponames.Span(self.pull[0])
        link = answer.get("link")
        if isinstance(link, dict) and span.holds(link.get("created_at")):
            opened = self.open_link(org, wg, epoch, tag, link, ring=ring)
            if opened is None:
                self.skipped += 1
            else:
                self.links.append({**opened, "repo": self.named(opened["repo"], span), "number": self.pull[1]})
                self.order.append(str(opened["task_id"]))
        for row in rows_of(answer, "involved"):
            entry = open_entry(place, epoch, tag, row, ring=ring)
            if entry is None:
                self.skipped += 1
                continue
            if not span.holds(entry["at"]):
                continue
            if commits and entry["role"] in COMMIT_ROLES:
                entry["commits"] = _commits(account, place, entry)
            self.entries.append(entry)
        for task in rows_of(answer, "tasks"):
            if is_uuid7(task.get("task_id")):
                self.rows[task["task_id"]] = task
                self.truncated = self.truncated or task.get("sessions_truncated") is True
        self.truncated = self.truncated or answer.get("truncated") is True or answer.get("tasks_truncated") is True


def slots(account: Account, places: list[tuple[str, str]], pull_request: tuple[str, int]) -> list[Slot]:
    """The pull request's tag under every epoch the user holds of every workgroup of `places` (`named_slots`)."""
    return list(named_slots(account, places, pull_request))


def named_slots(
    account: Account, places: list[tuple[str, str]], pull_request: tuple[str, int]
) -> dict[Slot, reponames.Span]:
    """Every tag of the pull request, also under the former names of its repository (`reponames.spans`), with the time
    its rows must be of."""
    repo, number = pull_request
    found: dict[Slot, reponames.Span] = {}
    for org, wg in places:
        ring = account.keys(org)
        for span in reponames.spans(account.former_repos(org), repo):
            for epoch in sorted(slot[2] for slot in ring if slot[:2] == (WG, wg)):
                tag = crypto.pr_link_tag(crypto.pr_link_key(ring[(WG, wg, epoch)]), span.repo, number)
                found[(org, wg, epoch, tag)] = span
    return found


Answered = tuple[list[tuple[Slot, dict[str, Any]]], dict[str, dict[str, Any]], list[str]]
"""The answers of the named tags, the task rows of the one read by task ID, the workgroups the user does not read."""


def _one_read(account: Account, named: list[Slot]) -> Answered | None:
    """The answers of `WHO` (module docstring), None from a hub without the route. A place the hub names that was not
    asked for is left out; the organization of a place is the one the user's verified log names."""
    asked = {(wg, epoch, tag): org for org, wg, epoch, tag in named}
    answers: list[tuple[Slot, dict[str, Any]]] = []
    rows: dict[str, dict[str, Any]] = {}
    unread: list[str] = []
    for start in range(0, len(named), PLACES_MAX):
        query = urlencode([("at", f"{wg}.{epoch}.{tag}") for _org, wg, epoch, tag in named[start : start + PLACES_MAX]])
        try:
            answer = account.call("GET", f"{WHO}?{query}")
        except PlatformError as error:
            if error.fields.get("hub_error") != "not_found":
                raise
            return None
        for place in rows_of(answer, "places"):
            # values of another form (a list, an object) name no place that was asked for; they never raise
            epoch = place.get("epoch")
            key = (str(place.get("wg_id")), epoch if isinstance(epoch, int) else None, str(place.get("tag")))
            body = place.get("answer")
            if key in asked and isinstance(body, dict):
                answers.append(((asked[key], *key), body))
        for row in rows_of(answer, "tasks"):
            if is_uuid7(row.get("task_id")):
                rows[str(row["task_id"])] = row
        listed = answer.get("unread")
        unread += [wg for wg in listed if isinstance(wg, str)] if isinstance(listed, list) else []
    return answers, rows, sorted(set(unread))


def answered(account: Account, named: list[Slot]) -> Answered:
    """The answers of the named tags: the one read, else (an older hub) one read per tag."""
    if not named:
        return [], {}, []
    found = _one_read(account, named)
    if found is not None:
        return found
    each = [(slot, _answer(account, slot[1], slot[2], slot[3])) for slot in named]
    return [(slot, answer) for slot, answer in each if answer is not None], {}, []


def read(
    account: Account,
    places: list[tuple[str, str]],
    pull_request: tuple[str, int],
    ref: str,
    open_link: OpenLink,
    *,
    commits: bool = True,
    rows_out: dict[str, dict[str, Any]] | None = None,
    names: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """`{links, entries, tasks, platform, note, unverified, truncated, unread}` of the pull request (module docstring)
    in `places`; `commits`: read the commits of each push; `rows_out` receives the task rows of the one read by task ID
    (`responsible` reads them); `names`: the verified member names by organization the caller reads afterwards too
    (`responsible`), filled here, so one command reads an organization's names once."""
    found = _Found(open_link, pull_request)
    named = named_slots(account, places, pull_request)
    answers, rows, unread = answered(account, list(named))
    if rows_out is not None:
        rows_out.update(rows)
    for (org, wg, epoch, tag), answer in answers:
        found.add(account, (org, wg), (epoch, tag), answer, commits=commits, span=named.get((org, wg, epoch, tag)))
    links, entries = found.links, found.entries
    for link in links:
        made = _link_entry(link, entries)
        if made is not None:
            entries.append(made)
    entries.sort(key=lambda entry: (str(entry["at"]), str(entry["id"] or "")))
    _mark(entries)
    order = [*found.order, *(str(entry["task_id"]) for entry in entries)]
    involved = _tasks(account, entries, found.rows, order, rows, names={} if names is None else names)
    titles = {(task["org_id"], task["wg_id"], task["task_id"]): task["title"] for task in involved}
    for link in links:  # its task is in the order, so it is among the tasks
        link["title"] = titles[(str(link["org_id"]), str(link["wg_id"]), str(link["task_id"]))]
    platform = bool(involved)
    return {
        "links": links,
        "entries": entries,
        "tasks": involved,
        "platform": platform,
        "note": None if platform else NOTE.replace("{ref}", ref),
        "unverified": found.skipped,
        "truncated": found.truncated,
        "unread": unread,
    }


def open_title(account: Account, place: tuple[str, str], task_id: str, item: object) -> str | None:
    """The title of the task's newest `task.meta` event the hub sent, None when it does not verify or is locked."""
    org, wg = place
    opened = open_item(account, org, (WG, wg), item) if isinstance(item, dict) else None
    if opened is None or opened.get("locked") or opened["kind"] != "task.meta" or opened["task"] != task_id:
        return None
    body = opened.get("body")
    title = body.get("title") if isinstance(body, dict) else None
    return title if isinstance(title, str) else None


def _person(
    account: Account, org: str, owner: dict[str, Any], names: dict[str, dict[str, str]]
) -> dict[str, Any] | None:
    """The person behind the task's owner (module docstring), None when the row does not name one."""
    person, owner_id, kind = owner.get("person_id"), owner.get("owner_id"), owner.get("owner_kind")
    if not is_uuid7(person) or not is_uuid7(owner_id) or kind not in (USER, AGENT):
        return None
    if org not in names:
        names[org] = account.names(org).members
    principal = account.org_log(org).state.principals.get(str(owner_id))
    verified = principal is not None and (
        (kind == USER and principal.kind == USER and owner_id == person)
        or (kind == AGENT and principal.kind == AGENT and principal.parent == person)
    )
    return {
        "user_id": person,
        "name": names[org].get(str(person)),
        "you": person == account.user_id,
        "verified": verified,
        "owner_id": owner_id,
        "owner_kind": kind,
    }


RESPONSIBLE_ERRORS = ("older_hub", "assignee_unresolved", "opener_unresolved", "task_unread")
"""Why a task's responsible person is not named - never a silent "unknown" (PR-LIST-OPEN): the hub sent no
`assignee_id`/`opened` (an older hub), the assignee is no person of the organization's verified log, none of the
task's oldest `task.meta` events verifies with a person or an agent account as its author, or the one read named no
row of the task in its workgroup."""


def _named_person(account: Account, org: str, user: str, names: dict[str, dict[str, str]]) -> dict[str, Any]:
    if org not in names:
        names[org] = account.names(org).members
    return {"user_id": user, "name": names[org].get(user), "you": user == account.user_id}


def responsible(
    account: Account, place: tuple[str, str], task_id: str, row: dict[str, Any] | None, names: dict[str, dict[str, str]]
) -> tuple[dict[str, Any] | None, str | None]:
    """The person responsible for the task and None, or None and the code of `RESPONSIBLE_ERRORS`: the task's
    assignee (`rule: assignee`), else the person who opened it (`rule: opener`) - the signed author of the first of its
    oldest `task.meta` events that verifies and was written by a person or an agent account (a device's is skipped),
    an agent account resolved to its person through the organization's verified log (`via` the agent). The hub's
    `owner_id` is not used here."""
    if row is None or (row.get("org_id"), row.get("wg_id")) != place:
        return None, "task_unread"
    if "assignee_id" not in row or not isinstance(row.get("opened"), list):
        return None, "older_hub"
    state = account.org_log(place[0]).state
    if row["assignee_id"] is not None:
        principal = _principal(state, row["assignee_id"])
        if principal is None:
            return None, "assignee_unresolved"
        return _resolved(account, place[0], state, principal, rule="assignee", names=names), None
    author = _opener(account, place, task_id, row["opened"], state)
    if author is None:
        return None, "opener_unresolved"
    return _resolved(account, place[0], state, author, rule="opener", names=names), None


def _principal(state: Any, value: object) -> str | None:
    """`value` when the verified log knows it as a person or an agent account, else None."""
    found = state.principals.get(str(value)) if is_uuid7(value) else None
    return str(value) if found is not None and found.kind in (USER, AGENT) else None


def _resolved(
    account: Account, org: str, state: Any, principal: str, *, rule: str, names: dict[str, dict[str, str]]
) -> dict[str, Any]:
    """The person behind a principal of the log (an agent account's person, `via` the agent)."""
    user = str(state.acting(principal))
    via = None if user == principal else principal
    return {**_named_person(account, org, user, names), "rule": rule, "via": via}


def _opener(account: Account, place: tuple[str, str], task_id: str, items: list[Any], state: Any) -> str | None:
    """The signed author of the first of `items` (the task's oldest `task.meta` events) that verifies, written by a
    person or an agent account; a device's title is skipped, an author the log does not know ends the search (None)."""
    for item in items:
        opened = open_item(account, place[0], (WG, place[1]), item) if isinstance(item, dict) else None
        if opened is None or opened["kind"] != "task.meta" or opened["task"] != task_id:
            continue
        author = str(opened["author"])
        found = state.principals.get(author)
        if found is not None and found.kind == DEVICE:
            continue  # a device's title: the next event names the person
        return _principal(state, author)
    return None


def _number(row: dict[str, Any]) -> int | None:
    value = row.get("number")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


def _tasks(
    account: Account,
    entries: list[dict[str, Any]],
    rows: dict[str, dict[str, Any]],
    order: list[str],
    owners: dict[str, dict[str, Any]],
    *,
    names: dict[str, dict[str, str]],
) -> list[dict[str, Any]]:
    """The involved tasks in `order` (module docstring); `owners` the task rows of the one read; `names` the member
    names by organization read so far (`read`)."""
    titles: dict[tuple[str, str], dict[str, str]] = {}
    involved: list[dict[str, Any]] = []
    for task_id in dict.fromkeys(order):
        # every task of `order` has an entry: a link gives one unless a row of its operation does
        mine = [entry for entry in entries if entry["task_id"] == task_id]
        row = rows.get(task_id, {})
        place = (str(mine[0]["org_id"]), str(mine[0]["wg_id"]))
        owner = owners.get(task_id)
        if owner is not None and (owner.get("org_id"), owner.get("wg_id")) == place:
            title = open_title(account, place, task_id, owner.get("title"))
            person, number = _person(account, place[0], owner, names), _number(owner)
        else:
            if place not in titles:
                titles[place] = tasks.titles(account, *place)
            title, person, number = titles[place].get(task_id), None, None
        involved.append(
            {
                "task_id": task_id,
                "org_id": place[0],
                "wg_id": place[1],
                "number": number,
                "title": title,
                "person": person,
                "state": row.get("state"),
                "roles": list(dict.fromkeys(entry["role"] for entry in mine)),
                "first_at": mine[0]["at"],
                "last_at": mine[-1]["at"],
                "asked": [{"user_id": e["user_id"], "at": e["at"]} for e in mine if e["role"] == "asked"],
                "sessions": _sessions(row, mine),
            }
        )
    # newest first: the task that last took part leads (equal times keep the order of their first part)
    return sorted(involved, key=lambda task: str(task["last_at"]), reverse=True)


def record_ask(account: Account, wg: str, pull_request: tuple[str, int], task: str) -> dict[str, Any]:
    """The `asked` row of a person who asked `task` of workgroup `wg` to work on the pull request (`pr
    fix-conflicts`): `{recorded}`, with the failure's `code` when it could not be recorded - the instruction was sent
    already, so a failure here (finding the organization, the key or the hub's answer) is the missing part `asked` of
    the command's answer (`agent_platform.refusals`), which keeps what was sent."""
    try:
        org = find_org(account, wg)
        epoch = seal_epoch(account.org_log(org).state, WG, wg)
        key = account.keys(org).get((WG, wg, epoch))
        if key is None:
            raise PlatformError("hub_refused", reason="epoch_stale")
        repo, number = pull_request
        tag = crypto.pr_link_tag(crypto.pr_link_key(key), repo, number)
        sealed = crypto.seal_pr_link(
            crypto.pr_link_body_key(key),
            wg_id=wg,
            epoch=epoch,
            tag=tag,
            task_id=task,
            origin=f"user:{account.user_id}",
            repo=repo,
            number=number,
        )
        body = {"id": uuid7(), "epoch": epoch, "tag": tag, "sealed": sealed, "task_id": task, "role": "asked"}
        account.call("POST", f"/v1/workgroups/{segment(wg)}/pr-involvement", body)
    except PlatformError as error:
        refusals.refuse("asked", error, wg_id=wg, task_id=task)
        return {
            "recorded": False,
            "code": str(error.fields.get("hub_error") or error.fields.get("reason") or error.code),
        }
    return {"recorded": True, "code": None}
