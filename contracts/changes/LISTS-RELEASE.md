# LISTS-RELEASE – the release overview answers its lists in short and page by page, the deploy targets their number

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
Until now the overview of a release came whole, with up to 200 pull requests, 300 checks and every migration and feature switch, and the list of the deploy targets could not name how many there are.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- Contract: `api/workgroup-release-overview.request.json` (`GET /v1/workgroups/{wg}/release-overview`)
  - Added: `limit` (`1` to `200`), `part` (`pulls`, `migrations`, `switches`, `checks`) and `before`, only with `part`.
- Contract: `api/workgroup-release-overview.response.json`
  - Added with `limit` alone: `migrations_total` (both series together), `switches_total`, `checks_total`, `checks_not_passed`, `open_total`, the `total` of each migration series and `checks_total` in `exception`.
  - Added with `part`: the second form of the answer, `{pull, head, base, read_at, part, <part>, total, next_before}`, for `checks` with `checks_state`, `open`, `exception` and `lock`.
- Contract: `api/deploy-targets-list.request.json` (`GET /v1/workgroups/{wg}/deploy-targets`)
  - Added: `total` (`true`).
- Contract: `api/deploy-targets-list.response.json`
  - Added: the optional `total` on the first page, at most 201, which says more than 200.
- A malformed value is `400 request_invalid`, for `part`, `before` and `total` at the name of the parameter; `before` without `part` is refused at `/part`.

## What a person confirms stands on the page of the checks

The approval of a release is a person's decision on its checks (ADR-1821 section 12).
The short list is a hint to that decision: `checks`, `open` and the names in `exception` hold at most `limit` entries, without an exception to this rule.
It begins with the checks that failed, are missing or run, followed by those an exception must name, then by the release gate and the checks GitHub requires on `main`, then by the others.
Beside it stand `checks_total`, `checks_not_passed` (failed, missing and running) and `open_total` (the ones an exception must name), and in `exception` its own `checks_total` (the ones GitHub requires on `main`, when they are the reason why no exception is possible).
The complete list is `part=checks`: every check, and on each of its pages `checks_state`, `open`, `exception` and `lock` whole, so a person confirms the approval and its exception there and nothing is hidden.
The hub decides over every check, never over the short list: an exception that names only the shown ones is refused as before (`exception_mismatch`).
The bound of 300 checks of the whole answer stays.

## Meaning

- A page is ordered as the overview: the pull requests newest first, the migrations by series and name, the switches by name, the checks worst first.
- `next_before` is the key of the last entry, not its position, so an entry that goes between two pages hides no other one.
- A page names its `head` and `base`; when they differ from those of the page before, the release moved and the list starts anew.
- The cursor holds a name longer than 150 bytes shortened and its hash; the order is that of the whole names.
  When the entry of such a cursor is gone, the next page begins with the names that share those 150 bytes: some may come a second time, none is left out.
- The list and `total` of `pulls`, `migrations` and `switches` are null while the hub has not read the pair of `head` and `base`; `checks` is a list and its `total` a number then too, `[]` and `0` when the hub holds none and for a release pull request that is not open.
- Every answer comes from one snapshot of the database: `checks`, `open` and `lock` belong to the `head` it names, the targets of a page and their `total` to the same moment.
- A check whose state changes between two pages changes its place: one that got better may come a second time, one that got worse or is new may stand before the cursor and come on no later page.
  Every page of the checks carries `open` and `checks_state` as they are at that moment, so an open check is named there; while `checks_state` is `unclear`, as with more than 50 open checks, `open` is empty.
- The hub keeps the newest 1000 pull requests of a release: the pages of `pulls` end there, while `total` counts all of them.

## Order of the releases

The web part merges after this hub part.
Both ship in one hub image and one release, so there is no separate deployment and no fallback.

## Hub

- `agent_hub.release.parts` reads the parameters, cuts the lists and makes the cursors; `agent_hub.release.exception.shown` orders the short list of the checks.
- What a release approval refuses and what the approval key signs (ADR-849) do not change.
- The targets are counted over the index of their list, only when the first page does not hold them all; no counter is stored and no migration is needed.
  Until a vacuum the count looks up the row of every entry it counts, so it ends at 201: counting up to 10,001 took 120.9 ms when the rows came from disk.
- Tests: `tests/platform/hub/release/test_release_parts.py`, `tests/platform/hub/deploy/test_targets.py`, the timing in `test_release_timing.py` and `test_deploy_timing.py`.

## Fixtures

- `api/workgroup-release-overview.request`: `valid/short.json`, `page.json`; `invalid/limit-over-200.json`, `part-unknown.json`.
- `api/workgroup-release-overview.response`: `valid/short.json`, `short-unread.json`, `page-pulls.json`, `page-migrations.json`, `page-switches.json`, `page-checks.json`, `page-unread.json`;
  `invalid/page-without-cursor.json`, `page-of-another-list.json`, `page-of-pulls-with-lock.json`, `page-of-checks-without-lock.json`, `overview-with-cursor.json`, `exception-total-negative.json`.
- `api/deploy-targets-list.request`: `valid/total.json`; `invalid/total-false.json`.
- `api/deploy-targets-list.response`: `valid/total.json`; `invalid/total-over-bound.json`.
