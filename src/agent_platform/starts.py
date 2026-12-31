"""Who started whom in the agent tool (ADR-715; twin of the web client's page "Who started whom",
`web/src/core/sessions/starts.ts` and `web/src/ui/screens/starts/StartsScreen.tsx`).

- `session starts --org ORG [--task TASK]`: the start tree of the organization (or of one task) in one read
  (`GET /v1/orgs/{org}/session-starts`): `generated_at` (the time of the data), `sessions` (how many are shown),
  `models` (sessions per model, most used first), `more` (tasks the hub left out), `sessions_cut`, and `nodes` depth
  first, each with its `level`. A node is the creator of tasks at the top (`kind` `creator`: `creator` `user`,
  `agent` or `unknown` with `id` and `name`, the verified name of the member) or a session (`kind` `session`:
  `session_id`, `short_id`, `model_id`, `model` (its name in the hub's model catalog, `shown_model`), `started_at` and
  `started`, the rows directly below it: its subagents and the main sessions of tasks it created). A node
  at the top names the hub's figures of its card (`creators` of the read): `started` its distinct tasks and `groups`
  its tasks per group (`waiting` for a person, `running`, `pending` goes on by itself, `unknown`, `noagent`,
  `finished`; a hub before ADR-4759 names the last two and the first two only and counts the others as `noagent`; null
  while a task has no group) - both null in a
  cut read and from an older hub, never counted here. On a node at the top `started` meant the number of rows below it
  before the ADR-715 addendum of 2026-12-23; it is now the hub's number of distinct tasks or null;
  a task's main session also names `task_id`, `number`, `title` (the verified title, read once per workgroup with
  `sessions.metas`) and `pinned`. A session the hub names as creator (the asking session of a task captured with
  `person.request`, `role` `asking`, or an orchestrator, `role` `orchestrator`) is the session node itself: the tasks
  it created hang below it; each one whose own task no top node reaches (a cycle of creators) names its tasks at the
  top in a node `creator` `orchestrator` or `asking` (`id` and `short_id` of the session), its tasks directly below it,
  so no session is shown or counted twice, as the web client shows it. The order is the hub's (pinned tasks first,
  then the newest activity); the creators in the order of their best placed task, the children of a node oldest
  first.
- `task pin --task TASK` / `task unpin --task TASK`: the pin of the user, stored on the hub (`PUT` / `DELETE
  /v1/tasks/{task}/pin`): pinned tasks come first, the newest pin first (pinning again keeps the time), so a pinned
  task stands first among its creator's tasks and the node at the top that holds it comes first - its creator, or, for
  a creator inside another task's tree, that tree; in every browser and here (the web client: first in the task's
  group, or in its creator's one list while that card is ungrouped).

Rows the hub sends that do not fit the API shape are left out and counted (`unverified`).
A node of a task's main session, the answer of `--task` and the answers of pin and unpin carry the task's link `url`
(`agent_platform.weblinks`; null for the tree of a whole organization).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from agent_platform.account import Account, unverified
from agent_platform.attention import _org as member_org
from agent_platform.commands import Context, Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.sessions import metas
from agent_platform.weblinks import of_task, task_url
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7

MODEL = re.compile(r"^claude-([a-z]+)-(\d+)-(\d+)$")


def model_name(model: str | None) -> str | None:
    """The name of a model the hub sends no name with: Claude Code's (`claude-opus-5-5` -> `Opus 5.5`), another model
    its ID, none without one."""
    if model is None:
        return None
    match = MODEL.match(model)
    return model if match is None else f"{match[1].capitalize()} {match[2]}.{match[3]}"


def shown_model(model: str | None, label: object) -> str | None:
    """The name of a session's model: the one the hub sends with it (`model_label`), for a model of every provider
    alike; without one (an older hub, a model its catalog does not name) `model_name`, as the web
    client's `modelLabel`."""
    return label if model is not None and isinstance(label, str) and label else model_name(model)


def short_id(session: str) -> str:
    """The first two groups of an ID (`0193000a-1b2c`)."""
    return "-".join(session.split("-")[:2])


MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")
"""A model ID as the contracts have it (`common.json#/$defs/model_id`)."""


def _time(value: object) -> bool:
    """A time of the API form (`common.json#/$defs/time`, the strict parser of the encoding)."""
    if not isinstance(value, str):
        return False
    try:
        parse_time(value)
    except CryptoError:
        return False
    return True


