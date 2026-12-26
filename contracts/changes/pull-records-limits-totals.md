# Limits and totals of the records of a pull request, their findings and the starts of checks

Additive change of three reads ([pull request records](../../docs/platform/pull-request-records.md)), so that a list on a page with other content loads only the entries it shows and names the hub's total.
Every new parameter and field is optional; without the parameters each route answers the rows of before.

- `api/pull-records.request.json`: `limit` (1 to 50, 50 without it) and `heads` (`earlier`: only the records of the other heads than the pull request's current one).
- `api/pull-records.response.json`: `total`, the records of every page under the same `heads`; bounded: the hub counts at most 10001 records, so 10001 means more than 10000.
- `api/pull-record-findings.request.json`: `limit` (1 to 50, 50 without it), `after` (the `next` of the page before, the position of its last finding) and `order` (`position`, or `class` for the merge blockers first, then the to-dos and the hints).
- `api/pull-record-findings.response.json`: `next` (null at the end) and `total`, the findings of the record.
- `api/workgroup-ci-starts.request.json`: `limit` (1 to 50, 20 without it); the cursor stays `before`.
- `api/workgroup-ci-starts.response.json`: `starts` holds at most 50 instead of 20, and `total`, the starts of the pull request in the workgroup, bounded as the records are.

An older client reads the new fields as unknown fields it ignores and never gets more rows than before, since it sends no `limit`.
A client on a hub of before this change gets no `total` and must not count the rows it holds in its place.
