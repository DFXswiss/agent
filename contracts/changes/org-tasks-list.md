# The tasks of an organization in one list

An additive contract change: one read of the tasks of every workgroup of an organization the caller reads, so that a client no longer reads a page of each workgroup and merges them.

- `api/INDEX.json`: `GET /v1/orgs/{org}/tasks` (`orgs-tasks`, right `org:member`, read resource `org.tasks`), owner `org-tasks-list`.
- `api/orgs-tasks.request.json`: the filters of `GET /v1/workgroups/{wg}/tasks` with the same names and values (`state`, `status`, `urgency`, `assignee`, `topic`, `overview`, `situation`, `work_state`, `done_today`, `mine`, and `query` and `tz` while the feature `work_management` is on), `limit` (1 to 200, default 50) and `before`.
  `wg` (repeated, 1 to 100) narrows the list to these workgroups, each readable by the caller (else `404 not_found`).
  There is no `order`: the list is by the latest activity, then the task ID, both descending, and a `query` with an order is refused (`400 request_invalid` `/query/order`).
- `api/orgs-tasks.response.json`: `tasks`, `next_before` and, while `work_management` is on, `readers`, in the form of the list of one workgroup.
  Required `total`: the tasks the filters leave in all listed workgroups, not only on the page or after it, counted in the same statement as the rows.
  Each page is a read of its own: a task with new activity since the page before stands at the start of the list, so the later pages do not hold it, and `total` may change.
  It is bounded: the hub counts at most 10001 tasks, so 10001 means more than 10000 (`maximum` 10001).
- `audit/read.org.tasks.json` and `enums/audit-actions.json`: the read action of the route.

Rows and total hold only tasks of workgroups the caller reads.
No existing route changes.
The hub image contains the web build, so the route and the web client that reads it ship in one release: the web part merges after this one and needs no fallback.
