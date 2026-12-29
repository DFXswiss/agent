# LISTS-BLOCKERS – the first blockers of a stored decision

Additive contract change (ADR-027 section 3) without a feature switch.
A request without the new parameter gets exactly the answer of before.

## Changed
- `api/pull.request.json`: `blockers`, 1 to 64: how many blockers of the stored decision the answer holds.
- `api/pull.response.json`: with it `decision.blockers` holds the first ones in stored order and `decision.blockers_total` how many are stored.

## Hub
- The route reads the same one statement and cuts the list it read: a stored decision holds at most 64 blockers.
  Their number is stored with the decision and kept by a trigger (KONZEPT E-101, migration `20261229125830_decision_blockers_total`).
- Any other value is `400 request_invalid` at `/blockers`.

## Compatibility
- An older client works with a newer hub: it never sends the parameter.
- An older hub refuses it with `400 request_invalid`; the web client ships with its hub.
- A decision without `blockers_total` holds every blocker, and the client counts it by its length.

## Fixtures
- `pull.request`: `valid/first-blockers.json`, `invalid/blockers-too-many.json`; `pull.response`: `valid/decision-first-blockers.json`, `invalid/decision-too-many-blockers.json`.
