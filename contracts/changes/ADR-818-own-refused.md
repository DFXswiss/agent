# ADR-818 section 6, amendments 2026-12-16 – contract changes (a refused or login-required own subscription, and one rule for the choice across all subscriptions)

ADR-027 section 3 (additive in form; the meanings that change are named below).
Decision: `docs/platform/adr/818-the-hub-chooses-the-subscription-of-a-session.md`, section 6, the two amendments of 2026-12-16.

## API (`api/objects.json`)
- `session_access_candidate.source` adds `own`: the session owner's own subscription in `subscriptions.decision.candidates` of `GET /v1/sessions/{session}`, never with a `subscription_id` or a `label`.
  It is listed while the decision compared it with the organization's subscriptions (eligible, with its figure) or excluded it because its provider refused its current version (`reason` `blocked`) or that version needs a login (`reason` `token`).
  An excluded one has `free_percent`, `measured_at`, `rank` and `until` null and `placements` 0.
  `chosen` stays null for an order on the owner's own subscription.
  Fixture: `fixtures/api/session-get.response/valid/subscriptions-decision-own-refused.json`.

## Meanings that change (no change of form)
- The access order of a session (`sessions[].access` of `GET /v1/device/state`, `child_access` of a registration answer): an order never names the owner's own subscription while its provider's refusal of its current version holds or while that version needs a login, for any session - before, only the session that got the refusal was kept off it.
  A start with nothing else allowed gets an order without an access (`cause.reason` `model_access_unavailable`), which the runner carries out unchanged.
- The same orders: among the subscriptions a session may use - the owner's own where the crossing rules let the session reach the organization's, the organization's further subscriptions and the operator's token files - the order names the one the rule of [KONZEPT E-73](../../docs/platform/KONZEPT.md#e-73) chooses, which is defined only there.
  A session whose wait ends is chosen for anew, it does not stay with the subscription it waited on.
- `subscriptions.decision` of `GET /v1/sessions/{session}`: `free_percent` and `rank` of an eligible candidate are that selection figure (before: the figure "net free" of `GET /v1/me/subscriptions/summary`, and a rank by a former rule); an excluded candidate keeps the figure "net free".
  `in_flight` was false for every new decision until 2026-12-31 ([ADR-818-shared-figure.md](ADR-818-shared-figure.md)).
- `GET /v1/orgs/{org}/models`, `accesses[]` of kind `subscription`: `no_access` while the own subscription is refused or needs a login; of kind `operator`: a further subscription that needs a login offers nothing.
- `access_observation` with `record_version` of an own subscription: a refusal that names another version than the owner's primary record holds now blocks nothing, as for a further subscription since the amendment of 2026-12-14.
