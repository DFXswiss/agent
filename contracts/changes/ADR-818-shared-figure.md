# ADR-818 section 6, amendment 2026-12-31 – contract changes (the choice of a subscription by KONZEPT E-73)

ADR-027 section 3: no change of form; the meanings that change are named below.
Decision: [KONZEPT E-73](../../docs/platform/KONZEPT.md#e-73), which alone defines the choice, and `docs/platform/adr/818-the-hub-chooses-the-subscription-of-a-session.md`, section 6, the amendment of 2026-12-31.

## Meanings that change (no change of form)
- The access order of a session (`sessions[].access` of `GET /v1/device/state`, `child_access` of a registration answer): among the subscriptions a session may use the order names the one of KONZEPT E-73 as decided on 2026-12-31.
- `subscriptions.decision` of `GET /v1/sessions/{session}`: `placements` is the number of the other sessions the decision counted for a subscription, and `rank` the value it compared; `free_percent` stays the free quota alone.
  `most_free` and `in_flight` name what put the chosen one first, its free quota or the counted sessions, and at most one of them is true.
  Before, `most_free` was also true where `in_flight` was.
  The hub says both when it makes the decision and keeps them with it; the request reads them, and both are false for a decision made before the hub kept them.
- Outbox item `access_observation` with `status` `429`: the hub decides again for the refused session right after every such item, also after a short one, and keeps the subscription away from this session until `at + retry_after`.
  Before, it did so only for a used-up subscription, else at its next periodic review, and for 300 s whatever the provider named.
