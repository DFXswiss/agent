"""Task handling routes of the hub fake as the hub runs them (ADR-1012, 03-api.md section 4.15a); the switch is
`features.task_handling` of `HubFake.features` (off unless a test sets it, as on `stg` and `prd`):

- `POST /v1/tasks` (`HubFake.r_task_create`, wrapped): `handling` while the switch is off, a captured task (only the
  `task.meta`, no `start`) with anything but `todo`, a task with its prompt or `start` with `todo` or an unknown value,
  and an analysis with anything but `session` are `400 request_invalid` at `/handling`; a new task's row carries its
  `handling` (a captured task `todo`, else the named one, else the organization's `default_handling`, `session` for
  `todo`; an analysis `session`), as the hub's row always does;
- `POST /v1/tasks/{task}/prompts` (wrapped): the first prompt of a `todo` task makes it `session`;
- `PUT /v1/tasks/{task}/handling {handling}` (a feature route: `404` while the switch is off): an unknown task `404`, a
  task the caller cannot write `403 forbidden`, the hosted orchestrator's task (`orchestrator` true on the row) and an
  analysis `403 forbidden` with `detail.reason`, an unknown value `400 request_invalid` at `/handling`, a closed task
  `409 conflict` with `detail.reason: "closed"`, a main session that has not ended (`Handling.running`, or a stored
  session row that runs) `409 conflict` with `detail.reason: "running"`; answers `{task}`;
- `GET /v1/orgs/{org}/task-handling` (members, else `404`; a feature route) and `PUT` (admins, else `403 forbidden`;
  the four values exactly, else `400 request_invalid`; a model outside `hubfake.CATALOG_MODELS` `400 params_invalid`
  at the field, an unknown handling `400 request_invalid` at `/default_handling`): `{settings, defaults, stored,
  set_at}`, the defaults DFX's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from agent_hub.sessions import rows as hub_rows

from ..hubfake import CATALOG_MODELS, HubFake, Json, Request, now_ms_text, task_facts

VALUES = ("todo", "session", "orchestrator")
DEFAULTS: Json = {
    "orchestrator_model": "claude-fable-5-2",
    "executor_model": "claude-opus-5-5",
    "session_model": "claude-opus-5-5",
    "default_handling": "session",
}


@dataclass
class Handling:
    settings: dict[str, tuple[Json, str]] = field(default_factory=dict)
    """The stored setting per organization with its time."""
    running: set[str] = field(default_factory=set)
    """Tasks whose main session has not ended (beside a stored session row that runs)."""
    changes: list[tuple[str, str]] = field(default_factory=list)


def handling(hub: HubFake) -> Handling:
    found = getattr(hub, "handling", None)
    if found is None:
        found = Handling()
        setattr(hub, "handling", found)  # noqa: B010
    return cast(Handling, found)


def switched_on(hub: HubFake) -> bool:
    return (hub.features or {}).get("task_handling") is True


def _refused(pointer: str = "/handling", code: str = "request_invalid") -> tuple[int, Json]:
    return 400, {"error": code, "detail": {"pointers": [pointer]}}


def install(hub: HubFake) -> None:  # noqa: PLR0915
    found = handling(hub)
    create, prompt = hub.r_task_create, hub.r_task_prompt

    def setting(org: str) -> Json:
        stored = found.settings.get(org)
        return dict(DEFAULTS) if stored is None else dict(stored[0])

    def task_create(request: Request, body: Json) -> tuple[int, Any]:
        value = body.get("handling")
        captured = body.get("start") is not True and len(body.get("events") or []) == 1
        if "handling" in body:
            allowed = ("session",) if body.get("analysis") else ("todo",) if captured else ("session", "orchestrator")
            if not switched_on(hub) or value not in allowed:
                return _refused()
        known = body["task_id"] in hub.tasks
        status, answer = create(request, body)
        if status == 200 and not known:
            org = cast(str, hub.org_of_wg(body["wg_id"]))
            preset = setting(org)["default_handling"]
            fallback = "session" if preset == "todo" or body.get("analysis") else preset
            hub.tasks[body["task_id"]]["task"]["handling"] = "todo" if captured else value or fallback
        return status, answer

    def task_prompt(request: Request, body: Json, task: str) -> tuple[int, Any]:
        status, answer = prompt(request, body, task)
        row = hub.tasks[task]["task"] if status == 200 else {}
        if row.get("handling") == "todo":
            row["handling"] = "session"
        return status, answer

    def runs(stored: Json) -> bool:
        main = stored["task"].get("main_session_id")
        sessions = [item["session"] for item in stored.get("sessions") or [] if isinstance(item, dict)]
        live = any(
            s.get("session_id") == main and hub_rows.session_facts(str(s.get("state")))["running"] for s in sessions
        )
        return stored["task"]["task_id"] in found.running or live

    def task_handling(request: Request, body: Any, task: str) -> tuple[int, Any]:  # noqa: PLR0911
        stored = hub.tasks.get(task)
        if not switched_on(hub) or stored is None:
            return 404, {"error": "not_found"}
        row = stored["task"]
        org = hub.orgs[cast(str, hub.org_of_wg(row["wg_id"]))]
        if not org.log.state.can_write_wg(cast(str, request.user), row["wg_id"]):
            return 403, {"error": "forbidden"}
        if row.get("orchestrator") is True or row.get("analysis"):
            reason = "orchestrator" if row.get("orchestrator") is True else "analysis"
            return 403, {"error": "forbidden", "detail": {"reason": reason}}
        if not isinstance(body, dict) or set(body) != {"handling"} or body["handling"] not in VALUES:
            return _refused()
        if row.get("state") == "closed":
            return 409, {"error": "conflict", "detail": {"reason": "closed"}}
        if runs(stored):
            return 409, {"error": "conflict", "detail": {"reason": "running"}}
        if body["handling"] == "todo" and row.get("main_session_id") is not None:
            return _refused()
        row["handling"] = body["handling"]
        found.changes.append((task, body["handling"]))
        return 200, {"task": task_facts(row)}

    def answer(org: str) -> Json:
        stored = found.settings.get(org)
        return {
            "settings": setting(org),
            "defaults": dict(DEFAULTS),
            "stored": stored is not None,
            "set_at": None if stored is None else stored[1],
        }

    def org_get(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if not switched_on(hub) or hub._member(request, org) is None:
            return 404, {"error": "not_found"}
        return 200, answer(org)

    def org_put(request: Request, body: Any, org: str) -> tuple[int, Any]:
        member = hub._member(request, org) if switched_on(hub) else None
        if member is None:
            return 404, {"error": "not_found"}
        if not member.log.state.is_admin(cast(str, request.user)):
            return 403, {"error": "forbidden"}
        if not isinstance(body, dict) or set(body) != set(DEFAULTS):
            return 400, {"error": "request_invalid"}
        for name in ("orchestrator_model", "executor_model", "session_model"):
            if body[name] not in CATALOG_MODELS:
                return _refused(f"/{name}", "params_invalid")
        if body["default_handling"] not in VALUES:
            return _refused("/default_handling")
        if body != setting(org):
            found.settings[org] = (dict(body), now_ms_text())
        return 200, answer(org)

    hub.override("r_task_create", task_create)
    hub.override("r_task_prompt", task_prompt)
    hub.add_route("PUT", r"/v1/tasks/(?P<task>[0-9a-f-]+)/handling", task_handling)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/task-handling", org_get)
    hub.add_route("PUT", r"/v1/orgs/(?P<org>[0-9a-f-]+)/task-handling", org_put)
