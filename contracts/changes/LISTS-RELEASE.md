# LISTS-RELEASE – the release overview answers its lists in short and page by page, the deploy targets their number

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
Until now the overview of a release came whole, with up to 200 pull requests, 300 checks and every migration and feature switch, and the list of the deploy targets could not name how many there are.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- Contract: `api/workgroup-release-overview.request.json` (`GET /v1/workgroups/{wg}/release-overview`)
  - Added: `limit` (`1` to `200`), `part` (`pulls`, `migrations`, `switches`, `checks`) and `before`, only with `part`.
- Contract: `api/workgroup-release-overview.response.json`
  - Added with `limit` alone: `switches_total`, `checks_total` and the `total` of each migration series.
  - Added with `part`: the second form of the answer, `{pull, head, base, read_at, part, <part>, total, next_before}`.
- Contract: `api/deploy-targets-list.request.json` (`GET /v1/workgroups/{wg}/deploy-targets`)
  - Added: `total` (`true`).
- Contract: `api/deploy-targets-list.response.json`
  - Added: the optional `total` on the first page, at most 10,001, which says more than 10,000.
- A malformed value is `400 request_invalid`, for `part`, `before` and `total` at the name of the parameter; `before` without `part` is refused at `/part`.

## What a person confirms is never cut

The approval of a release is a person's decision on its checks (ADR-1821 section 12), so `limit` cuts only what this decision does not need.
`checks` names every check that failed, is missing or runs, every one an exception must name, the release gate and every check GitHub requires on `main`, whatever their number.
Only the skipped and passed checks beyond these are cut to `limit` in all, and `checks_total` says that there are more.
While the hub has no fresh read of what GitHub requires, nobody can tell which these are, and every check is named.
The bound of 300 checks of the whole answer stays.

## Meaning

- A page is ordered as the overview: the pull requests newest first, the migrations by series and name, the switches by name, the checks worst first.
- `next_before` is the key of the last entry, not its position, so an entry that goes between two pages hides no other one.
- A page names its `head` and `base`; when they differ from those of the page before, the release moved and the list starts anew.
- A check that got worse between two pages may stand before the cursor; `open` and `checks` of the overview always name it.
- The hub keeps the newest 1000 pull requests of a release: the pages of `pulls` end there, while `total` counts all of them.

## Order of the releases

An older client works with a newer hub.
A hub of before this change refuses the parameters with `400 request_invalid`, so the hub is released before a client that sends them.

## Hub

- `agent_hub.release.parts` reads the parameters, cuts the lists and makes the cursors; `agent_hub.release.exception.shown` picks the checks that are never cut.
- What a release approval refuses and what the approval key signs (ADR-849) do not change.
- The targets are counted over the index of their list, only when the first page does not hold them all; no counter is stored and no migration is needed.
- Tests: `tests/platform/hub/release/test_release_parts.py`, `tests/platform/hub/deploy/test_targets.py`, the timing in `test_release_timing.py` and `test_deploy_timing.py`.

## Fixtures

- `api/workgroup-release-overview.request`: `valid/short.json`, `page.json`; `invalid/limit-over-200.json`, `part-unknown.json`.
- `api/workgroup-release-overview.response`: `valid/short.json`, `short-unread.json`, `page-checks.json`, `page-migrations.json`, `page-unread.json`; `invalid/page-without-cursor.json`, `overview-with-cursor.json`.
- `api/deploy-targets-list.request`: `valid/total.json`; `invalid/total-false.json`.
- `api/deploy-targets-list.response`: `valid/total.json`; `invalid/total-over-bound.json`.
