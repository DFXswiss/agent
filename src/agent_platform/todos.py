"""The to-do list of a task in the agent tool (docs/platform/pull-request-records.md, "The to-do list of a task"):
`todo list|add|done|drop|reopen` and `todo pull`. A person - and the hosted orchestrator for its person - does here what
a session does with the operations `task.todo_list`, `task.todo_add` and `task.todo_done`, and drops a to-do or opens a
done or dropped one again, which only a person may.

- **The switch.** Every command asks the hub first (`features.task_todos` of the signed `GET /v1/config`, as
  `agent_platform.milestones` asks for its feature): while it is not true the command ends as `hub_refused` with
  `reason` `task_todos_off`, before any other request.
- **Sealed texts.** The text of a person's to-do is the sealed `task.todo` (`ref` the to-do, `task` the task, in the
  task's workgroup): `add` seals it with the user's keys under a new ID, stores it and then asks the hub to add the
  to-do with that ID (`POST /v1/tasks/{task}/todos`). The text of a session's to-do is the `operation.params` of its
  `task.todo_add` (`ref` the operation, which is the to-do's ID). The text of a review's to-do stands in the
  `review.verdict` the hub names for its record (`review_texts`): the finding's own words, else the review's whole
  summary (`text_state` `review_summary`). `list` reads the task's events of both kinds once for the whole page and
  opens, for each to-do of the page by its `ref`, the newest verified one of its own kind
  (`agent_runner.queries.todo_words`, the rules the operation `task.todo_list` reads with). `text` is never null: when
  the words cannot be read it says so, with `text_state` `locked` (a key the user does not hold), `unreadable` (a
  workgroup the user does not read) or `none` (no readable event). A page is as long as the one of `task.todo_list`
  and shows the summary of a review once (`todo_words.page`). A to-do of origin `order` (its task's creation named
  it, `task create --todo`, DFXswiss/agent#2402) is read like a person's, but only from the event the creation stored as
  its text, which the hub names with the to-do (`text_event_id`), with the to-do's `ref` and its `created_by` (the
  author who signed the creation) as author; when that event does not open, or the hub names none, the text is
  unavailable, never the one of another event. `pull`
  names the to-dos a pull request left without their texts: they belong to tasks of several workgroups; `todo list
  --task` opens them.
- **Done and dropped.** `done` names the pull request (`<owner>/<name>#<n>`, a pull request of the task in a listed
  and coordinated core repository of the organization, or a merged one of another task in the repository the to-do came
  from) and its head as the hub knows it; `drop` names the caller as the one who dropped it; `reopen` opens a done or
  dropped to-do again (`POST /v1/tasks/{task}/todos/{todo}/reopen`), within the task's 200 open to-dos. The rows
  stay at the hub.
- **Refusals of the hub.** `404 not_found` (no such task, to-do or repository; with `detail.reason` `pull` a pull
  request `done` does not take), `409 conflict` with `detail.reason` `todo_state` (the to-do is not open; for
  `reopen`: not done or dropped),
  `todo_exists` (the ID is taken) or `head` (not the head the hub knows) is `hub_refused` with that `reason`, `413
  quota_exceeded` (200 open to-dos) `hub_refused` with `reason` `open_todos_limit`; every other refusal comes as it
  is.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from agent_platform import pulls
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import posted
from agent_platform.errors import PlatformError
from agent_platform.eventio import open_item, seal, uuid_argument
from agent_platform.hub import segment
from agent_platform.reader import scope_pages
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG
from agent_runner.queries import todo_words

FEATURE = "task_todos"
CONFIG = "/v1/config"
SWITCHED_OFF = "task_todos_off"
KIND = todo_words.PERSON_KIND
SESSION_KIND = todo_words.SESSION_KIND
UNREAD = frozenset({"not_found", "forbidden"})
"""The hub's refusals of a workgroup the user does not read."""
TEXT_MAX = 300
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REASONS = {"quota_exceeded": "open_todos_limit"}
"""The hub's refusals with a reason of their own whatever their detail (module docstring)."""
DETAIL_REASONS = {"conflict": ("todo_state", "todo_exists", "head"), "not_found": ("pull",)}
"""The hub's refusals whose `detail.reason` is their reason (module docstring); any other detail passes as it is."""
WORDS = "todo to-do aufgabe offen erledigt liste task list open done"


