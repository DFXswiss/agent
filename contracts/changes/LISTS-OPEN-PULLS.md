# LISTS-OPEN-PULLS – short pages of the open pull requests and of the repositories

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
The page "Pull Requests" shows two such lists whose totals the hub already answers: every open pull request, only in pages of 50, and the repositories of the setting, always all of them.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets exactly the answer of before.

## Changed

- Contract: `api/pulls-open-all.request.json`
  - Added: the query `limit`, the pull requests of the page, `1` to `50`, 50 without it; any other value is `400 request_invalid` at `/limit`.
  - `total`, `uncounted`, `more` and `next` keep their meaning: `total` counts the whole list with the same filters whatever the page holds, and `next` continues after the last row of the short page.
  - A page starts behind the place its `after` has at that moment, as before.
    With `sort` `changed` or `state` a pull request whose place changes between two pages can be on both or on none of them, and in every order one that enters or leaves the filter can be on none; a client keeps one row per pull request.
- Contract: `api/pulls-open-counts.request.json`
  - Added: the query `limit`, `1` to `50`: only the first repositories of the setting, in its order; any other value is `400 request_invalid` at `/limit`.
- Contract: `api/pulls-open-counts.response.json`
  - Added: the optional `repos_total`, the number of repositories of the setting, present only in the answer to a request with `limit`.
  - `total` and `uncounted` stay the figures of the whole setting.

`GET /v1/orgs/{org}/pulls/open-list`, the list of one repository, answers its total (`open`) already and is not changed.

## No search text

The hub takes no search text for these lists: the search text of a list stands in the fragment of the address and never leaves the browser (`docs/platform/spec/06-web.md`, D-796-4).

## Hub

- `agent_hub.pulls.every` and `agent_hub.pulls.overview.counts` run the statements of before; no new statement, index or migration.
  `open-all` passes the smaller `LIMIT`; `open-counts` counts every repository of the setting for the sum either way, at most 50.
- `tests/platform/hub/pulls/routes/test_pulls_open_all.py` and `test_pull_overview.py` check the short page, its total, the pages after it and the refusals.
- `test_pulls_open_all_timing.py` and `test_pull_overview_timing.py` hold the short page to 100 ms per request and statement.

## Fixtures

- `api/pulls-open-all.request/valid/preview.json`, `invalid/limit-above-the-page.json`.
- `api/pulls-open-counts.request/valid/preview.json`, `invalid/limit-of-none.json`.
- `api/pulls-open-counts.response/valid/preview.json`, `invalid/negative-repos-total.json`.
