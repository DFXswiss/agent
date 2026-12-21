# PULLS-ONE-PAGE – one complete page "Pull Requests" and the list of one responsible person

The owner's order of 2026-12-21, verbatim: "das ist alles vollständig komplett falsch, das muss eine website sein die alles vollständig gesamthaft übersichtlich darstellt, niemals diese krüpppellösung".
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 9.

Additive contract change (ADR-027 section 3) behind the feature switch `pulls_one_page` (`src/agent_hub/features.json`, ADR-906 section 11).
While the switch is off the hub answers exactly as before and the web client shows its pages as before.

## API

- `GET /v1/workgroups/{wg}/pr-links` (`api/workgroup-pr-links.request.json`) takes the query `person`, a user ID.
- It keeps only the links whose responsible person is that user, by the one rule of PR-STALE-BY-PERSON (`agent_hub.contexts.store.responsible_sql`).
- The filter holds for the rows and `next_cursor` of every list (a workgroup's, `state=open`, `state=obligation`, a task's).
- On the first page of a workgroup's open list it also holds for every figure of `counts` (`open`, `conflict`, `untold`, `waiting`, `stale`) and for `stale_people`, which then names that person alone or nobody.
- A malformed value is `400 request_invalid` at `/person`.
- While the switch is off `person` is no parameter of the route: the pipeline refuses it like any unknown query (`400 request_invalid`), before the route runs (`query_features`).
- `GET /v1/config`: `features.pulls_one_page` (`api/config.response.json`).
- Fixtures: `workgroup-pr-links.request/valid/person.json`, `invalid/person-not-uuid.json`.

## Hub

- The person is a condition per row of the links the other conditions found (`person_filter`): for the open list the open links of one workgroup from the partial index `pr_link_open`, then one lookup of the task's primary key and of an agent's per row, the lookups the column `person_id` makes already.
- The aggregate of `conflict` and `waiting` (`_OPEN_COUNTS`) takes the same condition inside its subquery of the open links, and `untold` (`watch.untold_count`) the same rule over the link and its task the statement joins already.
- No new index and no migration.
- `tests/platform/hub/contexts/test_pr_person_filter.py` checks the rows, the cursor, every figure and `stale_people` of each person against the whole list, a person without links, a task's list and the list of every link, a malformed value and the switch off.
- `tests/platform/hub/contexts/test_pr_person_filter_timing.py` (marked `timing`) holds every single request and every statement of the filtered list to 100 ms on the volume of PR-STALE-BY-PERSON; its figures are in `docs/platform/hub-call-inventory.md` at V36.

## Clients

- The web client reads the switch from `GET /v1/config` (`featureOn(config, 'pulls_one_page')`).
- On, `/o/:org/pulls` is the one page of every view of the pull requests (`web/src/ui/screens/open-pulls/OnePullsPage.tsx`, `docs/platform/spec/06-web.md` section 5.6).
- The page's one filter "Responsible person" sends `person` with the workgroup's list, so the tiles, "By responsible person" and the list show that person's figures and rows as the hub counts them; the list of one person is a list of its own in the store (`listKey`).
- The workgroup pages and their sub-pages lead to the one page with their query and a fragment to the section.
- Off, nothing of this is sent or shown.
