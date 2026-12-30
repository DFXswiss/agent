# PULLS-EVERY-OPEN – every open pull request of the overview repositories on the one page "Pull Requests"

The owner's order of 2026-12-22, verbatim: "die aller oberste prio muss sein eine vollständig profesionelle übersicht über alle offenen pr zu bekommen, das ist das was mit abstand am dringendsten ist".
The decision is recorded in [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 10.

Additive contract change (ADR-027 section 3) behind the feature switch `pulls_one_page` (`src/agent_hub/features.json`, ADR-906 section 11), the switch of PULLS-ONE-PAGE.
While the switch is off the route does not exist and the web client shows its pages as before.

## Added

- Contract: `api/pulls-open-all.request.json`, `api/pulls-open-all.response.json`
  - Added: `GET /v1/orgs/{org}/pulls/open-all` (read resource `org.pull_open_all`): `{total, uncounted, pulls:[{id, repo, number, title, author, draft, base, release, created_at, updated_at, changed_at, state, blockers, task, task_hidden, person_id, next}], more, next}`.
  - One page of at most 50 of the open pull requests `open-counts` counts, the feature or the release ones (`kind`), with the hub's filters `repo`, `state`, `person` (a user ID or `none`) and `age`, the order `sort` and keyset paging by `after` (03-api.md section 4.20).
  - `total` counts the whole list with the same filters in the same statement as the page.
    Since [PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md) it is a stored figure or null, and state, blockers and next actor are stored.
  - While the feature `pulls_age_filter` is on, `age` takes the page's values `24h`, `3d` and `7d` instead of `day`, `week` and `month` (contracts/changes/PULLS-AGE-FILTER.md, ADR-1516 section 11).
- Contract: `api/INDEX.json`
  - Added: the endpoint above, owner `ADR-1516`.
- Contract: `audit/read.org.pull_open_all.json`, `enums/audit-actions.json`
  - Added: the audit action `read.org.pull_open_all`.

No field of an existing answer changes.

## Hub

- `agent_hub.pulls.every` reads the page and its total in one statement over the open pull requests of the setting's current repositories (the partial index `core_pull_open_number`) and joins the responsible task (`agent_hub.pulls.tasks.responsible_join`) to the page's rows only.
- The filter by person takes the person's tasks of `overview.candidates` and the grouped rule of `overview.mine_sql`, as `open-counts` does; `none` takes `tasks.none_where`.
- Since #4386 the page, its filters and its total are stored rows and figures instead ([PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md)).
- No new index and no migration; no protected path of auto-merge is changed.
- `tests/platform/hub/pulls/routes/test_pulls_open_all.py` checks every state, blocker and next actor, the totals, each filter and order with its pages, the person of a readable workgroup, a hidden task, the refusals and the switch off.
- `tests/platform/hub/pulls/routes/test_pulls_open_all_timing.py` (marked `timing`) holds every request and every statement to 100 ms at 350 open and 14,000 ended pull requests over 7 repositories; its figures are in `docs/platform/hub-call-inventory/V-PR2829.md` (until #2829 entry M68).

## Clients

- The web client reads the list on the one page (`web/src/ui/screens/open-pulls/EveryOpenPull.tsx`, `web/src/core/repos/openAll.ts`) while `pulls_one_page` is on: the feature list and the release list, each with the hub's total, filters, order and "Load more" and "Load all" (`docs/platform/spec/06-web.md` section 5.6).
- Amended 2026-12-26 by [ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 12: the pull request of this area removes "Load more" and "Load all"; with it the page shows at most ten entries of each list, and the new list page `/o/:org/pulls/open` reads the further pages while scrolling.
- Amended 2026-12-29 by section 15 of the same decision record: only the list page shows these pull requests; the page above it shows the hub's figures of them.
- The person of the filter at the top of the page is the list's `person`; the client counts nothing and keeps no answer across loads.
- While `pulls_age_filter` is on, the age of the filter at the top is the list's `age`, and the list's own age control is not shown.

## Fixtures

- `api/pulls-open-all.request/valid/first.json`, `valid/filtered.json`, `valid/no-task.json`, `invalid/unknown-state.json`, `invalid/extra-field.json`.
- `api/pulls-open-all.response/valid/basic.json`, `valid/more.json`, `invalid/unknown-blocker.json`, `invalid/missing-total.json`.
- `audit/read.org.pull_open_all/valid/basic.json`, `invalid/extra-field.json`.
