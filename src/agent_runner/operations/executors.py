"""Executors of the operation area (`<area>/executors.py:EXECUTORS`, ADR-027 section 4; 05-runner.md sections 6.5 and
12.1; 03-api.md sections 9 and 10).

`task.set_title`: the device writes a device-authored `task.meta` event `{title}` (workgroup scope, the operation's
task, empty `session` and `ref`; 04-crypto.md section 4.3 allows a device author for exactly this) through the
outbox; the result is `{}`. The title was checked by the formal checks (1-120 characters, single line).

`human.question` / `human.approval` (KOR-39, ADR-076 section 3): no session asks a question (ADR-2911), so the pre-check
of the rules area refuses them with `question_needs_reason` and the hub does as well (check H4a). The executor stays for
one an older runner registered before its update: nothing to do, the result is `{}`; a subagent's it fails
`rights_denied`.

`task.complete` (HOT-53): the main session books its own task as done with one sentence of result. Nothing to do on
the device - the sentence travels sealed in `operation.params`, and the hub books the task at the end of the turn when
nothing is open (`agent_hub.tasks.completion.agent_done`: no pull request waits for the merge, nobody is asked); the
result is `{}`. Only a main session may book its task: the hub denies a subagent's request (`rights_denied`, check H4)
and the executor fails one a hub accepted anyway.

`person.request` (ADR-351): refused like a question (ADR-2911 as amended by #3282). The executor stays for one the hub
accepted before: the result is `{task_id}` of the task it captured. The session is pinged for each answer on it and for
its close, and an idle session is woken by the close (`agent_runner.pings.wake`).

`task.capture` (ADR-2778): the hub answered who repairs the entry when it accepted the registration
(`register.task_capture`); the result is that answer, `{target}`, with `existing: true` when the target was open
already, which the pipeline answers as `duplicate`. A subagent may ask as well: the operation asks nobody.

`ci.rerun` (ADR-889): the hub stored the start of the named checks when it accepted the registration
(`ci_rerun.fields`); the result is that start, or the error the hub refused it with. `github.release_rules` (ADR-4767)
answers the release of a rules pull request the same way (`rules_release.fields`).

`pull.note` and `pull.note_list` (ADR-2925): the hub stored the note, or read the notes of the pull request, when it
accepted the registration (`pull_note.fields`). The result is that answer; the list's with the text of each note, which
this device fetches and opens itself (`agent_runner.queries.notes`).

`milestone.list`, `milestone.show`, `milestone.link_pr`, `milestone.link_task` (ADR-1049 section 8): the hub did the
work when it accepted the registration (`register.milestone_fields` wrote its clear fields); the pipeline keeps the
hub's answer in `checked`, and the result is that answer, or the operation fails with its error and reason.

`task.todo_list`, `task.todo_add`, `task.todo_done` (pull-request-records.md, switch `task_todos` of the hub): the same
way (`register.todo_fields`); the list's to-dos come with their words, which this device fetches and opens itself
(`agent_runner.queries.todos`). `task.todo_drop` always fails `rights_denied`: only a person drops a to-do. A
`task.complete` towards a hub of `limits.api` 10 fails with the hub's refusal while a to-do of the task is open (the
second condition of a finished task), naming their count.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.crypto.ids import uuid7
from agent_runner.operations import ci_rerun, pull_note, rules_release
from agent_runner.operations.extensions import OperationContext, OperationFailed
from agent_runner.operations.register import CAPTURE_ANSWER, MILESTONE_ANSWER, TODO_ANSWER
from agent_runner.profiles import check as profile_check
from agent_runner.queries import notes, todos
from agent_runner.queries.rights import ReadRefused
from agent_runner.sync.outbox import event_draft


async def set_title(ctx: OperationContext) -> dict[str, Any]:
    op, env = ctx.operation, ctx.env
    draft = event_draft(
        id=uuid7(),
        org=op.org_id,
        scope="wg",
        scope_id=op.wg_id,
        wg=op.wg_id,
        task=op.task_id,
        kind="task.meta",
        ts=env.at(),
        body={"title": ctx.params["title"]},
    )
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "event", draft)
    return {}


async def ask_person(ctx: OperationContext) -> dict[str, Any]:
    if ctx.session.depth > 0:
        raise OperationFailed("rights_denied", message="Only the main session of a task may turn to a person.")
    return {}


async def book_done(ctx: OperationContext) -> dict[str, Any]:
    if ctx.session.depth > 0:
        raise OperationFailed("rights_denied", message="Only the main session of a task may book it as done.")
    held = (ctx.operation.checked or {}).get(TODO_ANSWER)
    if isinstance(held, dict) and isinstance(held.get("error"), str):
        count = held.get("open_todos")
        raise OperationFailed(
            str(held["error"]),
            message=f"The task has {count if isinstance(count, int) else 'some'} open to-dos: mark each done with"
            ' `task.todo_done`. Do the work an open one names; a session drops none, so write "The to-do'
            ' <ID> does not apply any more." in your last answer and the reason in the next sentence.',
        )
    return {}


async def request_person(ctx: OperationContext) -> dict[str, Any]:
    """`person.request` (ADR-351): the hub captured the task for the person when it accepted the registration; the
    result names it (the task ID this device wrote into the registration)."""
    await ask_person(ctx)
    registration = ctx.operation.registration or {}
    request = registration.get("person_request")
    task_id = request.get("task_id") if isinstance(request, dict) else None
    if not isinstance(task_id, str):
        raise OperationFailed("params_invalid", message="The request names no task.")
    return {"task_id": task_id}


async def capture_answer(ctx: OperationContext) -> dict[str, Any]:
    """`task.capture` (ADR-2778): the entry's target as the hub answered it. The executor decides nothing (E-76)."""
    found = (ctx.operation.checked or {}).get(CAPTURE_ANSWER)
    if not isinstance(found, dict):
        raise OperationFailed("upstream_error", message="The hub sent no answer for this entry.")
    return found


