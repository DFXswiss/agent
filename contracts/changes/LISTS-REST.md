# LISTS-REST – the hub cuts and counts the last lists beside other content

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets the answer of before.
A malformed value is `400 request_invalid` at the name of the parameter.

## The ignored measurements and tests per repository

- Contract: `api/org-github.request.json` (`GET /v1/orgs/{org}/github/{owner}`)
  - Added: `limit` (`1` to `50`), the rows of `ignored_by_repo`; the total is `totals.repos`, which counts every row.
- The list page `/github/:owner/ignored/repositories` asks without `limit`.
- Fixtures: `api/org-github.request/valid/limit.json`, `invalid/limit-zero.json`.

## The people to ask of a deploy target

- Contract: `api/deploy-targets-list.request.json` (`GET /v1/workgroups/{wg}/deploy-targets`)
  - Added: `people` (`1` to `20`), at most so many people in `ask` of each target.
- Contract: `api/deploy-targets-list.response.json`
  - Added: `ask_total` of a target, only with `people`: how many people it asks.
- The rows of the targets ask with `people=10`; the page of the people and the change of them read the one target whole (`GET /v1/deploy-targets/{id}`), as before.
- Fixtures: `api/deploy-targets-list.request/valid/people.json`, `invalid/people-above-the-bound.json`; `api/deploy-targets-list.response/valid/people.json`, `invalid/people-above-the-bound.json`.

## Order of the releases

Hub and web client ship in one hub image and one release, so there is no separate deployment and no fallback.
