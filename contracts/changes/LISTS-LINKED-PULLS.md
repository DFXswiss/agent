# LISTS-LINKED-PULLS – the hub orders, filters and counts the linked pull requests

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
Until now the web client read every open link of a workgroup to order and filter them by itself, so a list of 10 rows needed all of them.

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameters gets exactly the answer of before.

## Changed

- Contract: `api/workgroup-pr-links.request.json` (`GET /v1/workgroups/{wg}/pr-links`)
  - Added: `sort` (`newest`, `oldest`, `need`), `kept` (`conflict`, `untold`, `checking`, `clean`, `unknown`), `auto` (`waiting`, `merging`, `stopped`) and `people` (`1` to `50`), only with `state=open` and without `task`, else `400 request_invalid`.
  - Added: `total` (`true`), with every list of the route; since PULLS-LINK-STATES.md it is answered only where a figure with exactly the filters of the list is stored.
  - A malformed value is `400 request_invalid` at the name of the parameter.
- Contract: `api/workgroup-pr-links.response.json`
  - Added: the optional `total` on the first page of a request with `total`: the links of the list with all its filters, at most 10,001, which says more than 10,000.
  - Added: the optional `stale_people_total` and `open_people_total` and the optional `stale` of a person of `open_people`, on the first page of a request with `people`.

## Meaning

- `need` is what needs a person first, the order the web client applied (`web/src/core/pulls/order.ts`): a conflict, a link past the bound of ADR-608 (`untold`), a stopped auto-merge, a link whose state is not known yet (none kept, or `checking`), then the clean ones; newest first within each.
  A link without a sealed body stands with the unknown ones, because no client can open it.
  A body only this client cannot open is unknown to the hub, so its row keeps the place of its kept state.
- `kept` and `auto` compare with the value the row shows (`watch.state`, `untold`, `auto_merge.state`).
- `counts`, `stale_people` and `open_people` keep counting every open link of the `person` and `age`, whatever `kept`, `auto` and `sort`: they are the figures the filters are chosen from.
- Since #3868 the list of the open obligations (`state=obligation` without `task`) takes `sort` as well, `newest` or `oldest`; `need`, `kept`, `auto` and `people` stay `400 request_invalid` there.
  The statement of its rows orders by the stored time of the link, so the web client no longer reads every page to order them itself (KONZEPT E-101).
- A cursor names its order; with another order it is `400 request_invalid` at `/cursor`.
- Every page reads the links as the hub knows them at that moment.
  In the order `need` a link whose state changes between two pages can be in both or in none of them; a client keeps one row per link.
  With `kept` or `auto`, in every order, a link whose value changes between two pages, and one that ends, can be in none of them.
- With `people` the first persons of the two lists need not be the same, so each person of `open_people` carries its own `stale`.

## No search text

The hub takes no search text for this list: the search text stands in the fragment of the address and never leaves the browser (`docs/platform/spec/06-web.md`, D-796-4), and the address of a linked pull request is sealed (ADR-014).

## Order of the releases

The web part merges after its hub part.
Both ship in one hub image and one release, so there is no separate deployment and no fallback.

## Hub

Since PULLS-LINK-STATES.md (2026-12-29) the lists by state, `counts` and `total` read stored rows, so the first three points below describe the hub before it.
`open_facts`, the count that ends at 10,001 links and `LINKS_TOTAL_MAX` are gone, and `total` is absent where no figure is stored.

- `agent_hub.contexts.store.list_links` reads every open link once without its body, the facts of all of them in two statements (`open_facts`) and the bodies of the page's rows, on every page of a list with `sort`, `kept` or `auto`.
  The number of open links is bounded by the open work of a workgroup, not by its history.
- `counts` of every first page of the open list come from the same facts, by the same rules as the aggregates of before, which are gone: `untold_count_of` and `_open_counts` of `agent_hub.contexts.store`, named in PULLS-ONE-PAGE.md, and the statement of `open_counts` in PR-AGE-RESPONSIBLE.md.
  So the condition of the counted link (PR-LINK-SAME.md) is answered once per request, and `agent_hub.contexts.same.counted` compares a link only with other links of its pull request; no answer changes (`docs/platform/hub-call-inventory/V36.md`).
- `total` of the open list is the number of rows read anyway; a task's list and the open obligations are counted by the statement of their rows; of the list of every link it is the number of its rows when it ends on the first page, else one count that ends at 10,001 links (`LINKS_TOTAL_MAX`), so no counter is stored.
- `state=obligation` reads the links of the open obligations from `hub.merge_obligation_open` (migration `20261226171500_merge_obligation_open`), which two insert triggers keep, instead of looking for the end of every obligation the workgroup ever had; no answer changes.
- `src/agent_hub/contexts/watch.py` and `src/agent_hub/automerge/store.py`, protected paths of auto-merge, are not changed.
- Tests: `tests/platform/hub/contexts/test_pr_sorted.py`, the timing in `test_pr_sorted_timing.py`.

## Fixtures

- `api/workgroup-pr-links.request/valid/list-page.json`, `preview.json`, `all-with-total.json`, `obligations-oldest.json`.
- `api/workgroup-pr-links.request/invalid/sort-unknown.json`, `kept-unknown.json`, `auto-merged.json`, `total-false.json`, `people-above-fifty.json`.
- `api/workgroup-pr-links.response/valid/preview.json`, `total-above-the-bound.json`.
- `api/workgroup-pr-links.response/invalid/total-negative.json`, `people-total-without-people.json`.
