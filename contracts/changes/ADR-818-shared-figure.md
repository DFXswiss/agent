# ADR-818 section 6, amendment 2026-12-31 – contract changes (the figure is shared by the sessions already on a subscription)

ADR-027 section 3: no change of form; the meanings that change are named below.
Decision: `docs/platform/adr/818-the-hub-chooses-the-subscription-of-a-session.md`, section 6, the amendment of 2026-12-31.

## Meanings that change (no change of form)
- The access order of a session (`sessions[].access` of `GET /v1/device/state`, `child_access` of a registration answer): among the subscriptions a session may use the order names the one with the highest free figure divided by one more than the sessions already on it.
  Before, it named the one with the highest free figure, and the sessions on it only broke a tie.
- `subscriptions.decision` of `GET /v1/sessions/{session}`: `free_percent` stays the undivided figure.
  `placements` is the larger of the other live sessions on the subscription and the sessions placed on it since its reading (before: only the latter), and `rank` is `free_percent` divided by one more than `placements`.
  `in_flight` is true again where the sessions already on a freer candidate put it behind the chosen one.
- Outbox item `access_observation` with `status` `429`: the hub decides again for the refused session right after every such item, also after a short one, and keeps the subscription away from this session until `at + retry_after`.
  Before, it did so only for a used-up subscription, else at its next periodic review, and for 300 s whatever the provider named.
