# LISTS-MERGES – the merge grants, merge requests and merge managers answer pages and a total

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
Until now each of the three lists came whole, up to 600 rows, and the page of a pull request read every merge request of the workgroup again and again to find its own.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- Contract: `api/workgroup-merge-grants.request.json` (`GET /v1/workgroups/{wg}/merge-grants`)
  - Added: `before`, `limit` (`1` to `200`) and `state` (`open`, `revoked`).
- Contract: `api/workgroup-merge-requests.request.json` (`GET /v1/workgroups/{wg}/merge-requests`)
  - Added: `before`, `limit`, `state` (`live`, `ended`), and `repo` with `number`, only together: the requests of one pull request.
- Contract: `api/org-merge-managers.request.json` (`GET /v1/orgs/{org}/merge-managers`)
  - Added: `before`, `limit` and `state` (`live`, `ended`).
- Contract: `api/workgroup-merge-grants.response.json`, `api/workgroup-merge-requests.response.json`, `api/org-merge-managers.response.json`
  - Added: the optional `next_before`, on every answer of a request with a parameter, and `total` on its first page.
- A malformed value is `400 request_invalid`, for `state`, `before`, `repo` and `number` at the name of the parameter; `repo` without `number` is refused at `/number`, `number` without `repo` at `/repo`.

## Meaning

- A page is ordered newest first and `next_before` is the cursor of the next one, null at the end (ADR-086 section 2).
  A parameter without `limit` reads 50 rows.
- `total` counts the rows of the filter, at most 10,001, which says more than 10,000.
- `state` `open` of the grants is the state of the row: a grant whose end passed is open until somebody revokes it, as the list showed it before.
- `cut` is false on a page: what a page leaves out, the next one answers.

## Order of the releases

An older client works with a newer hub.
A hub of before this change refuses the parameters with `400 request_invalid`, so the hub is released before a client that sends them.

## Hub

- `agent_hub.merging.pages` reads the pages of all three lists; no counter is stored and no migration is needed.
- The live rows and the rows of one pull request are read through their own indexes, the ended ones are counted as all rows without the live ones.
- The list of the grants asks once instead of twice whether the caller manages, and the sentences of the blockers of refused requests are built once.
- Tests: `tests/platform/hub/merging/test_merge_pages.py`, the timing in `test_merge_pages_timing.py`.

## Fixtures

- Each `.request`: `valid/first.json`, `next.json`; `invalid/limit-over-200.json`, `state-unknown.json`.
- `api/workgroup-merge-requests.request/valid/one-pull-request.json`; `invalid/number-zero.json`.
- Each `.response`: `valid/page.json`, `last-page.json`; `invalid/total-over-bound.json`, `total-negative.json`.
