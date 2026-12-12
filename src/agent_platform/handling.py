"""How a task is handled in the agent tool (ADR-1012 section 5; 03-api.md section 4.15a; twin of the web's dialog
"New task", the tab "Details" and the page "Task handling").

A task's `handling` is `todo` (only the task, nothing starts), `session` (one session works on it) or `orchestrator`
(a main session that writes no code itself and coordinates subagents). Everything here sits behind the hub's feature
switch `task_handling`, asked as work management asks for its own (`work`, ADR-906 section 11): `features.task_handling`
of the signed `GET /v1/config` is true, anything else - false, no `features`, a hub from before the switch - is off.
While it is off a command with a new option or a new command ends as `hub_refused` with `reason` `task_handling_off`
before any request to a route of the feature, and `task show`, `task list` and `task overview` name no handling.

- `--handling` of `task create` and `task start` (`session` or `orchestrator`; `todo` only where the command captures,
  which these two never do) and of `task capture` (only `todo`): the value is checked here first (`invalid_argument`
  `handling_invalid`), then the switch, before anything is written (`chosen`). `task create` sends it as `handling` of
  `POST /v1/tasks`; `task capture` sends `todo` the same way; `task start` changes it with
  `PUT /v1/tasks/{task}/handling` before the first prompt, since the hub starts a to-do as `session` otherwise. Without
  the option, while the switch is on, the tool sends the preselection of the web's dialog, because the hub applies the
  organization's role model only to a handling the request names: `task create` the organization's `default_handling`
  (`session` for `todo`), `task start` the same for a task that is still a to-do (a handling chosen before stays), and
  `task capture` `todo` (`started_default`, `captured_default`); while the switch is off, or the setting answers `404`,
  nothing is sent. A refusal of the hub at `/handling` is `handling_invalid` as well (`refusal`).
- `task handling --task --handling` (`change`): `PUT /v1/tasks/{task}/handling {handling}`, answered with the task row.
  The hub refuses while a main session of the task has not ended (`409 conflict`, `detail.reason` `running`: reason
  `handling_running`) and for a closed task (`closed`: `handling_closed`); the hosted orchestrator's task and an
  analysis always stay `session` (`403 forbidden`, `detail.reason` `orchestrator` or `analysis`: `handling_fixed` with
  `fixed_for`). Every other refusal stays what it is (a task the account cannot read is `404 not_found`).
- `task show`, `task list` and `task overview` (`Shown`): the row's `handling` while the switch is on; the switch is
  asked once per command and only when a row carries a handling, so a hub from before ADR-1012 costs no request.
- `org task-handling [--org]` (`org_setting`): `GET /v1/orgs/{org}/task-handling` - the role models and the preselected
  handling in effect, DFX's defaults, whether the organization stored its own (`stored`, `set_at`) and per value one
  line saying where it applies (`values`). Without `--org` the account's only organization (`org_ambiguous` naming them
  otherwise). `org task-handling --set NAME=VALUE` (repeatable; admins) changes it: the named values over the current
  ones, all four sent with `PUT` (`save`). A model ID is checked here by its form only (`model_invalid`); one the
  catalog does not allow is the hub's `400 params_invalid` at the field, shown as `model_unknown` with the `field`,
  whose next step names `agent-platform models`. A non-admin gets `not_admin`.
"""

from __future__ import annotations

from typing import Any

from agent_platform import work
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.modelaccess import chosen_org, model_choice, model_of

FEATURE = "task_handling"
REASON = "task_handling_off"
VALUES = ("todo", "session", "orchestrator")
STARTED = ("session", "orchestrator")
"""The handlings of a task that starts an agent (`task create`, `task start`)."""
CAPTURED = ("todo",)
"""The handling of a task that is only captured (`task capture`)."""
MODELS = ("orchestrator_model", "executor_model", "session_model")
SETTINGS = (*MODELS, "default_handling")
FIXED = ("orchestrator", "analysis")
"""`detail.reason` of the hub's `403 forbidden`: tasks whose handling is always `session`."""
APPLIES = {
    "orchestrator_model": ("the model of a new task handled by an orchestrator session when no model is chosen for it"),
    "executor_model": "the model of a subagent an orchestrator session starts without naming a model",
    "session_model": "the model of a new task handled by one session when no model is chosen for it",
    "default_handling": (
        "the handling preselected for a new task, and the hub's choice for a task with a prompt that names none "
        "(todo: such a task is handled by one session)"
    ),
}


# --- the switch ---


def switched_off() -> PlatformError:
    """The refusal of every new option and command while the hub does not serve task handling."""
    return PlatformError("hub_refused", reason=REASON)


