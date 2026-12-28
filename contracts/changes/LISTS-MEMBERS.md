# The figures of the members a page shows

Additive change of two reads, so that the members page asks for the figures of exactly the rows it shows and counts nothing itself.

- `api/org-access.request.json`: optional `members`, the user IDs of at most 50 members separated by commas, and optional `detail` with the one value `false`.
  `members` answers the current user members among these IDs, in the order of their IDs, with `totals` and `counting` as on a first page and `next_after` null.
  Any other ID is left out of the answer, also one of an account elsewhere.
  It is refused together with `after` or `limit` (`400 request_invalid` `/members`).
  With `detail=false` a page holds at most 50 members, also without `limit`, and a larger `limit` is `400 request_invalid`: only a list asks for figures alone, and it shows 50 rows.
- `api/org-access.response.json`: `sessions_unlisted`, `passkeys` and `agents` of a member are absent in an answer to `detail=false`, all three together; every other answer names them as before.
  `counts` and `inactive` are always there and hold the same figures with and without the items.
- `api/orgs-tasks-counts.request.json`: optional `members` in the same form, only with `people=1` and, as `people`, only while the feature `work_management` is on.
  Together with `assignee`, `topic`, `mine`, `query` or `group` it is refused (`400 request_invalid` `/members`): with one of these the hub reads every task instead of the counts it keeps.
- `api/objects.json` `task_count_people`: with `members` one entry for each person it names, `open` 0 for one without an open task in the counted workgroups, and `complete` true.
  Therefore `open` has the minimum 0; without `members` every entry still has at least one open task.

An older client works with a newer hub: without the new parameters both routes answer as before.
A hub of before this change refuses `members` and `detail` with `400 request_invalid`, so the hub is released before a client that sends them.