def _session(value: object) -> dict[str, Any] | None:
    """A `start_session` as the API form has it, else None; every key the contract requires is present (a missing
    `parent_session_id` or `model_id` is no explicit null), the model ID and the start time in their forms."""
    if not isinstance(value, dict) or not is_uuid7(str(value.get("session_id"))):
        return None
    if "parent_session_id" not in value or "model_id" not in value:
        return None
    parent, model = value["parent_session_id"], value["model_id"]
    if not is_uuid7(str(value.get("task_id"))) or not (parent is None or is_uuid7(str(parent))):
        return None
    if not (model is None or (isinstance(model, str) and MODEL_ID.fullmatch(model))):
        return None
    if not _time(value.get("created_at")):
        return None
    return value


def _creator(value: object) -> tuple[str, dict[str, Any] | None] | None:
    """`(origin key, orchestrator session or None)` of a creator; None for a creator outside the API form, also one
    without its key `session` (required; a missing key is no explicit null)."""
    if value is None:
        return "unknown", None
    if not isinstance(value, dict) or value.get("kind") not in ("user", "agent") or not is_uuid7(str(value.get("id"))):
        return None
    if "session" not in value:
        return None
    if value.get("session") is None:
        return f"{value['kind']}:{value['id']}", None
    session = _session(value["session"])
    return None if session is None else (f"session:{session['session_id']}", session)


GROUPS = ("waiting", "running", "noagent", "finished")
"""The groups of a creator's tasks the hub counts (`start_count.groups`)."""
STATE_GROUPS = ("waiting", "running", "pending", "unknown", "noagent", "finished")
"""The groups that tell a wait and an unknown task from rest (`start_count.state_groups`, ADR-4759)."""