def enabled(account: Account) -> bool:
    """Whether the hub has task handling switched on (module docstring); a failure of the request stays what it is."""
    features = account.call("GET", work.CONFIG).get("features")
    return isinstance(features, dict) and features.get(FEATURE) is True


def require(account: Account) -> None:
    if not enabled(account):
        raise switched_off()


def checked(value: str, allowed: tuple[str, ...]) -> str:
    """A handling given on the command line that `allowed` admits for the command (`handling_invalid` otherwise)."""
    if value not in allowed:
        raise PlatformError("invalid_argument", reason="handling_invalid", allowed=list(allowed))
    return value


def chosen(account: Account, value: str | None, allowed: tuple[str, ...]) -> str | None:
    """`--handling` of a command: None without the option (nothing asked, nothing sent); else the value checked for
    the command and then the switch, before anything is written."""
    if value is None:
        return None
    found = checked(value, allowed)
    require(account)
    return found


def refusal(error: PlatformError) -> PlatformError:
    """The hub's refusal of a handling (`400` at `/handling`) as `invalid_argument` `handling_invalid`; every other
    error unchanged."""
    pointers = error.detail.get("pointers")
    if error.fields.get("status") == 400 and isinstance(pointers, list) and "/handling" in pointers:
        failed = PlatformError("invalid_argument", **{**error.fields, "reason": "handling_invalid"})
        failed.detail = error.detail
        return failed
    return error


# --- a task's handling ---


def _changed(error: PlatformError) -> PlatformError:
    """The refusal of `PUT /v1/tasks/{task}/handling` as the tool shows it (module docstring)."""
    code, reason = error.fields.get("hub_error"), error.detail.get("reason")
    if code == "conflict" and reason in ("running", "closed"):
        return PlatformError("hub_refused", **{**error.fields, "reason": f"handling_{reason}"})
    if code == "forbidden" and reason in FIXED:
        return PlatformError("hub_refused", **{**error.fields, "reason": "handling_fixed", "fixed_for": reason})
    return refusal(error)


def change(account: Account, task: str, value: str) -> dict[str, Any]:
    """`PUT /v1/tasks/{task}/handling`: the task's handling as the hub answers it (`response_invalid` for an answer
    without one)."""
    path = f"/v1/tasks/{segment(uuid_argument(task))}/handling"
    try:
        answer = account.call("PUT", path, {"handling": value})
    except PlatformError as error:
        raise _changed(error) from None
    row = answer.get("task")
    if not isinstance(row, dict) or row.get("handling") not in VALUES:
        raise PlatformError("hub_refused", reason="response_invalid")
    return {"task_id": task, "handling": row["handling"]}


class Shown:
    """The `handling` of task rows for a listing or a view (module docstring): the switch is asked at most once, and
    only for a row that carries a handling."""

    def __init__(self, account: Account) -> None:
        self.account = account
        self.on: bool | None = None

    def of(self, row: dict[str, Any]) -> dict[str, str]:
        value = row.get("handling")
        if value not in VALUES:
            return {}
        if self.on is None:
            self.on = enabled(self.account)
        return {"handling": str(value)} if self.on else {}


# --- the organization's setting ---


def _values(value: object) -> dict[str, str] | None:
    """The four values of a setting, None when one is missing or malformed."""
    if not isinstance(value, dict):
        return None
    if any(model_of(value.get(name)) is None for name in MODELS) or value.get("default_handling") not in VALUES:
        return None
    return {name: str(value[name]) for name in SETTINGS}


def _answer(org: str, answer: dict[str, Any]) -> dict[str, Any]:
    settings, defaults = _values(answer.get("settings")), _values(answer.get("defaults"))
    stored, set_at = answer.get("stored"), answer.get("set_at")
    if settings is None or defaults is None or not isinstance(stored, bool):
        raise PlatformError("hub_refused", reason="response_invalid")
    if set_at is not None and not isinstance(set_at, str):
        raise PlatformError("hub_refused", reason="response_invalid")
    values = [
        {
            "name": name,
            "value": settings[name],
            "default": defaults[name],
            "applies": APPLIES[name],
            "text": f"{name}: {settings[name]} (default {defaults[name]}) - {APPLIES[name]}",
        }
        for name in SETTINGS
    ]
    return {
        "org_id": org,
        "settings": settings,
        "defaults": defaults,
        "stored": stored,
        "set_at": set_at,
        "values": values,
    }


def _path(org: str) -> str:
    return f"/v1/orgs/{segment(org)}/task-handling"


def org_setting(account: Account, org: str | None) -> dict[str, Any]:
    """`org task-handling [--org]` (module docstring)."""
    found = chosen_org(account, org)
    require(account)
    return _answer(found, account.call("GET", _path(found)))


