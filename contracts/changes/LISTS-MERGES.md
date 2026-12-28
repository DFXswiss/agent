# LISTS-MERGES – the merge grants, merge requests and merge managers answer pages and a total

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
Until now each of the three lists came whole, up to 600 rows, and the page of a pull request read every merge request of the workgroup again and again to find its own.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- Contract: `api/workgroup-merge-grants.request.json` (`GET /v1/workgroups/{wg}/merge-grants`)
  - Added: `before`, `limit` (`1` to `200`), `state` (`open`, `revoked`), and `person`, only together with `state` `open`: the open grants of one person.
- Contract: `api/workgroup-merge-requests.request.json` (`GET /v1/workgroups/{wg}/merge-requests`)
  - Added: `before`, `limit`, `state` (`live`, `ended`), and `repo` with `number` (`1` to `2147483647`), only together: the requests of one pull request.
- Contract: `api/org-merge-managers.request.json` (`GET /v1/orgs/{org}/merge-managers`)
  - Added: `before`, `limit` and `state` (`live`, `ended`).
- Contract: `api/workgroup-merge-grants.response.json`, `api/workgroup-merge-requests.response.json`, `api/org-merge-managers.response.json`
  - Added: the optional `next_before`, on every answer of a request with a parameter, and `total` on its first page.
- A malformed value is `400 request_invalid`, for `state`, `before`, `repo`, `number` and `person` at the name of the parameter; `person` without `state` `open` is refused at `/state`, `repo` without `number` is refused at `/number`, `number` without `repo` at `/repo`.

## Meaning

- A page is ordered newest first and `next_before` is the cursor of the next one, null at the end (ADR-086 section 2).
  A parameter without `limit` reads 50 rows.
- The place of a row never changes, so no row comes twice, and a row made between two pages is on the first page only.
  With `state` a row that ends between two pages leaves the live rows and joins the ended ones at its old place: it can be on no later page of either.
- `total` counts the rows of the filter, at most 10,001, which says more than 10,000.
  The page and its total are read in one snapshot, so no row is in only one of them.
- `state` `open` of the grants is the state of the row: a grant whose end passed is open until somebody revokes it, as the list showed it before.
- `person` needs the right of the list and no other: every reader of the workgroup reads every grant of it.
  It finds a person's open grants however many others the list holds; a person without one, or unknown, has an empty page with `total` 0.
- `cut` is false on a page: what a page leaves out, the next one answers.

## Order of the releases

The web part merges after its hub part.
Both ship in one hub image and one release, so there is no separate deployment and no fallback.

## Hub

- `agent_hub.merging.pages` reads the pages of all three lists; no counter is stored.
- A page reads at most `limit` + 1 rows and a count at most 10,001, also of the live rows and however many live rows stand in front of the ended ones.
  All, the live and the ended rows and the rows of one pull request each have an index in the order of the list; migration `20261227134100_merge_list_ended` adds those of the ended rows.
  The open grants (at most 200) and the live managers (at most 100) are read whole.
- Every page keeps the planner on the order of its index, also on a table without statistics; the requests of one pull request are never looked for among those of the workgroup.
- A first page is one transaction of the isolation level repeatable read.
  When another call records the first access of the same support person meanwhile, it is read once more in a new snapshot.
- The list of the grants asks once instead of twice whether the caller manages, and the sentences of the blockers of refused requests are built once.
- Tests: `tests/platform/hub/merging/test_merge_pages.py`, the timing in `test_merge_pages_timing.py`.

## Fixtures

- Each `.request`: `valid/first.json`, `next.json`; `invalid/limit-over-200.json`, `state-unknown.json`.
- `api/workgroup-merge-requests.request/valid/one-pull-request.json`, `number-largest.json`; `invalid/number-zero.json`, `number-over-bound.json`.
- `api/workgroup-merge-grants.request/valid/one-person.json`; `invalid/person-malformed.json`, `person-uuid4.json`.
- Each `.response`: `valid/page.json`, `last-page.json`; `invalid/total-over-bound.json`, `total-negative.json`.
