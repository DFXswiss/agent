"""Watchers, mentions and notification preferences in the agent tool (ADR-906 section 9; work package WM-16a):
`task watch`, `task unwatch`, `task watchers`, `task mention` and `notifications settings`.

Each is a command of work management (`agent_platform.work.command`): the hub is asked once whether the feature is
on, and a hub that has it off ends the command with `work_management_off` before any request to a route of the
feature.

- `task watch` / `task unwatch` (`PUT` / `DELETE /v1/tasks/{task}/watch`): the user watches a task or stops; the hub
  keeps the ended watch. A watcher is told of the task's changes.
- `task watchers` (`GET /v1/tasks/{task}/watchers`): the watchers who read the task, newest first, page by page
  (`--limit`, `--before` with the `next_before` of the page before) with the hub's `total`; `--add USER` instead adds
  another person as a watcher (`POST /v1/tasks/{task}/watchers`, the right to write the task).
- `task mention` (`POST /v1/tasks/{task}/mentions`): names to the hub whom a text of the task mentions, because the
  hub cannot read the sealed text. `--event` names a text the user wrote already (the `event_id` that `whiteboard add`
  answers); `--text` sends the text as a prompt to the task first (`agent_platform.tasks.send_prompt`) and names its
  mentions. In the text a mention is written `@[<name>](user:<user_id>)`, the form both clients read. The hub
  answers who was `mentioned` and who was `skipped` because they do not read the task.
- `notifications settings` (`GET /v1/me`, `PUT /v1/me/settings`): the user's preference per notification kind of
  work management, and with `--set KEY=on|off` (repeatable) a change of the named keys; the other settings are sent
  back as they are stored.

Every answer of the task commands carries the task's link `url` (`agent_platform.weblinks.of_task`), read before any
write.

The refusals of the hub keep their code; three get a reason whose next step says what to do: the bound of a task's
watchers (`watcher_limit`), a person who does not read the task (`watcher_not_reader`), and an event that is not a
text of the task written by the user (`mention_event`).
"""

from __future__ import annotations

from typing import Any, TypeGuard
from urllib.parse import urlencode

from agent_platform import refusals, weblinks, work
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.customfields import invalid
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.tasks import send_prompt
from agent_runner.crypto.ids import is_uuid7

WATCHER_FIELDS = ("user_id", "since", "source")
SOURCES = ("manual", "creator", "assignee", "mention", "rule")
"""Why a person watches (`watch_source` of `contracts/common.json`)."""
FIELD = "work_notifications"
SWITCH = {"on": True, "off": False}
USERS_MAX = 20
"""The most people one `task mention` names (the bound of the hub's request)."""


def _pointers(error: PlatformError) -> list[Any]:
    found = error.detail.get("pointers")
    return found if isinstance(found, list) else []


def _refused(error: PlatformError, pointer: str, reason: str) -> PlatformError:
    """The hub's `request_invalid` at `pointer` as an invalid argument with `reason`; any other refusal as it came."""
    if error.fields.get("hub_error") == "request_invalid" and pointer in _pointers(error):
        return invalid(reason)
    return error


def _limit(error: PlatformError) -> PlatformError:
    """The bound of a task's watchers (`quota_exceeded`, scope `task`) with its reason; any other refusal as it
    came."""
    quota = error.detail.get("quota")
    if error.fields.get("hub_error") == "quota_exceeded" and isinstance(quota, dict) and quota.get("scope") == "task":
        return PlatformError("hub_refused", hub_error="quota_exceeded", status=413, reason="watcher_limit")
    return error


def watch(account: Account, task: str, watching: bool) -> dict[str, Any]:
    """`task watch` / `task unwatch` (module docstring)."""
    target = f"/v1/tasks/{segment(uuid_argument(task))}/watch"
    link = weblinks.of_task(account, task)
    try:
        answer = account.call("PUT", target, {}) if watching else account.call("DELETE", target)
    except PlatformError as error:
        raise _limit(error) from None
    if answer.get("task_id") != task or answer.get("watching") is not watching:
        raise unverified("response_invalid")
    return {"task_id": task, **link, "watching": watching}


