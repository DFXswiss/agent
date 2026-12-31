"""Who started whom in the hub fake as the hub runs it (ADR-715; 03-api.md section 4.6, `agent_hub.sessions.starts`):

- `GET /v1/orgs/{org}/session-starts?task` (members, else `404`; any other parameter or a `task` that is no UUIDv7
  `400 request_invalid`): the tasks of the workgroups the caller may read that have a session - not closed, or pinned
  by the caller (the double keeps no closing time: a closed task counts as closed long ago) - pinned first (newest
  pin first), then the newest activity; with `task` only that task (`404` when it is not listed). Each task with its
  row, the caller's `pinned_at` and its `creator` (`starts(hub).creators[task]`, else the person who created it: its
  `owner_id`, as the task's first `task.meta` is the owner's in the double); its sessions oldest first with ID, task,
  parent, model (with `model_label` where the row has one, as an older hub sends none) and start time.
  `starts(hub).limit` cuts the tasks like the hub's 200 (`more` counts the rest). Each
  task names its `group` (`starts(hub).groups[task]`, else none) and `creators` the figures of each creator's card as
  the hub counts them (distinct tasks, per group), none in a cut read; `starts(hub).older` answers as an older hub.
- `PUT` / `DELETE /v1/tasks/{task}/pin` (a task the caller reads, else `404`): `starts(hub).pins[(user, task)]`; a
  repeated pin keeps its time.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, cast

from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.log.state import WG

from ..hubfake import HubFake, Json, Request, now_ms_text

SESSION_FIELDS = ("session_id", "task_id", "parent_session_id", "model_id", "created_at")


@dataclass
class Starts:
    pins: dict[tuple[str, str], str] = field(default_factory=dict)
    creators: dict[str, Json | None] = field(default_factory=dict)
    limit: int = 200
    groups: dict[str, str | None] = field(default_factory=dict)
    """The group the hub names for a task (`start_task.state_group`; none without an entry)."""
    older: bool = False
    """An older hub: no `group`, no `state_group` and no `creators`."""


def _card(creator: Json | None) -> str:
    """The key of a creator's card as the hub forms it (`agent_hub.sessions.starts.creator_key`)."""
    if creator is None:
        return "unknown"
    session = creator["session"]
    return f"session:{session['session_id']}" if session is not None else f"{creator['kind']}:{creator['id']}"


OWN = ("pending", "unknown")
"""The groups `state_group` alone names; `group` says `noagent` for them (`agent_hub.sessions.starts.OWN_GROUPS`)."""


def _figures(tasks: list[Json]) -> list[Json]:
    """The figures of each creator's card as the hub counts them: distinct tasks, per group (none without groups)."""
    cards: dict[str, Json] = {}
    for item in tasks:
        card = cards.setdefault(_card(item["creator"]), {"creator": item["creator"], "tasks": set(), "of": []})
        card["tasks"].add(item["task"]["task_id"])
        card["of"].append((item["group"], item["state_group"]))

    def counted(card: Json, place: int, names: tuple[str, ...]) -> Json | None:
        of = [groups[place] for groups in card["of"]]
        return None if None in of else {name: of.count(name) for name in names}

    return [
        {
            "creator": card["creator"],
            "tasks": len(card["tasks"]),
            "groups": counted(card, 0, ("waiting", "running", "noagent", "finished")),
            "state_groups": counted(card, 1, ("waiting", "running", *OWN, "noagent", "finished")),
        }
        for card in cards.values()
    ]


def starts(hub: HubFake) -> Starts:
    found = getattr(hub, "adr715_starts", None)
    if found is None:
        found = Starts()
        setattr(hub, "adr715_starts", found)  # noqa: B010
    return cast(Starts, found)


def install(hub: HubFake) -> None:
    def readable(request: Request, task: Json) -> bool:
        org = hub.orgs.get(task["org_id"])
        return org is not None and org.log.state.can_read(cast(str, request.user), WG, task["wg_id"])

    def sessions_of(found: Json) -> list[Json]:
        return [item["session"] for item in found.get("sessions", []) if isinstance(item, dict)]

    def tree(request: Request, body: Any, org: str) -> tuple[int, Any]:
        state = hub.orgs[org].log.state if org in hub.orgs else None
        user = cast(str, request.user)
        if state is None or state.member(user) is None:
            return 404, {"error": "not_found"}
        query, held = request.query, starts(hub)
        if set(query) - {"task"} or ("task" in query and not is_uuid7(query["task"])):
            return 400, {"error": "request_invalid"}
        focus = query.get("task")

        def listed(task: Json) -> bool:
            if focus is not None:
                return bool(task["task_id"] == focus)
            return task["state"] != "closed" or (user, task["task_id"]) in held.pins

        rows = [
            found
            for found in hub.tasks.values()
            if found["task"]["org_id"] == org
            and readable(request, found["task"])
            and sessions_of(found)
            and listed(found["task"])
        ]
        if focus is not None and not rows:
            return 404, {"error": "not_found"}
        rows.sort(key=lambda found: (found["task"]["last_activity_at"], found["task"]["task_id"]), reverse=True)
        rows.sort(key=lambda found: held.pins.get((user, found["task"]["task_id"]), ""), reverse=True)
        page = rows[: held.limit]
        sessions = sorted(
            (session for found in page for session in sessions_of(found)),
            key=lambda session: (session["created_at"], session["session_id"]),
        )
        person = {"kind": "user", "session": None}
        tasks = [
            {
                "task": found["task"],
                "pinned_at": held.pins.get((user, found["task"]["task_id"])),
                "creator": held.creators.get(found["task"]["task_id"], person | {"id": found["task"]["owner_id"]}),
                "group": "noagent" if named in OWN else named,
                "state_group": named,
            }
            for found in page
            for named in [held.groups.get(found["task"]["task_id"])]
        ]
        more = len(rows) - len(page)
        extra: Json = {} if held.older else {"creators": None if more else _figures(tasks)}
        if held.older:
            newer = ("group", "state_group")
            tasks = [{key: value for key, value in item.items() if key not in newer} for item in tasks]
        return 200, {
            **extra,
            "generated_at": now_ms_text(),
            "tasks": tasks,
            "more": more,
            "sessions": [
                {name: session.get(name) for name in SESSION_FIELDS}
                | {name: value for name, value in session.items() if name == "model_label"}
                for session in sessions
            ],
            "sessions_cut": False,
            # the head's figures as the hub counts them (most used model first, then by model)
            "totals": {
                "sessions": len(sessions),
                "models": [
                    {"model": model, "count": count}
                    for model, count in sorted(
                        Counter(session.get("model_id") for session in sessions).items(),
                        key=lambda item: (-item[1], item[0] or ""),
                    )
                ],
            },
        }

    def pin(request: Request, body: Any, task: str) -> tuple[int, Any]:
        found = hub.tasks.get(task)
        if found is None or not readable(request, found["task"]):
            return 404, {"error": "not_found"}
        key, pins = (cast(str, request.user), task), starts(hub).pins
        if request.method == "DELETE":
            pins.pop(key, None)
            return 200, {"task_id": task, "pinned_at": None}
        pins.setdefault(key, now_ms_text())
        return 200, {"task_id": task, "pinned_at": pins[key]}

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/session-starts", tree)
    hub.add_route("PUT", r"/v1/tasks/(?P<task>[0-9a-f-]+)/pin", pin)
    hub.add_route("DELETE", r"/v1/tasks/(?P<task>[0-9a-f-]+)/pin", pin)
