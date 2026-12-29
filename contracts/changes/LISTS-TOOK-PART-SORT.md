# LISTS-TOOK-PART-SORT – the order of the tasks that took part, and a page without a task

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter and with a `limit` above 0 gets exactly the answer of before.

## Changed
- `api/me-pr-involvement.request.json` and `api/me-pr-involvement-post.request.json`: optional `sort`, `newest` or `oldest`; it asks for one page, of 10 tasks without `limit`.
- The same two: `limit` may be 0, only together with `made`.

## Hub
- `newest` is the order without the parameter: the task that took part last first.
- `oldest` is that order the other way round, so `next_before` of one order belongs to requests with the same order.
- Both orders are over every task the hub reads for the total, not only over a page: the tasks of at most 1000 parts, a part being a task with involvement rows under one tag, and the tasks of the links.
  The links are read apart and count toward no part.
  With more parts `total` is null, and the list and its order hold only the tasks that were read; those of the links are always among them.
- With `oldest` a task that takes part again between two pages moves to the end and stands once more on a later page; a client keeps the later one.
- The order comes from the tasks the hub reads for the total, so it costs no index and no further statement.
- There is no order by title or by person: the hub holds both only sealed.
- `limit` 0 answers no task and no `next_before`; `places` (those with a link), `total`, `first_review_at`, `made` and `made_tasks` are those of any other page.
- Any other `sort` is `400 request_invalid` at `/sort`, and `limit` 0 without `made` at `/limit`.

## Compatibility
- An older client works with a newer hub: it sends neither.
- An older hub refuses both with `400 request_invalid`; the web client ships with its hub.

## Fixtures
- `me-pr-involvement.request`: `valid/oldest.json`, `valid/made-alone.json`, `invalid/sort-title.json`.
- `me-pr-involvement-post.request`: `valid/oldest.json`, `valid/made-alone.json`, `invalid/limit-zero.json`, `invalid/sort-title.json`.
