# PR-STALE-BY-PERSON – the open pull requests older than 24 hours per responsible person

Owner order for the page `/o/:org/pulls`: the figure "Older than 24 h" (`counts.stale`, contracts/changes/PR-AGE-RESPONSIBLE.md) showed 400 of 620 open pull requests, and the owner wants to see who is responsible for them.

Additive contract change (ADR-027 section 3) behind the feature switch `pulls_stale_by_person` (`src/agent_hub/features.json`, ADR-906 section 11).
While the switch is off the hub answers exactly as before.

## The rule of the responsible person

The hub has one expression for it, `agent_hub.contexts.store.responsible_sql`: the person set for the link by hand (`hub.pr_link.assignee_id`), else the responsible person of the link's task as the task dashboard counts it (`agent_hub.tasks.people.PERSON_SQL`: the task's `assignee_id`, else its `owner_id`, an ID of `hub.agent` read as that agent's user).
`hub.pr_link.task_id` is a foreign key and `hub.task.owner_id` is not null, so every link has a person.
A link of a closed task is open while its pull request is (the open filter does not look at the task) and counts for that task's person.
A person who left the organization keeps their links, as the task dashboard keeps their tasks (`people` of `GET /v1/orgs/{org}/tasks/counts`); the clients name them as they name such a person elsewhere.
There is therefore no entry without a person and no reason code.

## API

- `GET /v1/workgroups/{wg}/pr-links` (`api/workgroup-pr-links.response.json`, `objects.json#/$defs/pr_link_row`):
  - every row of the list adds `person_id`, the link's responsible person by the rule above, optional in the row (the single and the device reads do not carry it);
  - the first page of a workgroup's open list (`state=open`, no `task`, no `cursor`) adds `stale_people` `[{person_id, count}]` next to `counts`: per person the number of open links older than 24 hours, the most first, then by `person_id`.
  - `stale_people` is counted from the very rows `counts` is counted from, with the same line (`STALE_AFTER`) and the same clock, so its numbers add up to `counts.stale` exactly.
  - The rows of the open list that are `stale` and carry a person are exactly the links that `stale_people` counts for that person.
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` (`api/workgroup-pr-link-assignee-put.response.json`): the answer adds `person_id`, the link's responsible person after the change.
- `GET /v1/config`: `features.pulls_stale_by_person` (`api/config.response.json`).
- Fixtures: `workgroup-pr-links.response/valid/stale-people.json`, `invalid/stale-people-zero.json`, `invalid/stale-people-without-person.json`, `invalid/person-not-uuid.json`; `workgroup-pr-link-assignee-put.response/valid/person.json`, `invalid/person-null.json`.

## Hub

- One query: the person is a column of the reads the list makes anyway (the page's rows and, for the first page of the open list, every open link), one lookup of the task's primary key and of an agent's per row; no new index and no migration.
- `tests/platform/hub/contexts/test_pr_stale_people_timing.py` (marked `timing`) holds every single read of the first open page to 100 ms with 620 open links, 400 of them older than 24 hours, over 1000 tasks and beside 6000 ended links, with the switch on and off.

## Clients

- The web client (`/o/:org/pulls`, `ui/screens/pulls/StalePeople.tsx`) shows, directly below the figures, the table "Older than 24 h by responsible person" in the hub's order; each person leads to the full list filtered to their pull requests older than 24 hours (`?age=stale&person=<user>`).
- A row with `person_id` shows that person and the filter "Responsible" takes it (`core/pulls/person.ts`), so the table, the rows and the filter agree; a row without it keeps the client's rule of PR-AGE-RESPONSIBLE.
- `agent-platform pr list --by-person --wg|--org` prints `stale_people` with the names of the member directory from one read of one row per workgroup; without `stale_people` the workgroup's `people` is null.

## Rollout

An older hub, or one with the switch off, sends neither field: the page shows no table and the rows keep the client's rule.
