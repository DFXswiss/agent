# Hub answers the lists of ten still need

**Working paper: this file must not be in any web pull request.**
It stays on the branch `lists-ten-entries-web-b` until its parts are in the hub's own documents.
No other file of the branch names it.

The web shows and loads at most ten entries of a list beside other content, with one link to its list page (06-web.md §12.3c C3).
The number in that link and every page come from the hub alone.
This file names the answers the web client is built against and the hub does not give yet.
The hub pull request that brings a part writes it into `spec/03-api.md` and `contracts/api/`.

## Rules for every part

- `limit` is an integer from 1 to 200, default 50, and `before` is the opaque `next_before` of the page before it.
- `next_before` is null on the last page.
- `total` is the number of entries of the whole list, the same on every page, counted up to 10001, which means that many or more.
- The right is that of the existing route, and every read of one page stays within 100 ms.
- A refused, unknown or foreign object answers `404 not_found` alike.

## 1. The history of a task

- Route: `GET /v1/tasks/{task}/history?before&limit`
- Right: task:read
- Answer: `{entries: [entry], next_before, total}`, newest first by time; at the same time an event stands before an audit row, then the higher number first.
- Entry of an audit row: `{id, at, source: "audit", row, old}`.
  `id` is `a<seq>`, and `row` is the audit row as `GET /v1/orgs/{org}/audit` answers it.
  Only `task.create`, `task.fields`, `task.close`, `task.link` and `task.unlink` are entries.
  A `task.fields` row that changes none of `status`, `status_id`, `urgency`, `assignee_id` and `topic_id` is none.
- `old` holds, for each of these five fields `row.detail` changes, the value before this row.
  A field whose earlier value the audit never recorded, or recorded more than 2000 rows back, is absent from `old`; null is a recorded empty value.
  A `status_id` a row only repeats (`status_kept`) is no change and is not in `old`.
  `status` and `status_id` are both in `old` when the row changes one of them.
  `old` of `task.close` holds `status`, the status before it; `old` of the other actions is empty.
- Entry of a sealed event: `{id, at, source: "event", event, previous}`.
  `id` is `e<scope_seq>`, `at` is `received_at`, and `event` is the stored event `{scope_seq, received_at, event}` of the kinds `task.meta` and `task.fields` of this task.
  `previous` is the stored event of the same kind and task before it, null for the first one.
  The hub cannot open either: the client compares the two and names the fields that changed.
- A page may end before `limit` entries (1 MiB of events); only `next_before` null ends the list.
- One entry may change several fields, and an event may change none; `total` counts entries, and the client shows one row per entry.

## 2. The charges of a task

- Route: `GET /v1/tasks/{task}/charges?before&limit&people` (exists; `people` is new)
- New: `total`, the number of sessions with charges, on every page.
- New: `people_total`, the number of all people, on every page.
- New with `people=<n>` (1 to 200): `people` holds at most that many rows, the first of the order of the route below; `limit` alone leaves it whole.
  The web sends `people=10`.
- New route: `GET /v1/tasks/{task}/charges/people?before&limit`
- Right: task:read
- Answer: `{people: [person], next_before, total}`, the rows of today's `people` by `total_micro_usd` descending, then `user_id`; the row without a person (`user_id` null) is last.

## 3. The consumption of a task

- Route: `GET /v1/tasks/{task}/consumption?limit` (exists; `limit` is new)
- With `limit`: `sessions` and `workvms` hold at most that many rows each, newest first, and `truncated` is absent.
- New with `limit`: `sessions_total` and `workvms_total`, counted up to 10001.
  The web reads `total.sessions` and `total.workvms`, which already are the numbers of all rows.
- New route: `GET /v1/tasks/{task}/consumption/sessions?before&limit`
- Answer: `{sessions: [row], next_before, total}`, the rows of `sessions` by `created_at`, then the session's ID, both descending.
- New route: `GET /v1/tasks/{task}/consumption/workvms?before&limit`
- Answer: `{workvms: [row], next_before, total}`, the rows of `workvms` by `last_at`, then the work VM's ID, both descending.
- Right of all three: task:read
- The test runs and Macs of a task are sealed events the hub cannot count, so the web builds their list itself and its link names no number.

## 4. The history of a whiteboard entry

- Route: `GET /v1/whiteboards/{entry}/history?before&limit` (exists)
- New: `total`, the number of events of the entry, on every page.

## 5. The events of the shown whiteboard rows

- Route: `GET /v1/whiteboards?org&wg&task&level&before&limit&events=true` (exists; `events` is new)
- New with `events=true`: each row of `entries` carries `events`, the stored events `{scope_seq, received_at, event}` that say what the entry is now.
  These are its creating `whiteboard.entry`, its newest `whiteboard.edit` and its `whiteboard.delete`, ascending, one to three of them.
- With `events=true` the hub ends a page earlier when its events reach 1 MiB, and the web asks for at most 50 rows; `next_before` then names the next one.
- The board then needs no read of the scope's events: at most ten rows and their events for the ten entries it shows.

## 6. The people of a task

- New route: `GET /v1/tasks/{task}/people?before&limit`
- Right: task:read
- Answer: `{people: [{user_id, roles}], next_before, total}`, each person once.
- `roles` holds one to three of `owner` (created the task: `owner_id`), `person` (`assignee_id`) and `starter` (`triggered_by` of at least one session of the task).
- Order: the owner, then the person, then the starters by `user_id`.
- The web answers this today from the sessions it holds, at most 100 of a task, so it misses starters of a larger task.

## 7. One milestone

- Route: `GET /v1/orgs/{org}/milestones/{milestone}?limit` (exists; `limit` is new, 1 to 50)
- Right of all four routes: the right of today's route; every row and every number is of what this reader may see.
- Without `limit` the answer stays as it is today, for the agent tool.
- With `limit`: `prs`, `tasks` and `items` hold at most that many rows each, the first of today's orders.
  Pull requests not merged come first (closed, missing, open), then merged, each by `added_at`, then ID.
  Tasks are by `added_at`, then ID; items by `position`, then ID.
- With `limit`: `missing.prs` and `missing.items` hold at most that many IDs each, the first of today's orders.
- New with `limit`: `missing_items`, the item rows of `missing.items` in the same order.
  A missing pull request needs no row of its own: the not merged ones come first, so it is among `prs`.
- New with `limit`: `total: {prs, tasks, items, missing_prs, missing_items}`, the numbers of all of these rows, before the cut.
- With `limit`: `item_texts` holds the texts of `items` and of `missing_items`, no others.
- `milestone` with its `figures`, `hidden` and `profiles` stay as they are.
- New route: `GET /v1/orgs/{org}/milestones/{milestone}/prs?missing&limit&cursor`
- Answer: `{prs: [row], next_cursor, total}`, the rows and the order of `prs` above.
- New route: `GET /v1/orgs/{org}/milestones/{milestone}/tasks?limit&cursor`
- Answer: `{tasks: [row], next_cursor, total}`
- New route: `GET /v1/orgs/{org}/milestones/{milestone}/items?missing&limit&cursor`
- Answer: `{items: [row], next_cursor, total, item_texts}`, the texts of the items of this page.
- `missing=true` keeps only the pull requests not merged, or the items not done; `total` counts only these.
- `limit` is 1 to 50 and 50 by default; `cursor` is the opaque `next_cursor` of the page before, as in the list of the milestones, and null ends the list.
- A pull request can change its place between two pages (it is merged); the web drops a row it already holds.
- The web reads every page of `prs` once when a person adds a pull request: only the browser can compare repository and number, which are sealed.
