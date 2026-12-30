"""The words of a task's to-dos for `task.todo_list` (docs/platform/pull-request-records.md, "The to-do list of a
task").

The hub answers the clear facts of the to-dos and, in `review_texts`, the verdicts that hold the words of its review
to-dos; the words stay sealed. This device fetches each event once (`GET /v1/device/pull?cursor=<workgroup>:0
&kinds=<kind>&ref=<ref>&limit=`, a key probe at the hub, page by page to the newest one), verifies it like a pulled one
(`refetch.verified`) and opens it with the workgroup key; which event holds the words, and what a to-do without readable
ones shows, is `agent_runner.queries.todo_words`.

A session reads its own workgroup only, and with a profile that reads only its own task (`own`) that task only: the
words of another one are `unreadable`, and their event is not fetched. A hub that cannot be reached, or answers out of
contract, refuses the read `unavailable`: a missing text never stands for a failed request.

A page ends before its to-dos exceed `PAGE_BYTES`, but holds at least one; `next_after` is then the position of its
last to-do, so the next page goes on there and no to-do is lost.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agent_runner.inbox.pull import TARGET, parse_page
from agent_runner.orgs.book import book_for
from agent_runner.queries import common, projection, refetch, todo_words
from agent_runner.queries.device_api import HUB_INVALID, HUB_UNAVAILABLE
from agent_runner.reconcile.wire import ResponseInvalid
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

EVENTS = 20
"""The events of one `ref` a page of the read asks for; a to-do has one."""
PAGE_BYTES = 60_000
"""The most a page of to-dos with their words holds, so a session's program shows it whole."""


async def _events(context: Any, org_id: str, place: todo_words.Place) -> list[projection.Stored]:
    """The verified events at `place`, ascending."""
    sync = runtime(context)
    if sync is None:
        raise HUB_UNAVAILABLE
    query = f"&kinds={place.kind}&ref={place.ref}&limit={EVENTS}"
    items: list[Any] = []
    after, more = 0, True
    try:
        while more:
            answer = await sync.client.request("GET", f"{TARGET}?cursor={place.wg_id}:{after}{query}")
            found_items, more = parse_page(answer)
            reached = max((item.scope_seq for item in found_items), default=after)
            if more and reached <= after:
                raise ResponseInvalid("more")
            items += found_items
            after = reached
    except (HubRefusal, HubTransportError, ResponseInvalid) as failed:
        context.log.write(f"runner.queries todo_failed ref={place.ref} error={type(failed).__name__}\n")
        context.log.flush()
        raise (HUB_INVALID if isinstance(failed, ResponseInvalid) else HUB_UNAVAILABLE) from None
    book = book_for(context)
    found = [
        refetch.verified(book, item, org_id=org_id, scope_id=place.wg_id, task_id=place.task_id, kinds=(place.kind,))
        for item in items
    ]
    return [event for event in found if event is not None and event.ref == place.ref]


Opened = list[tuple[projection.Stored, Mapping[str, Any] | None]]


def _shown(todo: Mapping[str, Any], place: todo_words.Place, events: Opened) -> dict[str, str]:
    """The words of the newest event that holds them; `locked` when that one does not open."""
    state = todo_words.shown(todo_words.NONE)
    for event, body in events:
        if not todo_words.may_hold(todo, event_id=event.event_id, author=event.author_id):
            continue
        if body is None:
            state = todo_words.shown(todo_words.LOCKED)
        else:
            state = todo_words.words(todo, ref=place.ref, body=body) or state
    return state


def page(todos: Sequence[dict[str, Any]], following: int | None) -> tuple[list[dict[str, Any]], int | None]:
    """The to-dos that fit one page and the `next_after` of the answer (module docstring)."""
    size = 0
    for count, todo in enumerate(todos):
        size += projection.json_size(todo)
        if count and size > PAGE_BYTES:
            return list(todos[:count]), int(todos[count - 1]["position"])
    return list(todos), following


async def answer(
    context: Any, *, wg_id: str, org_id: str, task_id: str, own: bool, found: Mapping[str, Any]
) -> dict[str, Any]:
    """The hub's answer of `task.todo_list` with the words of each to-do and without `review_texts`."""
    todos, named = found["todos"], found.get("review_texts")
    places = [todo_words.place(todo, wg_id=wg_id, task_id=task_id, review_texts=named) for todo in todos]
    readable = {
        place
        for place in places
        if place is not None and place.wg_id == wg_id and (not own or place.task_id == task_id)
    }
    events = {place: await _events(context, org_id, place) for place in sorted(readable, key=lambda one: one.ref)}
    opened: dict[todo_words.Place, Opened] = {}
    async with common.store(context) as (conn, key):
        for place, kept in events.items():
            opened[place] = [(event, await projection.open_body(conn, key, event)) for event in kept]
    shown = []
    for todo, named_place in zip(todos, places, strict=True):
        if named_place is None:
            text = todo_words.shown(todo_words.NONE)
        elif named_place not in readable:
            text = todo_words.shown(todo_words.UNREADABLE)
        else:
            text = _shown(todo, named_place, opened[named_place])
        shown.append({**todo, **text})
    listed, following = page(shown, found["next_after"])
    return {"todos": listed, "next_after": following, "open_todos": found["open_todos"]}