def enabled(account: Account) -> bool:
    """Whether the hub has the to-do list switched on: `features.task_todos` of its signed `GET /v1/config` is true."""
    features = account.call("GET", CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


Work = Callable[[Account, Any, Context], dict[str, Any]]


def command(work: Work) -> Work:
    """A command's work that asks the switch once, before any other request of it."""

    def run(account: Account, args: Any, context: Context) -> dict[str, Any]:
        if not enabled(account):
            raise PlatformError("hub_refused", reason=SWITCHED_OFF)
        return work(account, args, context)

    return run


def _call(account: Account, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """One request of the to-do routes, its refusals named (module docstring)."""
    try:
        return account.call(method, path, body) if body is not None else account.call(method, path)
    except PlatformError as error:
        code = error.fields.get("hub_error")
        reason = REASONS.get(str(code))
        named = error.detail.get("reason")
        if reason is None and isinstance(named, str) and named in DETAIL_REASONS.get(str(code), ()):
            reason = named
        if reason is not None:
            raise PlatformError("hub_refused", hub_error=code, reason=reason) from None
        raise


def _task(account: Account, task: str) -> dict[str, Any]:
    """The task row of `GET /v1/tasks/{task}` (its organization and workgroup)."""
    row = account.call("GET", f"/v1/tasks/{segment(uuid_argument(task))}").get("task")
    if not isinstance(row, dict) or not isinstance(row.get("wg_id"), str) or not isinstance(row.get("org_id"), str):
        raise unverified("response_invalid")
    return row


def _header(item: object) -> dict[str, Any]:
    """The header of a stored item as stored, unchecked: it only picks the items worth opening, and the opened event's
    own checked fields decide (`_read`)."""
    event = item.get("event") if isinstance(item, dict) else None
    header = event.get("header") if isinstance(event, dict) else None
    return header if isinstance(header, dict) else {}


Placed = tuple[dict[str, Any], todo_words.Place]


def _may_hold(todo: dict[str, Any], event: dict[str, Any]) -> bool:
    return todo_words.may_hold(todo, event_id=event.get("id"), author=event.get("author"))


def _read(
    account: Account, org: str, query: dict[str, str], placed: list[Placed], found: dict[str, dict[str, str]]
) -> None:
    """One read of the events of one workgroup and task `query` names, for the to-dos whose words stand there (`placed`,
    all of the same workgroup and task), into `found`. It goes page by page (`reader.scope_pages`, `reader.PAGE` events
    a page, ascending), and each page is passed over before the next is asked for, so only the to-dos' results are kept;
    only an event whose `ref` is wanted is opened, it must be of its to-do's own kind, and the newest verified one
    decides."""
    wg, task = placed[0][1].wg_id, placed[0][1].task_id
    wanted: dict[str, list[Placed]] = {}
    for todo, place in placed:
        wanted.setdefault(place.ref, []).append((todo, place))
    ring = account.keys(org)
    for item in (item for page in scope_pages(account, wg, query) for item in page):
        header = _header(item)
        ref = header.get("ref")
        if not isinstance(ref, str) or not any(_may_hold(todo, header) for todo, _place in wanted.get(ref, ())):
            continue
        event = open_item(account, org, (WG, wg), item, ring=ring)
        if event is None or (event.get("ref"), event.get("task")) != (ref, task):
            continue
        for todo, place in wanted[ref]:
            if event.get("kind") != place.kind or not _may_hold(todo, event):
                continue
            if event.get("locked"):
                found[str(todo["id"])] = todo_words.shown(todo_words.LOCKED)
            else:
                state = todo_words.words(todo, ref=ref, body=event.get("body"))
                found[str(todo["id"])] = state or found[str(todo["id"])]


def _texts(
    account: Account, row: dict[str, Any], todos: list[dict[str, Any]], review_texts: object = None
) -> dict[str, dict[str, str]]:
    """The text of each to-do of the page (module docstring), by its ID: one read of the task's events of both text
    kinds for every to-do whose words stand in the task, not one read per to-do, and one read per verdict that belongs
    to another task or workgroup; the words of one the user does not read are `unreadable`."""
    org, wg, task = str(row["org_id"]), str(row["wg_id"]), str(row["task_id"])
    found = {str(todo["id"]): todo_words.shown(todo_words.NONE) for todo in todos}
    own: list[Placed] = []
    other: dict[todo_words.Place, list[Placed]] = {}
    for todo in todos:
        place = todo_words.place(todo, wg_id=wg, task_id=task, review_texts=review_texts)
        if place is None:
            continue
        if (place.wg_id, place.task_id) == (wg, task):
            own.append((todo, place))
        else:
            other.setdefault(place, []).append((todo, place))
    if own:
        _read(account, org, {"kinds": f"{KIND},{SESSION_KIND}", "task": task}, own, found)
    for place, placed in other.items():
        try:
            _read(account, org, {"kinds": place.kind, "task": place.task_id, "ref": place.ref}, placed, found)
        except PlatformError as error:
            if error.fields.get("hub_error") not in UNREAD:
                raise
            found.update({str(todo["id"]): todo_words.shown(todo_words.UNREADABLE) for todo, _place in placed})
    return found


def todo_list(account: Account, task: str, after: int | None = None) -> dict[str, Any]:
    """`todo list`: one page of the task's to-dos by position, with their texts and the count of open ones."""
    row = _task(account, task)
    path = f"/v1/tasks/{segment(task)}/todos"
    answer = _call(account, "GET", f"{path}?{urlencode({'after': after})}" if after is not None else path)
    listed = answer.get("todos")
    if not isinstance(listed, list) or not all(isinstance(item, dict) and "id" in item for item in listed):
        raise unverified("response_invalid")
    texts = _texts(account, {**row, "task_id": task}, listed, answer.get("review_texts")) if listed else {}
    todos, following = todo_words.page(
        [{**item, **texts[str(item["id"])]} for item in listed], answer.get("next_after")
    )
    return {"task_id": task, "todos": todos, "next_after": following, "open_todos": answer.get("open_todos")}


def todo_add(account: Account, task: str, text: str) -> dict[str, Any]:
    """`todo add`: a to-do of the person at the end of the task's list, its text sealed."""
    if not 1 <= len(text) <= TEXT_MAX:
        raise PlatformError("invalid_argument", reason="text")
    row = _task(account, task)
    org, wg, todo = str(row["org_id"]), str(row["wg_id"]), uuid7()
    posted(account, seal(account, org, (WG, wg), KIND, {"text": text}, wg=wg, task=task, ref=todo))
    answer = _call(account, "POST", f"/v1/tasks/{segment(task)}/todos", {"todo_id": todo})
    added = answer.get("todo")
    if not isinstance(added, dict) or added.get("id") != todo:
        raise unverified("response_invalid")
    return {"task_id": task, "todo": {**added, "text": text}, "open_todos": answer.get("open_todos")}


def todo_done(account: Account, task: str, todo: str, pull: str, head: str) -> dict[str, Any]:
    """`todo done`: an open to-do done by a pull request at its head."""
    repo, number = pulls.parse_ref(pull)
    if SHA_RE.fullmatch(head) is None:
        raise PlatformError("invalid_argument", reason="head_sha")
    path = f"/v1/tasks/{segment(uuid_argument(task))}/todos/{segment(uuid_argument(todo))}/done"
    answer = _call(account, "POST", path, {"repo": repo, "number": number, "head_sha": head})
    return {"task_id": task, "todo": answer.get("todo"), "open_todos": answer.get("open_todos")}


def todo_drop(account: Account, task: str, todo: str) -> dict[str, Any]:
    """`todo drop`: the person drops an open to-do and is named as the one who dropped it."""
    path = f"/v1/tasks/{segment(uuid_argument(task))}/todos/{segment(uuid_argument(todo))}/drop"
    answer = _call(account, "POST", path, {})
    return {"task_id": task, "todo": answer.get("todo"), "open_todos": answer.get("open_todos")}


def todo_reopen(account: Account, task: str, todo: str) -> dict[str, Any]:
    """`todo reopen`: the person opens a done or dropped to-do again; the hub's audit row names the person."""
    path = f"/v1/tasks/{segment(uuid_argument(task))}/todos/{segment(uuid_argument(todo))}/reopen"
    answer = _call(account, "POST", path, {})
    return {"task_id": task, "todo": answer.get("todo"), "open_todos": answer.get("open_todos")}


def todo_pull(account: Account, org: str, pull: str, before: str | None = None) -> dict[str, Any]:
    """`todo pull`: the to-dos a pull request left, newest first, without their texts (module docstring)."""
    repo, number = pulls.parse_ref(pull)
    owner, name = repo.split("/", 1)
    path = f"/v1/orgs/{segment(uuid_argument(org))}/pulls/{segment(owner)}/{segment(name)}/{number}/todos"
    if before is not None:
        path += "?" + urlencode({"before": uuid_argument(before)})
    answer = _call(account, "GET", path)
    return {
        "org_id": org,
        "pull": f"{repo}#{number}",
        "todos": answer.get("todos"),
        "next_before": answer.get("next_before"),
    }


def _list(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return todo_list(account, args.task, args.after)


def _add(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return todo_add(account, args.task, args.text)


def _done(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return todo_done(account, args.task, args.todo, args.pr, args.head)


def _drop(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return todo_drop(account, args.task, args.todo)


def _reopen(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return todo_reopen(account, args.task, args.todo)


def _pull(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return todo_pull(account, args.org, args.pr, args.before)


def register(tree: Tree) -> None:
    group = tree.group("todo", "the to-do list of a task: what is left before it is finished")
    sub = tree.command(
        group,
        "list",
        command(_list),
        "the to-dos of a task by position with their state and text, and how many are open",
        example="agent-platform todo list --task <task_id>",
        words=f"todos ansehen {WORDS} show view",
        then="agent-platform todo done --task <task_id> --todo <todo_id> --pr <owner>/<name>#<n> --head <sha>",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--after", type=int, help="the position after which the page starts (next_after)")
    sub = tree.command(
        group,
        "add",
        command(_add),
        "add a to-do to a task (its text is sealed); an open to-do keeps the task from being finished",
        writes=True,
        example='agent-platform todo add --task <task_id> --text "<what is left>"',
        words=f"todo hinzufügen {WORDS} add new",
        then="agent-platform todo list --task <task_id>",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--text", required=True, help="1-300 characters (sealed)")
    sub = tree.command(
        group,
        "done",
        command(_done),
        "mark an open to-do done by a pull request of a core repository at its head",
        writes=True,
        example="agent-platform todo done --task <task_id> --todo <todo_id> --pr <owner>/<name>#<n> --head <sha>",
        words=f"todo erledigt abhaken {WORDS} done tick",
        then="agent-platform todo list --task <task_id>",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--todo", required=True, help="the to-do ID (`todo list`)")
    sub.add_argument("--pr", required=True, help=pulls.PULL_HELP)
    sub.add_argument("--head", required=True, help="the head commit (full SHA) that did it")
    sub = tree.command(
        group,
        "drop",
        command(_drop),
        "drop an open to-do of a task (only a person may); its row stays at the hub",
        writes=True,
        example="agent-platform todo drop --task <task_id> --todo <todo_id>",
        words=f"todo verwerfen streichen {WORDS} drop discard remove",
        then="agent-platform todo list --task <task_id>",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--todo", required=True, help="the to-do ID (`todo list`)")
    sub = tree.command(
        group,
        "reopen",
        command(_reopen),
        "open a done or dropped to-do of a task again (a person); it counts as open again",
        writes=True,
        example="agent-platform todo reopen --task <task_id> --todo <todo_id>",
        words=f"todo wieder öffnen zurückholen {WORDS} reopen again undo",
        then="agent-platform todo list --task <task_id>",
    )
    sub.add_argument("--task", required=True, help="the task ID")
    sub.add_argument("--todo", required=True, help="the to-do ID (`todo list`)")
    sub = tree.command(
        group,
        "pull",
        command(_pull),
        "the to-dos a pull request left, newest first, with their state (members of the organization only)",
        example="agent-platform todo pull --org <org_id> --pr <owner>/<name>#<n>",
        words=f"todos pull request {WORDS} pr review findings",
        then="agent-platform todo list --task <task_id>",
    )
    sub.add_argument("--org", required=True, help="the organization ID")
    sub.add_argument("--pr", required=True, help=pulls.PULL_HELP)
    sub.add_argument("--before", help="the ID of the last to-do of the page before (next_before)")