def _note_answer(ctx: OperationContext) -> dict[str, Any]:
    found = (ctx.operation.checked or {}).get(pull_note.ANSWER)
    if not isinstance(found, dict):
        raise OperationFailed("upstream_error", message="The hub sent no answer for this note.")
    return found


async def note_answer(ctx: OperationContext) -> dict[str, Any]:
    """`pull.note` (ADR-2925): the note as the hub stored it. The executor decides nothing (E-76)."""
    return _note_answer(ctx)


async def notes_answer(ctx: OperationContext) -> dict[str, Any]:
    """`pull.note_list` (ADR-2925): the notes the hub answered, each with the text this device fetches and opens
    (`agent_runner.queries.notes`); a hub that does not answer fails the operation, never a note without its text. A
    session whose profile reads only its own task gets the texts of that task's notes alone, as in
    `github.merge.list_reviews`."""
    found, op, session = _note_answer(ctx), ctx.operation, ctx.session
    reach = await profile_check.reach(ctx.context.pool, session.id, session.parent_id)
    own = session.task_id if reach == "task" else None
    try:
        opened = await notes.texts(ctx.context, wg_id=op.wg_id, org_id=op.org_id, notes=found["notes"], task_id=own)
    except ReadRefused as refused:
        raise OperationFailed("hub_unreachable", message=refused.message, retryable=True) from None
    return {**found, "notes": opened}


async def rerun_answer(ctx: OperationContext) -> dict[str, Any]:
    """`ci.rerun` (ADR-889): the start as the hub stored it, or the operation fails with the answer's error. The
    executor decides nothing (E-76)."""
    found = (ctx.operation.checked or {}).get(ci_rerun.ANSWER)
    if not isinstance(found, dict):
        raise OperationFailed("upstream_error", message="The hub sent no answer for this rerun.")
    error = found.get("error")
    if isinstance(error, str):
        raise OperationFailed(error, message=ci_rerun.MESSAGES.get(str(found.get("reason"))))
    return found


async def released_rules(ctx: OperationContext) -> dict[str, Any]:
    """`github.release_rules` (ADR-4767): the release as the hub stored it, or the operation fails with the answer's
    error. The executor decides nothing (E-76)."""
    found = (ctx.operation.checked or {}).get(rules_release.ANSWER)
    if not isinstance(found, dict):
        raise OperationFailed("upstream_error", message="The hub sent no answer for this release.")
    error = found.get("error")
    if isinstance(error, str):
        raise OperationFailed(error, message=rules_release.MESSAGES.get(str(found.get("reason"))))
    return found


MILESTONE_MESSAGES = {
    "pr_not_linked": "The task has no link of this pull request: a session registers the pull requests it creates, a"
    " person links another one with `agent-platform pr link <owner>/<name>#<n> --task <task_id>`.",
    "milestone_ended": "The milestone is reached or cancelled and takes no change of its scope.",
    "other_workgroup": "A milestone of a workgroup takes only the pull requests and tasks of its workgroup.",
}
"""The sentence of a refused milestone work by its reason (ADR-1049 section 8)."""


