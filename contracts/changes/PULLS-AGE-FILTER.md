# PULLS-AGE-FILTER – the age filter at the top of the one page "Pull Requests"

The owner's order of 2026-12-22, verbatim: "das entspricht nicht meiner vorstellung von schöner ux. oben beim filter soll man nach person filtern können (kann man jetzt schon) und dort soll man auch auswählen können "> 24h" und dann bekommt man in diagramm und co nur pr angezeigt die älter sind als 24h. zusätzlich als option bitte auch noch "> 3d" und ">7d"".
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 11.

Additive contract change (ADR-027 section 3) behind the feature switch `pulls_age_filter` (`src/agent_hub/features.json`, ADR-906 section 11).
While the switch is off the hub answers exactly as before and the web client shows the page as before.

## API

- The query `age` takes `24h`, `3d` or `7d` and keeps only the pull requests GitHub opened before the hub's time of the request minus 24 hours, 3 days or 7 days.
- A pull request opened exactly at that bound is not older and stays out.
- It is a parameter of `GET /v1/orgs/{org}/pulls/open-counts`, `GET /v1/orgs/{org}/pulls/open-list` and `GET /v1/orgs/{org}/pulls/open-history` (their request schemas), alone or together with `person`.
- It is a parameter of `GET /v1/workgroups/{wg}/pr-links` with `state=open` or `state=obligation` and without `task` (`api/workgroup-pr-links.request.json`), like `person`; it holds for the rows, `next_cursor`, every figure of `counts`, `stale_people` and `open_people`.
- With `task`, or with no state or another one, `age` is `400 request_invalid`, like an unknown query.
- A malformed value is `400 request_invalid` at `/age`.
- `open-history` with `age` names it (`age`) and the first slot whose snapshot holds the figures by age (`age_since`, null while none does), and each complete point counts the pull requests that were open and older than the age at that slot (`api/pulls-open-history.response.json`).
- A complete snapshot written before the figures by age existed is the point state `absent` with `open` null: a gap, never a zero and never an estimate.
- While the switch is off `age` is no parameter of these routes: the pipeline refuses it like any unknown query (`400 request_invalid`), before the route runs (`query_features`).
- `GET /v1/orgs/{org}/pulls/open-all`, the list of every open pull request (contracts/changes/PULLS-EVERY-OPEN.md), already takes `age` with its own values `day`, `week` and `month`.
- While the switch is on, its `age` takes the page's values `24h`, `3d` and `7d` instead, for the rows, the total and every page (`api/pulls-open-all.request.json`).
- Then `day`, `week` and `month` are `400 request_invalid` at `/age`, so the list knows one age filter only.
- While the switch is off, it takes `day`, `week` and `month` exactly as before, and `24h`, `3d` and `7d` are `400 request_invalid` at `/age`.
- `GET /v1/config`: `features.pulls_age_filter` (`api/config.response.json`).

## Hub

- One definition of age for the whole page: the time since GitHub opened the pull request, `hub.core_pull.created_at` of the central synchronizer (`agent_hub.pulls.age`).
- A sealed link of a workgroup names no pull request in the clear; its age is the one of the pull request its involvement rows name in the clear through `hub.core_pull_task` (written under the involvement row's own ID, ADR-1137 section 6), else the time of the link itself, the closest time the hub holds.
  Since PULLS-LINK-STATES.md the job `contexts.link_states` stores that time and the age class, and the filter compares the stored class, never the time of the request.
- The counts and the lists read the stored `created_at` of the rows they read already; no statement is added.
- The migration `20261222132551_core_pull_open_history_age` adds `older_24h`, `older_3d` and `older_7d` to `hub.core_pull_open_snapshot` and `hub.core_pull_open_person`, null in a snapshot written before it.
- The job `pulls.open_history` counts them from the very rows it reads for each complete snapshot, whatever the switch, so the chart has figures once the switch is on.
- `src/agent_hub/contexts/watch.py`, a protected path of auto-merge, is not changed.
- The list of every open pull request reads the bound of either set in its one statement (`agent_hub.pulls.every.HOURS`) with the same definition of age; the route chooses the set by the switch.
- Since #4386 the age class of a pull request and every figure by age are stored by a job, and no request compares a time ([PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md)).
- Its timing with each age alone and with a person stood in `docs/platform/hub-call-inventory/V-PR2829.md` (until #2829 entry M68; since 2026-12-30 its calls are in `M-PR4525.md`, its text in git): at most 21.3 ms per request, 0 over 100 ms.
- Tests: `tests/platform/hub/pulls/routes/test_age_filter.py`, `tests/platform/hub/contexts/test_pr_age_filter.py`, `tests/platform/hub/pulls/routes/test_pulls_open_all.py`, the timing in `tests/platform/hub/pulls/routes/test_pulls_open_all_timing.py`.

## Clients

- The web client reads the switch from `GET /v1/config` and shows and sends the age only while `pulls_one_page` is on as well (`pullsAgeFilterActive`); with the one page off, the former pages send no `age`.
- On, the filter "Age" (All, > 24h, > 3d, > 7d) stands beside "Responsible person" at the top of `/o/:org/pulls` (`web/src/ui/screens/open-pulls/age.tsx`); the choice stands in the address as `age`, and the former `age=stale` reads as `24h`.
- Without an age in the address the one page starts with `24h`; "All" stands in the address as `age=all`, for which the client sends no `age` (ADR-1516 section 9, amendment of 2026-12-26).
- The hub never gets `all`, and the page of one repository has no default.
- Every read of the page sends it: the chart, the repositories, the figures, the numbers per person, the list of every open pull request with its totals, the workgroup's list and the merged pull requests, and the page of one repository.
- The list of every open pull request then shows no age control of its own (`oage` of the address is ignored), so the page has one age filter.
- The figure "Older than 24 h", the column of the old pull requests per person and the list's own filter "Age" leave the page.
- Off, nothing of this is sent or shown.
