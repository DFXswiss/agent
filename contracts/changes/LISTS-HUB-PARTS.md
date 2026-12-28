# LISTS-HUB-PARTS – the parts of a task's lists and of a whiteboard, page by page and with their number

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets the answer of before; a page that existed before gets a number more.

## New
- `GET /v1/tasks/{task}/history?before=&limit=` (`task:read`): the audit rows that changed the task with the values before them, and its sealed events `task.meta` and `task.fields` with the event before them.
- `GET /v1/tasks/{task}/people?before=&limit=` (`task:read`): the people of the task with their roles.
- `GET /v1/tasks/{task}/charges/people?before=&limit=` (`task:read`): the rows of `people` of the task's charges.
- `GET /v1/tasks/{task}/consumption/sessions?before=&limit=` and `GET /v1/tasks/{task}/consumption/workvms?before=&limit=` (`task:read`): the rows of the two breakdowns of the consumption.
- Audit `read.task.history`, `read.task.people`, `read.task.charges.people`, `read.task.consumption.sessions` and `read.task.consumption.workvms`.
- Indexes `audit_task_history` and `event_task_history` (migration `20261227094623_task_history_indexes`).

## Changed
- `api/task-charges.request.json`: optional `people` (1 to 200), at most that many `people`; `api/task-charges.response.json`: `total` and `people_total` on every page.
- `api/task-consumption.request.json`: optional `limit` (1 to 200); `api/task-consumption.response.json`: with it `sessions_total` and `workvms_total`, never `truncated`.
- `api/whiteboard-history.response.json`: `total` on every page.
- `api/whiteboards-list.request.json`: optional `events=true`; `api/whiteboards-list.response.json`: with it `events` in each entry.
- `api/org-audit.response.json`: the row became `$defs/audit_row`, unchanged.

## What a client must know
- Every `total` is counted up to 10001, which means that many or more, and comes from the same snapshot of the database as its page.
- A page of the history, or of the whiteboards with `events=true`, holds at most 1 MiB of stored events beyond its first entry: a page shorter than `limit` is not the last one, only `next_before` null is.
- `limit` alone leaves `people` of the charges whole, because clients of today send `limit` and show every person.
- The history neither lists nor counts a link to a task the caller does not read, so two readers of one task may get different rows and totals.
- A value the audit never recorded is absent from `old`; null is a recorded empty value.

## Compatibility
- An older client works with a newer hub: it sends none of the parameters and ignores the new fields.
- An older hub answers the new routes with `404` and refuses the new parameters with `400 request_invalid`; the web client ships with its hub.

## Fixtures
- Request and response of `task-history`, `task-people`, `task-charges-people`, `task-consumption-sessions` and `task-consumption-workvms`, and the five audit details.
- `task-charges`: `valid/people.json`, `valid/paged-totals.json`; `task-consumption`: `valid/limit.json`, `valid/first-rows.json`; `whiteboards-list`: `valid/events.json` of both; `whiteboard-history.response`: `valid/paged-total.json`; each with its invalid counterparts.