def captured_default(account: Account) -> str | None:
    """The handling `task capture` sends without `--handling`: `todo` while the switch is on, else None (nothing)."""
    return "todo" if enabled(account) else None


def started_default(account: Account, org: str) -> str | None:
    """The handling `task create` and `task start` send without `--handling` (the preselection of the web's dialog):
    the organization's `default_handling`, `session` for `todo`; None (nothing is sent) while the switch is off or the
    setting cannot be read (`404`). The hub applies a role model only to a handling the request names."""
    if not enabled(account):
        return None
    try:
        answer = account.call("GET", _path(org))
    except PlatformError as error:
        if error.fields.get("hub_error") == "not_found":
            return None
        raise
    value = _answer(org, answer)["settings"]["default_handling"]
    return "session" if value == "todo" else str(value)


def parsed(pairs: list[str]) -> dict[str, str]:
    """The `--set NAME=VALUE` pairs, each name once, every value checked by its form."""
    changes: dict[str, str] = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or name not in SETTINGS or name in changes:
            raise PlatformError("invalid_argument", reason="setting_invalid")
        if name == "default_handling":
            changes[name] = checked(value, VALUES)
        else:
            changes[name] = str(model_choice(value))
    return changes


def _saved(error: PlatformError) -> PlatformError:
    """The refusal of `PUT /v1/orgs/{org}/task-handling` as the tool shows it (module docstring)."""
    if error.fields.get("hub_error") == "forbidden":
        return PlatformError("not_admin", **error.fields)
    pointers = error.detail.get("pointers")
    fields = [p.removeprefix("/") for p in pointers if isinstance(p, str)] if isinstance(pointers, list) else []
    wrong = next((name for name in MODELS if name in fields), None)
    if error.fields.get("hub_error") == "params_invalid" and wrong is not None:
        return PlatformError("invalid_argument", **{**error.fields, "reason": "model_unknown", "field": wrong})
    if error.fields.get("status") == 400 and "default_handling" in fields:
        return PlatformError("invalid_argument", **{**error.fields, "reason": "handling_invalid"})
    return error


def save(account: Account, org: str | None, pairs: list[str]) -> dict[str, Any]:
    """`org task-handling --set …` (module docstring): the named values over the current setting, all four sent."""
    changes = parsed(pairs)
    found = chosen_org(account, org)
    require(account)
    current = _answer(found, account.call("GET", _path(found)))["settings"]
    try:
        answer = account.call("PUT", _path(found), {**current, **changes})
    except PlatformError as error:
        raise _saved(error) from None
    return {**_answer(found, answer), "changed": sorted(name for name in changes if changes[name] != current[name])}


# --- commands ---


def _task_handling(account: Account, args: Any, context: Context) -> dict[str, Any]:
    task = uuid_argument(args.task)  # the value is one of `VALUES` (the parser's choices)
    require(account)
    return change(account, task, args.handling)


def _org_task_handling(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.set:
        return save(account, args.org, args.set)
    return org_setting(account, args.org)


HANDLING_HELP = "how the task is handled: todo (only the task), session (one session) or orchestrator"


def register(tree: Tree) -> None:
    sub = tree.command(
        tree.group("task", "tasks (sealed and opened on this computer)"),
        "handling",
        _task_handling,
        "change how a task is handled - todo, session or orchestrator - while no main session of it runs",
        writes=True,
        example="agent-platform task handling --task <task_id> --handling orchestrator",
        words=(
            "handling bearbeitung orchestrator orchestrierung koordinieren einzelne session nur todo aufgabe art "
            "coordinate single session to-do only way kind"
        ),
        then="agent-platform task start --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--handling", required=True, choices=VALUES, help=HANDLING_HELP)
    sub = tree.command(
        tree.group("org", "organizations"),
        "task-handling",
        _org_task_handling,
        "the organization's role models (orchestrator, executor, single session) and the preselected handling of a new"
        " task; --set changes them (admins)",
        writes=True,
        example="agent-platform org task-handling [--org <org_id>]",
        words=(
            "rollenmodelle orchestrator ausführer executor einzelsession vorauswahl standard einstellung handling "
            "role models default preselected setting workspace"
        ),
        then="agent-platform models --org <org_id>",
    )
    sub.add_argument("--org", help="the organization (default: the only one)")
    sub.add_argument(
        "--set",
        action="append",
        metavar="NAME=VALUE",
        help="orchestrator_model, executor_model or session_model (a model ID of `agent-platform models`), or"
        " default_handling (todo, session or orchestrator); repeatable, admins only",
    )
