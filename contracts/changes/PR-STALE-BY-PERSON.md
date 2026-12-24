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
  - the first page of a workgroup's open list (`state=open`, no `task`, no `cursor`) adds `stale_people` `[{person_id, count}]` next to `counts`: per person the number of open links older than 24 hours, the most first, then by `person_id` (since PR-LINK-SAME.md the counted link of each pull request only).
  - That first page is one statement: its rows, `counts` and `stale_people` are read at one moment, so the numbers add up to `counts.stale` exactly and a row's `person_id` agrees with them also while other requests change links.
  - A later page is read at its own, later moment: a link changed in between may show another person or age there than the first page counted.
  - `counts.stale` and `stale_people` come from one statement and always agree with each other.
  - A row's `stale` flag is derived with the kept watch state, which is read separately, so a watch state written between the two reads can make a single row differ from `stale_people` for that answer, as on `develop`.
- `POST /v1/workgroups/{wg}/pr-links` (`api/workgroup-pr-links-post.response.json`): the `link` of the answer adds `person_id`, so a client shows a new link with the hub's person at once.
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` (`api/workgroup-pr-link-assignee-put.response.json`): the answer adds `person_id`, the link's responsible person after the change.
- `GET /v1/config`: `features.pulls_stale_by_person` (`api/config.response.json`).
- The schema refuses `stale_people` without `counts` (a top-level `anyOf`, the contracts' form of a dependency).
- Fixtures: `workgroup-pr-links.response/valid/stale-people.json`, `invalid/stale-people-zero.json`, `invalid/stale-people-without-person.json`, `invalid/stale-people-without-counts.json`, `invalid/person-not-uuid.json`; `workgroup-pr-links-post.response/valid/person.json`, `invalid/person-null.json`; `workgroup-pr-link-assignee-put.response/valid/person.json`, `invalid/person-null.json`.

## Hub

- The person is a column of the reads the list makes anyway, one lookup of the task's primary key and of an agent's per row; no new index and no migration.
- The first page of a workgroup's open list reads every open link (since PR-LINK-SAME.md every counted one) in that one statement and takes the page from its first rows.
- `tests/platform/hub/contexts/test_pr_stale_people_timing.py` (marked `timing`) holds every single request to 100 ms with 620 open links, 400 of them older than 24 hours, over 1000 tasks and beside 6000 ended links, with the switch on and off: the first open page, a change of a link's person and a new link.

## Clients

- While the hub sends `stale_people` with at least one person, the web client (`/o/:org/pulls`, `ui/screens/pulls/StalePeople.tsx`) shows directly below the figures "By responsible person", closed until asked for (`?people=1` opens it).
- Opened, it shows the first ten persons in the hub's order with their numbers, each leading to the full list filtered to their pull requests older than 24 hours (`?age=stale&person=<user>`), and "Show all {n}" when there are more.
- "Show all {n}" leads to the sub-page `/o/:org/pulls/people` (`/o/:org/w/:wg/pulls/people`, `ui/screens/pulls/PullsPeopleScreen.tsx`) with every person of `stale_people` as the hub sent them, a search over the names and the orders "Most first" and "By name".
- A row with `person_id` shows that person and the filter "Responsible" takes it (`core/pulls/person.ts`), so the table, the rows and the filter agree; a row without it keeps the client's rule of PR-AGE-RESPONSIBLE.
- While the switch is on, a row shows the hub's person as of the read of its list; a change of the person of its task shows there only when the list is read again (a change of the link's own person on the page takes the answer's `person_id` at once).
- While the hub has the switch on every row has a person, so the filter "Responsible" offers no "nobody".
- `agent-platform pr list --by-person --wg|--org` prints `stale_people` with the names of the member directory from one read of one row per workgroup; without `stale_people` the workgroup's `people` is null.
- It reads no link and no state, so `--task`, `--all`, `--obligations`, `--fresh`, `--no-status` and `--wait` are refused with it (`invalid_argument`, `by_person`).

## Rollout

An older hub, or one with the switch off, sends none of the fields: the page shows no table, the sub-page says that the breakdown is not available (never that no person has an old pull request) and the rows keep the client's rule.
