# PR-AGE-RESPONSIBLE – the age and the responsible person of a linked pull request

Owner order of 2026-12-14 for the page `/o/:org/pulls`: "hier will ich filtern können nach PR die älter sind als 24h
(weil es die nicht geben sollte) und ich will zu jedem PR eine verantwortliche Person, genauso wie es zu jedem Task eine
verantwortliche person gibt".
The order also asks that the counters at the top count every open pull request of the workgroup, not only the page
the browser loaded.

Additive contract change (ADR-027 section 3); the web client comes with the hub.

## API

- `GET /v1/workgroups/{wg}/pr-links` (`api/workgroup-pr-links.response.json`, `objects.json#/$defs/pr_link_row`):
  every row of the list adds `assignee_id` and `stale`, both optional in the row (the single and the device reads do
  not carry them).
  - `assignee_id`: the responsible person a member set for the link by hand, or null; null means the responsible person
    of its task.
  - `stale`: whether the link is still open (no outcome and no kept watch state `merged` or `closed`, as the open list)
    and older than 24 hours by the hub's clock (`created_at`, the time the link was made: for a pull request a session
    opened, the time it was opened); an ended pull request is never flagged.
    The hub decides the age, so the client's filter, sort and counter draw no line of their own (rule E-58).
- The first page of a workgroup's open list (`state=open`, no `task`, no `cursor`) adds `counts` over the open links,
  not only the page's (since PR-LINK-SAME.md the counted link of each pull request, below): `open`, `conflict` (kept watch state `conflict`), `untold` (past the bound of
  ADR-608), `waiting` (auto-merge waiting, ADR-695) and `stale`.
  They follow the rules of the rows, computed as aggregates over the open links (`agent_hub.contexts.store.open_counts`,
  ADR-1191 section 6), so a figure and the rows it leads to agree.
  Since PR-LINK-SAME.md the rows and the figures take only the counted link of each pull request, one per pull request
  linked under several key epochs.
- New `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` `{assignee_id}` (`api/workgroup-pr-link-assignee-put.*`;
  right `task:write` in the workgroup, the right a task's person is changed with): stores the person - an active user
  member of the organization, as for a task (`agent_hub.tasks.fields.check_assignee`; anything else is
  `400 request_invalid` at `/assignee_id`) - or null; answers `{assignee_id}`.
  An unknown link is `404 not_found`; the same value again changes nothing.
- New audit action `pr.assignee` `{epoch, assignee_id}` (`audit/pr.assignee.json`, group `pr`), target the link's tag.

## Data

- Migration `20261214115742_pr_link_assignee`: `hub.pr_link.assignee_id uuid NULL`, the same concept and form as
  `hub.task.assignee_id` (an ID without a foreign key, so a member who leaves removes no row, KONZEPT E-66; the value
  before a change stays in `row_history`).

## The rule of the responsible person

The rule of PR-LIST-OPEN ("Who is responsible for a pull request") stays, with the link's own person first: the person
set for the link by hand (`assignee_id` of the row), else the responsible person of the link's task - its
`assignee_id`, else who opened it (the signed author of its first user-written `task.meta`, KOR-04).
The web client applies it to every row (`core/pulls/person.ts`, which reuses the tasks' `attributionOf`), with the
task row it reads for the task's title anyway.

## Rollout

An older hub sends neither the two row fields nor `counts`: the web client then shows no age flag, takes the task's
person, and shows the figures as '–' (the client counts nothing itself).
The new route answers `404` on an older hub.
