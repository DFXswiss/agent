# LISTS-CONDITIONS – the first conditions an act passes over, with their stored number

The owner's order of 2026-12-26: a list on a page that shows anything else as well has at most 10 entries, no more than these are read, and one link names the total and leads to the page of the list.
Two previews of the conditions a person passes over still read all of them and cut them in the browser: the newest acts of a pull request and the person's own act in the short overview of a release.

Additive contract change (ADR-027 section 3) without a feature switch.

## Changed
- `api/org-person-acts.request.json`: `conditions`, 1 to 80: how many of the conditions it passed over each act of `newest` holds.
- `api/org-person-pulls-post.request.json`: the same `conditions`, since it answers the same page.
- `api/objects.json#/$defs/person_act`: with it `passed_over` holds the first ones in stored order and `passed_over_total` how many are stored.
- `api/workgroup-release-overview.response.json`: with `limit` and no `part`, `own.conditions` holds at most `limit` entries and `own.conditions_total` says how many are stored.

## What stays whole
- Without `conditions` the page of the acts is the one of before, and so is the release overview without `limit`.
- `acts[].conditions` of the page of the acts: a person confirms exactly this list in the dialog of the act, and the page shows only its length.
- `own.conditions` on every page of `part=checks`: the approval of a release passes over exactly this list, so the page of the approval reads it there.
- A draft is always the first condition of a release, so the shortest list still says that the merge marks the pull request ready.

## Hub
- The numbers are stored, not counted on asking (KONZEPT E-101): migration `20261229050500_condition_totals` adds `person_act.passed_over_total` and `release_own.conditions_total`, which triggers keep for every writer.
- The routes read the same statements with one column more.
- Any other value of `conditions` is `400 request_invalid`.

## Compatibility
- An older client works with a newer hub: it never sends `conditions`.
- A page of the approval that is still open from before reads `own` with `limit` and so shows and signs only the first conditions of a release with more; the hub judges the order over all of them and refuses one that leaves a condition out (`conditions_changed`) until the page is loaded again.
- An older hub refuses `conditions` with `400 request_invalid`; the web client ships with its hub.
- An act or an offer without its total holds every condition, and the client counts it by its length.

## Fixtures
- `org-person-acts.request`: `valid/first-conditions.json`, `invalid/conditions-too-many.json`; `org-person-acts.response`: `valid/first-conditions.json`, `invalid/passed-over-total-over-bound.json`.
- `org-person-pulls-post.request`: `valid/first-conditions.json`, `invalid/no-conditions.json`.
- `workgroup-release-overview.response`: `valid/short-own.json`, `invalid/own-conditions-total-over-bound.json`.
