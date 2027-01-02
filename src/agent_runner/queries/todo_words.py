"""Where the words of a to-do stand and what a reader shows of them (docs/platform/pull-request-records.md, "The to-do
list of a task"). The runner (`agent_runner.queries.todos`, `task.todo_list`) and the agent tool
(`agent_platform.todos`, `todo list`) read with the same rules; this module opens nothing.

The hub keeps no words. They stand in one sealed event of a workgroup, which `place` names by its kind and `ref`:

| Origin | Event | Words |
|---|---|---|
| `person` | `task.todo`, `ref` the to-do | `text` |
| `order` | the `task.todo` the hub names (`text_event_id`), by the to-do's `created_by` | `text` |
| `session` | the `operation.params` of its `task.todo_add`, `ref` the to-do | `params.text` |
| `review` | the `operation.params` of the `review.verdict` the hub names (`review_texts`) | the finding's |

The words of a review to-do are the `text` its finding names in the verdict's `record`; a verdict whose finding names
none has them in its `summary`, which is shown whole (`review_summary`).

`shown` never answers null: `text` holds the words, or a sentence that says why there are none, by `text_state`:
`available`, `review_summary`, `locked` (the reader does not hold the key, or the event does not open), `unreadable`
(the event belongs to a workgroup or task the reader does not read) and `none` (there is no event with the words).

`page` makes the page a reader shows. The summary of a review record stands there once, at the record's first to-do of
the page; each further to-do of the record names that one's position (`SUMMARY_AT`), so a page reads by itself and never
repeats a text. The whole answer is at most `PAGE_BYTES`: a page ends before the to-do that would pass it, and
`next_after` is then the position of its last to-do, so the next page goes on there and no to-do is lost.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

PERSON_KIND = "task.todo"
SESSION_KIND = "operation.params"
ADD_TYPE = "task.todo_add"
VERDICT_TYPE = "review.verdict"
ORDER, REVIEW, SESSION = "order", "review", "session"
NAMED_BY = ("text_event_id", "created_by")
"""The fields of a to-do of an order that name the event of its words and that event's author."""
AVAILABLE, SUMMARY, LOCKED, UNREADABLE, NONE = "available", "review_summary", "locked", "unreadable", "none"
SENTENCES: Mapping[str, str] = {
    LOCKED: "The text of this to-do is sealed with a key this reader does not hold, or it does not open.",
    UNREADABLE: "The text of this to-do stands in a workgroup or task this reader does not read.",
    NONE: "No text of this to-do could be found: the platform names no readable event with its words.",
}
"""The `text` of a to-do whose words the reader cannot show, by `text_state`."""
SUMMARY_AT = "The summary of this review stands once on this page, at the to-do of position {position}."
"""The `text` of a further to-do of a review record whose summary the page already shows."""
PAGE_BYTES = 32 * 1024
"""The most bytes one answer of the list has as a program may see it (`seen_bytes`). One agent program takes a tool
answer of about 25,000 tokens into the conversation and puts a longer one into a file its session may not read; a list
is mostly IDs and times, of about two characters per token, so pages of 49 and 58 KB were out of a session's reach (task
01a2c234, 2027-01-02). The second program cuts an answer at 10,000 tokens, which it counts as four bytes each. One to-do
always fits: its text has at most 4,000 characters, of at most 7 bytes each as seen."""


@dataclass(frozen=True)
class Place:
    """The event that holds the words: its kind, its `ref`, and the workgroup and task it belongs to."""

    kind: str
    ref: str
    wg_id: str
    task_id: str


def shown(state: str, text: str | None = None) -> dict[str, str]:
    """`{text, text_state}` of a to-do (module docstring)."""
    return {"text": SENTENCES[state] if text is None else text, "text_state": state}


