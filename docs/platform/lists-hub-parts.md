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

`develop` has this part since #2835, so the hub needs nothing more for it.

- Route: `GET /v1/orgs/{org}/milestones/{milestone}?limit` (1 to 50): the first rows of `prs`, `tasks`, `items` and of `missing`, with `missing_items` and `totals: {prs, tasks, items, missing_prs, missing_items}`.
- Routes: `GET …/{milestone}/prs`, `…/tasks` and `…/items` with `limit` (1 to 50, 20 by default) and `cursor`; each answers its rows, `total` and `next_cursor`, the items also `item_texts`.
- The list of only the missing pull requests reads the pages of `prs` up to the first merged one, which come last in the hub's order.
- The list of only the open items is `missing_items` of one read with `limit=50`: a milestone has at most 50 items.
- The web reads every page of `prs` once when a person adds a pull request: only the browser can compare repository and number, which are sealed.
