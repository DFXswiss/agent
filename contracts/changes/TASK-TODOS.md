# TASK-TODOS – The to-do list of a task

Additive contract changes (ADR-027 section 3) of the to-do list of a task ([pull-request-records.md](../../docs/platform/pull-request-records.md), "The to-do list of a task", "The Agent API", "Shapes"): the to-dos a session, a person or a review leaves on a task, their state, the to-dos a pull request left, and the hold of an open to-do on the completion of its task.
Everything belongs to the switch `task_todos` of `src/agent_hub/features.json`, off: while it is off the five routes answer `404 not_found` like an unknown path, the four operation types are `unknown_type` like a type the hub does not have, the event kind `task.todo` is refused like a kind the hub does not have, and `task.complete` and the hub's booking of a task are as before.

An older client never names a new route, type, kind or field.
An older hub (its `limits.api` below 10) has none of them: the runner sends no field `task_todo` to it and reads no answer `todo` from it.
New refusals reach only a request that names a new route or type, or a `task.complete` of a task with open to-dos while the switch is on.
They use existing codes (`400 request_invalid`, `403 forbidden`, `404 not_found`, `409 conflict` with the new `detail.reason` values `todo_state` and `todo_exists`, `413 quota_exceeded`; the operation errors `not_found`, `limit_exceeded`, `params_invalid` and `rights_denied`).

## Endpoints (`api/INDEX.json`, owner `TASK-TODOS`)

