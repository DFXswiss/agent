# LISTS-TOOK-PART – the tasks that took part in a pull request, page by page

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed
- `api/workgroup-pr-involvement.request.json` and `api/me-pr-involvement.request.json`: optional `before` and `limit` (1 to 20, 10 without it).
- `api/objects.json#/$defs/pr_involvement_answer` and `api/me-pr-involvement.response.json`: optional `next_before` and `total`, only in the answer to a request with one of them.
  Inside a place of `GET /v1/me/pr-involvement` they never stand, because its page is that of all places together.

## Hub
- One page holds the tasks that took part last, newest first; a link counts as an entry of its task.
- `GET /v1/me/pr-involvement` names a pull request under every key epoch.
  A task under several of them is one entry and counts once, which no sum of the single answers could say.
- `total` is exact up to 1000 pairs of task and tag and null above, never a wrong number.
  Above it the list holds the tasks of the pairs that were read, not every task.
- Of each task of the page at most 10 rows are answered, the reads last, and its 20 oldest sessions with those the rows name; `truncated` and `sessions_truncated` say what is missing.
- Index `pr_involvement_part` (migration `20261227055625_pr_involvement_part`): one probe per task, whatever the number of its rows.

## Compatibility
- An older client works with a newer hub: it sends none of the parameters.
- An older hub refuses the parameters with `400 request_invalid`; the web client ships with its hub.

## Fixtures
- `workgroup-pr-involvement.request`: `valid/page.json`, `invalid/limit-over.json`; `me-pr-involvement.request`: `valid/page.json`, `invalid/limit-zero.json`.
- Both responses: `valid/page.json`, `valid/page-uncounted.json`, `invalid/total-text.json`.
