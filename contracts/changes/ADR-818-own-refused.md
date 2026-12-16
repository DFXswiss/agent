# ADR-818 section 6, amendment 2026-12-16 – contract changes (a refused or login-required own subscription)

ADR-027 section 3 (additive in form; the meanings that change are named below).
Decision: `docs/platform/adr/818-the-hub-chooses-the-subscription-of-a-session.md`, section 6, "Amendment 2026-12-16".

## API (`api/objects.json`)
- `session_access_candidate.source` adds `own`: the session owner's own subscription, listed in `subscriptions.decision.candidates` of `GET /v1/sessions/{session}` only while the decision excluded it because its provider refused its current version (`reason` `blocked`) or that version needs a login (`reason` `token`).
  Such a candidate carries no `subscription_id` and no `label`, `eligible` false, `free_percent`, `measured_at`, `rank` and `until` null and `placements` 0.
  Fixture: `fixtures/api/session-get.response/valid/subscriptions-decision-own-refused.json`.

## Meanings that change (no change of form)
- The access order of a session (`sessions[].access` of `GET /v1/device/state`, `child_access` of a registration answer): an order never names the owner's own subscription while its provider's refusal of its current version holds or while that version needs a login, for any session - before, only the session that got the refusal was kept off it.
  A start with nothing else allowed gets an order without an access (`cause.reason` `model_access_unavailable`), which the runner carries out unchanged.
- `GET /v1/orgs/{org}/models`, `accesses[]` of kind `subscription`: `no_access` while the own subscription is refused or needs a login; of kind `operator`: a further subscription that needs a login offers nothing.
- `access_observation` with `record_version` of an own subscription: a refusal that names another version than the owner's primary record holds now blocks nothing, as for a further subscription since the amendment of 2026-12-14.