| Endpoint | Name | Right |
|---|---|---|
| `GET /v1/tasks/{task}/todos` | `task-todos` | task:read |
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos` | `org-pull-todos` | org:member |
| `POST /v1/tasks/{task}/todos` | `task-todo-post` | task:write |
| `POST /v1/tasks/{task}/todos/{todo}/done` | `task-todo-done` | task:write |
| `POST /v1/tasks/{task}/todos/{todo}/drop` | `task-todo-drop` | task:write |

- `api/task-todos.request.json` / `.response.json`: query `after` (a position) → `{todos, next_after, open_todos}`, at most 50 `task_todo` by position.
- `api/org-pull-todos.request.json` / `.response.json`: query `before` (a to-do's ID) → `{todos, next_before}`, at most 50, newest first; members of the organization only, also for a public repository.
- `api/task-todo-post.request.json`: `{todo_id}`, the ID the client sealed the text under (event `task.todo`, `ref` = `todo_id`); `api/task-todo-done.request.json`: `{repo, number, head_sha}`; `api/task-todo-drop.request.json`: `{}`.
  Each answers `{todo, open_todos}`.
- `api/device-operations.request.json` gains `task_todo` (the clear fields of a to-do operation, `{}` for `task.complete`); `api/device-operations.response.json` gains `todo` (the answer of the work, or the refusal of `task.complete` with `reason` `open_todos` and the count).
- `api/device-pr-outcomes-post.response.json`: the waiting reason `todos_open`; `api/device-state.response.json`: `limits.api` 10 names the to-do fields.
- Fixtures: `valid` and `invalid` of every new request and response.

## Operations (`ops/`)

- New types `task.todo_list` (class `read`), `task.todo_add` (`ask`), `task.todo_done` (`write`) and `task.todo_drop` (`write`, refused to every session with `rights_denied`: only a person drops a to-do), each with its `params` and `result` and their fixtures; `ops/objects.json` gains `task_todo` and the params and results.

## Events, audit

- New kind `task.todo` (body `{text}`, 1 to 300 characters; header `task` and `ref` set), switch `task_todos`, not pulled by devices.
- New audit actions `task.todo_add`, `task.todo_done`, `task.todo_drop` (`{todo_id, position, state}`, a done one also `number` and `head_sha`; never the text) and the reads `read.task.todos` and `read.org.pull_todos`, each with fixtures.

## The second review of the list (PR-2322)

- The four task routes are for members of the task's organization in addition to their right (`task:read`, `task:write`): a reader without membership, support under a workgroup release among them, gets `404 not_found` like a task it cannot see.
- `POST /v1/tasks/{task}/todos/{todo}/done` and `task.todo_done` take only a pull request of the task at the head the hub keeps for it: another pull request is `404 not_found` with `detail.reason` `pull` (the operation error `not_found`, reason `pull`), another head `409 conflict` with `detail.reason` `head` (the operation error `params_invalid`, reason `head`).
- A repeated registration whose clear field `task_todo` does not fit its type is `400 params_invalid` with the pointer `/task_todo`; one whose field differs from the first registration's, or that leaves it out, is `409 id_conflict`.
- `audit/operation.accepted.json` gains the optional `task_todo`: the SHA-256 of the clear field of an accepted `task.todo_list`, `task.todo_add` or `task.todo_done`, never the field itself.
  It also gains the optional boolean `task_todo_refused`: whether the work of that operation was refused (the hub does the work before it writes the row); fixtures `valid/task-todo.json`, `invalid/task-todo-not-a-digest.json` and `invalid/task-todo-refused-not-a-boolean.json`.
- A repeated `task.todo_done` with the same field answers what its own operation did: the to-do as it stands now when its work was done, else the refusal the facts give now; one whose work was refused for facts that hold now answers `todo` `{error: params_invalid, reason: first_refused}`: the to-do stays open.
- A repeated `task.todo_add` whose work was refused answers that refusal as the facts give it now (`todo_exists`, `open_todos_limit`, else `first_refused`), never a to-do of its ID as its success.
- Existing codes only; no new route, request field, kind or type.

## The to-dos of an order (PR-2402)

- `api/tasks-create.request.json` gains the optional `todos`: 1 to 20 sealed `task.todo` events of the new task (header `task` the new task, `ref` the to-do's ID, a UUIDv7 named once in the list), the task's first to-dos, stored with the origin `order` in the transaction that creates the task, at positions 1 to n in the order of the list.
- Each such to-do has as `created_by` the author who signed the creation and its events (the person, or the person's agent with its own identity), the author of its text's event, and keeps the ID of that event (`text_event_id`, hub migration `20261224004804_todo_text_event`); the person owns the task.
- `api/tasks-create.response.json` gains `todos`: the event results of those events, after `events`, only when the request named the list.
- `audit/task.create.json` gains the optional `todos`: the number of to-dos the creation stored (1 to 20), never a text.
- A repetition of the creation names the same list with the same event IDs in the same order, the events the creation stored: another list, another event of the same to-do, or none where the first named one, is `409 id_conflict`; a to-do ID that exists already is `409 conflict` with `detail.reason` `todo_exists`, and nothing of the creation stays written.
- A list out of form is `400 request_invalid` with its pointer (`/todos`, `/todos/<i>/header/<field>`); while the switch is on, an event or text whose header `id` is no UUIDv7 is `400 request_invalid` at `/events/<i>/header/id` or `/todos/<i>/header/id`, before any lookup.
- While the switch `task_todos` is off, `todos` is refused like every unknown field of the body (`400 request_invalid` with the pointer of the body), as before this change, and every other answer and statement of the creation is unchanged.
- Fixtures: `tasks-create.request/valid/todos.json`, `invalid/todos-empty.json`, `invalid/todos-not-an-event.json`; `tasks-create.response/valid/todos.json`; `audit/task.create/valid/todos.json`, `invalid/todos-zero.json`.
- Existing codes only; no new route, kind or type.

## A person reopens a to-do (PR-2411)

- New endpoint `POST /v1/tasks/{task}/todos/{todo}/reopen` (`task-todo-reopen`, owner `TASK-TODOS`, right `task:write` and the membership of the task's organization, as done and drop): `api/task-todo-reopen.request.json` `{}` → `api/task-todo-reopen.response.json` `{todo, open_todos}`, with `valid` and `invalid` fixtures of both.
- A done or dropped to-do is open again; an open one is `409 conflict` with `detail.reason` `todo_state`, the task at 200 open to-dos `413 quota_exceeded` `open_todos_limit`, a to-do of another task or none `404 not_found`.
- New audit action `task.todo_reopen` (`{todo_id, position, state}`, the person as actor; never the text), with fixtures.
- It belongs to the switch `task_todos`: while it is off the route answers `404 not_found` like an unknown path.
- An older client never names the route; existing codes only; no new operation type, kind or field of another route.

## The text's event of a to-do of an order (PR-2412)

- `ops/objects.json#/$defs/task_todo` gains the optional `text_event_id`: the ID of the event `task.todo` the creation stored as the text of a to-do of origin `order`, null for every other origin; a column of the to-do's row, which every read and write of a to-do already reads, so no statement is added.
- A hub of this change sends it in every to-do of an answer (`task-todos`, `org-pull-todos`, `task-todo-post`, `task-todo-done`, `task-todo-drop` and the results of the four operation types); an older hub sends none, and a reader then shows no text of a to-do of an order.
- The readers of a to-do of an order (`agent-platform todo list`, the web) take its text only from that event, with the to-do's `ref` and its `created_by` as author; an event that does not open, or no `text_event_id`, is no text, never another event.
- While the switch `task_todos` is off, the routes do not exist, as before.
- Fixtures: `task-todos.response/valid/order.json` names it for a to-do of an order and null for a person's; `invalid/text-event-not-an-id.json`.

## The refusal reasons in the error contract (PR-2626)

- `common.json#/$defs/error` now names the `detail.reason` values the hub already sends on these routes: `repo` and `pull` (`404 not_found`), `head`, `todo_state` and `todo_exists` (`409 conflict`) and `open_todos_limit` (`413 quota_exceeded`).
- No answer of the hub changes.
