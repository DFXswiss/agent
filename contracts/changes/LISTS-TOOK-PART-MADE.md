# LISTS-TOOK-PART-MADE – who made a pull request beside a page of who worked on it

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets exactly the answer of before.

## Changed
- `api/me-pr-involvement.request.json`: optional `made=1`; it asks for one page, of 10 tasks without `limit`.
- `api/me-pr-involvement.response.json`: optional `made` and `made_tasks`, only in the answer to a request with `made=1`.

## New
- `POST /v1/me/pr-involvement` (`api/me-pr-involvement-post.request.json`, `api/me-pr-involvement-post.response.json`): the same page for up to 1000 tags in the body.
  An address carries no more than the 200 tags of the `GET`, and a pull request read in several requests has no order and no total.
  It writes nothing but the audit row `request.write` every `POST` has.

## Hub
- `made` holds the at most 10 oldest rows of all named tags in which a session created or adopted the pull request, whatever the tasks of the page.
- `made_tasks` holds the tasks of these rows, then of the links of devices, then of those of persons, each the oldest first, at most 10.
- The hub cannot verify a row or a link, so it names the candidates and the client takes the first one that opens.
- Partial index `pr_involvement_made` (migration `20261229033300_pr_involvement_made`): these rows alone, in their order.

## Compatibility
- An older client works with a newer hub: it sends no `made` and only the `GET`.
- An older hub refuses `made` with `400 request_invalid` and answers the `POST` with `404 not_found`; the web client ships with its hub.
- A page of a hub before `first_review_at` stays valid for the web client: it marks no push as one after a review.

## Fixtures
- `me-pr-involvement.request`: `valid/made.json`, `invalid/made-zero.json`; `me-pr-involvement.response`: `valid/made.json`, `invalid/made-without-its-place.json`.
- `me-pr-involvement-post.request`: `valid/basic.json`, `valid/page.json`, `invalid/limit-text.json`, `invalid/empty-at.json`.
- `me-pr-involvement-post.response`: `valid/basic.json`, `valid/made.json`, `invalid/made-without-its-place.json`, `invalid/no-total.json`.
