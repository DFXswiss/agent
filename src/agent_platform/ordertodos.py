"""The to-dos of an order in the agent tool (docs/platform/pull-request-records.md, "How the to-do list is built"; the
hub part is DFXswiss/agent#2402): `task create --todo TEXT` and `task capture --todo TEXT`, repeatable, name the first
to-dos of the new task, which the hub stores with origin `order` in the transaction that creates the task.

- **Checked first.** At most `MAX_TODOS` texts (`invalid_argument` `todos_limit`, with `limit` and `given`) of 1 to
  `TEXT_MAX` characters each (`invalid_argument` `todo_text`, with `position` from 1), before any request.
- **The switch.** Only then, and only when the option is given, the hub is asked whether it has `task_todos` on
  (`todos.enabled`, `features.task_todos` of the signed `GET /v1/config`): while it is not true the command ends as
  `hub_refused` with `reason` `task_todos_off` before anything is written, so no task is created without the to-dos it
  was given. Without the option nothing is asked and the request is the one of before.
- **Sealed texts.** Each text is sealed on this computer as the event `task.todo` of the new task in its workgroup,
  `ref` a new UUIDv7 (the to-do's ID), as `todo add` seals a person's to-do; its author is the signing identity
  (`Account.actor`: the agent where it has its own identity), which the hub stores as the to-do's `created_by`. The
  events go as `todos` of `POST /v1/tasks`, in the order given (positions 1 to n).
- **Repetition.** The events are sealed once per command, into the one body: every send of that body again - the
  signed client's repeat after a lost answer or a refusal for the rate (`agent_platform.hub`), and `task create`'s
  second send without a mode only a default named (`tasks._posted`) - names the same pairs of to-do and text event in
  the same order, as the hub requires of a repetition. A new command with `--id` seals anew; the hub refuses that
  under the known task ID (`id_conflict`), and the task the earlier attempt created is the answer
  (`tasks.existing_task`), with the to-dos its creating transaction stored.
- **The answer.** `todos`: per to-do its `todo_id` and the ID of its text's event (`text_event_id`), in the order sent;
  absent without the option.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.eventio import seal
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log.state import WG

MAX_TODOS = 20
"""To-dos one creation carries at most: the hub's bound (`agent_hub.records.lists.MAX_ORDER_TODOS`, held equal by
`tests/platform/tool/test_order_todos.py`); a task gets more afterwards with `todo add`."""
TEXT_MAX = 300
"""Characters of one to-do's text at most, as `todo add` takes it (`agent_platform.todos.TEXT_MAX`, held equal by the
same test: `tasks` imports this module, and `todos` reaches `tasks` through `pulls`, so `chosen` imports it late)."""
KIND = "task.todo"
"""The kind of the sealed text of a person's to-do (`agent_platform.todos.KIND`, held equal by the same test)."""
LIMIT_REASON = "todos_limit"
TEXT_REASON = "todo_text"
TODO_HELP = (
    f"a first to-do of the task, 1-{TEXT_MAX} characters, sealed on this computer; repeatable, at most {MAX_TODOS},"
    " kept in this order; only while the hub has task_todos on (else refused and nothing is sent)"
)


def checked(texts: Sequence[str] | None) -> list[str]:
    """The texts of `--todo` in their order, checked before any request (module docstring); none without one."""
    given = list(texts or ())
    if len(given) > MAX_TODOS:
        raise PlatformError("invalid_argument", reason=LIMIT_REASON, limit=MAX_TODOS, given=len(given))
    for position, text in enumerate(given, start=1):
        if not 1 <= len(text) <= TEXT_MAX:
            raise PlatformError("invalid_argument", reason=TEXT_REASON, position=position)
    return given


def chosen(account: Account, texts: Sequence[str] | None) -> list[str]:
    """`checked`, then, only when there are texts, the hub's switch, before anything is written."""
    from agent_platform import todos  # noqa: PLC0415 - todos reaches tasks through pulls, and tasks imports this

    given = checked(texts)
    if given and not todos.enabled(account):
        raise PlatformError("hub_refused", reason=todos.SWITCHED_OFF)
    return given


def sealed(account: Account, place: tuple[str, str, str], texts: Sequence[str] | None) -> list[dict[str, object]]:
    """Each text as the event `task.todo` of the task `place` = (org, wg, task) under a new to-do ID, in their order;
    none without texts."""
    org, wg, task = place
    given = list(texts or ())
    return [seal(account, org, (WG, wg), KIND, {"text": text}, wg=wg, task=task, ref=uuid7()) for text in given]


def field(events: Sequence[dict[str, object]]) -> dict[str, object]:
    """`todos` of the body of `POST /v1/tasks`: the sealed events, in their order; nothing without one, so the request
    stays the one of before."""
    return {"todos": list(events)} if events else {}


def answer(events: Sequence[dict[str, object]]) -> dict[str, Any]:
    """`todos` of the command's answer: per event its to-do and its own ID, in the order sent; nothing without one."""
    headers = [event["header"] for event in events]
    found = [{"todo_id": h["ref"], "text_event_id": h["id"]} for h in headers if isinstance(h, dict)]
    return {"todos": found} if found else {}