async def milestone_answer(ctx: OperationContext) -> dict[str, Any]:
    """`milestone.list`, `milestone.show`, `milestone.link_pr`, `milestone.link_task` (ADR-1049 section 8): the hub did
    the work when it accepted the registration; the result is its answer as it came, or the operation fails with the
    answer's error. The executor decides nothing (E-76)."""
    found = (ctx.operation.checked or {}).get(MILESTONE_ANSWER)
    if not isinstance(found, dict):
        raise OperationFailed("upstream_error", message="The hub sent no answer for this milestone operation.")
    error = found.get("error")
    if isinstance(error, str):
        reason = found.get("reason")
        raise OperationFailed(error, message=MILESTONE_MESSAGES.get(str(reason)) if reason is not None else None)
    return found


TODO_MESSAGES = {
    "pull": "The hub knows the pull request neither as one of this task nor as a merged one of the repository the"
    " to-do came from: a to-do is done by a pull request of its own task, or by a merged one of another task there.",
    "head": "The head is not the pull request's head the hub knows: name its current head, or ask again once the hub"
    " has read the push.",
    "first_refused": "The hub refused this operation's work when it was first registered, and the facts it was refused"
    " for have changed since: its work was not done; repeat the original work with a new operation.",
    "todo_state": "The to-do is not open: it is done or dropped already.",
    "repo": "The repository is no listed and coordinated core repository of the organization: a to-do is done only by"
    " a pull request of one.",
    "open_todos_limit": "The task has 200 open to-dos, the most it keeps.",
}
"""The sentence of a refused to-do work by its reason (pull-request-records.md)."""


async def todo_answer(ctx: OperationContext) -> dict[str, Any]:
    """`task.todo_add`, `task.todo_done` (pull-request-records.md): the hub did the work when it accepted the
    registration; the result is its answer as it came, or the operation fails with the answer's error. The executor
    decides nothing (E-76)."""
    found = (ctx.operation.checked or {}).get(TODO_ANSWER)
    if not isinstance(found, dict):
        raise OperationFailed("upstream_error", message="The hub sent no answer for this to-do operation.")
    error = found.get("error")
    if isinstance(error, str):
        reason = found.get("reason")
        raise OperationFailed(error, message=TODO_MESSAGES.get(str(reason)) if reason is not None else None)
    return found


async def todos_answer(ctx: OperationContext) -> dict[str, Any]:
    """`task.todo_list` (pull-request-records.md): the page the hub answered, each to-do with its words
    (`agent_runner.queries.todos`); a hub that does not answer fails the operation, never a to-do without its text. A
    session whose profile reads only its own task gets the words that stand in that task alone, as in
    `notes_answer`."""
    found, op, session = await todo_answer(ctx), ctx.operation, ctx.session
    reach = await profile_check.reach(ctx.context.pool, session.id, session.parent_id)
    try:
        return await todos.answer(
            ctx.context, wg_id=op.wg_id, org_id=op.org_id, task_id=op.task_id, own=reach == "task", found=found
        )
    except ReadRefused as refused:
        raise OperationFailed("hub_unreachable", message=refused.message, retryable=True) from None


async def drop_todo(ctx: OperationContext) -> dict[str, Any]:
    """`task.todo_drop`: only a person drops a to-do; the hub denies a session's request, and should a hub accept one
    anyway (00 section 3 B2: the hub is not trusted), the executor fails it `rights_denied`."""
    raise OperationFailed(
        "rights_denied",
        message="A session drops no to-do: do the work it names and mark it done with `task.todo_done`; when it does"
        ' not apply any more, write "The to-do <ID> does not apply any more." in your last answer and the reason in'
        " the next sentence.",
    )


EXECUTORS: dict[str, Callable[..., Any]] = {
    "task.set_title": set_title,
    "human.question": ask_person,
    "human.approval": ask_person,
    "task.complete": book_done,
    "person.request": request_person,
    "milestone.list": milestone_answer,
    "milestone.show": milestone_answer,
    "milestone.link_pr": milestone_answer,
    "milestone.link_task": milestone_answer,
    "task.todo_list": todos_answer,
    "task.todo_add": todo_answer,
    "task.todo_done": todo_answer,
    "task.todo_drop": drop_todo,
    "task.capture": capture_answer,
    "ci.rerun": rerun_answer,
    "github.release_rules": released_rules,
    "pull.note": note_answer,
    "pull.note_list": notes_answer,
}
