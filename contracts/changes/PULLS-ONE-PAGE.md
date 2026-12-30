# PULLS-ONE-PAGE – one complete page "Pull Requests" and the list of one responsible person

The owner's order of 2026-12-21, verbatim: "das ist alles vollständig komplett falsch, das muss eine website sein die alles vollständig gesamthaft übersichtlich darstellt, niemals diese krüpppellösung".
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 9.

Additive contract change (ADR-027 section 3) behind the feature switch `pulls_one_page` (`src/agent_hub/features.json`, ADR-906 section 11).
While the switch is off the hub answers exactly as before and the web client shows its pages as before.

## API

- `GET /v1/workgroups/{wg}/pr-links` (`api/workgroup-pr-links.request.json`) takes the query `person`, a user ID.
- It keeps only the links whose responsible person is that user, by the one rule of PR-STALE-BY-PERSON (`agent_hub.contexts.store.responsible_sql`).
- It is a parameter of the two lists the one page reads, the workgroup's open list (`state=open`) and its list of open obligations (`state=obligation`), and holds for their rows and `next_cursor`.
- With `task`, or with no state or another one, `person` is `400 request_invalid`, like an unknown query, so every list that takes it is measured (ADR-1191 section 6).
- On the first page of a workgroup's open list it also holds for every figure of `counts` (`open`, `conflict`, `untold`, `waiting`, `stale`) and for `stale_people`, which then names that person alone or nobody.
- A malformed value is `400 request_invalid` at `/person`.
- The first page of a workgroup's open list with `stale_people` adds `open_people` `[{person_id, count}]` (`api/workgroup-pr-links.response.json`): per responsible person the number of open links, the most first, then by `person_id`, counted from the same rows as `counts`, so the numbers add up to `counts.open`; with `person` it names that person alone or nobody.
  Since PR-LINK-SAME.md it counts the counted link of each pull request only.
- The schema refuses `open_people` without `stale_people` and `counts` (fixtures `valid/open-people.json`, `invalid/open-people-without-stale-people.json`).
- While the switch is off `person` is no parameter of the route: the pipeline refuses it like any unknown query (`400 request_invalid`), before the route runs (`query_features`).
- `GET /v1/config`: `features.pulls_one_page` (`api/config.response.json`).
- Fixtures: `workgroup-pr-links.request/valid/person.json`, `invalid/person-not-uuid.json`.

## Hub

Since PULLS-LINK-STATES.md the person of each link and every figure per person are stored rows; the points below on how a request found and counted them describe the hub before it.

- The person is a condition per row of the links the other conditions found (`person_filter`): for the open list the open links of one workgroup from the partial index `pr_link_open`, then one lookup of the task's primary key and of an agent's per row, the lookups the column `person_id` makes already.
- The aggregate of `conflict` and `waiting` (`_open_counts`) takes the same condition inside its subquery of the open links, and `untold` (`untold_count_of` in `agent_hub.contexts.store`) the statement `watch._UNTOLD_COUNT`, unchanged, with the same rule over the link and its task that statement joins already.
- `untold_count_of` takes `watch._UNTOLD_COUNT` with the counted-link condition (PR-LINK-SAME.md), with or without `person`.
- PR-LINK-SAME.md removes `watch.untold_count`, which then had no caller, and with it changes `src/agent_hub/contexts/watch.py`, a protected path of auto-merge.
- `open_people` is counted in the hub from the rows the first page reads anyway (`open_people` of `agent_hub.contexts.store`), so it adds no statement.
- No new index and no migration.
- `tests/platform/hub/contexts/test_pr_person_filter.py` checks the rows, the cursor, every figure and `stale_people` of each person against the whole list, a person without links, the list of open obligations, the refusal with a task's list and with the list of every link, a malformed value and the switch off.
- `tests/platform/hub/contexts/test_pr_person_filter_timing.py` (marked `timing`) holds every single request and every statement to 100 ms: the filtered open list on the volume of PR-STALE-BY-PERSON, and every page of the filtered list of open obligations on the volume of `test_merge_obligations_timing.py`; its figures are in `docs/platform/hub-call-inventory.md` at V36.

## Clients

- The web client reads the switch from `GET /v1/config` (`featureOn(config, 'pulls_one_page')`).
- On, `/o/:org/pulls` is the one page of every view of the pull requests (`web/src/ui/screens/open-pulls/OnePullsPage.tsx`, `docs/platform/spec/06-web.md` section 5.6).
- The page's one filter "Responsible person" stands at the very top, directly above the chart (ADR-1516 section 9), and sends `person` with the workgroup's lists, so the figures and the lists show that person's figures and rows as the hub counts them; the list of one person is a list of its own in the store (`personListKey`).
- Without a person in the address the page starts with the reader's own pull requests, and with everyone's when the address leads to the numbers per person (`#people`) or names "No task" (`otask=none`); "All" stands in the address as `person=all`, for which the client sends no `person` (ADR-1516 section 9, amendment of 2026-12-26).
- Directly below the chart each person's open and old pull requests stand from `open_people` and `stale_people` of one row of the whole open list (`loadFigures`, `figuresKey`); they are shown and loaded only while no person is chosen (ADR-1516 section 9).
- The workgroup pages and their sub-pages lead to the one page with their query and a fragment to the section; a sub-page names each filter its query does not carry as `all`.
- Amended 2026-12-26 by [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 12: with the pull request of this area each list of the page has at most ten entries, and the workgroup's sub-pages become its list pages again; only the workgroup's landing page then leads to the one page.
- Amended 2026-12-29 by section 15 of the same decision record: the page shows the hub's figures alone, each leading to its list page, and no list of pull requests.
- Off, nothing of this is sent or shown.