def place(todo: Mapping[str, Any], *, wg_id: str, task_id: str, review_texts: object) -> Place | None:
    """Where the words of a to-do of the task stand; None when the hub names no verdict for its record."""
    origin, todo_id = todo.get("origin"), str(todo.get("id"))
    if origin != REVIEW:
        return Place(SESSION_KIND if origin == SESSION else PERSON_KIND, todo_id, wg_id, task_id)
    named = review_texts.get(str(todo.get("record_id"))) if isinstance(review_texts, Mapping) else None
    if not isinstance(named, Mapping):
        return None
    found = [named.get(name) for name in ("operation_id", "wg_id", "task_id")]
    if not all(isinstance(value, str) for value in found):
        return None
    return Place(SESSION_KIND, str(found[0]), str(found[1]), str(found[2]))


def may_hold(todo: Mapping[str, Any], *, event_id: object, author: object) -> bool:
    """Whether the event may hold the to-do's words: for a to-do of an order only the one the hub names, by the author
    who signed the task's creation."""
    if todo.get("origin") != ORDER:
        return True
    named = (event_id, author)
    return all(isinstance(value, str) for value in named) and named == tuple(todo.get(name) for name in NAMED_BY)


def words(todo: Mapping[str, Any], *, ref: str, body: object) -> dict[str, str] | None:
    """`{text, text_state}` from the opened body of a verified event of the to-do's `Place` with this `ref`; None when
    the body does not hold its words."""
    if not isinstance(body, Mapping):
        return None
    origin = todo.get("origin")
    if origin not in (SESSION, REVIEW):
        return _available(body.get("text"))
    params = body.get("params")
    kind = ADD_TYPE if origin == SESSION else VERDICT_TYPE
    if body.get("operation_id") != ref or body.get("type") != kind or not isinstance(params, Mapping):
        return None
    return _available(params.get("text")) if origin == SESSION else _finding(todo, params)


def _available(text: object) -> dict[str, str] | None:
    return shown(AVAILABLE, text) if isinstance(text, str) and text else None


def _finding(todo: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, str] | None:
    """The words of the to-do's finding in the verdict's parameters, else the verdict's summary; None for a verdict of
    another pull request number."""
    pull, position = todo.get("pull"), todo.get("finding_position")
    if isinstance(pull, Mapping) and params.get("number") != pull.get("number"):
        return None
    record = params.get("record")
    findings = record.get("findings") if isinstance(record, Mapping) else None
    if isinstance(findings, list) and isinstance(position, int) and 1 <= position <= len(findings):
        finding = findings[position - 1]
        own = _available(finding.get("text")) if isinstance(finding, Mapping) else None
        if own is not None:
            return own
    summary = params.get("summary")
    return shown(SUMMARY, summary) if isinstance(summary, str) and summary else None


def seen_bytes(value: object) -> int:
    """The bytes of `value` as a program may see it: JSON text with its spaces, as the agent tool prints it, inside a
    JSON text, which escapes it once more. The compact answer of `task.todo_list` is shorter."""
    text = json.dumps(value, ensure_ascii=False)
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8", "surrogatepass"))


_ID = "0" * 36
FRAME = seen_bytes(
    {"operation_id": _ID, "status": "succeeded", "ok": True, "task_id": _ID}
    | {"result": {"todos": [], "next_after": 2**31 - 1, "open_todos": 200}}
)
"""The bytes around the to-dos of a page, at most, whether the operation or the agent tool answers it."""


def page(todos: Sequence[dict[str, Any]], following: int | None) -> tuple[list[dict[str, Any]], int | None]:
    """The to-dos of one page, from `todos` with their words by position, and the answer's `next_after` (module
    docstring); `following` is the hub's, for when they all fit."""
    listed: list[dict[str, Any]] = []
    summaries: dict[object, object] = {}
    used = FRAME
    for todo in todos:
        one, record = todo, todo.get("record_id")
        if todo.get("text_state") == SUMMARY and record in summaries:
            one = {**todo, "text": SUMMARY_AT.format(position=summaries[record])}
        elif todo.get("text_state") == SUMMARY:
            summaries[record] = todo.get("position")
        used += seen_bytes(one)  # its two outer quotes stand for the comma and the space behind it
        if listed and used > PAGE_BYTES:
            return listed, int(listed[-1]["position"])
        listed.append(one)
    return listed, following