def _figure(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _per_group(value: object, names: tuple[str, ...]) -> bool:
    """The figures of exactly these groups, or null."""
    if value is None:
        return True
    return isinstance(value, dict) and set(value) == set(names) and all(_figure(n, 0) for n in value.values())


def _counts(value: object) -> tuple[dict[str, dict[str, Any]] | None, int]:
    """The hub's figures per creator's card by its key (`start_count`), None in a cut read, from an older hub or for an
    answer outside the API form, and how many rows were left out (`unverified`): an entry outside the form, also one
    without its key `creator` or `groups` (the contract requires both; a missing key is no explicit null), or a
    `creators` that is no list (one)."""
    if not isinstance(value, list):
        return None, 0 if value is None else 1
    found: dict[str, dict[str, Any]] = {}
    rejected = 0
    for item in value:
        if (
            not isinstance(item, dict)
            or "creator" not in item
            or "groups" not in item
            or not _figure(item.get("tasks"), 1)
        ):
            rejected += 1
            continue
        creator, groups = _creator(item["creator"]), item["groups"]
        valid = _per_group(groups, GROUPS)
        if "state_groups" in item:  # absent from a hub before ADR-4759
            groups = item["state_groups"]
            valid = valid and _per_group(groups, STATE_GROUPS)
        if creator is not None and valid:
            found[creator[0]] = {"tasks": item["tasks"], "groups": groups}
        else:
            rejected += 1
    return found, rejected


def _figures_of(counts: dict[str, dict[str, Any]] | None, key: str) -> dict[str, Any]:
    """The hub's figures of a creator's card (its distinct tasks and its tasks per group), never counted here; none in a
    cut read, from an older hub or for a card the hub does not name."""
    figures = (counts or {}).get(key)
    if figures is None:
        return {"started": None, "groups": None}
    return {"started": figures["tasks"], "groups": figures["groups"]}


Listed = tuple[dict[str, Any], bool, str, Any, "dict[str, Any] | None"]
"""`(task row, pinned, origin key, creator, the creator's orchestrator session)` of one task."""


def _tasks(org: str, task: str | None, listed: list[Any]) -> list[Listed]:
    """The well-formed tasks of the org (and of `task`); `pinned_at` and `creator` are required keys of a `start_task`
    (a missing one is no explicit null), `pinned_at` a time or null, and `group` absent (an older hub), null or one of
    `GROUPS`."""
    found: list[Listed] = []
    for item in listed:
        if not isinstance(item, dict) or not isinstance(item.get("task"), dict):
            continue
        if "creator" not in item or "pinned_at" not in item:
            continue
        if not (item["pinned_at"] is None or _time(item["pinned_at"])):
            continue
        if item.get("group") is not None and item["group"] not in GROUPS:
            continue
        row, creator = item["task"], _creator(item["creator"])
        if creator is None or row.get("org_id") != org or not is_uuid7(str(row.get("task_id"))):
            continue
        if not is_uuid7(str(row.get("wg_id"))) or (task is not None and row["task_id"] != task):
            continue
        found.append((row, item.get("pinned_at") is not None, creator[0], item.get("creator"), creator[1]))
    return found


def starts(account: Account, org: str, task: str | None) -> dict[str, Any]:
    """The start tree (module docstring)."""
    org = member_org(account, org)
    focus = None if task is None else uuid_argument(task)
    query = "" if focus is None else f"?task={segment(focus)}"
    answer = account.call("GET", f"/v1/orgs/{segment(org)}/session-starts{query}")
    listed, sessions_listed = answer.get("tasks"), answer.get("sessions")
    if not isinstance(listed, list) or not isinstance(sessions_listed, list):
        raise unverified("response_invalid")
    tasks = _tasks(org, focus, listed)
    ids = {str(row["task_id"]) for row, *_ in tasks}
    sessions = sorted(
        (found for found in map(_session, sessions_listed) if found is not None and found["task_id"] in ids),
        key=lambda item: (str(item["created_at"]), str(item["session_id"])),
    )
    names = account.names(org).members
    titles: dict[str, tuple[str | None, str | None]] = {}
    for wg in sorted({str(row["wg_id"]) for row, *_ in tasks}):
        titles.update(metas(account, org, wg))
    figures, rejected = _counts(answer.get("creators"))
    nodes = _tree(tasks, sessions, names, titles, figures)
    for node in nodes:
        if "task_id" in node:  # a task's main session: the task's link beside its ID
            node["url"] = task_url(account, org, node["task_id"])
    shown = [node for node in nodes if node["kind"] == "session"]
    counts: dict[str | None, int] = {}
    for node in shown:
        counts[node["model_id"]] = counts.get(node["model_id"], 0) + 1
    labels = {item["model_id"]: item["model_label"] for item in sessions if isinstance(item.get("model_label"), str)}
    more = answer.get("more")
    return {
        "org_id": org,
        "task_id": focus,
        "url": task_url(account, org, focus),
        "generated_at": answer.get("generated_at"),
        "sessions": len(shown),
        "models": [
            {"model_id": model, "model": shown_model(model, labels.get(model)), "sessions": count}
            for model, count in sorted(counts.items(), key=lambda item: (-item[1], item[0] or ""))
        ],
        "more": more if isinstance(more, int) and more >= 0 else 0,
        "sessions_cut": answer.get("sessions_cut") is True,
        "nodes": nodes,
        "unverified": len(listed) - len(tasks) + len(sessions_listed) - len(sessions) + rejected,
    }


def _role(creator: Any) -> str:
    """Why a creator's session created tasks: `orchestrator` (an agent bound to it) or `asking` (it asked the person
    the hub names, `user`, with `person.request`)."""
    return "orchestrator" if isinstance(creator, dict) and creator.get("kind") == "agent" else "asking"


def _origin(creator: Any, session: dict[str, Any] | None, names: dict[str, str]) -> dict[str, Any]:
    """A top node that is no session node: the creator of tasks, or a creator's session in a cycle of creators, which
    is a session node of the tree already and here only names the tasks of the cycle (module docstring)."""
    if session is not None:
        node = {"level": 0, "kind": "creator", "creator": _role(creator), "id": session["session_id"]}
        return node | {"short_id": short_id(session["session_id"]), "name": None}
    kind, person = ("unknown", None) if creator is None else (creator["kind"], creator["id"])
    return {"level": 0, "kind": "creator", "creator": kind, "id": person, "name": names.get(str(person))}


def _tree(
    tasks: list[Listed],
    sessions: list[dict[str, Any]],
    names: dict[str, str],
    titles: dict[str, tuple[str | None, str | None]],
    counts: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The nodes depth first (module docstring; the same rule as `startTree` of the web client); `counts` the hub's
    figures per creator's card (`_counts`)."""
    ids = {str(item["session_id"]) for item in sessions}
    mains: dict[str, list[dict[str, Any]]] = {}
    children: dict[str, list[dict[str, Any]]] = {}
    for item in sessions:
        parent = item["parent_session_id"]
        target = mains.setdefault(item["task_id"], []) if parent is None else children.setdefault(parent, [])
        target.append(item)
    rows = {str(row["task_id"]): (row, pinned) for row, pinned, *_ in tasks}
    started: dict[str, list[dict[str, Any]]] = {}
    origins: list[tuple[str, Any, dict[str, Any] | None]] = []
    for row, _pinned, key, creator, orchestrator in tasks:
        if key not in started:
            started[key] = []
            origins.append((key, creator, orchestrator))
        started[key].extend(mains.get(str(row["task_id"]), []))
    placed: set[str] = set()
    groups: list[list[dict[str, Any]]] = []
    nodes: list[dict[str, Any]] = []

    def session_node(item: dict[str, Any], level: int, task: bool) -> dict[str, Any]:
        node = {
            "level": level,
            "kind": "session",
            "session_id": item["session_id"],
            "short_id": short_id(item["session_id"]),
            "model_id": item["model_id"],
            "model": shown_model(item["model_id"], item.get("model_label")),
            "started_at": item["created_at"],
            "started": 0,
        }
        if task:
            row, pinned = rows[item["task_id"]]
            node |= {"task_id": item["task_id"], "number": row.get("number"), "pinned": pinned}
            node["title"] = titles.get(item["task_id"], (None, None))[0]
        return node

    def visit(item: dict[str, Any], level: int) -> None:
        placed.add(str(item["session_id"]))
        node = session_node(item, level, item["parent_session_id"] is None)
        nodes.append(node)
        below = [*children.get(item["session_id"], []), *started.get(f"session:{item['session_id']}", [])]
        # `placed` is checked right before each child: the descent into one child may place a later one (a cycle of
        # creators), which then stays below that child alone and is counted there
        shown = 0
        for child in below:
            if child["session_id"] in placed:
                continue
            shown += 1
            visit(child, level + 1)
        node["started"] = shown

    def top(key: str, creator: Any, below: list[dict[str, Any]], session: dict[str, Any] | None, inner: bool) -> None:
        nonlocal nodes
        nodes = []
        groups.append(nodes)
        node = (
            session_node(session, 0, False) | {"role": _role(creator)}
            if session is not None and not inner
            else _origin(creator, session, names)
        )
        nodes.append(node | _figures_of(counts, key))
        for main in below:
            visit(main, 1)

    # an orchestrator that is a node of the tree takes its tasks below it; the others are at the top
    def inside(orchestrator: dict[str, Any] | None) -> bool:
        return orchestrator is not None and orchestrator["session_id"] in ids

    for key, creator, orchestrator in origins:
        if not inside(orchestrator):
            top(key, creator, started[key], orchestrator, False)
    # one whose own task no top node reaches (a cycle of creators) becomes a top node, so no listed task is left out;
    # the tasks of every such card are reserved before the descent into the first one, so each stands directly in its
    # creator's card, never below another card's session
    left = [
        (key, creator, orchestrator, [main for main in started[key] if main["session_id"] not in placed])
        for key, creator, orchestrator in origins
        if inside(orchestrator)
    ]
    left = [entry for entry in left if entry[3]]
    placed.update(str(main["session_id"]) for *_rest, below in left for main in below)
    for key, creator, orchestrator, below in left:
        top(key, creator, below, orchestrator, True)
    # the top nodes in the order of the best placed task each holds (a pinned task below an orchestrator that is
    # itself a node of another task's tree still brings that tree first); one without a task keeps its place at the end
    rank = {str(row["task_id"]): index for index, (row, *_rest) in enumerate(tasks)}
    groups.sort(
        key=lambda group: min((rank[node["task_id"]] for node in group if "task_id" in node), default=len(rank))
    )
    return [node for group in groups for node in group]


def pin(account: Account, task: str, pinned: bool) -> dict[str, Any]:
    """`task pin` / `task unpin` (module docstring)."""
    target = f"/v1/tasks/{segment(uuid_argument(task))}/pin"
    link = of_task(account, task)  # read before the write: a refused read changes nothing
    answer = account.call("PUT", target, {}) if pinned else account.call("DELETE", target)
    if answer.get("task_id") != task:
        raise unverified("response_invalid")
    return {"task_id": task, **link, "pinned": pinned, "pinned_at": answer.get("pinned_at")}


def _starts(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return starts(account, args.org, args.task)


def _pin(pinned: bool) -> Callable[[Account, Any, Context], dict[str, Any]]:
    def run(account: Account, args: Any, context: Context) -> dict[str, Any]:
        return pin(account, args.task, pinned)

    return run


def register(tree: Tree) -> None:
    group = tree.group("session", "sessions of tasks")
    sub = tree.command(
        group,
        "starts",
        _starts,
        "who started whom: the start tree of an organization's sessions (or of one task) with model and start time",
        example="agent-platform session starts --org <org_id> [--task <task_id>]",
        words="wer hat wen gestartet startbaum baum subagenten orchestrator modell who started whom start tree",
        then="agent-platform task pin --task <task_id>",
        trim="first",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--task", help="only this task")
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    for action, pinned, text, words in (
        (
            "pin",
            True,
            "pin a task in who started whom: first among its creator's tasks, the newest pin first, for you on every"
            " device",
            "anheften oben pin top",
        ),
        ("unpin", False, "remove your pin of a task", "lösen nicht mehr anheften unpin"),
    ):
        sub = tree.command(
            group,
            action,
            _pin(pinned),
            text,
            writes=True,
            example=f"agent-platform task {action} --task <task_id>",
            words=words,
            then="agent-platform session starts --org <org_id>",
        )
        sub.add_argument("--task", required=True)
