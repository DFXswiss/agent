# LISTS-VIEWS-TIMES – the hub orders the remaining lists that stand by a stored time

The fourth part of [LISTS-VIEWS](LISTS-VIEWS.md): the list pages that had newest first alone also get oldest first from the hub (KONZEPT E-101).

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets exactly the answer of before.

## Changed

- `api/task-watchers.request.json` (`GET /v1/tasks/{task}/watchers`): optional `sort`, by the time the person began to watch.
- `api/task-worklogs.request.json` (`GET /v1/tasks/{task}/worklogs`): optional `sort`, by the time the log was written.
- `api/task-rule-runs.request.json` (`GET /v1/tasks/{task}/rule-runs`): optional `sort`, by the ID of the run, which begins with its time; `before` also takes the cursor of that order.
- `api/task-rule-runs.response.json`: `next_before` is the ID of the last run as before, with `sort=oldest` a cursor.
- `api/task-ci-runs.request.json` (`GET /v1/tasks/{task}/ci-runs`): optional `sort`, by the ID of the run, which begins with the time it began; `before` also takes the cursor of that order.
- `api/task-ci-runs.response.json`: `next_before` is the ID of the last run as before, with `sort=oldest` a cursor.
- `api/workgroup-pr-links.request.json` (`GET /v1/workgroups/{wg}/pr-links`): `sort` with `newest` or `oldest` also with `task` and without `state`, by the time of the link.
- `api/pull-records.request.json` (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records`): optional `sort`, by the time of the record; `before` also takes the cursor of that order.
- `api/pull-records.response.json`: `next` is the time and the ID of the last record as before, with `sort=oldest` a cursor.
- `api/org-billing.request.json` (`GET /v1/orgs/{org}/billing`): optional `sort` with `part=credits` and `part=days`.
- `api/market-prices.request.json` (`GET /v1/orgs/{org}/market-prices`): optional `sort`, by the time a price is valid from; it asks for a page.
- `api/subscription-limits.request.json` (`GET /v1/subscriptions/{id}/limits`): optional `sort`, by the time of the limit.
- No response gets a new field.

## Meaning

- `sort` is `newest` or `oldest` first; any other value is `400 request_invalid` at `/sort`.
- `newest` is the order without `sort`; a client names it to learn from the first page whether the hub orders the list.
- `oldest` is that order read backwards, including what decides between rows of one time.
  Only the market prices keep the resources of one time in the order of their names in both orders.
- A cursor belongs to its order; in the other one it is `400 request_invalid` at `/before` or `/cursor`.
- A cursor of `oldest` is a text without a meaning for the client, which sends it back unchanged.
  It also belongs to the filters beside it: the `part` of the billing, the `heads` of the records and the `task` of the links.
  With another one it is `400 request_invalid` in the same way.
- A cursor of `newest`, and of a request without `sort`, keeps its form of before, for example the ID of a run or the time and the ID of a record.
  It names a place alone, so the hub does not bind it to `heads` or `task`: with another one the page goes on behind that place in the other list.
  The rows are those of the filter of the request in either case.
- `total` and every other field of an answer are those of the list: an order changes no number.
- The checks within a run of the platform's own CI stay newest first in both orders.
- The hub cannot name the run that followed the same head again, because the head is sealed.
  With the oldest run first the web client therefore reads the newest event of the next 80 runs behind the last page it has loaded.
- The merged pull requests of a workgroup (`state=obligation`) had both orders already (LISTS-LINKED-PULLS); the web client now offers them also while `pulls_one_page` is off.

## Who sees which field

- Nothing changes: each route checks the reader before it reads a row, and the condition of the readable rows stands in front of the order and the cursor.
- Watchers: the list still leaves out a person who does not read the task, in both orders.

## Not offered

- `part=workgroups` and `part=people` of the billing: they stand by the amount of the last 30 days, not by a time.
- `part=token_prices` of the billing: a price list stands in the order of its document.
- The open pull requests per repository and the persons of a workgroup's pull requests: they stand by a number, and a group has no time of its own.

## Compatibility

- An older client works with a newer hub: it never sends `sort` for these lists.
- An older hub refuses it with `400 request_invalid`; the web client then reads the list as before and shows no order (LISTS-VIEWS, section "Compatibility").

## Hub

- `agent_hub.events.views` gives the names of the orders and the marks of the cursors; `View.id_cursor` is the cursor of a list that stands by the IDs of its rows.
- No migration: the lists use the indexes they had, read forwards or backwards.
  Those of the watchers, the work logs, the rule runs, the checks, the records and the credit entries hold the whole order.
  The index of the limits holds the access key and the time but not the ID, so the statement sorts the rows of one time.
  The index of the market prices stands per resource: the statement reads at most one page of each resource from it and sorts the rows of all of them.
  No index holds the order of the links within a task: the statement sorts them.
- The days of the billing are at most 30 grouped rows, which the statement holds anyway.

## Fixtures

- `task-watchers.request`, `task-worklogs.request`, `task-rule-runs.request`, `market-prices.request` and `subscription-limits.request`: `valid/oldest.json`, `invalid/sort-name.json`.
- `task-rule-runs.request`: also `valid/oldest-next.json`; `task-rule-runs.response`: `valid/oldest.json`.
- `task-ci-runs.request`: `valid/oldest.json`, `valid/oldest-next.json`, `invalid/sort-name.json`; `task-ci-runs.response`: `valid/oldest.json`.
- `pull-records.request`: `valid/oldest.json`, `valid/oldest-next.json`, `invalid/sort-name.json`; `pull-records.response`: `valid/oldest.json`.
- `org-billing.request`: `valid/oldest-days.json`, `invalid/sort-name.json`; the hub refuses `sort` beside another `part` or none, which the schema only describes.
- `workgroup-pr-links.request`: `valid/oldest-of-a-task.json`.
- Each `oldest-next` request holds the cursor of the `oldest` response of its list, as the hub makes it.
