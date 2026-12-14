# MY-TASKS – "My tasks": the tasks the caller created or is assigned to, filtered and counted by the hub

An additive contract change (ADR-027 section 3) for the task dashboard (ADR-108): the task list and its counters take
one more filter.

- `api/workgroup-tasks.request.json`, `api/orgs-tasks-counts.request.json` and `api/me-tasks-counts.request.json`:
  the optional query `mine` (`0` or `1`, the form of the attention list's `mine`; anything else is
  `400 request_invalid` with the pointer `/mine`).
  `mine=1` keeps – and counts – only the tasks the caller created or
  is assigned to: the task's `owner_id` or its `assignee_id` is the caller or an agent account of the caller.
  It
  combines with every other filter, and the counters keep their facets (per status without the status, per urgency
  without the urgency, per overview and situation without both).
- **Who the caller is:** the authenticated principal of the request; for an agent its user.
  The query names no person,
  so nobody selects another person's tasks with it, and the rights of the routes are unchanged (`wg:read`,
  `org:member`, `user`): `mine=1` only narrows what the caller reads anyway.
- The answers are unchanged.
- `events/objects.json` `view_filters.mine`: the same key and type; a view that keeps it means these tasks now (the
  description only).
  Both clients send it to the hub as `mine=1` when they apply the view, so a view saved before this
  change keeps working and lists its person's assigned tasks as well.

An older hub ignores no unknown query of these routes: it answers `400 request_invalid`, and the clients then show the
list's error.
The hub is released before the clients (ADR-758: one branch, the hub first).

`mine` is one of the simple filters, which ADR-906 keeps beside the query language (its section 6): it combines with
`query`, `tz`, `group` and `people` of the same routes (the figures per person count under it).
The query language has
no equivalent: `reporter = currentUser() OR assignee = currentUser()` compares with the caller alone and knows no
agent account of the caller.
A quick filter "my tasks" is this parameter; it is no second mechanism beside the routes.