def watchers(account: Account, task: str, *, limit: int | None = None, before: str | None = None) -> dict[str, Any]:
    """`task watchers`: one page of the task's watchers as the hub lists them, with its `total` and the cursor of the
    next page."""
    query = urlencode({name: value for name, value in (("limit", limit), ("before", before)) if value is not None})
    path = f"/v1/tasks/{segment(uuid_argument(task))}/watchers"
    answer = account.call("GET", f"{path}?{query}" if query else path)
    listed, total, following = answer.get("watchers"), answer.get("total"), answer.get("next_before")
    if not isinstance(listed, list) or not all(isinstance(row, dict) for row in listed):
        raise unverified("response_invalid")
    rows = [{key: row.get(key) for key in WATCHER_FIELDS} for row in listed]
    if (
        not isinstance(total, int)
        or isinstance(total, bool)
        or not all(_watcher(row) for row in rows)
        or not (following is None or isinstance(following, str))
    ):
        raise unverified("response_invalid")
    return {
        "task_id": task,
        **weblinks.of_task(account, task),
        "watchers": rows,
        "total": total,
        "next_before": following,
    }


def _watcher(row: dict[str, Any]) -> bool:
    """A watcher of the hub's list in its form: a user ID, a time and a source of the contract."""
    user, since, source = (row[key] for key in WATCHER_FIELDS)
    return isinstance(user, str) and is_uuid7(user) and isinstance(since, str) and source in SOURCES


def add_watcher(account: Account, task: str, user: str) -> dict[str, Any]:
    """`task watchers --add`: another person watches the task."""
    target = f"/v1/tasks/{segment(uuid_argument(task))}/watchers"
    person = uuid_argument(user)
    link = weblinks.of_task(account, task)
    try:
        answer = account.call("POST", target, {"user_id": person})
    except PlatformError as error:
        raise _refused(_limit(error), "/user_id", "watcher_not_reader") from None
    if (answer.get("task_id"), answer.get("user_id"), answer.get("watching")) != (task, user, True):
        raise unverified("response_invalid")
    return {"task_id": task, **link, "user_id": user, "watching": True}


def mention(
    account: Account, task: str, users: list[str], *, event: str | None = None, text: str | None = None
) -> dict[str, Any]:
    """`task mention`: the mentions of the text `event` the user wrote, or of `text`, sent as a prompt first (exactly
    one of the two)."""
    named = list(dict.fromkeys(uuid_argument(user) for user in users))
    if (event is None) == (text is None) or not 0 < len(named) <= USERS_MAX:
        raise invalid("mention_arguments")
    uuid_argument(task)
    given = uuid_argument(str(event)) if event is not None else None
    link = weblinks.of_task(account, task)  # before the prompt is sent: a refused read sends nothing
    sent = send_prompt(account, task, text)[0] if text is not None else str(given)
    try:
        answer = account.call("POST", f"/v1/tasks/{segment(task)}/mentions", {"event_id": sent, "user_ids": named})
    except PlatformError as error:
        refusal = _refused(error, "/event_id", "mention_event")
        if text is not None:  # the text stands: `--event` mentions the people in it without sending it again
            refusal.fields["event_id"] = sent
        raise refusal from None
    mentioned, skipped = answer.get("mentioned"), answer.get("skipped")
    if (
        not isinstance(mentioned, list)
        or not isinstance(skipped, list)
        or not all(isinstance(person, str) for person in [*mentioned, *skipped])
        or sorted([*mentioned, *skipped]) != sorted(named)
    ):
        raise unverified("response_invalid")
    for person in skipped:  # somebody without access to the task's workgroup is not told
        name = refusals.refuse if mentioned or text is not None else refusals.not_done
        name("mention", invalid("mention_not_reader"), task_id=task, user_id=person)
    return {"task_id": task, **link, "event_id": sent, "mentioned": mentioned, "skipped": skipped}


def _switches(found: object) -> TypeGuard[dict[str, bool]]:
    """Preferences in their form: an object of booleans."""
    return isinstance(found, dict) and all(isinstance(value, bool) for value in found.values())


