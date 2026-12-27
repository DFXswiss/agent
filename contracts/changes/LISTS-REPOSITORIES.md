# LISTS-REPOSITORIES – the hub filters, orders and counts the repositories and their pull requests

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
Until now the page of the repositories read every repository to filter and order them in the browser, and the page of one repository read up to 1000 pull requests at once and could not name their number.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- Contract: `api/pulls-summary.request.json` (`GET /v1/orgs/{org}/pulls/summary`)
  - Added: `show` (`blocked`, `superseded`), `repo`, `sort` and `limit` (`1` to `50`).
- Contract: `api/pulls-summary.response.json`
  - Added: the optional `repos_total`, `reader` and `blocked_repos`, on the answer of a request with `limit`.
- Contract: `api/pulls.request.json` (`GET /v1/orgs/{org}/pulls`)
  - Added: `limit` (`1` to `50`; without it a page holds 1000 as before) and `total` (`true`), only with `limit`.
- Contract: `api/pulls.response.json`
  - Added: the optional `total` on the first page of a request with `total`: the pull requests of the filter, at most 1,001, which says more than 1,000.
- A malformed value is `400 request_invalid` at the name of the parameter.

## Meaning

- `totals`, `blocked` and `ignored` of the summary count every listed repository, whatever `show`, `repo` and `limit`: they are the total row and the tiles of the page.
- `reader` and `blocked_repos` are what the notes above the list say about every repository, so a page of 10 rows still names a reader that does not read and a red `develop` or `staging` of a repository it does not show.
- `sort` orders as the table of the page did: a name with its numbers read as numbers, equal figures in the order the repositories were listed, a repository without the figure last in both directions.
- The place of a pull request in the list (its repository and number) never changes, so none is on two pages.
  One that enters or leaves the filter between two pages, for example because it is merged, can be on none of them.

## Order of the releases

The web part merges after its hub part.
Both ship in one hub image and one release, so there is no separate deployment and no fallback.

## Hub

- `agent_hub.pulls.read.summary` keeps its one statement and picks the repositories out of its rows: the totals need every one of them.
- `agent_hub.pulls.read.pulls` counts the filter in a second statement, only when the first page does not hold every pull request and only up to 1,001, so no counter is stored.
  With `total` both statements read one snapshot (`REPEATABLE READ`), so a pull request written meanwhile is in both or in neither.
  An exact count reads the row of every pull request changed since the last vacuum, up to 316 ms for 10,000 open ones from a cold disk.
  `total` goes only with `limit`: a page of 1000 rows is near the bound of 100 ms already (`docs/platform/hub-call-inventory/V37.md`), and a count beside it would add to it.
- Page and count read the repositories first and the pull requests of each by its own range of an index, and ask per pull request whether the caller ignores it (`agent_hub.pulls.ignores.NOT_IGNORED`).
  With `ignored` they read the caller's ignored ones, at most 500, by their keys and ahead of the scan (`agent_hub.pulls.read.READ_AHEAD`).
  Joined freely, as before, the planner could walk the merged pull requests of every organization for a page of 10, or compare every pull request with every ignored one; no answer changes.
- Migration `20261226162500_core_pull_ended_list`: four partial indexes of the merged and closed pull requests of `hub.core_pull`, built without blocking its writers, so a filter with few or no matches does not read every one the hub ever kept.
  Migration `20261226185500_core_pull_open_list`: one more of the open ones, so their filters and their count read no row of the others either.
  Both add no table and no column, so the backup and the storage lists stay as they are.
- Without `ignored`, the page statement alone runs without bitmap scans (`agent_hub.pulls.read.IN_ORDER`), so it walks an index in the order of the list and ends with the page, also the page of 1000 rows without `limit`; its answer does not change.
- Tests: `tests/platform/hub/pulls/routes/test_pulls_limits.py`, the timing in `test_pulls_limits_timing.py`.

## Fixtures

- `api/pulls-summary.request/valid/preview.json`, `one.json`; `invalid/limit-above-fifty.json`, `sort-without-direction.json`, `show-unknown.json`; `invalid/basic.json` names another unknown parameter, because `repo` is one now.
- `api/pulls-summary.response/valid/preview.json`; `invalid/total-negative.json`.
- `api/pulls.request/valid/list-page.json`; `invalid/limit-above-a-page.json`, `total-false.json`.
- `api/pulls.response/valid/total-above-the-bound.json`; `invalid/total-above-the-bound.json`.