def _stored(account: Account) -> tuple[dict[str, Any], dict[str, bool]]:
    """The user's settings and the notification preferences among them (`work_management_off` when the hub answers
    none: it has the feature off; `response_invalid` for preferences of another form)."""
    found = account.me().get("settings")
    settings = dict(found) if isinstance(found, dict) else {}
    if FIELD not in settings:
        raise work.switched_off()
    preferences = settings[FIELD]
    if not _switches(preferences):
        raise unverified("response_invalid")
    return settings, dict(preferences)


def preferences(account: Account, changes: list[str] | None = None) -> dict[str, Any]:
    """`notifications settings`: the preference per kind, after setting `changes` (`KEY=on|off`)."""
    settings, known = _stored(account)
    if not changes:
        return {FIELD: known}
    wanted: dict[str, bool] = {}
    for change in changes:
        key, _, value = change.partition("=")
        if key not in known or value not in SWITCH:
            raise invalid("preference_unknown")
        wanted[key] = SWITCH[value]
    body = {name: settings.get(name) for name in ("model_access", "model_id", "locale")}
    answer = account.call("PUT", "/v1/me/settings", {**body, FIELD: wanted})
    stored = answer.get(FIELD)
    if not _switches(stored) or any(stored.get(key) is not value for key, value in wanted.items()):
        raise unverified("response_invalid")
    return {FIELD: stored}


# --- commands ---


def _watch(watching: bool) -> work.Work:
    def run(account: Account, args: Any, context: Context) -> dict[str, Any]:
        return watch(account, args.task, watching)

    return run


def _watchers(account: Account, args: Any, context: Context) -> dict[str, Any]:
    if args.add is not None:
        return add_watcher(account, args.task, args.add)
    return watchers(account, args.task, limit=args.limit, before=args.before)


def _mention(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return mention(account, args.task, args.user, event=args.event, text=args.text)


def _preferences(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return preferences(account, args.set)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    for action, watching, text, words in (
        ("watch", True, "watch a task: you are told of its changes", "beobachten folgen benachrichtigen watch follow"),
        ("unwatch", False, "stop watching a task", "nicht mehr beobachten entfolgen unwatch unfollow stop watching"),
    ):
        sub = tree.command(
            group,
            action,
            work.command(_watch(watching)),
            text,
            writes=True,
            example=f"agent-platform task {action} --task <task_id>",
            words=words,
            then="agent-platform task watchers --task <task_id>",
        )
        sub.add_argument("--task", required=True)
    sub = tree.command(
        group,
        "watchers",
        work.command(_watchers),
        "the watchers of a task, or with --add another person as a watcher",
        writes=True,
        example="agent-platform task watchers --task <task_id> --add <user_id>",
        words="beobachter wer beobachtet hinzufügen watchers who watches add follower",
        then="agent-platform task watch --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--limit", type=int, help="rows of the page (1 to 200, default 50)")
    sub.add_argument("--before", help="the next_before of the page before")
    sub.add_argument("--add", metavar="USER", help="this person watches the task from now on (writes)")
    sub = tree.command(
        group,
        "mention",
        work.command(_mention),
        "tell the hub whom a text of a task mentions: they watch the task and are notified",
        writes=True,
        example=(
            'agent-platform task mention --task <task_id> --user <user_id> --text "@[Ada](user:<user_id>) please look"'
        ),
        words="erwähnen erwähnung ansprechen at mention ping notify person",
        then="agent-platform task watchers --task <task_id>",
    )
    sub.add_argument("--task", required=True)
    sub.add_argument("--user", required=True, action="append", help="a mentioned person's ID; repeatable, at most 20")
    sub.add_argument("--event", help="a text of the task you wrote: the event_id of a prompt or whiteboard entry")
    sub.add_argument("--text", help="send this text as a prompt to the task and name its mentions")
    group = tree.group("notifications", "the user's notifications")
    sub = tree.command(
        group,
        "settings",
        work.command(_preferences),
        "your preference per notification kind of work management; --set KEY=on|off changes one",
        writes=True,
        example="agent-platform notifications settings [--set status=off]",
        words="benachrichtigungen einstellungen abschalten stumm preferences mute notification settings kinds",
        then="agent-platform notifications list",
    )
    sub.add_argument("--set", action="append", metavar="KEY=on|off", help="repeatable")
